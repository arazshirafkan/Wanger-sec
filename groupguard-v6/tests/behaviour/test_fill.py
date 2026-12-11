"""Behaviour tests for «پر کردن» (fill): the old content of one channel is poured, slowly, into another
channel (fake Telethon, no network, no waiting: the tests give the clock to the worker).

Run:  python tests/behaviour/test_fill.py
"""
import json
import os
import random
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fakes import (DST, MEMBER, ME, OWNER, SRC, Base, Ev, Msg, Perm, errors, make_cfg, types)  # noqa: E402  (sets the paths)
import bot  # noqa: E402
import filling  # noqa: E402
import health  # noqa: E402
from state import State  # noqa: E402

OLD = (1000000300, "Old Channel", "oldch")
NEW = (1000000301, "New Channel", "newch")
THIRD = (1000000302, "Third Channel", "thirdch")
OLD_ID = -(10 ** 12 + OLD[0])
NEW_ID = -(10 ** 12 + NEW[0])
THIRD_ID = -(10 ** 12 + THIRD[0])
NEWS = "دلار امروز در بازار آزاد تهران با افزایش قیمت همراه شد و به مرز ۶۰ هزار تومان رسید"


def photo(pid):
    return types.MessageMediaPhoto(types.Photo(pid))


class FillBase(Base):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        for num, title, username in (OLD, NEW, THIRD):
            ch = types.Channel(num, title, username)
            self.client.entities["@" + username] = ch
            self.client.entities[-(10 ** 12 + num)] = ch
            self.client.perms[(-(10 ** 12 + num), ME)] = Perm(admin=True)
        rng = random.Random(1)
        rng.random = lambda: 0.5                      # no jitter: the wait is exactly 86400 / per_day
        self.g._fill_rng = rng
        self.client.sent.clear()

    # ---- the old channel
    def old_posts(self, *texts, chat=OLD_ID, start=1):
        """Put posts into the old channel with the ids start, start+1 ... Returns the messages."""
        out = []
        for i, t in enumerate(texts):
            kw = {}
            if isinstance(t, tuple):
                t, kw = t
            m = Msg(t, sender=None, chat=chat, **kw)
            m.id = start + i
            self.client.add_msg(m)
            out.append(m)
        return out

    def fills(self):
        return self.state.fills

    async def start_job(self, extra="", old="@oldch", new="@newch"):
        reply = await self.cmd(f"/fill {old} {new} {extra}".strip())
        return reply

    async def cmd(self, text, **kw):
        _, ev = await self.private_msg(text, **kw)
        return ev.replies[0] if ev.replies else ""

    async def step(self, fid=1):
        """The worker's turn, at the moment the job is due."""
        rec = self.state.fills[fid]
        now = max(rec.get("next_at") or 0.0, time.time()) + 0.01
        self.now = now
        return await self.g._fill_tick(now)

    async def run_steps(self, n, fid=1):
        return [await self.step(fid) for _ in range(n)]

    def sent_ids(self, peer_id=NEW_ID):
        """The ids of the messages that were forwarded into a channel, in order."""
        return [m.id for p, lst, _ in self.client.forwarded if p == ("peer", peer_id) for m in lst]

    def told(self, word):
        """The messages the bot sent to the owner by itself (not the replies to commands) that contain `word`."""
        return [s.text for s in self.client.sent if s.chat == OWNER and "silent" in s.kw and word in s.text]


# ===================================================================== starting a job
class StartTests(FillBase):
    async def test_a_job_is_made_and_does_not_touch_the_forward_settings(self):
        self.old_posts("one", "two", "three")
        before = (dict(self.state.sources), dict(self.state.targets), self.state.categories(),
                  {k: v for k, v in self.state.settings.items() if k != "fill_seq"})
        reply = await self.start_job()
        self.assertIn("پر کردن #1 شروع شد", reply)
        self.assertIn("دست‌نخورده", reply)
        after = (dict(self.state.sources), dict(self.state.targets), self.state.categories(),
                 {k: v for k, v in self.state.settings.items() if k != "fill_seq"})
        self.assertEqual(before, after)
        rec = self.state.fills[1]
        self.assertEqual((rec["src"], rec["dst"]), (OLD_ID, NEW_ID))
        self.assertEqual((rec["cursor"], rec["top"], rec["sent"]), (0, 3, 0))
        self.assertEqual(rec["state"], "run")
        self.assertEqual(rec["per_day"], self.g.cfg.fill_per_day)
        self.assertIsNone(rec["mode"])
        self.assertGreater(rec["next_at"], time.time())

    async def test_speed_and_mode_can_be_given(self):
        self.old_posts("one")
        reply = await self.start_job("50 copy")
        rec = self.state.fills[1]
        self.assertEqual((rec["per_day"], rec["mode"]), (50, "copy"))
        self.assertIn("روزی 50 پست", reply)

    async def test_persian_commands(self):
        self.old_posts("one")
        reply = await self.cmd("!پر کردن @oldch @newch")
        self.assertIn("شروع شد", reply)
        self.assertEqual(len(self.state.fills), 1)
        self.old_posts("one", chat=-(10 ** 12 + THIRD[0]))
        reply = await self.cmd("!پر‌کردن @thirdch @newch 20 کپی")
        self.assertEqual(self.state.fills[2]["mode"], "copy")
        self.assertEqual(self.state.fills[2]["per_day"], 20)

    async def test_a_job_does_not_need_the_channels_to_be_registered(self):
        self.old_posts("one")
        await self.start_job()
        self.assertEqual(self.state.sources, {})
        self.assertEqual(self.state.targets, {})

    async def test_usage_when_the_channels_are_missing(self):
        for text in ("/fill", "/fill @oldch", "/fill @oldch @newch @thirdch", "!پر کردن"):
            self.assertIn("فرمت", await self.cmd(text), text)
        self.assertEqual(self.state.fills, {})

    async def test_mistakes(self):
        self.old_posts("one")
        self.assertIn("نفهمیدم", await self.cmd("/fill @oldch @newch fast"))
        self.assertIn("بین 1 و 1000", await self.cmd("/fill @oldch @newch 0"))
        self.assertIn("بین 1 و 1000", await self.cmd("/fill @oldch @newch 5000"))
        self.assertIn("یکی هستند", await self.cmd("/fill @oldch @oldch"))
        self.assertIn("پیدا نشد", await self.cmd("/fill @nobody @newch"))
        self.client.entities["@someone"] = types.User(777001, first_name="Sam", username="someone")
        self.client.entities[777001] = self.client.entities["@someone"]
        self.assertIn("«کانال» نیست", await self.cmd("/fill @someone @newch"))
        self.assertEqual(self.state.fills, {})

    async def test_the_same_pair_twice(self):
        self.old_posts("one")
        await self.start_job()
        again = await self.start_job()
        self.assertIn("از قبل هست", again)
        self.assertEqual(len(self.state.fills), 1)

    async def test_two_jobs_for_one_old_channel_into_different_channels(self):
        self.old_posts("one")
        await self.start_job()
        await self.start_job(new="@thirdch")
        self.assertEqual(sorted(self.state.fills), [1, 2])

    async def test_a_finished_job_can_be_started_again(self):
        self.old_posts("one")
        await self.start_job()
        self.state.fills[1]["state"] = "done"
        self.assertIn("شروع شد", await self.start_job())
        self.assertEqual(sorted(self.state.fills), [1, 2])

    async def test_too_many_jobs(self):
        self.old_posts("one")
        for i in range(8):
            self.state.add_fill({"src": 1000 + i, "dst": 2000 + i, "state": "pause"})
        self.assertIn("حداکثر 8", await self.start_job())

    async def test_no_right_to_post_in_the_new_channel(self):
        self.old_posts("one")
        self.client.perms[(NEW_ID, ME)] = Perm(admin=False)
        reply = await self.start_job()
        self.assertIn("❌", reply)
        self.assertIn("ادمین", reply)
        self.assertEqual(self.state.fills, {})

    async def test_the_old_channel_cannot_be_read(self):
        self.client.fail_get = errors.ChannelPrivateError()
        reply = await self.start_job()
        self.assertIn("نتوانستم کانال قدیمی را بخوانم", reply)
        self.assertEqual(self.state.fills, {})

    async def test_an_empty_old_channel(self):
        self.assertIn("هیچ پیامی ندارد", await self.start_job())

    async def test_only_the_owner(self):
        self.old_posts("one")
        await self.cmd("/fill @oldch @newch", sender=MEMBER)
        self.assertEqual(self.state.fills, {})

    async def test_it_is_saved_and_old_files_still_load(self):
        self.old_posts("one", "two")
        await self.start_job("30 copy")
        again = State.from_json(self.state.to_json())
        self.assertEqual(again.fills, self.state.fills)
        self.assertEqual(again.fills[1]["per_day"], 30)
        self.assertEqual(State.from_json('{"v": 2}').fills, {})
        self.assertEqual(again.add_fill({"x": 1}), 2)               # numbers are never reused
        again.remove_fill(2)
        self.assertEqual(again.add_fill({"x": 1}), 3)


# ======================================================================= sending
class SendingTests(FillBase):
    async def test_posts_go_in_order_one_at_a_time_without_a_sound(self):
        posts = self.old_posts("one", "two", "three")
        await self.start_job()
        self.assertTrue(await self.step())
        self.assertEqual(self.sent_ids(), [1])
        self.assertTrue(await self.step())
        self.assertTrue(await self.step())
        self.assertEqual(self.sent_ids(), [1, 2, 3])
        for peer, lst, kw in self.client.forwarded:
            self.assertEqual(peer, ("peer", NEW_ID))
            self.assertTrue(kw.get("silent"))
            self.assertNotIn("drop_author", kw)
        rec = self.state.fills[1]
        self.assertEqual((rec["sent"], rec["cursor"]), (3, 3))
        self.assertIs(self.client.forwarded[0][1][0], posts[0])

    async def test_it_is_slow_on_purpose(self):
        self.old_posts("one", "two", "three")
        await self.start_job()
        self.assertTrue(await self.step())
        rec = self.state.fills[1]
        self.assertAlmostEqual(rec["next_at"] - self.now, 86400 / 100, places=3)
        self.assertFalse(await self.g._fill_tick(self.now + 60))             # too early: nothing
        self.assertFalse(await self.g._fill_tick(self.now + 800))
        self.assertEqual(self.sent_ids(), [1])
        self.assertTrue(await self.g._fill_tick(self.now + 865))
        self.assertEqual(self.sent_ids(), [1, 2])

    async def test_the_jitter_stays_between_60_and_140_percent(self):
        class Fixed:
            def __init__(self, v):
                self.v = v

            def random(self):
                return self.v
        self.assertAlmostEqual(filling.interval(100, Fixed(0.0)), 864 * 0.6)
        self.assertAlmostEqual(filling.interval(100, Fixed(1.0)), 864 * 1.4)
        self.assertAlmostEqual(filling.interval(1000, Fixed(0.5)), 86.4)
        gaps = {round(filling.interval(100, random.Random(i)), 1) for i in range(30)}
        self.assertTrue(all(864 * 0.6 <= g <= 864 * 1.4 for g in gaps))
        self.assertGreater(len(gaps), 20)

    async def test_the_first_post_comes_soon(self):
        self.old_posts("one")
        await self.start_job()
        wait = self.state.fills[1]["next_at"] - time.time()
        self.assertTrue(0 < wait <= filling.FIRST_POST_IN + 1)

    async def test_it_finishes_and_tells_the_owner(self):
        self.old_posts("one", "two")
        await self.start_job()
        await self.run_steps(2)
        self.assertFalse(await self.step())                      # nothing is left
        rec = self.state.fills[1]
        self.assertEqual(rec["state"], "done")
        told = self.told("تمام شد")
        self.assertEqual(len(told), 1)
        self.assertIn("2 پست", told[0])
        self.assertFalse(await self.step())                      # a finished job does nothing more
        self.assertEqual(self.sent_ids(), [1, 2])

    async def test_new_posts_of_the_old_channel_after_it_finished(self):
        self.old_posts("one")
        await self.start_job()
        await self.run_steps(2)
        self.assertEqual(self.state.fills[1]["state"], "done")
        self.old_posts("two", "three", start=2)
        reply = await self.cmd("/fillgo 1")
        self.assertIn("ادامه", reply)
        await self.run_steps(2)
        self.assertEqual(self.sent_ids(), [1, 2, 3])

    async def test_it_starts_at_the_first_post_and_follows_the_ids_not_the_order_of_adding(self):
        self.old_posts("c", start=30)
        self.old_posts("a", start=10)
        self.old_posts("b", start=20)
        await self.start_job()
        await self.run_steps(3)
        self.assertEqual(self.sent_ids(), [10, 20, 30])

    async def test_albums_go_together(self):
        self.old_posts("single", ("", {"grouped": 9, "media": photo(1)}), ("caption", {"grouped": 9, "media": photo(2)}),
                       ("", {"grouped": 9, "media": photo(3)}), "after")
        await self.start_job()
        await self.run_steps(3)
        calls = [[m.id for m in lst] for _, lst, _ in self.client.forwarded]
        self.assertEqual(calls, [[1], [2, 3, 4], [5]])

    async def test_an_album_at_the_end_of_a_batch_is_not_cut(self):
        self.g.fill_batch = 3
        self.old_posts("single", ("", {"grouped": 9, "media": photo(1)}), ("x", {"grouped": 9, "media": photo(2)}),
                       ("", {"grouped": 9, "media": photo(3)}), "after")
        await self.start_job()
        await self.run_steps(3)
        calls = [[m.id for m in lst] for _, lst, _ in self.client.forwarded]
        self.assertEqual(calls, [[1], [2, 3, 4], [5]])

    async def test_service_messages_are_passed_over_in_the_same_step(self):
        a, b = self.old_posts("joined", "real post")
        a.action = "joined"
        await self.start_job()
        self.assertTrue(await self.step())
        self.assertEqual(self.sent_ids(), [2])
        self.assertEqual(self.state.fills[1]["skipped"], 1)

    async def test_the_word_filter_is_used(self):
        self.old_posts("🔥 تبلیغ ویژه", "خبر عادی")
        await self.cmd("/addskip تبلیغ")
        await self.start_job()
        await self.run_steps(2)
        self.assertEqual(self.sent_ids(), [2])
        self.assertEqual(self.state.fills[1]["skipped"], 1)

    async def test_a_repeated_post_is_not_sent_again(self):
        self.old_posts(NEWS, "other news here", NEWS + " @oldch")
        await self.start_job()
        await self.run_steps(3)
        self.assertEqual(self.sent_ids(), [1, 2])
        self.assertEqual(self.state.fills[1]["dups"], 1)

    async def test_with_dedup_off_everything_is_sent(self):
        self.old_posts(NEWS, NEWS)
        await self.cmd("/dedup off")
        await self.start_job()
        await self.run_steps(2)
        self.assertEqual(self.sent_ids(), [1, 2])

    async def test_what_the_new_channel_already_holds_is_not_sent_again(self):
        self.old_posts(NEWS, "fresh news")
        held = Msg(NEWS, sender=None, chat=NEW_ID, date=datetime.now(timezone.utc) - timedelta(hours=2))
        self.client.add_msg(held)
        await self.start_job()
        await self.run_steps(2)
        self.assertEqual(self.sent_ids(), [2])

    async def test_copy_mode_of_the_job_applies_the_replace_rules(self):
        self.old_posts("News from @oldch\nSigned by Bob")
        await self.cmd("/addrep @oldch @newch")
        await self.cmd("/addstrip Signed by")
        await self.start_job("copy")
        await self.step()
        self.assertEqual(self.client.forwarded, [])
        copies = [s for s in self.client.sent if isinstance(s.chat, tuple)]
        self.assertEqual([(s.chat, s.text) for s in copies], [(("peer", NEW_ID), "News from @newch")])
        self.assertTrue(copies[0].kw.get("silent"))
        self.assertEqual(self.state.settings.get("copy_mode"), None)          # the global mode was not touched

    async def test_a_job_follows_the_global_mode_by_default(self):
        self.old_posts("hello there")
        await self.cmd("/mode copy")
        await self.start_job()
        await self.step()
        self.assertEqual(self.client.forwarded, [])
        self.assertEqual(len([s for s in self.client.sent if isinstance(s.chat, tuple)]), 1)

    async def test_a_job_can_forward_while_the_global_mode_copies(self):
        self.old_posts("hello there")
        await self.cmd("/mode copy")
        await self.start_job("forward")
        await self.step()
        self.assertEqual(self.sent_ids(), [1])

    async def test_live_forwarding_keeps_working_beside_a_job(self):
        self.old_posts("old one")
        self.state.add_source(SRC, {"title": "Source", "username": "src", "hash": 1})
        self.state.add_target(DST, {"title": "Dest", "username": "dst", "hash": 2})
        await self.start_job()
        m = Msg("a live post", sender=None, chat=SRC)
        await self.g.on_message(Ev(self.client, m, "channel"))
        await self.drain()
        self.assertEqual([p for p, _, _ in self.client.forwarded], [("peer", DST)])
        await self.step()
        self.assertEqual(self.sent_ids(NEW_ID), [1])
        self.assertEqual(list(self.state.sources), [SRC])

    async def test_the_global_pause_stops_the_jobs_too(self):
        self.old_posts("one", "two")
        await self.start_job()
        await self.cmd("/pause")
        self.assertFalse(await self.step())
        self.assertEqual(self.client.forwarded, [])
        await self.cmd("/resume")
        self.assertTrue(await self.step())
        self.assertEqual(self.sent_ids(), [1])

    async def test_the_global_pause_does_not_even_read_the_old_channel(self):
        self.old_posts("one")
        await self.start_job()
        await self.cmd("/pause")
        calls = []
        real = self.client.get_messages

        async def counting(*a, **kw):
            calls.append(1)
            return await real(*a, **kw)
        self.client.get_messages = counting
        for i in range(3):
            self.assertFalse(await self.g._fill_tick(time.time() + 100 + i))
        self.assertEqual(calls, [])

    async def test_the_top_grows_with_the_old_channel(self):
        self.old_posts("one")
        await self.start_job()
        self.old_posts("two", "three", start=2)
        await self.run_steps(2)
        self.assertEqual(self.state.fills[1]["top"], 3)


class DayLimitTests(FillBase):
    async def test_a_day_has_a_limit(self):
        self.old_posts("a1", "b2", "c3", "d4")
        await self.start_job("2")
        self.g._fill_day = lambda now: "day-1"
        self.assertTrue(await self.step())
        self.assertTrue(await self.step())
        rec = self.state.fills[1]
        self.assertEqual(rec["day_n"], 2)
        after = self.now + 3
        self.assertFalse(await self.g._fill_tick(max(rec["next_at"], after) + 1))     # the limit is reached
        self.assertEqual(self.sent_ids(), [1, 2])
        self.assertGreater(rec["next_at"], self.now + 3600)                           # it waits for tomorrow
        self.g._fill_day = lambda now: "day-2"
        self.assertTrue(await self.g._fill_tick(rec["next_at"] + 1))
        self.assertEqual(self.sent_ids(), [1, 2, 3])
        self.assertEqual(rec["day_n"], 1)

    async def test_tomorrow_is_after_midnight(self):
        self.old_posts("one")
        await self.start_job()
        now = time.time()
        tomorrow = self.g._fill_tomorrow(now)
        tz = self.g._tz()[0]
        t = datetime.fromtimestamp(tomorrow, tz)
        self.assertEqual(t.hour, 0)
        self.assertLess(t.minute, 11)
        self.assertGreater(tomorrow, now)
        self.assertLess(tomorrow - now, 86400 + 700)


# ====================================================================== things go wrong
class TroubleTests(FillBase):
    async def test_a_flood_wait_makes_the_job_rest_and_go_slower_and_the_post_is_not_lost(self):
        self.old_posts("one", "two")
        await self.start_job()
        self.client.fail_forward = errors.FloodWaitError(500)
        self.assertFalse(await self.step())
        rec = self.state.fills[1]
        self.assertEqual(rec["per_day"], 50)
        self.assertAlmostEqual(rec["next_at"] - self.now, 500 + filling.FLOOD_EXTRA, places=3)
        self.assertEqual((rec["sent"], rec["cursor"]), (0, 0))
        self.assertEqual(len(rec["floods"]), 1)
        self.assertEqual(len(self.told("سرعت")), 1)
        self.client.fail_forward = None
        self.assertFalse(await self.g._fill_tick(self.now + 100))                 # still resting
        self.assertTrue(await self.step())
        self.assertEqual(self.sent_ids(), [1])                                    # the same post, once
        self.assertAlmostEqual(rec["next_at"] - self.now, 86400 / 50, places=3)  # and at the lower speed

    async def test_a_short_wait_is_slept_through(self):
        self.old_posts("one")
        await self.start_job()
        real = self.client.forward_messages
        calls = {"n": 0}

        async def flaky(peer, msgs, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise errors.FloodWaitError(0)
            return await real(peer, msgs, **kw)
        self.client.forward_messages = flaky
        self.assertTrue(await self.step())
        self.assertEqual(calls["n"], 2)
        self.assertEqual(self.state.fills[1]["per_day"], 100)

    async def test_a_long_wait_is_not_slept_through_inside_the_call(self):
        self.old_posts("one")
        await self.start_job()
        slept = []
        real_sleep = filling.asyncio.sleep

        async def spy(seconds, *a, **kw):
            slept.append(seconds)
            return await real_sleep(0)
        self.client.fail_forward = errors.FloodWaitError(3000)
        import publishing
        publishing.asyncio.sleep = spy
        try:
            await self.step()
        finally:
            publishing.asyncio.sleep = real_sleep
        self.assertFalse([s for s in slept if s > 100])

    async def test_three_warnings_in_a_day_pause_the_job(self):
        self.old_posts("one")
        await self.start_job()
        self.client.fail_forward = errors.FloodWaitError(500)
        for _ in range(3):
            await self.step()
        rec = self.state.fills[1]
        self.assertEqual(rec["state"], "pause")
        self.assertIn("3 بار", rec["why"])
        self.assertTrue(self.told("متوقف شد"))
        self.assertFalse(await self.step())

    async def test_a_spam_limit_warning_rests_for_hours(self):
        self.old_posts("one")
        await self.start_job()
        self.client.fail_forward = errors.PeerFloodError()
        self.assertFalse(await self.step())
        rec = self.state.fills[1]
        self.assertAlmostEqual(rec["next_at"] - self.now, filling.PEER_FLOOD_REST, places=3)
        self.assertEqual(rec["per_day"], 50)
        self.assertTrue(self.told("محدود"))
        self.assertEqual(rec["state"], "run")

    async def test_no_right_to_post_pauses_the_job_with_the_reason(self):
        self.old_posts("one")
        await self.start_job()
        self.client.perms[(NEW_ID, ME)] = Perm(admin=False)
        self.client.fail_forward = errors.ChatWriteForbiddenError()
        self.assertFalse(await self.step())
        rec = self.state.fills[1]
        self.assertEqual(rec["state"], "pause")
        self.assertIn("ادمین", rec["why"])
        self.assertEqual(len(self.told("متوقف شد")), 1)
        self.client.fail_forward = None
        self.client.perms[(NEW_ID, ME)] = Perm(admin=True)
        reply = await self.cmd("/fillgo 1")
        self.assertIn("ادامه", reply)
        self.assertEqual(rec["why"], "")
        self.assertNotIn("علت", await self.cmd("/fills"))
        self.assertTrue(await self.step())
        self.assertEqual(self.sent_ids(), [1])

    async def test_losing_the_old_channel_pauses_the_job(self):
        self.old_posts("one")
        await self.start_job()
        self.client.fail_get = errors.ChannelPrivateError()
        self.assertFalse(await self.step())
        rec = self.state.fills[1]
        self.assertEqual(rec["state"], "pause")
        self.assertIn("عضو", rec["why"])

    async def test_a_channel_that_forbids_forwarding_switches_the_job_to_copy(self):
        self.old_posts("one", "two")
        await self.start_job()
        self.client.fail_forward = errors.ChatForwardsRestrictedError()
        self.assertTrue(await self.step())
        rec = self.state.fills[1]
        self.assertEqual(rec["mode"], "copy")
        self.assertEqual(rec["sent"], 1)
        copies = [s for s in self.client.sent if isinstance(s.chat, tuple)]
        self.assertEqual([s.text for s in copies], ["one"])
        self.assertEqual(len(self.told("محدودیت فوروارد")), 1)
        self.assertTrue(await self.step())                         # the next one goes straight to copy
        self.assertEqual(len([s for s in self.client.sent if isinstance(s.chat, tuple)]), 2)

    async def test_a_vanished_post_is_passed_over(self):
        self.old_posts("one", "two")
        await self.start_job()
        real = self.client.forward_messages
        calls = {"n": 0}

        async def gone_once(peer, msgs, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise errors.MessageIdInvalidError()
            return await real(peer, msgs, **kw)
        self.client.forward_messages = gone_once
        self.assertTrue(await self.step())
        self.assertEqual(self.sent_ids(), [2])
        self.assertEqual(self.state.fills[1]["failed"], 1)

    async def test_an_unknown_error_is_tried_again_then_the_post_is_passed(self):
        self.old_posts("one", "two")
        await self.start_job()
        self.client.fail_forward = RuntimeError("boom")
        for _ in range(filling.RETRIES_BEFORE_SKIP - 1):
            self.assertFalse(await self.step())
            self.assertEqual(self.state.fills[1]["cursor"], 0)                # the same post again
        self.assertFalse(await self.step())
        rec = self.state.fills[1]
        self.assertEqual((rec["failed"], rec["cursor"]), (1, 1))               # now it is passed over
        self.client.fail_forward = None
        self.assertTrue(await self.step())
        self.assertEqual(self.sent_ids(), [2])
        self.assertEqual(rec["errors"], 0)

    async def test_many_errors_in_a_row_pause_the_job(self):
        self.old_posts(*[f"post {i}" for i in range(10)])
        await self.start_job()
        self.client.fail_forward = RuntimeError("boom")
        await self.run_steps(filling.MAX_ERRORS_IN_ROW)
        rec = self.state.fills[1]
        self.assertEqual(rec["state"], "pause")
        self.assertTrue(self.told("متوقف شد"))
        self.assertEqual(rec["errors"], filling.MAX_ERRORS_IN_ROW)
        self.client.fail_forward = None
        await self.cmd("/fillgo 1")
        self.assertEqual(rec["errors"], 0)                       # a fresh start after the owner looked at it

    async def test_network_trouble_is_just_waited_out(self):
        self.old_posts("one")
        await self.start_job()
        self.client.fail_forward = ConnectionError()
        self.assertFalse(await self.step())
        rec = self.state.fills[1]
        self.assertAlmostEqual(rec["next_at"] - self.now, filling.ERROR_RETRY, places=3)
        self.assertEqual((rec["state"], rec["errors"]), ("run", 0))

    async def test_a_pause_while_a_post_waits_for_the_gap_loses_nothing(self):
        self.old_posts("one", "two")
        await self.start_job()
        self.state.settings["publish_gap"] = 5.0
        self.g._last_post[NEW_ID] = time.monotonic()                              # the gap is not over yet
        real = self.g._pace

        async def pause_then_return(cid):
            self.state.set_setting("paused", True)
        self.g._pace = pause_then_return
        self.assertFalse(await self.step())
        self.g._pace = real
        self.state.set_setting("paused", False)
        self.state.settings["publish_gap"] = 0.0
        self.assertEqual(self.state.fills[1]["cursor"], 0)
        self.assertTrue(await self.step())
        self.assertEqual(self.sent_ids(), [1])


# ============================================================= restart and the commands
class RestartTests(FillBase):
    async def test_after_a_restart_the_job_goes_on_where_it_stopped(self):
        self.old_posts("one", "two", "three", "four")
        await self.start_job()
        await self.run_steps(2)
        saved = self.state.to_json()
        again = State.from_json(saved)
        g2 = bot.GroupGuard(make_cfg(), self.client, again, self.store, health.Health())
        g2._fill_rng = self.g._fill_rng
        self.assertTrue(await g2._fill_tick(self.now + 100000))
        self.assertEqual(self.sent_ids(), [1, 2, 3])
        self.assertEqual(again.fills[1]["cursor"], 3)

    async def test_a_restart_does_not_make_up_for_lost_time(self):
        self.old_posts("one", "two", "three")
        await self.start_job()
        await self.step()
        rec = self.state.fills[1]
        far = self.now + 30 * 86400                               # a month later
        self.assertTrue(await self.g._fill_tick(far))
        self.assertFalse(await self.g._fill_tick(far + 1))        # but only one post, not a burst
        self.assertEqual(self.sent_ids(), [1, 2])
        self.assertAlmostEqual(rec["next_at"] - far, 864, places=3)

    async def test_the_state_changes_are_saved(self):
        self.old_posts("one")
        await self.start_job()
        self.g._dirty.clear()
        await self.step()
        self.assertTrue(self.g._dirty.is_set())


class CommandTests(FillBase):
    async def test_the_list(self):
        self.assertIn("هنوز کاری", await self.cmd("/fills"))
        self.old_posts(*[f"post {i}" for i in range(10)])
        await self.start_job("40")
        await self.run_steps(3)
        self.state.fills[1]["next_at"] = time.time() + 600                       # (the fake clock ran ahead)
        text = await self.cmd("/fills")
        self.assertIn("#1", text)
        self.assertIn("Old Channel (@oldch)", text)
        self.assertIn("New Channel (@newch)", text)
        self.assertIn("▶️", text)
        self.assertIn("3 پست", text)
        self.assertIn("30٪", text)
        self.assertIn("40 پست در روز", text)
        self.assertIn("پست بعدی", text)

    async def test_pause_and_go_by_number_and_without_one(self):
        self.old_posts("one", "two")
        await self.start_job()
        self.assertIn("متوقف شد", await self.cmd("/fillpause 1"))
        self.assertEqual(self.state.fills[1]["state"], "pause")
        self.assertFalse(await self.step())
        self.assertIn("⏸", await self.cmd("/fills"))
        self.assertIn("ادامه", await self.cmd("/fillgo"))
        self.assertEqual(self.state.fills[1]["state"], "run")
        self.assertIn("همین حالا", await self.cmd("/fillgo 1"))
        self.assertTrue(await self.step())

    async def test_persian_forms(self):
        self.old_posts("one", "two")
        await self.start_job()
        await self.cmd("!توقف پر کردن 1")
        self.assertEqual(self.state.fills[1]["state"], "pause")
        await self.cmd("!ادامه پر‌کردن 1")
        self.assertEqual(self.state.fills[1]["state"], "run")
        await self.cmd("!سرعت پر کردن 1 25")
        self.assertEqual(self.state.fills[1]["per_day"], 25)
        await self.cmd("!حالت پر کردن 1 کپی")
        self.assertEqual(self.state.fills[1]["mode"], "copy")
        self.assertIn("#1", await self.cmd("!پر کردن‌ها"))
        await self.cmd("!حذف پر کردن 1")
        self.assertEqual(self.state.fills, {})

    async def test_the_global_words_keep_their_old_meaning(self):
        self.old_posts("one")
        await self.start_job()
        await self.cmd("!توقف")
        self.assertTrue(self.state.paused)
        self.assertEqual(self.state.fills[1]["state"], "run")
        await self.cmd("!ادامه")
        self.assertFalse(self.state.paused)

    async def test_resuming_while_everything_is_paused_warns(self):
        self.old_posts("one")
        await self.start_job()
        await self.cmd("/pause")
        await self.cmd("/fillpause 1")
        reply = await self.cmd("/fillgo 1")
        self.assertIn("/resume", reply)

    async def test_speed(self):
        self.old_posts("one")
        await self.start_job()
        self.assertIn("روزی 10 پست", await self.cmd("/fillspeed 1 10"))
        self.assertEqual(self.state.fills[1]["per_day"], 10)
        self.assertIn("روزی 7 پست", await self.cmd("/fillspeed 7"))               # one job: no number needed
        self.assertEqual(self.state.fills[1]["per_day"], 7)
        self.assertIn("فرمت", await self.cmd("/fillspeed 1 0"))
        self.assertIn("فرمت", await self.cmd("/fillspeed 1 5000"))
        self.assertIn("فرمت", await self.cmd("/fillspeed 1"))
        self.assertEqual(self.state.fills[1]["per_day"], 7)

    async def test_mode(self):
        self.old_posts("one")
        await self.start_job()
        await self.cmd("/fillmode 1 copy")
        self.assertEqual(self.state.fills[1]["mode"], "copy")
        await self.cmd("/fillmode 1 forward")
        self.assertEqual(self.state.fills[1]["mode"], "forward")
        await self.cmd("/fillmode 1 default")
        self.assertIsNone(self.state.fills[1]["mode"])
        self.assertIn("فرمت", await self.cmd("/fillmode 1 teleport"))

    async def test_remove_keeps_what_was_sent(self):
        self.old_posts("one", "two")
        await self.start_job()
        await self.step()
        reply = await self.cmd("/fillrm 1")
        self.assertIn("1 پست قبلاً فرستاده", reply)
        self.assertEqual(self.state.fills, {})
        self.assertFalse(await self.g._fill_tick(time.time() + 10 ** 6))
        self.assertEqual(self.sent_ids(), [1])

    async def test_several_jobs_need_a_number(self):
        self.old_posts("one")
        await self.start_job()
        await self.start_job(new="@thirdch")
        self.assertIn("شمارهٔ کار", await self.cmd("/fillpause"))
        self.assertIn("شمارهٔ کار", await self.cmd("/fillrm"))
        self.assertIn("کاری با شمارهٔ 9 نیست", await self.cmd("/fillrm 9"))
        await self.cmd("/fillpause all")
        self.assertEqual({r["state"] for r in self.state.fills.values()}, {"pause"})
        await self.cmd("/fillgo all")
        self.assertEqual({r["state"] for r in self.state.fills.values()}, {"run"})

    async def test_no_jobs(self):
        for text in ("/fillpause 1", "/fillgo", "/fillrm 1", "/fillspeed 1 5", "/fillmode 1 copy"):
            self.assertIn("هیچ کاری", await self.cmd(text), text)

    async def test_only_the_owner(self):
        self.old_posts("one")
        await self.start_job()
        await self.cmd("/fillrm 1", sender=MEMBER)
        await self.cmd("/fillpause 1", sender=MEMBER)
        self.assertEqual(self.state.fills[1]["state"], "run")

    async def test_the_fill_commands_are_not_group_commands(self):
        import commands
        for name in ("fill", "fills", "fillpause", "fillgo", "fillrm", "fillspeed", "fillmode"):
            self.assertNotIn(name, commands.GROUP_COMMANDS)
            self.assertNotIn(name, commands.ANYONE_COMMANDS)

    async def test_the_status_command_still_works(self):
        self.old_posts("one")
        await self.start_job()
        _, ev = await self.private_msg("/status")
        self.assertIn("✅ ربات آنلاین است", ev.replies[0])


class LeftoversTests(FillBase):
    async def test_the_buffers_of_removed_jobs_are_forgotten(self):
        self.old_posts("one", "two", "three")
        await self.start_job()
        await self.step()
        self.assertIn(1, self.g._fill_buf)
        self.state.fills.clear()
        self.g._prune_fill()
        self.assertNotIn(1, self.g._fill_buf)

    async def test_old_flood_marks_are_forgotten(self):
        self.old_posts("one")
        await self.start_job()
        self.state.fills[1]["floods"] = [time.time() - 3 * 86400, time.time() - 10]
        self.g._prune_fill()
        self.assertEqual(len(self.state.fills[1]["floods"]), 1)

    async def test_the_worker_is_running_and_stops_cleanly(self):
        self.assertTrue(any("_fill_worker" in repr(t) for t in self.g._bg))


# ======================================================================= version 6: preview
class PreviewTests(FillBase):
    def snapshot(self):
        """Everything a preview must leave as it is."""
        return (json.dumps(self.state.to_dict(), sort_keys=True), len(self.client.forwarded), len(self.client.files),
                [s for s in self.client.sent if isinstance(s.chat, tuple)])

    def go_ids(self, text):
        """The numbers of the lines of a preview that say the post goes."""
        return [int(ln.split(")")[0]) for ln in text.splitlines() if ln[:1].isdigit() and "✅" in ln]

    async def test_a_new_job_is_previewed_and_nothing_starts(self):
        self.old_posts("first post " * 3, "second post " * 3, "third post " * 3)
        before = self.snapshot()
        text = await self.cmd("/fillpreview @oldch @newch")
        self.assertIn("پیش‌نمایشِ «پر کردن»", text)
        self.assertIn("چیزی فرستاده یا ثبت نمی‌شود", text)
        self.assertIn("Old Channel (@oldch)", text)
        self.assertIn("New Channel (@newch)", text)
        self.assertIn("حدود 3 پیام", text)
        self.assertIn("1) «first post first post first post» — ✅ می‌رود", text)
        self.assertIn("3) «third post third post third post» — ✅ می‌رود", text)
        self.assertIn("از 3 پستِ اول: 3 می‌رود، 0 تکراری، 0 ردشده.", text)
        self.assertIn("بدونِ preview", text)
        self.assertEqual(self.state.fills, {})
        self.assertEqual(self.snapshot(), before)

    async def test_it_can_also_be_a_word_of_fill(self):
        self.old_posts("first post " * 3)
        for line in ("/fill @oldch @newch preview", "/fill @oldch @newch 30 copy preview",
                     "!پر کردن @oldch @newch پیش‌نمایش", "!پیش‌نمایش پر کردن @oldch @newch"):
            text = await self.cmd(line)
            self.assertIn("پیش‌نمایشِ «پر کردن»", text, line)
            self.assertEqual(self.state.fills, {}, line)
        text = await self.cmd("/fill @oldch @newch 30 copy preview")
        self.assertIn("حالت: کپی", text)
        self.assertIn("روزی 30 پست", text)

    async def test_the_mode_and_the_speed_are_shown(self):
        self.old_posts("first post " * 3)
        text = await self.cmd("/fillpreview @oldch @newch 50 copy")
        self.assertIn("حالت: کپی (بدون «Forwarded from»)", text)
        self.assertIn("روزی 50 پست", text)
        text = await self.cmd("/fillpreview @oldch @newch forward")
        self.assertIn("حالت: فوروارد", text)
        self.assertNotIn("✍️", text)

    async def test_it_says_what_would_be_passed_over_and_the_job_then_does_exactly_that(self):
        await self.cmd("/addskip فوتبال")
        self.old_posts("alpha story about the market " * 2, NEWS, NEWS + " @oldch", "فوتبال امشب بازی بزرگ دارد " * 2,
                       "already in the new channel " * 3, "fresh news about the weather " * 2)
        held = Msg("already in the new channel " * 3, sender=None, chat=NEW_ID,
                   date=datetime.now(timezone.utc) - timedelta(hours=2))
        self.client.add_msg(held)
        before = self.snapshot()
        text = await self.cmd("/fillpreview @oldch @newch")
        self.assertIn("3) «دلار امروز در بازار آزاد تهران با افزای…» — ♻️ ردّ می‌شود: شبیهِ یکی از پست‌های بالاست", text)
        self.assertIn("4) «فوتبال امشب بازی بزرگ دارد فوتبال امشب…» — ⏭ ردّ می‌شود: کلمهٔ ممنوعهٔ «فوتبال»", text)
        self.assertRegex(text, r"5\) «already in the new channel[^»]*» — ♻️ ردّ می‌شود: در کانال جدید هست")
        self.assertIn("از 6 پستِ اول: 3 می‌رود، 2 تکراری، 1 ردشده.", text)
        self.assertEqual(self.go_ids(text), [1, 2, 6])
        self.assertEqual(self.snapshot(), before)
        await self.start_job()                                    # ... and now for real
        await self.run_steps(6)
        self.assertEqual(self.sent_ids(), [1, 2, 6])
        rec = self.state.fills[1]
        self.assertEqual((rec["sent"], rec["dups"], rec["skipped"]), (3, 2, 1))

    async def test_with_the_dedup_off_the_repeats_go(self):
        self.old_posts(NEWS, NEWS + " @oldch")
        await self.cmd("/dedup off")
        text = await self.cmd("/fillpreview @oldch @newch")
        self.assertIn("از 2 پستِ اول: 2 می‌رود، 0 تکراری، 0 ردشده.", text)

    async def test_copy_mode_shows_the_text_the_first_post_will_have(self):
        self.old_posts("News from @oldch\nSigned by Bob", "second post " * 3)
        await self.cmd("/addrep @oldch @newch")
        await self.cmd("/addstrip Signed by")
        text = await self.cmd("/fillpreview @oldch @newch copy")
        self.assertIn("✍️ متنِ اولین پستی که می‌رود (کپی):", text)
        self.assertIn("News from @newch", text)
        self.assertNotIn("Signed by", text.split("✍️")[1])
        self.assertNotIn("✍️", await self.cmd("/fillpreview @oldch @newch forward"))

    async def test_a_file_post_and_an_album_are_told_apart(self):
        self.old_posts(("caption of the album", {"grouped": 9, "media": photo(1)}),
                       ("", {"grouped": 9, "media": photo(2)}),
                       ("", {"media": types.MessageMediaPoll()}))
        text = await self.cmd("/fillpreview @oldch @newch copy")
        self.assertIn("1) «caption of the album» (2 فایل) — ✅ می‌رود", text)
        self.assertIn("— ✅ فوروارد می‌شود (نظرسنجی/موقعیت کپی نمی‌شود)", text)
        self.assertIn("از 2 پستِ اول: 2 می‌رود", text)
        self.assertIn("[آلبوم با 2 فایل]\ncaption of the album", text)

    async def test_service_messages_are_not_listed(self):
        a, b = self.old_posts("joined", "real post here")
        a.action = "joined"
        text = await self.cmd("/fillpreview @oldch @newch")
        self.assertIn("1) «real post here» — ✅ می‌رود", text)
        self.assertNotIn("joined", text)
        self.assertIn("از 1 پستِ اول", text)

    async def test_only_the_first_posts_are_shown(self):
        self.old_posts(*[f"post number {i} " * 3 for i in range(20)])
        text = await self.cmd("/fillpreview @oldch @newch")
        self.assertIn(f"از {filling.PREVIEW_UNITS} پستِ اول", text)
        self.assertEqual(len([ln for ln in text.splitlines() if ln[:1].isdigit()]), filling.PREVIEW_UNITS)
        self.assertIn("حدود 20 پیام", text)

    async def test_the_next_posts_of_a_running_job(self):
        self.old_posts("first post " * 3, "second post " * 3, "third post " * 3)
        await self.start_job()
        await self.step()                                          # the first post went
        before = self.snapshot()
        rec = self.state.fills[1]
        text = await self.cmd("/fillpreview 1")
        self.assertIn("پیش‌نمایشِ پر کردن #1", text)
        self.assertIn("Old Channel (@oldch)", text)
        self.assertIn("1) «second post second post second post» — ✅ می‌رود", text)
        self.assertIn("2) «third post third post third post» — ✅ می‌رود", text)
        self.assertNotIn("first post", text)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual((rec["cursor"], rec["sent"]), (1, 1))
        self.assertEqual(self.sent_ids(), [1])
        self.assertEqual(await self.cmd("/fillpreview"), text)    # one job: no number needed
        await self.run_steps(2)
        self.assertEqual(self.sent_ids(), [1, 2, 3])               # the preview took nothing away

    async def test_a_job_with_nothing_left(self):
        self.old_posts("only post " * 3)
        await self.start_job()
        await self.step()
        self.assertIn("پستی برای فرستادن نمانده", await self.cmd("/fillpreview 1"))

    async def test_a_finished_job(self):
        self.old_posts("only post " * 3)
        await self.start_job()
        await self.run_steps(2)
        self.assertEqual(self.state.fills[1]["state"], "done")
        text = await self.cmd("/fillpreview 1")
        self.assertIn("پر کردن #1 تمام شده", text)
        self.assertIn("/fillgo 1", text)

    async def test_a_paused_job_can_be_previewed(self):
        self.old_posts("first post " * 3)
        await self.start_job()
        await self.cmd("/fillpause 1")
        self.assertIn("1) «first post first post first post» — ✅ می‌رود", await self.cmd("/fillpreview 1"))
        await self.cmd("/pause")                                   # even the global pause (a preview only reads)
        self.assertTrue(self.state.paused)
        self.assertIn("✅ می‌رود", await self.cmd("/fillpreview 1"))

    async def test_mistakes(self):
        self.old_posts("first post " * 3)
        self.assertIn("/fillpreview @کانال_قدیمی", await self.cmd("/fillpreview"))          # the usage
        self.assertIn("/fillpreview @کانال_قدیمی", await self.cmd("/fillpreview @oldch"))
        self.assertIn("یکی هستند", await self.cmd("/fillpreview @oldch @oldch"))
        self.assertIn("پیدا نشد", await self.cmd("/fillpreview @nobody @newch"))
        self.assertIn("را نفهمیدم", await self.cmd("/fillpreview @oldch @newch banana"))
        self.assertIn("باید بین", await self.cmd("/fillpreview @oldch @newch 5000"))
        await self.start_job()
        self.assertIn("کاری با شمارهٔ 9 نیست", await self.cmd("/fillpreview 9"))
        again = await self.cmd("/fillpreview @oldch @newch")
        self.assertIn("این کار از قبل هست: پر کردن #1", again)
        self.assertIn("/fillpreview 1", again)
        self.assertEqual(len(self.state.fills), 1)

    async def test_a_preview_is_allowed_beyond_the_limit_of_jobs(self):
        self.old_posts("first post " * 3)
        for i in range(filling.MAX_FILLS):
            self.state.add_fill({"src": 1 + i, "dst": 100 + i, "state": "pause"})
        self.assertIn("حداکثر", await self.cmd("/fill @oldch @newch"))
        self.assertIn("پیش‌نمایشِ «پر کردن»", await self.cmd("/fillpreview @oldch @newch"))

    async def test_no_right_to_post_is_said_as_with_fill(self):
        self.old_posts("first post " * 3)
        self.client.perms[(NEW_ID, ME)] = Perm(admin=False)
        text = await self.cmd("/fillpreview @oldch @newch")
        self.assertIn("❌", text)
        self.assertIn("ادمین", text)

    async def test_the_old_channel_cannot_be_read_or_is_empty(self):
        self.assertIn("هیچ پیامی ندارد", await self.cmd("/fillpreview @oldch @newch"))
        self.client.fail_get = errors.ChannelPrivateError()
        self.assertIn("نتوانستم کانال قدیمی را بخوانم", await self.cmd("/fillpreview @oldch @newch"))

    async def test_only_the_owner(self):
        self.old_posts("first post " * 3)
        _, ev = await self.private_msg("/fillpreview @oldch @newch", sender=MEMBER)
        self.assertEqual(ev.replies, [])

    async def test_the_command_is_not_a_group_command(self):
        import commands
        for name in ("fillpreview", "fillhours"):
            self.assertNotIn(name, commands.GROUP_COMMANDS)
            self.assertNotIn(name, commands.ANYONE_COMMANDS)


# ================================================================== version 6: rest hours and the tip
class RestHoursTests(FillBase):
    def at(self, hour, minute=0, day=3):
        """A moment of the day in the time zone of the bot."""
        return datetime(2026, 12, day, hour, minute, tzinfo=self.g._tz()[0]).timestamp()

    async def job(self, *posts, extra="40", n=1):
        """A job of the old channel (posts 1, 2, 3 ...); with n=2 the third channel has posts 50, 51, 52 too
        (other words: equal posts would be repeats of each other in the new channel)."""
        self.old_posts(*(posts or ("one", "two", "three")))
        if n == 2:
            self.old_posts("second channel alpha story " * 2, "second channel beta story " * 2,
                           "second channel gamma story " * 2, chat=THIRD_ID, start=50)
        await self.start_job(extra)

    async def test_set_show_and_take_away(self):
        await self.job()
        self.assertIn("ساعتِ استراحت ندارد", await self.cmd("/fillhours"))
        text = await self.cmd("/fillhours 1 23:00-07:00")
        self.assertIn("✅ پر کردن #1: از 23:00 تا 07:00 استراحت می‌کند (به وقتِ Asia/Tehran)", text)
        self.assertIn("روزی 40 پست", text)
        self.assertEqual(self.state.fills[1]["rest"], "23:00-07:00")
        self.assertIn("#1: استراحت 23:00-07:00 (به وقتِ Asia/Tehran)", await self.cmd("/fillhours 1"))
        self.assertIn("ساعتِ استراحت: 23:00-07:00 (به وقتِ Asia/Tehran)", await self.cmd("/fills"))
        self.assertIn("ساعتِ استراحت برداشته شد", await self.cmd("/fillhours 1 off"))
        self.assertNotIn("rest", self.state.fills[1])
        self.assertIn("ساعتِ استراحت ندارد", await self.cmd("/fillhours 1"))

    async def test_other_ways_of_writing_it(self):
        await self.job()
        for text, want in (("/fillhours 1 23 تا 7", "23:00-07:00"), ("/fillhours 1 ۲۲:۳۰-۰۶:۰۰", "22:30-06:00"),
                           ("/fillhours 1 9:00-17:00", "09:00-17:00"), ("!ساعت پر کردن 1 21:00-05:00", "21:00-05:00")):
            await self.cmd(text)
            self.assertEqual(self.state.fills[1].get("rest"), want, text)
        for word in ("خاموش", "نه", "0", "حذف"):
            self.state.fills[1]["rest"] = "23:00-07:00"
            await self.cmd(f"/fillhours 1 {word}")
            self.assertNotIn("rest", self.state.fills[1], word)
        self.state.fills[1]["rest"] = "23:00-07:00"
        await self.cmd("!ساعت پر کردن 1 خاموش")
        self.assertNotIn("rest", self.state.fills[1])

    async def test_one_job_needs_no_number_but_several_do(self):
        await self.job()
        self.assertIn("✅ پر کردن #1", await self.cmd("/fillhours 22:00-06:00"))
        self.assertEqual(self.state.fills[1]["rest"], "22:00-06:00")
        self.assertIn("ساعتِ استراحت برداشته شد", await self.cmd("/fillhours off"))
        self.old_posts("x", chat=THIRD_ID, start=50)
        await self.start_job(old="@thirdch")
        text = await self.cmd("/fillhours 22:00-06:00")
        self.assertIn("شمارهٔ کار را بنویس", text)
        self.assertNotIn("rest", self.state.fills[1])
        self.assertNotIn("rest", self.state.fills[2])
        self.assertIn("#1:", await self.cmd("/fillhours 1 22:00-06:00"))
        self.assertNotIn("rest", self.state.fills[2])

    async def test_all_jobs_at_once(self):
        await self.job(n=2)
        await self.start_job(old="@thirdch")
        await self.cmd("/fillhours all 23:00-07:00")
        self.assertEqual([r.get("rest") for r in self.state.fills.values()], ["23:00-07:00"] * 2)
        text = await self.cmd("/fillhours")
        self.assertIn("#1: استراحت", text)
        self.assertIn("#2: استراحت", text)
        await self.cmd("!ساعت پر کردن همه خاموش")
        self.assertEqual([r.get("rest") for r in self.state.fills.values()], [None, None])

    async def test_mistakes(self):
        self.assertIn("هیچ کاری", await self.cmd("/fillhours 1 23:00-07:00"))
        await self.job()
        before = json.dumps(self.state.to_dict(), sort_keys=True)
        for line in ("/fillhours 1 25:00-07:00", "/fillhours 1 hello", "/fillhours 1 23:00-23:00", "/fillhours 1 7"):
            text = await self.cmd(line)
            self.assertIn("❌ بازه را مثل 23:00-07:00 بنویس", text, line)
        self.assertIn("کاری با شمارهٔ 7 نیست", await self.cmd("/fillhours 7 20:00-07:00"))
        self.assertEqual(json.dumps(self.state.to_dict(), sort_keys=True), before)

    async def test_it_does_not_send_inside_the_rest_hours(self):
        await self.job()
        await self.cmd("/fillhours 1 23:00-07:00")
        rec = self.state.fills[1]
        rec["next_at"] = self.at(1, 0)
        for hour, minute in ((23, 0), (23, 30), (0, 0), (3, 15), (6, 59)):
            self.assertFalse(await self.g._fill_tick(self.at(hour, minute, day=3 if hour > 12 else 4)), (hour, minute))
        self.assertEqual(self.sent_ids(), [])
        self.assertEqual(rec["next_at"], self.at(1, 0))                    # the job only waits
        self.assertTrue(await self.g._fill_tick(self.at(7, 0, day=4)))      # the window ends at 07:00
        self.assertEqual(self.sent_ids(), [1])

    async def test_a_window_inside_one_day(self):
        await self.job()
        await self.cmd("/fillhours 1 13:00-15:00")
        rec = self.state.fills[1]
        rec["next_at"] = self.at(1, 0)
        self.assertFalse(await self.g._fill_tick(self.at(13, 0)))
        self.assertFalse(await self.g._fill_tick(self.at(14, 59)))
        self.assertTrue(await self.g._fill_tick(self.at(15, 0)))

    async def test_the_pace_of_the_day_stays_the_same(self):
        await self.job()
        rec = self.state.fills[1]
        rec["next_at"] = 0.0
        self.assertTrue(await self.g._fill_tick(self.at(12, 0)))
        self.assertAlmostEqual(rec["next_at"] - self.at(12, 0), 86400 / 40, places=3)             # without a rest
        await self.cmd("/fillhours 1 23:00-07:00")                                                # 8 hours of 24
        self.assertTrue(await self.g._fill_tick(self.at(14, 0)))
        self.assertAlmostEqual(rec["next_at"] - self.at(14, 0), 86400 / 40 * 2 / 3, places=3)
        # 40 posts in the 16 hours that are left: nothing is lost from the day's number
        self.assertAlmostEqual(40 * (rec["next_at"] - self.at(14, 0)), 16 * 3600, places=1)

    async def test_a_long_rest_never_makes_it_hurry_without_limit(self):
        await self.job()
        await self.cmd("/fillhours 1 00:00-23:59")
        rec = self.state.fills[1]
        rec["next_at"] = 0.0
        moment = self.at(23, 59) + 30                                      # the only minute of the day without rest
        self.assertFalse(await self.g._fill_tick(self.at(23, 58)))
        self.assertTrue(await self.g._fill_tick(moment))
        gap = rec["next_at"] - moment
        self.assertAlmostEqual(gap, 86400 / 40 * filling.MIN_ACTIVE, places=3)

    async def test_the_list_says_when_it_rests(self):
        await self.job()
        await self.cmd("/fillhours 1 23:00-07:00")
        rec = self.state.fills[1]
        night = self.g._fill_line(1, rec, self.at(23, 30))
        self.assertIn("🌙 ساعتِ استراحت", night)
        self.assertIn("پست بعدی: بعد از پایانِ ساعتِ استراحت", night)
        rec["next_at"] = self.at(12, 0)
        day = self.g._fill_line(1, rec, self.at(12, 0))
        self.assertIn("▶️ در حال اجرا", day)
        self.assertNotIn("🌙", day)
        rec["state"] = "pause"
        self.assertIn("⏸ متوقف", self.g._fill_line(1, rec, self.at(23, 30)))

    async def test_the_clock_is_the_one_of_the_bot(self):
        await self.job()
        await self.cmd("/fillhours 1 23:00-07:00")
        rec = self.state.fills[1]
        rec["next_at"] = 0.0
        self.state.settings["tz"] = "UTC"
        self.assertIn("(به وقتِ UTC)", await self.cmd("/fillhours 1"))
        utc = lambda h, m=0: datetime(2026, 12, 3, h, m, tzinfo=timezone.utc).timestamp()   # noqa: E731
        self.assertFalse(await self.g._fill_tick(utc(23, 30)))              # 23:30 UTC rests (it is 03:00 in Tehran)
        self.assertTrue(await self.g._fill_tick(utc(12, 0)))                # noon

    async def test_a_resting_job_does_not_hold_the_other_jobs_back(self):
        await self.job(n=2)
        await self.start_job(old="@thirdch")
        await self.cmd("/fillhours 1 23:00-07:00")
        for rec in self.state.fills.values():
            rec["next_at"] = self.at(1, 0)
        self.assertTrue(await self.g._fill_tick(self.at(23, 30)))           # job 2 has no rest hours
        self.assertEqual(self.sent_ids(), [50])
        self.assertTrue(await self.g._fill_tick(self.at(8, 0, day=4)))      # then job 1 (the earlier next_at ties)
        self.assertIn(1, self.sent_ids())

    async def test_the_day_count_and_the_limit_still_work(self):
        await self.job(extra="2")
        await self.cmd("/fillhours 1 23:00-07:00")
        rec = self.state.fills[1]
        rec["next_at"] = 0.0
        self.assertTrue(await self.g._fill_tick(self.at(10, 0)))
        rec["next_at"] = 0.0
        self.assertTrue(await self.g._fill_tick(self.at(11, 0)))
        rec["next_at"] = 0.0
        self.assertFalse(await self.g._fill_tick(self.at(12, 0)))           # two a day, as asked
        self.assertEqual(self.sent_ids(), [1, 2])

    async def test_it_is_saved_and_loaded_and_old_jobs_have_none(self):
        await self.job()
        await self.cmd("/fillhours 1 23:00-07:00")
        again = State.from_json(self.state.to_json())
        self.assertEqual(again.fills[1]["rest"], "23:00-07:00")
        self.assertFalse(self.g._fill_resting({"state": "run"}, self.at(23, 30)))        # a v5 record
        self.assertFalse(self.g._fill_resting({"rest": "nonsense"}, self.at(23, 30)))     # a broken value is ignored
        self.assertAlmostEqual(self.g._fill_gap({"per_day": 40, "rest": "nonsense"}), 86400 / 40, places=3)

    async def test_only_the_owner(self):
        await self.job()
        await self.cmd("/fillhours 1 23:00-07:00", sender=MEMBER)
        self.assertNotIn("rest", self.state.fills[1])

    async def test_the_start_message_points_to_the_new_tools_and_the_separate_account(self):
        self.old_posts("one")
        text = await self.start_job()
        self.assertIn("/fillpreview 1", text)
        self.assertIn("/fillhours 1 23:00-07:00", text)
        self.assertIn("💡", text)
        self.assertIn("اکانتِ جدا", text)
        self.assertNotIn("💡", await self.cmd("/fillpreview @oldch @newch"))
        self.assertIn("/fillpreview", await self.cmd("/fill"))                                  # the usage
        self.assertIn("/fillhours", await self.cmd("/fill"))


if __name__ == "__main__":
    unittest.main()
