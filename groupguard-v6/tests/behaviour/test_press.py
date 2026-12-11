"""Behaviour tests for "press mode": a robot with an admin panel sends this account messages with inline
buttons, and instead of publishing those messages the account presses the button the owner named
(for example «📥 ارسال صف انتشار (1)»). Fake Telethon, no network.

Run:  python tests/behaviour/test_press.py
"""
import asyncio
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fakes import (BOT, DST, DST2, MEMBER, OWNER, AlbumEv, Base, Ev, Msg, errors, inline,  # noqa: E402
                   types)

import pressing  # noqa: E402
import texts  # noqa: E402

BOT2 = 4343
ANSWER = "GetBotCallbackAnswerRequest"

# the keyboards of the screenshot of the music robot
QUEUE_TEXT = "📭 ۱ پست در صف انتشار منتظر ارسال است.\nارسال دستی است: هر وقت خواستی دکمه را بزن."


def queue_kb(n="۱", data=b"pubq"):
    return inline([(f"📥 ارسال صف انتشار ({n})", data)])


def song_kb(i=1):
    return inline([("✅ تأیید برای @Wange…", f"ok:{i}"), ("❌ رد", f"no:{i}")],
                  [("▶️ پخش", f"play:{i}"), ("🎵 کارت آهنگ", f"card:{i}")])


def review_kb():
    return inline([("📝 بررسی", "review")])


class PressBase(Base):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.g.press_delay = 0
        self.g.press_gap = 0
        self.state.add_target(DST, {"title": "Dest", "username": "dst", "hash": 2})
        self.state.add_target(DST2, {"title": "Dest2", "username": "dst2", "hash": 3})
        self.state.add_bot(BOT, "@wanger")
        self.state.add_bot(BOT2, "@other")

    # -------------------------------------------------------------- helpers
    def press_mode(self, *buttons, uid=BOT):
        self.state.set_bot_mode(uid, "press")
        for b in buttons:
            self.state.add_bot_btn(uid, b)

    async def settle(self):
        await asyncio.wait_for(self.g.press_queue.join(), 10)
        await asyncio.sleep(0.01)                    # let the notices that were spawned run

    async def robot_says(self, text="", markup=None, sender=BOT, **kw):
        m, _ = await self.private_msg(text, sender=sender, reply_markup=markup, **kw)
        await self.settle()
        return m

    async def robot_edits(self, m, text=None, markup="same"):
        if text is not None:
            m.message = text
        if markup != "same":
            m.reply_markup = markup
        await self.g.on_edit(Ev(self.client, m, "private"))
        await self.settle()

    def presses(self):
        return [(r.peer, r.msg_id, r.data) for r in self.client.requests_of(ANSWER)]

    def owner_texts(self):
        return self.client.texts(OWNER)

    def told(self, fragment):
        return [t for t in self.owner_texts() if fragment in t]

    def nothing_published(self):
        self.assertEqual(self.client.forwarded, [])
        self.assertEqual([s for s in self.client.sent if isinstance(s.chat, tuple)], [])
        self.assertEqual(self.client.files, [])

    async def cmd(self, text, sender=OWNER):
        _, ev = await self.private_msg(text, sender=sender)
        await self.settle()
        return "\n".join(ev.replies)


# ============================================================ the user's own situation
class ScenarioTests(PressBase):
    async def test_the_music_robot_of_the_screenshot(self):
        """Set it up with the commands, then let the robot send what the screenshot shows."""
        self.client.entities["@wanger_bot"] = types.User(BOT, bot=True, first_name="Wanger Music",
                                                         username="wanger_bot")
        self.state.remove_bot(BOT)
        self.assertIn("اضافه شد", await self.cmd("/addbot @wanger_bot"))
        reply = await self.cmd("/botmode @wanger_bot press ارسال صف انتشار")
        self.assertIn("حالت دکمه‌زدن", reply)
        self.assertEqual(self.state.bot_btns(BOT), ["ارسال صف انتشار"])

        await self.robot_says("🗳 ۳ آهنگ منتظر تأیید هستن.", review_kb())
        await self.robot_says("🗳 ۲ آهنگ منتظر تأیید هستن.", review_kb())
        queue = await self.robot_says(QUEUE_TEXT, queue_kb())
        await self.robot_says("📥 آهنگ جدید از «Nepenthe»\n🎵 Kayıp Kalp — BLOK3\n📌 وضعیت: ✅ فعال", song_kb(1))
        await self.robot_says("📥 آهنگ جدید از «HIDE & SEEK»\n🎵 Bank e Ammeh — Hiphopologist", song_kb(2))

        self.assertEqual(self.presses(), [(BOT, queue.id, b"pubq")])        # only «ارسال صف انتشار»
        self.nothing_published()                                              # and nothing was forwarded
        self.assertEqual(len(self.told("🔘")), 1)

    async def test_the_robots_messages_are_not_forwarded_even_when_no_button_matches(self):
        self.press_mode("ارسال صف انتشار")
        await self.robot_says("a plain post from the robot")
        await self.robot_says("a song", song_kb())
        self.nothing_published()
        self.assertEqual(self.presses(), [])


# ============================================================ the basics
class PressingTests(PressBase):
    async def test_the_named_button_is_pressed_by_its_data(self):
        self.press_mode("ارسال صف انتشار")
        m = await self.robot_says(QUEUE_TEXT, queue_kb(data=b"\x01publish-queue"))
        self.assertEqual(self.presses(), [(BOT, m.id, b"\x01publish-queue")])
        self.nothing_published()

    async def test_other_buttons_are_left_alone(self):
        self.press_mode("ارسال صف انتشار")
        await self.robot_says("songs wait", review_kb())
        await self.robot_says("a song", song_kb())
        self.assertEqual(self.presses(), [])

    async def test_two_named_buttons_of_one_message_are_pressed_in_reading_order(self):
        self.press_mode("کارت آهنگ", "تایید برای")
        m = await self.robot_says("a song", song_kb(7))
        self.assertEqual([p[2] for p in self.presses()], [b"ok:7", b"card:7"])
        self.assertEqual({p[1] for p in self.presses()}, {m.id})

    async def test_nothing_is_pressed_when_no_button_was_named(self):
        self.press_mode()
        await self.robot_says(QUEUE_TEXT, queue_kb())
        await self.robot_says(QUEUE_TEXT, queue_kb("۲"))
        self.assertEqual(self.presses(), [])
        self.nothing_published()
        said = self.told("هنوز نگفته‌ای")
        self.assertEqual(len(said), 1)                       # once, not with every message
        self.assertIn("ارسال صف انتشار", said[0])             # it lists what it saw
        self.assertIn("/botbtn @wanger", said[0])

    async def test_the_default_mode_still_publishes(self):
        await self.robot_says("hello from a normal robot", queue_kb())
        self.assertEqual(self.presses(), [])
        self.assertEqual([p for p, _, _ in self.client.forwarded], [("peer", DST), ("peer", DST2)])

    async def test_another_robot_is_not_affected(self):
        self.press_mode("ارسال صف انتشار")
        await self.robot_says("news", sender=BOT2)
        self.assertEqual(len(self.client.forwarded), 2)
        self.assertEqual(self.presses(), [])

    async def test_a_robot_that_is_not_authorised_is_ignored(self):
        self.press_mode("ارسال صف انتشار")
        await self.robot_says(QUEUE_TEXT, queue_kb(), sender=MEMBER)
        self.assertEqual(self.presses(), [])
        self.nothing_published()

    async def test_nothing_is_pressed_in_a_group(self):
        self.press_mode("ارسال صف انتشار")
        await self.group_msg(QUEUE_TEXT, sender=BOT, reply_markup=queue_kb())
        await self.settle()
        self.assertEqual(self.presses(), [])

    async def test_an_album_of_a_press_robot_is_not_published(self):
        self.press_mode("ارسال صف انتشار")
        msgs = [Msg("a", sender=BOT, chat=BOT, grouped=5, media=types.MessageMediaPhoto(types.Photo(1))),
                Msg("b", sender=BOT, chat=BOT, grouped=5, media=types.MessageMediaPhoto(types.Photo(2)))]
        await self.g.on_album(AlbumEv(self.client, msgs, "private", BOT))
        await self.settle()
        self.nothing_published()

    async def test_an_album_of_a_forwarding_robot_is_still_published(self):
        msgs = [Msg("a", sender=BOT, chat=BOT, grouped=5, media=types.MessageMediaPhoto(types.Photo(1))),
                Msg("b", sender=BOT, chat=BOT, grouped=5, media=types.MessageMediaPhoto(types.Photo(2)))]
        await self.g.on_album(AlbumEv(self.client, msgs, "private", BOT))
        await self.drain()
        self.assertEqual(len(self.client.forwarded), 2)

    async def test_a_post_that_was_queued_before_the_switch_is_dropped(self):
        self.press_mode("ارسال صف انتشار")
        await self.g._deliver("publish", BOT, [Msg("queued earlier", sender=BOT, chat=BOT)])
        self.nothing_published()

    async def test_the_first_press_is_announced_quietly_with_the_answer_of_the_robot(self):
        self.press_mode("ارسال صف انتشار")
        self.client.responses[ANSWER] = lambda r: SimpleNamespace(message="✅ ۱ پست منتشر شد", alert=False)
        await self.robot_says(QUEUE_TEXT, queue_kb())
        await self.robot_says(QUEUE_TEXT, queue_kb())
        notes = [s for s in self.client.sent if s.chat == OWNER and "🔘" in s.text]
        self.assertEqual(len(notes), 1)                       # the second press is not announced
        self.assertTrue(notes[0].kw.get("silent"))
        self.assertIn("✅ ۱ پست منتشر شد", notes[0].text)
        self.assertEqual(len(self.presses()), 2)

    async def test_a_message_from_the_owner_is_never_pressed(self):
        self.press_mode("ارسال صف انتشار")
        await self.private_msg(QUEUE_TEXT, sender=OWNER, reply_markup=queue_kb())
        await self.settle()
        self.assertEqual(self.presses(), [])


# ============================================================ the first line of defence
class NotConsideredTests(PressBase):
    """Two layers keep a press robot's messages out of the channels: they are not even handed to the
    publisher, and the publisher drops them if they were queued anyway. These tests look at the first layer."""

    async def test_a_press_robots_message_is_never_queued_for_publishing(self):
        self.press_mode("ارسال صف انتشار")
        with mock.patch.object(self.g, "_enqueue") as enqueue:
            await self.robot_says(QUEUE_TEXT, queue_kb())
            await self.robot_says("a plain post")
        enqueue.assert_not_called()

    async def test_an_album_of_a_press_robot_is_never_queued_for_publishing(self):
        self.press_mode("ارسال صف انتشار")
        msgs = [Msg("a", sender=BOT, chat=BOT, grouped=5, media=types.MessageMediaPhoto(types.Photo(1))),
                Msg("b", sender=BOT, chat=BOT, grouped=5, media=types.MessageMediaPhoto(types.Photo(2)))]
        with mock.patch.object(self.g, "_enqueue") as enqueue:
            await self.g.on_album(AlbumEv(self.client, msgs, "private", BOT))
        enqueue.assert_not_called()

    async def test_a_forwarding_robot_is_never_handed_to_the_presser_even_with_button_names_set(self):
        self.state.add_bot_btn(BOT, "ارسال صف انتشار")                   # named, but the mode is still «forward»
        with mock.patch.object(self.g, "_robot_message") as handed:
            m = await self.robot_says("a post", queue_kb())
            await self.robot_edits(m, markup=queue_kb("۲"))
        handed.assert_not_called()
        self.assertEqual(len(self.client.forwarded), 2)                  # it was published, as always
        self.assertEqual(self.presses(), [])


# ============================================================ the robot edits its message
class EditTests(PressBase):
    async def test_a_changed_counter_is_pressed_again(self):
        self.press_mode("ارسال صف انتشار")
        m = await self.robot_says(QUEUE_TEXT, queue_kb("۱"))
        await self.robot_edits(m, markup=queue_kb("۲"))
        self.assertEqual(len(self.presses()), 2)

    async def test_an_edit_that_changes_nothing_is_not_pressed(self):
        self.press_mode("ارسال صف انتشار")
        m = await self.robot_says(QUEUE_TEXT, queue_kb("۱"))
        await self.robot_edits(m, text="📭 ۱ پست در صف انتشار است.")
        self.assertEqual(len(self.presses()), 1)

    async def test_one_message_is_pressed_at_most_three_times(self):
        self.press_mode("ارسال صف انتشار")
        m = await self.robot_says(QUEUE_TEXT, queue_kb("۱"))
        for n in ("۲", "۳", "۴", "۵", "۶"):
            await self.robot_edits(m, markup=queue_kb(n))
        self.assertEqual(len(self.presses()), pressing.MAX_PRESSES_PER_MESSAGE)

    async def test_an_edit_that_removes_the_button_presses_nothing(self):
        self.press_mode("ارسال صف انتشار")
        m = await self.robot_says(QUEUE_TEXT, queue_kb("۱"))
        await self.robot_edits(m, text="✅ ارسال شد", markup=None)
        self.assertEqual(len(self.presses()), 1)

    async def test_a_button_whose_counter_says_zero_is_not_pressed(self):
        self.press_mode("ارسال صف انتشار")
        m = await self.robot_says(QUEUE_TEXT, queue_kb("۱"))
        await self.robot_edits(m, text="✅ ارسال شد", markup=queue_kb("۰"))        # the robot only shows «(0)» now
        self.assertEqual(len(self.presses()), 1)
        await self.robot_says("📭 صف خالی است.", queue_kb("۰"))
        self.assertEqual(len(self.presses()), 1)

    async def test_a_new_button_on_an_old_message_is_pressed(self):
        self.press_mode("ارسال صف انتشار")
        m = await self.robot_says("📭 صف خالی است.", markup=None)
        self.assertEqual(self.presses(), [])
        await self.robot_edits(m, text=QUEUE_TEXT, markup=queue_kb("۱"))
        self.assertEqual(len(self.presses()), 1)

    async def test_the_same_message_delivered_twice_is_pressed_once(self):
        self.press_mode("ارسال صف انتشار")
        m = await self.robot_says(QUEUE_TEXT, queue_kb())
        await self.g.on_message(Ev(self.client, m, "private"))
        await self.settle()
        self.assertEqual(len(self.presses()), 1)

    async def test_edits_of_a_forwarding_robot_are_ignored(self):
        m = await self.robot_says("a post", queue_kb())
        await self.robot_edits(m, text="an edited post")
        self.assertEqual(self.presses(), [])
        self.assertEqual(len(self.client.forwarded), 2)       # published once, as before

    async def test_edits_of_strangers_and_of_ourselves_are_ignored(self):
        self.press_mode("ارسال صف انتشار")
        m = Msg(QUEUE_TEXT, sender=MEMBER, chat=MEMBER, reply_markup=queue_kb())
        self.client.add_msg(m)
        await self.g.on_edit(Ev(self.client, m, "private"))
        out = Msg(QUEUE_TEXT, sender=BOT, chat=BOT, out=True, reply_markup=queue_kb())
        await self.g.on_edit(Ev(self.client, out, "private"))
        await self.settle()
        self.assertEqual(self.presses(), [])


# ============================================================ the message is read again before pressing
class FreshMessageTests(PressBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.g.press_delay = 0.05           # the robot gets a moment to change its message

    async def test_the_buttons_as_they_are_now_are_pressed(self):
        self.press_mode("ارسال صف انتشار")
        m, _ = await self.private_msg(QUEUE_TEXT, sender=BOT, reply_markup=queue_kb(data=b"old"))
        m.reply_markup = queue_kb(data=b"new")                  # changed during the wait, before the press
        await self.settle()
        self.assertEqual(self.presses(), [(BOT, m.id, b"new")])

    async def test_a_message_that_was_deleted_meanwhile_is_not_pressed(self):
        self.press_mode("ارسال صف انتشار")
        m, _ = await self.private_msg(QUEUE_TEXT, sender=BOT, reply_markup=queue_kb())
        del self.client.chats[BOT][m.id]
        await self.settle()
        self.assertEqual(self.presses(), [])

    async def test_a_button_that_was_removed_meanwhile_is_not_pressed(self):
        self.press_mode("ارسال صف انتشار")
        m, _ = await self.private_msg(QUEUE_TEXT, sender=BOT, reply_markup=queue_kb())
        m.reply_markup = None
        await self.settle()
        self.assertEqual(self.presses(), [])

    async def test_if_it_cannot_be_read_again_the_message_that_arrived_is_used(self):
        self.press_mode("ارسال صف انتشار")
        self.client.fail_get = RuntimeError("network")
        m, _ = await self.private_msg(QUEUE_TEXT, sender=BOT, reply_markup=queue_kb())
        await self.settle()
        self.assertEqual(self.presses(), [(BOT, m.id, b"pubq")])

    async def test_switching_back_to_forwarding_meanwhile_cancels_the_press(self):
        self.press_mode("ارسال صف انتشار")
        await self.private_msg(QUEUE_TEXT, sender=BOT, reply_markup=queue_kb())
        self.state.set_bot_mode(BOT, "forward")
        await self.settle()
        self.assertEqual(self.presses(), [])

    async def test_removing_the_button_name_meanwhile_cancels_the_press(self):
        self.press_mode("ارسال صف انتشار")
        await self.private_msg(QUEUE_TEXT, sender=BOT, reply_markup=queue_kb())
        self.state.clear_bot_btns(BOT)
        await self.settle()
        self.assertEqual(self.presses(), [])

    async def test_two_messages_within_the_wait_are_both_pressed(self):
        self.press_mode("ارسال صف انتشار")
        a, _ = await self.private_msg(QUEUE_TEXT, sender=BOT, reply_markup=queue_kb(data=b"a"))
        b, _ = await self.private_msg(QUEUE_TEXT, sender=BOT, reply_markup=queue_kb(data=b"b"))
        await self.settle()
        self.assertEqual(sorted(self.presses()), sorted([(BOT, a.id, b"a"), (BOT, b.id, b"b")]))

    async def test_edits_during_the_wait_make_one_press(self):
        self.press_mode("ارسال صف انتشار")
        m, _ = await self.private_msg(QUEUE_TEXT, sender=BOT, reply_markup=queue_kb("۱"))
        m.reply_markup = queue_kb("۲")
        await self.g.on_edit(Ev(self.client, m, "private"))
        m.reply_markup = queue_kb("۳")
        await self.g.on_edit(Ev(self.client, m, "private"))
        await self.settle()
        self.assertEqual(len(self.presses()), 1)


# ============================================================ the brakes
class SafetyTests(PressBase):
    async def test_pause_stops_the_pressing_and_resume_starts_it_again(self):
        self.press_mode("ارسال صف انتشار")
        await self.cmd("/pause")
        await self.robot_says(QUEUE_TEXT, queue_kb("۱"))
        await self.robot_says(QUEUE_TEXT, queue_kb("۲"))
        self.assertEqual(self.presses(), [])
        self.assertEqual(len(self.told("انتشار متوقف است")), 1)          # said once
        await self.cmd("/resume")
        await self.robot_says(QUEUE_TEXT, queue_kb("۳"))
        self.assertEqual(len(self.presses()), 1)

    async def test_a_pause_that_starts_while_a_press_waits_wins(self):
        self.press_mode("ارسال صف انتشار")
        self.g.press_delay = 0.05
        await self.private_msg(QUEUE_TEXT, sender=BOT, reply_markup=queue_kb())
        self.state.set_setting("paused", True)
        await self.settle()
        self.assertEqual(self.presses(), [])

    async def test_the_daily_limit_counts_presses(self):
        self.press_mode("ارسال صف انتشار")
        self.assertIn("بار دکمه", await self.cmd("/botcap @wanger 2"))
        for n in ("۱", "۲", "۳", "۴"):
            await self.robot_says(QUEUE_TEXT, queue_kb(n))
        self.assertEqual(len(self.presses()), 2)
        said = self.told("سقف روزانه")
        self.assertEqual(len(said), 1)
        self.assertIn("دکمه", said[0])
        self.assertNotIn("پست‌های بعدی", said[0])

    async def test_a_new_day_resets_the_limit(self):
        self.press_mode("ارسال صف انتشار")
        await self.cmd("/botcap @wanger 1")
        await self.robot_says(QUEUE_TEXT, queue_kb("۱"))
        await self.robot_says(QUEUE_TEXT, queue_kb("۲"))
        self.assertEqual(len(self.presses()), 1)
        self.g._bot_day[BOT][0] = "2000-01-01"
        await self.robot_says(QUEUE_TEXT, queue_kb("۳"))
        self.assertEqual(len(self.presses()), 2)

    async def test_the_hourly_limit_breaks_a_loop(self):
        self.press_mode("ارسال صف انتشار")
        with mock.patch.object(pressing, "PRESS_HOURLY_MAX", 3):
            for n in range(6):
                await self.robot_says(QUEUE_TEXT, queue_kb(str(n)))
        self.assertEqual(len(self.presses()), 3)
        self.assertEqual(len(self.told("در یک ساعت")), 1)

    async def test_a_pattern_that_is_too_general_presses_nothing(self):
        self.press_mode("ارسال")
        four = inline([("ارسال یک", "1"), ("ارسال دو", "2")], [("ارسال سه", "3"), ("ارسال چهار", "4")])
        await self.robot_says("many", four)
        await self.robot_says("many again", four)
        self.assertEqual(self.presses(), [])
        self.assertEqual(len(self.told("از ترس اشتباه")), 1)

    async def test_three_matching_buttons_are_still_pressed(self):
        self.press_mode("ارسال")
        three = inline([("ارسال یک", "1"), ("ارسال دو", "2"), ("ارسال سه", "3")])
        await self.robot_says("three", three)
        self.assertEqual([p[2] for p in self.presses()], [b"1", b"2", b"3"])

    async def test_a_button_that_wants_the_2fa_password_is_not_pressed(self):
        self.press_mode("ارسال صف انتشار")
        locked = inline([types.KeyboardButtonCallback("📥 ارسال صف انتشار (۱)", b"pubq", requires_password=True)])
        await self.robot_says(QUEUE_TEXT, locked)
        self.assertEqual(self.presses(), [])
        self.assertEqual(len(self.told("2FA")), 1)

    async def test_links_and_game_and_reply_keyboard_buttons_are_never_pressed(self):
        self.press_mode("ارسال صف انتشار")
        await self.robot_says("a link", inline([types.KeyboardButtonUrl("ارسال صف انتشار", "https://x.y")]))
        await self.robot_says("a game", inline([types.KeyboardButtonGame("ارسال صف انتشار")]))
        await self.robot_says("a switch", inline([types.KeyboardButtonSwitchInline("ارسال صف انتشار", "q")]))
        await self.robot_says("a reply keyboard", types.ReplyKeyboardMarkup(
            [types.KeyboardButtonRow([types.KeyboardButton("ارسال صف انتشار")])]))
        self.assertEqual(self.presses(), [])

    async def test_the_queue_of_waiting_presses_is_bounded(self):
        self.press_mode("ارسال صف انتشار")
        self.g.press_delay = 3600
        with mock.patch.object(pressing, "PRESS_QUEUE_LIMIT", 3):
            for n in range(6):
                await self.private_msg(QUEUE_TEXT, sender=BOT, reply_markup=queue_kb(str(n)))
        self.assertEqual(self.g.press_queue.qsize() + 1, 3 + 1)
        self.g.press_delay = 0
        for t in list(self.g._bg):                  # do not wait an hour in tear-down
            pass

    async def test_old_records_are_forgotten(self):
        self.press_mode("ارسال صف انتشار")
        await self.robot_says(QUEUE_TEXT, queue_kb())
        self.assertEqual(len(self.g._pressed), 1)
        for rec in self.g._pressed.values():
            rec[2] -= 25 * 3600
        self.g._prune_press()
        self.assertEqual(self.g._pressed, {})


# ============================================================ what Telegram can answer
class ErrorTests(PressBase):
    async def test_a_robot_that_does_not_answer_counts_as_pressed(self):
        self.press_mode("ارسال صف انتشار")
        self.client.fail_request[ANSWER] = errors.BotResponseTimeoutError()
        m = await self.robot_says(QUEUE_TEXT, queue_kb())
        self.assertEqual(len(self.presses()), 1)
        await self.g.on_message(Ev(self.client, m, "private"))          # the same message again
        await self.settle()
        self.assertEqual(len(self.presses()), 1)                         # not pressed a second time
        self.assertEqual(len(self.told("جواب نداد")), 1)

    async def test_a_flood_wait_is_waited_out_once(self):
        self.press_mode("ارسال صف انتشار")
        calls = []

        def flaky(request):
            calls.append(1)
            if len(calls) == 1:
                raise errors.FloodWaitError(seconds=0)
            return SimpleNamespace(message="ok", alert=False)

        self.client.responses[ANSWER] = flaky
        await self.robot_says(QUEUE_TEXT, queue_kb())
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.told("نتوانستم"), [])

    async def test_a_flood_wait_that_goes_on_is_reported_and_can_be_retried(self):
        self.press_mode("ارسال صف انتشار")
        self.client.fail_request[ANSWER] = errors.FloodWaitError(seconds=0)
        m = await self.robot_says(QUEUE_TEXT, queue_kb("۱"))
        self.assertEqual(len(self.told("نتوانستم")), 1)
        del self.client.fail_request[ANSWER]
        before = len(self.presses())
        await self.robot_edits(m, markup=queue_kb("۲"))                  # not marked as pressed, so it tries again
        self.assertEqual(len(self.presses()), before + 1)

    async def test_a_message_that_is_gone_is_not_reported(self):
        self.press_mode("ارسال صف انتشار")
        self.client.fail_request[ANSWER] = errors.MsgIdInvalidError()
        await self.robot_says(QUEUE_TEXT, queue_kb())
        self.assertEqual(self.told("نتوانستم"), [])

    async def test_bad_button_data_is_reported_and_not_repeated(self):
        self.press_mode("ارسال صف انتشار")
        self.client.fail_request[ANSWER] = errors.DataInvalidError()
        m = await self.robot_says(QUEUE_TEXT, queue_kb())
        self.assertEqual(len(self.told("دادهٔ این دکمه")), 1)
        await self.g.on_message(Ev(self.client, m, "private"))
        await self.settle()
        self.assertEqual(len(self.presses()), 1)

    async def test_an_unknown_error_is_reported_once_per_hour(self):
        self.press_mode("ارسال صف انتشار")
        self.client.fail_request[ANSWER] = RuntimeError("boom")
        for n in ("۱", "۲", "۳"):
            await self.robot_says(QUEUE_TEXT, queue_kb(n))
        self.assertEqual(len(self.presses()), 3)
        said = self.told("خطای ناشناخته")
        self.assertEqual(len(said), 1)
        self.assertIn("RuntimeError", said[0])

    async def test_a_robot_that_cannot_be_found_tells_the_owner_what_to_do(self):
        self.press_mode("ارسال صف انتشار")
        self.client.fail_request[ANSWER] = errors.PeerIdInvalidError()
        await self.robot_says(QUEUE_TEXT, queue_kb())
        self.assertIn("Start", "\n".join(self.told("نتوانستم")))

    async def test_a_failure_in_the_worker_does_not_stop_it(self):
        self.press_mode("ارسال صف انتشار")
        self.client.fail_get = None
        orig = self.g._press_message

        async def boom(*a, **k):
            raise RuntimeError("bug")

        self.g._press_message = boom
        await self.robot_says(QUEUE_TEXT, queue_kb("۱"))
        self.g._press_message = orig
        await self.robot_says(QUEUE_TEXT, queue_kb("۲"))
        self.assertEqual(len(self.presses()), 1)


# ============================================================ the owner's commands
class CommandTests(PressBase):
    async def test_botmode_press_without_a_button_says_what_to_do_next(self):
        reply = await self.cmd("/botmode @wanger press")
        self.assertEqual(self.state.bot_mode(BOT), "press")
        self.assertIn("حالت دکمه‌زدن", reply)
        self.assertIn("هیچ دکمه‌ای را نمی‌زنم", reply)
        self.assertIn("/botbtn @wanger ارسال صف انتشار", reply)
        self.assertIn("ادمین", reply)                      # the account must be an admin of the robot

    async def test_botmode_press_with_a_button_sets_both(self):
        reply = await self.cmd("/botmode @wanger press ارسال صف انتشار")
        self.assertEqual((self.state.bot_mode(BOT), self.state.bot_btns(BOT)), ("press", ["ارسال صف انتشار"]))
        self.assertNotIn("هیچ دکمه‌ای را نمی‌زنم", reply)

    async def test_botmode_back_to_forward(self):
        self.press_mode("ارسال صف انتشار")
        reply = await self.cmd("/botmode @wanger forward")
        self.assertEqual(self.state.bot_mode(BOT), "forward")
        self.assertIn("فوروارد", reply)
        self.assertEqual(self.state.bot_btns(BOT), ["ارسال صف انتشار"])      # kept for later
        await self.robot_says("publish me")
        self.assertEqual(len(self.client.forwarded), 2)

    async def test_persian_words_work(self):
        await self.cmd("/حالت‌ربات @wanger دکمه‌زدن")
        self.assertEqual(self.state.bot_mode(BOT), "press")
        await self.cmd("/حالت‌ربات @wanger فوروارد")
        self.assertEqual(self.state.bot_mode(BOT), "forward")
        await self.cmd("/دکمه‌ها @wanger ارسال صف انتشار")
        self.assertEqual(self.state.bot_btns(BOT), ["ارسال صف انتشار"])

    async def test_botmode_mistakes(self):
        self.assertIn("فرمت", await self.cmd("/botmode"))
        self.assertIn("در فهرست نیست", await self.cmd("/botmode @nobody press"))
        self.assertIn("نفهمیدم", await self.cmd("/botmode @wanger sideways"))
        self.assertEqual(self.state.bot_mode(BOT), "forward")
        self.assertIn("الان: فوروارد", await self.cmd("/botmode @wanger"))
        await self.cmd("/botmode @wanger press")
        self.assertIn("الان: دکمه‌زدن", await self.cmd("/botmode @wanger"))
        reply = await self.cmd("/botmode @wanger press 📥")
        self.assertIn("حداقل دو حرف", reply)
        self.assertEqual(self.state.bot_mode(BOT), "press")            # the mode was still set

    async def test_strangers_cannot_use_the_commands(self):
        await self.cmd("/botmode @wanger press", sender=MEMBER)
        await self.cmd("/botbtn @wanger ارسال صف انتشار", sender=MEMBER)
        await self.cmd("/botpress @wanger", sender=MEMBER)
        self.assertEqual((self.state.bot_mode(BOT), self.state.bot_btns(BOT)), ("forward", []))
        self.assertEqual(self.presses(), [])

    async def test_the_commands_are_not_group_commands(self):
        self.activate()
        await self.group_msg("/botmode @wanger press", sender=OWNER)
        self.assertEqual(self.state.bot_mode(BOT), "forward")

    async def test_botbtn_adds_lists_and_removes(self):
        reply = await self.cmd("/botbtn @wanger ارسال صف انتشار")
        self.assertEqual(self.state.bot_btns(BOT), ["ارسال صف انتشار"])
        self.assertIn("ارسال صف انتشار", reply)
        self.assertIn("حالت این ربات هنوز «فوروارد»", reply)             # it will not press yet
        self.assertIn("/botmode @wanger press", reply)

        self.assertIn("از قبل", await self.cmd("/botbtn @wanger ارسال صف انتشار"))
        self.assertIn("از قبل", await self.cmd("/botbtn @wanger add ارسال‌ صف‌ انتشار"))
        await self.cmd("/botbtn @wanger افزودن کارت آهنگ")
        self.assertEqual(self.state.bot_btns(BOT), ["ارسال صف انتشار", "کارت آهنگ"])

        listing = await self.cmd("/botbtn @wanger")
        self.assertIn("1) ارسال صف انتشار", listing)
        self.assertIn("2) کارت آهنگ", listing)

        self.assertIn("حذف شد", await self.cmd("/botbtn @wanger rm 1"))
        self.assertEqual(self.state.bot_btns(BOT), ["کارت آهنگ"])
        self.assertIn("حذف شد", await self.cmd("/botbtn @wanger حذف کارت آهنگ"))
        self.assertEqual(self.state.bot_btns(BOT), [])
        self.assertIn("در فهرست نیست", await self.cmd("/botbtn @wanger rm چیز دیگر"))
        self.assertIn("کدام", await self.cmd("/botbtn @wanger rm"))

    async def test_botbtn_clear(self):
        await self.cmd("/botbtn @wanger ارسال صف انتشار")
        await self.cmd("/botbtn @wanger کارت آهنگ")
        self.assertIn("2 متن دکمه حذف شد", await self.cmd("/botbtn @wanger clear"))
        self.assertEqual(self.state.bot_btns(BOT), [])
        self.assertIn("خالی بود", await self.cmd("/botbtn @wanger پاک"))

    async def test_a_button_text_that_starts_with_an_action_word_can_still_be_added(self):
        await self.cmd("/botbtn @wanger add حذف پست")
        self.assertEqual(self.state.bot_btns(BOT), ["حذف پست"])
        await self.cmd("/botbtn @wanger همه چیز")                        # not «clear»: there is more text
        self.assertEqual(self.state.bot_btns(BOT), ["حذف پست", "همه چیز"])

    async def test_botbtn_warns_about_approval_buttons(self):
        reply = await self.cmd("/botbtn @wanger تأیید برای")
        self.assertIn("خودکار تأیید می‌شود", reply)
        self.assertNotIn("خودکار تأیید", await self.cmd("/botbtn @wanger ارسال صف انتشار"))

    async def test_botbtn_shows_what_the_robot_sent_and_marks_what_is_pressed(self):
        self.press_mode("ارسال صف انتشار")
        await self.robot_says(QUEUE_TEXT, queue_kb("۱"))
        await self.robot_says("a song", song_kb())
        await self.robot_says(QUEUE_TEXT, queue_kb("۲"))
        listing = await self.cmd("/botbtn @wanger")
        seen, _, history = listing.partition("آخرین دکمه‌زدن‌ها")
        self.assertEqual(seen.count("ارسال صف انتشار (۲)"), 1)           # the counter is folded: newest text only
        self.assertNotIn("ارسال صف انتشار (۱)", seen)
        self.assertIn("• 📥 ارسال صف انتشار (۲)   ← می‌زنم", seen)
        self.assertIn("• ❌ رد", seen)
        self.assertNotIn("• ❌ رد   ← می‌زنم", seen)
        self.assertIn("«📥 ارسال صف انتشار (۲)» ← زده شد", history)       # the history has the presses

    async def test_botbtn_tells_when_the_text_was_never_seen(self):
        self.press_mode()
        await self.robot_says("a song", song_kb())
        reply = await self.cmd("/botbtn @wanger ارسال صف انتشار")
        self.assertIn("ندیده‌ام", reply)
        reply = await self.cmd("/botbtn @wanger کارت آهنگ")
        self.assertNotIn("ندیده‌ام", reply)

    async def test_botbtn_limits_and_mistakes(self):
        self.assertIn("فرمت", await self.cmd("/botbtn"))
        self.assertIn("در فهرست نیست", await self.cmd("/botbtn @nobody x1"))
        self.assertIn("حداقل دو حرف", await self.cmd("/botbtn @wanger 📥"))
        self.assertIn("حداقل دو حرف", await self.cmd("/botbtn @wanger " + "x" * 80))
        for i in range(10):
            await self.cmd(f"/botbtn @wanger button{i}x")
        self.assertIn("حداکثر 10", (await self.cmd("/botbtn @wanger one more")).replace("۱۰", "10"))
        self.assertEqual(len(self.state.bot_btns(BOT)), 10)

    async def test_a_changed_pattern_is_used_at_once(self):
        self.press_mode("کارت آهنگ")
        await self.robot_says(QUEUE_TEXT, queue_kb())
        self.assertEqual(self.presses(), [])
        await self.cmd("/botbtn @wanger ارسال صف انتشار")
        await self.robot_says(QUEUE_TEXT, queue_kb())
        self.assertEqual(len(self.presses()), 1)

    async def test_bots_listing_shows_the_mode(self):
        self.press_mode("ارسال صف انتشار")
        text = await self.cmd("/bots")
        self.assertIn("حالت: دکمه‌زدن", text)
        self.assertIn("«ارسال صف انتشار»", text)
        self.assertIn("@other", text)
        self.assertIn("مقصد: همهٔ مقصدها", text)                          # the other robot is shown as before
        await self.cmd("/botbtn @wanger clear")
        self.assertIn("هنوز دکمه‌ای مشخص نشده", await self.cmd("/bots"))

    async def test_removing_the_robot_removes_its_buttons(self):
        self.press_mode("ارسال صف انتشار")
        await self.cmd("/rmbot @wanger")
        self.assertNotIn(BOT, self.state.bot_opts)

    async def test_botdst_reminds_that_it_does_not_matter_in_press_mode(self):
        self.press_mode("ارسال صف انتشار")
        self.assertIn("حالت دکمه‌زدن", await self.cmd("/botdst @wanger all"))
        self.assertIn("حالت دکمه‌زدن", await self.cmd("/botdst @wanger none"))
        self.assertIn("حالت دکمه‌زدن", await self.cmd("/botdst @wanger @dst"))
        self.assertEqual(self.state.bot_mode(BOT), "press")
        await self.cmd("/botmode @wanger forward")
        self.assertNotIn("حالت دکمه‌زدن", await self.cmd("/botdst @wanger all"))

    async def test_the_settings_are_saved(self):
        await self.cmd("/botmode @wanger press ارسال صف انتشار")
        self.assertIn('"mode": "press"', self.state.to_json())
        self.assertTrue(self.g._dirty.is_set())


# ============================================================ /botpress: catching up by hand
class ManualTests(PressBase):
    def stored(self, text, markup, hours_ago=0.0, sender=BOT):
        m = Msg(text, sender=sender, chat=sender, reply_markup=markup,
                date=datetime.now(timezone.utc) - timedelta(hours=hours_ago))
        self.client.add_msg(m)
        return m

    async def test_it_presses_the_newest_message_with_the_button(self):
        self.press_mode("ارسال صف انتشار")
        self.stored(QUEUE_TEXT, queue_kb("۱", b"old"), hours_ago=5)
        newest = self.stored(QUEUE_TEXT, queue_kb("۲", b"new"), hours_ago=1)
        self.stored("a song", song_kb(), hours_ago=0.5)
        reply = await self.cmd("/botpress @wanger")
        self.assertEqual(self.presses(), [(BOT, newest.id, b"new")])
        self.assertIn("زده شد", reply)

    async def test_it_ignores_the_memory_of_earlier_presses(self):
        self.press_mode("ارسال صف انتشار")
        m = await self.robot_says(QUEUE_TEXT, queue_kb())
        self.assertEqual(len(self.presses()), 1)
        await self.cmd("/botpress @wanger")
        self.assertEqual(len(self.presses()), 2)
        self.assertEqual(self.presses()[1][1], m.id)

    async def test_a_zero_counter_is_not_pressed_by_hand_either(self):
        self.press_mode("ارسال صف انتشار")
        self.stored("📭 صف خالی است.", queue_kb("۰"))
        reply = await self.cmd("/botpress @wanger")
        self.assertEqual(self.presses(), [])
        self.assertIn("شمارنده صفر است", reply)

    async def test_old_messages_are_not_pressed(self):
        self.press_mode("ارسال صف انتشار")
        self.stored(QUEUE_TEXT, queue_kb(), hours_ago=30)
        reply = await self.cmd("/botpress @wanger")
        self.assertEqual(self.presses(), [])
        self.assertIn("پیدا نشد", reply)

    async def test_only_the_last_fifteen_messages_are_looked_at(self):
        self.press_mode("ارسال صف انتشار")
        self.stored(QUEUE_TEXT, queue_kb(), hours_ago=2)
        for i in range(pressing.MANUAL_LOOK):
            self.stored(f"song {i}", song_kb(i), hours_ago=1)
        await self.cmd("/botpress @wanger")
        self.assertEqual(self.presses(), [])

    async def test_each_named_button_is_pressed_on_its_own_newest_message(self):
        self.press_mode("ارسال صف انتشار", "بررسی")
        q = self.stored(QUEUE_TEXT, queue_kb("۱"), hours_ago=3)
        r = self.stored("review", review_kb(), hours_ago=2)
        self.stored("a song", song_kb(), hours_ago=1)
        reply = await self.cmd("/botpress @wanger")
        self.assertEqual([(p[1], p[2]) for p in self.presses()], [(q.id, b"pubq"), (r.id, b"review")])
        self.assertEqual(reply.count("زده شد"), 2)

    async def test_our_own_messages_in_that_chat_are_skipped(self):
        self.press_mode("ارسال صف انتشار")
        mine = Msg("/start", sender=BOT, chat=BOT, out=True, reply_markup=queue_kb(data=b"mine"))
        self.client.add_msg(mine)
        await self.cmd("/botpress @wanger")
        self.assertEqual(self.presses(), [])

    async def test_it_refuses_when_the_robot_is_not_in_press_mode(self):
        self.stored(QUEUE_TEXT, queue_kb())
        self.assertIn("/botmode @wanger press", await self.cmd("/botpress @wanger"))
        self.assertEqual(self.presses(), [])

    async def test_it_refuses_without_a_named_button(self):
        self.press_mode()
        self.stored(QUEUE_TEXT, queue_kb())
        self.assertIn("/botbtn @wanger", await self.cmd("/botpress @wanger"))
        self.assertEqual(self.presses(), [])

    async def test_it_refuses_while_paused(self):
        self.press_mode("ارسال صف انتشار")
        self.stored(QUEUE_TEXT, queue_kb())
        await self.cmd("/pause")
        self.assertIn("/resume", await self.cmd("/botpress @wanger"))
        self.assertEqual(self.presses(), [])

    async def test_it_obeys_the_daily_limit(self):
        self.press_mode("ارسال صف انتشار")
        self.stored(QUEUE_TEXT, queue_kb())
        await self.cmd("/botcap @wanger 1")
        await self.cmd("/botpress @wanger")
        reply = await self.cmd("/botpress @wanger")
        self.assertEqual(len(self.presses()), 1)
        self.assertIn("سقف روزانه", reply)

    async def test_it_reports_when_the_messages_cannot_be_read(self):
        self.press_mode("ارسال صف انتشار")
        self.client.fail_get = RuntimeError("network")
        self.assertIn("نتوانستم", await self.cmd("/botpress @wanger"))

    async def test_mistakes(self):
        self.assertIn("فرمت", await self.cmd("/botpress"))
        self.assertIn("در فهرست نیست", await self.cmd("/botpress @nobody"))

    async def test_a_pattern_that_is_too_general_is_reported(self):
        self.press_mode("ارسال")
        self.stored("many", inline([("ارسال یک", "1"), ("ارسال دو", "2")], [("ارسال سه", "3"), ("ارسال چهار", "4")]))
        reply = await self.cmd("/botpress @wanger")
        self.assertEqual(self.presses(), [])
        self.assertIn("دقیق‌ترش کن", reply)


# ============================================================ the help pages
class HelpTests(PressBase):
    async def test_the_robot_help_explains_both_modes(self):
        page = texts.HELP_BOTS
        for word in ("/botmode", "/botbtn", "/botpress", "ارسال صف انتشار", "ادمین"):
            self.assertIn(word, page)
        reply = await self.cmd("/help ربات")
        for word in ("/botmode", "/botbtn"):
            self.assertIn(word, reply)

    async def test_the_list_of_commands_and_the_troubleshooting_mention_it(self):
        for word in ("/botmode", "/botbtn", "/botpress"):
            self.assertIn(word, texts.HELP_COMMANDS)
        self.assertIn("دکمه را نمی‌زند", texts.HELP_PROBLEMS)

    async def test_every_help_page_fits_into_messages(self):
        for name, page in texts.HELP_TOPICS.items():
            for part in texts.chunk(page):
                self.assertLessEqual(len(part), 4096, name)


if __name__ == "__main__":
    unittest.main()
