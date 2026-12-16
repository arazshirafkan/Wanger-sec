"""Tests for the parts that do not need Telegram.

Run from the project folder:   python -m unittest discover -s tests -v
"""
import http.client
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import commands  # noqa: E402
import config  # noqa: E402
import health  # noqa: E402
import rules  # noqa: E402
import state as state_mod  # noqa: E402
import texts  # noqa: E402


class FakeClock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class CommandTests(unittest.TestCase):
    def test_persian_and_english_names(self):
        self.assertEqual(commands.parse("!فعال 30").name, "on")
        self.assertEqual(commands.parse("/on 30").name, "on")
        self.assertEqual(commands.parse("!غیرفعال").name, "off")
        self.assertEqual(commands.parse("!وضعیت").name, "status")
        self.assertEqual(commands.parse("!لینک روشن").name, "links")
        self.assertEqual(commands.parse("!فلود خاموش").name, "flood")
        self.assertEqual(commands.parse("!سرویس روشن").name, "service")

    def test_zwnj_and_arabic_letters(self):
        self.assertEqual(commands.parse("!غیر‌فعال").name, "off")
        self.assertEqual(commands.parse("!فعال ۳۰").args, ["30"])
        self.assertEqual(commands.parse("!فعال ٣٠").args, ["30"])
        self.assertEqual(commands.parse("!وضعيت").name, "status")  # Arabic yeh

    def test_deactivate_written_with_a_space(self):
        c = commands.parse("!غیر فعال")
        self.assertEqual((c.name, c.args), ("off", []))
        self.assertEqual(commands.parse("/غیر فعال").name, "off")
        self.assertIsNone(commands.parse("!غیر"))          # just a word, not a command
        self.assertIsNone(commands.parse("!غیر از این"))

    def test_not_commands(self):
        for text in (None, "", "hello", "!", "/", "! on", "/ on", "!unknown", "فعال 30", "on"):
            self.assertIsNone(commands.parse(text), text)

    def test_bot_suffix_and_raw_args(self):
        c = commands.parse("/on@somebot 3")
        self.assertEqual((c.name, c.args), ("on", ["3"]))
        c = commands.parse("/addsrc @My_Channel")
        self.assertEqual(c.raw, ["@My_Channel"])  # raw keeps case

    def test_days(self):
        self.assertEqual(commands.parse_days("۳۰"), 30)
        self.assertEqual(commands.parse_days("دائم"), "perm")
        self.assertEqual(commands.parse_days("permanent"), "perm")
        self.assertEqual(commands.parse_days("0"), 0)
        self.assertIsNone(commands.parse_days("abc"))
        self.assertIsNone(commands.parse_days("-5"))
        self.assertIsNone(commands.parse_days(None))

    def test_switch(self):
        self.assertIs(commands.parse_switch("روشن"), True)
        self.assertIs(commands.parse_switch("ON"), True)
        self.assertIs(commands.parse_switch("خاموش"), False)
        self.assertIs(commands.parse_switch("off"), False)
        self.assertIsNone(commands.parse_switch("شاید"))
        self.assertIsNone(commands.parse_switch(None))


class AdRuleTests(unittest.TestCase):
    def test_links(self):
        for text in ("see https://example.com/x", "t.me/somechannel", "www.site.ir", "example.com",
                     "join telegram.me/abc", "سلام site.ir عالیه"):
            self.assertEqual(rules.detect_ad(text), "url", text)

    def test_entities(self):
        self.assertEqual(rules.detect_ad("hi", ["MessageEntityTextUrl"]), "url")
        self.assertEqual(rules.detect_ad("hi", ["MessageEntityUrl"]), "url")
        self.assertEqual(rules.detect_ad("hi", ["MessageEntityMention"]), "mention")
        self.assertIsNone(rules.detect_ad("hi", ["MessageEntityBold"]))

    def test_mentions(self):
        self.assertEqual(rules.detect_ad("join @best_channel now"), "mention")
        self.assertIsNone(rules.detect_ad("@abc"))              # too short to be a username
        self.assertIsNone(rules.detect_ad("mail: x@yy"))        # not a mention

    def test_forward(self):
        self.assertEqual(rules.detect_ad("hello", [], True), "forward")
        self.assertIsNone(rules.detect_ad("hello", [], True, frozenset({"url"})))

    def test_rule_selection(self):
        self.assertIsNone(rules.detect_ad("https://a.com", rules=frozenset({"mention"})))
        self.assertEqual(rules.detect_ad("https://a.com @abcdef", rules=frozenset({"mention"})), "mention")

    def test_no_false_positives(self):
        for text in ("سلام چطوری؟", "i.e. this is fine", "version 1.2.3", "ok.", "3.14",
                     "hello.world", "file.txt", "", "صبح بخیر.سلام", "a.b"):
            self.assertIsNone(rules.detect_ad(text), text)


class FloodTests(unittest.TestCase):
    def make(self):
        clock = FakeClock()
        return clock, rules.FloodTracker(5, 6, 3, 60, clock=clock)

    def test_burst(self):
        clock, t = self.make()
        for i in range(5):
            self.assertIsNone(t.hit(1, 10, i, f"m{i}"))
            clock.advance(0.5)
        kind, ids = t.hit(1, 10, 5, "m5")
        self.assertEqual(kind, "flood")
        self.assertEqual(ids, [0, 1, 2, 3, 4, 5])

    def test_slow_chat_is_fine(self):
        clock, t = self.make()
        for i in range(30):
            self.assertIsNone(t.hit(1, 10, i, f"different text {i}"))
            clock.advance(2)

    def test_users_are_separate(self):
        clock, t = self.make()
        for i in range(5):
            self.assertIsNone(t.hit(1, 10, i, "a"))
            self.assertIsNone(t.hit(1, 11, 100 + i, "b"))
            clock.advance(0.1)

    def test_repeated_text(self):
        clock, t = self.make()
        self.assertIsNone(t.hit(1, 10, 1, "buy my stuff now"))
        clock.advance(10)
        self.assertIsNone(t.hit(1, 10, 2, "Buy  my stuff   NOW"))
        clock.advance(10)
        kind, ids = t.hit(1, 10, 3, "buy my stuff now")
        self.assertEqual((kind, ids), ("spam", [1, 2, 3]))

    def test_short_repeats_are_ignored(self):
        clock, t = self.make()
        for i in range(6):
            self.assertIsNone(t.hit(1, 10, i, "ok"))
            clock.advance(10)

    def test_sweep(self):
        clock, t = self.make()
        t.hit(1, 10, 1, "x")
        clock.advance(500)
        t.sweep()
        self.assertEqual(t._hist, {})


class StateTests(unittest.TestCase):
    def make(self):
        clock = FakeClock(1_000_000.0)
        calls = []
        return clock, calls, state_mod.State(clock=clock, on_change=lambda: calls.append(1))

    def test_activation_for_days(self):
        clock, calls, s = self.make()
        self.assertFalse(s.is_active(-100))
        s.activate(-100, "My group", 7, by=5)
        self.assertTrue(s.is_active(-100))
        self.assertAlmostEqual(s.remaining(-100), 7 * 86400)
        clock.advance(7 * 86400 - 1)
        self.assertTrue(s.is_active(-100))
        clock.advance(2)
        self.assertFalse(s.is_active(-100))       # time is over -> not active even before the sweeper
        self.assertEqual(s.expire_due(), [(-100, "My group")])
        self.assertEqual(s.expire_due(), [])
        self.assertTrue(calls)

    def test_permanent_and_deactivate(self):
        clock, _, s = self.make()
        s.activate(-1, "G", None, by=5)
        clock.advance(10 * 365 * 86400)
        self.assertTrue(s.is_active(-1))
        self.assertIsNone(s.remaining(-1))
        self.assertTrue(s.deactivate(-1))
        self.assertFalse(s.is_active(-1))
        self.assertFalse(s.deactivate(-1))
        self.assertFalse(s.deactivate(-999))

    def test_reactivate_replaces_time(self):
        clock, _, s = self.make()
        s.activate(-1, "G", 30, by=5)
        s.activate(-1, "G", 2, by=5)
        self.assertAlmostEqual(s.remaining(-1), 2 * 86400)

    def test_features_and_defaults(self):
        _, _, s = self.make()
        s.activate(-1, "G", 5, by=5)
        self.assertFalse(s.feature_on(-1, "links"))
        s.set_feature(-1, "links", True)
        self.assertTrue(s.feature_on(-1, "links"))
        s.deactivate(-1)
        self.assertFalse(s.feature_on(-1, "links"))        # inactive group: nothing runs
        s.activate(-2, "H", 5, by=5, defaults=("flood",))  # defaults only for a new group
        self.assertTrue(s.feature_on(-2, "flood"))
        self.assertFalse(s.feature_on(-2, "links"))
        s.activate(-2, "H", 5, by=5, defaults=("links",))
        self.assertFalse(s.feature_on(-2, "links"))
        with self.assertRaises(ValueError):
            s.set_feature(-2, "nonsense", True)

    def test_feature_before_activation_is_remembered(self):
        _, _, s = self.make()
        s.set_feature(-7, "service", True, "Pre-set")
        self.assertFalse(s.feature_on(-7, "service"))
        s.activate(-7, "Pre-set", 3, by=5)
        self.assertTrue(s.feature_on(-7, "service"))

    def test_lists(self):
        _, _, s = self.make()
        self.assertTrue(s.add_admin(5, "@a"))
        self.assertFalse(s.add_admin(5))
        self.assertEqual(s.admins[5], "@a")
        self.assertTrue(s.remove_admin(5))
        self.assertFalse(s.remove_admin(5))
        self.assertTrue(s.add_bot(9, "@b"))
        self.assertTrue(s.remove_bot(9))
        self.assertEqual(s.add_source(-1001, {"title": "S"}), "ok")
        self.assertEqual(s.add_source(-1001, {"title": "S"}), "exists")
        self.assertEqual(s.add_target(-1001, {"title": "S"}), "conflict")
        self.assertEqual(s.add_target(-1002, {"title": "T"}), "ok")
        self.assertEqual(s.add_source(-1002, {"title": "T"}), "conflict")
        self.assertTrue(s.remove_source(-1001))
        self.assertFalse(s.remove_source(-1001))
        self.assertTrue(s.remove_target(-1002))

    def test_json_round_trip(self):
        clock, _, s = self.make()
        s.add_admin(5, "@a")
        s.add_bot(9, "@b")
        s.add_source(-1001, {"title": "Src", "username": "src", "hash": 123})
        s.add_target(-1002, {"title": "Dst فارسی", "username": None, "hash": 456})
        s.activate(-100, "گروه من", 30, by=1)
        s.set_feature(-100, "flood", True)
        again = state_mod.State.from_json(s.to_json(), clock=clock)
        self.assertEqual(again.to_dict(), s.to_dict())
        self.assertTrue(again.is_admin(5))
        self.assertIn(9, again.bots)
        self.assertIn(-1001, again.sources)
        self.assertTrue(again.feature_on(-100, "flood"))
        self.assertEqual(again.group(-100)["title"], "گروه من")

    def test_legacy_v2_state_migrates_without_losing_existing_configuration(self):
        legacy = {
            "v": 2,
            "admins": {"123": "owner"},
            "bots": {"456": "@helper"},
            "bot_opts": {},
            "sources": {"-1001": {"title": "Source", "username": "source", "hash": 11,
                                  "cats": ["news"]}},
            "targets": {"-1002": {"title": "Target", "username": "target", "hash": 22,
                                  "cats": ["news"]}},
            "groups": {"-10": {"title": "Legacy group", "active": True, "links": True}},
            "gbans": {"789": {"by": 123, "at": 1, "note": "legacy"}},
            "settings": {"paused": True, "dedup_hours": 24, "copy_mode": "copy"},
            "rewrites": [["old", "new"]],
            "strips": ["signature"],
            "schedules": {"77": {"chat_id": -1002}},
        }

        migrated = state_mod.State(legacy)

        self.assertEqual(migrated.admins, {123: "owner"})
        self.assertEqual(migrated.bots, {456: "@helper"})
        self.assertEqual(migrated.sources[-1001]["cats"], ["news"])
        self.assertEqual(migrated.targets[-1002]["cats"], ["news"])
        self.assertTrue(migrated.groups[-10]["links"])
        self.assertFalse(migrated.groups[-10]["gadmins"])
        self.assertEqual(migrated.gbans[789]["note"], "legacy")
        self.assertEqual(migrated.settings, legacy["settings"])
        self.assertEqual(migrated.rewrites, [["old", "new"]])
        self.assertEqual(migrated.strips, ["signature"])
        self.assertEqual(migrated.schedules[77]["chat_id"], -1002)
        self.assertEqual(migrated.skips, [])
        self.assertEqual(migrated.fills, {})
        self.assertEqual(migrated.to_dict()["v"], state_mod.SCHEMA_VERSION)

    def test_empty_and_partial_data(self):
        s = state_mod.State.from_json("{}")
        self.assertEqual((s.admins, s.groups), ({}, {}))
        s = state_mod.State({"groups": {"-5": {"title": "x"}}})
        self.assertFalse(s.is_active(-5))
        self.assertFalse(s.group(-5)["links"])


class TextTests(unittest.TestCase):
    def test_remaining(self):
        self.assertEqual(texts.fmt_remaining(90000), "1 روز و 1 ساعت")
        self.assertEqual(texts.fmt_remaining(5 * 3600), "5 ساعت")
        self.assertEqual(texts.fmt_remaining(125), "2 دقیقه")
        self.assertEqual(texts.fmt_remaining(10), "کمتر از یک دقیقه")
        self.assertEqual(texts.fmt_remaining(-5), "کمتر از یک دقیقه")

    def test_until_uses_tehran_time(self):
        self.assertEqual(texts.fmt_until(0), "1970-01-01 03:30 (به وقت تهران)")

    def test_chunk(self):
        self.assertEqual(texts.chunk("short"), ["short"])
        long = "\n".join(f"line {i} " + "x" * 40 for i in range(400))
        parts = texts.chunk(long, 1000)
        self.assertTrue(all(len(p) <= 1000 for p in parts))
        self.assertEqual("\n".join(parts), long)
        blob = "y" * 2500
        self.assertEqual("".join(texts.chunk(blob, 1000)), blob)


class ConfigTests(unittest.TestCase):
    BASE = {"API_ID": "123", "API_HASH": "abc", "TG_SESSION": "sess", "OWNER_ID": "42"}

    def load(self, **extra):
        env = dict(self.BASE, **extra)
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(config, "load_dotenv", lambda *a: None):
            return config.load_config()

    def test_defaults(self):
        c = self.load()
        self.assertEqual((c.api_id, c.owner_id, c.port, c.startup_delay), (123, 42, 10000, 40))
        self.assertEqual(c.state_backend, "telegram")
        self.assertEqual(c.ad_rules, frozenset({"url", "mention", "forward"}))
        self.assertEqual(c.default_features, ())
        self.assertFalse(c.hide_source)

    def test_overrides(self):
        c = self.load(PORT="8080", AD_RULES="url", DEFAULT_FEATURES="links, flood", FORWARD_HIDE_SOURCE="1",
                      STATE_BACKEND="FILE", MUTE_MINUTES="30")
        self.assertEqual((c.port, c.mute_minutes), (8080, 30))
        self.assertEqual(c.ad_rules, frozenset({"url"}))
        self.assertEqual(c.default_features, ("flood", "links"))
        self.assertTrue(c.hide_source)
        self.assertEqual(c.state_backend, "file")

    def test_errors(self):
        for env in ({"API_ID": "x"}, {"OWNER_ID": ""}, {"AD_RULES": "bogus"}, {"STATE_BACKEND": "redis"},
                    {"DEFAULT_FEATURES": "x"}, {"FLOOD_MAX": "0"}, {"TG_SESSION": ""}, {"API_HASH": ""}):
            with self.assertRaises(config.ConfigError, msg=str(env)):
                self.load(**env)


class HealthServerTests(unittest.TestCase):
    def test_endpoints(self):
        h = health.Health()
        server = health.start_server(h, 0)
        port = server.server_address[1]
        try:
            def get(path, method="GET"):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request(method, path)
                r = conn.getresponse()
                body = r.read()
                conn.close()
                return r.status, body

            self.assertEqual(get("/health")[0], 200)
            self.assertEqual(get("/")[0], 200)
            self.assertEqual(get("/status")[0], 503)             # still starting
            h.set("connected")
            self.assertEqual(get("/status")[0], 200)
            h.set("session_invalid", "AuthKeyDuplicatedError")
            self.assertEqual(get("/health")[0], 200)            # keep Render happy
            self.assertEqual(get("/health")[1], b"ok")            # deliberately tiny for uptime probes
            self.assertEqual(get("/status")[0], 503)
            self.assertIn(b"session_invalid", get("/status")[1])  # diagnostics live on /status
            status, body = get("/health", "HEAD")
            self.assertEqual((status, body), (200, b""))
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
