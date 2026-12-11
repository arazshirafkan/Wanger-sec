"""Tests for the newer parts that do not need Telegram: text clean-up, spam detectors,
text rewriting, the CAS reply reader, the version-2 state, the new commands and settings.

Run from the project folder:   python -m unittest discover -s tests -v
"""
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cas  # noqa: E402
import commands  # noqa: E402
import config  # noqa: E402
import rewrite  # noqa: E402
import rules  # noqa: E402
import spam  # noqa: E402
import state as state_mod  # noqa: E402
import textnorm  # noqa: E402
import texts  # noqa: E402

ALL_RULES = frozenset({"url", "mention", "forward"})


def ad(text, names=()):
    return rules.detect_ad(text, names, False, ALL_RULES)


class TextNormTests(unittest.TestCase):
    def test_invisible_characters_are_dropped(self):
        self.assertEqual(textnorm.strip_invisible("t​.me/a‍bc️"), "t.me/abc")
        self.assertEqual(textnorm.strip_invisible("a⠀bㅤc"), "abc")

    def test_full_width_letters(self):
        self.assertEqual(textnorm.clean("ＴＥＳＴ"), "test")

    def test_deobfuscate_forms(self):
        cases = {
            "visit example[.]com now": "example.com",
            "visit example(dot)com now": "example.com",
            "t . me / abc": "t.me/abc",
            "telegram .me/ abc": "telegram.me/abc",
            "h t t p s : / / evil.example": "https://evil.example",
            "t dot me / abc": "t.me/abc",
            "تی دات می / abc": "t.me/abc",
            "go to example dot com": "example.com",
            "go to example . com": "example.com",
        }
        for src, expect in cases.items():
            self.assertIn(expect, textnorm.deobfuscate(src), src)

    def test_ordinary_sentences_are_left_alone(self):
        for s in ("I read it. Live music is fun", "the .com extension", "i.e. this is fine",
                  "Hello there. Online shopping is common", "سلام. خوبی؟"):
            self.assertEqual(textnorm.deobfuscate(s), textnorm.clean(s), s)

    def test_match_form_ignores_numbers_and_symbols(self):
        a = textnorm.match_form("Buy now!!! 0912-111-2222 😀 cheap")
        b = textnorm.match_form("buy NOW 0935 999 8888 cheap")
        self.assertEqual(a, b)


class EvasionAdTests(unittest.TestCase):
    def test_evasions_are_caught(self):
        for text in ("join t . me / mychannel", "join t​.me/mychannel", "see example dot com",
                     "see example[.]com", "تی دات می / mychannel", "my site: example . com",
                     "@my​channel_name", "ＨＴＴＰＳ://evil.example"):
            self.assertIsNotNone(ad(text), text)

    def test_normal_text_is_not_an_ad(self):
        for text in ("I read it. Live music", "the .com extension", "e.g. this", "سلام دوستان",
                     "what time is it? ok. see you", "price: 12.50 dollars"):
            self.assertIsNone(ad(text), text)


class SignalTests(unittest.TestCase):
    def test_count_emoji(self):
        self.assertEqual(spam.count_emoji("hello"), 0)
        self.assertEqual(spam.count_emoji("😀😀😀"), 3)
        self.assertEqual(spam.count_emoji("👍🏽"), 1)            # the skin tone is not another emoji
        self.assertEqual(spam.count_emoji("🇮🇷🇩🇪"), 2)          # two flags
        self.assertEqual(spam.count_emoji("❤️🔥"), 2)

    def test_spaced_run(self):
        self.assertEqual(spam.longest_spaced_run("a b c d e"), 5)
        self.assertEqual(spam.longest_spaced_run("ل ی ن ک"), 4)
        self.assertEqual(spam.longest_spaced_run("this is a normal sentence"), 1)
        self.assertEqual(spam.longest_spaced_run(""), 0)

    def test_signals_reason(self):
        self.assertEqual(spam.signals_reason("😀" * 16), "emoji")
        self.assertIsNone(spam.signals_reason("😀" * 15))
        self.assertEqual(spam.signals_reason("@aaaaaa @bbbbbb @cccccc @dddddd"), "mentions")
        self.assertEqual(spam.signals_reason("hi", ["MessageEntityMention"] * 4), "mentions")
        self.assertEqual(spam.signals_reason("https://a.example https://b.example https://c.example"), "links")
        self.assertEqual(spam.signals_reason("س ل ا م خ و ب ی"), "spaced")
        self.assertIsNone(spam.signals_reason("a normal friendly message with a link https://a.example"))

    def test_limit_zero_switches_a_check_off(self):
        self.assertIsNone(spam.signals_reason("😀" * 30, max_emoji=0))
        self.assertIsNone(spam.signals_reason("a b c d e f g", spaced_run=0))


class ScriptTests(unittest.TestCase):
    def test_script_letters(self):
        self.assertEqual(spam.script_letters("привет мир", {"cyrillic"}), 9)
        self.assertEqual(spam.script_letters("你好世界", {"cjk"}), 4)
        self.assertEqual(spam.script_letters("سلام hello", {"cyrillic", "cjk"}), 0)
        self.assertEqual(spam.script_letters("привет", set()), 0)
        self.assertEqual(spam.script_letters("hello", {"unknown"}), 0)

    def test_names_of_scripts(self):
        self.assertIn("cyrillic", spam.SCRIPT_NAMES)
        self.assertIn("cjk", spam.SCRIPT_NAMES)


class SimilarityTests(unittest.TestCase):
    SPAM = "Earn money fast with our crypto signals, join the vip group today and get 500 dollars bonus"

    def test_similar_message_matches(self):
        s = spam.SampleSet([spam.sample_key(self.SPAM)])
        self.assertGreater(s.best("EARN money fast with our crypto signals!!! join the VIP group today and get 900 dollars bonus"), 0.65)

    def test_different_message_does_not_match(self):
        s = spam.SampleSet([spam.sample_key(self.SPAM)])
        self.assertLess(s.best("Hello everyone, does anybody know when the next meeting of our group is planned?"), 0.3)

    def test_short_texts_are_never_compared(self):
        self.assertIsNone(spam.sample_key("hi there"))
        s = spam.SampleSet()
        self.assertFalse(s.add("short"))
        self.assertEqual(s.best("short"), 0.0)
        self.assertEqual(len(s), 0)

    def test_persian_spam(self):
        text = "با ما پول در بیاور! همین حالا عضو کانال سیگنال‌های ویژه شو و روزی ۵۰۰ هزار تومان کسب کن"
        s = spam.SampleSet([spam.sample_key(text)])
        self.assertGreater(s.best("با ما پول در بیار همین الان عضو کانال سیگنال‌های ویژه شو و روزی ۹۰۰ هزار تومان کسب کن"), 0.5)


class NameTests(unittest.TestCase):
    def test_ad_names(self):
        self.assertEqual(spam.name_reason("Cheap pills t.me/shop", ""), "url")
        self.assertEqual(spam.name_reason("Ali", "@best_channel"), "mention")
        self.assertEqual(spam.name_reason("buy at example dot com", None), "url")

    def test_normal_names(self):
        for first, last in (("Ali", "Rezaei"), ("علی", "رضایی"), ("Mary-Jane", ""), (None, None), ("", "")):
            self.assertIsNone(spam.name_reason(first, last), (first, last))


class _Ent:
    def __init__(self, offset, length, url=None):
        self.offset, self.length = offset, length
        if url is not None:
            self.url = url


class RewriteTests(unittest.TestCase):
    def test_replace_and_strip(self):
        text = "Great news from @other today\nMore here\n— via @other"
        new, ents, changed = rewrite.rewrite(text, [], [("@other", "@mine")], [])
        self.assertTrue(changed)
        self.assertEqual(new, "Great news from @mine today\nMore here\n— via @mine")
        new, ents, changed = rewrite.rewrite(text, [], [], ["via @other"])
        self.assertEqual(new, "Great news from @other today\nMore here")

    def test_no_rules_no_change(self):
        new, ents, changed = rewrite.rewrite("abc", [_Ent(0, 3)], [], [])
        self.assertFalse(changed)
        self.assertEqual(new, "abc")

    def test_case_insensitive(self):
        new, _e, _c = rewrite.rewrite("Hello @OTHER!", [], [("@other", "@mine")], [])
        self.assertEqual(new, "Hello @mine!")

    def test_entities_follow_the_text(self):
        text = "Hello @other and bold"
        bold = _Ent(text.index("bold"), 4)
        new, ents, _c = rewrite.rewrite(text, [bold], [("@other", "@me")], [])
        self.assertEqual(new, "Hello @me and bold")
        self.assertEqual(new[ents[0].offset:ents[0].offset + ents[0].length], "bold")
        self.assertEqual(bold.offset, text.index("bold"))        # the original is untouched

    def test_emoji_take_two_utf16_places(self):
        text = "😀 @other 🔥bold"
        off = len(rewrite.to_utf16("😀 @other 🔥"))
        bold = _Ent(off, 4)
        new, ents, _c = rewrite.rewrite(text, [bold], [("@other", "@m")], [])
        self.assertEqual(new, "😀 @m 🔥bold")
        u = rewrite.to_utf16(new)
        self.assertEqual(u[ents[0].offset:ents[0].offset + ents[0].length], "bold")

    def test_link_entity_url_is_rewritten_too(self):
        text = "click here"
        link = _Ent(0, 5, url="https://t.me/other")
        new, ents, changed = rewrite.rewrite(text, [link], [("t.me/other", "t.me/mine")], [])
        self.assertTrue(changed)
        self.assertEqual(ents[0].url, "https://t.me/mine")

    def test_stripping_everything_gives_empty_text(self):
        new, ents, changed = rewrite.rewrite("ad: buy now", [_Ent(0, 2)], [], ["buy now"])
        self.assertEqual(new, "")
        self.assertEqual(ents, [])


class CasTests(unittest.TestCase):
    def test_reply_reading(self):
        P = cas.parse_reply
        self.assertIs(P({"ok": True, "result": {"banned": True}}), True)
        self.assertIs(P({"ok": True, "result": {"is_banned": True}}), True)
        self.assertIs(P({"ok": True, "result": {"offenses": 2}}), True)
        self.assertIs(P({"ok": True, "result": {"banned": False}}), False)
        self.assertIs(P({"ok": True, "result": {"offenses": 0}}), False)
        self.assertIs(P({"ok": False, "description": "Record not found."}), False)
        self.assertIs(P({"ok": False, "error_code": 404}), False)

    def test_anything_unclear_means_cannot_tell(self):
        P = cas.parse_reply
        for payload in (None, [], "banned", {}, {"ok": True}, {"ok": True, "result": {}},
                        {"ok": True, "result": {"offenses": True}}, {"ok": False, "description": "boom"},
                        {"ok": True, "result": "yes"}):
            self.assertIsNone(P(payload), payload)

    def _fake_urlopen(self, body=b"{}", error=None):
        class Resp:
            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *a):
                return False

            def read(self_inner, n=-1):
                return body
        if error:
            return mock.patch("cas.urllib.request.urlopen", side_effect=error)
        return mock.patch("cas.urllib.request.urlopen", return_value=Resp())

    def test_check_with_a_banned_reply(self):
        with self._fake_urlopen(b'{"ok": true, "result": {"banned": true}}') as m:
            verdict, info = cas.check(123, "KEY", 3)
        self.assertIs(verdict, True)
        req = m.call_args[0][0]
        self.assertIn("user_id=123", req.full_url)
        self.assertEqual(req.get_header("Authorization"), "Bearer KEY")

    def test_check_survives_garbage_and_network_errors(self):
        with self._fake_urlopen(b"<html>nope</html>"):
            self.assertIsNone(cas.check(1, "K")[0])
        with self._fake_urlopen(error=OSError("down")):
            self.assertIsNone(cas.check(1, "K")[0])

    def test_bad_key_raises(self):
        import urllib.error
        err = urllib.error.HTTPError("u", 401, "no", {}, None)
        with self._fake_urlopen(error=err):
            with self.assertRaises(cas.CasAuthError):
                cas.check(1, "BAD")


class StateV2Tests(unittest.TestCase):
    def setUp(self):
        self.t = [1000.0]
        self.s = state_mod.State(clock=lambda: self.t[0])
        self.s.activate(-100, "G", 5, 1)

    def test_new_groups_have_every_switch_off(self):
        g = self.s.group(-100)
        for f in state_mod.FEATURES:
            self.assertFalse(g[f], f)
        self.assertEqual(g["notes"], {})
        self.assertEqual(g["samples"], [])
        self.assertIsNone(g["lock"])

    def test_version_1_files_still_load(self):
        old = {"v": 1, "admins": {"5": "@a"}, "bots": {"9": "@b"}, "sources": {}, "targets": {},
               "groups": {"-100": {"title": "Old", "active": True, "until": None,
                                   "links": True, "flood": False, "service": False}}}
        s = state_mod.State.from_json(json.dumps(old))
        g = s.group(-100)
        self.assertTrue(g["links"])
        self.assertFalse(g["signals"])
        self.assertEqual(g["trusted"], {})
        self.assertTrue(s.is_active(-100))
        self.assertEqual(s.gbans, {})
        self.assertFalse(s.paused)

    def test_round_trip_keeps_everything(self):
        s = self.s
        s.set_feature(-100, "signals", True)
        s.trust(-100, 77, None)
        s.trust(-100, 78, 5000.0)
        s.add_sample(-100, "some spam text that is long enough")
        s.set_welcome(-100, "hi {name}")
        s.set_rules(-100, "be kind")
        s.set_note(-100, "price", "100")
        s.gban(666, 1, "spammer")
        s.set_bot_dst(9, [-5])
        s.set_bot_cap(9, 20)
        s.set_setting("copy_mode", "copy")
        s.add_rewrite("@a", "@b")
        s.add_strip("sign")
        again = state_mod.State.from_json(s.to_json())
        g = again.group(-100)
        self.assertTrue(g["signals"])
        self.assertTrue(again.is_trusted(-100, 77))
        self.assertEqual(g["welcome"], "hi {name}")
        self.assertEqual(again.notes(-100), {"price": "100"})
        self.assertTrue(again.is_gbanned(666))
        self.assertEqual(again.bot_dst(9), [-5])
        self.assertEqual(again.bot_cap(9), 20)
        self.assertEqual(again.settings["copy_mode"], "copy")
        self.assertEqual(again.rewrites, [["@a", "@b"]])
        self.assertEqual(again.strips, ["sign"])

    def test_trust_expires(self):
        self.s.trust(-100, 5, 1100.0)
        self.assertTrue(self.s.is_trusted(-100, 5))
        self.t[0] = 1100.0
        self.assertFalse(self.s.is_trusted(-100, 5))
        self.assertEqual(self.s.trusted(-100), [])

    def test_untrust(self):
        self.s.trust(-100, 5)
        self.assertTrue(self.s.untrust(-100, 5))
        self.assertFalse(self.s.untrust(-100, 5))

    def test_samples_are_limited_and_unique(self):
        for i in range(10):
            self.s.add_sample(-100, f"text number {i}", limit=4)
        self.assertEqual(self.s.samples(-100), [f"text number {i}" for i in range(6, 10)])
        self.assertFalse(self.s.add_sample(-100, "text number 9"))
        self.assertEqual(self.s.clear_samples(-100), 4)
        self.assertEqual(self.s.clear_samples(-100), 0)

    def test_notes(self):
        self.assertTrue(self.s.set_note(-100, "a", "1"))
        self.assertFalse(self.s.set_note(-100, "a", "2"))
        self.assertEqual(self.s.notes(-100)["a"], "2")
        self.assertTrue(self.s.remove_note(-100, "a"))
        self.assertFalse(self.s.remove_note(-100, "a"))

    def test_gban(self):
        self.assertTrue(self.s.gban(5, 1, "x"))
        self.assertFalse(self.s.gban(5, 1, "y"))
        self.assertTrue(self.s.is_gbanned(5))
        self.assertTrue(self.s.ungban(5))
        self.assertFalse(self.s.ungban(5))

    def test_bot_options_never_widen_by_themselves(self):
        s = self.s
        s.add_bot(9, "@b")
        s.add_target(-5, {"title": "T"})
        s.add_target(-6, {"title": "U"})
        s.set_bot_dst(9, [-5])
        self.assertEqual(s.bot_dst(9), [-5])
        s.remove_target(-5)                                   # its only destination is gone ...
        self.assertEqual(s.bot_dst(9), [])                    # ... the bot posts nowhere (not everywhere!)
        s.set_bot_dst(9, None)
        self.assertIsNone(s.bot_dst(9))
        s.set_bot_cap(9, 3)
        self.assertEqual(s.bot_cap(9), 3)
        s.set_bot_cap(9, 0)
        self.assertIsNone(s.bot_cap(9))
        s.set_bot_cap(9, 4)
        s.remove_bot(9)
        self.assertNotIn(9, s.bot_opts)

    def test_rewrite_rules(self):
        s = self.s
        self.assertEqual(s.add_rewrite("@A", "@b"), "ok")
        self.assertEqual(s.add_rewrite("@a", "@c"), "updated")
        self.assertEqual(s.rewrites, [["@A", "@c"]])
        self.assertTrue(s.remove_rewrite("@a"))
        self.assertFalse(s.remove_rewrite("@a"))
        self.assertTrue(s.add_strip("Sign"))
        self.assertFalse(s.add_strip("sign"))
        self.assertTrue(s.remove_strip("SIGN"))

    def test_settings_and_pause(self):
        self.assertFalse(self.s.paused)
        self.s.set_setting("paused", True)
        self.assertTrue(self.s.paused)
        self.s.set_setting("paused", None)
        self.assertFalse(self.s.paused)

    def test_unknown_names_are_refused(self):
        with self.assertRaises(ValueError):
            self.s.set_feature(-100, "nonsense", True)
        with self.assertRaises(ValueError):
            self.s.set_value(-100, "nonsense", 1)


class NewCommandTests(unittest.TestCase):
    def test_every_switch_has_text_and_a_command_word(self):
        for f in state_mod.FEATURES:
            self.assertIn(f, texts.FEATURE_LABELS)
            self.assertIn(f, texts.FEATURE_COMMANDS)
        for name in commands.SWITCH_COMMANDS:
            self.assertIn(name, state_mod.FEATURES)

    def test_persian_command_words(self):
        P = commands.parse
        expect = {
            "!نشانه روشن": "signals", "!شبیه روشن": "similar", "!اسم روشن": "names", "!الفبا روشن": "alphabet",
            "!ضدکانال روشن": "antichannel", "!ضدربات روشن": "kickbots", "!درخواست روشن": "joinreq",
            "!اسپمرها روشن": "cas", "!آزمایشی روشن": "dry", "!گزارش": "report", "!ضداسپم روشن": "antispam",
            "!قفل": "lock", "!باز": "unlock", "!آهسته 30": "slow", "!اعتماد": "trust", "!اعتمادها": "trusted",
            "!اسپمه": "markspam", "!بن‌همه": "gban", "!رفع‌بن‌همه": "ungban", "!خوشامد سلام": "welcome",
            "!قوانین": "rules", "!یادداشت a b": "note", "!حذف‌یادداشت a": "delnote", "!یادداشت‌ها": "notes",
            "/pause": "pause", "/توقف": "pause", "/ادامه": "resume", "/castest 5": "castest",
        }
        for text, name in expect.items():
            c = P(text)
            self.assertIsNotNone(c, text)
            self.assertEqual(c.name, name, text)

    def test_old_spam_word_is_still_the_flood_switch(self):
        self.assertEqual(commands.parse("!اسپم روشن").name, "flood")

    def test_rest_keeps_line_breaks(self):
        c = commands.parse("!یادداشت قیمت سطر اول\nسطر دوم")
        self.assertEqual(c.rest, "قیمت سطر اول\nسطر دوم")
        self.assertEqual(commands.split_first(c.rest), ("قیمت", "سطر اول\nسطر دوم"))
        self.assertEqual(commands.split_first(""), ("", ""))

    def test_group_only_and_public(self):
        self.assertIn("lock", commands.GROUP_ONLY)
        self.assertNotIn("gban", commands.GROUP_ONLY)
        self.assertNotIn("help", commands.GROUP_ONLY)
        self.assertEqual(commands.PUBLIC_COMMANDS, frozenset({"rules", "report"}))
        self.assertNotIn("pause", commands.GROUP_COMMANDS)

    def test_hours_and_minutes_use_parse_days(self):
        self.assertEqual(commands.parse_days("24"), 24)
        self.assertEqual(commands.parse_days("۲۴"), 24)
        self.assertEqual(commands.parse_days("دائم"), "perm")
        self.assertIsNone(commands.parse_days("1234567"))
        self.assertIn("لغو", commands.REMOVE_WORDS)


class NewConfigTests(unittest.TestCase):
    BASE = {"API_ID": "1", "API_HASH": "h", "TG_SESSION": "s", "OWNER_ID": "5"}

    def load(self, **extra):
        env = dict(self.BASE, **extra)
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(config, "load_dotenv", lambda *a, **k: None):
            return config.load_config()

    def test_defaults(self):
        c = self.load()
        self.assertEqual((c.max_emoji, c.max_mentions, c.max_links, c.spaced_run), (15, 3, 2, 5))
        self.assertEqual(c.similarity, 65)
        self.assertEqual(c.banned_scripts, frozenset({"cyrillic", "cjk"}))
        self.assertEqual(c.report_threshold, 3)
        self.assertEqual(c.copy_mode, "forward")
        self.assertEqual(c.dedup_hours, 24)
        self.assertEqual(c.cas_api_key, "")

    def test_overrides(self):
        c = self.load(CAS_API_KEY="abc", MAX_EMOJI="5", SIMILARITY="80", BANNED_SCRIPTS="greek, thai",
                      REPORT_THRESHOLD="4", COPY_MODE="COPY", DEDUP_HOURS="0", JOINREQ_POLL="0")
        self.assertEqual(c.cas_api_key, "abc")
        self.assertEqual(c.max_emoji, 5)
        self.assertEqual(c.similarity, 80)
        self.assertEqual(c.banned_scripts, frozenset({"greek", "thai"}))
        self.assertEqual(c.report_threshold, 4)
        self.assertEqual(c.copy_mode, "copy")
        self.assertEqual(c.dedup_hours, 0)
        self.assertEqual(c.joinreq_poll, 0)

    def test_bad_values_are_refused(self):
        for extra in ({"COPY_MODE": "teleport"}, {"SIMILARITY": "10"}, {"SIMILARITY": "150"},
                      {"BANNED_SCRIPTS": "klingon"}, {"REPORT_THRESHOLD": "1"}, {"MAX_EMOJI": "x"},
                      {"DEFAULT_FEATURES": "links,nonsense"}):
            with self.assertRaises(config.ConfigError, msg=str(extra)):
                self.load(**extra)

    def test_default_features_can_name_the_new_switches(self):
        c = self.load(DEFAULT_FEATURES="links,signals,names")
        self.assertEqual(c.default_features, ("links", "names", "signals"))


class NewTextTests(unittest.TestCase):
    def test_help_texts_mention_every_command_word(self):
        for word in ("!لینک", "!فلود", "!سرویس", "!نشانه", "!شبیه", "!اسم", "!الفبا", "!ضدکانال", "!گزارش",
                     "!ضدربات", "!درخواست", "!اسپمرها", "!آزمایشی", "!اسپمه", "!اعتماد", "!قفل", "!باز",
                     "!آهسته", "!ضداسپم", "!خوشامد", "!قوانین", "!یادداشت", "!بن‌همه"):
            self.assertIn(word, texts.HELP_GROUP, word)
        everything = texts.HELP_OWNER + "\n" + "\n".join(texts.HELP_TOPICS.values())
        for word in ("/botdst", "/botcap", "/pause", "/resume", "/dedup", "/mode", "/addrep", "/addstrip",
                     "/gban", "/castest", "/addadmin", "/addsrc", "/adddst", "/addbot", "/setcat", "/routes"):
            self.assertIn(word, everything, word)
            self.assertIn(word, texts.HELP_COMMANDS, word)          # the short list has every command

    def test_help_fits_in_a_few_messages(self):
        self.assertLessEqual(len(texts.chunk(texts.HELP_GROUP)), 2)
        self.assertLessEqual(len(texts.chunk(texts.HELP_OWNER)), 2)
        for name, page in texts.HELP_TOPICS.items():
            self.assertLessEqual(len(texts.chunk(page)), 2, name)

    def test_reasons_exist_for_every_rule(self):
        for key in ("links", "sig_emoji", "sig_mentions", "sig_links", "sig_spaced", "newbie_media",
                    "alphabet", "similar", "flood", "spam", "antichannel", "reported"):
            self.assertIn(key, texts.WHY)
        for key in ("gban", "name", "cas", "kickbot"):
            self.assertIn(key, texts.WHY_MEMBER)


class CategoryStateTests(unittest.TestCase):
    """Forwarding categories: a source feeds only the destinations that share a category with it."""

    def make(self):
        s = state_mod.State()
        s.add_source(-1, {"title": "A"}, ["خبر"])
        s.add_source(-2, {"title": "B"}, ["خبر"])
        s.add_source(-3, {"title": "C"}, ["ورزش"])
        s.add_target(-10, {"title": "X"}, ["خبر"])
        s.add_target(-11, {"title": "Y"}, ["ورزش"])
        return s

    def test_posts_go_only_to_the_same_category(self):
        s = self.make()
        self.assertEqual(sorted(s.source_targets(-1)), [-10])
        self.assertEqual(sorted(s.source_targets(-2)), [-10])
        self.assertEqual(sorted(s.source_targets(-3)), [-11])

    def test_without_categories_everything_goes_everywhere_as_before(self):
        s = state_mod.State()
        s.add_source(-1, {"title": "A"})
        s.add_target(-10, {"title": "X"})
        s.add_target(-11, {"title": "Y"})
        self.assertEqual(sorted(s.source_targets(-1)), [-11, -10])
        self.assertEqual(state_mod.chan_cats({}), ["عمومی"])
        self.assertNotIn("cats", s.sources[-1])               # nothing extra is stored

    def test_categorised_channels_do_not_disturb_the_general_ones(self):
        s = self.make()
        s.add_source(-4, {"title": "G"})
        s.add_target(-12, {"title": "Z"})
        self.assertEqual(sorted(s.source_targets(-4)), [-12])         # general -> general only
        self.assertEqual(sorted(s.source_targets(-1)), [-10])

    def test_a_channel_can_be_in_several_categories(self):
        s = self.make()
        s.set_cats(-10, ["خبر", "ورزش"])                      # a "master" destination
        self.assertEqual(sorted(s.source_targets(-1)), [-10])
        self.assertEqual(sorted(s.source_targets(-3)), [-11, -10])
        s.set_cats(-1, ["خبر", "ورزش"])                       # a source feeding two categories
        self.assertEqual(sorted(s.source_targets(-1)), [-11, -10])

    def test_spelling_variants_are_one_category(self):
        s = state_mod.State()
        s.add_source(-1, {}, ["ورزشی"])
        s.add_target(-10, {}, ["ورزشي"])                      # Arabic "ye"
        s.add_target(-11, {}, ["News"])
        s.add_source(-2, {}, ["news"])
        self.assertEqual(sorted(s.source_targets(-1)), [-10])
        self.assertEqual(sorted(s.source_targets(-2)), [-11])
        self.assertEqual(state_mod.clean_cats(["a", "A", " a "]), ["a"])

    def test_general_words_mean_the_default_category(self):
        self.assertEqual(state_mod.clean_cats(["general", "عمومی"]), ["عمومی"])
        s = state_mod.State()
        s.add_source(-1, {}, ["general"])
        self.assertNotIn("cats", s.sources[-1])               # stored the same way as "no category"

    def test_re_adding_keeps_the_categories_unless_new_ones_are_given(self):
        s = self.make()
        self.assertEqual(s.add_source(-1, {"title": "A renamed"}), "exists")
        self.assertEqual(s.sources[-1]["cats"], ["خبر"])
        self.assertEqual(s.sources[-1]["title"], "A renamed")
        self.assertEqual(s.add_source(-1, {"title": "A"}, ["خبر"]), "exists")
        self.assertEqual(s.add_source(-1, {"title": "A"}, ["ورزش"]), "updated")
        self.assertEqual(s.sources[-1]["cats"], ["ورزش"])      # what is typed replaces the old categories

    def test_set_cats(self):
        s = self.make()
        self.assertEqual(s.set_cats(-1, ["ورزش"]), "src")
        self.assertEqual(s.set_cats(-10, ["ورزش"]), "dst")
        self.assertIsNone(s.set_cats(-999, ["x"]))
        self.assertEqual(sorted(s.source_targets(-1)), [-11, -10])
        s.set_cats(-1, ["عمومی"])
        self.assertNotIn("cats", s.sources[-1])

    def test_unknown_or_removed_source_has_no_destination(self):
        s = self.make()
        self.assertEqual(s.source_targets(-999), {})
        s.remove_source(-1)
        self.assertEqual(s.source_targets(-1), {})

    def test_overview(self):
        s = self.make()
        s.add_target(-12, {"title": "Z"}, ["ورزش"])
        cats = s.categories()
        self.assertEqual(set(cats), {"خبر", "ورزش"})
        self.assertEqual(cats["خبر"]["src"], [-1, -2])
        self.assertEqual(cats["خبر"]["dst"], [-10])
        self.assertEqual(cats["ورزش"]["dst"], [-11, -12])

    def test_a_channel_is_never_both_source_and_destination(self):
        s = self.make()
        self.assertEqual(s.add_target(-1, {}, ["خبر"]), "conflict")
        self.assertEqual(s.add_source(-10, {}, ["خبر"]), "conflict")

    def test_survives_a_save_and_old_files_still_load(self):
        s = self.make()
        s.set_bot_dst(7, None, ["خبر"])
        again = state_mod.State.from_json(s.to_json())
        self.assertEqual(again.sources[-1]["cats"], ["خبر"])
        self.assertEqual(sorted(again.source_targets(-3)), [-11])
        self.assertEqual(again.bot_cats(7), ["خبر"])
        old = state_mod.State(json.loads(json.dumps({
            "v": 2, "sources": {"-1": {"title": "A"}}, "targets": {"-10": {"title": "X"}},
            "bot_opts": {"7": {"dst": [-10]}}})))
        self.assertEqual(sorted(old.source_targets(-1)), [-10])      # no categories in an old file = all -> all
        self.assertEqual(sorted(old.bot_targets(7)), [-10])


class RobotCategoryTests(unittest.TestCase):
    def make(self):
        s = state_mod.State()
        s.add_target(-10, {"title": "X"}, ["خبر"])
        s.add_target(-11, {"title": "Y"}, ["ورزش"])
        s.add_target(-12, {"title": "Z"}, ["ورزش"])
        return s

    def test_an_unrestricted_robot_reaches_everything(self):
        s = self.make()
        self.assertFalse(s.bot_restricted(7))
        self.assertEqual(sorted(s.bot_targets(7)), [-12, -11, -10])

    def test_a_robot_can_be_tied_to_a_category(self):
        s = self.make()
        s.set_bot_dst(7, None, ["ورزش"])
        self.assertTrue(s.bot_restricted(7))
        self.assertEqual(sorted(s.bot_targets(7)), [-12, -11])
        s.add_target(-13, {"title": "W"}, ["ورزش"])              # a new destination of that category joins in
        self.assertEqual(sorted(s.bot_targets(7)), [-13, -12, -11])

    def test_channels_and_categories_can_be_mixed(self):
        s = self.make()
        s.set_bot_dst(7, [-10], ["ورزش"])
        self.assertEqual(sorted(s.bot_targets(7)), [-12, -11, -10])
        s.set_bot_dst(7, None)                                   # "all" clears both
        self.assertFalse(s.bot_restricted(7))
        self.assertEqual(s.bot_cats(7), [])

    def test_none_stays_none(self):
        s = self.make()
        s.set_bot_dst(7, [])
        self.assertTrue(s.bot_restricted(7))
        self.assertEqual(s.bot_targets(7), {})

    def test_removing_destinations_never_widens_a_robot(self):
        s = self.make()
        s.set_bot_dst(7, [-10])
        s.remove_target(-10)
        self.assertTrue(s.bot_restricted(7))
        self.assertEqual(s.bot_targets(7), {})                   # still restricted, to nothing
        s.set_bot_dst(8, [-11], ["خبر"])
        s.remove_target(-11)
        self.assertEqual(s.bot_dst(8), None)
        self.assertEqual(s.bot_cats(8), ["خبر"])                 # its category keeps limiting it


class AdminAndRouteAliasTests(unittest.TestCase):
    def test_persian_words_for_admins(self):
        for text, name in (("!ادمین", "addadmin"), ("!حذف\u200cادمین", "rmadmin"), ("!ادمین\u200cها", "admins"),
                           ("!پذیرش 123456", "claim"), ("/addadmin 5", "addadmin")):
            self.assertEqual(commands.parse(text).name, name, text)
        self.assertEqual(commands.parse("!پذیرش ۱۲۳۴۵۶").args, ["123456"])          # Persian digits

    def test_persian_words_for_channels(self):
        for text, name in (("/مبدا @a خبر", "addsrc"), ("/مقصد @a خبر", "adddst"), ("/دسته @a x", "setcat"),
                           ("/مسیرها", "routes"), ("/دسته\u200cها", "routes"), ("/مبداها", "srcs"),
                           ("/مقصدها", "dsts"), ("/حذف\u200cمبدأ @a", "rmsrc"), ("/حذف\u200cمقصد @a", "rmdst")):
            self.assertEqual(commands.parse(text).name, name, text)

    def test_who_may_use_what_in_a_group(self):
        self.assertTrue({"addadmin", "rmadmin", "admins"} <= commands.GROUP_COMMANDS)
        self.assertEqual(commands.OWNER_ONLY_GROUP, frozenset({"addadmin", "rmadmin", "admins"}))
        self.assertEqual(commands.ANYONE_COMMANDS, frozenset({"claim"}))
        self.assertNotIn("claim", commands.GROUP_COMMANDS)
        self.assertFalse({"addadmin", "rmadmin", "admins", "claim"} & commands.GROUP_ONLY)   # also fine in private


class HelpTopicTests(unittest.TestCase):
    def test_every_topic_can_be_found_by_its_persian_and_english_word(self):
        for word, key in (("ادمین", "admin"), ("ادمین\u200cها", "admin"), ("admin", "admin"), ("شروع", "start"),
                          ("فوروارد", "forward"), ("دسته\u200cبندی", "forward"), ("ربات\u200cها", "bots"),
                          ("امنیت", "security"), ("دستورها", "commands"), ("مشکل", "problems")):
            self.assertIs(texts.help_topic(word), texts.HELP_TOPICS[key], word)
        self.assertIsNone(texts.help_topic("چیزی"))
        self.assertIsNone(texts.help_topic(""))

    def test_the_main_page_lists_every_topic(self):
        for word in ("/help شروع", "/help ادمین", "/help فوروارد", "/help ربات\u200cها", "/help امنیت",
                     "/help دستورها", "/help مشکل"):
            self.assertIn(word, texts.HELP_OWNER, word)

    def test_the_admin_page_names_all_three_ways(self):
        page = texts.HELP_ADMIN
        for word in ("!ادمین", "!پذیرش", "/addadmin 123456789", "/addadmin @username", "!فعال 30", "Anonymous"):
            self.assertIn(word, page, word)

    def test_the_forward_page_shows_the_category_example(self):
        for word in ("/addsrc", "/adddst", "/routes", "/setcat", "عمومی"):
            self.assertIn(word, texts.HELP_FORWARD, word)


if __name__ == "__main__":
    unittest.main(verbosity=1)
