"""The content filters of forwarded posts (filters.py)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import filters as f  # noqa: E402

NEWS = "امروز قیمت طلا در بازار تهران نسبت به دیروز چهار درصد افزایش پیدا کرد و سکه هم بالا رفت"
ENGLISH = "The central bank announced a new decision about the interest rate this afternoon in the capital"
INVITE_AD = "عضو شوید و برنده شوید! t.me/+AbCdEf123456 کد تخفیف ویژه برای شما رایگان"


class WhitelistTests(unittest.TestCase):
    def test_no_words_no_filter(self):
        self.assertIsNone(f.check(NEWS, {}))
        self.assertIsNone(f.check(NEWS, {"only": []}))
        self.assertIsNone(f.check(NEWS, None))

    def test_a_post_with_one_of_the_words_passes(self):
        self.assertIsNone(f.check(NEWS, {"only": ["طلا", "دلار"]}))

    def test_a_post_without_any_of_them_is_stopped(self):
        got = f.check(NEWS, {"only": ["فوتبال", "والیبال"]})
        self.assertEqual(got[0], "only")

    def test_it_matches_whole_words_in_order(self):
        self.assertEqual(f.check(NEWS, {"only": ["قیمت دلار"]})[0], "only")
        self.assertIsNone(f.check(NEWS, {"only": ["قیمت طلا"]}))

    def test_a_picture_without_words_is_stopped_by_a_whitelist(self):
        self.assertEqual(f.check("", {"only": ["طلا"]}, has_media=True)[0], "only")

    def test_a_word_hidden_behind_a_link_counts(self):
        self.assertIsNone(f.check("بخوانید", {"only": ["gold"]}, extra_texts=["https://x.com/gold/price"]))


class SkipTests(unittest.TestCase):
    def test_skip_words_of_a_level(self):
        got = f.check(NEWS, {"skip": ["سکه"]})
        self.assertEqual(got, ("skip", "سکه"))
        self.assertIsNone(f.check(NEWS, {"skip": ["نقره"]}))

    def test_the_address_behind_a_word_is_searched(self):
        got = f.check("اینجا بزن", {"skip": ["spam"]}, extra_texts=["http://spam.example/x"])
        self.assertEqual(got[0], "skip")


class LengthTests(unittest.TestCase):
    def test_short_text_only_posts_are_stopped(self):
        self.assertEqual(f.check("ok", {"minlen": 20})[0], "short")
        self.assertIsNone(f.check("x" * 20, {"minlen": 20}))

    def test_a_picture_is_never_too_short(self):
        self.assertIsNone(f.check("", {"minlen": 20}, has_media=True))
        self.assertIsNone(f.check("hi", {"minlen": 20}, has_media=True))

    def test_zero_is_off(self):
        self.assertIsNone(f.check("", {"minlen": 0}))


class LinkOnlyTests(unittest.TestCase):
    def test_a_bare_link(self):
        self.assertEqual(f.check("https://example.com/a/b", {"linkonly": True})[0], "linkonly")
        self.assertEqual(f.check("t.me/somechannel/12", {"linkonly": True})[0], "linkonly")
        self.assertEqual(f.check("بخوانید https://example.com/a", {"linkonly": True})[0], "linkonly")

    def test_a_link_with_real_words_passes(self):
        self.assertIsNone(f.check("گزارش کامل امروز را اینجا بخوانید https://example.com/a", {"linkonly": True}))

    def test_no_link_passes_and_media_passes(self):
        self.assertIsNone(f.check("hello", {"linkonly": True}))
        self.assertIsNone(f.check("https://example.com/a", {"linkonly": True}, has_media=True))

    def test_off_by_default(self):
        self.assertIsNone(f.check("https://example.com/a/b", {}))


class ForwardedTests(unittest.TestCase):
    def test_posts_the_source_forwarded(self):
        self.assertEqual(f.check(NEWS, {"nofwd": True}, forwarded=True)[0], "fwd")
        self.assertIsNone(f.check(NEWS, {"nofwd": True}, forwarded=False))
        self.assertIsNone(f.check(NEWS, {}, forwarded=True))


class AdTests(unittest.TestCase):
    def test_an_invitation_with_sales_words_is_an_ad(self):
        self.assertEqual(f.check(INVITE_AD, {"ad": "on"})[0], "ad")

    def test_normal_news_with_a_link_is_not(self):
        for text in (NEWS, NEWS + " https://news.example.com/a/1", NEWS + " @newschannel",
                     "گزارش کامل در سایت: example.com/report"):
            self.assertIsNone(f.check(text, {"ad": "on"}), text)
            self.assertIsNone(f.check(text, {"ad": "strict"}), text)

    def test_strict_catches_more_than_on(self):
        text = "کانال ما را دنبال کنید @mychannel @myother"
        self.assertEqual(f.ad_score(text), 2)
        self.assertIsNone(f.check(text, {"ad": "on"}))
        self.assertEqual(f.check(text, {"ad": "strict"})[0], "ad")
        self.assertEqual(f.check(text + " عضویت رایگان", {"ad": "on"})[0], "ad")

    def test_off_never_stops(self):
        self.assertIsNone(f.check(INVITE_AD, {"ad": "off"}))
        self.assertIsNone(f.check(INVITE_AD, {}))

    def test_hidden_invitation_links_count(self):
        hidden = "جوین شو  t . me / + AbCdEf123456  رایگان"
        self.assertGreaterEqual(f.ad_score(hidden), 3)

    def test_the_score_of_an_empty_text_is_zero(self):
        self.assertEqual(f.ad_score(""), 0)
        self.assertEqual(f.ad_score(None), 0)


class LanguageTests(unittest.TestCase):
    def test_persian_only(self):
        self.assertIsNone(f.check(NEWS, {"lang": "fa"}))
        self.assertEqual(f.check(ENGLISH, {"lang": "fa"})[0], "lang")

    def test_english_only(self):
        self.assertIsNone(f.check(ENGLISH, {"lang": "en"}))
        self.assertEqual(f.check(NEWS, {"lang": "en"})[0], "lang")

    def test_a_persian_text_with_a_few_english_words_is_persian(self):
        self.assertIsNone(f.check("امروز بازار بیت کوین و تتر و بایننس بالا رفت BTC USDT", {"lang": "fa"}))

    def test_links_and_names_do_not_count_as_english(self):
        text = "گزارش کامل را بخوانید https://example.com/a/b/c/d @newschannel #news"
        self.assertIsNone(f.check(text, {"lang": "fa"}))

    def test_short_texts_and_pictures_are_not_judged(self):
        self.assertIsNone(f.check("Hello", {"lang": "fa"}))
        self.assertIsNone(f.check("", {"lang": "fa"}, has_media=True))
        self.assertIsNone(f.check("😀😀😀 1234", {"lang": "fa"}))

    def test_any_is_off(self):
        self.assertIsNone(f.check(ENGLISH, {"lang": "any"}))


class OrderTests(unittest.TestCase):
    def test_the_first_matching_filter_is_reported(self):
        got = f.check(ENGLISH, {"lang": "fa", "minlen": 1000})
        self.assertEqual(got[0], "short")           # length comes before language
        self.assertEqual(f.check("x", {"nofwd": True, "minlen": 9}, forwarded=True)[0], "fwd")

    def test_describe(self):
        self.assertIn("سکه", f.describe("skip", "سکه"))
        self.assertTrue(f.describe("ad"))
        self.assertEqual(f.describe("zzz"), "zzz")

    def test_describe_quotes_words_only_for_word_filters(self):
        self.assertEqual(f.describe("skip", "سکه"), f.REASONS["skip"] + " («سکه»)")
        self.assertEqual(f.describe("only", "طلا"), f.REASONS["only"] + " («طلا»)")
        self.assertEqual(f.describe("skip", ""), f.REASONS["skip"])           # nothing to quote
        self.assertEqual(f.describe("ad", "5"), f.REASONS["ad"])              # a score is not a word
        self.assertEqual(f.describe("lang", "fa"), f.REASONS["lang"])
        self.assertEqual(f.describe("zzz", "x"), "zzz")


# ============================================================================ exact edges of every limit
class DefaultsAndDetailsTests(unittest.TestCase):
    def test_a_post_is_not_forwarded_and_has_no_picture_unless_told(self):
        self.assertIsNone(f.check(NEWS, {"nofwd": True}))                     # «forwarded» defaults to no
        self.assertEqual(f.check("ok", {"minlen": 20})[0], "short")           # «has_media» defaults to no
        self.assertEqual(f.check("", {"only": ["طلا"]})[0], "only")

    def test_the_stop_reason_shows_at_most_three_words(self):
        got = f.check(NEWS, {"only": ["الف", "ب", "ج", "د", "ه"]})
        self.assertEqual(got, ("only", "الف، ب، ج"))
        self.assertEqual(f.check(NEWS, {"only": ["الف", "ب"]}), ("only", "الف، ب"))

    def test_the_stop_reason_of_the_short_filter_is_the_length(self):
        self.assertEqual(f.check("  ok  ", {"minlen": 20}), ("short", "2"))

    def test_the_ad_score_is_the_detail_of_an_ad(self):
        self.assertEqual(f.check(INVITE_AD, {"ad": "on"}), ("ad", str(f.ad_score(INVITE_AD))))

    def test_no_skip_words_no_skip(self):
        self.assertIsNone(f.check(NEWS, {"skip": []}))
        self.assertIsNone(f.check(NEWS, {"skip": None}))


class LinkOnlyEdgeTests(unittest.TestCase):
    def test_fewer_than_two_words_is_link_only(self):
        self.assertTrue(f.is_link_only("https://example.com/a"))
        self.assertTrue(f.is_link_only("  https://example.com/a  "))
        self.assertTrue(f.is_link_only("بخوانید https://example.com/a"))              # one word
        self.assertFalse(f.is_link_only("بخوانید اینجا https://example.com/a"))       # two words
        self.assertFalse(f.is_link_only("گزارش کامل امروز https://example.com/a"))

    def test_no_link_no_link_only(self):
        self.assertFalse(f.is_link_only("بخوانید"))
        self.assertFalse(f.is_link_only(""))
        self.assertFalse(f.is_link_only(None))


class ScriptCountEdgeTests(unittest.TestCase):
    def test_the_three_kinds_of_letters(self):
        self.assertEqual(f._script_counts("سلام"), (4, 0, 0))
        self.assertEqual(f._script_counts("abc"), (0, 3, 0))
        self.assertEqual(f._script_counts("Привет"), (0, 0, 6))
        self.assertEqual(f._script_counts("中文"), (0, 0, 2))
        self.assertEqual(f._script_counts("سلام abc Привет"), (4, 3, 6))

    def test_digits_signs_emoji_links_and_names_are_not_letters(self):
        self.assertEqual(f._script_counts(""), (0, 0, 0))
        self.assertEqual(f._script_counts(None), (0, 0, 0))
        self.assertEqual(f._script_counts("12 ۳۴ !? 😀 https://x.com/ab @name #tag t.me/xyz www.site.ir"), (0, 0, 0))

    def test_every_arabic_block_counts_as_persian(self):
        # first and last letters of the four blocks, one letter at a time
        for cp in (0x621, 0x6FF, 0x750, 0x77F, 0xFB50, 0xFDFB, 0xFE70, 0xFEFC):
            self.assertEqual(f._script_counts(chr(cp)), (1, 0, 0), hex(cp))

    def test_the_letters_right_after_the_blocks_do_not(self):
        self.assertEqual(f._script_counts("ހ"), (0, 0, 1))           # a Thaana letter, next to 0x77F

    def test_latin_ends_at_0x24f(self):
        self.assertEqual(f._script_counts("é"), (0, 1, 0))           # é
        self.assertEqual(f._script_counts("ɏ"), (0, 1, 0))
        self.assertEqual(f._script_counts("ɐ"), (0, 0, 1))


class LanguageEdgeTests(unittest.TestCase):
    def test_only_fa_and_en_are_judged(self):
        for lang in ("any", "", None, "de", "FA"):
            self.assertFalse(f.wrong_language(ENGLISH, lang), lang)
            self.assertFalse(f.wrong_language(NEWS, lang), lang)

    def test_eight_letters_are_judged_seven_are_not(self):
        self.assertTrue(f.wrong_language("abcdefgh", "fa"))
        self.assertFalse(f.wrong_language("abcdefg", "fa"))
        self.assertTrue(f.wrong_language("سلامسلام", "en"))
        self.assertFalse(f.wrong_language("سلامسلا", "en"))

    def test_exactly_half_is_still_the_wanted_language(self):
        half = "سلامسلام" + "abcdefgh"                                    # 8 and 8
        self.assertFalse(f.wrong_language(half, "fa"))
        self.assertFalse(f.wrong_language(half, "en"))
        self.assertTrue(f.wrong_language("سلامسلام" + "abcdefghi", "fa"))  # 8 of 17
        self.assertFalse(f.wrong_language("سلامسلام" + "abcdefghi", "en"))   # 9 of 17

    def test_other_scripts_are_not_the_wanted_language(self):
        cyrillic = "Привет мир как дела у вас сегодня"
        self.assertTrue(f.wrong_language(cyrillic, "fa"))
        self.assertTrue(f.wrong_language(cyrillic, "en"))
        self.assertTrue(f.wrong_language("今天天气很好我们去公园玩", "fa"))
        # ... and they count in the total: a few Persian letters among many Russian ones are not Persian
        self.assertTrue(f.wrong_language("سلام " + cyrillic, "fa"))


class AdScoreEdgeTests(unittest.TestCase):
    INVITE = "t.me/+AbCdEf123456"

    def test_an_invitation_link_alone_is_two_points(self):
        self.assertEqual(f.ad_score(self.INVITE), 2)
        self.assertEqual(f.ad_score("t.me/joinchat/AAAAAE1234"), 2)
        self.assertEqual(f.ad_score("telegram.me/+abc"), 2)

    def test_a_plain_link_or_a_channel_link_is_not_an_invitation(self):
        self.assertEqual(f.ad_score("t.me/somechannel/12"), 0)
        self.assertEqual(f.ad_score("https://example.com/a"), 0)

    def test_the_number_of_different_names(self):
        names = ["@user1", "@user2", "@user3", "@user4", "@user5"]
        self.assertEqual([f.ad_score(" ".join(names[:n])) for n in range(6)], [0, 0, 1, 2, 2, 2])
        self.assertEqual(f.ad_score("@user1 @USER1 @user1"), 0)           # one name, said three times

    def test_sales_words_count_one_each_up_to_three(self):
        self.assertEqual(f.ad_score("رایگان"), 1)
        self.assertEqual(f.ad_score("رایگان سفارش"), 2)
        self.assertEqual(f.ad_score("رایگان سفارش درآمد"), 3)
        self.assertEqual(f.ad_score("رایگان سفارش درآمد ثبت نام"), 3)
        self.assertEqual(f.ad_score("رایگان سفارش درآمد ثبت نام عضویت کد تخفیف"), 3)

    def test_a_heap_of_emoji_is_one_point_from_twelve(self):
        self.assertEqual(f.ad_score("😀" * 11), 0)
        self.assertEqual(f.ad_score("😀" * 12), 1)
        self.assertEqual(f.ad_score("😀" * 40), 1)

    def test_spaced_out_letters_are_one_point_from_five(self):
        self.assertEqual(f.ad_score("ع ض و ش"), 0)
        self.assertEqual(f.ad_score("ع ض و ش و"), 1)
        self.assertEqual(f.ad_score("ع ض و ش و ی"), 1)

    def test_the_points_add_up(self):
        text = f"{self.INVITE} @user1 @user2 @user3 رایگان سفارش " + "😀" * 12 + " ع ض و ش و"
        self.assertEqual(f.ad_score(text), 2 + 2 + 2 + 1 + 1)

    def test_nothing_to_score(self):
        for text in ("", "   ", "\n \n", None):
            self.assertEqual(f.ad_score(text), 0, repr(text))

    def test_the_levels_need_these_scores(self):
        two = self.INVITE                                    # 2 points
        three = self.INVITE + " رایگان"                      # 3 points
        self.assertEqual((f.ad_score(two), f.ad_score(three)), (2, 3))
        self.assertTrue(f.looks_like_ad(two, "strict"))
        self.assertFalse(f.looks_like_ad(two, "on"))
        self.assertTrue(f.looks_like_ad(three, "on"))
        self.assertTrue(f.looks_like_ad(three, "strict"))
        self.assertFalse(f.looks_like_ad("رایگان", "strict"))                # 1 point
        for level in ("off", "zzz", "", None):
            self.assertFalse(f.looks_like_ad(three, level), level)


if __name__ == "__main__":
    unittest.main()
