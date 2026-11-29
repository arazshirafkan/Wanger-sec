"""Behaviour tests for publishing: per-robot destinations and daily limits, the kill switch,
duplicate protection, copy mode and text replacing (fake Telethon, no network).

Run:  python tests/behaviour/test_publishing.py
"""
import asyncio
import os
import sys
import time
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fakes import (BOT, DST, DST2, MEMBER, OWNER, SRC, AlbumEv, Base, Ev, Msg, errors, make_cfg,  # noqa: E402
                   types)

BOT2 = 4343


class PubBase(Base):
    async def setUp2(self):
        self.state.add_source(SRC, {"title": "Source", "username": "src", "hash": 1})
        self.state.add_target(DST, {"title": "Dest", "username": "dst", "hash": 2})
        self.state.add_target(DST2, {"title": "Dest2", "username": "dst2", "hash": 3})
        self.state.add_bot(BOT, "@pub")
        self.state.add_bot(BOT2, "@pub2")

    async def publish(self, text="", sender=BOT, **kw):
        m, _ = await self.private_msg(text, sender=sender, **kw)
        await self.drain()
        return m

    async def source_post(self, text="", **kw):
        m = Msg(text, sender=None, chat=SRC, **kw)
        await self.g.on_message(Ev(self.client, m, "channel"))
        await self.drain()
        return m

    def forwarded_to(self):
        return [p[1] for p, _, _ in self.client.forwarded]

    def copies(self, cid=None):
        out = [s for s in self.client.sent if isinstance(s.chat, tuple)]
        return [s for s in out if cid is None or s.chat == ("peer", cid)]

    async def tick(self, seconds=0.05):
        await asyncio.sleep(seconds)


# ========================================================== 18. per-robot destinations and limits
class BotDestinationTests(PubBase):
    async def test_a_robot_can_be_limited_to_some_channels(self):
        await self.setUp2()
        _, ev = await self.private_msg("/botdst @pub @dst")
        self.assertEqual(self.state.bot_dst(BOT), [DST], ev.replies)
        await self.publish("from the limited robot")
        await self.publish("from the free robot", sender=BOT2)
        self.assertEqual([p for p, _, _ in self.client.forwarded],
                         [("peer", DST), ("peer", DST), ("peer", DST2)])

    async def test_all_and_none(self):
        await self.setUp2()
        await self.private_msg("/botdst @pub @dst2")
        await self.private_msg("/botdst @pub all")
        self.assertIsNone(self.state.bot_dst(BOT))
        await self.private_msg("/botdst @pub none")
        self.assertEqual(self.state.bot_dst(BOT), [])
        await self.publish("nowhere to go")
        await self.publish("still nowhere")
        self.assertEqual(self.client.forwarded, [])
        told = [t for t in self.client.texts(OWNER) if "هیچ مقصد مجازی" in t]
        self.assertEqual(len(told), 1)

    async def test_a_removed_channel_never_widens_a_restriction(self):
        await self.setUp2()
        await self.private_msg("/botdst @pub @dst")
        await self.private_msg("/rmdst @dst")
        self.assertEqual(self.state.bot_dst(BOT), [])
        await self.publish("must not go to dst2")
        self.assertEqual(self.client.forwarded, [])

    async def test_mistakes(self):
        await self.setUp2()
        _, ev = await self.private_msg("/botdst @nobody @dst")
        self.assertIn("در فهرست نیست", ev.replies[0])
        _, ev = await self.private_msg("/botdst @pub @unknown")
        self.assertIn("جزو کانال‌های مقصد نیست", ev.replies[0])
        self.assertIsNone(self.state.bot_dst(BOT))
        _, ev = await self.private_msg("/botdst")
        self.assertIn("فرمت", ev.replies[0])
        _, ev = await self.private_msg("/botdst @pub")
        self.assertIn("همهٔ مقصدها", ev.replies[0])

    async def test_mirrored_channel_posts_ignore_robot_limits(self):
        await self.setUp2()
        await self.private_msg("/botdst @pub none")
        await self.source_post("channel news")
        self.assertEqual(len(self.client.forwarded), 2)

    async def test_strangers_cannot_change_it(self):
        await self.setUp2()
        await self.private_msg("/botdst @pub none", sender=MEMBER)
        self.assertIsNone(self.state.bot_dst(BOT))


class DailyCapTests(PubBase):
    async def test_a_robot_cannot_pass_its_daily_limit(self):
        await self.setUp2()
        _, ev = await self.private_msg("/botcap @pub 2")
        self.assertEqual(self.state.bot_cap(BOT), 2, ev.replies)
        for i in range(4):
            await self.publish(f"post number {i}")
        await self.tick()
        self.assertEqual(len(self.client.forwarded), 4)                     # 2 posts x 2 channels
        told = [t for t in self.client.texts(OWNER) if "سقف روزانه" in t]
        self.assertEqual(len(told), 1)
        await self.publish("another robot is free", sender=BOT2)
        self.assertEqual(len(self.client.forwarded), 6)

    async def test_a_new_day_resets_the_count(self):
        await self.setUp2()
        await self.private_msg("/botcap @pub 1")
        await self.publish("first")
        await self.publish("second")
        self.assertEqual(len(self.client.forwarded), 2)
        self.g._bot_day[BOT][0] = "2000-01-01"
        await self.publish("third")
        self.assertEqual(len(self.client.forwarded), 4)

    async def test_remove_the_limit(self):
        await self.setUp2()
        await self.private_msg("/botcap @pub 1")
        await self.private_msg("/botcap @pub off")
        self.assertIsNone(self.state.bot_cap(BOT))
        for i in range(3):
            await self.publish(f"p{i}")
        self.assertEqual(len(self.client.forwarded), 6)

    async def test_bad_numbers(self):
        await self.setUp2()
        for text in ("/botcap", "/botcap @pub abc", "/botcap @pub -3", "/botcap @pub 99999"):
            _, ev = await self.private_msg(text)
            self.assertIn("فرمت", ev.replies[0], text)
        _, ev = await self.private_msg("/botcap @nobody 5")
        self.assertIn("در فهرست نیست", ev.replies[0])
        _, ev = await self.private_msg("/botcap @pub")
        self.assertIn("بدون سقف", ev.replies[0])

    async def test_bots_listing(self):
        await self.setUp2()
        await self.private_msg("/botdst @pub @dst")
        await self.private_msg("/botcap @pub 5")
        await self.publish("one")
        _, ev = await self.private_msg("/bots")
        text = ev.replies[0]
        self.assertIn("@pub", text)
        self.assertIn("Dest", text)
        self.assertIn("سقف روزانه: 5", text)
        self.assertIn("امروز: 1", text)
        self.assertIn("@pub2", text)
        self.assertIn("همهٔ مقصدها", text)


# =============================================================== kill switch
class PauseTests(PubBase):
    async def test_pause_stops_everything_and_resume_restarts(self):
        await self.setUp2()
        _, ev = await self.private_msg("/pause")
        self.assertTrue(self.state.paused)
        self.assertIn("متوقف شد", ev.replies[0])
        await self.publish("while paused")
        await self.source_post("channel news while paused")
        await self.tick()
        self.assertEqual(self.client.forwarded, [])
        told = [t for t in self.client.texts(OWNER) if "انتشار متوقف است" in t]
        self.assertEqual(len(told), 1)                                      # once, not for every post
        _, ev = await self.private_msg("/pause")
        self.assertIn("از قبل", ev.replies[0])
        _, ev = await self.private_msg("/resume")
        self.assertFalse(self.state.paused)
        await self.publish("after the pause")
        self.assertEqual(len(self.client.forwarded), 2)
        _, ev = await self.private_msg("/resume")
        self.assertIn("از قبل", ev.replies[0])

    async def test_posts_waiting_in_the_queue_are_dropped_by_pause(self):
        await self.setUp2()
        self.g._enqueue("publish", BOT, [Msg("queued", sender=BOT, chat=BOT)])
        self.assertEqual(self.g.queue.qsize(), 1)
        # the worker has not run yet (no await in between)
        _, ev = await self.private_msg("/pause")
        self.assertIn("حذف شد", ev.replies[0])
        await self.tick()
        self.assertEqual(self.client.forwarded, [])

    async def test_pause_survives_a_restart(self):
        await self.setUp2()
        await self.private_msg("/pause")
        again = type(self.state).from_json(self.state.to_json())
        self.assertTrue(again.paused)

    async def test_delivery_checks_the_switch_too(self):
        await self.setUp2()
        self.state.set_setting("paused", True)
        await self.g._deliver("publish", BOT, [Msg("late", sender=BOT, chat=BOT)])
        self.assertEqual(self.client.forwarded, [])


# ========================================================== 19. repeated posts
class DedupTests(PubBase):
    async def test_the_same_post_is_not_sent_twice_to_a_channel(self):
        await self.setUp2()
        await self.publish("Big sale today only!")
        await self.publish("big   SALE today only!")                        # same words, other spacing/case
        await self.publish("A different post")
        self.assertEqual(len(self.client.forwarded), 4)                     # 2 posts x 2 channels

    async def test_a_channel_that_missed_it_still_gets_it(self):
        await self.setUp2()
        await self.private_msg("/botdst @pub @dst")
        await self.publish("repeat me")
        await self.private_msg("/botdst @pub all")
        await self.publish("repeat me")
        self.assertEqual([p for p, _, _ in self.client.forwarded],
                         [("peer", DST), ("peer", DST2)])                   # dst2 had not seen it yet

    async def test_failed_sends_are_not_remembered(self):
        await self.setUp2()
        self.client.fail_forward = errors.ChatAdminRequiredError()
        await self.publish("try me")
        self.client.fail_forward = None
        await self.publish("try me")
        self.assertEqual(len(self.client.forwarded), 2)

    async def test_it_can_be_switched_off_and_the_time_changed(self):
        await self.setUp2()
        _, ev = await self.private_msg("/dedup off")
        self.assertEqual(self.state.settings["dedup_hours"], 0)
        await self.publish("again")
        await self.publish("again")
        self.assertEqual(len(self.client.forwarded), 4)
        _, ev = await self.private_msg("/dedup 1")
        self.assertEqual(self.state.settings["dedup_hours"], 1)
        await self.publish("hourly")
        await self.publish("hourly")
        self.assertEqual(len(self.client.forwarded), 6)
        for key in list(self.g._recent):
            self.g._recent[key] -= 2 * 3600                                  # two hours ago
        await self.publish("hourly")
        self.assertEqual(len(self.client.forwarded), 8)
        _, ev = await self.private_msg("/dedup")
        self.assertIn("1 ساعت", ev.replies[0])
        _, ev = await self.private_msg("/dedup abc")
        self.assertIn("فرمت", ev.replies[0])

    async def test_pictures_are_compared_by_the_picture(self):
        await self.setUp2()
        await self.publish("", media=types.MessageMediaPhoto(types.Photo(7)))
        await self.publish("", media=types.MessageMediaPhoto(types.Photo(7)))
        await self.publish("", media=types.MessageMediaPhoto(types.Photo(8)))
        self.assertEqual(len(self.client.forwarded), 4)

    async def test_posts_without_text_or_picture_are_never_blocked(self):
        await self.setUp2()
        await self.publish("", media=types.MessageMediaPoll())
        await self.publish("", media=types.MessageMediaPoll())
        self.assertEqual(len(self.client.forwarded), 4)

    async def test_channel_mirroring_is_protected_too(self):
        await self.setUp2()
        await self.source_post("breaking news")
        await self.source_post("breaking news")
        self.assertEqual(len(self.client.forwarded), 2)

    async def test_the_config_default_is_used_until_changed(self):
        self.g.cfg = make_cfg(dedup_hours=0)
        await self.setUp2()
        await self.publish("same")
        await self.publish("same")
        self.assertEqual(len(self.client.forwarded), 4)
        await self.private_msg("/dedup 5")
        await self.publish("same2")
        await self.publish("same2")
        self.assertEqual(len(self.client.forwarded), 6)


# ================================================ 20. copy mode, replacing and stripping text
class CopyModeTests(PubBase):
    async def test_mode_command(self):
        _, ev = await self.private_msg("/mode")
        self.assertIn("forward", ev.replies[0])
        _, ev = await self.private_msg("/mode copy")
        self.assertEqual(self.state.settings["copy_mode"], "copy")
        _, ev = await self.private_msg("/mode forward")
        self.assertEqual(self.state.settings["copy_mode"], "forward")
        _, ev = await self.private_msg("/mode teleport")
        self.assertIn("forward", ev.replies[0])

    async def test_copy_sends_a_new_message(self):
        await self.setUp2()
        await self.private_msg("/mode copy")
        bold = types.MessageEntityBold(0, 4)
        await self.publish("Hello world", entities=[bold])
        self.assertEqual(self.client.forwarded, [])
        sent = self.copies()
        self.assertEqual([(s.chat, s.text) for s in sent], [(("peer", DST), "Hello world"), (("peer", DST2), "Hello world")])
        ents = sent[0].kw["formatting_entities"]
        self.assertEqual((ents[0].offset, ents[0].length), (0, 4))
        self.assertFalse(sent[0].kw["link_preview"])

    async def test_replace_and_strip_rules_in_copy_mode(self):
        await self.setUp2()
        await self.private_msg("/mode copy")
        await self.private_msg("/addrep @other @mine")
        await self.private_msg("/addstrip Signed by")
        text = "News from @other\nMore from @OTHER channel\nSigned by Bob"
        bold = types.MessageEntityBold(0, 4)
        await self.source_post(text, entities=[bold])
        sent = self.copies(DST)
        self.assertEqual(sent[0].text, "News from @mine\nMore from @mine channel")
        ents = sent[0].kw["formatting_entities"]
        self.assertEqual((ents[0].offset, ents[0].length), (0, 4))
        self.assertEqual(bold.offset, 0)                                    # the original entity is untouched

    async def test_the_rules_do_nothing_in_forward_mode_but_the_owner_is_warned(self):
        await self.setUp2()
        _, ev = await self.private_msg("/addrep @other @mine")
        self.assertIn("/mode copy", ev.replies[0])
        _, ev = await self.private_msg("/addstrip Signed by")
        self.assertIn("/mode copy", ev.replies[0])
        await self.publish("from @other")
        self.assertEqual(len(self.client.forwarded), 2)                     # forwarded untouched
        await self.private_msg("/mode copy")
        _, ev = await self.private_msg("/addrep @x @y")
        self.assertNotIn("/mode copy", ev.replies[0])

    async def test_pictures_keep_their_caption(self):
        await self.setUp2()
        await self.private_msg("/mode copy")
        await self.private_msg("/addrep @other @mine")
        media = types.MessageMediaPhoto(types.Photo(5))
        await self.publish("look @other", media=media)
        self.assertEqual(len(self.client.files), 2)
        peer, f, kw = self.client.files[0]
        self.assertIs(f, media)
        self.assertEqual(kw["caption"], "look @mine")
        self.assertEqual(self.client.forwarded, [])

    async def test_a_post_that_becomes_empty_is_skipped_unless_it_has_a_file(self):
        await self.setUp2()
        await self.private_msg("/mode copy")
        await self.private_msg("/addstrip advert")
        await self.publish("advert only")
        self.assertEqual(self.copies(), [])
        await self.publish("advert only", media=types.MessageMediaPhoto(types.Photo(6)), sender=BOT2)
        self.assertEqual(len(self.client.files), 2)
        self.assertEqual(self.client.files[0][2]["caption"], "")

    async def test_albums_in_copy_mode(self):
        await self.setUp2()
        await self.private_msg("/mode copy")
        await self.private_msg("/addrep @other @mine")
        m1 = types.MessageMediaPhoto(types.Photo(1))
        m2 = types.MessageMediaPhoto(types.Photo(2))
        msgs = [Msg("first @other", sender=BOT, chat=BOT, grouped=5, media=m1),
                Msg("", sender=BOT, chat=BOT, grouped=5, media=m2)]
        for m in msgs:
            await self.g.on_message(Ev(self.client, m, "private"))
        await self.g.on_album(AlbumEv(self.client, msgs, "private", BOT))
        await self.drain()
        self.assertEqual(len(self.client.files), 2)
        peer, files, kw = self.client.files[0]
        self.assertEqual(files, [m1, m2])
        self.assertEqual(kw["caption"], ["first @mine", ""])

    async def test_polls_cannot_be_copied_so_they_are_forwarded(self):
        await self.setUp2()
        await self.private_msg("/mode copy")
        await self.publish("vote!", media=types.MessageMediaPoll())
        self.assertEqual(len(self.client.forwarded), 2)
        self.assertEqual(self.client.forwarded[0][2], {"drop_author": True})

    async def test_link_previews_are_kept(self):
        await self.setUp2()
        await self.private_msg("/mode copy")
        await self.publish("see https://news.example.com/a", media=types.MessageMediaWebPage())
        self.assertTrue(self.copies(DST)[0].kw["link_preview"])

    async def test_url_buttons_in_entities_are_rewritten(self):
        await self.setUp2()
        await self.private_msg("/mode copy")
        await self.private_msg("/addrep t.me/other t.me/mine")
        link = types.MessageEntityTextUrl(0, 5, "https://t.me/other")
        await self.publish("click here", entities=[link])
        ents = self.copies(DST)[0].kw["formatting_entities"]
        self.assertEqual(ents[0].url, "https://t.me/mine")
        self.assertEqual(link.url, "https://t.me/other")

    async def test_mention_by_id_entities_are_dropped_not_sent(self):
        await self.setUp2()
        await self.private_msg("/mode copy")
        ment = types.MessageEntityMentionName(0, 3, 99)
        bold = types.MessageEntityBold(4, 3)
        await self.publish("Bob bold", entities=[ment, bold])
        ents = self.copies(DST)[0].kw["formatting_entities"]
        self.assertEqual([type(e).__name__ for e in ents], ["MessageEntityBold"])

    async def test_flood_wait_is_retried_when_copying(self):
        await self.setUp2()
        await self.private_msg("/mode copy")
        calls = {"n": 0}
        real = self.client.send_message

        async def flaky(entity, text, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise errors.FloodWaitError(0)
            return await real(entity, text, **kw)
        self.client.send_message = flaky
        await self.publish("retry me")
        self.assertEqual(len([s for s in self.client.sent if isinstance(s.chat, tuple)]), 2)

    async def test_copy_failures_are_reported(self):
        await self.setUp2()
        await self.private_msg("/mode copy")

        real = self.client.send_message

        async def broken(entity, text, **kw):
            if isinstance(entity, tuple):                      # a channel: refuse; the owner's chat: fine
                raise errors.ChatAdminRequiredError()
            return await real(entity, text, **kw)
        self.client.send_message = broken
        await self.publish("will fail")
        await self.tick()
        told = [t for t in self.client.texts(OWNER) if "انجام نشد" in t]
        self.assertEqual(len(told), 1)

    async def test_the_config_default_mode(self):
        self.g.cfg = make_cfg(copy_mode="copy")
        await self.setUp2()
        await self.publish("copied by default")
        self.assertEqual(self.client.forwarded, [])
        self.assertEqual(len(self.copies()), 2)
        await self.private_msg("/mode forward")
        await self.publish("now forwarded")
        self.assertEqual(len(self.client.forwarded), 2)


class RewriteRuleCommandTests(PubBase):
    async def test_add_list_remove(self):
        _, ev = await self.private_msg("/addrep @other @mine")
        self.assertIn("ثبت شد", ev.replies[0])
        _, ev = await self.private_msg("/addrep @OTHER @mine2")
        self.assertIn("به‌روز شد", ev.replies[0])
        _, ev = await self.private_msg("/addrep old words => new words")
        self.assertEqual(self.state.rewrites[-1], ["old words", "new words"])
        _, ev = await self.private_msg("/addrep only_remove_me")
        self.assertEqual(self.state.rewrites[-1], ["only_remove_me", ""])
        _, ev = await self.private_msg("/addstrip Signature: Bob")
        self.assertEqual(self.state.strips, ["Signature: Bob"])
        _, ev = await self.private_msg("/addstrip signature: bob")
        self.assertIn("از قبل", ev.replies[0])
        _, ev = await self.private_msg("/reps")
        text = ev.replies[0]
        for part in ("@mine2", "old words", "Signature: Bob", "حالت انتشار"):
            self.assertIn(part, text)
        _, ev = await self.private_msg("/strips")
        self.assertIn("Signature: Bob", ev.replies[0])
        await self.private_msg("/rmrep @other")
        await self.private_msg("/rmrep old words")
        await self.private_msg("/rmrep only_remove_me")
        await self.private_msg("/rmstrip signature: bob")
        self.assertEqual((self.state.rewrites, self.state.strips), ([], []))
        _, ev = await self.private_msg("/reps")
        self.assertIn("ثبت نشده", ev.replies[0])

    async def test_mistakes(self):
        for text in ("/addrep", "/addstrip", "/rmrep", "/rmstrip"):
            _, ev = await self.private_msg(text)
            self.assertIn("فرمت", ev.replies[0] + "فرمت", text)
        _, ev = await self.private_msg("/addrep " + "x" * 300 + " y")
        self.assertIn("بلند", ev.replies[0])
        _, ev = await self.private_msg("/rmrep nothing")
        self.assertIn("چنین", ev.replies[0])
        _, ev = await self.private_msg("/rmstrip nothing")
        self.assertIn("چنین", ev.replies[0])

    async def test_only_the_owner(self):
        await self.private_msg("/addrep @a @b", sender=MEMBER)
        await self.private_msg("/pause", sender=MEMBER)
        await self.private_msg("/mode copy", sender=MEMBER)
        self.assertEqual(self.state.rewrites, [])
        self.assertFalse(self.state.paused)
        self.assertNotIn("copy_mode", self.state.settings)

    async def test_the_group_does_not_see_publishing_commands(self):
        from fakes import G
        _, ev = await self.group_msg("!توقف", sender=OWNER)
        self.assertEqual(ev.replies, [])
        self.assertFalse(self.state.paused)


if __name__ == "__main__":
    unittest.main(verbosity=1)
