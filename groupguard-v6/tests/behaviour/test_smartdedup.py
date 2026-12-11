"""Behaviour tests for the smarter forwarding: no repeated posts when several source channels feed one
destination, words that keep a post from being forwarded, and a gap between posts (fake Telethon, no
network).

Run:  python tests/behaviour/test_smartdedup.py
"""
import asyncio
import os
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fakes import BOT, DST, DST2, MEMBER, OWNER, SRC, AlbumEv, Base, Ev, Msg, errors, make_cfg, types  # noqa: E402

SRC2 = -1001000000101
NEWS = "دلار امروز در بازار آزاد تهران با افزایش قیمت همراه شد و به مرز ۶۰ هزار تومان رسید"
LONGER = NEWS + " به گزارش خبرگزاری‌ها این روند ادامه خواهد داشت"
OTHER = "تیم ملی فوتبال ایران در بازی دوستانه شب گذشته موفق شد حریف خود را با دو گل شکست دهد"


def photo(pid, preview=None, caption=""):
    sizes = [types.PhotoStrippedSize(preview)] if preview else []
    return types.MessageMediaPhoto(types.Photo(pid, sizes))


def song(did, title="Gole Yakh", performer="Ali", duration=200, size=3_000_000):
    attrs = [types.DocumentAttributeAudio(duration, title, performer)]
    return types.MessageMediaDocument(types.Document(did, size, "audio/mpeg", attrs))


class SmartBase(Base):
    """Two source channels, one destination."""

    async def one_destination(self):
        self.state.add_source(SRC, {"title": "Source", "username": "src", "hash": 1})
        self.state.add_source(SRC2, {"title": "Source 2", "username": "src2", "hash": 4})
        self.state.add_target(DST, {"title": "Dest", "username": "dst", "hash": 2})

    async def post(self, text="", chat=SRC, **kw):
        m = Msg(text, sender=None, chat=chat, **kw)
        await self.g.on_message(Ev(self.client, m, "channel"))
        await self.drain()
        return m

    async def album(self, parts, chat=SRC, grouped=77):
        msgs = [Msg(t, sender=None, chat=chat, grouped=grouped, media=media) for t, media in parts]
        await self.g.on_album(AlbumEv(self.client, msgs, "channel", chat))
        await self.drain()
        return msgs

    def posted(self):
        return [lst for _, lst, _ in self.client.forwarded]

    def texts_posted(self):
        return [[m.message for m in lst] for lst in self.posted()]

    def on_destination(self, text="", media=None, age=timedelta(minutes=5), cid=DST, **kw):
        """A post that is already in the destination channel (put there by somebody else)."""
        m = Msg(text, sender=None, chat=cid, media=media, date=datetime.now(timezone.utc) - age, **kw)
        self.client.add_msg(m)
        return m


class SeveralSourcesTests(SmartBase):
    async def test_the_same_news_from_two_sources_is_posted_once(self):
        await self.one_destination()
        await self.post("🔥 " + NEWS + " @source_one #خبر", chat=SRC)
        await self.post(NEWS + "\n\n📢 https://t.me/source_two @source_two", chat=SRC2)
        self.assertEqual(len(self.client.forwarded), 1)
        self.assertEqual(self.g._fwd_stats["dup"], 1)

    async def test_other_news_from_the_second_source_goes_through(self):
        await self.one_destination()
        await self.post(NEWS, chat=SRC)
        await self.post(OTHER, chat=SRC2)
        self.assertEqual(len(self.client.forwarded), 2)

    async def test_the_same_post_from_the_same_source_twice(self):
        await self.one_destination()
        await self.post(NEWS)
        await self.post(NEWS)
        self.assertEqual(len(self.client.forwarded), 1)

    async def test_a_few_words_changed_is_the_same_news(self):
        await self.one_destination()
        await self.post(LONGER, chat=SRC)
        await self.post(LONGER.replace("افزایش", "رشد"), chat=SRC2)
        self.assertEqual(len(self.client.forwarded), 1)

    async def test_other_numbers_are_other_news(self):
        await self.one_destination()
        base = ("قیمت امروز بازار طلا و سکه در تهران بر اساس گزارش اتحادیه طلا و جواهر هر گرم طلای ۱۸ عیار "
                "به قیمت ۴۰۰۰۰۰۰ تومان معامله شد و سکه امامی هم با افزایش جزئی همراه بود")
        await self.post(base, chat=SRC)
        await self.post(base.replace("۴۰۰۰۰۰۰", "۴۱۰۰۰۰۰"), chat=SRC2)
        self.assertEqual(len(self.client.forwarded), 2)

    async def test_the_same_picture_uploaded_again_by_another_source(self):
        await self.one_destination()
        await self.post("", chat=SRC, media=photo(1, b"preview-A"))
        await self.post("", chat=SRC2, media=photo(2, b"preview-A"))       # another id, the same picture
        await self.post("", chat=SRC2, media=photo(3, b"preview-B"))       # a really other picture
        self.assertEqual(len(self.client.forwarded), 2)

    async def test_the_same_song_uploaded_again(self):
        await self.one_destination()
        await self.post("new song", chat=SRC, media=song(1))
        await self.post("🎵 تازه", chat=SRC2, media=song(2, size=3_100_000))
        await self.post("remix", chat=SRC2, media=song(3, duration=260))   # the same title but another length
        self.assertEqual(len(self.client.forwarded), 2)

    async def test_the_same_picture_with_a_clearly_other_story_is_new(self):
        await self.one_destination()
        await self.post(NEWS, chat=SRC, media=photo(5))
        await self.post(OTHER, chat=SRC2, media=photo(5))
        self.assertEqual(len(self.client.forwarded), 2)

    async def test_a_short_caption_on_another_picture_is_new(self):
        await self.one_destination()
        await self.post("صبح بخیر", chat=SRC, media=photo(1))
        await self.post("صبح بخیر", chat=SRC2, media=photo(2))
        self.assertEqual(len(self.client.forwarded), 2)

    async def test_an_album_posted_by_two_sources_goes_once(self):
        await self.one_destination()
        parts = [("", photo(11)), ("caption", photo(12))]
        await self.album(parts, chat=SRC, grouped=1)
        await self.album(parts, chat=SRC2, grouped=2)
        self.assertEqual(len(self.client.forwarded), 1)

    async def test_an_album_with_one_new_picture_goes_through(self):
        await self.one_destination()
        await self.album([("", photo(11)), ("", photo(12))], chat=SRC, grouped=1)
        await self.album([("", photo(11)), ("", photo(13))], chat=SRC2, grouped=2)
        self.assertEqual(len(self.client.forwarded), 2)

    async def test_a_poll_is_never_blocked(self):
        await self.one_destination()
        await self.post("", media=types.MessageMediaPoll())
        await self.post("", media=types.MessageMediaPoll())
        self.assertEqual(len(self.client.forwarded), 2)

    async def test_a_repeat_is_skipped_per_destination_only(self):
        await self.one_destination()
        self.state.add_target(DST2, {"title": "Dest2", "username": "dst2", "hash": 3})
        self.on_destination(NEWS, cid=DST)                     # only DST already holds it
        await self.post(NEWS)
        self.assertEqual([p for p, _, _ in self.client.forwarded], [("peer", DST2)])

    async def test_a_robot_post_is_compared_too(self):
        await self.one_destination()
        self.state.add_bot(BOT, "@pub")
        await self.post(NEWS)
        m, _ = await self.private_msg(NEWS + " @pub", sender=BOT)
        await self.drain()
        self.assertEqual(len(self.client.forwarded), 1)

    async def test_a_failed_post_is_not_remembered(self):
        await self.one_destination()
        self.client.fail_forward = errors.ChatAdminRequiredError()
        await self.post(NEWS)
        self.client.fail_forward = None
        await self.post(NEWS, chat=SRC2)
        self.assertEqual(len(self.client.forwarded), 1)

    async def test_a_post_with_nothing_left_after_the_strip_rules_is_not_remembered(self):
        await self.one_destination()
        await self.private_msg("/mode copy")
        await self.private_msg("/addstrip advert")
        await self.post("big advert for our shop today")             # every line is dropped: nothing is sent
        self.assertEqual([s for s in self.client.sent if isinstance(s.chat, tuple)], [])
        await self.private_msg("/rmstrip advert")
        await self.post("big advert for our shop today", chat=SRC2)  # the same post, without the rule
        self.assertEqual(len([s for s in self.client.sent if isinstance(s.chat, tuple)]), 1)


class OffAndSettingsTests(SmartBase):
    async def test_dedup_off_turns_all_of_it_off(self):
        await self.one_destination()
        await self.private_msg("/dedup off")
        await self.post(NEWS, chat=SRC)
        await self.post(NEWS, chat=SRC2)
        await self.post("", chat=SRC, media=photo(1))
        await self.post("", chat=SRC, media=photo(1))
        self.assertEqual(len(self.client.forwarded), 4)

    async def test_similar_can_be_switched_off(self):
        await self.one_destination()
        await self.private_msg("/dedup similar off")
        await self.post(LONGER, chat=SRC)
        await self.post(LONGER.replace("افزایش", "رشد"), chat=SRC2)
        self.assertEqual(len(self.client.forwarded), 2)

    async def test_similar_can_be_made_stricter(self):
        await self.one_destination()
        await self.private_msg("/dedup similar 99")
        await self.post(LONGER, chat=SRC)
        await self.post(LONGER.replace("افزایش", "رشد"), chat=SRC2)
        self.assertEqual(len(self.client.forwarded), 2)

    async def test_the_picture_window_is_separate_from_the_text_window(self):
        await self.one_destination()
        await self.private_msg("/dedup 1")
        await self.post(NEWS)
        await self.post("", media=photo(9))
        for key in list(self.g._recent):                        # two hours later
            self.g._recent[key] -= 2 * 3600
        await self.post(NEWS)                                   # the text may come again ...
        await self.post("", media=photo(9))                     # ... the picture may not (90 days)
        self.assertEqual(len(self.client.forwarded), 3)

    async def test_the_picture_window_can_be_changed(self):
        await self.one_destination()
        _, ev = await self.private_msg("/dedup files 3")
        self.assertEqual(self.state.settings["dedup_file_days"], 3)
        self.assertIn("3", ev.replies[0])
        await self.post("", media=photo(9))
        for key in list(self.g._recent):
            self.g._recent[key] -= 4 * 86400
        await self.post("", media=photo(9))
        self.assertEqual(len(self.client.forwarded), 2)

    async def test_the_commands_and_their_mistakes(self):
        _, ev = await self.private_msg("/dedup")
        self.assertIn("24 ساعت", ev.replies[0])
        self.assertIn("/dedup files", ev.replies[0])
        _, ev = await self.private_msg("/dedup similar 85")
        self.assertEqual(self.state.settings["dedup_similar"], 85)
        _, ev = await self.private_msg("/dedup similar 10")
        self.assertIn("بین 50 و 100", ev.replies[0])
        self.assertEqual(self.state.settings["dedup_similar"], 85)
        _, ev = await self.private_msg("/dedup similar off")
        self.assertEqual(self.state.settings["dedup_similar"], 0)
        _, ev = await self.private_msg("/dedup scan 500")
        self.assertEqual(self.state.settings["dedup_scan"], 500)
        _, ev = await self.private_msg("/dedup scan off")
        self.assertEqual(self.state.settings["dedup_scan"], 0)
        _, ev = await self.private_msg("/dedup scan 99999")
        self.assertIn("بین 1 و 3000", ev.replies[0])
        _, ev = await self.private_msg("/dedup files off")
        self.assertEqual(self.state.settings["dedup_file_days"], 0)
        _, ev = await self.private_msg("/dedup files")
        self.assertIn("فرمت", ev.replies[0])
        _, ev = await self.private_msg("/dedup 6")
        self.assertEqual(self.state.settings["dedup_hours"], 6)
        _, ev = await self.private_msg("/dedup off")
        self.assertIn("خاموش", ev.replies[0])
        _, ev = await self.private_msg("/dedup")
        self.assertIn("خاموش", ev.replies[0])

    async def test_the_config_defaults_apply_until_changed(self):
        self.g.cfg = make_cfg(dedup_similar=0, dedup_file_days=1, dedup_scan=0)
        await self.one_destination()
        self.assertEqual(self.g._dedup_similar(), 0)
        self.assertEqual(self.g._dedup_file_days(), 1)
        self.assertEqual(self.g._dedup_scan(), 0)
        await self.private_msg("/dedup similar 90")
        self.assertEqual(self.g._dedup_similar(), 90)

    async def test_only_the_owner_can_change_it(self):
        await self.private_msg("/dedup files 5", sender=MEMBER)
        self.assertNotIn("dedup_file_days", self.state.settings)

    async def test_status_shows_the_counters(self):
        await self.one_destination()
        await self.post(NEWS, chat=SRC)
        await self.post(NEWS, chat=SRC2)
        _, ev = await self.private_msg("/status")
        self.assertIn("1 پست تکراری", ev.replies[0])
        _, ev = await self.private_msg("/dedup")
        self.assertIn("1 پست تکراری", ev.replies[0])


class DestinationScanTests(SmartBase):
    async def test_what_the_destination_already_holds_is_known(self):
        await self.one_destination()
        self.on_destination(NEWS)                                # posted before the bot started
        await self.post(NEWS, chat=SRC2)
        self.assertEqual(self.client.forwarded, [])

    async def test_it_is_read_only_once(self):
        await self.one_destination()
        calls = []
        real = self.client.get_messages

        async def counting(entity, *a, **kw):
            calls.append(entity)
            return await real(entity, *a, **kw)
        self.client.get_messages = counting
        await self.post("first")
        await self.post("second")
        await self.post("third", chat=SRC2)
        self.assertEqual(calls.count(("peer", DST)), 1)

    async def test_a_picture_already_there_is_known(self):
        await self.one_destination()
        self.on_destination("", media=photo(5, b"seen"), age=timedelta(days=30))     # a month old
        await self.post("", media=photo(77, b"seen"))
        self.assertEqual(self.client.forwarded, [])

    async def test_posts_older_than_the_window_do_not_count(self):
        await self.one_destination()
        self.on_destination(NEWS, age=timedelta(days=3))
        await self.post(NEWS)
        self.assertEqual(len(self.client.forwarded), 1)

    async def test_posts_older_than_every_window_are_not_even_kept(self):
        await self.one_destination()
        self.on_destination(NEWS, age=timedelta(days=200))
        await self.post("something else")
        kept = [k for k in self.g._mem.times if k[0] == DST and k[1].startswith(("t:", "p:"))]
        self.assertEqual(kept, [])

    async def test_an_album_in_the_destination_counts_as_one_post(self):
        await self.one_destination()
        self.on_destination("", media=photo(31), grouped=9)
        self.on_destination("caption", media=photo(32), grouped=9)
        await self.album([("", photo(31)), ("", photo(32))], chat=SRC)
        self.assertEqual(self.client.forwarded, [])

    async def test_service_messages_are_ignored(self):
        await self.one_destination()
        m = self.on_destination(NEWS)
        m.action = "pinned"
        await self.post(NEWS)
        self.assertEqual(len(self.client.forwarded), 1)

    async def test_it_can_be_switched_off(self):
        await self.one_destination()
        await self.private_msg("/dedup scan off")
        self.on_destination(NEWS)
        await self.post(NEWS)
        self.assertEqual(len(self.client.forwarded), 1)

    async def test_no_reading_when_dedup_is_off(self):
        await self.one_destination()
        await self.private_msg("/dedup off")
        calls = []
        real = self.client.get_messages

        async def counting(entity, *a, **kw):
            calls.append(entity)
            return await real(entity, *a, **kw)
        self.client.get_messages = counting
        await self.post(NEWS)
        self.assertEqual(calls, [])

    async def test_a_failed_reading_does_not_stop_the_post_and_is_tried_again_later(self):
        await self.one_destination()
        self.on_destination(NEWS)
        self.client.fail_get = errors.ChatAdminRequiredError()
        await self.post(NEWS)                                    # unknown: it goes through
        self.assertEqual(len(self.client.forwarded), 1)
        self.client.fail_get = None
        self.g._recent.clear()
        self.g._mem.records.clear()
        await self.post(NEWS, chat=SRC2)                         # too early for a second try
        self.assertEqual(len(self.client.forwarded), 2)
        self.g._scanned[DST] = (time.monotonic() - 4000, False)  # an hour has passed
        await self.post(NEWS, chat=SRC)
        self.assertEqual(len(self.client.forwarded), 2)          # now the destination is known

    async def test_the_post_is_rewritten_before_it_is_compared_in_copy_mode(self):
        await self.one_destination()
        await self.private_msg("/mode copy")
        await self.private_msg("/addrep تلگرام پیام‌رسان")
        holds = "کانال ما در پیام‌رسان یک پست مهم منتشر کرد و همه اعضا آن را دیدند و بازنشر کردند"
        self.on_destination(holds)
        await self.post(holds.replace("پیام‌رسان", "تلگرام"))
        self.assertEqual(self.copies_made(), [])

    def copies_made(self):
        return [s for s in self.client.sent if isinstance(s.chat, tuple)]

    async def test_a_removed_destination_is_forgotten(self):
        await self.one_destination()
        await self.post(NEWS)
        self.assertIn(DST, self.g._scanned)
        await self.private_msg("/rmdst @dst")
        self.assertNotIn(DST, self.g._scanned)
        self.assertEqual({k for k in self.g._recent if k[0] == DST}, set())
        self.assertNotIn(DST, self.g._mem.records)


class SkipWordTests(SmartBase):
    async def test_a_post_with_a_forbidden_word_is_not_forwarded(self):
        await self.one_destination()
        _, ev = await self.private_msg("/addskip تبلیغ")
        self.assertEqual(self.state.skips, ["تبلیغ"])
        await self.post("🔥 تبلیغ ویژه! همین حالا بخرید")
        await self.post("خبر عادی بدون مشکل")
        self.assertEqual(self.texts_posted(), [["خبر عادی بدون مشکل"]])
        self.assertEqual(self.g._fwd_stats["skip"], 1)

    async def test_whole_words_only(self):
        await self.one_destination()
        await self.private_msg("/addskip تبلیغ")
        await self.post("تبلیغات زیاد شد")
        self.assertEqual(len(self.client.forwarded), 1)

    async def test_several_words_and_addresses(self):
        await self.one_destination()
        await self.private_msg("/addskip به کانال ما بپیوندید")
        await self.private_msg("/addskip t.me/spamchannel")
        await self.post("لطفاً به کانال ما بپیوندید")
        await self.post("see https://t.me/spamchannel/12")
        await self.post("خبر خوب")
        self.assertEqual(len(self.client.forwarded), 1)

    async def test_an_address_hidden_behind_a_word_is_found(self):
        await self.one_destination()
        await self.private_msg("/addskip spamchannel")
        link = types.MessageEntityTextUrl(0, 4, "https://t.me/spamchannel")
        await self.post("click here", entities=[link])
        self.assertEqual(self.client.forwarded, [])

    async def test_the_caption_of_a_picture_is_checked(self):
        await self.one_destination()
        await self.private_msg("/addskip کازینو")
        await self.post("بهترین کازینو آنلاین", media=photo(1))
        self.assertEqual(self.client.forwarded, [])

    async def test_albums_are_checked(self):
        await self.one_destination()
        await self.private_msg("/addskip کازینو")
        await self.album([("", photo(1)), ("کازینو", photo(2))])
        self.assertEqual(self.client.forwarded, [])

    async def test_robot_posts_are_not_filtered(self):
        await self.one_destination()
        self.state.add_bot(BOT, "@pub")
        await self.private_msg("/addskip تبلیغ")
        await self.private_msg("تبلیغ ویژه", sender=BOT)
        await self.drain()
        self.assertEqual(len(self.client.forwarded), 1)

    async def test_commands(self):
        _, ev = await self.private_msg("/skips")
        self.assertIn("هنوز", ev.replies[0])
        _, ev = await self.private_msg("/addskip")
        self.assertIn("فرمت", ev.replies[0])
        _, ev = await self.private_msg("/addskip x")
        self.assertIn("❌", ev.replies[0])
        _, ev = await self.private_msg("/addskip تبلیغ\nکازینو")
        self.assertEqual(self.state.skips, ["تبلیغ", "کازینو"])
        _, ev = await self.private_msg("/addskip  تبلیغ ")
        self.assertIn("از قبل", ev.replies[0])
        _, ev = await self.private_msg("/skips")
        self.assertIn("«تبلیغ»", ev.replies[0])
        self.assertIn("«کازینو»", ev.replies[0])
        _, ev = await self.private_msg("/rmskip کازینو")
        self.assertEqual(self.state.skips, ["تبلیغ"])
        _, ev = await self.private_msg("/rmskip نیست")
        self.assertIn("نیست", ev.replies[0])
        _, ev = await self.private_msg("/rmskip")
        self.assertIn("فرمت", ev.replies[0])

    async def test_persian_aliases(self):
        await self.private_msg("!ممنوعه تبلیغ")
        self.assertEqual(self.state.skips, ["تبلیغ"])
        _, ev = await self.private_msg("!ممنوعه‌ها")
        self.assertIn("«تبلیغ»", ev.replies[0])
        await self.private_msg("!حذف‌ممنوعه تبلیغ")
        self.assertEqual(self.state.skips, [])

    async def test_the_limit(self):
        for i in range(50):
            self.state.add_skip(f"word{i:02d}")
        _, ev = await self.private_msg("/addskip another")
        self.assertIn("حداکثر", ev.replies[0])

    async def test_they_are_saved_and_loaded(self):
        self.state.add_skip("تبلیغ")
        again = type(self.state).from_json(self.state.to_json())
        self.assertEqual(again.skips, ["تبلیغ"])

    async def test_only_the_owner(self):
        await self.private_msg("/addskip تبلیغ", sender=MEMBER)
        self.assertEqual(self.state.skips, [])


class GapTests(SmartBase):
    async def test_posts_into_one_channel_keep_a_gap(self):
        await self.one_destination()
        await self.private_msg("/gap 1")
        self.assertEqual(self.state.settings["publish_gap"], 1.0)
        self.state.settings["publish_gap"] = 0.3                 # fast for the test
        stamps = []
        real = self.client.forward_messages

        async def timed(peer, msgs, **kw):
            stamps.append(time.monotonic())
            return await real(peer, msgs, **kw)
        self.client.forward_messages = timed
        self.client.forwarded.clear()
        await self.post(NEWS)
        await self.post(OTHER)
        self.assertEqual(len(stamps), 2)
        self.assertGreaterEqual(stamps[1] - stamps[0], 0.28)

    async def test_the_first_post_does_not_wait(self):
        await self.one_destination()
        self.state.settings["publish_gap"] = 30.0
        t0 = time.monotonic()
        await self.post(NEWS)
        self.assertLess(time.monotonic() - t0, 2)

    async def test_each_channel_has_its_own_gap(self):
        await self.one_destination()
        self.state.add_target(DST2, {"title": "Dest2", "username": "dst2", "hash": 3})
        self.state.settings["publish_gap"] = 30.0
        t0 = time.monotonic()
        await self.post(NEWS)                                    # two channels: no waiting between them
        self.assertEqual(len(self.client.forwarded), 2)
        self.assertLess(time.monotonic() - t0, 2)

    async def test_a_pause_during_the_wait_stops_the_post(self):
        await self.one_destination()
        self.state.settings["publish_gap"] = 0.3
        await self.post(NEWS)
        m = Msg(OTHER, sender=None, chat=SRC)
        task = asyncio.ensure_future(self.g.on_message(Ev(self.client, m, "channel")))
        await asyncio.sleep(0.05)
        self.state.set_setting("paused", True)
        await task
        await asyncio.sleep(0.5)
        self.assertEqual(len(self.client.forwarded), 1)

    async def test_the_gap_command(self):
        _, ev = await self.private_msg("/gap")
        self.assertIn("ثانیه", ev.replies[0])
        _, ev = await self.private_msg("/gap 10")
        self.assertEqual(self.state.settings["publish_gap"], 10.0)
        _, ev = await self.private_msg("/gap 0")
        self.assertEqual(self.state.settings["publish_gap"], 0.0)
        self.assertIn("⚠️", ev.replies[0])
        _, ev = await self.private_msg("/gap 500")
        self.assertIn("فرمت", ev.replies[0])
        self.assertEqual(self.state.settings["publish_gap"], 0.0)
        _, ev = await self.private_msg("/gap off")
        self.assertEqual(self.state.settings["publish_gap"], 0.0)
        _, ev = await self.private_msg("!فاصله 5")
        self.assertEqual(self.state.settings["publish_gap"], 5.0)

    async def test_only_the_owner(self):
        await self.private_msg("/gap 9", sender=MEMBER)
        self.assertNotIn("publish_gap", self.state.settings)


class OldBehaviourTests(SmartBase):
    """What worked before must still work."""

    async def test_old_state_files_load(self):
        old = type(self.state).from_json('{"v": 2, "sources": {"-1": {"title": "A"}}}')
        self.assertEqual(old.skips, [])
        self.assertEqual(old.fills, {})

    async def test_the_sources_and_destinations_commands_are_untouched(self):
        _, ev = await self.private_msg("/dsts")
        self.assertNotIn("Traceback", ev.replies[0])
        await self.one_destination()
        _, ev = await self.private_msg("/dsts")
        self.assertIn("Dest", ev.replies[0])

    async def test_the_same_text_with_the_same_picture_is_still_one_post(self):
        await self.one_destination()
        await self.post("hello", media=photo(1))
        await self.post("hello", media=photo(1))
        self.assertEqual(len(self.client.forwarded), 1)


if __name__ == "__main__":
    unittest.main()
