"""Tests for the pure part of "press mode" (a robot's buttons are pressed instead of its messages being
published): which button matches, which buttons of a message are pressed, and what the state remembers.
No Telegram, no network.

Run from the project folder:   python -m unittest discover -s tests -v
"""
import json
import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import btnmatch  # noqa: E402
import commands  # noqa: E402
import state as state_mod  # noqa: E402


# --- stand-ins for what Telethon gives (only the class names and fields matter) -------------------
class KeyboardButtonCallback:
    def __init__(self, text, data, requires_password=None):
        self.text, self.data, self.requires_password = text, data, requires_password


class KeyboardButtonUrl:
    def __init__(self, text, url):
        self.text, self.url = text, url


class KeyboardButton:
    def __init__(self, text):
        self.text = text


class KeyboardButtonRow:
    def __init__(self, buttons):
        self.buttons = buttons


class ReplyInlineMarkup:
    def __init__(self, rows):
        self.rows = rows


class ReplyKeyboardMarkup:
    def __init__(self, rows):
        self.rows = rows


def msg(*rows, kind=ReplyInlineMarkup):
    return SimpleNamespace(reply_markup=kind([KeyboardButtonRow(list(r)) for r in rows]))


def cb(text, data=b"x", locked=None):
    return KeyboardButtonCallback(text, data, locked)


# the keyboards of the screenshot of the music robot
QUEUE_MSG = msg([cb("📥 ارسال صف انتشار (۱)", b"pubq")])
SONG_MSG = msg([cb("✅ تأیید برای @Wange…", b"ok:1"), cb("❌ رد", b"no:1")],
               [cb("▶️ پخش", b"play:1"), cb("🎵 کارت آهنگ", b"card:1")])
REVIEW_MSG = msg([cb("📝 بررسی", b"review")])


class MatchingTests(unittest.TestCase):
    def test_the_words_of_the_label_are_found(self):
        label = "📥 ارسال صف انتشار (۱)"
        for pattern in ("ارسال صف انتشار", "ارسال صف", "صف انتشار", "انتشار", "  ارسال   صف  انتشار  "):
            self.assertTrue(btnmatch.matches(label, pattern), pattern)

    def test_the_words_must_follow_each_other(self):
        label = "📥 ارسال صف انتشار (۱)"
        self.assertFalse(btnmatch.matches(label, "ارسال انتشار"))      # a word is missing in between
        self.assertFalse(btnmatch.matches(label, "انتشار صف"))         # wrong order
        self.assertFalse(btnmatch.matches(label, "ارسال صف انتشار فوری"))   # the pattern is longer

    def test_whole_words_only(self):
        self.assertTrue(btnmatch.matches("❌ رد", "رد"))
        self.assertFalse(btnmatch.matches("برد", "رد"))
        self.assertFalse(btnmatch.matches("مورد تأیید", "رد"))
        self.assertFalse(btnmatch.matches("▶️ پخش", "پخ"))

    def test_the_counter_does_not_matter(self):
        for n in ("(۱)", "(2)", "(١٢)", "(0)"):
            self.assertTrue(btnmatch.matches(f"📥 ارسال صف انتشار {n}", "ارسال صف انتشار"), n)
        self.assertEqual(btnmatch.stem("📥 ارسال صف انتشار (۱)"), btnmatch.stem("📥 ارسال صف انتشار (۱۲)"))
        self.assertNotEqual(btnmatch.label("ارسال صف انتشار (۱)"), btnmatch.label("ارسال صف انتشار (۲)"))

    def test_spelling_variants_do_not_matter(self):
        self.assertTrue(btnmatch.matches("✅ تأیید برای @Wange…", "تایید برای"))
        self.assertTrue(btnmatch.matches("✅ تایید برای", "تأیید"))
        self.assertTrue(btnmatch.matches("ارسال‌ صف‌ انتشار", "ارسال صف انتشار"))           # half-spaces
        self.assertTrue(btnmatch.matches("ارســال صف انتشار", "ارسال صف انتشار"))           # kashida
        self.assertTrue(btnmatch.matches("ارسال صف انتشار", "ارساﻝ صف انتشار"))             # presentation form
        self.assertTrue(btnmatch.matches("Send Queue (3)", "send queue"))
        self.assertTrue(btnmatch.matches("بررسي", "بررسی"))                                 # Arabic yeh

    def test_other_buttons_do_not_match(self):
        for text in ("🎵 کارت آهنگ", "▶️ پخش", "📝 بررسی", "❌ رد", "✅ تأیید برای @Wange…"):
            self.assertFalse(btnmatch.matches(text, "ارسال صف انتشار"), text)

    def test_empty_things_never_match(self):
        self.assertFalse(btnmatch.matches("", "ارسال"))
        self.assertFalse(btnmatch.matches("ارسال", ""))
        self.assertFalse(btnmatch.matches("📥", "📥"))             # an emoji is not a word

    def test_what_may_be_named(self):
        self.assertEqual(btnmatch.clean_pattern("  ارسال   صف انتشار "), "ارسال صف انتشار")
        self.assertEqual(btnmatch.clean_pattern("رد"), "رد")
        for bad in ("", "   ", "📥", "ا", "x" * (btnmatch.MAX_PATTERN_LEN + 1), None):
            self.assertIsNone(btnmatch.clean_pattern(bad), bad)

    def test_a_zero_counter_means_nothing_to_send(self):
        for text in ("📥 ارسال صف انتشار (0)", "📥 ارسال صف انتشار (۰)", "ارسال (0) از (٠)"):
            self.assertTrue(btnmatch.empty_counter(text), text)
        for text in ("📥 ارسال صف انتشار (1)", "📥 ارسال صف انتشار (۱۰)", "ارسال صف انتشار", "ارسال (0) از (3)",
                     "❌ رد", ""):
            self.assertFalse(btnmatch.empty_counter(text), text)

    def test_approval_words_are_recognised(self):
        self.assertTrue(btnmatch.approving("تأیید برای"))
        self.assertTrue(btnmatch.approving("✅ Approve"))
        self.assertFalse(btnmatch.approving("ارسال صف انتشار"))


class ButtonListTests(unittest.TestCase):
    def test_only_inline_callback_buttons_are_listed(self):
        m = msg([cb("A one", b"1"), KeyboardButtonUrl("B link", "https://x.y")], [cb("C two", b"2")])
        self.assertEqual([(b.text, b.data) for b in btnmatch.callback_buttons(m)],
                         [("A one", b"1"), ("C two", b"2")])

    def test_a_reply_keyboard_is_never_pressed(self):
        m = msg([KeyboardButton("ارسال صف انتشار")], kind=ReplyKeyboardMarkup)
        self.assertEqual(btnmatch.callback_buttons(m), [])
        m = msg([cb("ارسال صف انتشار", b"1")], kind=ReplyKeyboardMarkup)       # even if it looked like one
        self.assertEqual(btnmatch.callback_buttons(m), [])

    def test_messages_without_a_keyboard(self):
        self.assertEqual(btnmatch.callback_buttons(SimpleNamespace(reply_markup=None)), [])
        self.assertEqual(btnmatch.callback_buttons(SimpleNamespace()), [])
        self.assertEqual(btnmatch.callback_buttons(msg()), [])

    def test_buttons_without_data_are_skipped(self):
        m = msg([cb("A", b""), cb("B", None), cb("C", "text-not-bytes"), cb("D", b"4")])
        self.assertEqual([b.text for b in btnmatch.callback_buttons(m)], ["D"])

    def test_the_password_flag_is_kept(self):
        m = msg([cb("A", b"1", locked=True), cb("B", b"2", locked=False), cb("C", b"3", locked=None)])
        self.assertEqual([b.locked for b in btnmatch.callback_buttons(m)], [True, False, False])


class ChoiceTests(unittest.TestCase):
    def test_the_queue_button_of_the_screenshot(self):
        pick = btnmatch.choose(btnmatch.callback_buttons(QUEUE_MSG), ["ارسال صف انتشار"])
        self.assertEqual([b.data for b in pick.chosen], [b"pubq"])
        self.assertFalse(pick.too_many)

    def test_nothing_else_of_the_screenshot_is_chosen(self):
        for m in (SONG_MSG, REVIEW_MSG):
            pick = btnmatch.choose(btnmatch.callback_buttons(m), ["ارسال صف انتشار"])
            self.assertEqual((pick.chosen, pick.too_many, pick.locked), ([], False, []))

    def test_the_approve_button_only_when_asked_for(self):
        buttons = btnmatch.callback_buttons(SONG_MSG)
        self.assertEqual([b.data for b in btnmatch.choose(buttons, ["تأیید برای"]).chosen], [b"ok:1"])
        self.assertEqual(btnmatch.choose(buttons, ["ارسال صف انتشار"]).chosen, [])

    def test_two_patterns_two_buttons(self):
        buttons = btnmatch.callback_buttons(SONG_MSG)
        pick = btnmatch.choose(buttons, ["تایید", "کارت آهنگ"])
        self.assertEqual([b.data for b in pick.chosen], [b"ok:1", b"card:1"])       # in reading order

    def test_a_button_matched_twice_is_chosen_once(self):
        buttons = btnmatch.callback_buttons(QUEUE_MSG)
        pick = btnmatch.choose(buttons, ["ارسال", "صف انتشار"])
        self.assertEqual(len(pick.chosen), 1)

    def test_too_many_matches_press_nothing(self):
        m = msg([cb("ارسال یک", b"1"), cb("ارسال دو", b"2")], [cb("ارسال سه", b"3"), cb("ارسال چهار", b"4")])
        pick = btnmatch.choose(btnmatch.callback_buttons(m), ["ارسال"])
        self.assertTrue(pick.too_many)
        self.assertEqual(pick.chosen, [])
        pick = btnmatch.choose(btnmatch.callback_buttons(m), ["ارسال"], limit=4)
        self.assertEqual(len(pick.chosen), 4)

    def test_buttons_that_want_a_password_are_never_chosen(self):
        m = msg([cb("ارسال صف انتشار", b"1", locked=True)])
        pick = btnmatch.choose(btnmatch.callback_buttons(m), ["ارسال صف انتشار"])
        self.assertEqual(pick.chosen, [])
        self.assertEqual([b.data for b in pick.locked], [b"1"])

    def test_no_patterns_choose_nothing(self):
        pick = btnmatch.choose(btnmatch.callback_buttons(QUEUE_MSG), [])
        self.assertEqual((pick.chosen, pick.too_many, pick.locked), ([], False, []))


class StateTests(unittest.TestCase):
    def setUp(self):
        self.s = state_mod.State()
        self.s.add_bot(9, "@wanger")

    def test_a_robot_forwards_unless_told_otherwise(self):
        self.assertEqual(self.s.bot_mode(9), "forward")
        self.assertEqual(self.s.bot_mode(12345), "forward")          # a robot we do not know
        self.assertEqual(self.s.bot_btns(9), [])

    def test_the_mode_can_be_changed_and_changed_back(self):
        self.s.set_bot_mode(9, "press")
        self.assertEqual(self.s.bot_mode(9), "press")
        self.s.set_bot_mode(9, "forward")
        self.assertEqual(self.s.bot_mode(9), "forward")
        self.assertNotIn(9, self.s.bot_opts)                          # nothing is left over

    def test_buttons_are_added_once_and_tidily(self):
        self.assertEqual(self.s.add_bot_btn(9, "  ارسال   صف انتشار "), "ok")
        self.assertEqual(self.s.add_bot_btn(9, "ارسال صف انتشار"), "exists")
        self.assertEqual(self.s.add_bot_btn(9, "ارسال‌ صف‌ انتشار"), "exists")      # the same words
        self.assertEqual(self.s.add_bot_btn(9, "📥"), "invalid")
        self.assertEqual(self.s.bot_btns(9), ["ارسال صف انتشار"])

    def test_at_most_ten_texts_per_robot(self):
        for i in range(state_mod.MAX_BOT_BTNS):
            self.assertEqual(self.s.add_bot_btn(9, f"button number{i}x"), "ok")
        self.assertEqual(self.s.add_bot_btn(9, "one more button"), "full")
        self.assertEqual(len(self.s.bot_btns(9)), state_mod.MAX_BOT_BTNS)

    def test_removing_and_clearing(self):
        self.s.add_bot_btn(9, "ارسال صف انتشار")
        self.s.add_bot_btn(9, "تأیید برای")
        self.assertFalse(self.s.remove_bot_btn(9, "چیز دیگر"))
        self.assertTrue(self.s.remove_bot_btn(9, "تایید برای"))                      # spelled differently
        self.assertEqual(self.s.bot_btns(9), ["ارسال صف انتشار"])
        self.assertEqual(self.s.clear_bot_btns(9), 1)
        self.assertEqual(self.s.clear_bot_btns(9), 0)
        self.assertNotIn(9, self.s.bot_opts)

    def test_the_new_keys_do_not_touch_destinations_and_limits(self):
        self.s.set_bot_dst(9, [-5])
        self.s.set_bot_cap(9, 20)
        self.s.set_bot_mode(9, "press")
        self.s.add_bot_btn(9, "ارسال صف انتشار")
        self.assertEqual((self.s.bot_dst(9), self.s.bot_cap(9)), ([-5], 20))
        self.s.set_bot_dst(9, None)                                   # "all" must not drop the mode or the buttons
        self.s.set_bot_cap(9, None)
        self.assertEqual(self.s.bot_mode(9), "press")
        self.assertEqual(self.s.bot_btns(9), ["ارسال صف انتشار"])

    def test_press_mode_alone_is_not_a_destination_restriction(self):
        self.s.set_bot_mode(9, "press")
        self.s.add_bot_btn(9, "ارسال صف انتشار")
        self.assertFalse(self.s.bot_restricted(9))

    def test_removing_the_robot_forgets_everything(self):
        self.s.set_bot_mode(9, "press")
        self.s.add_bot_btn(9, "ارسال صف انتشار")
        self.s.remove_bot(9)
        self.assertNotIn(9, self.s.bot_opts)
        self.s.add_bot(9, "@wanger")
        self.assertEqual((self.s.bot_mode(9), self.s.bot_btns(9)), ("forward", []))

    def test_it_survives_saving_and_loading(self):
        self.s.set_bot_mode(9, "press")
        self.s.add_bot_btn(9, "ارسال صف انتشار")
        again = state_mod.State.from_json(self.s.to_json())
        self.assertEqual(again.bot_mode(9), "press")
        self.assertEqual(again.bot_btns(9), ["ارسال صف انتشار"])

    def test_an_old_file_without_the_new_keys_loads(self):
        old = {"v": 2, "bots": {"9": "@wanger"}, "bot_opts": {"9": {"dst": [-10], "cap": 5}}}
        s = state_mod.State.from_json(json.dumps(old))
        self.assertEqual((s.bot_mode(9), s.bot_btns(9), s.bot_dst(9), s.bot_cap(9)), ("forward", [], [-10], 5))

    def test_changes_are_reported_for_saving(self):
        calls = []
        self.s.on_change = lambda: calls.append(1)
        self.s.set_bot_mode(9, "press")
        self.s.add_bot_btn(9, "ارسال صف انتشار")
        self.s.remove_bot_btn(9, "ارسال صف انتشار")
        self.assertEqual(len(calls), 3)


class CommandWordTests(unittest.TestCase):
    def test_the_commands_are_known_in_both_languages(self):
        for text, name in (("/botmode @r press", "botmode"), ("/حالت‌ربات @r دکمه", "botmode"),
                           ("/botbtn @r x", "botbtn"), ("/دکمه‌ها @r", "botbtn"), ("!دکمه @r", "botbtn"),
                           ("/botpress @r", "botpress"), ("/زدن‌دکمه @r", "botpress")):
            cmd = commands.parse(text)
            self.assertIsNotNone(cmd, text)
            self.assertEqual(cmd.name, name, text)

    def test_the_text_after_the_robot_is_kept_as_typed(self):
        cmd = commands.parse("/botbtn @wanger_bot ارسال   صف انتشار")
        first, rest = commands.split_first(cmd.rest)
        self.assertEqual(first, "@wanger_bot")
        self.assertEqual(rest, "ارسال   صف انتشار")

    def test_none_of_them_is_a_group_command(self):
        for name in ("botmode", "botbtn", "botpress"):
            self.assertNotIn(name, commands.GROUP_COMMANDS)
            self.assertNotIn(name, commands.GROUP_ONLY)
            self.assertNotIn(name, commands.ANYONE_COMMANDS)


if __name__ == "__main__":
    unittest.main()
