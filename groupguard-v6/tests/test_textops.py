"""Cleaning, footers, source links, URL buttons, digests and length limits (textops.py)."""
import os
import sys
import unittest
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "behaviour", "fake_telethon"))

from telethon.tl import types  # noqa: E402

import textops as t  # noqa: E402


def ent(cls, text, piece, **kw):
    """An entity of the given class on the first appearance of `piece` in `text`."""
    off = text.index(piece)
    return cls(offset=off, length=len(piece), **kw)


class CleanTests(unittest.TestCase):
    def test_links_are_removed(self):
        text = "خبر مهم https://example.com/a?b=1 را بخوانید"
        got, ents, changed = t.clean_text(text, [], "links")
        self.assertTrue(changed)
        self.assertEqual(got, "خبر مهم را بخوانید")
        self.assertEqual(ents, [])

    def test_mentions_are_removed_but_links_stay(self):
        text = "کانال ما @mychannel و https://example.com"
        got, _, changed = t.clean_text(text, [], "mentions")
        self.assertTrue(changed)
        self.assertNotIn("@mychannel", got)
        self.assertIn("https://example.com", got)

    def test_all_removes_both(self):
        text = "برای خرید به @shop_bot برو یا t.me/shop/12 را ببین"
        got, _, _ = t.clean_text(text, [], "all")
        self.assertNotIn("@shop_bot", got)
        self.assertNotIn("t.me", got)
        self.assertEqual(got, "برای خرید به برو یا را ببین")

    def test_a_signature_line_disappears_with_its_name(self):
        text = "خبر اول\nخبر دوم\n\n@mychannel"
        got, _, _ = t.clean_text(text, [], "mentions")
        self.assertEqual(got, "خبر اول\nخبر دوم")

    def test_a_linked_word_stays_but_the_link_goes(self):
        text = "برای ثبت نام اینجا بزنید"
        e = ent(types.MessageEntityTextUrl, text, "اینجا", url="https://x.example/reg")
        got, ents, changed = t.clean_text(text, [e], "links")
        self.assertTrue(changed)
        self.assertEqual(got, text)
        self.assertEqual(ents, [])

    def test_formatting_after_a_removed_link_moves_with_the_text(self):
        text = "see https://example.com/page then BOLD word"
        bold = ent(types.MessageEntityBold, text, "BOLD")
        got, ents, _ = t.clean_text(text, [bold], "links")
        self.assertEqual(got, "see then BOLD word")
        self.assertEqual(len(ents), 1)
        self.assertEqual(got[ents[0].offset:ents[0].offset + ents[0].length], "BOLD")

    def test_a_url_entity_is_removed_with_its_text(self):
        text = "read example.com/x now"
        e = ent(types.MessageEntityUrl, text, "example.com/x")
        got, ents, _ = t.clean_text(text, [e], "links")
        self.assertEqual(got, "read now")
        self.assertEqual(ents, [])

    def test_emoji_before_the_link_keep_the_positions_right(self):
        text = "😀😀 https://example.com/x BOLD"
        bold = types.MessageEntityBold(offset=len(text.encode("utf-16-le")) // 2 - 4, length=4)
        got, ents, _ = t.clean_text(text, [bold], "links")
        self.assertEqual(got, "😀😀 BOLD")
        raw = got.encode("utf-16-le")
        self.assertEqual(raw[ents[0].offset * 2:(ents[0].offset + ents[0].length) * 2].decode("utf-16-le"), "BOLD")

    def test_nothing_to_clean_nothing_changes(self):
        got, ents, changed = t.clean_text("plain words only", [], "all")
        self.assertEqual((got, ents, changed), ("plain words only", [], False))

    def test_off_and_unknown_modes_do_nothing(self):
        text = "see https://example.com"
        self.assertEqual(t.clean_text(text, [], "off")[0], text)
        self.assertEqual(t.clean_text(text, [], "bogus")[0], text)
        self.assertFalse(t.clean_text(text, [], "off")[2])

    def test_the_original_entities_are_not_changed(self):
        text = "see https://example.com/page then BOLD"
        bold = ent(types.MessageEntityBold, text, "BOLD")
        before = (bold.offset, bold.length)
        t.clean_text(text, [bold], "links")
        self.assertEqual((bold.offset, bold.length), before)

    def test_a_post_that_was_only_a_link_becomes_empty(self):
        got, _, changed = t.clean_text("https://example.com/a", [], "links")
        self.assertTrue(changed)
        self.assertEqual(got, "")

    def test_blank_runs_are_tidied(self):
        text = "one\n\nhttps://example.com\n\ntwo"
        got, _, _ = t.clean_text(text, [], "links")
        self.assertEqual(got, "one\n\ntwo")


class AppendTests(unittest.TestCase):
    def test_lines_go_under_the_text(self):
        got, ents = t.append_lines("hello", [], ["— footer"])
        self.assertEqual(got, "hello\n\n— footer")

    def test_empty_text_gives_just_the_lines(self):
        self.assertEqual(t.append_lines("", [], ["a", "b"])[0], "a\nb")

    def test_no_lines_no_change(self):
        got, ents = t.append_lines("hello", ["x"], ["", "  ", None])
        self.assertEqual((got, ents), ("hello", ["x"]))

    def test_formatting_is_kept(self):
        b = types.MessageEntityBold(offset=0, length=5)
        got, ents = t.append_lines("hello", [b], ["footer"])
        self.assertEqual(ents, [b])

    def test_with_a_limit_the_text_is_cut_and_the_footer_stays_whole(self):
        footer = "📢 @mychannel"
        body = "word " * 400
        got, _ = t.append_lines(body, [], [footer], 1024)
        self.assertLessEqual(len(got), 1024)
        self.assertTrue(got.endswith("\n\n" + footer))
        self.assertIn("…\n\n", got)                                  # the cut is in the text, not in the footer

    def test_a_text_that_fits_is_not_cut(self):
        got, _ = t.append_lines("short text", [], ["footer"], 1024)
        self.assertEqual(got, "short text\n\nfooter")

    def test_the_formatting_of_a_cut_text_is_cut_with_it(self):
        b = types.MessageEntityBold(offset=2000, length=10)
        got, ents = t.append_lines("word " * 500, [b], ["footer"], 1024)
        self.assertEqual(ents, [])                                   # it was in the part that was cut off

    def test_a_footer_that_is_too_long_does_not_eat_the_whole_text(self):
        footer = "f" * 1000
        got, _ = t.append_lines("a" * 600, [], [footer], 1024)
        self.assertTrue(got.startswith("a" * 600))                   # no room: the caller's final cut decides


class FitTests(unittest.TestCase):
    def test_short_text_is_unchanged(self):
        self.assertEqual(t.fit("abc", [], 10), ("abc", []))

    def test_long_text_is_cut_at_a_word(self):
        text = "word " * 100
        got, _ = t.fit(text, [], 50)
        self.assertLessEqual(len(got), 50)
        self.assertTrue(got.endswith("…"))
        self.assertTrue(got[:-1].endswith("word"))

    def test_formatting_beyond_the_cut_goes(self):
        text = "a" * 30 + " " + "b" * 30
        keep = types.MessageEntityBold(offset=0, length=10)
        lose = types.MessageEntityBold(offset=40, length=10)
        got, ents = t.fit(text, [keep, lose], 35)
        self.assertEqual(len(ents), 1)
        self.assertEqual(ents[0].offset, 0)

    def test_formatting_across_the_cut_is_clipped(self):
        text = "x" * 100
        e = types.MessageEntityBold(offset=10, length=80)
        got, ents = t.fit(text, [e], 40)
        self.assertEqual(len(ents), 1)
        self.assertLessEqual(ents[0].offset + ents[0].length, len(got))

    def test_an_emoji_is_not_cut_in_half(self):
        text = "a" * 9 + "😀" * 10
        got, _ = t.fit(text, [], 11)                  # 11 units: 9 letters + one emoji (2 units) would be 11
        got.encode("utf-16-le")                         # must not raise: no lone surrogate left
        for ch in got:
            self.assertFalse(0xD800 <= ord(ch) <= 0xDFFF)

    def test_the_limit_counts_utf16_units(self):
        text = "😀" * 600                                # 1200 units
        got, _ = t.fit(text, [], t.CAPTION_LIMIT)
        self.assertLessEqual(len(got.encode("utf-16-le")) // 2, t.CAPTION_LIMIT)


class LinesTests(unittest.TestCase):
    def test_url_buttons_become_lines(self):
        kb = types.ReplyInlineMarkup([
            types.KeyboardButtonRow([types.KeyboardButtonUrl("ثبت نام", "https://example.com/reg"),
                                     types.KeyboardButtonCallback("like", b"1")]),
            types.KeyboardButtonRow([types.KeyboardButtonUrl("سایت", "https://example.com")]),
        ])
        self.assertEqual(t.buttons_lines(kb), ["🔗 ثبت نام: https://example.com/reg", "🔗 سایت: https://example.com"])

    def test_no_markup_no_lines(self):
        self.assertEqual(t.buttons_lines(None), [])
        self.assertEqual(t.buttons_lines(NS(rows=[])), [])

    def test_the_same_button_twice_is_one_line_and_there_is_a_limit(self):
        rows = [types.KeyboardButtonRow([types.KeyboardButtonUrl("a", "https://x.example/1")] * 2)]
        self.assertEqual(len(t.buttons_lines(types.ReplyInlineMarkup(rows))), 1)
        many = [types.KeyboardButtonRow([types.KeyboardButtonUrl(f"b{i}", f"https://x.example/{i}")]) for i in range(20)]
        self.assertEqual(len(t.buttons_lines(types.ReplyInlineMarkup(many))), t.MAX_BUTTON_LINES)

    def test_source_line(self):
        self.assertEqual(t.source_line({"username": "news", "title": "News"}, 12), "🔗 منبع: https://t.me/news/12")
        self.assertEqual(t.source_line({"username": "news"}, None), "🔗 منبع: https://t.me/news")
        self.assertEqual(t.source_line({"title": "Private one"}, 12), "🔗 منبع: Private one")
        self.assertEqual(t.source_line({}, 12), "")

    def test_post_link(self):
        self.assertEqual(t.post_link({"username": "news"}, 5), "https://t.me/news/5")
        self.assertIsNone(t.post_link({"title": "x"}, 5))
        self.assertIsNone(t.post_link({"username": "news"}, None))


class DigestTests(unittest.TestCase):
    def test_headline_is_the_first_real_line(self):
        self.assertEqual(t.headline("\n\n🔴 خبر فوری: سقوط قیمت\nادامه خبر"), "🔴 خبر فوری: سقوط قیمت")

    def test_headline_drops_links_and_names(self):
        self.assertEqual(t.headline("https://example.com/a\n@channel1\nتیتر اصلی"), "تیتر اصلی")
        self.assertEqual(t.headline("تیتر https://example.com/a @channel1"), "تیتر")

    def test_headline_is_cut(self):
        got = t.headline("x" * 300, 50)
        self.assertEqual(len(got), 50)
        self.assertTrue(got.endswith("…"))

    def test_a_post_without_words_has_no_headline(self):
        self.assertEqual(t.headline(""), "")
        self.assertEqual(t.headline("https://example.com"), "")

    def test_the_digest_lists_the_items(self):
        items = [{"h": "اولی", "link": "https://t.me/a/1", "src": "A"}, {"h": "دومی", "link": None, "src": "B"}]
        text, used = t.make_digest(items, "اخبار")
        self.assertEqual(used, 2)
        self.assertIn("1. اولی — A\nhttps://t.me/a/1", text)
        self.assertIn("2. دومی — B", text)
        self.assertIn("2 مورد", text.splitlines()[0])

    def test_a_long_digest_is_cut_with_a_note(self):
        items = [{"h": "خبر " + "x" * 80, "link": "https://t.me/a/%d" % i, "src": "A"} for i in range(100)]
        text, used = t.make_digest(items, "اخبار")
        self.assertLess(used, 100)
        self.assertLessEqual(len(text), 3800)
        self.assertIn(f"… و {100 - used} مورد دیگر", text)

    def test_an_item_without_a_headline_still_shows(self):
        text, used = t.make_digest([{"h": "", "link": None, "src": ""}], "")
        self.assertEqual(used, 1)
        self.assertIn("(بدون متن)", text)


# ============================================================================ exact edges (found by mutation testing)
class CleanEdgeTests(unittest.TestCase):
    def test_a_link_entity_that_the_pattern_does_not_know_is_cut_with_its_text(self):
        text = "read short.zzz/abc now"
        self.assertIsNone(t.URL_RE.search(text))                      # only the entity knows it is a link
        e = ent(types.MessageEntityUrl, text, "short.zzz/abc")
        self.assertEqual(t.clean_text(text, [e], "links"), ("read now", [], True))
        self.assertEqual(t.clean_text(text, [e], "all"), ("read now", [], True))
        got, ents, changed = t.clean_text(text, [e], "mentions")      # not its mode: left alone
        self.assertEqual((got, ents, changed), (text, [e], False))

    def test_a_name_entity_that_the_pattern_does_not_know_is_cut_with_its_text(self):
        text = "write to @ab now"
        self.assertIsNone(t.MENTION_RE.search(text))
        e = ent(types.MessageEntityMention, text, "@ab")
        self.assertEqual(t.clean_text(text, [e], "mentions"), ("write to now", [], True))
        self.assertEqual(t.clean_text(text, [e], "all"), ("write to now", [], True))
        got, ents, changed = t.clean_text(text, [e], "links")
        self.assertEqual((got, ents, changed), (text, [e], False))

    def test_other_formatting_is_never_touched_in_any_mode(self):
        text = "see https://example.com/a and @abcde now BOLD end"
        bold = ent(types.MessageEntityBold, text, "BOLD")
        for what in ("mentions", "links", "all"):
            got, ents, _ = t.clean_text(text, [bold], what)
            self.assertEqual(len(ents), 1, what)
            self.assertEqual(got[ents[0].offset:ents[0].offset + ents[0].length], "BOLD", what)
        plain = "BOLD only"
        b2 = ent(types.MessageEntityBold, plain, "BOLD")
        for what in ("mentions", "links", "all"):
            self.assertEqual(t.clean_text(plain, [b2], what), (plain, [b2], False), what)

    def test_hidden_links_and_hidden_names_follow_their_own_mode(self):
        text = "open here or ask Ali please"
        link = ent(types.MessageEntityTextUrl, text, "here", url="https://x.example/a")
        who = ent(types.MessageEntityMentionName, text, "Ali", user_id=5)
        got, ents, changed = t.clean_text(text, [link, who], "links")
        self.assertEqual((got, changed), (text, True))
        self.assertEqual([type(e).__name__ for e in ents], ["MessageEntityMentionName"])
        got, ents, changed = t.clean_text(text, [link, who], "mentions")
        self.assertEqual((got, changed), (text, True))
        self.assertEqual([type(e).__name__ for e in ents], ["MessageEntityTextUrl"])
        self.assertEqual(t.clean_text(text, [link, who], "all"), (text, [], True))
        # nothing of the kind of the mode: nothing changes at all
        got, ents, changed = t.clean_text(text, [who], "links")
        self.assertEqual((got, ents, changed), (text, [who], False))
        got, ents, changed = t.clean_text(text, [link], "mentions")
        self.assertEqual((got, ents, changed), (text, [link], False))

    def test_an_entity_that_shrinks_to_nothing_is_dropped(self):
        text = "see\nhttps://example.com/a\nmore"
        bold = ent(types.MessageEntityBold, text, "https://example.com/a")
        got, ents, changed = t.clean_text(text, [bold], "links")
        self.assertEqual((got, ents, changed), ("see\n\nmore", [], True))

    def test_nothing_to_clean_in_an_empty_text(self):
        self.assertEqual(t.clean_text("", [], "all"), ("", [], False))
        self.assertEqual(t.clean_text(None, [], "all"), (None, [], False))
        self.assertEqual(t.clean_text(None, [], "links"), (None, [], False))
        e = types.MessageEntityBold(offset=0, length=3)
        self.assertEqual(t.clean_text("", [e], "mentions"), ("", [e], False))

    def test_what_a_removed_link_leaves_behind_is_tidied(self):
        clean = lambda text: t.clean_text(text, [], "links")[0]                      # noqa: E731
        self.assertEqual(clean("see https://example.com/a \nnext"), "see\nnext")       # blanks before a line end
        self.assertEqual(clean("https://example.com/a\n\nreal text"), "real text")      # blank lines at the start
        self.assertEqual(clean("https://example.com/a real text"), "real text")         # a blank at the start
        self.assertEqual(clean("real text\n\nhttps://example.com/a"), "real text")      # at the end
        self.assertEqual(clean("one\n\n\n\nhttps://example.com/a\n\ntwo"), "one\n\ntwo")  # long runs of blank lines
        self.assertEqual(clean("one https://example.com/a  two"), "one two")           # a double blank
        self.assertEqual(clean("one\ttwo https://example.com/a\t\tthree"), "one\ttwo three")


class AppendEdgeTests(unittest.TestCase):
    def test_the_text_and_the_footer_fill_the_limit_exactly(self):
        for limit in (100, 1024):
            got, _ = t.append_lines("a" * 2000, [], ["FOOT"], limit)
            self.assertEqual(len(got), limit)
            self.assertTrue(got.endswith("…\n\nFOOT"))

    def test_the_text_is_cut_down_to_forty_letters_but_no_further(self):
        # room = limit - footer - 2: exactly MIN_BODY (40) -> the text is cut to it
        got, _ = t.append_lines("a" * 500, [], ["FOOT"], 40 + 4 + 2)
        self.assertEqual(got, "a" * 39 + "…" + "\n\n" + "FOOT")
        # one less: no room worth the name, so the text is left whole for the caller's final cut
        got, _ = t.append_lines("a" * 500, [], ["FOOT"], 40 + 4 + 2 - 1)
        self.assertEqual(got, "a" * 500 + "\n\n" + "FOOT")

    def test_lines_are_joined_without_empty_ones(self):
        self.assertEqual(t.append_lines("hello", [], ["a", "", "b", "  "])[0], "hello\n\na\nb")
        self.assertEqual(t.append_lines("hello\n\n", [], ["a"])[0], "hello\n\na")
        self.assertEqual(t.append_lines("  \n ", [], ["a"])[0], "a")


class FitEdgeTests(unittest.TestCase):
    def test_a_text_of_exactly_the_limit_is_not_cut(self):
        self.assertEqual(t.fit("a" * 10, [], 10), ("a" * 10, []))
        self.assertEqual(t.fit("a" * 11, [], 10), ("a" * 9 + "…", []))

    def test_the_cut_text_with_its_dots_is_exactly_the_limit(self):
        for limit in (2, 3, 5, 40, 1024):
            got, _ = t.fit("a" * 3000, [], limit)
            self.assertEqual(got, "a" * (limit - 1) + "…", limit)

    def test_the_cut_is_at_the_last_space_within_the_window(self):
        self.assertEqual(t.fit("aaaa bbbb cccc dddd eeee", [], 17)[0], "aaaa bbbb cccc…")
        # a space at the very start of the window is not a place to cut at ...
        text = "a" * 19 + " " + "b" * 30
        self.assertEqual(t.fit(text, [], 40)[0], "a" * 19 + " " + "b" * 19 + "…")
        # ... one letter further on it is
        text = "a" * 20 + " " + "b" * 30
        self.assertEqual(t.fit(text, [], 40)[0], "a" * 20 + "…")
        # a new line is a place to cut at too
        self.assertEqual(t.fit("aaaa bbbb\ncccc dddd eeee", [], 17)[0], "aaaa bbbb\ncccc…")
        self.assertEqual(t.fit("aaaaaaaaa\nbbbbbbbbbbbbbbbbbbbb", [], 17)[0], "aaaaaaaaa…")

    def test_a_long_text_looks_further_back_for_a_space(self):
        # cut at 400: the window is a quarter of it (100 letters), so a space 90 letters back is found
        text = "a" * 310 + " " + "b" * 200
        self.assertEqual(t.fit(text, [], 401)[0], "a" * 310 + "…")
        # a space further back than that is not looked for
        text = "a" * 250 + " " + "b" * 300
        self.assertEqual(t.fit(text, [], 401)[0], "a" * 250 + " " + "b" * 149 + "…")

    def test_an_emoji_is_never_cut_in_half(self):
        low = "\U00010000"                       # the first one outside the basic plane: D800 DC00
        self.assertEqual(t.fit("ab" + low + "cdefgh", [], 4)[0], "ab…")              # the cut would split it
        self.assertEqual(t.fit("ab" + low + "cdefgh", [], 5)[0], "ab" + low + "…")   # the cut is after it
        high = "\U0010FFFF"                      # the last one: DBFF DFFF
        self.assertEqual(t.fit("ab" + high + "cdefgh", [], 4)[0], "ab…")
        self.assertEqual(t.fit("ab" + high + "cdefgh", [], 5)[0], "ab" + high + "…")

    def test_formatting_that_starts_where_the_cut_is_goes(self):
        text = "aaaa bbbb cccc dddd eeee"
        e = types.MessageEntityBold(offset=14, length=3)
        got, ents = t.fit(text, [e], 17)
        self.assertEqual(got, "aaaa bbbb cccc…")
        self.assertEqual(ents, [])
        inside = types.MessageEntityBold(offset=10, length=4)       # "cccc": it ends right at the cut
        got, ents = t.fit(text, [inside], 17)
        self.assertEqual([(e.offset, e.length) for e in ents], [(10, 4)])


class SmallPiecesEdgeTests(unittest.TestCase):
    def test_signature_of_odd_entities(self):
        self.assertEqual(t.signature("a", [NS()]), ("a", (("SimpleNamespace", 0, 0, None),)))
        self.assertEqual(t.signature(None), ("", ()))
        b = types.MessageEntityBold(offset=2, length=3)
        self.assertEqual(t.signature("abcde", [b]), ("abcde", (("MessageEntityBold", 2, 3, None),)))
        link = types.MessageEntityTextUrl(offset=0, length=2, url="https://x.example")
        self.assertEqual(t.signature("ab", [link]), ("ab", (("MessageEntityTextUrl", 0, 2, "https://x.example"),)))

    def test_a_button_without_a_title_is_just_its_address(self):
        rows = [types.KeyboardButtonRow([types.KeyboardButtonUrl("", "https://example.com/x"),
                                         types.KeyboardButtonUrl("   ", "https://example.com/y"),
                                         types.KeyboardButtonUrl(" سایت ", "https://example.com/z")])]
        self.assertEqual(t.buttons_lines(types.ReplyInlineMarkup(rows)),
                         ["🔗 https://example.com/x", "🔗 https://example.com/y", "🔗 سایت: https://example.com/z"])

    def test_headline_edges(self):
        self.assertEqual(t.headline("x" * 300), "x" * 99 + "…")                 # the default limit is 100
        self.assertEqual(t.headline("x" * 100), "x" * 100)
        self.assertEqual(t.headline("x" * 50, 50), "x" * 50)                    # exactly the limit stays whole
        self.assertEqual(t.headline("x" * 51, 50), "x" * 49 + "…")
        self.assertEqual(t.headline("ab"), "ab")                                # two letters are enough
        self.assertEqual(t.headline("x\nreal title"), "real title")             # one letter is not


class DigestEdgeTests(unittest.TestCase):
    def plain(self, h):
        return {"h": h, "link": None, "src": ""}

    def test_the_text_is_exactly_what_it_says(self):
        items = [{"h": "اولی", "link": "https://t.me/a/1", "src": "A"},
                 {"h": "دومی", "link": None, "src": ""},
                 {"h": "سومی"}]
        text, used = t.make_digest(items, "")
        self.assertEqual(used, 3)
        self.assertEqual(text, "📰 3 مورد\n\n1. اولی — A\nhttps://t.me/a/1\n2. دومی\n3. سومی")
        text, _ = t.make_digest(items, "اخبار")
        self.assertEqual(text.splitlines()[0], "📰 اخبار — 3 مورد")

    def test_a_block_fits_up_to_the_exact_limit(self):
        items = [self.plain("x" * 30), self.plain("y" * 30)]
        head = "📰 2 مورد"
        b1, b2 = "1. " + "x" * 30, "2. " + "y" * 30
        size1 = len(head) + 2 + len(b1) + 1                 # used after the first block
        size2 = size1 + len(b2) + 1                          # ... after the second
        # the limit keeps 40 letters free for the note about what did not fit
        self.assertEqual(t.make_digest(items, "", size1 + 40)[1], 1)
        self.assertEqual(t.make_digest(items, "", size1 + 40 - 1)[1], 0)
        self.assertEqual(t.make_digest(items, "", size2 + 40)[1], 2)
        self.assertEqual(t.make_digest(items, "", size2 + 40 - 1)[1], 1)

    def test_the_note_about_the_rest_is_there_only_when_something_is_left(self):
        items = [self.plain("x" * 30), self.plain("y" * 30)]
        text, used = t.make_digest(items, "", 10 ** 6)
        self.assertEqual(used, 2)
        self.assertNotIn("مورد دیگر", text)
        size1 = len("📰 2 مورد") + 2 + len("1. " + "x" * 30) + 1
        text, used = t.make_digest(items, "", size1 + 40)
        self.assertEqual(used, 1)
        self.assertEqual(text.splitlines()[-1], "… و 1 مورد دیگر")
        text, used = t.make_digest(items, "", size1 + 40 - 1)
        self.assertEqual(used, 0)
        self.assertEqual(text.splitlines()[-1], "… و 2 مورد دیگر")

    def test_the_default_limit_is_3800(self):
        def build(total):
            items = [self.plain("x" * 80) for _ in range(40)]
            head = f"📰 {len(items)} مورد"
            size = len(head) + 2 + sum(len(f"{i}. {it['h']}") + 1 for i, it in enumerate(items, 1))
            items[-1]["h"] = "x" * (80 + total - size)       # the last block takes up the difference
            return items
        fits = build(3760)                                    # 3800 - 40: just fits
        self.assertEqual(t.make_digest(fits, "")[1], 40)
        self.assertEqual(t.make_digest(fits, "", 3800), t.make_digest(fits, ""))
        over = build(3761)                                    # one more: the last item does not
        self.assertEqual(t.make_digest(over, "")[1], 39)
        self.assertLessEqual(len(t.make_digest(over, "")[0]), 3800)


if __name__ == "__main__":
    unittest.main()
