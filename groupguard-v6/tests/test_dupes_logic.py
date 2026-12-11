"""Tests for the pure part of the smart duplicate check (dupes.py): which words of a text count, how
files are recognised, and when a post is a repeat of something a destination already holds.
No Telegram, no network.

Run from the project folder:   python -m unittest discover -s tests -v
"""
import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import dupes  # noqa: E402
from dupes import Memory, make_post  # noqa: E402

HOUR = 3600.0
DAY = 86400.0
DST = -1001
DST2 = -1002
NOW = 1_800_000_000.0

NEWS = "دلار امروز در بازار آزاد تهران با افزایش قیمت همراه شد و به مرز ۶۰ هزار تومان رسید"


# --- stand-ins for what Telethon gives (only the class names and the fields matter) -------------------
class PhotoStrippedSize:
    def __init__(self, data):
        self.bytes = data


class DocumentAttributeAudio:
    def __init__(self, duration=0, title=None, performer=None, voice=False):
        self.duration, self.title, self.performer, self.voice = duration, title, performer, voice


class DocumentAttributeFilename:
    def __init__(self, file_name):
        self.file_name = file_name


class DocumentAttributeVideo:
    def __init__(self, duration=0, round_message=False):
        self.duration, self.round_message = duration, round_message


class DocumentAttributeSticker:
    pass


class Photo:
    def __init__(self, id, sizes=None):
        self.id, self.sizes = id, sizes or []


class Document:
    def __init__(self, id, size=None, mime_type="", attributes=None):
        self.id, self.size, self.mime_type, self.attributes = id, size, mime_type, attributes or []


def msg(text="", photo=None, document=None, grouped=None):
    return SimpleNamespace(message=text, photo=photo, document=document, grouped_id=grouped)


def post_of(text="", photo=None, document=None):
    m = msg(text, photo, document)
    return make_post([text], [m])


class TextWordsTests(unittest.TestCase):
    def test_links_mentions_hashtags_emoji_and_punctuation_are_ignored(self):
        a = dupes.text_words("🔥 خبر فوری!!! دلار بالا رفت https://t.me/news_ch/123 @news_ch #خبر_فوری")
        self.assertEqual(a, ["خبر", "فوری", "دلار", "بالا", "رفت"])

    def test_case_spacing_and_letter_variants(self):
        self.assertEqual(dupes.text_words("Big   SALE today"), dupes.text_words("big sale TODAY"))
        self.assertEqual(dupes.text_words("كتاب يك"), dupes.text_words("کتاب یک"))
        self.assertEqual(dupes.text_words("می‌خواهم"), dupes.text_words("میخواهم"))

    def test_numbers_are_kept_in_any_script(self):
        self.assertEqual(dupes.text_words("قیمت ۵۰۰۰۰"), ["قیمت", "50000"])
        self.assertNotEqual(dupes.text_words("dollar 50000"), dupes.text_words("dollar 51000"))

    def test_nothing_left(self):
        self.assertEqual(dupes.text_words("🔥🔥 !!! @a #b http://x.y"), [])
        self.assertIsNone(dupes.text_key([]))

    def test_key_changes_with_the_words(self):
        self.assertEqual(dupes.text_key(["a", "b"]), dupes.text_key(["a", "b"]))
        self.assertNotEqual(dupes.text_key(["a", "b"]), dupes.text_key(["b", "a"]))


class SimilarityTests(unittest.TestCase):
    def test_short_texts_have_no_pieces(self):
        self.assertIsNone(dupes.shingles(["one", "two", "three"]))

    def test_the_same_text_is_one(self):
        w = dupes.text_words(NEWS)
        self.assertEqual(dupes.similarity(dupes.shingles(w), dupes.shingles(list(w))), 1.0)

    def test_a_word_changed_is_still_similar(self):
        a = dupes.shingles(dupes.text_words(NEWS))
        b = dupes.shingles(dupes.text_words(NEWS.replace("افزایش", "رشد")))
        s = dupes.similarity(a, b)
        self.assertGreater(s, 0.5)
        self.assertLess(s, 1.0)

    def test_other_texts_are_not_similar(self):
        a = dupes.shingles(dupes.text_words(NEWS))
        b = dupes.shingles(dupes.text_words("تیم ملی فوتبال ایران در بازی دوستانه شب گذشته موفق شد حریف خود را شکست دهد"))
        self.assertLess(dupes.similarity(a, b), 0.1)

    def test_nothing_to_compare(self):
        self.assertEqual(dupes.similarity(None, frozenset({1})), 0.0)
        self.assertEqual(dupes.similarity(frozenset(), frozenset({1})), 0.0)


class FileKeysTests(unittest.TestCase):
    def test_a_photo_has_its_id(self):
        self.assertEqual(dupes.file_keys(Photo(7), "photo"), frozenset({"photo:7"}))

    def test_the_same_photo_uploaded_again_has_the_same_preview(self):
        a = dupes.file_keys(Photo(7, [PhotoStrippedSize(b"abc123")]), "photo")
        b = dupes.file_keys(Photo(8, [PhotoStrippedSize(b"abc123")]), "photo")
        c = dupes.file_keys(Photo(9, [PhotoStrippedSize(b"zzz999")]), "photo")
        self.assertTrue(a & b)
        self.assertFalse(a & c)

    def test_a_document_uploaded_again_has_the_same_size_and_name(self):
        a = dupes.file_keys(Document(1, 5000, "application/pdf", [DocumentAttributeFilename("Report.PDF")]), "document")
        b = dupes.file_keys(Document(2, 5000, "application/pdf", [DocumentAttributeFilename("report.pdf")]), "document")
        c = dupes.file_keys(Document(3, 5001, "application/pdf", [DocumentAttributeFilename("report.pdf")]), "document")
        self.assertTrue(a & b)
        self.assertFalse(a & c)

    def test_a_document_with_only_a_size_has_just_its_id(self):
        keys = dupes.file_keys(Document(1, 5000, "application/zip"), "document")
        self.assertEqual(keys, frozenset({"document:1"}))

    def test_a_song_is_recognised_by_performer_title_and_length(self):
        a = dupes.file_keys(Document(1, 3_000_000, "audio/mpeg", [DocumentAttributeAudio(200, "Gole Yakh", "Ali")]),
                            "document")
        b = dupes.file_keys(Document(2, 3_100_000, "audio/mpeg", [DocumentAttributeAudio(200, "gole  yakh", "ali")]),
                            "document")
        c = dupes.file_keys(Document(3, 3_100_000, "audio/mpeg", [DocumentAttributeAudio(260, "Gole Yakh", "Ali")]),
                            "document")
        self.assertTrue(a & b)
        self.assertFalse(a & c)                      # the same title but another length: another version

    def test_stickers_voice_messages_and_round_videos_have_no_keys(self):
        self.assertEqual(dupes.file_keys(Document(1, 1, "image/webp", [DocumentAttributeSticker()]), "document"),
                         frozenset())
        self.assertEqual(dupes.file_keys(Document(2, 1, "audio/ogg", [DocumentAttributeAudio(5, voice=True)]),
                                         "document"), frozenset())
        self.assertEqual(dupes.file_keys(Document(3, 1, "video/mp4", [DocumentAttributeVideo(5, round_message=True)]),
                                         "document"), frozenset())

    def test_media_items_and_posts(self):
        items = dupes.media_items([msg("a", photo=Photo(1)), msg("", document=Document(2)), msg("only text")])
        self.assertEqual(len(items), 2)
        self.assertIn("photo:1", items[0])
        self.assertIn("document:2", items[1])

    def test_group_posts_joins_an_album(self):
        a, b, c, d = msg("1", grouped=5), msg("", grouped=5), msg("3"), msg("4", grouped=6)
        posts = dupes.group_posts([a, b, c, d])
        self.assertEqual([len(p) for p in posts], [2, 1, 1])
        self.assertEqual(dupes.group_posts([]), [])


class MakePostTests(unittest.TestCase):
    def test_a_poll_is_empty(self):
        self.assertTrue(make_post([""], [msg("")]).empty)

    def test_a_text_post(self):
        p = post_of(NEWS)
        self.assertFalse(p.empty)
        self.assertGreaterEqual(p.words, dupes.LONG_WORDS)
        self.assertIsNotNone(p.shingles)
        self.assertEqual(p.items, ())

    def test_a_sticker_post_has_an_item_without_keys(self):
        p = post_of("", document=Document(1, 1, "image/webp", [DocumentAttributeSticker()]))
        self.assertTrue(p.empty)
        self.assertEqual(p.items, (frozenset(),))

    def test_album_captions_are_joined(self):
        m1, m2 = msg("", photo=Photo(1), grouped=1), msg("caption here", photo=Photo(2), grouped=1)
        p = make_post(["", "caption here"], [m1, m2])
        self.assertEqual(p.words, 2)
        self.assertEqual(len(p.items), 2)


class SkipTests(unittest.TestCase):
    def test_a_phrase_is_found_as_whole_words(self):
        self.assertEqual(dupes.skip_hit(["ثبت نام کنید! تبلیغ ویژه"], ["تبلیغ"]), "تبلیغ")
        self.assertIsNone(dupes.skip_hit(["تبلیغات زیاد شد"], ["تبلیغ"]))            # another word

    def test_several_words_in_a_row(self):
        self.assertEqual(dupes.skip_hit(["لطفاً به کانال ما بپیوندید"], ["به کانال ما"]), "به کانال ما")
        self.assertIsNone(dupes.skip_hit(["به ما کانال"], ["به کانال ما"]))

    def test_a_link_or_a_mention(self):
        self.assertEqual(dupes.skip_hit(["join https://t.me/spamchan now"], ["t.me/spamchan"]), "t.me/spamchan")
        self.assertEqual(dupes.skip_hit(["by @SpamChan"], ["@spamchan"]), "@spamchan")

    def test_nothing_to_look_at(self):
        self.assertIsNone(dupes.skip_hit([], ["a b"]))
        self.assertIsNone(dupes.skip_hit(["text"], []))
        self.assertIsNone(dupes.skip_hit(["", ""], ["x y"]))


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.mem = Memory()

    def check(self, post, dst=DST, now=NOW, text=24 * HOUR, files=90 * DAY, near=0.85, fp=None):
        return self.mem.verdict(dst, post, now, text, files, near, fp)

    def put(self, post, dst=DST, t=NOW, fp=None):
        self.mem.remember(dst, post, t, fp)

    # ---- the old rule
    def test_the_same_fingerprint(self):
        p = post_of("hello")
        self.assertIsNone(self.check(p, fp="abc"))
        self.put(p, fp="abc")
        self.assertEqual(self.check(p, fp="abc"), "same")
        self.assertEqual(self.check(p, now=NOW + 25 * HOUR, fp="abc"), None)

    # ---- the text
    def test_a_long_text_in_other_clothes_is_a_repeat(self):
        self.put(post_of("🔥 " + NEWS + " @channel_a #خبر"))
        again = post_of(NEWS + "\n\n📢 https://t.me/channel_b @channel_b")
        self.assertEqual(self.check(again, now=NOW + HOUR), "text")

    def test_a_long_text_is_a_repeat_even_with_another_picture(self):
        self.put(post_of(NEWS, photo=Photo(1)))
        self.assertEqual(self.check(post_of(NEWS, photo=Photo(2)), now=NOW + 60), "text")

    def test_a_short_text_with_another_picture_is_not(self):
        self.put(post_of("صبح بخیر", photo=Photo(1)))
        self.assertIsNone(self.check(post_of("صبح بخیر", photo=Photo(2)), now=NOW + 60))

    def test_a_short_text_alone_is_a_repeat_of_a_short_text_alone(self):
        self.put(post_of("صبح بخیر"))
        self.assertEqual(self.check(post_of("صبح  بخیر!"), now=NOW + 60), "text")

    def test_a_short_text_alone_is_not_a_repeat_of_a_picture_post(self):
        self.put(post_of("صبح بخیر", photo=Photo(1)))
        self.assertIsNone(self.check(post_of("صبح بخیر"), now=NOW + 60))

    def test_a_short_caption_on_a_picture_is_not_a_repeat_of_the_same_words_alone(self):
        self.put(post_of("صبح بخیر"))
        self.assertIsNone(self.check(post_of("صبح بخیر", photo=Photo(1)), now=NOW + 60))

    def test_the_text_window(self):
        self.put(post_of(NEWS))
        self.assertEqual(self.check(post_of(NEWS), now=NOW + 23 * HOUR), "text")
        self.assertIsNone(self.check(post_of(NEWS), now=NOW + 25 * HOUR))
        self.assertIsNone(self.check(post_of(NEWS), now=NOW + 3 * HOUR, text=2 * HOUR))

    def test_other_numbers_are_other_news(self):
        self.put(post_of(NEWS))
        self.assertIsNone(self.check(post_of(NEWS.replace("۶۰", "۷۰")), now=NOW + 60, near=0))

    # ---- the rough comparison
    def test_a_few_changed_words_are_similar(self):
        longer = NEWS + " به گزارش خبرگزاری‌ها این روند ادامه خواهد داشت"
        self.put(post_of(longer))
        edited = longer.replace("افزایش", "رشد")
        self.assertEqual(self.check(post_of(edited), now=NOW + 60), "similar")
        self.assertIsNone(self.check(post_of(edited), now=NOW + 60, near=0))        # switched off
        self.assertIsNone(self.check(post_of(edited), now=NOW + 60, near=0.99))     # a stricter limit

    def test_a_price_list_with_other_numbers_is_not_similar(self):
        base = ("قیمت امروز بازار طلا و سکه در تهران بر اساس گزارش اتحادیه طلا و جواهر هر گرم طلای ۱۸ عیار "
                "به قیمت ۴۰۰۰۰۰۰ تومان معامله شد و سکه امامی هم با افزایش جزئی همراه بود")
        self.put(post_of(base))
        self.assertEqual(self.check(post_of(base.replace("جزئی", "ناچیز")), now=NOW + 60), "similar")
        self.assertIsNone(self.check(post_of(base.replace("۴۰۰۰۰۰۰", "۴۱۰۰۰۰۰")), now=NOW + 60))

    def test_another_story_is_not_similar(self):
        self.put(post_of(NEWS))
        other = "تیم ملی فوتبال ایران در بازی دوستانه شب گذشته موفق شد حریف خود را با دو گل شکست دهد"
        self.assertIsNone(self.check(post_of(other), now=NOW + 60))

    # ---- the files
    def test_the_same_picture_is_a_repeat_for_a_long_time(self):
        self.put(post_of("", photo=Photo(5)))
        self.assertEqual(self.check(post_of("", photo=Photo(5)), now=NOW + 60 * DAY), "file")
        self.assertIsNone(self.check(post_of("", photo=Photo(5)), now=NOW + 91 * DAY))
        self.assertIsNone(self.check(post_of("", photo=Photo(6)), now=NOW + 60))

    def test_the_same_picture_uploaded_again(self):
        self.put(post_of("", photo=Photo(5, [PhotoStrippedSize(b"same-preview")])))
        self.assertEqual(self.check(post_of("", photo=Photo(99, [PhotoStrippedSize(b"same-preview")])), now=NOW + 60),
                         "file")

    def test_a_picture_with_a_short_other_caption_is_a_repeat(self):
        self.put(post_of("سلام", photo=Photo(5)))
        self.assertEqual(self.check(post_of("عکس امروز", photo=Photo(5)), now=NOW + 60), "file")

    def test_the_same_picture_with_a_clearly_different_long_caption_is_new(self):
        self.put(post_of(NEWS, photo=Photo(5)))
        other = "تیم ملی فوتبال ایران در بازی دوستانه شب گذشته موفق شد حریف خود را با دو گل شکست دهد"
        self.assertIsNone(self.check(post_of(other, photo=Photo(5)), now=NOW + 60))

    def test_the_same_picture_with_a_similar_long_caption_is_a_repeat(self):
        self.put(post_of(NEWS, photo=Photo(5)))
        self.assertEqual(self.check(post_of(NEWS + " ادامه دارد", photo=Photo(5)), now=NOW + 60), "file")

    def test_the_same_picture_when_the_earlier_caption_was_short_is_a_repeat(self):
        self.put(post_of("کوتاه", photo=Photo(5)))
        self.assertEqual(self.check(post_of(NEWS, photo=Photo(5)), now=NOW + 60), "file")

    def test_an_album_is_a_repeat_only_if_every_file_is_known(self):
        self.put(post_of("", photo=Photo(1)))
        self.put(post_of("", photo=Photo(2)))
        album = make_post(["", ""], [msg("", photo=Photo(1), grouped=1), msg("", photo=Photo(2), grouped=1)])
        self.assertEqual(self.check(album, now=NOW + 60), "file")
        mixed = make_post(["", ""], [msg("", photo=Photo(1), grouped=1), msg("", photo=Photo(3), grouped=1)])
        self.assertIsNone(self.check(mixed, now=NOW + 60))

    def test_a_song_uploaded_again(self):
        a = Document(1, 3_000_000, "audio/mpeg", [DocumentAttributeAudio(200, "Gole Yakh", "Ali")])
        b = Document(2, 3_300_000, "audio/mpeg", [DocumentAttributeAudio(200, "Gole Yakh", "Ali")])
        self.put(post_of("", document=a))
        self.assertEqual(self.check(post_of("new song", document=b), now=NOW + 5 * DAY), "file")

    def test_stickers_are_never_a_file_repeat(self):
        st = Document(1, 1, "image/webp", [DocumentAttributeSticker()])
        self.put(post_of("", document=st))
        self.assertIsNone(self.check(post_of("", document=st), now=NOW + 60))

    def test_nothing_is_compared_for_an_empty_post(self):
        self.put(post_of(""))
        self.assertIsNone(self.check(post_of("")))
        self.assertEqual(self.mem.times, {})

    # ---- destinations are separate
    def test_each_destination_has_its_own_memory(self):
        self.put(post_of(NEWS), dst=DST)
        self.assertEqual(self.check(post_of(NEWS), dst=DST, now=NOW + 60), "text")
        self.assertIsNone(self.check(post_of(NEWS), dst=DST2, now=NOW + 60))

    # ---- keeping the memory small
    def test_prune_forgets_by_window_and_keeps_the_shared_dictionary(self):
        shared = {}
        mem = Memory(shared)
        mem.remember(DST, post_of(NEWS), NOW)
        mem.remember(DST, post_of("", photo=Photo(1)), NOW)
        self.assertTrue(shared)
        mem.prune(NOW + 2 * DAY, 24 * HOUR, 90 * DAY)
        keys = {k[1][:2] for k in shared}
        self.assertEqual(keys, {"m:", "p:"})                  # the file keys live for 90 days
        mem.prune(NOW + 100 * DAY, 24 * HOUR, 90 * DAY)
        self.assertEqual(shared, {})
        self.assertEqual(mem.records, {})
        self.assertIs(mem.times, shared)

    def test_old_records_do_not_count_for_the_rough_comparison(self):
        longer = NEWS + " به گزارش خبرگزاری‌ها این روند ادامه خواهد داشت"
        self.put(post_of(longer), t=NOW)
        edited = post_of(longer.replace("افزایش", "رشد"))
        self.assertEqual(self.check(edited, now=NOW + HOUR), "similar")
        self.assertIsNone(self.check(edited, now=NOW + 30 * HOUR))

    def test_forget_a_destination(self):
        self.put(post_of(NEWS), dst=DST)
        self.put(post_of(NEWS), dst=DST2)
        self.mem.forget(DST)
        self.assertIsNone(self.check(post_of(NEWS), dst=DST, now=NOW + 60))
        self.assertEqual(self.check(post_of(NEWS), dst=DST2, now=NOW + 60), "text")

    def test_the_memory_has_a_size_limit(self):
        old = dupes.MAX_KEYS
        dupes.MAX_KEYS = 100
        try:
            mem = Memory()
            for i in range(400):
                mem.remember(DST, post_of("", photo=Photo(i)), NOW + i)
            self.assertLessEqual(len(mem.times), 130 + 10)
            self.assertIn((DST, "m:photo:399"), mem.times)       # the newest survive
        finally:
            dupes.MAX_KEYS = old

    def test_reasons_have_a_text(self):
        for why in ("same", "file", "text", "similar", "origin"):
            self.assertIn(why, dupes.REASONS)


# ============================================================================= version 6: origin + young posts
class FwdHeader:
    def __init__(self, channel, post):
        self.from_id = SimpleNamespace(channel_id=channel)
        self.channel_post = post


def forwarded(text, channel, post, photo=None):
    m = SimpleNamespace(message=text, photo=photo, document=None, grouped_id=None, fwd_from=FwdHeader(channel, post))
    return make_post([text], [m])


class OriginTests(unittest.TestCase):
    def setUp(self):
        self.mem = Memory()

    def verdict(self, post, now=NOW + 60, **kw):
        return self.mem.verdict(DST, post, now, 24 * HOUR, 90 * DAY, **kw)

    def test_the_key_of_a_forward(self):
        m = SimpleNamespace(fwd_from=FwdHeader(55, 7))
        self.assertEqual(dupes.origin_key(m), "o:55:7")

    def test_no_key_without_a_channel_post(self):
        self.assertIsNone(dupes.origin_key(SimpleNamespace(fwd_from=None)))
        self.assertIsNone(dupes.origin_key(SimpleNamespace()))
        self.assertIsNone(dupes.origin_key(SimpleNamespace(fwd_from=SimpleNamespace(from_id=None, channel_post=None))))
        self.assertIsNone(dupes.origin_key(SimpleNamespace(fwd_from=SimpleNamespace(
            from_id=SimpleNamespace(user_id=5), channel_post=None))))

    def test_the_post_carries_its_origin(self):
        self.assertEqual(forwarded("hello", 55, 7).origins, ("o:55:7",))
        self.assertEqual(post_of("hello").origins, ())

    def test_the_same_original_forwarded_twice_is_a_repeat(self):
        self.mem.remember(DST, forwarded("one text", 55, 7), NOW)
        again = forwarded("a completely different text now", 55, 7)       # another words, the same original
        self.assertEqual(self.verdict(again), "origin")

    def test_another_post_of_the_same_channel_is_not(self):
        self.mem.remember(DST, forwarded("one text", 55, 7), NOW)
        self.assertIsNone(self.verdict(forwarded("another thing entirely", 55, 8)))
        self.assertIsNone(self.verdict(forwarded("another thing entirely", 56, 7)))

    def test_it_is_remembered_as_long_as_a_file(self):
        self.mem.remember(DST, forwarded("one text", 55, 7), NOW)
        self.assertEqual(self.verdict(forwarded("x y", 55, 7), now=NOW + 30 * DAY), "origin")
        self.assertIsNone(self.verdict(forwarded("x y", 55, 7), now=NOW + 100 * DAY))

    def test_pruning_keeps_origins_for_the_file_window(self):
        self.mem.remember(DST, forwarded("one text", 55, 7), NOW)
        self.mem.prune(NOW + 2 * DAY, 24 * HOUR, 90 * DAY)
        self.assertIn((DST, "o:55:7"), self.mem.times)
        self.mem.prune(NOW + 100 * DAY, 24 * HOUR, 90 * DAY)
        self.assertNotIn((DST, "o:55:7"), self.mem.times)

    def test_a_forwarded_poll_without_words_is_still_recognised(self):
        poll = forwarded("", 55, 9)
        self.mem.remember(DST, poll, NOW)
        self.assertTrue(poll.empty)
        self.assertEqual(self.verdict(forwarded("", 55, 9)), "origin")

    def test_another_destination_does_not_know_it(self):
        self.mem.remember(DST, forwarded("one text", 55, 7), NOW)
        self.assertIsNone(self.mem.verdict(DST2, forwarded("x", 55, 7), NOW + 60, 24 * HOUR, 90 * DAY))


class YoungPostTests(unittest.TestCase):
    BASE = ("بانک مرکزی امروز بعدازظهر در تهران اعلام کرد که نرخ سود بانکی در ماه آینده بدون تغییر باقی می‌ماند "
            "و تصمیم جدیدی درباره سقف وام‌ها گرفته نشده است")
    # about three quarters of the pieces are shared (a word group re-typed, a clause shortened)
    RETYPED = BASE.replace("بدون تغییر باقی می‌ماند", "ثابت می‌ماند").replace("گرفته نشده است", "اتخاذ نشده")

    def setUp(self):
        self.mem = Memory()
        self.mem.remember(DST, post_of(self.BASE), NOW)

    def verdict(self, text, age, **kw):
        return self.mem.verdict(DST, post_of(text), NOW + age, 24 * HOUR, 90 * DAY, **kw)

    def sim(self):
        return dupes.similarity(post_of(self.BASE).shingles, post_of(self.RETYPED).shingles)

    def test_the_example_is_between_the_two_limits(self):
        self.assertTrue(0.70 <= self.sim() < 0.80, self.sim())

    def test_the_normal_limit_alone_does_not_catch_it(self):
        self.assertIsNone(self.verdict(self.RETYPED, 60, near=0.85))
        self.assertIsNone(self.verdict(self.RETYPED, 60, near=0.85, recent=False))

    def test_a_young_post_is_compared_more_loosely(self):
        self.assertEqual(self.verdict(self.RETYPED, 60, near=0.85, recent=True), "similar")

    def test_an_older_post_is_not(self):
        self.assertIsNone(self.verdict(self.RETYPED, 20 * 60, near=0.85, recent=True))

    def test_other_numbers_are_still_other_news(self):
        self.assertIsNone(self.verdict(self.RETYPED.replace("ماه آینده", "۳ ماه آینده"), 60, near=0.85, recent=True))

    def test_the_loose_limit_follows_the_owners_percent(self):
        self.assertAlmostEqual(dupes.near_for(0.85, 60), 0.70)
        self.assertAlmostEqual(dupes.near_for(0.90, 60), 0.75)
        self.assertEqual(dupes.near_for(0.95, 60), 0.95)             # a very strict owner is taken at his word
        self.assertEqual(dupes.near_for(0.99, 60), 0.99)
        self.assertAlmostEqual(dupes.near_for(0.70, 60), 0.65)       # never below the floor
        self.assertAlmostEqual(dupes.near_for(0.60, 60), 0.60)       # the owner's own limit is lower already
        self.assertEqual(dupes.near_for(0.85, 3600), 0.85)
        self.assertEqual(dupes.near_for(0, 60), 0)                    # switched off stays off

    def test_best_similar_for_check(self):
        got = self.mem.best_similar(DST, post_of(self.RETYPED), NOW + 120, 24 * HOUR)
        self.assertIsNotNone(got)
        self.assertAlmostEqual(got[0], self.sim(), places=6)
        self.assertEqual(got[1], 120)
        self.assertIsNone(self.mem.best_similar(DST, post_of("short"), NOW + 120, 24 * HOUR))
        self.assertIsNone(self.mem.best_similar(DST, post_of(self.RETYPED), NOW + 30 * HOUR, 24 * HOUR))


class SameStoryTests(unittest.TestCase):
    def test_same_fingerprint(self):
        self.assertEqual(dupes.same_story(post_of("a"), post_of("b"), fp_a="x", fp_b="x"), "same")

    def test_same_original(self):
        self.assertEqual(dupes.same_story(forwarded("one", 5, 1), forwarded("two", 5, 1)), "origin")

    def test_same_words(self):
        self.assertEqual(dupes.same_story(post_of(NEWS), post_of("🔥 " + NEWS + " @x")), "text")

    def test_same_file(self):
        a = post_of("short a", photo=Photo(1))
        b = post_of("short b", photo=Photo(1))
        self.assertEqual(dupes.same_story(a, b), "file")

    def test_the_same_file_with_clearly_other_long_captions_is_another_story(self):
        a = post_of(NEWS, photo=Photo(1))
        b = post_of("تیم ملی فوتبال ایران در بازی دوستانه شب گذشته موفق شد حریف خود را با دو گل شکست دهد", photo=Photo(1))
        self.assertIsNone(dupes.same_story(a, b))

    def test_young_similarity(self):
        t = YoungPostTests
        self.assertEqual(dupes.same_story(post_of(t.BASE), post_of(t.RETYPED)), "similar")
        self.assertIsNone(dupes.same_story(post_of(t.BASE), post_of(t.RETYPED), near=0.95))
        self.assertIsNone(dupes.same_story(post_of(t.BASE), post_of(t.RETYPED), near=0))

    def test_other_news(self):
        self.assertIsNone(dupes.same_story(post_of(NEWS), post_of(
            "تیم ملی فوتبال ایران در بازی دوستانه شب گذشته موفق شد حریف خود را با دو گل شکست دهد")))

    def test_empty_posts_are_never_the_same(self):
        self.assertIsNone(dupes.same_story(post_of(""), post_of("")))

    def test_short_texts_alone(self):
        self.assertEqual(dupes.same_story(post_of("صبح بخیر"), post_of("صبح بخیر!")), "text")
        self.assertIsNone(dupes.same_story(post_of("صبح بخیر", photo=Photo(1)), post_of("صبح بخیر", photo=Photo(2))))


# ============================================================================ exact edges (found by mutation testing)
class OriginKeyEdgeTests(unittest.TestCase):
    def test_both_the_channel_and_the_post_number_are_needed(self):
        self.assertEqual(dupes.origin_key(SimpleNamespace(fwd_from=FwdHeader(55, 7))), "o:55:7")
        self.assertIsNone(dupes.origin_key(SimpleNamespace(fwd_from=FwdHeader(55, None))))     # a channel, no post
        self.assertIsNone(dupes.origin_key(SimpleNamespace(fwd_from=FwdHeader(None, 7))))       # a post, no channel
        self.assertIsNone(dupes.origin_key(SimpleNamespace(fwd_from=FwdHeader(0, 7))))
        self.assertIsNone(dupes.origin_key(SimpleNamespace(fwd_from=FwdHeader(55, 0))))


class RememberEdgeTests(unittest.TestCase):
    EIGHT = "یک دو سه چهار پنج شش هفت هشت"           # exactly LONG_WORDS words
    SEVEN = "یک دو سه چهار پنج شش هفت"               # one less

    def setUp(self):
        self.mem = Memory()

    def kinds(self):
        return sorted(k[1][:2] for k in self.mem.times)

    def test_eight_words_make_a_long_text_seven_do_not(self):
        self.assertEqual(dupes.LONG_WORDS, 8)
        self.mem.remember(DST, post_of(self.EIGHT), NOW)
        self.assertEqual(self.kinds(), ["p:", "t:", "x:"])
        self.mem = Memory()
        self.mem.remember(DST, post_of(self.SEVEN), NOW)
        self.assertEqual(self.kinds(), ["x:"])                          # short: only the «words alone» key

    def test_a_long_text_is_a_repeat_even_on_another_picture_from_exactly_eight_words(self):
        self.mem.remember(DST, post_of(self.EIGHT, photo=Photo(1)), NOW)
        self.assertEqual(self.mem.verdict(DST, post_of(self.EIGHT, photo=Photo(2)), NOW + 60, DAY, 90 * DAY), "text")

    def test_seven_words_on_another_picture_are_not(self):
        self.mem.remember(DST, post_of(self.SEVEN, photo=Photo(1)), NOW)
        self.assertIsNone(self.mem.verdict(DST, post_of(self.SEVEN, photo=Photo(2)), NOW + 60, DAY, 90 * DAY))

    def test_a_post_without_words_remembers_no_words(self):
        self.mem.remember(DST, post_of("", photo=Photo(1)), NOW)
        self.assertEqual(self.kinds(), ["m:", "p:"])                    # no «t:» and no «x:» keys

    def test_an_empty_post_with_a_fingerprint_remembers_only_the_fingerprint(self):
        self.mem.remember(DST, post_of(""), NOW, fp="abc")
        self.assertEqual(self.mem.times, {(DST, "abc"): NOW})
        self.assertEqual(self.mem.records, {})

    def test_an_empty_post_without_one_remembers_only_its_origin(self):
        self.mem.remember(DST, forwarded("", 55, 7), NOW)
        self.assertEqual(self.mem.times, {(DST, "o:55:7"): NOW})
        self.assertEqual(self.mem.records, {})


class MemorySizeEdgeTests(unittest.TestCase):
    def setUp(self):
        self.old = dupes.MAX_KEYS
        dupes.MAX_KEYS = 10

    def tearDown(self):
        dupes.MAX_KEYS = self.old

    def fill(self, n):
        mem = Memory()
        for i in range(n):
            mem.times[(DST, f"k{i}")] = NOW + i
        return mem

    def test_the_memory_is_cut_only_above_a_fifth_over_the_limit(self):
        mem = self.fill(10)
        mem.remember(DST, post_of("", photo=Photo(1)), NOW + 100)        # adds two keys: 12 = 10 * 1.2
        self.assertEqual(len(mem.times), 12)
        self.assertIn((DST, "k0"), mem.times)                             # nothing was dropped yet
        mem.remember(DST, post_of("", photo=Photo(2)), NOW + 101)        # 14 > 12: cut back to the limit
        self.assertEqual(len(mem.times), 10)
        self.assertIn((DST, "m:photo:2"), mem.times)                      # the newest survive
        self.assertNotIn((DST, "k0"), mem.times)                          # the oldest do not

    def test_prune_cuts_to_the_limit_only_when_above_it(self):
        mem = self.fill(10)
        mem.prune(NOW + 20, DAY, 90 * DAY)
        self.assertEqual(len(mem.times), 10)
        mem.times[(DST, "k99")] = NOW + 50
        mem.prune(NOW + 60, DAY, 90 * DAY)
        self.assertEqual(len(mem.times), 10)
        self.assertNotIn((DST, "k0"), mem.times)
        self.assertIn((DST, "k99"), mem.times)


class VerdictEdgeTests(unittest.TestCase):
    BASE = YoungPostTests.BASE
    CLOSE = BASE.replace("بدون تغییر باقی می‌ماند", "ثابت می‌ماند")          # 0.84 like the base
    FAR = YoungPostTests.RETYPED                                            # 0.73 like the base

    def setUp(self):
        self.mem = Memory()
        self.mem.remember(DST, post_of(self.BASE), NOW)

    def verdict(self, text, age, window=HOUR, **kw):
        return self.mem.verdict(DST, post_of(text), NOW + age, window, 90 * DAY, **kw)

    def test_the_text_window_ends_exactly_at_its_length(self):
        self.assertEqual(self.verdict(self.CLOSE, HOUR - 1, near=0.8), "similar")
        self.assertIsNone(self.verdict(self.CLOSE, HOUR, near=0.8))
        self.assertIsNone(self.verdict(self.CLOSE, HOUR + 1, near=0.8))

    def test_exactly_the_wanted_share_is_enough(self):
        old = dupes.similarity
        dupes.similarity = lambda a, b: 0.85
        try:
            self.assertEqual(self.verdict(self.CLOSE, 60, near=0.85), "similar")
            self.assertIsNone(self.verdict(self.CLOSE, 60, near=0.8500001))
            # the loose limit of a young post is also reached exactly
            dupes.similarity = lambda a, b: 0.70
            self.assertEqual(self.verdict(self.CLOSE, 60, near=0.85, recent=True), "similar")
            self.assertIsNone(self.verdict(self.CLOSE, 60, near=0.85))
        finally:
            dupes.similarity = old

    def test_best_similar_ends_its_window_exactly_at_its_length(self):
        self.assertIsNotNone(self.mem.best_similar(DST, post_of(self.CLOSE), NOW + HOUR - 1, HOUR))
        self.assertIsNone(self.mem.best_similar(DST, post_of(self.CLOSE), NOW + HOUR, HOUR))

    def test_best_similar_is_the_most_alike_not_the_first_or_last(self):
        sim = lambda text: dupes.similarity(post_of(self.BASE).shingles, post_of(text).shingles)  # noqa: E731
        self.assertGreater(sim(self.CLOSE), sim(self.FAR))
        # the more alike one is the second one
        mem = Memory()
        mem.remember(DST, post_of(self.FAR), NOW)
        mem.remember(DST, post_of(self.CLOSE), NOW + 100)
        got = mem.best_similar(DST, post_of(self.BASE), NOW + 200, DAY)
        self.assertAlmostEqual(got[0], sim(self.CLOSE), places=6)
        self.assertEqual(got[1], 100)
        # the more alike one is the first one
        mem = Memory()
        mem.remember(DST, post_of(self.CLOSE), NOW)
        mem.remember(DST, post_of(self.FAR), NOW + 100)
        got = mem.best_similar(DST, post_of(self.BASE), NOW + 200, DAY)
        self.assertAlmostEqual(got[0], sim(self.CLOSE), places=6)
        self.assertEqual(got[1], 200)

    def test_best_similar_skips_posts_with_other_numbers(self):
        mem = Memory()
        mem.remember(DST, post_of(self.CLOSE.replace("ماه آینده", "۳ ماه آینده")), NOW)
        self.assertIsNone(mem.best_similar(DST, post_of(self.BASE), NOW + 60, DAY))


class NearForEdgeTests(unittest.TestCase):
    def test_a_post_is_young_until_exactly_fifteen_minutes(self):
        self.assertAlmostEqual(dupes.near_for(0.85, dupes.RECENT_SECONDS - 1), 0.70)
        self.assertEqual(dupes.near_for(0.85, dupes.RECENT_SECONDS), 0.85)
        self.assertEqual(dupes.near_for(0.85, dupes.RECENT_SECONDS + 1), 0.85)

    def test_the_owners_limit_is_loosened_up_to_ninety_percent_only(self):
        self.assertAlmostEqual(dupes.near_for(dupes.RECENT_UNTIL, 0), dupes.RECENT_UNTIL - dupes.RECENT_DROP)
        self.assertEqual(dupes.near_for(dupes.RECENT_UNTIL + 0.01, 0), dupes.RECENT_UNTIL + 0.01)


if __name__ == "__main__":
    unittest.main()
