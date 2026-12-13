"""The table of version-6 settings (knobs.py)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import knobs as kn  # noqa: E402
from commands import norm  # noqa: E402


def parse(name, text, current=None):
    knob = kn.find(name)
    words = [norm(w) for w in text.split()]
    return kn.parse_value(knob, words, text, current)


class NameTests(unittest.TestCase):
    def test_every_knob_is_found_by_every_spelling(self):
        for k in kn.KNOBS:
            for w in k.words:
                self.assertIs(kn.find(w), k, w)
                self.assertIs(kn.find(w.upper()), k)

    def test_no_two_knobs_share_a_spelling(self):
        seen = {}
        for k in kn.KNOBS:
            for w in k.words:
                self.assertNotIn(norm(w), seen, f"{w} is used by {k.name} and {seen.get(norm(w))}")
                seen[norm(w)] = k.name

    def test_unknown_names(self):
        self.assertIsNone(kn.find("zzz"))
        self.assertIsNone(kn.find(""))
        self.assertIsNone(kn.find(None))

    def test_half_spaces_and_arabic_letters_do_not_matter(self):
        self.assertIs(kn.find("حداقل‌طول"), kn.BY_NAME["minlen"])
        self.assertIs(kn.find("لينك‌منبع"), kn.BY_NAME["srclink"])

    def test_scopes(self):
        names = lambda s: {k.name for k in kn.for_scope(s)}          # noqa: E731
        self.assertIn("cap", names("s"))
        self.assertNotIn("cap", names("d"))
        self.assertIn("rate", names("d"))
        self.assertNotIn("rate", names("s"))
        self.assertIn("poll", names("g"))
        self.assertNotIn("poll", names("s") | names("d"))
        self.assertIn("mode", names("d"))
        self.assertNotIn("mode", names("g"))

    def test_every_knob_has_text_and_a_sane_default(self):
        for k in kn.KNOBS:
            self.assertTrue(k.label and k.help, k.name)
            self.assertTrue(set(k.scopes) <= set("gsd"), k.name)
            if k.kind == "choice":
                self.assertIn(k.default if k.default is not None else k.choices[0], k.choices)
            if k.kind == "dur":
                self.assertLessEqual(k.default or 0, k.hi, k.name)
            if k.kind == "int" and k.default:
                self.assertTrue(k.lo <= k.default <= k.hi, k.name)


class ParseTests(unittest.TestCase):
    def test_durations(self):
        self.assertEqual(parse("hold", "90"), (True, 90, ""))                  # a bare number: seconds
        self.assertEqual(parse("hold", "2m")[1], 120)
        self.assertEqual(parse("hold", "۲ دقیقه")[1], 120)
        self.assertEqual(parse("stale", "45")[1], 45 * 60)                     # a bare number: minutes
        self.assertEqual(parse("silence", "6")[1], 6 * 3600)                   # a bare number: hours
        self.assertEqual(parse("poll", "10m")[1], 600)

    def test_a_duration_over_the_limit_or_garbage(self):
        self.assertFalse(parse("hold", "2h")[0])                               # more than 30 minutes
        self.assertFalse(parse("hold", "abc")[0])
        self.assertIn("حداکثر", parse("hold", "2h")[2])

    def test_off_and_default(self):
        self.assertEqual(parse("hold", "off")[1], 0)
        self.assertEqual(parse("rate", "خاموش")[1], 0)
        self.assertEqual(parse("quiet", "off")[1], "")
        self.assertEqual(parse("ad", "off")[1], "off")
        self.assertEqual(parse("lang", "off")[1], "any")
        self.assertIs(parse("hold", "default")[1], kn.UNSET)
        self.assertIs(parse("rate", "پیشفرض")[1], kn.UNSET)
        self.assertIs(parse("srclink", "default")[1], kn.UNSET)

    def test_switches(self):
        self.assertEqual(parse("srclink", "on")[1], True)
        self.assertEqual(parse("srclink", "روشن")[1], True)
        self.assertEqual(parse("srclink", "off")[1], False)
        self.assertEqual(parse("srclink", "خاموش")[1], False)
        self.assertFalse(parse("srclink", "maybe")[0])

    def test_numbers(self):
        self.assertEqual(parse("cap", "20")[1], 20)
        self.assertEqual(parse("cap", "۲۰")[1], 20)
        self.assertEqual(parse("cap", "off")[1], 0)
        self.assertFalse(parse("cap", "5000")[0])
        self.assertFalse(parse("cap", "x")[0])
        self.assertEqual(parse("prio", "0")[1], 5)                  # «off» of a priority is the normal one
        self.assertFalse(parse("prio", "10")[0])
        self.assertEqual(parse("prio", "9")[1], 9)

    def test_choices_and_their_persian_words(self):
        self.assertEqual(parse("mode", "copy")[1], "copy")
        self.assertEqual(parse("mode", "کپی")[1], "copy")
        self.assertEqual(parse("mode", "فوروارد")[1], "forward")
        self.assertFalse(parse("mode", "zzz")[0])
        self.assertEqual(parse("lang", "فارسی")[1], "fa")
        self.assertEqual(parse("lang", "en")[1], "en")
        self.assertEqual(parse("clean", "all")[1], "all")
        self.assertEqual(parse("clean", "لینک")[1], "links")
        self.assertEqual(parse("ad", "strict")[1], "strict")
        self.assertEqual(parse("ad", "روشن")[1], "on")

    def test_the_mode_has_no_off(self):
        self.assertFalse(parse("mode", "off")[0])
        self.assertFalse(parse("mode", "0")[0])
        self.assertIs(parse("mode", "default")[1], kn.UNSET)

    def test_windows_and_clocks(self):
        self.assertEqual(parse("quiet", "23:00-07:00")[1], "23:00-07:00")
        self.assertEqual(parse("quiet", "23 تا 7")[1], "23:00-07:00")
        self.assertFalse(parse("quiet", "23:00")[0])
        self.assertEqual(parse("report", "21:30")[1], "21:30")
        self.assertEqual(parse("report", "9")[1], "09:00")
        self.assertFalse(parse("report", "25:00")[0])
        self.assertEqual(parse("report", "off")[1], None)

    def test_text(self):
        ok, val, _ = kn.parse_value(kn.find("footer"), ["📢", "کانال", "ما"], "📢 کانال ما")
        self.assertEqual(val, "📢 کانال ما")
        self.assertEqual(parse("footer", "off")[1], "")
        self.assertFalse(kn.parse_value(kn.find("footer"), ["x"], "x" * 400)[0])

    def test_no_value(self):
        self.assertFalse(kn.parse_value(kn.find("cap"), [], "")[0])


class ListTests(unittest.TestCase):
    def test_replace(self):
        ok, val, _ = parse("only", "طلا | دلار")
        self.assertEqual(val, ["طلا", "دلار"])
        self.assertEqual(parse("only", "طلا، دلار، طلا")[1], ["طلا", "دلار"])
        self.assertEqual(parse("only", "قیمت طلا")[1], ["قیمت طلا"])

    def test_add_and_remove(self):
        self.assertEqual(parse("skip", "add سکه", ["طلا"])[1], ["طلا", "سکه"])
        self.assertEqual(parse("skip", "add طلا", ["طلا"])[1], ["طلا"])
        self.assertEqual(parse("skip", "rm طلا", ["طلا", "سکه"])[1], ["سکه"])
        self.assertFalse(parse("skip", "rm نقره", ["طلا"])[0])
        self.assertFalse(parse("skip", "add", ["طلا"])[0])

    def test_clear_and_default(self):
        self.assertEqual(parse("only", "off", ["a"])[1], [])
        self.assertEqual(parse("only", "clear", ["a"])[1], [])
        self.assertIs(parse("only", "default", ["a"])[1], kn.UNSET)

    def test_too_many(self):
        many = " | ".join(f"w{i}" for i in range(40))
        self.assertFalse(parse("only", many)[0])


class StorageTests(unittest.TestCase):
    def test_put_get_has(self):
        h = {}
        self.assertIsNone(kn.get(h, "cap"))
        self.assertFalse(kn.has(h, "cap"))
        kn.put(h, "cap", 5)
        self.assertEqual(kn.get(h, "cap"), 5)
        self.assertTrue(kn.has(h, "cap"))
        kn.put(h, "cap", 0)                                # an explicit off is a value
        self.assertTrue(kn.has(h, "cap"))
        kn.put(h, "cap", kn.UNSET)
        self.assertFalse(kn.has(h, "cap"))
        self.assertNotIn("o", h)                          # the empty dict is not left behind

    def test_holder_may_be_none(self):
        self.assertIsNone(kn.get(None, "cap"))
        self.assertFalse(kn.has(None, "cap"))

    def test_effective_takes_the_first_level_that_has_it(self):
        dst, src, glob = {}, {}, {}
        self.assertEqual(kn.effective("rate", dst, src, glob), 0)           # built-in default
        kn.put(glob, "rate", 60)
        self.assertEqual(kn.effective("rate", dst, src, glob), 60)
        kn.put(dst, "rate", 10)
        self.assertEqual(kn.effective("rate", dst, src, glob), 10)
        kn.put(dst, "rate", 0)                              # a destination may switch it off
        self.assertEqual(kn.effective("rate", dst, src, glob), 0)

    def test_autocopy_is_off_by_default_and_can_be_enabled_explicitly(self):
        self.assertFalse(kn.effective("autocopy", {}, {}))
        h = {}
        kn.put(h, "autocopy", True)
        self.assertTrue(kn.effective("autocopy", h, {}))
        kn.put(h, "autocopy", False)
        self.assertFalse(kn.effective("autocopy", h, {}))

    def test_filter_opts_of_one_level(self):
        h = {}
        kn.put(h, "minlen", 20)
        kn.put(h, "only", ["a"])
        kn.put(h, "cap", 5)                                 # not a filter
        self.assertEqual(kn.filter_opts(h), {"minlen": 20, "only": ["a"]})
        self.assertEqual(kn.filter_opts({}), {})
        self.assertEqual(kn.filter_opts(None), {})

    def test_lists_of_all_levels(self):
        a, b = {}, {}
        kn.put(a, "only", ["x"])
        kn.put(b, "only", ["y", "z"])
        self.assertEqual(kn.lists("only", a, {}, b), [(0, ["x"]), (2, ["y", "z"])])


class ShowTests(unittest.TestCase):
    def test_values_in_words(self):
        self.assertEqual(kn.show(kn.find("hold"), 120), "2 دقیقه")
        self.assertEqual(kn.show(kn.find("hold"), 0), "خاموش")
        self.assertEqual(kn.show(kn.find("rate"), 30), "30 پست در ساعت")
        self.assertEqual(kn.show(kn.find("rate"), 0), "خاموش")
        self.assertEqual(kn.show(kn.find("srclink"), True), "روشن")
        self.assertEqual(kn.show(kn.find("srclink"), False), "خاموش")
        self.assertEqual(kn.show(kn.find("ad"), "off"), "خاموش")
        self.assertEqual(kn.show(kn.find("lang"), "any"), "همه")
        self.assertEqual(kn.show(kn.find("lang"), "fa"), "fa")
        self.assertEqual(kn.show(kn.find("only"), ["a", "b"]), "a، b")
        self.assertEqual(kn.show(kn.find("only"), []), "خاموش")
        self.assertEqual(kn.show(kn.find("quiet"), ""), "خاموش")
        self.assertEqual(kn.show(kn.find("prio"), 5), "5")

    def test_lines_say_where_a_value_comes_from(self):
        dst, glob = {}, {}
        kn.put(glob, "rate", 60)
        kn.put(dst, "digest", 3600)
        text = "\n".join(kn.lines("d", dst, glob))
        self.assertIn("خلاصهٔ دوره‌ای [digest]: 1 ساعت", text)
        self.assertNotIn("خلاصهٔ دوره‌ای [digest]: 1 ساعت (", text)
        self.assertIn("[rate]: 60 پست در ساعت (از سطح بالاتر)", text)
        self.assertIn("[quiet]: خاموش (پیش‌فرض)", text)

    def test_only_this_scope_is_listed(self):
        text = "\n".join(kn.lines("s", {}, {}))
        self.assertIn("[cap]", text)
        self.assertNotIn("[rate]", text)


# ============================================================================ exact edges (found by mutation testing)
class LimitEdgeTests(unittest.TestCase):
    def test_every_duration_limit_is_reachable_exactly_and_not_above(self):
        for k in kn.KNOBS:
            if k.kind != "dur":
                continue
            ok, val, err = parse(k.name, f"{k.hi}s")
            self.assertTrue(ok, f"{k.name}: {err}")
            self.assertEqual(val, k.hi, k.name)
            self.assertFalse(parse(k.name, f"{k.hi + 1}s")[0], k.name)

    def test_every_number_limit_is_reachable_exactly_and_not_above(self):
        for k in kn.KNOBS:
            if k.kind != "int":
                continue
            self.assertEqual(parse(k.name, str(k.hi)), (True, k.hi, ""), k.name)
            ok, _, err = parse(k.name, str(k.hi + 1))
            self.assertFalse(ok, k.name)
            self.assertIn("بین", err)
            if k.lo:
                self.assertEqual(parse(k.name, str(k.lo))[1], k.lo, k.name)

    def test_a_number_of_seven_digits_is_not_even_read(self):
        ok, _, err = parse("rate", "999999")            # six digits: read, but out of range
        self.assertFalse(ok)
        self.assertIn("بین", err)
        ok, _, err = parse("rate", "9999999")           # seven digits: refused at once
        self.assertFalse(ok)
        self.assertIn("یک عدد بنویس", err)

    def test_a_text_may_be_300_letters(self):
        footer = kn.find("footer")
        self.assertEqual(kn.parse_value(footer, ["x"], "x" * 300), (True, "x" * 300, ""))
        ok, _, err = kn.parse_value(footer, ["x"], "x" * 301)
        self.assertFalse(ok)
        self.assertIn("۳۰۰", err)

    def test_no_value_is_refused_by_every_kind_of_setting(self):
        for k in kn.KNOBS:
            self.assertEqual(kn.parse_value(k, [], ""), (False, None, "یک مقدار بنویس."), k.name)

    def test_a_kind_nobody_knows_is_refused(self):
        weird = kn.Knob("w", "g", "weird", ("w",), "W", "h")
        self.assertEqual(kn.parse_value(weird, ["21:00"], "21:00"), (False, None, "نوع نامعلوم."))
        self.assertEqual(kn.parse_value(weird, ["on"], "on"), (False, None, "نوع نامعلوم."))

    def test_a_choice_without_extra_spellings(self):
        plain = kn.Knob("c", "g", "choice", ("c",), "C", "h", default="a", choices=("a", "b"))
        self.assertEqual(kn.parse_value(plain, ["b"], "b"), (True, "b", ""))
        ok, val, err = kn.parse_value(plain, ["zzz"], "zzz")
        self.assertEqual((ok, val), (False, None))
        self.assertIn("a، b", err)


class ListEdgeTests(unittest.TestCase):
    def test_a_phrase_with_spaces_is_one_item(self):
        self.assertEqual(parse("skip", "add سکه طلا", ["x"])[1], ["x", "سکه طلا"])
        self.assertEqual(parse("skip", "rm سکه طلا", ["x", "سکه طلا"])[1], ["x"])
        self.assertEqual(parse("skip", "add a | b، c d", [])[1], ["a", "b", "c d"])

    def test_thirty_items_at_most_when_adding(self):
        have = [f"w{i}" for i in range(29)]
        ok, val, _ = parse("skip", "add last", have)
        self.assertEqual((ok, val), (True, have + ["last"]))                    # 30 in all
        ok, val, err = parse("skip", "add last | more", have)
        self.assertEqual((ok, val), (False, None))                              # 31 would be too many
        self.assertIn("۳۰", err)
        ok, val, _ = parse("skip", "add w3 | w4", have)                         # words already there are not new
        self.assertEqual((ok, val), (True, have))

    def test_thirty_items_at_most_when_replacing(self):
        thirty = [f"w{i}" for i in range(30)]
        self.assertEqual(parse("only", " | ".join(thirty))[1], thirty)
        ok, val, err = parse("only", " | ".join(thirty + ["w30"]))
        self.assertEqual((ok, val), (False, None))
        self.assertIn("۳۰", err)

    def test_nothing_but_separators_is_refused(self):
        for text in ("،", "|", "،،|"):
            self.assertEqual(parse("only", text), (False, None, "یک کلمه یا عبارت بنویس."), text)


class StorageEdgeTests(unittest.TestCase):
    def test_unsetting_something_that_is_not_there(self):
        holder = {}
        kn.put(holder, "rate", kn.UNSET)
        self.assertEqual(holder, {})
        holder = {"o": "damaged"}                       # a damaged state file: nothing to remove, nothing crashes
        kn.put(holder, "rate", kn.UNSET)
        self.assertEqual(holder, {"o": "damaged"})
        holder = {"o": {"cap": 3}}
        kn.put(holder, "rate", kn.UNSET)
        self.assertEqual(holder, {"o": {"cap": 3}})

    def test_the_last_value_taken_away_takes_the_dict_with_it(self):
        holder = {}
        kn.put(holder, "rate", 5)
        kn.put(holder, "rate", kn.UNSET)
        self.assertEqual(holder, {})


class ShowEdgeTests(unittest.TestCase):
    def test_a_text_that_looks_like_a_word_of_a_choice_is_shown_as_it_is(self):
        self.assertEqual(kn.show(kn.find("footer"), "any"), "any")
        self.assertEqual(kn.show(kn.find("footer"), "off"), "off")
        self.assertEqual(kn.show(kn.find("quiet"), "any"), "any")

    def test_lines_without_any_level(self):
        text = "\n".join(kn.lines("g"))
        self.assertIn("[rate]: خاموش (پیش‌فرض)", text)
        self.assertIn("[poll]: خاموش (پیش‌فرض)", text)
        self.assertIn("[catchup]: خاموش (پیش‌فرض)", text)

    def test_list_lines_have_no_origin_mark(self):
        label = kn.BY_NAME["only"].label
        mine = {}
        kn.put(mine, "only", ["طلا", "سکه"])
        self.assertIn(f"• {label} [only]: طلا، سکه", kn.lines("d", mine, {}))
        self.assertIn(f"• {label} [only]: خاموش", kn.lines("d", {}, {}))

    def test_a_default_that_comes_from_outside_the_table(self):
        label = kn.BY_NAME["mode"].label
        plain = kn.lines("d", {}, {}, defaults={"mode": "copy"})
        self.assertIn(f"• {label} [mode]: copy (پیش‌فرض)", plain)
        noted = kn.lines("d", {}, {}, defaults={"mode": ("copy", "از /mode")})
        self.assertIn(f"• {label} [mode]: copy (از /mode)", noted)
        mine = {}
        kn.put(mine, "mode", "forward")                              # set here: the outside default is not shown
        self.assertIn(f"• {label} [mode]: forward", kn.lines("d", mine, {}, defaults={"mode": ("copy", "از /mode")}))
        above = {}
        kn.put(above, "mode", "copy")                               # set above: that says «from a higher level»
        self.assertIn(f"• {label} [mode]: copy (از سطح بالاتر)", kn.lines("d", {}, above, defaults={"mode": "forward"}))


if __name__ == "__main__":
    unittest.main()
