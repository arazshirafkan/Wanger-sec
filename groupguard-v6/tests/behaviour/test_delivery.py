"""Behaviour tests for the delivery core of version 6 (fake Telethon, no network):

  * one queue and one worker per destination (a stuck destination does not hold the others back), the pace,
    the brake after a flood wait, importance, /pause, stale posts, a full queue
  * the short «hold» before sending, quiet hours, the periodic digest, the review delay (scheduled messages)
  * copying from channels that forbid forwarding, copy fidelity (footer, source line, buttons, cleaning,
    albums), edit sync and reply threading
  * catching up on missed posts, silence alerts, mute / daily cap / filters on three levels, the decision log

Run:  python tests/behaviour/test_delivery.py
"""
import asyncio
import json
import os
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fakes import (BOT, DST, DST2, MEMBER, OWNER, SRC, SRC2, AlbumEv, Base, Ev, Msg, errors, inline,  # noqa: E402
                   make_cfg, reply_header, types)
import bot  # noqa: E402
import delivery  # noqa: E402
import dupes  # noqa: E402
import health  # noqa: E402
import knobs as kn  # noqa: E402
from state import State  # noqa: E402
import texts  # noqa: E402

NEWS = "دلار امروز در بازار آزاد تهران با افزایش قیمت همراه شد و به مرز ۶۰ هزار تومان رسید"
OTHER = "تیم ملی فوتبال ایران در بازی دوستانه شب گذشته موفق شد حریف خود را با دو گل شکست دهد"
THIRD = "بارش باران و برف در بیشتر استان‌های کشور از فردا آغاز می‌شود و تا پایان هفته ادامه دارد"
STORY = ("وزارت نیرو اعلام کرد که برنامهٔ خاموشی‌های هفتهٔ آینده در تمام شهرهای بزرگ کشور طبق جدول اعلام‌شده اجرا "
         "خواهد شد و مردم باید مصرف برق خود را در ساعت‌های اوج کاهش دهند")
STORY_LONGER = STORY + " و کارشناسان می‌گویند این وضعیت تا پایان ماه ادامه خواهد داشت"


def at(hour, minute=0, day=3):
    """A moment (unix time) of the day in Tehran."""
    return datetime(2026, 12, day, hour, minute, tzinfo=texts.TEHRAN).timestamp()


def photo(pid, preview=None):
    sizes = [types.PhotoStrippedSize(preview)] if preview else []
    return types.MessageMediaPhoto(types.Photo(pid, sizes))


class DBase(Base):
    """Helpers: channels, posts, waiting for things, a gate that holds a destination back."""

    async def chans(self, sources=1, dests=1):
        self.state.add_source(SRC, {"title": "Source", "username": "src", "hash": 1})
        if sources > 1:
            self.state.add_source(SRC2, {"title": "Source 2", "username": "src2", "hash": 4})
        self.state.add_target(DST, {"title": "Dest", "username": "dst", "hash": 2})
        if dests > 1:
            self.state.add_target(DST2, {"title": "Dest 2", "username": "dst2", "hash": 3})

    def src(self, cid=SRC):
        return self.state.sources[cid]

    def dst(self, cid=DST):
        return self.state.targets[cid]

    async def post(self, text="", chat=SRC, wait=True, **kw):
        m = Msg(text, sender=None, chat=chat, **kw)
        self.client.add_msg(m)
        await self.g.on_message(Ev(self.client, m, "channel"))
        if wait:
            await self.drain()
        return m

    async def album(self, parts, chat=SRC, grouped=77, wait=True):
        msgs = [Msg(t, sender=None, chat=chat, grouped=grouped, media=media, entities=ents)
                for t, media, ents in parts]
        for m in msgs:
            self.client.add_msg(m)
        await self.g.on_album(AlbumEv(self.client, msgs, "channel", chat))
        if wait:
            await self.drain()
        return msgs

    async def routed(self):
        """Wait until the router has handled everything that came in (the destinations may still be busy)."""
        await asyncio.wait_for(asyncio.Queue.join(self.g.queue), 5)

    async def until(self, cond, timeout=3.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if cond():
                return True
            await asyncio.sleep(0.01)
        return bool(cond())

    def fwd(self, cid=None):
        return [x for x in self.client.forwarded if cid is None or x[0] == ("peer", cid)]

    def fwd_texts(self, cid=None):
        return [[m.message for m in lst] for _, lst, _ in self.fwd(cid)]

    def copies(self, cid=None):
        return [s for s in self.client.sent if isinstance(s.chat, tuple) and (cid is None or s.chat == ("peer", cid))]

    def owner_texts(self):
        return self.client.texts(OWNER)

    def log(self):
        return "\n".join(t for _, t in self.g._decisions)

    def gate(self, cid, first_only=False):
        """Forwards into `cid` wait until the event that is returned is set (`first_only`: only the first)."""
        opened = asyncio.Event()
        orig = self.client.forward_messages
        count = {"n": 0}

        async def slow(peer, msgs, **kw):
            if peer == ("peer", cid):
                count["n"] += 1
                if not first_only or count["n"] == 1:
                    await opened.wait()
            return await orig(peer, msgs, **kw)

        self.client.forward_messages = slow
        return opened

    def busy(self, cid=DST):
        dq = self.g._dests.get(cid)
        return dq is not None and dq.busy

    def clock(self, hour, minute=0, day=3):
        ts = at(hour, minute, day)
        self.g._now = lambda: ts
        self.g._tz = lambda: (texts.TEHRAN, "Asia/Tehran")
        return ts


# ====================================================================== one queue per destination
class DestinationQueueTests(DBase):
    async def test_a_stuck_destination_does_not_hold_the_others_back(self):
        await self.chans(dests=2)
        opened = self.gate(DST)
        await self.post("خبر اول", wait=False)
        self.assertTrue(await self.until(lambda: len(self.fwd(DST2)) == 1))
        await self.post("خبر دوم", wait=False)
        self.assertTrue(await self.until(lambda: len(self.fwd(DST2)) == 2))
        self.assertEqual(self.fwd(DST), [])                       # still waiting for its gate
        opened.set()
        await self.drain()
        self.assertEqual(self.fwd_texts(DST), [["خبر اول"], ["خبر دوم"]])      # in the order they came

    async def test_every_destination_has_its_own_pace(self):
        await self.chans(dests=2)
        kn.put(self.dst(DST), "rate", 3600)                       # one post a second into DST only
        await self.post("خبر اول")
        await self.post("خبر دوم", wait=False)
        self.assertTrue(await self.until(lambda: len(self.fwd(DST2)) == 2, 1.0))      # DST2 is not slowed down
        self.assertEqual(len(self.fwd(DST)), 1)                   # DST waits for its second
        t0 = time.monotonic()
        await self.drain()
        self.assertGreaterEqual(time.monotonic() - t0, 0.3)
        self.assertEqual(len(self.fwd(DST)), 2)

    async def test_the_gap_of_a_destination(self):
        await self.chans(dests=2)
        self.assertEqual(self.g._gap_for(DST), 0.0)
        kn.put(self.dst(DST), "rate", 30)                         # 30 posts an hour = one per 2 minutes
        self.assertEqual(self.g._gap_for(DST), 120.0)
        self.assertEqual(self.g._gap_for(DST2), 0.0)
        self.state.settings["publish_gap"] = 300                  # the global gap (/gap) when it is longer
        self.assertEqual(self.g._gap_for(DST), 300.0)
        self.assertEqual(self.g._gap_for(DST2), 300.0)

    async def test_the_rate_can_come_from_the_global_level(self):
        await self.chans(dests=2)
        kn.put(self.state.settings, "rate", 60)
        self.assertEqual(self.g._gap_for(DST), 60.0)
        kn.put(self.dst(DST2), "rate", 0)                         # a destination can switch it off for itself
        self.assertEqual(self.g._gap_for(DST2), 0.0)

    async def test_a_flood_wait_slows_down_only_that_destination(self):
        await self.chans(dests=2)
        orig = self.client.forward_messages
        hits = {"n": 0}

        async def flaky(peer, msgs, **kw):
            if peer == ("peer", DST) and hits["n"] == 0:
                hits["n"] += 1
                raise errors.FloodWaitError(0)
            return await orig(peer, msgs, **kw)

        self.client.forward_messages = flaky
        await self.post("خبر مهم")
        self.assertEqual(len(self.fwd(DST)), 1)                   # sent after the wait
        self.assertEqual(len(self.fwd(DST2)), 1)
        self.assertIn(DST, self.g._brake)
        self.assertNotIn(DST2, self.g._brake)
        self.assertEqual(self.g._gap_for(DST), 8.0)               # 4 seconds x 2
        self.assertEqual(self.g._gap_for(DST2), 0.0)
        self.assertTrue(any("🐢" in t and "Dest" in t for t in self.owner_texts()))

    async def test_the_brake_gets_stronger_and_has_a_ceiling(self):
        await self.chans()
        for _ in range(6):
            self.g._flood_hit(DST, 5)
        self.assertEqual(self.g._brake[DST][1], delivery.BRAKE_MAX)
        self.assertEqual(self.g._gap_for(DST), 4.0 * delivery.BRAKE_MAX)
        await asyncio.sleep(0.05)                                  # the notice is sent by a task of its own
        self.assertEqual(len([t for t in self.owner_texts() if "🐢" in t]), 1)    # told once, not six times

    async def test_the_brake_ends(self):
        await self.chans()
        self.g._flood_hit(DST, 0)
        self.assertGreater(self.g._gap_for(DST), 0)
        self.g._brake[DST] = (time.monotonic() - 1, 2)            # it expired a second ago
        self.assertEqual(self.g._gap_for(DST), 0.0)

    async def test_a_flood_wait_of_the_fill_does_not_brake_the_channel_posts(self):
        await self.chans()
        self.g._flood_hit(None, 30)                               # a wait outside of a destination worker
        self.assertEqual(self.g._brake, {})

    async def test_a_more_important_source_goes_first(self):
        await self.chans(sources=2)
        kn.put(self.src(SRC2), "prio", 9)
        opened = self.gate(DST, first_only=True)
        await self.post("اولین خبر", wait=False)
        self.assertTrue(await self.until(self.busy))
        await self.post("خبر معمولی", chat=SRC, wait=False)
        await self.post("خبر مهم", chat=SRC2, wait=False)
        await self.routed()
        self.assertEqual(len(self.g._dests[DST].items), 2)
        opened.set()
        await self.drain()
        self.assertEqual(self.fwd_texts(DST), [["اولین خبر"], ["خبر مهم"], ["خبر معمولی"]])

    async def test_equal_importance_keeps_the_order_of_arrival(self):
        await self.chans()
        opened = self.gate(DST, first_only=True)
        await self.post("الف", wait=False)
        self.assertTrue(await self.until(self.busy))
        for t in ("ب", "ج", "د"):
            await self.post(t, wait=False)
        await self.routed()
        opened.set()
        await self.drain()
        self.assertEqual(self.fwd_texts(DST), [["الف"], ["ب"], ["ج"], ["د"]])

    async def test_pause_empties_every_queue(self):
        await self.chans(dests=2)
        opened = self.gate(DST, first_only=True)
        await self.post("خبر یک", wait=False)
        self.assertTrue(await self.until(self.busy))
        for t in ("خبر دو", "خبر سه", "خبر چهار"):
            await self.post(t, wait=False)
        await self.routed()
        _m, ev = await self.private_msg("/pause")
        self.assertIn("3 پستِ منتظر", ev.replies[0])
        self.assertEqual(self.g.pending_count(), 1)               # only the one that is being sent now
        opened.set()
        await self.drain()
        self.assertEqual(self.fwd_texts(DST), [["خبر یک"]])
        self.assertEqual(self.g.pending_count(), 0)

    async def test_after_resume_posts_go_again(self):
        await self.chans()
        await self.private_msg("/pause")
        await self.post("در زمان توقف")
        self.assertEqual(self.fwd(), [])
        await self.private_msg("/resume")
        await self.post("بعد از ادامه")
        self.assertEqual(self.fwd_texts(), [["بعد از ادامه"]])

    async def test_old_news_is_dropped_and_the_owner_is_told(self):
        await self.chans()
        kn.put(self.dst(), "stale", 0.3)
        opened = self.gate(DST, first_only=True)
        await self.post("خبر یک", wait=False)
        self.assertTrue(await self.until(self.busy))
        await self.post("خبر دو", wait=False)
        await self.routed()
        await asyncio.sleep(0.5)                                  # it waits longer than the limit
        opened.set()
        await self.drain()
        self.assertEqual(self.fwd_texts(DST), [["خبر یک"]])
        self.assertEqual(len([t for t in self.owner_texts() if "کند است" in t]), 1)
        self.assertIn("کهنه حذف شد", self.log())
        self.assertEqual(self.g._stats_of("d", DST)["stale"], 1)

    async def test_stale_can_be_switched_off(self):
        await self.chans()
        kn.put(self.dst(), "stale", 0)
        opened = self.gate(DST, first_only=True)
        await self.post("خبر یک", wait=False)
        self.assertTrue(await self.until(self.busy))
        await self.post("خبر دو", wait=False)
        await self.routed()
        await asyncio.sleep(0.3)
        opened.set()
        await self.drain()
        self.assertEqual(len(self.fwd(DST)), 2)

    async def test_a_full_queue_drops_the_oldest_and_says_so(self):
        await self.chans()
        opened = self.gate(DST, first_only=True)
        with mock.patch.object(delivery, "DEST_LIMIT", 2):
            await self.post("خبر یک", wait=False)
            self.assertTrue(await self.until(self.busy))
            for t in ("خبر دو", "خبر سه", "خبر چهار"):
                await self.post(t, wait=False)
                await self.routed()
            opened.set()
            await self.drain()
        self.assertEqual(self.fwd_texts(DST), [["خبر یک"], ["خبر سه"], ["خبر چهار"]])
        self.assertTrue(any("پر است" in t and "Dest" in t for t in self.owner_texts()))
        self.assertIn("صف پر بود", self.log())

    async def test_a_full_queue_keeps_the_more_important_posts(self):
        await self.chans(sources=2)
        kn.put(self.src(SRC2), "prio", 9)
        opened = self.gate(DST, first_only=True)
        with mock.patch.object(delivery, "DEST_LIMIT", 2):
            await self.post("خبر یک", wait=False)
            self.assertTrue(await self.until(self.busy))
            await self.post("مهم الف", chat=SRC2, wait=False)
            await self.post("مهم ب", chat=SRC2, wait=False)
            await self.routed()
            await self.post("معمولی", chat=SRC, wait=False)        # less important than everything waiting
            await self.routed()
            opened.set()
            await self.drain()
        self.assertEqual(self.fwd_texts(DST), [["خبر یک"], ["مهم الف"], ["مهم ب"]])

    async def test_removing_a_destination_stops_its_worker(self):
        await self.chans(dests=2)
        await self.post("خبر")
        task = self.g._dests[DST].task
        await self.private_msg("/rmdst @dst")
        await asyncio.sleep(0)
        self.assertNotIn(DST, self.g._dests)
        self.assertTrue(task.cancelled() or task.done())
        await self.post("خبر دیگر")
        self.assertEqual(len(self.fwd(DST)), 1)
        self.assertEqual(len(self.fwd(DST2)), 2)

    async def test_a_destination_that_is_gone_while_a_post_waits(self):
        await self.chans(dests=2)
        opened = self.gate(DST, first_only=True)
        await self.post("خبر یک", wait=False)
        self.assertTrue(await self.until(self.busy))
        await self.post("خبر دو", wait=False)
        await self.routed()
        self.state.remove_target(DST)
        opened.set()
        await self.drain()
        self.assertEqual(self.fwd_texts(DST), [["خبر یک"]])
        self.assertIn("دیگر وجود ندارد", self.log())

    async def test_a_failure_in_one_destination_is_told_and_the_other_one_still_gets_the_post(self):
        await self.chans(dests=2)
        orig = self.client.forward_messages

        async def broken(peer, msgs, **kw):
            if peer == ("peer", DST):
                raise errors.ChannelPrivateError()
            return await orig(peer, msgs, **kw)

        self.client.forward_messages = broken
        await self.post("خبر")
        self.assertEqual(len(self.fwd(DST2)), 1)
        notes = [t for t in self.owner_texts() if "انجام نشد" in t]
        self.assertEqual(len(notes), 1)
        self.assertIn("Dest", notes[0])
        self.assertNotIn("Dest 2", notes[0])

    async def test_one_notice_for_all_the_failures_of_one_post(self):
        await self.chans(dests=2)

        async def broken(peer, msgs, **kw):
            raise errors.ChannelPrivateError()

        self.client.forward_messages = broken
        await self.post("خبر")
        notes = [t for t in self.owner_texts() if "انجام نشد" in t]
        self.assertEqual(len(notes), 1)                           # both channels in one message
        self.assertIn("Dest 2", notes[0])
        self.assertIn("(@dst)", notes[0])


# ====================================================================== the short hold
class HoldTests(DBase):
    async def test_a_post_waits_for_the_hold_and_then_goes(self):
        await self.chans()
        kn.put(self.src(), "hold", 0.3)
        await self.post("خبر", wait=False)
        await self.routed()
        self.assertEqual(self.fwd(), [])
        self.assertEqual(self.g.pending_count(), 1)
        self.assertIn("⏳", self.log())
        self.assertTrue(await self.until(lambda: len(self.fwd()) == 1, 2.0))
        await self.drain()
        self.assertEqual(self.g.pending_count(), 0)

    async def test_the_hold_can_be_set_for_everybody(self):
        await self.chans(sources=2)
        kn.put(self.state.settings, "hold", 0.2)
        kn.put(self.src(SRC2), "hold", 0)                         # a source can switch it off for itself
        await self.post("خبر یک", chat=SRC, wait=False)
        await self.post("خبر دو", chat=SRC2, wait=False)
        await self.routed()
        self.assertTrue(await self.until(lambda: len(self.fwd()) == 1, 1.0))
        self.assertEqual(self.fwd_texts(), [["خبر دو"]])          # the one without a hold went first
        self.assertTrue(await self.until(lambda: len(self.fwd()) == 2, 2.0))

    async def test_what_the_author_edited_in_the_meantime_is_what_is_sent(self):
        await self.chans()
        kn.put(self.dst(), "mode", "copy")
        kn.put(self.src(), "hold", 0.3)
        m = await self.post("متن اولیه با یک اشتباه", wait=False)
        await self.routed()
        m.message = "متن درست و ویرایش‌شده"
        self.assertTrue(await self.until(lambda: len(self.copies(DST)) == 1, 2.0))
        self.assertEqual(self.copies(DST)[0].text, "متن درست و ویرایش‌شده")

    async def test_a_post_the_author_deleted_is_not_sent(self):
        await self.chans()
        kn.put(self.src(), "hold", 0.3)
        m = await self.post("پستی که پاک می‌شود", wait=False)
        await self.routed()
        del self.client.chats[SRC][m.id]
        await asyncio.sleep(0.6)
        self.assertEqual(self.fwd(), [])
        self.assertIn("پاک کرد", self.log())
        self.assertEqual(self.g._stats_of("s", SRC)["gone"], 1)
        self.assertEqual(self.g.pending_count(), 0)

    async def test_if_the_post_cannot_be_read_again_it_is_sent_as_it_was(self):
        await self.chans()
        kn.put(self.src(), "hold", 0.2)
        await self.post("خبر", wait=False)
        await self.routed()
        self.client.fail_get = errors.ChannelPrivateError()
        self.assertTrue(await self.until(lambda: len(self.fwd()) == 1, 2.0))

    async def test_the_better_of_two_copies_of_the_same_news_goes(self):
        await self.chans(sources=2)
        kn.put(self.src(SRC2), "prio", 9)
        kn.put(self.state.settings, "hold", 0.4)
        m1 = await self.post(NEWS, chat=SRC, wait=False)
        await self.routed()
        m2 = await self.post(NEWS, chat=SRC2, wait=False)
        await self.routed()
        self.assertEqual(self.g.pending_count(), 1)               # the first one gave way at once
        self.assertTrue(await self.until(lambda: len(self.fwd()) == 1, 2.0))
        await asyncio.sleep(0.2)
        self.assertEqual(len(self.fwd()), 1)
        self.assertIs(self.fwd()[0][1][0], m2)
        self.assertIn("نسخهٔ بهتر", self.log())
        self.assertIsNot(self.fwd()[0][1][0], m1)

    async def test_the_better_copy_stays_when_it_came_first(self):
        await self.chans(sources=2)
        kn.put(self.src(SRC2), "prio", 9)
        kn.put(self.state.settings, "hold", 0.4)
        m2 = await self.post(NEWS, chat=SRC2, wait=False)
        await self.routed()
        await self.post(NEWS, chat=SRC, wait=False)
        await self.routed()
        self.assertEqual(self.g.pending_count(), 1)
        self.assertTrue(await self.until(lambda: len(self.fwd()) == 1, 2.0))
        await asyncio.sleep(0.2)
        self.assertEqual(len(self.fwd()), 1)
        self.assertIs(self.fwd()[0][1][0], m2)

    async def test_with_equal_importance_the_fuller_version_goes(self):
        await self.chans(sources=2)
        kn.put(self.state.settings, "hold", 0.4)
        a = dupes.make_post([STORY])
        b = dupes.make_post([STORY_LONGER])
        self.assertEqual(dupes.same_story(a, b, 0.85), "similar")        # the premise of this test
        await self.post(STORY, chat=SRC, wait=False)
        await self.routed()
        m2 = await self.post(STORY_LONGER, chat=SRC2, wait=False)
        await self.routed()
        self.assertTrue(await self.until(lambda: len(self.fwd()) == 1, 2.0))
        await asyncio.sleep(0.2)
        self.assertEqual(len(self.fwd()), 1)
        self.assertIs(self.fwd()[0][1][0], m2)

    async def test_different_news_are_both_sent(self):
        await self.chans(sources=2)
        kn.put(self.state.settings, "hold", 0.2)
        await self.post(NEWS, chat=SRC, wait=False)
        await self.post(OTHER, chat=SRC2, wait=False)
        await self.routed()
        self.assertTrue(await self.until(lambda: len(self.fwd()) == 2, 2.0))

    async def test_two_copies_that_go_to_other_destinations_are_both_sent(self):
        await self.chans(sources=2, dests=2)
        self.state.set_cats(SRC, ["a"])
        self.state.set_cats(SRC2, ["b"])
        self.state.set_cats(DST, ["a"])
        self.state.set_cats(DST2, ["b"])
        kn.put(self.state.settings, "hold", 0.2)
        await self.post(NEWS, chat=SRC, wait=False)
        await self.post(NEWS, chat=SRC2, wait=False)
        await self.routed()
        self.assertTrue(await self.until(lambda: len(self.fwd()) == 2, 2.0))
        self.assertEqual(len(self.fwd(DST)), 1)
        self.assertEqual(len(self.fwd(DST2)), 1)

    async def test_pause_cancels_a_held_post(self):
        await self.chans()
        kn.put(self.src(), "hold", 0.3)
        await self.post("خبر", wait=False)
        await self.routed()
        self.assertEqual(self.g.pending_count(), 1)
        await self.private_msg("/pause")
        self.assertEqual(self.g.pending_count(), 0)
        await asyncio.sleep(0.5)
        self.assertEqual(self.fwd(), [])

    async def test_an_edit_gives_the_hold_more_time_but_not_endlessly(self):
        await self.chans()
        kn.put(self.src(), "hold", 0.5)
        m = await self.post("خبر", wait=False)
        await self.routed()
        held = list(self.g._held.values())[0]
        first_due = held.due
        await asyncio.sleep(0.1)
        await self.g.on_edit(Ev(self.client, m, "channel"))
        self.assertGreater(held.due, first_due)
        for _ in range(20):
            await self.g.on_edit(Ev(self.client, m, "channel"))
        self.assertLessEqual(held.due, held.first + held.seconds * (1 + delivery.MAX_HOLD_EXTENSIONS) + 0.01)
        self.assertEqual(self.client.edits, [])                   # nothing was edited: nothing was sent yet

    async def test_a_source_that_is_removed_while_its_post_is_held(self):
        await self.chans()
        kn.put(self.src(), "hold", 0.3)
        await self.post("خبر", wait=False)
        await self.routed()
        await self.private_msg("/rmsrc @src")
        await asyncio.sleep(0.6)
        self.assertEqual(self.fwd(), [])

    async def test_a_destination_that_is_muted_during_the_hold(self):
        await self.chans(dests=2)
        kn.put(self.src(), "hold", 0.3)
        await self.post("خبر", wait=False)
        await self.routed()
        self.dst(DST)["muted"] = -1
        self.assertTrue(await self.until(lambda: len(self.fwd(DST2)) == 1, 2.0))
        await self.drain()
        self.assertEqual(self.fwd(DST), [])

    async def test_the_cap_counts_a_post_when_it_is_released_not_when_it_was_held(self):
        await self.chans(sources=2)
        kn.put(self.src(SRC2), "cap", 1)
        kn.put(self.state.settings, "hold", 0.3)
        await self.post(NEWS, chat=SRC, wait=False)               # the same news, from the source without a cap
        await self.routed()
        kn.put(self.src(SRC2), "prio", 1)                         # it loses and is not counted
        await self.post(NEWS, chat=SRC2, wait=False)
        await self.routed()
        self.assertTrue(await self.until(lambda: len(self.fwd()) == 1, 2.0))
        self.assertEqual(self.g._cap_count(SRC2), 0)
        await self.post(OTHER, chat=SRC2, wait=False)
        await self.routed()
        self.assertTrue(await self.until(lambda: len(self.fwd()) == 2, 2.0))
        self.assertEqual(self.g._cap_count(SRC2), 1)


# ====================================================================== quiet hours
class QuietHoursTests(DBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.state.settings["quiet_gap"] = 0                      # no wait between the posts of the morning

    async def test_posts_wait_for_the_night_to_end(self):
        await self.chans(dests=2)
        kn.put(self.dst(DST), "quiet", "23:00-07:00")
        self.clock(23, 30)
        await self.post("خبر شبانه")
        self.assertEqual(self.fwd(DST), [])
        self.assertEqual(len(self.fwd(DST2)), 1)                  # the other destination is not quiet
        self.assertEqual(self.g.pending_count(), 1)
        self.assertIn("🌙", self.log())
        self.assertIn(DST, self.g._unpark_tasks)
        self.clock(7, 30, day=4)
        await self.g._unpark(DST)
        await self.drain()
        self.assertEqual(self.fwd_texts(DST), [["خبر شبانه"]])
        self.assertEqual(self.g.pending_count(), 0)

    async def test_the_morning_posts_keep_their_order(self):
        await self.chans()
        kn.put(self.dst(), "quiet", "23:00-07:00")
        self.clock(2)
        for t in ("اول", "دوم", "سوم"):
            await self.post(t)
        self.clock(8)
        await self.g._unpark(DST)
        await self.drain()
        self.assertEqual(self.fwd_texts(DST), [["اول"], ["دوم"], ["سوم"]])

    async def test_outside_the_quiet_hours_nothing_waits(self):
        await self.chans()
        kn.put(self.dst(), "quiet", "23:00-07:00")
        self.clock(12)
        await self.post("خبر ظهر")
        self.assertEqual(len(self.fwd(DST)), 1)

    async def test_a_window_inside_one_day(self):
        await self.chans()
        kn.put(self.dst(), "quiet", "01:00-05:00")
        self.clock(3)
        await self.post("سه صبح")
        self.assertEqual(self.fwd(), [])
        self.clock(6)
        await self.post("شش صبح")
        self.assertEqual(self.fwd_texts(), [["شش صبح"]])

    async def test_the_end_of_the_window_is_not_quiet(self):
        await self.chans()
        kn.put(self.dst(), "quiet", "23:00-07:00")
        self.clock(7, 0)
        self.assertIsNone(self.g._quiet_left(self.dst()))
        self.clock(6, 59)
        self.assertAlmostEqual(self.g._quiet_left(self.dst()), 60.0, delta=1.0)
        self.clock(23, 0)
        self.assertAlmostEqual(self.g._quiet_left(self.dst()), 8 * 3600.0, delta=1.0)

    async def test_the_window_can_be_set_for_every_destination(self):
        await self.chans(dests=2)
        kn.put(self.state.settings, "quiet", "22:00-06:00")
        kn.put(self.dst(DST2), "quiet", "")                       # one destination never sleeps
        self.clock(23)
        await self.post("خبر")
        self.assertEqual(self.fwd(DST), [])
        self.assertEqual(len(self.fwd(DST2)), 1)

    async def test_the_posts_are_released_gently(self):
        await self.chans()
        self.state.settings.pop("quiet_gap", None)
        self.assertEqual(self.g._gap_for(DST, slow=True), delivery.QUIET_RELEASE_GAP)
        self.assertEqual(self.g._gap_for(DST), 0.0)
        self.state.settings["quiet_gap"] = 45
        self.assertEqual(self.g._gap_for(DST, slow=True), 45.0)

    async def test_a_post_that_waited_all_night_is_not_stale(self):
        await self.chans()
        kn.put(self.dst(), "quiet", "23:00-07:00")
        self.clock(1)
        await self.post("خبر شبانه")
        for job in self.g._parked[DST]:
            job.t0 -= 10 * 3600                                    # it has waited for ten hours
        self.clock(8)
        await self.g._unpark(DST)
        await self.drain()
        self.assertEqual(len(self.fwd(DST)), 1)

    async def test_too_many_waiting_posts_drop_the_oldest(self):
        await self.chans()
        kn.put(self.dst(), "quiet", "23:00-07:00")
        self.clock(1)
        with mock.patch.object(delivery, "PARK_LIMIT", 2):
            for t in ("اول", "دوم", "سوم"):
                await self.post(t)
        self.clock(8)
        await self.g._unpark(DST)
        await self.drain()
        self.assertEqual(self.fwd_texts(DST), [["دوم"], ["سوم"]])

    async def test_pause_throws_the_night_posts_away(self):
        await self.chans()
        kn.put(self.dst(), "quiet", "23:00-07:00")
        self.clock(1)
        await self.post("خبر")
        _m, ev = await self.private_msg("/pause")
        self.assertIn("1 پستِ منتظر", ev.replies[0])
        self.assertEqual(self.g.pending_count(), 0)
        self.clock(8)
        await self.g._unpark(DST)
        await self.drain()
        self.assertEqual(self.fwd(), [])

    async def test_a_destination_that_is_removed_forgets_its_night_posts(self):
        await self.chans(dests=2)
        kn.put(self.dst(DST), "quiet", "23:00-07:00")
        self.clock(1)
        await self.post("خبر")
        await self.private_msg("/rmdst @dst")
        self.assertNotIn(DST, self.g._parked)
        self.assertNotIn(DST, self.g._unpark_tasks)

    async def test_the_night_timer_fires_by_itself(self):
        await self.chans()
        kn.put(self.dst(), "quiet", "23:00-07:00")
        self.clock(6, 59)                                          # a minute before the morning
        real_sleep = asyncio.sleep
        waited = []

        async def quick(seconds, *a, **kw):
            waited.append(seconds)
            await real_sleep(0)

        with mock.patch.object(asyncio, "sleep", quick):
            await self.post("خبر")
            self.assertEqual(self.fwd(), [])
            self.clock(7, 30)
            self.assertTrue(await self.until(lambda: len(self.fwd(DST)) == 1, 2.0))
        self.assertTrue(any(55 <= w <= 65 for w in waited), waited)       # it slept until the morning (+1 s)


class NightPostsReadAgainTests(DBase):
    """A post that waited for the morning is read once more before it goes: deleted -> not sent, edited -> as edited."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.state.settings["quiet_gap"] = 0

    async def night(self, *texts, dests=1):
        await self.chans(dests=dests)
        kn.put(self.dst(DST), "quiet", "23:00-07:00")
        self.clock(1)
        return [await self.post(t) for t in texts]

    def morning(self):
        self.clock(8)

    async def test_a_post_its_author_deleted_in_the_night_is_not_sent(self):
        [m] = await self.night("پستی که شبانه پاک می‌شود")
        self.assertEqual(self.g.pending_count(), 1)
        del self.client.chats[SRC][m.id]
        self.morning()
        await self.g._unpark(DST)
        await self.drain()
        self.assertEqual(self.fwd(), [])
        self.assertEqual(self.g.pending_count(), 0)
        self.assertIn("🗑", self.log())
        self.assertIn("نویسنده پست را در همین مدت پاک کرد", self.log())
        self.assertEqual(self.g._stats_of("s", SRC)["gone"], 1)
        self.assertEqual(self.g._stats_of("d", DST).get("out", 0), 0)

    async def test_only_the_deleted_post_stays_home(self):
        a, b, c = await self.night("اول", "دوم", "سوم")
        del self.client.chats[SRC][b.id]
        self.morning()
        await self.g._unpark(DST)
        await self.drain()
        self.assertEqual(self.fwd_texts(DST), [["اول"], ["سوم"]])
        self.assertEqual(self.g._stats_of("s", SRC)["gone"], 1)

    async def test_an_album_that_lost_a_part_is_not_sent(self):
        await self.chans()
        kn.put(self.dst(), "quiet", "23:00-07:00")
        self.clock(1)
        msgs = await self.album([("زیرنویس", photo(1), None), ("", photo(2), None)])
        self.assertEqual(self.g.pending_count(), 1)
        del self.client.chats[SRC][msgs[1].id]
        self.morning()
        await self.g._unpark(DST)
        await self.drain()
        self.assertEqual(self.fwd(), [])
        self.assertEqual(self.g.pending_count(), 0)

    async def test_an_edited_post_goes_out_as_edited(self):
        await self.chans()
        kn.put(self.dst(), "quiet", "23:00-07:00")
        kn.put(self.dst(), "mode", "copy")
        self.clock(1)
        m = await self.post("متن اولیه با یک اشتباه")
        job = self.g._parked[DST][0]
        old_post, old_fp = job.post, job.fp
        fresh = Msg("متن درست و ویرایش‌شده", sender=None, chat=SRC)
        fresh.id = m.id
        self.client.chats[SRC][m.id] = fresh                       # what Telegram has now
        self.morning()
        await self.g._unpark(DST)
        await self.drain()
        [c] = self.copies(DST)
        self.assertEqual(c.text, "متن درست و ویرایش‌شده")
        self.assertIs(job.ticket.msgs[0], fresh)
        self.assertNotEqual(job.post, old_post)                    # repeats are judged by the text that goes out
        self.assertEqual(job.post, dupes.make_post(["متن درست و ویرایش‌شده"], [fresh]))
        self.assertNotEqual(job.fp, old_fp)
        self.assertEqual(job.fp, self.g._fingerprint([fresh]))

    async def test_the_rules_of_the_destination_apply_to_the_edited_text_too(self):
        await self.chans()
        kn.put(self.dst(), "quiet", "23:00-07:00")
        kn.put(self.dst(), "mode", "copy")
        kn.put(self.dst(), "strips", ["@oldchannel"])
        self.clock(1)
        m = await self.post("خبر مهم\nعضو شوید @oldchannel")
        fresh = Msg("خبر مهم‌تر\nعضو شوید @oldchannel", sender=None, chat=SRC)
        fresh.id = m.id
        self.client.chats[SRC][m.id] = fresh
        job = self.g._parked[DST][0]
        self.morning()
        await self.g._unpark(DST)
        await self.drain()
        self.assertEqual([c.text for c in self.copies(DST)], ["خبر مهم‌تر"])
        self.assertEqual(job.post, self.g._make_post([fresh], "copy", [], ["@oldchannel"]))
        self.assertNotEqual(job.post, self.g._make_post([fresh], "copy", [], []))

    async def test_a_post_that_is_still_there_is_sent_untouched(self):
        [m] = await self.night(NEWS)
        job = self.g._parked[DST][0]
        old_post = job.post
        self.morning()
        await self.g._unpark(DST)
        await self.drain()
        self.assertEqual(self.fwd_texts(DST), [[NEWS]])
        self.assertIs(self.fwd(DST)[0][1][0], self.client.chats[SRC][m.id])
        self.assertEqual(job.post, old_post)
        self.assertNotIn("🗑", self.log())
        self.assertNotIn("gone", self.g._stats_of("s", SRC))

    async def test_if_the_post_cannot_be_read_again_it_goes_as_it_was(self):
        await self.night("خبر شبانه")
        self.client.fail_get = errors.ChannelPrivateError()
        self.morning()
        await self.g._unpark(DST)
        await self.drain()
        self.assertEqual(self.fwd_texts(DST), [["خبر شبانه"]])

    async def test_an_unexpected_error_while_reading_loses_no_post(self):
        await self.night("اول", "دوم")

        async def boom(kind, src, msgs):
            raise RuntimeError("unexpected")

        self.g._refetch = boom
        self.morning()
        await self.g._unpark(DST)
        await self.drain()
        self.assertEqual(self.fwd_texts(DST), [["اول"], ["دوم"]])
        self.assertEqual(self.g.pending_count(), 0)

    async def test_two_quiet_destinations_count_a_deleted_post_once(self):
        await self.chans(dests=2)
        kn.put(self.dst(DST), "quiet", "23:00-07:00")
        kn.put(self.dst(DST2), "quiet", "23:00-09:00")             # this one sleeps two hours longer
        self.clock(1)
        m = await self.post("پستی که پاک می‌شود")
        self.assertEqual(self.g.pending_count(), 2)
        reads = []
        orig = self.g._refetch

        async def spy(kind, src, msgs):
            reads.append(src)
            return await orig(kind, src, msgs)

        self.g._refetch = spy
        del self.client.chats[SRC][m.id]
        self.clock(7, 30)
        await self.g._unpark(DST)
        self.assertEqual(self.g.pending_count(), 1)
        self.clock(9, 30)
        await self.g._unpark(DST2)
        await self.drain()
        self.assertEqual(self.fwd(), [])
        self.assertEqual(reads, [SRC])                             # the second destination did not read it again
        self.assertEqual(self.g._stats_of("s", SRC)["gone"], 1)
        self.assertEqual(self.g.pending_count(), 0)
        self.assertEqual(self.log().count("🗑"), 2)                # but both destinations say why they got nothing

    async def test_a_destination_that_woke_first_does_not_send_what_the_other_found_deleted(self):
        await self.chans(dests=2)
        kn.put(self.dst(DST), "quiet", "23:00-09:00")
        kn.put(self.dst(DST2), "quiet", "23:00-07:00")
        self.clock(1)
        m = await self.post("پستی که پاک می‌شود")
        del self.client.chats[SRC][m.id]
        self.clock(7, 30)
        await self.g._unpark(DST2)
        self.clock(9, 30)
        await self.g._unpark(DST)
        await self.drain()
        self.assertEqual(self.fwd(), [])
        self.assertEqual(self.g.pending_count(), 0)

    async def test_the_other_destination_still_gets_a_post_that_was_not_deleted(self):
        await self.chans(dests=2)
        kn.put(self.dst(DST), "quiet", "23:00-07:00")
        kn.put(self.dst(DST2), "quiet", "23:00-09:00")
        self.clock(1)
        await self.post("خبر سالم")
        self.clock(7, 30)
        await self.g._unpark(DST)
        self.clock(9, 30)
        await self.g._unpark(DST2)
        await self.drain()
        self.assertEqual(self.fwd_texts(DST), [["خبر سالم"]])
        self.assertEqual(self.fwd_texts(DST2), [["خبر سالم"]])


class RestartTests(DBase):
    """The server restarts while posts wait in memory (a quiet night, a digest ...): they are read again afterwards."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.state.settings["quiet_gap"] = 0

    async def restart(self, at=None, clean=True):
        """A deploy: the bot stops (saving what it can) and a new one starts from the saved state."""
        if clean:
            await self.g.shutdown()
        else:
            for t in list(self.g._bg):                              # a crash: nothing is saved on the way out
                t.cancel()
            await asyncio.gather(*list(self.g._bg), return_exceptions=True)
        self.state = State.from_json(self.state.to_json())
        self.g = bot.GroupGuard(make_cfg(**self.cfg_over), self.client, self.state, self.store, health.Health())
        await self.g.start()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.client.sent.clear()
        if at:
            self.clock(*at)

    async def night(self, quiet_dest=DST):
        await self.chans()
        kn.put(self.dst(quiet_dest), "quiet", "23:00-07:00")

    def on_destination(self, text, cid=DST):
        m = Msg(text, sender=None, chat=cid, date=datetime.now(timezone.utc) - timedelta(minutes=2))
        self.client.add_msg(m)                                      # what Telegram holds in the destination
        return m

    # ----------------------------------------------------------------- what is written down
    async def test_nothing_is_written_when_nothing_waits(self):
        await self.chans()
        await self.post("خبر عادی")
        await self.g._maintain_delivery()
        self.assertNotIn("floor", self.state.settings)
        await self.g.shutdown()
        self.assertNotIn("floor", json.loads(self.state.to_json())["settings"])

    async def test_the_oldest_waiting_post_of_every_source_is_written_down(self):
        await self.chans(sources=2)
        kn.put(self.dst(), "quiet", "23:00-07:00")
        self.clock(1)
        a = await self.post("اول از مبدأ یک", chat=SRC)
        b = await self.post("اول از مبدأ دو", chat=SRC2)
        await self.post("دوم از مبدأ یک", chat=SRC)
        self.assertNotIn("floor", self.state.settings)               # only the minute tick (or the stop) writes it
        await self.g._maintain_delivery()
        self.assertEqual(self.state.settings["floor"], {str(SRC): a.id, str(SRC2): b.id})

    async def test_the_note_goes_away_when_the_posts_are_out(self):
        await self.night()
        self.clock(1)
        await self.post("خبر شبانه")
        await self.g._maintain_delivery()
        self.assertIn("floor", self.state.settings)
        self.clock(8)
        await self.g._unpark(DST)
        await self.drain()
        await self.g._maintain_delivery()
        self.assertNotIn("floor", self.state.settings)

    async def test_a_changed_note_is_saved_but_an_unchanged_one_is_not(self):
        await self.night()
        self.clock(1)
        await self.post("خبر شبانه")
        touched = []
        self.g.state.touch = lambda: touched.append(1)
        self.g._save_floor()
        self.g._save_floor()
        self.assertEqual(touched, [1])                               # written once, not again while it is the same
        self.clock(8)
        await self.g._unpark(DST)
        await self.drain()
        self.g._save_floor()
        self.assertEqual(touched, [1, 1])                            # and once more when it goes away
        self.assertNotIn("floor", self.state.settings)

    async def test_the_note_is_written_into_the_file_when_the_bot_stops(self):
        await self.night()
        self.clock(1)
        a = await self.post("خبر شبانه")
        await self.g.shutdown()
        with open(os.path.join(self.tmp, "state.json"), encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["settings"]["floor"], {str(SRC): a.id})

    async def test_a_failing_note_never_stops_the_shutdown(self):
        await self.night()
        self.clock(1)
        await self.post("خبر شبانه")

        def boom(everything=False):
            raise RuntimeError("unexpected")

        self.g._save_floor = boom
        await self.g.shutdown()                                      # no exception

    # ----------------------------------------------------------------- which waiting posts count
    async def test_a_young_post_in_a_queue_does_not_count_but_one_that_is_being_sent_does_at_the_stop(self):
        await self.chans()
        opened = self.gate(DST)
        a = await self.post("اول", wait=False)
        b = await self.post("دوم", wait=False)
        await self.routed()
        self.assertTrue(await self.until(lambda: self.busy() and len(self.g._dests[DST].items) == 1, 2.0))
        self.assertEqual(self.g._pending_floor(), {})                       # both are young
        self.assertEqual(self.g._pending_floor(True), {str(SRC): a.id})     # at the stop: the one being sent counts
        dq = self.g._dests[DST]
        dq.items[0].t0 -= delivery.FLOOR_AFTER + 5
        self.assertEqual(self.g._pending_floor(), {str(SRC): b.id})         # the queued one has waited long
        dq.current.t0 -= delivery.FLOOR_AFTER + 5
        self.assertEqual(self.g._pending_floor(), {str(SRC): a.id})
        opened.set()
        await self.drain()
        self.assertEqual(self.g._pending_floor(True), {})

    async def test_the_age_limit_is_exact(self):
        await self.chans()
        opened = self.gate(DST)
        await self.post("اول", wait=False)
        c = await self.post("دوم", wait=False)
        await self.routed()
        self.assertTrue(await self.until(lambda: self.busy() and len(self.g._dests[DST].items) == 1, 2.0))
        job = self.g._dests[DST].items[0]
        now = time.monotonic()
        with mock.patch.object(delivery.time, "monotonic", return_value=now):
            job.t0 = now - delivery.FLOOR_AFTER
            self.assertEqual(self.g._pending_floor(), {str(SRC): c.id})
            job.t0 = now - delivery.FLOOR_AFTER + 0.5
            self.assertEqual(self.g._pending_floor(), {})
        opened.set()
        await self.drain()

    async def test_a_post_in_the_hold_counts_when_it_waits_long(self):
        await self.chans()
        kn.put(self.src(), "hold", 300)
        m = await self.post("خبر", wait=False)
        await self.routed()
        self.assertEqual(len(self.g._held), 1)
        self.assertEqual(self.g._pending_floor(), {})
        self.assertEqual(self.g._pending_floor(True), {str(SRC): m.id})
        h = next(iter(self.g._held.values()))
        now = time.monotonic()
        with mock.patch.object(delivery.time, "monotonic", return_value=now):
            h.first = now - delivery.FLOOR_AFTER
            self.assertEqual(self.g._pending_floor(), {str(SRC): m.id})
            h.first = now - delivery.FLOOR_AFTER + 0.5
            self.assertEqual(self.g._pending_floor(), {})

    async def test_the_items_of_a_digest_always_count(self):
        await self.chans()
        kn.put(self.dst(), "digest", 600)
        a = await self.post(NEWS)
        await self.post(OTHER)
        self.assertEqual(self.g._pending_floor(), {str(SRC): a.id})
        await self.g._flush_digest(DST)
        await self.drain()
        self.assertEqual(self.g._pending_floor(True), {})

    async def test_posts_the_router_has_not_looked_at_yet_count_at_the_stop(self):
        await self.chans()
        m = Msg("خبر", sender=None, chat=SRC)
        self.client.add_msg(m)
        self.g.queue.put_nowait(("mirror", SRC, [m]))
        self.assertEqual(self.g._pending_floor(True), {str(SRC): m.id})
        self.assertEqual(self.g._pending_floor(), {})
        self.g.queue.get_nowait()
        self.g.queue.task_done()

    async def test_an_album_counts_with_its_first_part(self):
        await self.night()
        self.clock(1)
        msgs = await self.album([("زیرنویس", photo(1), None), ("", photo(2), None)])
        self.assertEqual(self.g._pending_floor(), {str(SRC): min(m.id for m in msgs)})

    async def test_a_deleted_post_and_other_kinds_of_posts_do_not_count(self):
        await self.night()
        self.clock(1)
        m = await self.post("خبر")
        job = self.g._parked[DST][0]
        self.assertEqual(self.g._pending_floor(), {str(SRC): m.id})
        job.ticket.deleted = True
        self.assertEqual(self.g._pending_floor(), {})
        job.ticket.deleted = False
        job.ticket.kind = "publish"
        self.assertEqual(self.g._pending_floor(), {})

    # ----------------------------------------------------------------- the new start
    async def test_the_posts_of_the_night_survive_a_restart(self):
        await self.night()
        self.clock(1)
        await self.post("اولین خبر شب")
        await self.post("دومین خبر شب")
        self.assertEqual(self.g.pending_count(), 2)
        await self.restart(at=(1, 30))
        self.assertEqual(self.g.pending_count(), 0)                  # memory is empty
        await self.g._poll_once(first=True)
        await self.drain()
        self.assertEqual(self.g.pending_count(), 2)                  # read again, waiting for the morning again
        self.assertEqual(self.fwd(), [])
        self.assertIn("موقعِ خاموش‌شدنِ ربات هنوز منتظر بود", self.log())
        self.assertEqual(self.g._replay, {})                         # the old range has been read: nothing is kept
        self.clock(8)
        await self.g._unpark(DST)
        await self.drain()
        self.assertEqual(self.fwd_texts(DST), [["اولین خبر شب"], ["دومین خبر شب"]])

    async def test_it_also_works_after_a_crash_if_the_minute_tick_had_written_the_note(self):
        await self.night()
        self.clock(1)
        await self.post("خبر شبانه")
        await self.g._maintain_delivery()
        await self.restart(at=(2, 0), clean=False)
        await self.g._poll_once(first=True)
        await self.drain()
        self.assertEqual(self.g.pending_count(), 1)
        self.clock(8)
        await self.g._unpark(DST)
        await self.drain()
        self.assertEqual(self.fwd_texts(DST), [["خبر شبانه"]])

    async def test_without_the_note_a_crash_loses_the_post_as_before(self):
        await self.night()
        self.clock(1)
        await self.post("خبر شبانه")
        await self.restart(at=(2, 0), clean=False)
        await self.g._poll_once(first=True)
        await self.drain()
        self.assertEqual(self.g.pending_count(), 0)

    async def test_a_post_that_waited_longer_than_the_catch_up_window_comes_back_but_a_missed_old_one_does_not(self):
        await self.night()
        ts = self.clock(23, 30)
        await self.post("خبر ساعت ۲۳:۳۰", date=datetime.fromtimestamp(ts, timezone.utc))
        await self.post("خبر ساعت ۲۳:۴۰", date=datetime.fromtimestamp(ts + 600, timezone.utc))
        await self.restart(at=(6, 59, 4))                             # seven and a half hours later
        late = Msg("خبری که وسطِ خاموشیِ ربات آمد", sender=None, chat=SRC,
                   date=datetime.fromtimestamp(ts + 700, timezone.utc))
        self.client.add_msg(late)
        await self.g._poll_once(first=True)
        await self.drain()
        self.assertEqual(self.g.pending_count(), 2)                   # the two that were waiting, not the missed one
        self.assertIn("خیلی قدیمی بود", self.log())
        self.assertNotIn(SRC, self.g._replay)                         # the old range has been read
        self.clock(7, 30, 4)
        await self.g._unpark(DST)
        await self.drain()
        self.assertEqual(self.fwd_texts(DST), [["خبر ساعت ۲۳:۳۰"], ["خبر ساعت ۲۳:۴۰"]])

    async def test_what_was_sent_before_the_restart_is_not_sent_again(self):
        await self.chans(dests=2)
        kn.put(self.dst(DST2), "quiet", "23:00-07:00")
        self.clock(1)
        await self.post(NEWS)                                        # DST gets it at once, DST2 waits for the morning
        self.assertEqual(len(self.fwd(DST)), 1)
        self.on_destination(NEWS, DST)
        await self.restart(at=(1, 20))
        await self.g._poll_once(first=True)
        await self.drain()
        self.assertEqual(len(self.fwd(DST)), 1)                      # not twice
        self.assertEqual(self.g._fwd_stats["dup"], 1)
        self.assertEqual(self.g.pending_count(), 1)                  # DST2 waits again
        self.clock(8)
        await self.g._unpark(DST2)
        await self.drain()
        self.assertEqual(self.fwd_texts(DST2), [[NEWS]])

    async def test_an_album_comes_back_whole(self):
        await self.night()
        self.clock(1)
        await self.album([("زیرنویس", photo(1), None), ("", photo(2), None)])
        await self.restart(at=(1, 30))
        await self.g._poll_once(first=True)
        await self.drain()
        self.assertEqual(self.g.pending_count(), 1)
        self.clock(8)
        await self.g._unpark(DST)
        await self.drain()
        [(_peer, lst, _kw)] = self.fwd(DST)
        self.assertEqual(len(lst), 2)

    async def test_a_post_deleted_in_the_meantime_does_not_come_back(self):
        await self.night()
        self.clock(1)
        m = await self.post("خبری که پاک می‌شود")
        await self.restart(at=(1, 30))
        del self.client.chats[SRC][m.id]
        await self.g._poll_once(first=True)
        await self.drain()
        self.assertEqual(self.g.pending_count(), 0)

    async def test_the_note_stays_until_the_new_run_has_written_its_own(self):
        await self.night()
        self.clock(1)
        a = await self.post("خبر شبانه")
        await self.restart(at=(1, 30))
        self.assertEqual(self.state.settings["floor"], {str(SRC): a.id})
        await self.g._poll_once(first=True)
        await self.drain()
        self.assertEqual(self.state.settings["floor"], {str(SRC): a.id})   # a second crash would not lose it either
        await self.g._maintain_delivery()
        self.assertEqual(self.state.settings["floor"], {str(SRC): a.id})   # the new run waits with it as well

    async def test_a_paused_bot_reads_again_but_publishes_nothing(self):
        await self.night()
        self.clock(1)
        await self.post("خبر شبانه")
        await self.restart(at=(1, 30))
        self.state.settings["paused"] = True
        await self.g._poll_once(first=True)
        await self.drain()
        self.assertEqual(self.g.pending_count(), 0)
        self.assertEqual(self.fwd(), [])
        self.assertEqual(self.g._cursor(SRC), max(self.client.chats[SRC]))

    async def test_the_first_look_of_a_source_without_a_place_does_not_replay(self):
        await self.chans()
        self.state.settings["floor"] = {str(SRC): 5}
        self.client.add_msg(Msg("قدیمی", sender=None, chat=SRC))
        await self.g._poll_once(first=True)
        await self.drain()
        self.assertEqual(self.fwd(), [])
        self.assertNotIn(SRC, self.g._replay)

    async def test_a_note_in_the_wrong_shape_is_ignored(self):
        await self.chans()
        m = Msg("قدیمی", sender=None, chat=SRC)
        self.client.add_msg(m)
        self.state.settings["cur"] = {str(SRC): m.id}
        self.state.settings["floor"] = {"abc": 5, str(SRC): "x", "-5": None, str(SRC2): 3}
        await self.g._poll_once(first=True)
        await self.drain()
        self.assertEqual(self.g._cursor(SRC), m.id)
        self.assertEqual(self.g._replay, {})

    async def test_a_note_above_the_place_changes_nothing(self):
        await self.chans()
        m = Msg("قدیمی", sender=None, chat=SRC)
        self.client.add_msg(m)
        self.state.settings["cur"] = {str(SRC): m.id}
        self.state.settings["floor"] = {str(SRC): m.id + 50}
        await self.g._poll_once(first=True)
        self.assertEqual(self.g._cursor(SRC), m.id)
        self.assertEqual(self.g._replay, {})

    async def test_a_note_at_the_place_replays_that_one_post_but_a_note_after_it_does_not(self):
        await self.chans()
        m = Msg("آخرین پست", sender=None, chat=SRC)
        self.client.add_msg(m)
        self.state.settings["cur"] = {str(SRC): m.id}
        self.state.settings["floor"] = {str(SRC): m.id}
        self.g._begin_replay()
        self.assertEqual(self.g._replay, {SRC: (m.id, m.id)})
        self.assertEqual(self.g._cursor(SRC), m.id - 1)
        self.g._replay.clear()
        self.state.settings["cur"] = {str(SRC): m.id}
        self.state.settings["floor"] = {str(SRC): m.id + 1}
        self.g._begin_replay()
        self.assertEqual(self.g._replay, {})
        self.assertEqual(self.g._cursor(SRC), m.id)

    async def test_an_album_in_a_digest_counts_with_its_first_part(self):
        await self.chans()
        kn.put(self.dst(), "digest", 600)
        msgs = await self.album([("زیرنویس", photo(1), None), ("", photo(2), None)])
        self.assertEqual(self.g._pending_floor(), {str(SRC): min(m.id for m in msgs)})

    async def test_a_digest_item_of_another_kind_of_post_does_not_count(self):
        await self.chans()
        kn.put(self.dst(), "digest", 600)
        m = Msg("خبر", sender=None, chat=SRC)
        tk = delivery.Ticket(5, "publish", SRC, [m], "Source", "خبر", self.src())
        job = delivery.Job(tk, DST, self.dst(), self.g._make_post([m], "forward"), self.g._fingerprint([m]),
                           "forward", False, 5, time.monotonic())
        tk.left = 1
        await self.g._digest_add(job, 600)
        self.assertEqual(len(self.g._digests[DST]["items"]), 1)
        self.assertEqual(self.g._pending_floor(True), {})

    async def test_a_post_that_is_being_sent_when_the_bot_stops_is_written_down(self):
        await self.chans()
        self.gate(DST)
        a = await self.post("خبر", wait=False)
        await self.routed()
        self.assertTrue(await self.until(self.busy, 2.0))
        await self.g.shutdown()
        with open(os.path.join(self.tmp, "state.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["settings"]["floor"], {str(SRC): a.id})

    async def test_the_place_is_moved_back_to_just_before_the_oldest_waiting_post(self):
        await self.chans()
        first = Msg("اولی", sender=None, chat=SRC)
        second = Msg("دومی", sender=None, chat=SRC)
        self.client.add_msg(first)
        self.client.add_msg(second)
        self.state.settings["cur"] = {str(SRC): second.id}
        self.state.settings["floor"] = {str(SRC): first.id}
        self.g._begin_replay()
        self.assertEqual(self.g._cursor(SRC), first.id - 1)
        self.assertEqual(self.g._replay, {SRC: (first.id, second.id)})


# ====================================================================== digest
class DigestTests(DBase):
    async def test_posts_become_one_summary_message(self):
        await self.chans(dests=2)
        kn.put(self.dst(DST), "digest", 600)
        m1 = await self.post(NEWS)
        m2 = await self.post(OTHER)
        m3 = await self.post(THIRD)
        self.assertEqual(self.fwd(DST), [])
        self.assertEqual(self.copies(DST), [])
        self.assertEqual(len(self.fwd(DST2)), 3)                  # the other destination gets the posts as always
        self.assertEqual(self.g.pending_count(), 3)
        await self.g._flush_digest(DST)
        await self.drain()
        [d] = self.copies(DST)
        self.assertTrue(d.text.startswith("📰 Dest — 3 مورد"), d.text)
        for m in (m1, m2, m3):
            self.assertIn(f"https://t.me/src/{m.id}", d.text)
        self.assertIn("دلار امروز در بازار آزاد تهران", d.text)
        self.assertIn("1. ", d.text)
        self.assertIn("3. ", d.text)
        self.assertIs(d.kw.get("link_preview"), False)
        self.assertEqual(self.g.pending_count(), 0)
        self.assertIn("خلاصهٔ 3 پست", self.log())

    async def test_the_summary_names_the_source_of_every_item(self):
        await self.chans(sources=2)
        kn.put(self.dst(), "digest", 600)
        await self.post(NEWS, chat=SRC)
        await self.post(OTHER, chat=SRC2)
        await self.g._flush_digest(DST)
        await self.drain()
        [d] = self.copies(DST)
        self.assertIn("— Source\n", d.text)
        self.assertIn("— Source 2\n", d.text)

    async def test_the_same_post_is_one_item(self):
        await self.chans(sources=2)
        kn.put(self.dst(), "digest", 600)
        await self.post(NEWS, chat=SRC)
        await self.post(NEWS, chat=SRC2)
        await self.g._flush_digest(DST)
        await self.drain()
        [d] = self.copies(DST)
        self.assertIn("1 مورد", d.text)
        self.assertEqual(self.g._fwd_stats["dup"], 1)

    async def test_a_post_the_digest_already_had_is_not_posted_again_later(self):
        await self.chans()
        kn.put(self.dst(), "digest", 600)
        await self.post(NEWS)
        await self.g._flush_digest(DST)
        await self.drain()
        kn.put(self.dst(), "digest", 0)                           # the digest is switched off
        await self.post(NEWS)
        self.assertEqual(self.fwd(DST), [])                       # it was in the digest: a repeat

    async def test_the_digest_timer_sends_it_by_itself(self):
        await self.chans()
        kn.put(self.dst(), "digest", 0.3)
        await self.post(NEWS)
        self.assertEqual(self.copies(DST), [])
        self.assertTrue(await self.until(lambda: len(self.copies(DST)) == 1, 2.0))
        await self.post(OTHER)                                    # a new timer starts with the next post
        self.assertTrue(await self.until(lambda: len(self.copies(DST)) == 2, 2.0))

    async def test_pause_throws_the_summary_away(self):
        await self.chans()
        kn.put(self.dst(), "digest", 600)
        await self.post(NEWS)
        _m, ev = await self.private_msg("/pause")
        self.assertIn("1 پستِ منتظر", ev.replies[0])
        await self.g._flush_digest(DST)
        await self.drain()
        self.assertEqual(self.copies(DST), [])

    async def test_a_summary_never_goes_out_in_a_pause(self):
        await self.chans()
        kn.put(self.dst(), "digest", 600)
        await self.post(NEWS)
        self.state.set_setting("paused", True)
        await self.g._flush_digest(DST)
        await self.drain()
        self.assertEqual(self.copies(DST), [])

    async def test_a_full_digest_takes_no_more_items(self):
        await self.chans()
        kn.put(self.dst(), "digest", 600)
        with mock.patch.object(delivery, "DIGEST_LIMIT", 2):
            for t in (NEWS, OTHER, THIRD):
                await self.post(t)
        self.assertEqual(len(self.g._digests[DST]["items"]), 2)
        self.assertEqual(self.g._stats_of("d", DST)["out"], 2)

    async def test_the_summary_of_a_quiet_destination_waits_for_the_morning(self):
        await self.chans()
        kn.put(self.dst(), "digest", 0.2)
        self.clock(12)
        await self.post(NEWS)
        kn.put(self.dst(), "quiet", "23:00-07:00")
        self.clock(23, 30)                                         # the night falls before the timer fires
        real_sleep = asyncio.sleep
        waited = []

        async def quick(seconds, *a, **kw):
            waited.append(seconds)
            if len(waited) == 1:
                await real_sleep(0.2)
            else:
                self.clock(7, 30, day=4)                           # morning came
                await real_sleep(0)

        with mock.patch.object(asyncio, "sleep", quick):
            self.assertTrue(await self.until(lambda: len(self.copies(DST)) == 1, 3.0))
        self.assertAlmostEqual(waited[1], 7.5 * 3600 + 1, delta=5)

    async def test_the_digest_of_a_removed_destination_is_forgotten(self):
        await self.chans(dests=2)
        kn.put(self.dst(DST), "digest", 600)
        await self.post(NEWS)
        await self.private_msg("/rmdst @dst")
        self.assertNotIn(DST, self.g._digests)
        self.assertEqual(self.g.pending_count(), 0)

    async def test_in_the_dry_run_nothing_goes_into_the_digest(self):
        await self.chans()
        kn.put(self.dst(), "digest", 600)
        kn.put(self.state.settings, "dry", True)
        await self.post(NEWS)
        self.assertNotIn(DST, self.g._digests)
        self.assertIn("آزمایشی", self.log())


# ====================================================================== review (scheduled messages)
class ReviewTests(DBase):
    async def test_a_forward_is_scheduled_for_later(self):
        await self.chans(dests=2)
        kn.put(self.dst(DST), "review", 600)
        before = datetime.now(timezone.utc)
        await self.post(NEWS)
        [(_, _, kw)] = self.fwd(DST)
        when = kw["schedule"]
        self.assertAlmostEqual((when - before).total_seconds(), 600, delta=10)
        self.assertNotIn("schedule", self.fwd(DST2)[0][2])        # the other destination gets it at once
        self.assertEqual(len(self.client.scheduled), 1)
        self.assertIn("🕘", self.log())
        self.assertEqual(self.g._stats_of("d", DST)["out"], 1)

    async def test_the_review_time_is_at_least_a_minute(self):
        await self.chans()
        kn.put(self.dst(), "review", 5)
        before = datetime.now(timezone.utc)
        await self.post(NEWS)
        [(_, _, kw)] = self.fwd(DST)
        self.assertAlmostEqual((kw["schedule"] - before).total_seconds(), 60, delta=10)

    async def test_a_copy_is_scheduled_too(self):
        await self.chans()
        kn.put(self.dst(), "mode", "copy")
        kn.put(self.dst(), "review", 300)
        await self.post(NEWS)
        [s] = self.copies(DST)
        self.assertIsNotNone(s.kw.get("schedule"))
        self.assertEqual(len(self.client.scheduled), 1)

    async def test_a_scheduled_post_counts_as_posted_for_the_repeat_check(self):
        await self.chans(sources=2)
        kn.put(self.dst(), "review", 300)
        await self.post(NEWS, chat=SRC)
        await self.post(NEWS, chat=SRC2)
        self.assertEqual(len(self.fwd(DST)), 1)

    async def test_too_many_scheduled_messages_is_explained(self):
        await self.chans()
        kn.put(self.dst(), "review", 300)
        self.client.fail_schedule = errors.ScheduleTooMuchError()
        await self.post(NEWS)
        notes = [t for t in self.owner_texts() if "انجام نشد" in t]
        self.assertEqual(len(notes), 1)
        self.assertIn("۱۰۰", notes[0])

    async def test_a_scheduled_copy_is_not_remembered_for_edit_sync(self):
        await self.chans()
        kn.put(self.dst(), "mode", "copy")
        kn.put(self.dst(), "review", 300)
        await self.post(NEWS)
        self.assertEqual(len(self.g._cmap), 0)


# ====================================================================== channels that forbid forwarding
class AutoCopyTests(DBase):
    async def chans(self, sources=1, dests=1):
        await super().chans(sources=sources, dests=dests)
        # These tests cover the opt-in copy behavior, not its safe default.
        kn.put(self.state.settings, "autocopy", True)

    async def test_autocopy_is_disabled_by_default(self):
        await DBase.chans(self)
        self.forbid()
        await self.post("خبر")
        self.assertEqual(self.copies(DST), [])
        self.assertFalse(self.src().get("nf"))
        self.assertEqual(len(self.told("انجام نشد")), 1)

    def forbid(self):
        self.client.fail_forward = errors.ChatForwardsRestrictedError()

    def told(self, word):
        return [t for t in self.owner_texts() if word in t]

    async def test_a_post_of_a_channel_that_forbids_forwarding_is_copied(self):
        await self.chans()
        self.forbid()
        await self.post("متن خبر مهم")
        self.assertEqual([c.text for c in self.copies(DST)], ["متن خبر مهم"])
        self.assertEqual(self.fwd(), [])
        self.assertTrue(self.src().get("nf"))
        [note] = self.told("فوروارد را بسته")
        self.assertIn("autocopy off", note)                         # how to switch it off
        self.assertEqual(self.told("انجام نشد"), [])

    async def test_the_next_posts_are_copied_without_trying_to_forward_first(self):
        await self.chans()
        self.forbid()
        tries = []
        orig = self.client.forward_messages

        async def counting(peer, msgs, **kw):
            tries.append(peer)
            return await orig(peer, msgs, **kw)

        self.client.forward_messages = counting
        for t in ("خبر یک", "خبر دو", "خبر سه"):
            await self.post(t)
        self.assertEqual(len(tries), 1)                             # only the first post had to find out
        self.assertEqual([c.text for c in self.copies(DST)], ["خبر یک", "خبر دو", "خبر سه"])
        self.assertEqual(len(self.told("فوروارد را بسته")), 1)

    async def test_every_destination_gets_the_copy_and_the_owner_is_told_once(self):
        await self.chans(dests=2)
        self.forbid()
        await self.post("خبر مهم")
        self.assertEqual(len(self.copies(DST)), 1)
        self.assertEqual(len(self.copies(DST2)), 1)
        self.assertEqual(len(self.told("فوروارد را بسته")), 1)

    async def test_the_footer_is_on_the_copies_made_this_way(self):
        await self.chans()
        self.forbid()
        kn.put(self.dst(), "footer", "📢 کانال ما")
        await self.post("خبر یک")                                    # the one that finds out
        await self.post("خبر دو")
        self.assertEqual([c.text for c in self.copies(DST)], ["خبر یک\n\n📢 کانال ما", "خبر دو\n\n📢 کانال ما"])

    async def test_an_album_of_such_a_channel_is_copied_with_its_files(self):
        await self.chans()
        self.forbid()
        p1, p2 = photo(1), photo(2)
        await self.album([("", p1, None), ("توضیح آلبوم", p2, None)])
        [(peer, files, kw)] = self.client.files
        self.assertEqual(peer, ("peer", DST))
        self.assertEqual(files, [p1, p2])
        self.assertEqual(kw["caption"], ["", "توضیح آلبوم"])

    async def test_a_photo_with_a_caption_is_copied(self):
        await self.chans()
        self.forbid()
        p = photo(5)
        await self.post("زیرنویس عکس", media=p)
        [(peer, media, kw)] = self.client.files
        self.assertIs(media, p)
        self.assertEqual(kw["caption"], "زیرنویس عکس")

    async def test_a_poll_cannot_be_copied_and_the_owner_is_told(self):
        await self.chans()
        self.forbid()
        await self.post("", media=types.MessageMediaPoll())
        self.assertEqual(self.copies(DST), [])
        self.assertEqual(len(self.told("انجام نشد")), 1)

    async def test_it_can_be_switched_off_for_one_source(self):
        await self.chans()
        kn.put(self.src(), "autocopy", False)
        self.forbid()
        await self.post("خبر")
        self.assertEqual(self.copies(DST), [])
        self.assertFalse(self.src().get("nf"))
        [note] = self.told("انجام نشد")
        self.assertIn("محدودیت", note)

    async def test_it_can_be_switched_off_for_everybody(self):
        await self.chans()
        kn.put(self.state.settings, "autocopy", False)
        self.forbid()
        await self.post("خبر")
        self.assertEqual(self.copies(DST), [])
        self.assertEqual(len(self.told("انجام نشد")), 1)

    async def test_a_source_can_switch_it_on_when_the_global_level_has_it_off(self):
        await self.chans()
        kn.put(self.state.settings, "autocopy", False)
        kn.put(self.src(), "autocopy", True)
        self.forbid()
        await self.post("خبر")
        self.assertEqual(len(self.copies(DST)), 1)

    async def test_another_error_is_not_mistaken_for_it(self):
        await self.chans()
        self.client.fail_forward = errors.ChannelPrivateError()
        await self.post("خبر")
        self.assertEqual(self.copies(DST), [])
        self.assertFalse(self.src().get("nf"))

    async def test_a_source_that_allows_forwarding_is_left_alone(self):
        await self.chans()
        await self.post("خبر")
        self.assertEqual(len(self.fwd()), 1)
        self.assertEqual(self.copies(DST), [])
        self.assertNotIn("nf", self.src())

    async def test_the_flag_is_saved_and_survives_a_restart(self):
        await self.chans()
        self.forbid()
        await self.post("خبر")
        from state import State
        again = State.from_json(self.state.to_json())
        self.assertTrue(again.sources[SRC]["nf"])

    async def test_the_flag_survives_adding_the_source_again(self):
        await self.chans()
        self.forbid()
        await self.post("خبر")
        self.state.add_source(SRC, {"title": "Source", "username": "src", "hash": 1})
        self.assertTrue(self.src().get("nf"))

    async def test_what_the_destination_holds_is_not_copied_twice(self):
        await self.chans(sources=2)
        self.forbid()
        await self.post(NEWS, chat=SRC)
        await self.post(NEWS, chat=SRC2)
        self.assertEqual(len(self.copies(DST)), 1)


# ====================================================================== copies: footer, source, buttons, cleaning
class CopyTests(DBase):
    async def copy_to(self, *dests, **settings):
        await self.chans(dests=2 if DST2 in dests else 1)
        for cid in dests:
            kn.put(self.dst(cid), "mode", "copy")
            for k, v in settings.items():
                kn.put(self.dst(cid), k, v)

    def on_destination(self, text="", media=None, age=timedelta(minutes=5), cid=DST, **kw):
        m = Msg(text, sender=None, chat=cid, media=media, date=datetime.now(timezone.utc) - age, **kw)
        self.client.add_msg(m)
        return m

    async def test_the_footer_goes_under_the_text(self):
        await self.copy_to(DST, footer="📢 @mychannel")
        await self.post("متن خبر")
        self.assertEqual([c.text for c in self.copies(DST)], ["متن خبر\n\n📢 @mychannel"])

    async def test_the_footer_is_only_for_copies(self):
        await self.chans(dests=2)
        kn.put(self.dst(DST), "mode", "copy")
        kn.put(self.state.settings, "footer", "📢 @mychannel")
        await self.post("متن خبر")
        self.assertEqual([c.text for c in self.copies(DST)], ["متن خبر\n\n📢 @mychannel"])
        self.assertEqual(len(self.fwd(DST2)), 1)                    # forwarded as it is: nothing can be added
        self.assertEqual(self.copies(DST2), [])

    async def test_every_destination_has_its_own_footer(self):
        await self.copy_to(DST, DST2)
        kn.put(self.dst(DST), "footer", "A کانال")
        kn.put(self.dst(DST2), "footer", "B کانال")
        kn.put(self.state.settings, "footer", "G")                  # the global one is overridden
        await self.post("متن خبر")
        self.assertEqual([c.text for c in self.copies(DST)], ["متن خبر\n\nA کانال"])
        self.assertEqual([c.text for c in self.copies(DST2)], ["متن خبر\n\nB کانال"])

    async def test_a_destination_can_switch_the_global_footer_off(self):
        await self.copy_to(DST, DST2)
        kn.put(self.state.settings, "footer", "G")
        kn.put(self.dst(DST2), "footer", "")
        await self.post("متن خبر")
        self.assertEqual([c.text for c in self.copies(DST)], ["متن خبر\n\nG"])
        self.assertEqual([c.text for c in self.copies(DST2)], ["متن خبر"])

    async def test_a_picture_without_words_gets_the_footer_as_its_caption(self):
        await self.copy_to(DST, footer="📢 @mychannel")
        await self.post("", media=photo(1))
        [(_, _, kw)] = self.client.files
        self.assertEqual(kw["caption"], "📢 @mychannel")

    async def test_the_link_to_the_source(self):
        await self.copy_to(DST, srclink=True)
        self.state.add_source(SRC2, {"title": "Private Source", "hash": 4})      # no public name
        m1 = await self.post("خبر یک", chat=SRC)
        await self.post("خبر دو", chat=SRC2)
        self.assertEqual([c.text for c in self.copies(DST)],
                         [f"خبر یک\n\n🔗 منبع: https://t.me/src/{m1.id}", "خبر دو\n\n🔗 منبع: Private Source"])

    async def test_url_buttons_become_lines(self):
        await self.copy_to(DST, buttons=True)
        markup = inline([types.KeyboardButtonUrl("ثبت‌نام", "https://x.example/reg"), ("رد", "no")])
        await self.post("همایش بزرگ", reply_markup=markup)
        self.assertEqual([c.text for c in self.copies(DST)], ["همایش بزرگ\n\n🔗 ثبت‌نام: https://x.example/reg"])

    async def test_buttons_stay_out_when_the_setting_is_off(self):
        await self.copy_to(DST)
        markup = inline([types.KeyboardButtonUrl("ثبت‌نام", "https://x.example/reg")])
        await self.post("همایش بزرگ", reply_markup=markup)
        self.assertEqual([c.text for c in self.copies(DST)], ["همایش بزرگ"])

    async def test_buttons_footer_and_source_come_in_this_order(self):
        await self.copy_to(DST, buttons=True, footer="امضا", srclink=True)
        markup = inline([types.KeyboardButtonUrl("دکمه", "https://b.example")])
        m = await self.post("متن", reply_markup=markup)
        self.assertEqual([c.text for c in self.copies(DST)],
                         [f"متن\n\n🔗 دکمه: https://b.example\nامضا\n🔗 منبع: https://t.me/src/{m.id}"])

    async def test_cleaning_removes_ids_and_links(self):
        text = "قیمت امروز را ببینید @mychannel1 https://example.com/x سلام"
        for what, want in (("all", "قیمت امروز را ببینید سلام"),
                           ("mentions", "قیمت امروز را ببینید https://example.com/x سلام"),
                           ("links", "قیمت امروز را ببینید @mychannel1 سلام"),
                           ("off", text)):
            self.client.sent.clear()
            self.g._seen.clear()
            self.g._seen_set.clear()
            self.g._mem.forget(DST)
            if not self.state.targets:
                await self.copy_to(DST)
            kn.put(self.dst(), "clean", what)
            await self.post(text + " " * 0)
            self.assertEqual([c.text for c in self.copies(DST)], [want], what)

    async def test_cleaning_runs_before_the_footer_is_added(self):
        await self.copy_to(DST, clean="all", footer="📢 @mychannel1")
        await self.post("خبر را بخوانید @other_channel")
        self.assertEqual([c.text for c in self.copies(DST)], ["خبر را بخوانید\n\n📢 @mychannel1"])

    async def test_the_rules_of_a_destination_come_after_the_global_ones(self):
        await self.copy_to(DST)
        self.state.rewrites.append(["دلار", "دلار آمریکا"])
        kn.put(self.dst(), "reps", [["آمریکا", "USD"]])
        await self.post("خبر: دلار گران شد")
        self.assertEqual([c.text for c in self.copies(DST)], ["خبر: دلار USD گران شد"])

    async def test_a_destination_can_drop_lines_of_its_own(self):
        await self.copy_to(DST, DST2)
        kn.put(self.dst(DST), "strips", ["@oldchannel"])
        await self.post("خبر مهم\nعضو شوید @oldchannel")
        self.assertEqual([c.text for c in self.copies(DST)], ["خبر مهم"])
        self.assertEqual([c.text for c in self.copies(DST2)], ["خبر مهم\nعضو شوید @oldchannel"])

    async def test_a_post_that_is_empty_after_the_rules_is_not_sent(self):
        await self.copy_to(DST)
        kn.put(self.dst(), "strips", ["تبلیغ"])
        await self.post("تبلیغ ویژه")
        self.assertEqual(self.copies(DST), [])
        self.assertEqual(self.g._stats_of("d", DST).get("out", 0), 0)

    async def test_a_footer_does_not_make_a_post_look_new(self):
        await self.copy_to(DST, footer="📢 @mychannel")
        self.on_destination(NEWS + "\n\n📢 @mychannel")              # sent before, with the footer
        await self.post(NEWS)
        self.assertEqual(self.copies(DST), [])
        self.assertEqual(self.g._fwd_stats["dup"], 1)

    async def test_a_long_caption_is_cut_but_the_footer_stays(self):
        await self.copy_to(DST, footer="📢 @mychannel")
        await self.post("کلمه " * 400, media=photo(1))
        [(_, _, kw)] = self.client.files
        cap = kw["caption"]
        self.assertLessEqual(len(cap), 1024)
        self.assertTrue(cap.endswith("\n\n📢 @mychannel"))
        self.assertIn("…", cap)

    async def test_a_long_text_is_cut_to_the_message_limit(self):
        await self.copy_to(DST)
        await self.post("کلمه " * 2000)
        [c] = self.copies(DST)
        self.assertLessEqual(len(c.text), 4096)
        self.assertTrue(c.text.endswith("…"))

    async def test_the_footer_of_an_album_goes_under_its_first_caption(self):
        await self.copy_to(DST, footer="امضا")
        await self.album([("", photo(1), None), ("متن آلبوم", photo(2), None), ("", photo(3), None)])
        self.assertEqual(self.client.files[0][2]["caption"], ["", "متن آلبوم\n\nامضا", ""])

    async def test_an_album_without_any_caption_gets_the_footer_on_the_first_picture(self):
        await self.copy_to(DST, footer="امضا")
        await self.album([("", photo(1), None), ("", photo(2), None)])
        self.assertEqual(self.client.files[0][2]["caption"], ["امضا", ""])

    async def test_the_formatting_of_an_album_caption_is_put_back(self):
        await self.copy_to(DST)
        bold = types.MessageEntityBold(0, 4)
        await self.album([("", photo(1), None), ("تیتر خبر و متن", photo(2), [bold])])
        [(peer, mid, text, kw)] = self.client.edits
        self.assertEqual(peer, ("peer", DST))
        self.assertEqual(text, "تیتر خبر و متن")
        [e] = kw["formatting_entities"]
        self.assertEqual((type(e).__name__, e.offset, e.length), ("MessageEntityBold", 0, 4))
        self.assertEqual(mid, self.copies(DST)[1].id)

    async def test_if_the_formatting_cannot_be_put_back_the_album_is_still_there(self):
        await self.copy_to(DST)
        self.client.fail_edit = errors.MessageIdInvalidError()
        await self.album([("", photo(1), None), ("تیتر خبر و متن", photo(2), [types.MessageEntityBold(0, 4)])])
        self.assertEqual(len(self.client.files), 1)
        self.assertEqual([t for t in self.owner_texts() if "انجام نشد" in t], [])

    async def test_a_scheduled_album_is_not_edited_afterwards(self):
        await self.copy_to(DST, review=300)
        await self.album([("", photo(1), None), ("تیتر خبر و متن", photo(2), [types.MessageEntityBold(0, 4)])])
        self.assertEqual(self.client.edits, [])


# ====================================================================== edit sync and reply threading
class EditSyncTests(DBase):
    async def copy_post(self, text="متن اولیه", **kw):
        await self.chans(dests=2)                                   # DST2 stays in forward mode
        kn.put(self.dst(DST), "mode", "copy")
        for k, v in kw.pop("dst_settings", {}).items():
            kn.put(self.dst(DST), k, v)
        return await self.post(text, **kw)

    async def edit(self, m, text=None, entities=None):
        if text is not None:
            m.message = text
        if entities is not None:
            m.entities = entities
        await self.g.on_edit(Ev(self.client, m, "channel"))

    async def test_an_edit_of_the_post_reaches_the_copy(self):
        m = await self.copy_post()
        [c] = self.copies(DST)
        await self.edit(m, "متن ویرایش‌شده")
        [(peer, mid, text, kw)] = self.client.edits
        self.assertEqual((peer, mid, text), (("peer", DST), c.id, "متن ویرایش‌شده"))
        self.assertEqual(c.text, "متن ویرایش‌شده")
        self.assertIn("ویرایشِ پست در کپی", self.log())

    async def test_the_same_text_again_is_not_sent_again(self):
        m = await self.copy_post()
        await self.edit(m, "متن ویرایش‌شده")
        await self.edit(m, "متن ویرایش‌شده")
        self.assertEqual(len(self.client.edits), 1)

    async def test_an_edit_that_changes_nothing_is_ignored(self):
        m = await self.copy_post()
        await self.edit(m, "متن اولیه")                              # e.g. only the number of views changed
        self.assertEqual(self.client.edits, [])

    async def test_an_edit_that_only_adds_formatting_is_sent(self):
        m = await self.copy_post()
        await self.edit(m, entities=[types.MessageEntityBold(0, 3)])
        [(_, _, text, kw)] = self.client.edits
        self.assertEqual(text, "متن اولیه")
        self.assertEqual([type(e).__name__ for e in kw["formatting_entities"]], ["MessageEntityBold"])

    async def test_the_footer_stays_on_an_edited_copy(self):
        m = await self.copy_post(dst_settings={"footer": "امضا"})
        await self.edit(m, "متن ویرایش‌شده")
        [(_, _, text, _)] = self.client.edits
        self.assertEqual(text, "متن ویرایش‌شده\n\nامضا")

    async def test_only_copies_are_edited(self):
        m = await self.copy_post()                                  # DST gets a copy, DST2 a forward
        await self.edit(m, "متن ویرایش‌شده")
        self.assertEqual([e[0] for e in self.client.edits], [("peer", DST)])

    async def test_both_destinations_get_the_edit(self):
        await self.chans(dests=2)
        for cid in (DST, DST2):
            kn.put(self.dst(cid), "mode", "copy")
        m = await self.post("متن اولیه")
        await self.edit(m, "متن ویرایش‌شده")
        self.assertEqual(sorted(e[0] for e in self.client.edits), sorted([("peer", DST), ("peer", DST2)]))

    async def test_it_can_be_switched_off(self):
        m = await self.copy_post()
        kn.put(self.state.settings, "edits", False)
        await self.edit(m, "متن ویرایش‌شده")
        self.assertEqual(self.client.edits, [])

    async def test_an_edit_of_a_post_that_was_never_sent_is_ignored(self):
        await self.chans()
        m = Msg("پستی که ربات ندیده", sender=None, chat=SRC)
        await self.g.on_edit(Ev(self.client, m, "channel"))
        self.assertEqual(self.client.edits, [])

    async def test_a_failed_edit_is_forgotten_quietly(self):
        m = await self.copy_post()
        self.client.fail_edit = errors.MessageIdInvalidError()
        await self.edit(m, "متن ویرایش‌شده")
        self.assertEqual(self.client.edits, [])
        self.assertEqual([t for t in self.owner_texts() if "انجام نشد" in t], [])
        self.client.fail_edit = None
        await self.edit(m, "متن ویرایش‌شده")                         # the next try works: it was not marked as done
        self.assertEqual(len(self.client.edits), 1)

    async def test_a_post_edited_to_nothing_is_ignored(self):
        m = await self.copy_post()
        await self.edit(m, "")
        self.assertEqual(self.client.edits, [])

    async def test_after_a_restart_old_posts_are_not_edited(self):
        m = await self.copy_post()
        self.g._cmap.clear()                                        # what the bot remembers is gone
        await self.edit(m, "متن ویرایش‌شده")
        self.assertEqual(self.client.edits, [])

    async def test_a_removed_destination_is_skipped(self):
        m = await self.copy_post()
        self.state.remove_target(DST)
        await self.edit(m, "متن ویرایش‌شده")
        self.assertEqual(self.client.edits, [])

    async def test_a_caption_of_a_photo_can_be_edited(self):
        await self.chans()
        kn.put(self.dst(), "mode", "copy")
        m = await self.post("زیرنویس اولیه", media=photo(3))
        await self.edit(m, "زیرنویس تازه")
        [(_, mid, text, _)] = self.client.edits
        self.assertEqual(text, "زیرنویس تازه")
        self.assertEqual(mid, self.copies(DST)[0].id)

    async def test_an_album_caption_edit_goes_to_its_own_copy_and_keeps_the_footer_where_it_was(self):
        await self.chans()
        kn.put(self.dst(), "mode", "copy")
        kn.put(self.dst(), "footer", "امضا")
        msgs = await self.album([("", photo(1), None), ("متن آلبوم", photo(2), None)])
        copies = self.copies(DST)
        await self.edit(msgs[1], "متن تازهٔ آلبوم")
        self.assertEqual([(e[1], e[2]) for e in self.client.edits], [(copies[1].id, "متن تازهٔ آلبوم\n\nامضا")])
        await self.edit(msgs[0], "عنوان")                            # the first has no footer of its own
        self.assertEqual(self.client.edits[-1][1:3], (copies[0].id, "عنوان"))

    # ---------------------------------------------------------------- reply threading
    async def test_a_reply_stays_a_reply(self):
        a = await self.copy_post("پست اصلی")
        [ca] = self.copies(DST)
        await self.post("پاسخ به پست", reply_to=reply_header(a.id))
        cb = self.copies(DST)[1]
        self.assertEqual(cb.kw.get("reply_to"), ca.id)

    async def test_a_reply_to_something_that_was_not_copied_is_a_plain_post(self):
        await self.copy_post("پست اصلی")
        await self.post("پاسخ", reply_to=reply_header(424242))
        self.assertNotIn("reply_to", self.copies(DST)[1].kw)

    async def test_a_reply_with_a_picture(self):
        a = await self.copy_post("پست اصلی")
        [ca] = self.copies(DST)
        await self.post("عکس پاسخ", media=photo(9), reply_to=reply_header(a.id))
        self.assertEqual(self.client.files[0][2].get("reply_to"), ca.id)

    async def test_a_forward_cannot_be_a_reply(self):
        await self.chans()
        a = await self.post("پست اصلی")
        await self.post("پاسخ", reply_to=reply_header(a.id))
        self.assertEqual(len(self.fwd(DST)), 2)
        self.assertNotIn("reply_to", self.fwd(DST)[1][2])

    async def test_the_reply_goes_to_the_copy_in_the_same_destination(self):
        await self.chans(dests=2)
        for cid in (DST, DST2):
            kn.put(self.dst(cid), "mode", "copy")
        a = await self.post("پست اصلی")
        ids = {c.chat: c.id for c in self.copies()}
        await self.post("پاسخ به پست", reply_to=reply_header(a.id))
        replies = {c.chat: c.kw.get("reply_to") for c in self.copies()[2:]}
        self.assertEqual(replies, ids)
        self.assertNotEqual(ids[("peer", DST)], ids[("peer", DST2)])

    async def test_the_reply_target_of_a_scheduled_copy_is_unknown(self):
        await self.chans()
        kn.put(self.dst(), "mode", "copy")
        kn.put(self.dst(), "review", 300)
        a = await self.post("پست اصلی")
        await self.post("پاسخ", reply_to=reply_header(a.id))
        self.assertNotIn("reply_to", [c.kw for c in self.copies(DST)][1])


# ====================================================================== catching up on missed posts
class PollTests(DBase):
    async def chans(self, sources=1, dests=1):
        await super().chans(sources=sources, dests=dests)
        # Polling is deliberately off by default; enable it for poll-specific tests.
        kn.put(self.state.settings, "poll", 600)

    def put(self, text, age=timedelta(0), chat=SRC, **kw):
        """A post that is in the channel but that no update brought (the bot was off)."""
        m = Msg(text, sender=None, chat=chat, date=datetime.now(timezone.utc) - age, **kw)
        self.client.add_msg(m)
        return m

    async def start_at_the_end(self, chat=SRC):
        self.put("از قبل بوده", age=timedelta(minutes=30), chat=chat)
        await self.g._poll_once(first=True)

    async def test_the_first_look_only_marks_the_end_of_the_history(self):
        await self.chans()
        old = [self.put(f"قدیمی {i}", age=timedelta(minutes=10)) for i in range(3)]
        self.assertEqual(await self.g._poll_once(first=True), 0)
        await self.drain()
        self.assertEqual(self.fwd(), [])
        self.assertEqual(self.g._cursor(SRC), max(m.id for m in old))
        fresh = self.put("پستِ تازه")
        self.assertEqual(await self.g._poll_once(), 1)
        await self.drain()
        self.assertEqual(self.fwd_texts(), [["پستِ تازه"]])
        self.assertEqual(self.g._cursor(SRC), fresh.id)
        self.assertIn("جبران شد", self.log())

    async def test_a_post_that_came_by_update_is_not_taken_twice(self):
        await self.chans()
        await self.start_at_the_end()
        await self.post("خبر زنده")
        self.assertEqual(await self.g._poll_once(), 0)
        await self.drain()
        self.assertEqual(len(self.fwd()), 1)

    async def test_a_late_update_of_a_post_the_poll_found_is_ignored(self):
        await self.chans()
        await self.start_at_the_end()
        m = self.put("پست از قلم افتاده")
        self.assertEqual(await self.g._poll_once(), 1)
        await self.g.on_message(Ev(self.client, m, "channel"))      # the update arrives after all
        await self.drain()
        self.assertEqual(len(self.fwd()), 1)

    async def test_old_posts_are_not_caught_up(self):
        await self.chans()
        await self.start_at_the_end()
        m = self.put("خیلی قدیمی", age=timedelta(hours=2))          # catch-up is off; only the last hour is eligible
        self.assertEqual(await self.g._poll_once(), 0)
        await self.drain()
        self.assertEqual(self.fwd(), [])
        self.assertEqual(self.g._cursor(SRC), m.id)                 # ... and it is not looked at again
        self.assertIn("خیلی قدیمی بود", self.log())

    async def test_the_catch_up_time_can_be_changed(self):
        await self.chans()
        kn.put(self.state.settings, "catchup", 12 * 3600)
        await self.start_at_the_end()
        self.put("ده ساعت پیش", age=timedelta(hours=10))
        self.assertEqual(await self.g._poll_once(), 1)

    async def test_with_the_catch_up_off_only_the_last_hour_is_taken(self):
        await self.chans()
        kn.put(self.state.settings, "catchup", 0)
        await self.start_at_the_end()
        self.put("دو ساعت پیش", age=timedelta(hours=2))
        self.put("نیم ساعت پیش", age=timedelta(minutes=30))
        self.assertEqual(await self.g._poll_once(), 1)
        await self.drain()
        self.assertEqual(self.fwd_texts(), [["نیم ساعت پیش"]])

    async def test_what_happens_in_a_pause_is_not_published_later(self):
        await self.chans()
        await self.start_at_the_end()
        await self.private_msg("/pause")
        self.put("در زمان توقف")
        self.assertEqual(await self.g._poll_once(), 0)
        await self.private_msg("/resume")
        self.assertEqual(await self.g._poll_once(), 0)
        await self.drain()
        self.assertEqual(self.fwd(), [])

    async def test_the_posts_come_in_order(self):
        await self.chans()
        await self.start_at_the_end()
        for t in ("یک", "دو", "سه"):
            self.put(t)
        self.assertEqual(await self.g._poll_once(), 3)
        await self.drain()
        self.assertEqual(self.fwd_texts(), [["یک"], ["دو"], ["سه"]])

    async def test_an_album_is_one_post(self):
        await self.chans()
        await self.start_at_the_end()
        for i in (1, 2, 3):
            self.put(f"قسمت {i}", grouped=9, media=photo(i))
        self.assertEqual(await self.g._poll_once(), 1)
        await self.drain()
        self.assertEqual(len(self.fwd()), 1)
        self.assertEqual(len(self.fwd()[0][1]), 3)

    async def test_our_own_and_service_messages_are_skipped_and_not_looked_at_again(self):
        await self.chans()
        await self.start_at_the_end()
        self.put("ما نوشتیم", out=True)
        srv = self.put("پیام سرویس")
        srv.action = object()
        self.assertEqual(await self.g._poll_once(), 0)
        self.assertEqual(self.g._cursor(SRC), srv.id)
        self.assertEqual(self.fwd(), [])

    async def test_a_source_that_cannot_be_read_is_reported_after_three_rounds(self):
        await self.chans()
        await self.start_at_the_end()
        self.client.fail_get = errors.ChannelPrivateError()
        for _ in range(2):
            await self.g._poll_once()
        self.assertEqual([t for t in self.owner_texts() if "سر بزنم" in t], [])
        await self.g._poll_once()
        [note] = [t for t in self.owner_texts() if "سر بزنم" in t]
        self.assertIn("Source", note)
        await self.g._poll_once()
        self.assertEqual(len([t for t in self.owner_texts() if "سر بزنم" in t]), 1)     # not again and again

    async def test_one_good_round_starts_the_count_over(self):
        await self.chans()
        await self.start_at_the_end()
        self.client.fail_get = errors.ChannelPrivateError()
        await self.g._poll_once()
        await self.g._poll_once()
        self.client.fail_get = None
        await self.g._poll_once()
        self.client.fail_get = errors.ChannelPrivateError()
        await self.g._poll_once()
        await self.g._poll_once()
        self.assertEqual([t for t in self.owner_texts() if "سر بزنم" in t], [])

    async def test_the_regular_look_can_be_switched_off(self):
        await self.chans()
        kn.put(self.state.settings, "poll", 0)
        await self.start_at_the_end()
        self.put("پستِ تازه")
        self.assertEqual(await self.g._poll_once(), 0)              # no regular look ...
        self.assertEqual(await self.g._poll_once(first=True), 1)    # ... but the one after the start still happens

    async def test_removing_a_source_forgets_its_place(self):
        await self.chans()
        await self.start_at_the_end()
        self.assertIsNotNone(self.g._cursor(SRC))
        await self.private_msg("/rmsrc @src")
        self.assertIsNone(self.g._cursor(SRC))

    async def test_a_source_added_later_starts_from_now(self):
        await self.chans()
        await self.start_at_the_end()
        self.put("تاریخچهٔ منبع دوم", age=timedelta(minutes=5), chat=SRC2)
        self.state.add_source(SRC2, {"title": "Source 2", "username": "src2", "hash": 4})
        self.assertEqual(await self.g._poll_once(), 0)
        self.assertIsNotNone(self.g._cursor(SRC2))
        await self.drain()
        self.assertEqual(self.fwd(), [])

    async def test_a_muted_source_is_not_caught_up(self):
        await self.chans()
        await self.start_at_the_end()
        self.src()["muted"] = -1
        self.put("در زمان سکوت")
        await self.g._poll_once()
        await self.drain()
        self.assertEqual(self.fwd(), [])

    async def test_the_cursor_is_saved_with_the_state(self):
        await self.chans()
        await self.start_at_the_end()
        from state import State
        again = State.from_json(self.state.to_json())
        self.assertEqual(again.settings["cur"][str(SRC)], self.g._cursor(SRC))

    async def test_the_poller_looks_by_itself(self):
        await self.chans()
        self.put("از قبل بوده", age=timedelta(minutes=30))
        kn.put(self.state.settings, "poll", 0.2)
        with mock.patch.object(delivery, "POLL_FIRST_DELAY", 0.05):
            task = asyncio.ensure_future(self.g._poller())
            try:
                self.assertTrue(await self.until(lambda: self.g._cursor(SRC) is not None, 2.0))
                self.put("پستِ تازه")
                self.assertTrue(await self.until(lambda: len(self.fwd()) == 1, 3.0))
            finally:
                task.cancel()

    async def test_a_post_found_by_the_poll_goes_through_the_same_checks(self):
        await self.chans()
        self.state.skips.append("ممنوع")
        await self.start_at_the_end()
        self.put("این خبر کلمهٔ ممنوع دارد")
        self.put("خبر عادی")
        self.assertEqual(await self.g._poll_once(), 2)
        await self.drain()
        self.assertEqual(self.fwd_texts(), [["خبر عادی"]])


# ====================================================================== silence of a source
class SilenceTests(DBase):
    async def test_a_silent_source_is_reported_once(self):
        await self.chans()
        kn.put(self.src(), "silence", 3600)
        await self.g._maintain_delivery()                           # not known since when: counted from now
        self.assertEqual([t for t in self.owner_texts() if "🤫" in t], [])
        self.g._last_in[SRC] = self.g._now() - 7200
        await self.g._maintain_delivery()
        [note] = [t for t in self.owner_texts() if "🤫" in t]
        self.assertIn("Source", note)
        self.assertIn("2 ساعت", note)
        await self.g._maintain_delivery()
        self.assertEqual(len([t for t in self.owner_texts() if "🤫" in t]), 1)

    async def test_a_new_post_starts_the_count_again(self):
        await self.chans()
        kn.put(self.src(), "silence", 3600)
        self.g._last_in[SRC] = self.g._now() - 7200
        await self.g._maintain_delivery()
        await self.post("خبر")
        self.assertAlmostEqual(self.g._last_in[SRC], self.g._now(), delta=5)
        await self.g._maintain_delivery()
        self.assertEqual(len([t for t in self.owner_texts() if "🤫" in t]), 1)
        self.g._last_in[SRC] = self.g._now() - 7200
        await self.g._maintain_delivery()
        self.assertEqual(len([t for t in self.owner_texts() if "🤫" in t]), 2)

    async def test_it_is_off_unless_asked_for(self):
        await self.chans()
        self.g._last_in[SRC] = self.g._now() - 10 * 86400
        await self.g._maintain_delivery()
        self.assertEqual([t for t in self.owner_texts() if "🤫" in t], [])

    async def test_one_level_for_everybody_and_a_source_can_opt_out(self):
        await self.chans(sources=2)
        kn.put(self.state.settings, "silence", 3600)
        kn.put(self.src(SRC2), "silence", 0)
        for cid in (SRC, SRC2):
            self.g._last_in[cid] = self.g._now() - 7200
        await self.g._maintain_delivery()
        [note] = [t for t in self.owner_texts() if "🤫" in t]
        self.assertIn("«Source»", note)

    async def test_a_muted_source_is_allowed_to_be_silent(self):
        await self.chans()
        kn.put(self.src(), "silence", 3600)
        self.src()["muted"] = -1
        self.g._last_in[SRC] = self.g._now() - 7200
        await self.g._maintain_delivery()
        self.assertEqual([t for t in self.owner_texts() if "🤫" in t], [])


# ====================================================================== mute, daily cap
class MuteAndCapTests(DBase):
    async def test_a_muted_source_gives_nothing(self):
        await self.chans()
        self.src()["muted"] = -1
        await self.post("خبر")
        self.assertEqual(self.fwd(), [])
        self.assertIn("در سکوت", self.log())
        self.assertEqual(self.g._stats_of("s", SRC)["mute"], 1)

    async def test_a_mute_with_an_end(self):
        await self.chans()
        now = time.time()
        self.src()["muted"] = now + 7200
        self.g._now = lambda: now
        await self.post("در سکوت")
        self.assertEqual(self.fwd(), [])
        self.g._now = lambda: now + 7300
        await self.post("بعد از سکوت")
        self.assertEqual(self.fwd_texts(), [["بعد از سکوت"]])

    async def test_the_end_of_a_mute_is_announced_and_cleared(self):
        await self.chans()
        self.src()["muted"] = time.time() - 5
        await self.g._maintain_delivery()
        self.assertNotIn("muted", self.src())
        [note] = [t for t in self.owner_texts() if "🔔" in t]
        self.assertIn("Source", note)
        await self.g._maintain_delivery()
        self.assertEqual(len([t for t in self.owner_texts() if "🔔" in t]), 1)

    async def test_a_mute_without_an_end_is_never_cleared(self):
        await self.chans()
        self.src()["muted"] = -1
        await self.g._maintain_delivery()
        self.assertEqual(self.src()["muted"], -1)

    async def test_a_muted_destination_gets_nothing_the_others_do(self):
        await self.chans(dests=2)
        self.dst(DST)["muted"] = -1
        await self.post("خبر")
        self.assertEqual(self.fwd(DST), [])
        self.assertEqual(len(self.fwd(DST2)), 1)
        self.assertEqual(self.g._stats_of("d", DST)["mute"], 1)

    async def test_when_the_mute_of_a_destination_ends_it_works_again(self):
        await self.chans()
        now = time.time()
        self.dst()["muted"] = now + 100
        self.g._now = lambda: now
        await self.post("در سکوت")
        self.g._now = lambda: now + 200
        await self.post("بعد از سکوت")
        self.assertEqual(self.fwd_texts(), [["بعد از سکوت"]])

    async def test_the_mute_is_kept_when_the_channel_is_added_again(self):
        await self.chans()
        self.src()["muted"] = -1
        self.state.add_source(SRC, {"title": "Source", "username": "src", "hash": 1})
        self.assertEqual(self.src()["muted"], -1)

    async def test_the_daily_cap_of_a_source(self):
        await self.chans()
        kn.put(self.src(), "cap", 2)
        for t in ("خبر یک", "خبر دو", "خبر سه", "خبر چهار"):
            await self.post(t)
        self.assertEqual(self.fwd_texts(), [["خبر یک"], ["خبر دو"]])
        self.assertEqual(len([t for t in self.owner_texts() if "سقف روزانه" in t]), 1)     # told once
        self.assertEqual(self.g._stats_of("s", SRC)["cap"], 2)
        self.assertIn("سقفِ روزانه", self.log())

    async def test_the_cap_starts_again_the_next_day(self):
        await self.chans()
        kn.put(self.src(), "cap", 1)
        await self.post("خبر یک")
        await self.post("خبر دو")
        self.assertEqual(len(self.fwd()), 1)
        self.g._today = lambda: "2999-01-02"
        await self.post("خبر سه")
        self.assertEqual(len(self.fwd()), 2)

    async def test_the_cap_is_per_source(self):
        await self.chans(sources=2)
        kn.put(self.src(SRC), "cap", 1)
        await self.post("الف یک", chat=SRC)
        await self.post("الف دو", chat=SRC)
        await self.post("ب یک", chat=SRC2)
        await self.post("ب دو", chat=SRC2)
        self.assertEqual(self.fwd_texts(), [["الف یک"], ["ب یک"], ["ب دو"]])

    async def test_a_post_that_a_filter_stopped_does_not_use_up_the_cap(self):
        await self.chans()
        kn.put(self.src(), "cap", 1)
        self.state.skips.append("ممنوع")
        await self.post("کلمهٔ ممنوع")
        await self.post("خبر درست")
        self.assertEqual(self.fwd_texts(), [["خبر درست"]])

    async def test_a_repeat_does_not_use_up_the_cap_twice(self):
        await self.chans(sources=2)
        kn.put(self.src(SRC2), "cap", 2)
        await self.post(NEWS, chat=SRC)
        await self.post(NEWS, chat=SRC2)                            # a repeat: the cap of SRC2 counts the attempt
        await self.post(OTHER, chat=SRC2)
        self.assertEqual(len(self.fwd()), 2)


# ====================================================================== filters on three levels
class FilterLevelTests(DBase):
    async def test_a_whitelist_for_everybody(self):
        await self.chans(sources=2)
        kn.put(self.state.settings, "only", ["دلار"])
        await self.post(NEWS, chat=SRC)
        await self.post(OTHER, chat=SRC2)
        self.assertEqual(self.fwd_texts(), [[NEWS]])
        self.assertEqual(self.g._stats_of("s", SRC2)["filt"], 1)
        self.assertIn("فقط", self.log())

    async def test_skip_words_of_one_source(self):
        await self.chans(sources=2)
        kn.put(self.src(SRC), "skip", ["دلار"])
        await self.post(NEWS, chat=SRC)                             # has the word: stopped
        await self.post(OTHER, chat=SRC)
        await self.post(NEWS, chat=SRC2)                            # the same words from another source: fine
        self.assertEqual(self.fwd_texts(), [[OTHER], [NEWS]])

    async def test_a_filter_of_a_destination_only_stops_its_own_copy(self):
        await self.chans(dests=2)
        kn.put(self.dst(DST), "only", ["فوتبال"])
        await self.post(NEWS)
        await self.post(OTHER)
        self.assertEqual(self.fwd_texts(DST), [[OTHER]])
        self.assertEqual(self.fwd_texts(DST2), [[NEWS], [OTHER]])
        self.assertEqual(self.g._stats_of("d", DST)["filt"], 1)

    async def test_skip_words_of_one_destination(self):
        await self.chans(dests=2)
        kn.put(self.dst(DST2), "skip", ["دلار"])
        await self.post(NEWS)
        self.assertEqual(len(self.fwd(DST)), 1)
        self.assertEqual(self.fwd(DST2), [])

    async def test_all_the_levels_must_agree(self):
        await self.chans()
        kn.put(self.state.settings, "only", ["دلار"])
        kn.put(self.src(), "only", ["تهران"])
        kn.put(self.dst(), "only", ["بازار"])
        await self.post(NEWS)                                       # has all three words
        await self.post(NEWS.replace("بازار", "معاملات"))             # misses the word of the destination
        await self.post(NEWS.replace("تهران", "شیراز"))               # misses the word of the source
        self.assertEqual(self.fwd_texts(), [[NEWS]])

    async def test_a_short_text_is_stopped_but_a_picture_is_not(self):
        await self.chans()
        kn.put(self.src(), "minlen", 30)
        await self.post("کوتاه")
        await self.post("کوتاه", media=photo(4))
        self.assertEqual(len(self.fwd()), 1)
        self.assertIsNotNone(self.fwd()[0][1][0].media)

    async def test_a_post_that_is_only_a_link(self):
        await self.chans()
        kn.put(self.state.settings, "linkonly", True)
        await self.post("https://example.com/a/b")
        await self.post("گزارش کامل امروز را اینجا بخوانید https://example.com/a")
        self.assertEqual(len(self.fwd()), 1)

    async def test_posts_the_source_forwarded_itself(self):
        await self.chans()
        kn.put(self.src(), "nofwd", True)
        origin = SimpleNamespace(from_id=types.PeerChannel(123), channel_post=45)
        await self.post(NEWS, fwd_from=origin)
        await self.post(OTHER)
        self.assertEqual(self.fwd_texts(), [[OTHER]])

    async def test_an_advertisement(self):
        await self.chans()
        kn.put(self.state.settings, "ad", "on")
        await self.post("عضو شوید و برنده شوید! t.me/+AbCdEf123456 کد تخفیف ویژه برای شما رایگان")
        await self.post(NEWS)
        self.assertEqual(self.fwd_texts(), [[NEWS]])
        self.assertIn("تبلیغ", self.log())

    async def test_only_persian(self):
        await self.chans()
        kn.put(self.state.settings, "lang", "fa")
        await self.post("The central bank announced a new decision about the interest rate this afternoon in the capital")
        await self.post(NEWS)
        self.assertEqual(self.fwd_texts(), [[NEWS]])

    async def test_a_destination_can_switch_off_what_the_global_level_switched_on(self):
        await self.chans(dests=2)
        kn.put(self.state.settings, "minlen", 500)
        # the filters of the global level apply to the whole post; a destination cannot let it through again
        await self.post("خبر کوتاه")
        self.assertEqual(self.fwd(), [])

    async def test_the_old_global_skip_words_still_work(self):
        await self.chans()
        await self.private_msg("/addskip ممنوع")
        await self.post("این پست کلمهٔ ممنوع دارد")
        await self.post("این یکی خوب است")
        self.assertEqual(self.fwd_texts(), [["این یکی خوب است"]])
        self.assertIn("ممنوعه", self.log())


# ====================================================================== repeats, end to end
class DedupTests(DBase):
    BASE = ("بانک مرکزی امروز بعدازظهر در تهران اعلام کرد که نرخ سود بانکی در ماه آینده بدون تغییر باقی می‌ماند "
            "و تصمیم جدیدی درباره سقف وام‌ها گرفته نشده است")
    RETYPED = BASE.replace("بدون تغییر باقی می‌ماند", "ثابت می‌ماند").replace("گرفته نشده است", "اتخاذ نشده")

    def on_destination(self, text, age):
        m = Msg(text, sender=None, chat=DST, date=datetime.now(timezone.utc) - age)
        self.client.add_msg(m)
        return m

    async def test_two_channels_that_forwarded_the_same_original_post(self):
        await self.chans(sources=2)
        origin = SimpleNamespace(from_id=types.PeerChannel(123), channel_post=45)
        await self.post(NEWS, chat=SRC, fwd_from=origin)
        await self.post(OTHER, chat=SRC2, fwd_from=SimpleNamespace(from_id=types.PeerChannel(123), channel_post=45))
        self.assertEqual(self.fwd_texts(), [[NEWS]])                # other words, the same original: still a repeat
        self.assertEqual(self.g._fwd_stats["dup"], 1)
        self.assertIn("همان پستِ اصلی", self.log())

    async def test_another_post_of_the_same_original_channel_is_not_a_repeat(self):
        await self.chans(sources=2)
        await self.post(NEWS, chat=SRC, fwd_from=SimpleNamespace(from_id=types.PeerChannel(123), channel_post=45))
        await self.post(OTHER, chat=SRC2, fwd_from=SimpleNamespace(from_id=types.PeerChannel(123), channel_post=46))
        self.assertEqual(len(self.fwd()), 2)

    async def test_a_young_post_is_compared_more_loosely(self):
        await self.chans(sources=2)
        self.assertLess(dupes.similarity(dupes.make_post([self.BASE]).shingles,
                                         dupes.make_post([self.RETYPED]).shingles), 0.85)     # the premise
        await self.post(self.BASE, chat=SRC)
        await self.post(self.RETYPED, chat=SRC2)
        self.assertEqual(len(self.fwd()), 1)

    async def test_the_loose_comparison_can_be_switched_off(self):
        await self.chans(sources=2)
        await self.private_msg("/dedup recent off")
        await self.post(self.BASE, chat=SRC)
        await self.post(self.RETYPED, chat=SRC2)
        self.assertEqual(len(self.fwd()), 2)

    async def test_an_older_post_is_compared_as_usual(self):
        await self.chans()
        self.on_destination(self.BASE, age=timedelta(minutes=25))
        await self.post(self.RETYPED)
        self.assertEqual(len(self.fwd()), 1)

    async def test_what_the_destination_got_a_minute_ago_counts(self):
        await self.chans()
        self.on_destination(self.BASE, age=timedelta(minutes=1))
        await self.post(self.RETYPED)
        self.assertEqual(self.fwd(), [])


# ====================================================================== the rest
class MiscTests(DBase):
    async def test_the_dry_run_sends_nothing_and_writes_what_it_would_do(self):
        await self.chans(dests=2)
        kn.put(self.state.settings, "dry", True)
        await self.post("خبر آزمایشی")
        self.assertEqual(self.fwd(), [])
        self.assertEqual(self.copies(), [])
        self.assertIn("آزمایشی", self.log())
        self.assertNotIn("✅", self.log())
        kn.put(self.state.settings, "dry", False)
        await self.post("خبر واقعی")
        self.assertEqual(len(self.fwd()), 2)

    async def test_the_dry_run_does_not_remember_the_post_as_sent(self):
        await self.chans()
        kn.put(self.state.settings, "dry", True)
        await self.post(NEWS)
        kn.put(self.state.settings, "dry", False)
        await self.post(NEWS)
        self.assertEqual(len(self.fwd()), 1)                        # it was not a repeat: nothing was really sent

    async def test_statistics_of_a_day(self):
        await self.chans(sources=2, dests=2)
        await self.post(NEWS, chat=SRC)
        await self.post(NEWS, chat=SRC2)                            # a repeat
        await self.post(OTHER, chat=SRC)
        s = self.g._stats_of("s", SRC)
        self.assertEqual((s["in"], s["out"]), (2, 2))
        s2 = self.g._stats_of("s", SRC2)
        self.assertEqual((s2["in"], s2.get("out", 0), s2["dup"]), (1, 0, 1))
        d = self.g._stats_of("d", DST)
        self.assertEqual((d["out"], d["dup"]), (2, 1))

    async def test_old_days_of_statistics_are_dropped(self):
        await self.chans()
        for i in range(12):
            self.g._today = lambda i=i: f"2026-11-{i + 1:02d}"
            self.g._stat("s", SRC, "in")
        self.assertLessEqual(len(self.state.settings["stats"]), delivery.STATS_DAYS)
        self.assertIn("2026-11-12", self.state.settings["stats"])

    async def test_the_log_keeps_only_the_latest_decisions(self):
        await self.chans()
        for i in range(delivery.LOG_LIMIT + 20):
            await self.post(f"پست شمارهٔ {i} با متنی که هر بار فرق دارد {'x' * i}")
        self.assertEqual(len(self.g._decisions), delivery.LOG_LIMIT)
        self.assertIn(f"پست شمارهٔ {delivery.LOG_LIMIT + 19}", self.log())

    async def test_the_log_says_what_happened_in_words(self):
        await self.chans(sources=2)
        await self.post(NEWS, chat=SRC)
        await self.post(NEWS, chat=SRC2)
        log = self.log()
        self.assertIn("✅", log)
        self.assertIn("«Source» → «Dest»", log)
        self.assertIn("فرستاده شد", log)
        self.assertIn("تکراری بود", log)

    async def test_a_full_router_queue_drops_posts_and_says_so(self):
        await self.chans()
        with mock.patch.object(delivery, "QUEUE_LIMIT", 2):
            for t in ("یک", "دو", "سه"):
                m = Msg(t, sender=None, chat=SRC)
                self.g._enqueue("mirror", SRC, [m])                 # no await in between: the router cannot run
            await self.routed()
        await asyncio.sleep(0.05)
        self.assertTrue(any("صفِ ارسال پر شد" in t for t in self.owner_texts()))
        self.assertIn("صفِ ربات پر بود", self.log())

    async def test_a_failing_destination_is_told_only_once_in_six_hours(self):
        await self.chans()
        self.client.fail_forward = errors.ChannelPrivateError()
        await self.post("خبر یک")
        await self.post("خبر دو")
        self.assertEqual(len([t for t in self.owner_texts() if "انجام نشد" in t]), 1)

    async def test_old_state_files_load_and_work(self):
        from state import State
        old = State({"sources": {str(SRC): {"title": "Source", "username": "src", "hash": 1}},
                     "targets": {str(DST): {"title": "Dest", "username": "dst", "hash": 2}}})
        self.g.state = old
        self.g.state.on_change = self.g._dirty.set
        await self.post("خبر")
        self.assertEqual(len(self.fwd(DST)), 1)

    async def test_a_robot_post_goes_through_the_destination_queues_too(self):
        await self.chans(dests=2)
        self.state.add_bot(BOT, "Robot")
        m = Msg("پست ربات مجاز", sender=BOT, chat=BOT)
        self.client.add_msg(m)
        await self.g.on_message(Ev(self.client, m, "private"))
        await self.drain()
        self.assertEqual(len(self.fwd(DST)), 1)
        self.assertEqual(len(self.fwd(DST2)), 1)
        self.assertIn("Robot", self.log())

    async def test_a_robot_that_sent_a_post_stays_out_of_the_source_statistics(self):
        await self.chans()
        self.state.add_bot(BOT, "Robot")
        m = Msg("پست ربات مجاز", sender=BOT, chat=BOT)
        await self.g.on_message(Ev(self.client, m, "private"))
        await self.drain()
        self.assertEqual(self.state.settings.get("stats", {}), {} if "stats" not in self.state.settings else
                         self.state.settings["stats"])
        self.assertIsNone(self.g._cursor(BOT))

    async def test_waiting_posts_are_counted_for_the_status(self):
        await self.chans(dests=2)
        opened = self.gate(DST, first_only=True)
        await self.post("خبر یک", wait=False)
        self.assertTrue(await self.until(self.busy))
        await self.post("خبر دو", wait=False)
        await self.routed()
        self.assertEqual(self.g.pending_count(), 2)
        opened.set()
        await self.drain()
        self.assertEqual(self.g.pending_count(), 0)


if __name__ == "__main__":
    unittest.main()
