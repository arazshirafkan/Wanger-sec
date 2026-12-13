"""Behaviour tests for the owner's tools for looking and testing (version 6; fake Telethon, no network):

  /why      the decisions of the bot, newest first          /stats   the numbers per source / destination
  /check    what WOULD happen to a post (nothing is sent)   /daily   the report of the day (and the nightly one)
  /backup   /restore  the whole state as a file and back    /status  the version-6 lines

Run:  python tests/behaviour/test_insight.py
"""
import asyncio
import json
import os
import re
import sys
import time
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fakes import DST, DST2, OWNER, SRC, SRC2, Ev, Msg, types  # noqa: E402
from test_control import CBase  # noqa: E402
from test_delivery import NEWS, OTHER, STORY, STORY_LONGER, THIRD, photo  # noqa: E402
import commands  # noqa: E402
import insight  # noqa: E402
import knobs as kn  # noqa: E402
import texts  # noqa: E402
from state import SCHEMA_VERSION, State  # noqa: E402

SRC_PEER = types.PeerChannel(-SRC - 10 ** 12)         # how a message forwarded from SRC names its origin
SRC2_PEER = types.PeerChannel(-SRC2 - 10 ** 12)


def from_source(text, peer=SRC_PEER, post_id=55, **kw):
    """A post of a source channel as the owner has it after forwarding it to the bot."""
    return Msg(text, sender=OWNER, chat=OWNER, fwd_from=SimpleNamespace(from_id=peer, channel_post=post_id), **kw)


def file_msg(data, text=""):
    """A message of the owner with a document (a backup) that the bot can download."""
    return Msg(text, sender=OWNER, chat=OWNER, blob=data,
               media=types.MessageMediaDocument(types.Document(1, size=len(data))))


class IBase(CBase):
    async def reply_to(self, text, msg):
        """The owner answers `msg` with `text` -> all the bot's answers."""
        self.client.add_msg(msg)
        _, ev = await self.private_msg(text, reply_to=msg)
        return "\n".join(ev.replies)

    def snapshot(self):
        """Everything /check must leave as it is."""
        return (len(self.client.forwarded), len(self.client.files), len(self.g._decisions),
                json.dumps(self.state.to_dict(), sort_keys=True), dict(self.g._mem.times), self.g.pending_count())

    def sent_to_owner(self, word):
        return [s for s in self.client.sent if s.chat == OWNER and word in s.text]

    def decision_lines(self, text):
        return [ln for ln in text.splitlines() if re.match(r"^\d\d:\d\d  \S", ln)]


# ============================================================================================== /why
class WhyTests(IBase):
    async def test_nothing_is_recorded_before_the_first_post(self):
        text = await self.cmd("/why")
        self.assertIn("هنوز تصمیمی ثبت نشده", text)

    async def test_the_latest_decisions_with_the_newest_first(self):
        await self.chans(sources=2)
        await self.post(NEWS, chat=SRC)
        await self.post(NEWS, chat=SRC2)                            # a repeat
        text = await self.cmd("/why")
        lines = self.decision_lines(text)
        self.assertEqual(len(lines), 2)
        self.assertIn("♻️ «Source 2» → «Dest»", lines[0])           # the newest is on top
        self.assertIn("تکراری بود", lines[0])
        self.assertIn("✅ «Source» → «Dest»", lines[1])
        self.assertIn("فرستاده شد", lines[1])
        self.assertIn("✅ رفت", text)                               # the key of the icons

    async def test_a_number_limits_the_list(self):
        await self.chans()
        for i in range(5):
            await self.post(f"پست شمارهٔ {i} " + "متن " * 20 + str(i) * 9)
        self.assertEqual(len(self.decision_lines(await self.cmd("/why 2"))), 2)
        self.assertEqual(len(self.decision_lines(await self.cmd("/why"))), 5)
        self.assertEqual(len(self.decision_lines(await self.cmd("/why 0"))), 1)           # at least one

    async def test_never_more_than_fifty_lines(self):
        await self.chans()
        for i in range(80):
            self.g._decisions.append((time.time(), f"✅ «Source» → «Dest»: «پست {i}»"))
        text = await self.cmd("/why 999")
        self.assertEqual(len(self.decision_lines(text)), insight.WHY_MAX)
        self.assertIn("پست 79", text)                                # the newest are the ones shown
        self.assertNotIn("پست 29»", text)

    async def test_a_channel_filters_the_list(self):
        await self.chans(sources=2)
        await self.post(NEWS, chat=SRC)
        await self.post(NEWS, chat=SRC2)
        text = await self.cmd("/why @src2")
        lines = self.decision_lines(text)
        self.assertEqual(len(lines), 1)
        self.assertIn("«Source 2»", lines[0])
        self.assertIn("«Source 2»", text.splitlines()[0])            # the header says what it is about
        only_first = self.decision_lines(await self.cmd("/why @src"))
        self.assertEqual(len(only_first), 1)                         # «Source» does not match «Source 2»
        self.assertIn("✅", only_first[0])
        by_dest = self.decision_lines(await self.cmd("/why @dst"))
        self.assertEqual(len(by_dest), 2)                            # a destination is a channel too

    async def test_a_word_filters_the_list(self):
        await self.chans(sources=2)
        await self.post(NEWS, chat=SRC)
        await self.post(NEWS, chat=SRC2)
        text = await self.cmd("/why تکراری")
        self.assertEqual(len(self.decision_lines(text)), 1)
        self.assertIn("(1 از 1)", text)
        self.assertIn("دربارهٔ «تکراری»", text)

    async def test_nothing_matches(self):
        await self.chans()
        await self.post(NEWS)
        self.assertIn("چیزی دربارهٔ «zzz» نیست", await self.cmd("/why zzz"))

    async def test_a_decision_of_an_older_day_has_its_date(self):
        self.g._decisions.append((time.time() - 3 * 86400, "✅ قدیمی"))
        self.g._decisions.append((time.time(), "✅ تازه"))
        text = await self.cmd("/why")
        self.assertRegex(text, r"\n\d\d:\d\d  ✅ تازه")
        self.assertRegex(text, r"\n\d\d-\d\d \d\d:\d\d  ✅ قدیمی")

    async def test_a_dry_run_shows_what_would_have_happened(self):
        await self.chans()
        kn.put(self.state.settings, "dry", True)
        await self.post(NEWS)
        text = await self.cmd("/why")
        self.assertIn("آزمایشی", text)
        self.assertEqual(self.fwd(), [])

    async def test_it_changes_nothing(self):
        await self.chans()
        await self.post(NEWS)
        before = self.snapshot()
        await self.cmd("/why")
        await self.cmd("/why @src")
        self.assertEqual(self.snapshot()[1:], before[1:])

    async def test_the_persian_name(self):
        await self.chans()
        await self.post(NEWS)
        self.assertEqual(await self.cmd("/چرا"), await self.cmd("/why"))


# ============================================================================================ /stats
class StatsTests(IBase):
    async def test_no_channels(self):
        self.assertIn("هنوز کانالی ثبت نشده", await self.cmd("/stats"))

    async def test_no_post_yet(self):
        await self.chans()
        text = await self.cmd("/stats")
        self.assertIn("هنوز پستی شمرده نشده", text)

    async def test_the_numbers_of_every_source_and_destination(self):
        await self.chans(sources=2, dests=2)
        await self.post(NEWS, chat=SRC)
        await self.post(NEWS, chat=SRC2)                            # a repeat
        await self.post(OTHER, chat=SRC)
        text = await self.cmd("/stats")
        self.assertIn("آمار امروز", text)
        self.assertIn("• Source: آمد 2 | رفت 2", text)
        self.assertIn("• Source 2: آمد 1 | تکراری 1", text)
        self.assertIn("• Dest: فرستاده شد 2 | تکراری 1", text)
        self.assertIn("• Dest 2: فرستاده شد 2 | تکراری 1", text)

    async def test_a_source_without_posts_says_so(self):
        await self.chans(sources=2)
        await self.post(NEWS, chat=SRC)
        text = await self.cmd("/stats")
        self.assertIn("• Source 2: پستی نیامد", text)

    async def test_filtered_and_muted_posts_are_counted_as_arrived(self):
        await self.chans(sources=2)
        self.state.skips.append("فوتبال")
        await self.cmd("/mute @src2 1h")
        await self.post(OTHER, chat=SRC)                            # a forbidden word
        await self.post(NEWS, chat=SRC2)                            # a muted source
        await self.post(THIRD, chat=SRC)
        text = await self.cmd("/stats")
        self.assertIn("• Source: آمد 2 | رفت 1 | فیلتر 1", text)
        self.assertIn("• Source 2 🔕: آمد 1 | سکوت 1", text)

    async def test_the_daily_cap_is_counted(self):
        await self.chans()
        kn.put(self.src(), "cap", 1)
        await self.post(NEWS)
        await self.post(OTHER)
        text = await self.cmd("/stats @src")
        self.assertIn("آمد: 2 پست", text)
        self.assertIn("• سقف: 1", text)
        self.assertIn("سقفِ روزانه: 1 (امروز 1)", text)

    async def test_a_source_in_detail(self):
        await self.chans(sources=2)
        await self.post(NEWS, chat=SRC)
        await self.post(NEWS, chat=SRC2)
        kn.put(self.src(SRC2), "prio", 8)
        kn.put(self.src(SRC2), "silence", 7200)
        self.src(SRC2)["nf"] = True
        text = await self.cmd("/stats @src2")
        self.assertIn("📊 آمار مبدأ Source 2 (@src2)", text)
        self.assertIn("آمد: 1 پست", text)
        self.assertIn("• تکراری: 1", text)
        self.assertIn("آخرین پست: کمتر از یک دقیقه پیش", text)
        self.assertIn("اولویت: 8", text)
        self.assertIn("🔒", text)
        self.assertIn("هشدارِ بی‌خبری: بعد از 2 ساعت", text)
        self.assertNotIn("(هشدار داده شد)", text)
        self.g._silent_told.add(SRC2)
        self.assertIn("(هشدار داده شد)", await self.cmd("/stats @src2"))

    async def test_a_source_that_never_posted(self):
        await self.chans()
        text = await self.cmd("/stats @src")
        self.assertIn("از وقتی ربات روشن شده پستی نیامده", text)

    async def test_a_destination_in_detail(self):
        await self.chans()
        await self.post(NEWS)
        await self.post(NEWS)                                       # a repeat
        kn.put(self.dst(), "rate", 30)
        text = await self.cmd("/stats @dst")
        self.assertIn("📊 آمار مقصد Dest (@dst)", text)
        self.assertIn("• فرستاده شد: 1", text)
        self.assertIn("• تکراری: 1", text)
        self.assertIn("آخرین پست: کمتر از یک دقیقه پیش", text)
        self.assertIn("فاصلهٔ دو پست: 2 دقیقه", text)
        self.assertIn("حالت: فوروارد", text)

    async def test_a_destination_that_the_brake_slows_down(self):
        await self.chans()
        self.g._brake[DST] = (time.monotonic() + 600, 2)
        self.assertIn("🐢", await self.cmd("/stats @dst"))
        self.g._brake[DST] = (time.monotonic() - 1, 2)              # over
        self.assertNotIn("🐢", await self.cmd("/stats @dst"))

    async def test_waiting_posts_are_shown(self):
        await self.chans(dests=2)
        opened = self.gate(DST, first_only=True)
        await self.post("خبر یک", wait=False)
        self.assertTrue(await self.until(self.busy))
        await self.post("خبر دو", wait=False)
        await self.routed()
        text = await self.cmd("/stats")
        self.assertIn("منتظر 2", text)                              # one is on its way, one waits behind it
        self.assertIn("منتظرِ فرستادن: 2 پست", await self.cmd("/stats @dst"))
        opened.set()
        await self.drain()
        self.assertNotIn("منتظر", await self.cmd("/stats"))

    async def test_a_muted_destination_is_marked(self):
        await self.chans(dests=2)
        await self.cmd("/mute @dst 1h")
        await self.post(NEWS)
        text = await self.cmd("/stats")
        self.assertIn("• Dest 🔕: سکوت 1", text)
        self.assertIn("• Dest 2: فرستاده شد 1", text)
        detail = await self.cmd("/stats @dst")
        self.assertIn("🔕 در سکوت است", detail)
        self.assertIn("• سکوت: 1", detail)

    async def test_several_days(self):
        await self.chans()
        self.g._today = lambda: "2026-12-01"
        await self.post(NEWS)
        self.g._today = lambda: "2026-12-02"
        await self.post(OTHER)
        await self.post(THIRD)
        text = await self.cmd("/stats 7")
        self.assertIn("آمار 2 روزِ آخر", text)
        self.assertIn("2026-12-01: 1 → 1", text)
        self.assertIn("2026-12-02: 2 → 2", text)
        self.assertIn("• Source: آمد 3 | رفت 3", text)               # the sum of the days
        only_today = await self.cmd("/stats")
        self.assertIn("• Source: آمد 2 | رفت 2", only_today)
        self.assertNotIn("روز به روز", only_today)
        for word in ("week", "هفته"):
            self.assertIn("آمار 2 روزِ آخر", await self.cmd(f"/stats {word}"), word)
        self.assertIn("آمار امروز", await self.cmd("/stats today"))

    async def test_a_channel_over_several_days(self):
        await self.chans()
        self.g._today = lambda: "2026-12-01"
        await self.post(NEWS)
        self.g._today = lambda: "2026-12-02"
        await self.post(OTHER)
        text = await self.cmd("/stats @src 7")
        self.assertIn("2026-12-01: آمد 1 | رفت 1", text)
        self.assertIn("2026-12-02: آمد 1 | رفت 1", text)
        self.assertIn("2026-12-01: رفت 1", await self.cmd("/stats @dst 7"))

    async def test_the_numbers_are_saved_with_the_state(self):
        await self.chans()
        await self.post(NEWS)
        saved = State(json.loads(self.state.to_json()))               # what a restart reads back
        day = self.g._today()
        self.assertEqual(saved.settings["stats"][day]["s"][str(SRC)]["in"], 1)
        self.assertEqual(saved.settings["stats"][day]["d"][str(DST)]["out"], 1)
        self.assertNotIn("از آخرین روشن", await self.cmd("/stats"))
        self.state.settings["stats"] = {}
        self.assertNotIn("از آخرین روشن", await self.cmd("/stats"))           # (the empty page says it too)
        self.assertIn("حتی بعد از ری‌استارت", await self.cmd("/stats"))

    async def test_more_days_than_are_kept_are_explained(self):
        await self.chans()
        await self.post(NEWS)
        text = await self.cmd("/stats 30")
        self.assertIn(f"فقط {insight.STATS_DAYS} روزِ آخر", text)

    async def test_an_unknown_channel(self):
        await self.chans()
        self.assertIn("❌", await self.cmd("/stats @nobody"))

    async def test_it_changes_nothing(self):
        await self.chans(sources=2, dests=2)
        await self.post(NEWS, chat=SRC)
        before = self.snapshot()
        for line in ("/stats", "/stats @src", "/stats @dst 7", "/stats 3"):
            await self.cmd(line)
        self.assertEqual(self.snapshot()[1:], before[1:])

    async def test_the_persian_name(self):
        await self.chans()
        await self.post(NEWS)
        self.assertEqual(await self.cmd("/آمار"), await self.cmd("/stats"))


# ============================================================================================ /check
class CheckTests(IBase):
    async def test_without_a_source_it_says_what_to_do(self):
        self.assertIn("هنوز مبدأیی ثبت نشده", await self.cmd("/check"))

    async def test_the_usage(self):
        await self.chans()
        text = await self.cmd("/check")
        self.assertIn("سه راه", text)
        self.assertIn("/check https://t.me/channel/123", text)

    async def test_a_test_text(self):
        await self.chans(dests=2)
        before = self.snapshot()
        text = await self.cmd("/check " + NEWS)
        self.assertIn("چیزی فرستاده یا ثبت نمی‌شود", text)
        self.assertIn("مبدأ: Source (@src)", text)
        self.assertIn("(یک متنِ آزمایشی بود)", text)
        self.assertIn("1) Dest (@dst) — فوروارد\n   ✅ می‌رود", text)
        self.assertIn("2) Dest 2 (@dst2) — فوروارد\n   ✅ می‌رود", text)
        self.assertIn("نتیجه: به 2 از 2 مقصد می‌رود.", text)
        self.assertEqual(self.snapshot(), before)                   # nothing was sent, remembered or logged
        await self.post(NEWS)                                        # so the real post still goes
        self.assertEqual(len(self.fwd()), 2)

    async def test_the_source_is_needed_when_there_are_several(self):
        await self.chans(sources=2)
        text = await self.cmd("/check " + NEWS)
        self.assertIn("چند مبدأ داری", text)
        text = await self.cmd("/check @src2 " + NEWS)
        self.assertIn("مبدأ: Source 2 (@src2)", text)

    async def test_a_forwarded_post_the_owner_answers(self):
        await self.chans(sources=2)
        before = self.snapshot()
        text = await self.reply_to("/check", from_source(THIRD, SRC2_PEER))
        self.assertIn("مبدأ: Source 2 (@src2)", text)               # the bot knows where it comes from
        self.assertNotIn("متنِ آزمایشی", text)
        self.assertIn("✅ می‌رود", text)
        self.assertEqual(self.snapshot()[:2], before[:2])

    async def test_a_post_that_is_not_forwarded_from_a_source(self):
        await self.chans(sources=2)
        plain = Msg(THIRD, sender=OWNER, chat=OWNER)
        text = await self.reply_to("/check", plain)
        self.assertIn("نتوانستم بفهمم", text)
        text = await self.reply_to("/check @src", Msg(THIRD, sender=OWNER, chat=OWNER))
        self.assertIn("مبدأ: Source (@src)", text)                  # the owner says where it comes from
        await self.chans()                                           # (one source only: no need to say)

    async def test_a_single_source_is_guessed(self):
        await self.chans()
        text = await self.reply_to("/check", Msg(THIRD, sender=OWNER, chat=OWNER))
        self.assertIn("مبدأ: Source (@src)", text)

    async def test_a_link(self):
        await self.chans()
        m = Msg("یک پستِ دیگر برای بررسی " + "x" * 40, sender=None, chat=SRC)
        self.client.add_msg(m)
        before = self.snapshot()
        for line in (f"/check https://t.me/src/{m.id}", f"/check t.me/src/{m.id}", f"/check @src {m.id}",
                     f"/check https://t.me/src/{m.id}?single", f"/check https://t.me/s/src/{m.id}"):
            text = await self.cmd(line)
            self.assertIn("✅ می‌رود", text, line)
            self.assertIn("یک پستِ دیگر برای بررسی", text, line)
            self.assertNotIn("متنِ آزمایشی", text, line)
        self.assertEqual(self.snapshot(), before)

    async def test_a_link_to_a_private_channel(self):
        await self.chans()
        m = Msg("خبری از کانال خصوصی", sender=None, chat=SRC)
        self.client.add_msg(m)
        text = await self.cmd(f"/check https://t.me/c/{-SRC - 10 ** 12}/{m.id}")
        self.assertIn("خبری از کانال خصوصی", text)

    async def test_a_link_that_does_not_work(self):
        await self.chans()
        self.assertIn("پستِ شمارهٔ 99999 در این کانال پیدا نشد", await self.cmd("/check https://t.me/src/99999"))
        self.assertIn("لینکِ خودِ پست", await self.cmd("/check https://t.me/src"))
        self.assertIn("«@other» جزو مبدأها نیست", await self.cmd("/check https://t.me/other/5"))
        self.assertIn("کانالِ مقصد است", await self.cmd("/check https://t.me/dst/5"))
        self.assertIn("کانالِ مقصد است", await self.cmd("/check @dst " + NEWS))

    async def test_an_album_is_checked_as_a_whole(self):
        await self.chans()
        a = Msg("نوشتهٔ آلبوم", sender=None, chat=SRC, grouped=5, media=photo(11))
        b = Msg("", sender=None, chat=SRC, grouped=5, media=photo(12))
        other = Msg("پستِ بی‌ربط", sender=None, chat=SRC)
        for m in (a, b, other):
            self.client.add_msg(m)
        kn.put(self.dst(), "mode", "copy")
        text = await self.cmd(f"/check https://t.me/src/{b.id}")
        self.assertIn("«نوشتهٔ آلبوم» (2 فایل)", text)
        self.assertIn("[آلبوم با 2 فایل]\nنوشتهٔ آلبوم", text)

    async def test_a_repeat(self):
        await self.chans(dests=2)
        await self.post(NEWS)
        text = await self.cmd("/check " + NEWS)
        self.assertIn("1) Dest (@dst) — فوروارد\n   ♻️ تکراری است: همان متن و همان فایل", text)
        self.assertIn("نتیجه: به 0 از 2 مقصد می‌رود.", text)
        self.assertEqual(len(self.fwd()), 2)                        # only the real post went

    async def test_a_repeat_in_only_one_destination(self):
        await self.chans(dests=2)
        kn.put(self.dst(DST2), "only", ["طلا"])                      # DST2 never got it (and would not take it)
        await self.post(NEWS)
        text = await self.cmd("/check " + NEWS)
        self.assertIn("1) Dest (@dst) — فوروارد\n   ♻️", text)
        self.assertIn("2) Dest 2 (@dst2) — فوروارد\n   ⏭", text)
        self.assertIn("نتیجه: به 0 از 2 مقصد می‌رود.", text)

    async def test_a_similar_text_says_how_much(self):
        await self.chans()
        await self.post(STORY)
        text = await self.cmd("/check " + STORY_LONGER)
        self.assertRegex(text, r"♻️ تکراری است: متنِ تقریباً یکسان \(\d\d٪ شبیه، کمتر از یک دقیقه پیش\)")

    async def test_a_text_that_is_close_but_goes_says_the_limit(self):
        await self.chans()
        await self.post(STORY)
        kn.put(self.state.settings, "dedup_similar", 95)
        self.state.settings["dedup_similar"] = 95                    # only a 95% copy is a repeat
        text = await self.cmd("/check " + STORY_LONGER)
        self.assertIn("✅ می‌رود", text)
        self.assertRegex(text, r"شبیه‌ترین پستِ قبلی: \d\d٪")
        self.assertIn("تکراری حساب می‌شود", text)

    async def test_the_dedup_can_be_off(self):
        await self.chans()
        await self.post(NEWS)
        self.state.settings["dedup_hours"] = 0
        text = await self.cmd("/check " + NEWS)
        self.assertIn("✅ می‌رود (جلوگیری از تکرار خاموش است: /dedup)", text)

    async def test_a_forbidden_word(self):
        await self.chans()
        self.state.skips.append("فوتبال")
        text = await self.cmd("/check " + OTHER)
        self.assertIn("⏭ کلمهٔ ممنوعهٔ «فوتبال» دارد", text)
        self.assertIn("پس این پست به هیچ مقصدی نمی‌رود.", text)

    async def test_a_filter_of_the_source_and_of_a_destination(self):
        await self.chans(dests=2)
        kn.put(self.dst(DST2), "only", ["طلا"])
        text = await self.cmd("/check " + NEWS)
        self.assertIn("1) Dest (@dst) — فوروارد\n   ✅ می‌رود", text)
        self.assertIn("2) Dest 2 (@dst2) — فوروارد\n   ⏭ نمی‌رود:", text)
        self.assertIn("نتیجه: به 1 از 2 مقصد می‌رود.", text)
        kn.put(self.state.settings, "only", ["طلا"])                 # now for everybody
        text = await self.cmd("/check " + NEWS)
        self.assertIn("⏭ هیچ‌کدام از کلمه‌های", text)
        self.assertIn("پس این پست به هیچ مقصدی نمی‌رود.", text)

    async def test_a_muted_source_and_a_muted_destination(self):
        await self.chans(dests=2)
        await self.cmd("/mute @dst 2h")
        text = await self.cmd("/check " + NEWS)
        self.assertIn("1) Dest (@dst) — فوروارد\n   🔕 این مقصد در سکوت است", text)
        self.assertIn("نتیجه: به 1 از 2 مقصد می‌رود.", text)
        await self.cmd("/mute @src 2h")
        text = await self.cmd("/check " + NEWS)
        self.assertIn("🔕 این مبدأ در سکوت است", text)
        self.assertIn("پس این پست به هیچ مقصدی نمی‌رود.", text)

    async def test_the_daily_cap(self):
        await self.chans()
        kn.put(self.src(), "cap", 2)
        await self.post(NEWS)
        text = await self.cmd("/check " + OTHER)
        self.assertIn("سقفِ روزانهٔ این مبدأ: 1 از 2 پست امروز رفته است.", text)
        await self.post(OTHER)
        text = await self.cmd("/check " + THIRD)
        self.assertIn("⛔️ سقفِ روزانهٔ این مبدأ (2 پست) پر شده", text)
        self.assertIn("پس این پست به هیچ مقصدی نمی‌رود.", text)

    async def test_paused_and_dry_run(self):
        await self.chans()
        kn.put(self.state.settings, "dry", True)
        text = await self.cmd("/check " + NEWS)
        self.assertIn("🧪 حالتِ آزمایشی روشن است", text)
        self.assertIn("✅ می‌رود", text)
        self.state.settings["paused"] = True
        text = await self.cmd("/check " + NEWS)
        self.assertIn("⏸ انتشار متوقف است (/resume)", text)
        self.assertIn("پس این پست به هیچ مقصدی نمی‌رود.", text)

    async def test_hold_priority_quiet_hours_and_digest(self):
        await self.chans(dests=2)
        self.clock(23, 30)
        kn.put(self.state.settings, "hold", 60)
        kn.put(self.src(), "prio", 8)
        kn.put(self.dst(DST), "quiet", "23:00-07:00")
        kn.put(self.dst(DST2), "digest", 3600)
        text = await self.cmd("/check " + NEWS)
        self.assertIn("⏳ اول 1 دقیقه نگه داشته می‌شود", text)
        self.assertIn("اولویتِ این مبدأ: 8", text)
        self.assertIn("🌙 الان ساعتِ خاموشیِ این کانال است؛ 7 ساعت و 30 دقیقه دیگر", text)
        self.assertIn("📰 جدا نمی‌رود؛ در خلاصهٔ هر 1 ساعت می‌آید.", text)

    async def test_the_review_delay(self):
        await self.chans()
        kn.put(self.dst(), "review", 3600)
        text = await self.cmd("/check " + NEWS)
        self.assertIn("🕘 با 1 ساعت تأخیر در «زمان‌بندی‌شده‌ها»ی کانال می‌ماند.", text)

    async def test_the_pace_of_a_destination(self):
        await self.chans()
        kn.put(self.dst(), "rate", 30)
        text = await self.cmd("/check " + NEWS)
        self.assertIn("⏱ فاصلهٔ دو پست در این کانال 2 دقیقه است.", text)
        self.g._brake[DST] = (time.monotonic() + 600, 2)
        self.assertIn("🐢", await self.cmd("/check " + NEWS))

    async def test_posts_that_wait_in_front_of_it(self):
        await self.chans()
        opened = self.gate(DST, first_only=True)
        await self.post("خبر یک", wait=False)
        self.assertTrue(await self.until(self.busy))
        text = await self.cmd("/check " + NEWS)
        self.assertIn("صف: 1 پست جلوتر از این است.", text)
        opened.set()
        await self.drain()

    async def test_a_story_that_is_held_back_already(self):
        await self.chans(sources=2)
        kn.put(self.state.settings, "hold", 300)
        await self.post(STORY, chat=SRC, wait=False)
        await self.routed()
        self.assertEqual(len(self.g._held), 1)
        text = await self.cmd("/check @src2 " + STORY_LONGER)
        self.assertIn("⏳ همین خبر (یا مشابهش) از «Source» الان در حالتِ نگه‌داری است", text)
        self.assertEqual(len(self.g._held), 1)                      # looking did not touch it

    async def test_the_final_text_of_a_copy(self):
        await self.chans(dests=2)
        kn.put(self.dst(DST), "mode", "copy")
        kn.put(self.dst(DST), "footer", "📢 @mychannel")
        kn.put(self.dst(DST2), "mode", "copy")
        self.state.rewrites.append(("دلار", "دلار آمریکا"))
        text = await self.cmd("/check " + NEWS)
        self.assertIn("✍️ متنِ نهایی در مقصدِ 1 (کپی):", text)
        self.assertIn("با افزایش قیمت همراه شد", text)
        self.assertIn("دلار آمریکا امروز", text)                    # the rewrite rule was applied
        self.assertIn("📢 @mychannel", text)
        self.assertIn("✍️ متنِ نهایی در مقصدِ 2 (کپی):", text)       # a second one: it has no footer
        self.assertEqual(text.count("📢 @mychannel"), 1)

    async def test_the_final_text_is_shown_once_for_equal_destinations(self):
        await self.chans(dests=2)
        await self.cmd("/mode copy")
        text = await self.cmd("/check " + NEWS)
        self.assertEqual(text.count("✍️ متنِ نهایی"), 1)
        self.assertIn("مقصدِ 1 و 2 (کپی)", text)

    async def test_a_post_with_nothing_left_after_the_rules(self):
        await self.chans()
        kn.put(self.dst(), "mode", "copy")
        self.state.strips.append("فقط این خط")
        text = await self.cmd("/check فقط این خط")
        self.assertIn("چیزی از متن نمی‌ماند", text)

    async def test_a_forward_destination_is_told_what_does_not_apply(self):
        await self.chans(dests=2)
        kn.put(self.dst(DST), "mode", "copy")
        self.state.rewrites.append(("دلار", "دلار آمریکا"))
        text = await self.cmd("/check " + NEWS)
        self.assertIn("در مقصدهای «فوروارد» امضا، قانون‌های متنی و پاک‌سازی کار نمی‌کنند", text)
        await self.cmd("/dstset @dst2 mode copy")
        self.assertNotIn("در مقصدهای «فوروارد»", await self.cmd("/check " + NEWS))

    async def test_a_long_text_is_cut(self):
        await self.chans()
        kn.put(self.dst(), "mode", "copy")
        text = await self.cmd("/check " + "کلمه " * 400)
        self.assertIn("…", text)
        self.assertLess(len(text), 2500)

    async def test_a_poll_is_forwarded_not_copied(self):
        await self.chans()
        kn.put(self.dst(), "mode", "copy")
        poll = Msg("", sender=None, chat=SRC, media=types.MessageMediaPoll())
        self.client.add_msg(poll)
        text = await self.cmd(f"/check https://t.me/src/{poll.id}")
        self.assertIn("✅ می‌رود", text)
        self.assertNotIn("✍️ متنِ نهایی", text)

    async def test_nothing_is_changed_by_any_of_it(self):
        await self.chans(sources=2, dests=2)
        kn.put(self.dst(DST), "mode", "copy")
        await self.post(NEWS, chat=SRC)
        m = Msg(OTHER, sender=None, chat=SRC)
        self.client.add_msg(m)
        before = self.snapshot()
        for line in ("/check @src " + OTHER, "/check @src " + NEWS, f"/check https://t.me/src/{m.id}",
                     "/check @src2 " + STORY, "/check"):
            await self.cmd(line)
        await self.reply_to("/check", from_source(THIRD))
        self.assertEqual(self.snapshot()[:2], before[:2])
        self.assertEqual(self.snapshot()[3:], before[3:])
        self.assertEqual(len(self.fwd()) + len(self.copies()), 2)

    async def test_the_persian_names(self):
        await self.chans()
        for name in ("چک", "چک‌پست", "بررسی‌پست"):
            self.assertIn("✅ می‌رود", await self.cmd(f"/{name} {NEWS}"), name)
        self.assertIn("✅ می‌رود", await self.cmd(f"!چک {NEWS}"))


# ============================================================================================ /daily
class DailyTests(IBase):
    async def test_a_quiet_day(self):
        await self.chans()
        text = await self.cmd("/daily")
        self.assertIn("📋 گزارشِ روز", text)
        self.assertIn("امروز هنوز پستی از مبدأها نرسیده است", text)
        self.assertIn("ارسالِ خودکار خاموش است", text)

    async def test_a_day_with_posts(self):
        await self.chans(sources=2, dests=2)
        await self.post(NEWS, chat=SRC)
        await self.post(NEWS, chat=SRC2)
        await self.post(OTHER, chat=SRC)
        text = await self.cmd("/daily")
        self.assertIn("📥 از مبدأها 3 پست آمد؛ 📤 4 بار به مقصدها فرستاده شد.", text)
        self.assertIn("♻️ تکراری 2", text)
        self.assertIn("• Source: آمد 2 | رفت 2", text)
        self.assertIn("• Source 2: آمد 1 | تکراری 1", text)
        self.assertIn("• Dest: فرستاده شد 2 | تکراری 1", text)

    async def test_stopped_posts_are_added_up(self):
        await self.chans(sources=2)
        self.state.skips.append("فوتبال")
        await self.cmd("/mute @src2 1h")
        await self.post(OTHER, chat=SRC)                            # a forbidden word
        await self.post(NEWS, chat=SRC2)                            # a muted source
        await self.post(THIRD, chat=SRC)
        text = await self.cmd("/daily")
        self.assertIn("📥 از مبدأها 3 پست آمد؛ 📤 1 بار به مقصدها فرستاده شد.", text)
        self.assertIn("⏭ فیلتر 1", text)
        self.assertIn("🔕 سکوت 1", text)

    async def test_the_busiest_sources_come_first_and_only_some_are_named(self):
        await self.chans()
        for i in range(insight.REPORT_LINES + 3):
            self.g._stat("s", 5000 + i, "in")                       # channels that are not even registered now
        for _ in range(3):
            self.g._stat("s", SRC, "in")
        text = await self.cmd("/daily")
        self.assertIn("• Source: آمد 3", text)
        self.assertEqual(text.count("\n• "), 1)                     # the ones the bot no longer has are not named

    async def test_the_notes(self):
        await self.chans(sources=2)
        await self.post(NEWS)
        self.state.settings["paused"] = True
        kn.put(self.state.settings, "dry", True)
        await self.cmd("/mute @src2 1h")
        self.g._brake[DST] = (time.monotonic() + 600, 2)
        self.g._silent_told.add(SRC)
        day = self.g._fill_day(self.g._now())
        self.state.fills[1] = {"src": SRC, "dst": DST, "state": "run", "day": day, "day_n": 12}
        self.state.fills[2] = {"src": SRC, "dst": DST2, "state": "pause"}
        self.state.fills[3] = {"src": SRC, "dst": DST2, "state": "run", "day": "1999-01-01", "day_n": 50}
        text = await self.cmd("/daily")
        self.assertIn("نکته‌ها:", text)
        self.assertIn("• ⏸ انتشار متوقف است (/resume)", text)
        self.assertIn("• 🧪 حالتِ آزمایشی روشن است", text)
        self.assertIn("• 🔕", text)
        self.assertIn("Source 2", text)
        self.assertIn("• 🐢 «Dest» به‌خاطر محدودیتِ تلگرام 2 برابر آهسته است", text)
        self.assertIn("• 🤫 «Source» ساکت است", text)
        self.assertIn("• 📦 پر کردن #1: امروز 12 پست", text)
        self.assertIn("• ⏸ پر کردن #2 متوقف است", text)
        self.assertNotIn("#3", text)                                # yesterday's count is not today's

    async def test_waiting_posts_are_a_note(self):
        await self.chans()
        opened = self.gate(DST, first_only=True)
        await self.post("خبر یک", wait=False)
        self.assertTrue(await self.until(self.busy))
        self.assertIn("• ⏳ 1 پست هنوز منتظر است", await self.cmd("/daily"))
        opened.set()
        await self.drain()
        self.assertNotIn("منتظر است", await self.cmd("/daily"))

    async def test_no_notes_on_a_good_day(self):
        await self.chans()
        await self.post(NEWS)
        self.assertNotIn("نکته‌ها", await self.cmd("/daily"))

    async def test_the_time_of_the_nightly_report_is_set_here(self):
        await self.chans()
        self.assertIn("✅", await self.cmd("/daily 21:30"))
        self.assertEqual(kn.get(self.state.settings, "report"), "21:30")
        text = await self.cmd("/daily")
        self.assertIn("هر شب ساعت 21:30 (به وقتِ Asia/Tehran) برایت می‌فرستمش", text)
        self.assertIn("✅", await self.cmd("/daily off"))
        self.assertFalse(kn.effective("report", self.state.settings))
        self.assertIn("ارسالِ خودکار خاموش است", await self.cmd("/daily"))

    async def test_a_wrong_time_is_explained(self):
        text = await self.cmd("/daily 25:00")
        self.assertIn("❌", text)
        self.assertFalse(kn.effective("report", self.state.settings))

    async def test_it_is_the_same_setting_as_set_report(self):
        await self.cmd("/set report 20:15")
        self.assertIn("20:15", await self.cmd("/daily"))
        await self.cmd("/daily 22:00")
        self.assertEqual(kn.get(self.state.settings, "report"), "22:00")

    async def test_the_persian_names(self):
        await self.chans()
        for name in ("گزارش‌روز", "گزارش‌روزانه"):
            self.assertIn("📋 گزارشِ روز", await self.cmd(f"/{name}"), name)


class ReportTickTests(IBase):
    async def tick(self):
        await self.g._report_tick(self.g._now())

    def reports(self):
        return [s for s in self.client.sent if s.chat == OWNER and "📋 گزارشِ روز" in s.text]

    async def test_the_report_comes_once_a_day_at_its_time(self):
        await self.chans()
        await self.post(NEWS)
        kn.put(self.state.settings, "report", "21:00")
        self.clock(20, 59)
        await self.tick()
        self.assertEqual(self.reports(), [])                        # not yet
        self.clock(21, 0)
        await self.tick()
        self.assertEqual(len(self.reports()), 1)
        self.assertIn("📥 از مبدأها 1 پست آمد", self.reports()[0].text)
        self.assertTrue(self.reports()[0].kw.get("silent"))         # without a sound
        self.clock(21, 1)
        await self.tick()
        self.clock(23, 59)
        await self.tick()
        self.assertEqual(len(self.reports()), 1)                    # once
        self.assertEqual(self.state.settings["report_day"], "2026-12-03")
        self.clock(21, 0, day=4)                                    # tomorrow again
        await self.tick()
        self.assertEqual(len(self.reports()), 2)

    async def test_it_is_still_sent_when_the_bot_was_asleep_for_a_while(self):
        kn.put(self.state.settings, "report", "10:00")
        self.clock(12, 59)                                          # 2 h 59 min late
        await self.tick()
        self.assertEqual(len(self.reports()), 1)

    async def test_it_is_skipped_when_it_is_far_too_late(self):
        kn.put(self.state.settings, "report", "10:00")
        self.clock(13, 1)                                           # more than 3 hours late
        await self.tick()
        self.assertEqual(self.reports(), [])
        self.assertNotIn("report_day", self.state.settings)

    async def test_nothing_without_the_setting(self):
        self.clock(21, 30)
        await self.tick()
        self.assertEqual(self.reports(), [])
        kn.put(self.state.settings, "report", "21:00")
        kn.put(self.state.settings, "report", None)
        await self.tick()
        self.assertEqual(self.reports(), [])

    async def test_the_clock_follows_the_time_zone_of_the_bot(self):
        kn.put(self.state.settings, "report", "21:00")
        self.state.settings["tz"] = "UTC"                           # what /tz UTC does
        self.g._now = lambda: at_utc(20, 59)
        await self.tick()
        self.assertEqual(self.reports(), [])                        # 20:59 in UTC (it is 00:29 in Tehran)
        self.g._now = lambda: at_utc(21, 0)
        await self.tick()
        self.assertEqual(len(self.reports()), 1)
        self.assertEqual(self.state.settings["report_day"], "2026-12-03")

    async def test_the_maintenance_of_every_minute_sends_it(self):
        await self.chans()
        kn.put(self.state.settings, "report", "21:00")
        self.clock(21, 5)
        await self.g._maintain_delivery()
        self.assertEqual(len(self.reports()), 1)

    async def test_the_day_is_saved_with_the_state(self):
        kn.put(self.state.settings, "report", "21:00")
        self.clock(21, 5)
        await self.tick()
        copy = State(json.loads(self.state.to_json()))
        self.assertEqual(copy.settings["report_day"], "2026-12-03")        # a restart does not repeat it

    async def test_a_report_is_sent_even_when_publishing_is_paused(self):
        await self.chans()
        self.state.settings["paused"] = True
        kn.put(self.state.settings, "report", "21:00")
        self.clock(21, 5)
        await self.tick()
        self.assertIn("⏸ انتشار متوقف است", self.reports()[0].text)


def at_utc(hour, minute=0, day=3):
    from datetime import datetime, timezone
    return datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc).timestamp()


# ============================================================================= /backup and /restore
class BackupTests(IBase):
    def last_backup(self):
        peer, f, kw = self.client.files[-1]
        return peer, f.name, json.loads(f.getvalue().decode("utf-8")), kw

    async def test_the_backup_is_a_file_with_everything(self):
        await self.chans(dests=2)
        kn.put(self.state.settings, "hold", 90)
        kn.put(self.dst(), "mode", "copy")
        self.state.rewrites.append(("دلار", "دلار آمریکا"))
        self.state.skips.append("تبلیغ")
        reply = await self.cmd("/backup")
        self.assertEqual(reply, "")                                 # the file is the answer
        peer, name, data, kw = self.last_backup()
        self.assertEqual(peer, OWNER)
        self.assertRegex(name, r"^groupguard-backup-\d{4}-\d\d-\d\d-\d{4}\.json$")
        self.assertNotEqual(name, "groupguard_state.json")           # never mistaken for the real state file
        self.assertTrue(kw.get("force_document"))
        self.assertEqual(data, json.loads(self.state.to_json()))
        self.assertEqual(data["settings"]["o"]["hold"], 90)
        self.assertIn("مبدأ 1 | مقصد 2", kw["caption"])
        self.assertIn("/restore", kw["caption"])

    async def test_a_backup_can_be_loaded_as_a_state(self):
        await self.chans(dests=2)
        await self.cmd("/backup")
        _, _, data, _ = self.last_backup()
        loaded = State(data)
        self.assertEqual(loaded.to_dict(), self.state.to_dict())

    async def test_when_the_file_cannot_be_sent(self):
        async def broken(*a, **k):
            raise RuntimeError("no")
        self.client.send_file = broken
        self.assertIn("❌ نتوانستم فایل را بفرستم", await self.cmd("/backup"))

    async def test_only_the_owner(self):
        await self.chans()
        before = len(self.client.files)
        await self.cmd("/backup", sender=111)
        self.assertEqual(len(self.client.files), before)

    async def test_the_persian_names(self):
        await self.chans()
        for name in ("پشتیبان", "بکاپ"):
            before = len(self.client.files)
            await self.cmd(f"/{name}")
            self.assertEqual(len(self.client.files), before + 1, name)


class RestoreTests(IBase):
    async def backup(self):
        await self.cmd("/backup")
        return self.client.files[-1][1].getvalue()

    def world(self):
        """A true snapshot of the state (as a file would keep it), not a view that changes with the state."""
        return json.loads(json.dumps(self.state.to_dict()))

    async def test_without_a_file_it_explains(self):
        text = await self.cmd("/restore")
        self.assertIn("/restore yes", text)
        self.assertIn("در جوابِ همان فایل", text)

    async def test_the_file_is_looked_at_before_anything_changes(self):
        await self.chans()
        data = await self.backup()
        self.state.add_target(DST2, {"title": "Dest 2", "username": "dst2", "hash": 3})
        before = self.world()
        text = await self.reply_to("/restore", file_msg(data))
        self.assertIn("این فایل پشتیبانِ ربات است", text)
        self.assertIn("داخلِ فایل:  مبدأ 1 | مقصد 1", text)
        self.assertIn("الان:           مبدأ 1 | مقصد 2", text)
        self.assertIn("/restore yes", text)
        self.assertIn("/restore no", text)
        self.assertEqual(self.world(), before)                      # nothing yet
        self.assertIsNotNone(self.g._restore_pending)

    async def test_the_command_may_be_the_caption_of_the_file(self):
        await self.chans()
        data = await self.backup()
        m = file_msg(data, "/restore")
        self.client.add_msg(m)
        ev = Ev(self.client, m, "private")
        await self.g.on_message(ev)
        self.assertIn("این فایل پشتیبانِ ربات است", "\n".join(ev.replies))

    async def test_yes_puts_the_backup_in_after_sending_a_safety_copy(self):
        await self.chans()
        kn.put(self.state.settings, "hold", 90)
        data = await self.backup()
        old = self.world()
        self.state.add_target(DST2, {"title": "Dest 2", "username": "dst2", "hash": 3})
        kn.put(self.state.settings, "hold", 5)
        self.state.rewrites.append(("الف", "ب"))
        self.state.settings["cur"] = {str(SRC): 77}
        current = self.world()
        await self.reply_to("/restore", file_msg(data))
        files_before = len(self.client.files)
        text = await self.cmd("/restore yes")
        self.assertIn("✅ بازیابی شد", text)
        self.assertEqual(len(self.client.files), files_before + 1)    # the safety copy went first
        safety = json.loads(self.client.files[-1][1].getvalue().decode("utf-8"))
        self.assertEqual(safety, current)                           # ... and it is the state before the restore
        self.assertIn("پشیمان", self.client.files[-1][2]["caption"])
        self.assertEqual(list(self.state.targets), [DST])
        self.assertEqual(kn.get(self.state.settings, "hold"), 90)
        self.assertEqual(self.state.rewrites, [])
        self.assertIsNone(self.state.settings.get("cur"))            # the sources start from now again
        self.assertIsNone(self.g._restore_pending)
        for k in ("sources", "targets", "groups", "admins", "bots", "rewrites", "strips", "skips"):
            self.assertEqual(self.world()[k], old[k], k)

    async def test_the_places_and_the_waiting_notes_of_a_backup_are_not_put_back(self):
        await self.chans()
        self.state.settings["cur"] = {str(SRC): 77}
        self.state.settings["floor"] = {str(SRC): 70}
        data = await self.backup()
        saved = json.loads(data.decode("utf-8"))["settings"]
        self.assertEqual(saved["cur"], {str(SRC): 77})                    # the file is a plain copy of the state ...
        self.assertEqual(saved["floor"], {str(SRC): 70})
        await self.reply_to("/restore", file_msg(data))
        text = await self.cmd("/restore yes")
        self.assertIn("✅ بازیابی شد", text)
        self.assertNotIn("cur", self.state.settings)                      # ... but old places would pour old posts out
        self.assertNotIn("floor", self.state.settings)

    async def test_the_state_object_and_its_saving_stay_connected(self):
        await self.chans()
        data = await self.backup()
        state = self.state
        self.g._dirty.clear()
        await self.reply_to("/restore", file_msg(data))
        await self.cmd("/restore yes")
        self.assertIs(self.g.state, state)
        self.assertTrue(self.g._dirty.is_set())                     # it will be written to Saved Messages
        self.g._dirty.clear()
        self.state.touch()
        self.assertTrue(self.g._dirty.is_set())

    async def test_the_bot_works_with_what_was_restored(self):
        await self.chans(dests=2)
        data = await self.backup()
        await self.cmd("/rmdst @dst2")
        await self.post(NEWS)
        self.assertEqual(len(self.fwd(DST2)), 0)
        await self.reply_to("/restore", file_msg(data))
        await self.cmd("/restore yes")
        await self.post(OTHER)
        self.assertEqual(len(self.fwd(DST2)), 1)                    # the destination is back
        self.assertEqual(len(self.fwd(DST)), 2)

    async def test_waiting_posts_are_dropped(self):
        await self.chans(dests=2)
        data = await self.backup()
        opened = self.gate(DST, first_only=True)
        await self.post("خبر یک", wait=False)
        self.assertTrue(await self.until(self.busy))
        await self.post("خبر دو", wait=False)
        await self.routed()
        self.assertGreater(self.g.pending_count(), 0)
        await self.reply_to("/restore", file_msg(data))
        text = await self.cmd("/restore yes")
        self.assertIn("پست‌هایی که منتظر بودند دور ریخته شد", text)
        self.assertEqual(self.g.pending_count() - (1 if self.busy() else 0), 0)
        opened.set()
        await self.drain()

    async def test_nothing_waits_when_nothing_waited(self):
        await self.chans()
        data = await self.backup()
        await self.reply_to("/restore", file_msg(data))
        self.assertIn("هیچ پستی منتظر نبود", await self.cmd("/restore yes"))

    async def test_a_destination_that_is_gone_is_forgotten(self):
        await self.chans(dests=2)
        data = await self.backup()
        await self.cmd("/rmdst @dst2")
        await self.post(NEWS)
        # the backup does not know DST2 any more after this restore: use a backup without it
        await self.reply_to("/restore", file_msg(json.dumps({k: v for k, v in json.loads(data).items()
                                                             if k != "targets"}).encode()))
        await self.cmd("/restore yes")
        self.assertEqual(self.state.targets, {})
        self.assertFalse([k for k in self.g._mem.times if k[0] == DST])

    async def test_a_paused_backup_says_how_to_go_on(self):
        await self.chans()
        self.state.settings["paused"] = True
        data = await self.backup()
        self.state.settings["paused"] = False
        await self.reply_to("/restore", file_msg(data))
        pending = await self.cmd("/restore no")
        self.assertIn("لغو شد", pending)
        text = await self.reply_to("/restore", file_msg(data))
        self.assertIn("انتشار متوقف بود", text)
        self.assertIn("/resume", await self.cmd("/restore yes"))

    async def test_timers_are_mentioned(self):
        await self.chans()
        self.state.schedules[1] = {"title": "t", "chan": SRC}
        data = await self.backup()
        await self.reply_to("/restore", file_msg(data))
        self.assertIn("تایمرهای هفتگی", await self.cmd("/restore yes"))

    async def test_no_cancels(self):
        await self.chans()
        data = await self.backup()
        before = self.world()
        await self.reply_to("/restore", file_msg(data))
        self.assertIn("لغو شد", await self.cmd("/restore no"))
        self.assertIn("چیزی برای تأیید نیست", await self.cmd("/restore yes"))
        self.assertEqual(self.world(), before)
        self.assertIn("چیزی برای لغو نبود", await self.cmd("/restore no"))

    async def test_yes_without_a_file(self):
        self.assertIn("چیزی برای تأیید نیست", await self.cmd("/restore yes"))

    async def test_the_confirmation_expires(self):
        await self.chans()
        data = await self.backup()
        await self.reply_to("/restore", file_msg(data))
        obj, _ = self.g._restore_pending
        self.g._restore_pending = (obj, time.monotonic() - 1)
        before = self.world()
        self.assertIn("چیزی برای تأیید نیست", await self.cmd("/restore yes"))
        self.assertEqual(self.world(), before)

    async def test_the_persian_words_work_too(self):
        await self.chans()
        data = await self.backup()
        self.state.add_target(DST2, {"title": "Dest 2", "username": "dst2", "hash": 3})
        text = await self.reply_to("/بازیابی", file_msg(data))
        self.assertIn("این فایل پشتیبانِ ربات است", text)
        self.assertIn("✅ بازیابی شد", await self.cmd("/بازیابی بله"))
        self.assertEqual(list(self.state.targets), [DST])

    async def test_a_second_file_replaces_the_first(self):
        await self.chans()
        first = await self.backup()
        self.state.add_target(DST2, {"title": "Dest 2", "username": "dst2", "hash": 3})
        second = await self.backup()
        await self.reply_to("/restore", file_msg(first))
        await self.reply_to("/restore", file_msg(second))
        await self.cmd("/restore yes")
        self.assertEqual(sorted(self.state.targets), sorted([DST, DST2]))

    async def test_the_safety_copy_must_go_or_nothing_changes(self):
        await self.chans()
        data = await self.backup()
        self.state.add_target(DST2, {"title": "Dest 2", "username": "dst2", "hash": 3})
        await self.reply_to("/restore", file_msg(data))

        async def broken(*a, **k):
            raise RuntimeError("no")
        self.client.send_file = broken
        before = self.world()
        text = await self.cmd("/restore yes")
        self.assertIn("بازیابی را انجام ندادم", text)
        self.assertEqual(self.world(), before)
        self.assertIsNotNone(self.g._restore_pending)               # can be tried again

    async def test_bad_files(self):
        await self.chans()
        good = json.loads(await self.backup())
        cases = {
            "empty": (b"", "فایل خالی"),
            "not json": (b"hello, this is not json", "خوانده نشد"),
            "a list": (b"[1, 2, 3]", "پشتیبانِ GroupGuard نیست"),
            "another json": (json.dumps({"a": 1}).encode(), "پشتیبانِ GroupGuard نیست"),
            "from the future": (json.dumps(dict(good, v=SCHEMA_VERSION + 5)).encode(), "نسخهٔ جدیدتری"),
            "a section of a wrong shape": (json.dumps(dict(good, sources=[1])).encode(), "محتوای فایل درست نیست"),
            "a list of a wrong shape": (json.dumps(dict(good, skips={})).encode(), "محتوای فایل درست نیست"),
            "not utf-8": (b"\xff\xfe\x00{", "خوانده نشد"),
        }
        before = self.world()
        for name, (blob, word) in cases.items():
            text = await self.reply_to("/restore", file_msg(blob))
            self.assertIn("❌", text, name)
            self.assertIn(word, text, name)
        self.assertIsNone(self.g._restore_pending)
        self.assertEqual(self.world(), before)

    async def test_a_file_that_loads_but_is_broken_inside(self):
        await self.chans()
        good = json.loads(await self.backup())
        bad = dict(good, sources={"x": 1})                          # a source must be a dict
        text = await self.reply_to("/restore", file_msg(json.dumps(bad).encode()))
        self.assertIn("❌", text)
        self.assertIsNone(self.g._restore_pending)

    async def test_a_big_file_is_not_read(self):
        await self.chans()
        data = await self.backup()
        big = file_msg(data)
        big.file = SimpleNamespace(size=insight.BACKUP_MAX + 1)
        text = await self.reply_to("/restore", big)
        self.assertIn("خیلی بزرگ", text)
        with mock.patch.object(insight, "BACKUP_MAX", 10):
            text = await self.reply_to("/restore", file_msg(data))
        self.assertIn("خیلی بزرگ", text)

    async def test_a_file_that_cannot_be_downloaded(self):
        await self.chans()
        data = await self.backup()
        m = file_msg(data)

        async def broken(file=None):
            raise RuntimeError("no")
        m.download_media = broken
        self.assertIn("❌ نتوانستم فایل را بگیرم", await self.reply_to("/restore", m))

    async def test_a_message_that_is_not_a_file(self):
        await self.chans()
        text = await self.reply_to("/restore", Msg("فقط یک متن", sender=OWNER, chat=OWNER))
        self.assertIn("/restore yes", text)                         # the usage

    async def test_an_old_backup_still_loads(self):
        await self.chans()
        old = {"sources": {str(SRC): {"title": "Old Source", "username": "old", "hash": 1}},
               "targets": {str(DST): {"title": "Old Dest", "username": "oldd", "hash": 2}}}
        text = await self.reply_to("/restore", file_msg(json.dumps(old).encode()))
        self.assertIn("مبدأ 1 | مقصد 1", text)
        await self.cmd("/restore yes")
        self.assertEqual(self.state.sources[SRC]["title"], "Old Source")
        await self.post(NEWS)
        self.assertEqual(len(self.fwd(DST)), 1)

    async def test_only_the_owner(self):
        await self.chans()
        data = await self.backup()
        m = file_msg(data)
        m.sender_id = 111
        self.client.add_msg(m)
        _, ev = await self.private_msg("/restore", sender=111, reply_to=m)
        self.assertEqual(ev.replies, [])
        self.assertIsNone(self.g._restore_pending)


# ========================================================================================= /status
class StatusTests(IBase):
    async def test_todays_numbers(self):
        await self.chans(sources=2)
        await self.post(NEWS, chat=SRC)
        await self.post(NEWS, chat=SRC2)
        text = await self.cmd("/status")
        self.assertIn("• امروز: 2 پست آمد؛ 1 بار فرستاده شد، 1 تکراری (/stats)", text)

    async def test_nothing_about_a_day_without_posts(self):
        await self.chans()
        self.assertNotIn("• امروز:", await self.cmd("/status"))

    async def test_the_polling_and_the_report(self):
        await self.chans()
        text = await self.cmd("/status")
        self.assertIn("پایشِ مبدأها: فقط یک‌بار بعد از روشن‌شدن | گزارشِ روزانه: خاموش", text)
        await self.cmd("/set report 21:00")
        await self.cmd("/set poll off")
        text = await self.cmd("/status")
        self.assertIn("پایشِ مبدأها: فقط یک‌بار بعد از روشن‌شدن | گزارشِ روزانه: 21:00", text)

    async def test_waiting_posts_mutes_dry_run_and_the_brake(self):
        await self.chans(dests=2)
        opened = self.gate(DST, first_only=True)
        await self.post("خبر یک", wait=False)
        self.assertTrue(await self.until(self.busy))
        await self.post("خبر دو", wait=False)
        await self.routed()
        await self.cmd("/mute @dst2 1h")
        kn.put(self.state.settings, "dry", True)
        self.g._brake[DST] = (time.monotonic() + 600, 2)
        text = await self.cmd("/status")
        self.assertIn("• منتظر: 2 پست (صفِ مقصدها 2)", text)
        self.assertIn("• 🔕 در سکوت: 1 کانال (/mute)", text)
        self.assertIn("• 🧪 حالتِ آزمایشی روشن است", text)
        self.assertIn("• 🐢 1 مقصد بعد از محدودیتِ تلگرام آهسته‌تر می‌فرستد", text)
        opened.set()
        await self.drain()


# ============================================================================== the names of the commands
class NamesTests(IBase):
    async def test_no_word_belongs_to_two_commands(self):
        seen = {}
        for name, words in commands.ALIASES.items():
            for w in words:
                key = commands.norm(w)
                self.assertNotIn(key, seen, f"«{w}» is used by {seen.get(key)} and {name}")
                seen[key] = name

    async def test_the_new_commands_are_known_by_both_names(self):
        for name, words in (("why", ("why", "چرا", "دلیل")), ("stats", ("stats", "آمار")),
                            ("check", ("check", "چک", "چک‌پست", "بررسی‌پست")),
                            ("daily", ("daily", "گزارش‌روز", "گزارش‌روزانه")),
                            ("backup", ("backup", "پشتیبان", "بکاپ")),
                            ("restore", ("restore", "بازیابی", "بازگردانی"))):
            for w in words:
                for mark in ("/", "!"):
                    cmd = commands.parse(f"{mark}{w}")
                    self.assertIsNotNone(cmd, w)
                    self.assertEqual(cmd.name, name, w)

    async def test_the_fill_additions(self):
        for text, name in (("/fillpreview 1", "fillpreview"), ("/fillhours 1 23:00-07:00", "fillhours"),
                           ("!پیش‌نمایش پر کردن 1", "fillpreview"), ("!ساعت پر کردن 1 خاموش", "fillhours")):
            cmd = commands.parse(text)
            self.assertIsNotNone(cmd, text)
            self.assertEqual(cmd.name, name, text)

    async def test_every_new_command_has_a_handler(self):
        for name in ("why", "stats", "check", "daily", "backup", "restore", "fillpreview", "fillhours"):
            self.assertIn(name, self.g._owner_handlers, name)


# ================================================================================ the help pages
class HelpTests(IBase):
    NEW = {"v6": ("جدید", "تازه", "v6", "new", "queue", "صف"),
           "settings": ("تنظیمات", "تنظیم", "settings", "set", "mute", "سکوت"),
           "tools": ("ابزار", "ابزارها", "tools", "why", "چرا", "stats", "آمار", "check", "چک", "daily",
                     "backup", "پشتیبان", "restore", "بازیابی")}

    async def test_the_main_page_lists_the_new_pages(self):
        for word in ("/help جدید", "/help تنظیمات", "/help ابزار"):
            self.assertIn(word, texts.HELP_OWNER, word)
        self.assertLessEqual(len(texts.chunk(texts.HELP_OWNER)), 2)

    async def test_every_new_page_is_found_by_its_words_and_sent_whole(self):
        for key, words in self.NEW.items():
            for word in words:
                self.assertIs(texts.help_topic(word), texts.HELP_TOPICS[key], word)
        for word, page in (("جدید", texts.HELP_V6), ("تنظیمات", texts.HELP_SETTINGS), ("ابزار", texts.HELP_TOOLS)):
            self.assertEqual(await self.cmd(f"/help {word}"), page, word)

    async def test_the_old_topics_still_have_their_words(self):
        for word, key in (("ادمین", "admin"), ("فوروارد", "forward"), ("ربات‌ها", "bots"), ("پرکردن", "fill"),
                          ("تایمر", "timer"), ("امنیت", "security"), ("دستورها", "commands"), ("مشکل", "problems")):
            self.assertIs(texts.help_topic(word), texts.HELP_TOPICS[key], word)

    async def test_no_page_names_a_command_that_does_not_exist(self):
        pages = {"owner": texts.HELP_OWNER, **texts.HELP_TOPICS}
        for name, page in pages.items():
            for word in re.findall(r"(?<![\w/:.])/([A-Za-z]+)\b", page):
                cmd = commands.parse("/" + word)
                self.assertIsNotNone(cmd, f"{name}: /{word}")
                if name != "security":                                    # (the group page names group commands)
                    self.assertIn(cmd.name, self.g._owner_handlers, f"{name}: /{word}")

    async def test_the_settings_page_names_every_setting_with_the_right_places(self):
        page = texts.HELP_SETTINGS
        for knob in kn.KNOBS:
            self.assertRegex(page, rf"(?<![A-Za-z]){knob.name}(?![A-Za-z])", knob.name)
        places = {"g": "کلی", "s": "مبدأ", "d": "مقصد"}
        found = re.findall(r"(?<![A-Za-z/])([a-z]+) \(([^)]*)\) ←", page)
        self.assertGreater(len(found), 10)
        for name, where in found:
            knob = kn.BY_NAME[name]
            said = {w.strip() for w in where.split("/")}
            self.assertEqual(said, {places[c] for c in knob.scopes}, name)

    async def test_the_settings_page_gives_working_examples(self):
        await self.chans(dests=2)
        for line in ("/set quiet 23:00-07:00", "/dstset @dst quiet off", "/set nokey", "/set poll off", "/set catchup 6h",
                     "/set report 21:00", "/set dry on", "/set dry off", "/srcset @src autocopy off",
                     "/dstset @dst stale 2h", "/dstset @dst rate 60", "/set hold off", "/dstset @dst rules",
                     "/dstset @dst rep قدیم => جدید", "/dstset @dst strip متن", "/mute @dst 2h", "/unmute all",
                     "/mute"):
            text = await self.cmd(line)
            if "nokey" in line:
                self.assertIn("❌", text)
            else:
                self.assertNotIn("❌", text, line)

    async def test_the_tools_page_examples_work(self):
        await self.chans()
        m = Msg("یک پست برای امتحان " * 3, sender=None, chat=SRC)
        self.client.add_msg(m)
        for line in ("/why", "/why 40", "/why @src", "/why تکراری", "/stats", "/stats 7", "/stats @src",
                     f"/check https://t.me/src/{m.id}", f"/check @src {m.id}", "/check @src متنِ پست",
                     "/daily", "/daily 21:00", "/daily off"):
            self.assertNotIn("❌", await self.cmd(line), line)
        await self.cmd("/backup")
        self.assertEqual(len(self.client.files), 1)

    async def test_the_fill_page_knows_the_new_commands_and_the_tip(self):
        page = texts.HELP_FILL
        for word in ("/fillpreview @کانال_قدیمی @کانال_جدید", "/fillpreview 1", "/fillhours 1 23:00-07:00",
                     "/fillhours all", "!پیش‌نمایش پر کردن", "!ساعت پر کردن", "اکانتِ جدا", "ریسک"):
            self.assertIn(word, page, word)
        self.assertEqual(await self.cmd("/help پرکردن"), page)

    async def test_the_list_of_commands_has_every_new_command(self):
        for word in ("/set", "/srcset", "/dstset", "/mute", "/unmute", "/why", "/stats", "/check", "/daily",
                     "/backup", "/restore", "/fillpreview", "/fillhours"):
            self.assertIn(word, texts.HELP_COMMANDS, word)

    async def test_the_troubleshooting_page_points_to_the_tools(self):
        page = texts.HELP_PROBLEMS
        for word in ("/why", "/check", "/stats @مبدأ", "/stats @مقصد", "/dstset @مقصد stale 2h", "/help ابزار",
                     "/help تنظیمات"):
            self.assertIn(word, page, word)

    async def test_the_forward_page_points_to_the_new_pages(self):
        for word in ("/help تنظیمات", "/help ابزار"):
            self.assertIn(word, texts.HELP_FORWARD, word)

    async def test_every_page_is_one_message(self):
        """A page that needs two messages is read in two pieces (and the bot's answer to /help is cut): keep them whole."""
        for name, page in {"owner": texts.HELP_OWNER, **texts.HELP_TOPICS}.items():
            self.assertEqual(len(texts.chunk(page)), 1, name)

    async def test_every_page_fits_into_messages(self):
        for name, page in texts.HELP_TOPICS.items():
            parts = texts.chunk(page)
            self.assertLessEqual(len(parts), 2, name)
            self.assertTrue(all(len(p) <= 4096 for p in parts), name)


# ============================================================================================== exact texts and edges
# (found by mutation testing: the older tests looked for pieces of the answers; these say exactly what is shown)
class HelperEdgeTests(unittest.TestCase):
    def test_clip(self):
        self.assertEqual(insight.clip("abc", 3), "abc")                # exactly the limit stays whole
        self.assertEqual(insight.clip("abcd", 3), "abc…")
        self.assertEqual(insight.clip("ab cd", 3), "ab…")               # no blank before the dots
        self.assertEqual(insight.clip("  abc  "), "abc")
        self.assertEqual(insight.clip(None), "")
        self.assertEqual(insight.clip("x" * insight.SHOW_TEXT), "x" * insight.SHOW_TEXT)
        self.assertEqual(insight.clip("x" * (insight.SHOW_TEXT + 1)), "x" * insight.SHOW_TEXT + "…")

    def test_a_backup_of_exactly_the_biggest_size_is_read(self):
        prefix = b'{"sources": {}, "pad": "'
        data = prefix + b"a" * (insight.BACKUP_MAX - len(prefix) - 2) + b'"}'
        self.assertEqual(len(data), insight.BACKUP_MAX)
        obj, err = insight.read_backup(data)
        self.assertEqual(err, "")
        self.assertIsNotNone(obj)
        obj, err = insight.read_backup(data + b" ")
        self.assertIsNone(obj)
        self.assertIn("خیلی بزرگ", err)

    def test_a_backup_without_a_version_is_an_old_one_and_is_read(self):
        obj, err = insight.read_backup(b'{"sources": {}}')
        self.assertEqual((obj, err), ({"sources": {}}, ""))
        obj, err = insight.read_backup(json.dumps({"v": SCHEMA_VERSION, "sources": {}}).encode())
        self.assertEqual(err, "")
        obj, err = insight.read_backup(json.dumps({"v": SCHEMA_VERSION + 1, "sources": {}}).encode())
        self.assertIsNone(obj)
        self.assertIn("نسخهٔ جدیدتری", err)

    def test_the_post_view_of_check(self):
        fwd = SimpleNamespace(from_id=1, channel_post=2)
        msg = SimpleNamespace(id=7, message="x", fwd_from=fwd)
        view = insight.PostView(msg)
        self.assertEqual((view.id, view.fwd_from, view.message), (7, fwd, "x"))      # as it is by default
        view = insight.PostView(msg, post_id=55)
        self.assertEqual(view.id, 55)                                                  # the id it has in its channel
        view = insight.PostView(msg, own_forward=True)
        self.assertEqual((view.id, view.fwd_from), (7, None))                         # a copy forwarded to the bot
        self.assertEqual(insight.PostView(SimpleNamespace()).id, 0)
        self.assertIsNone(insight.PostView(SimpleNamespace()).fwd_from)

    def test_a_made_up_text_post(self):
        post = insight.text_post("hello")
        self.assertEqual((post.id, post.message, post.out), (0, "hello", False))
        self.assertIsNone(post.media)
        self.assertIsNone(post.fwd_from)
        self.assertIsNone(post.reply_markup)

    def test_counters(self):
        self.assertEqual(insight.counter_line({"out": 3, "dup": 0, "filt": 2}, insight.SRC_COUNTERS), "رفت 3 | فیلتر 2")
        self.assertEqual(insight.counter_line({}, insight.DST_COUNTERS), "")
        self.assertEqual(insight.received({"in": 2, "filt": 1, "mute": 1, "cap": 1, "out": 9, "dup": 4}), 5)
        total = {"out": 1}
        insight.add_counts(total, {"out": 2, "dup": 1})
        self.assertEqual(total, {"out": 3, "dup": 1})


class WhyExactTests(IBase):
    def seed(self, *lines):
        now = self.clock(12, 0)
        for i, line in enumerate(lines):
            self.g._decisions.append((now - 60 * (len(lines) - i), line))

    async def test_the_whole_page(self):
        self.seed("✅ «Source» → «Dest»: «اولی»", "♻️ «Source 2» → «Dest»: «دومی»")
        text = await self.cmd("/why")
        self.assertEqual(text, "\n".join([
            "🧾 2 تصمیمِ آخرِ ربات (تازه‌ترین بالاست)",
            "",
            "11:59  ♻️ «Source 2» → «Dest»: «دومی»",
            "11:58  ✅ «Source» → «Dest»: «اولی»",
            "",
            "بیشتر: /why 40   |   یک کانال: /why @کانال   |   یک کلمه: /why تکراری",
            "✅ رفت  ♻️ تکراری  ⏭ رد شد  🔕 سکوت  ⌛️ کهنه  ⚠️ خطا  🌙 شب  📰 خلاصه  🕘 بازبینی  ⏳ نگه‌داری"]))

    async def test_a_decision_of_another_day_says_the_date(self):
        now = self.clock(12, 0)
        self.g._decisions.append((now - 86400, "✅ «Source» → «Dest»: «دیروز»"))
        text = await self.cmd("/why")
        self.assertIn("12-02 12:00  ✅", text)

    async def test_a_channel_page_has_its_own_header(self):
        await self.chans()
        self.seed("✅ «Source» → «Dest»: «اولی»", "✅ «Other» → «Dest»: «دومی»")
        text = await self.cmd("/why @src")
        self.assertEqual(text.splitlines()[0], "🧾 تصمیم‌های اخیرِ ربات دربارهٔ «Source» (1 از 1)")
        self.assertEqual(len(self.decision_lines(text)), 1)

    async def test_a_channel_without_a_title_is_asked_for_by_its_number(self):
        await self.chans()
        self.src()["title"] = ""
        self.seed("✅ «x» → «Dest»: «اولی»")
        text = await self.cmd("/why @src")
        self.assertEqual(text, f"🧾 در 1 تصمیمِ آخر چیزی دربارهٔ «{SRC}» نیست.")

    async def test_several_words_are_one_phrase_even_when_the_first_is_a_channel(self):
        await self.chans()
        self.seed("✅ «Source» → «Dest»: «اولی»", "♻️ «Source» → «Dest»: «دومی»")
        text = await self.cmd("/why @src تکراری")
        self.assertEqual(text, "🧾 در 2 تصمیمِ آخر چیزی دربارهٔ «@src تکراری» نیست.")
        self.seed("✅ «Source» → «Dest»: «تکراری بودن»")
        text = await self.cmd("/why تکراری بودن")
        self.assertEqual(len(self.decision_lines(text)), 1)

    async def test_a_word_that_is_not_there(self):
        self.seed("✅ «Source» → «Dest»: «اولی»")
        self.assertEqual(await self.cmd("/why چیزی"), "🧾 در 1 تصمیمِ آخر چیزی دربارهٔ «چیزی» نیست.")


class StatsExactTests(IBase):
    DAY = None

    def seed(self, days):
        self.state.settings["stats"] = days

    async def start(self, **kw):
        await self.chans(**kw)
        self.clock(12, 0)
        self.DAY = self.g._today()
        return self.DAY

    async def test_the_whole_page_of_one_day(self):
        day = await self.start(sources=2, dests=2)
        self.seed({day: {"s": {str(SRC): {"in": 3, "out": 2, "dup": 1}}, "d": {str(DST): {"out": 2, "dup": 1}}}})
        text = await self.cmd("/stats")
        self.assertEqual(text, "\n".join([
            f"📊 آمار امروز ({day})",
            "",
            "📥 مبدأها",
            "• Source: آمد 3 | رفت 2 | تکراری 1",
            "• Source 2: پستی نیامد",
            "",
            "📤 مقصدها",
            "• Dest: فرستاده شد 2 | تکراری 1",
            "• Dest 2: چیزی نرفت",
            "",
            "یک کانال: /stats @کانال   |   چند روز: /stats 7   |   چرا؟ /why   |   گزارشِ روز: /daily"]))

    async def test_the_page_of_several_days(self):
        day = await self.start()
        d1, d2 = "2026-12-01", "2026-12-02"
        self.seed({d1: {"s": {str(SRC): {"in": 1, "out": 1}}, "d": {str(DST): {"out": 1}}},
                   d2: {"s": {str(SRC): {"in": 2, "out": 1, "dup": 1}}, "d": {str(DST): {"out": 1, "dup": 1}}}})
        text = await self.cmd("/stats 2")
        self.assertEqual(text, "\n".join([
            "📊 آمار 2 روزِ آخر",
            "",
            "📥 مبدأها",
            "• Source: آمد 3 | رفت 2 | تکراری 1",
            "",
            "📤 مقصدها",
            "• Dest: فرستاده شد 2 | تکراری 1",
            "",
            "روز به روز (آمد → رفت به مقصدها):",
            f"{d1}: 1 → 1",
            f"{d2}: 2 → 1",
            "",
            "یک کانال: /stats @کانال   |   چند روز: /stats 7   |   چرا؟ /why   |   گزارشِ روز: /daily"]))
        self.assertEqual((await self.cmd("/stats 1")).splitlines()[0], f"📊 آمار امروز ({day})")

    async def test_zero_days_is_today(self):
        day = await self.start()
        self.seed({day: {"s": {str(SRC): {"in": 1}}}})
        self.assertEqual((await self.cmd("/stats 0")).splitlines()[0], f"📊 آمار امروز ({day})")

    async def test_a_week_is_seven_days(self):
        await self.start()
        days = {f"2026-11-{20 + i}": {"s": {str(SRC): {"in": 1, "out": 1}}, "d": {str(DST): {"out": 1}}}
                for i in range(9)}
        self.seed(days)
        text = await self.cmd("/stats week")
        self.assertEqual(text.splitlines()[0], "📊 آمار 7 روزِ آخر")
        self.assertEqual(len([ln for ln in text.splitlines() if re.match(r"^2026-11-\d\d: ", ln)]), 7)
        self.assertNotIn("2026-11-20", text)                           # the oldest two are not in the last seven
        self.assertNotIn("2026-11-21", text)
        self.assertIn("• Source: آمد 7 | رفت 7", text)
        self.assertNotIn("فقط", text)                                  # 7 is within what is kept

    async def test_as_many_days_as_are_kept_and_not_more(self):
        await self.start()
        days = {f"2026-11-{10 + i:02d}": {"s": {str(SRC): {"in": 1, "out": 1}}, "d": {str(DST): {"out": 1}}}
                for i in range(insight.STATS_DAYS + 2)}
        self.seed(days)
        exact = await self.cmd(f"/stats {insight.STATS_DAYS}")
        self.assertEqual(exact.splitlines()[0], f"📊 آمار {insight.STATS_DAYS} روزِ آخر")       # no note, no trailing blank
        self.assertNotIn("فقط", exact)
        more = await self.cmd(f"/stats {insight.STATS_DAYS + 1}")
        self.assertEqual(more.splitlines()[0],
                         f"📊 آمار {insight.STATS_DAYS} روزِ آخر (آمار فقط {insight.STATS_DAYS} روزِ آخر نگه داشته می‌شود)")
        self.assertIn("• Source: آمد 8 | رفت 8", more)
        few = await self.cmd("/stats 3")
        self.assertEqual(few.splitlines()[0], "📊 آمار 3 روزِ آخر")
        self.assertNotIn("فقط", few)

    async def test_a_source_alone_is_enough_for_a_page(self):
        day = await self.start()
        del self.state.targets[DST]
        self.seed({day: {"s": {str(SRC): {"in": 1, "out": 1}}}})
        text = await self.cmd("/stats")
        self.assertNotIn("هنوز کانالی ثبت نشده", text)
        self.assertIn("• Source: آمد 1 | رفت 1", text)

    async def test_posts_that_were_all_filtered_still_make_a_page(self):
        day = await self.start()
        self.seed({day: {"s": {str(SRC): {"filt": 2}}}})                # nothing at all reached a destination
        text = await self.cmd("/stats")
        self.assertNotIn("هنوز پستی شمرده نشده", text)
        self.assertIn("• Source: آمد 2 | فیلتر 2", text)
        self.assertIn("• Dest: چیزی نرفت", text)

    async def test_posts_that_only_went_out_still_make_a_page(self):
        day = await self.start()
        self.seed({day: {"d": {str(DST): {"out": 3}}}})                 # e.g. a filling job: no source brought them
        text = await self.cmd("/stats")
        self.assertNotIn("هنوز پستی شمرده نشده", text)
        self.assertIn("• Source: پستی نیامد", text)
        self.assertIn("• Dest: فرستاده شد 3", text)

    async def test_a_post_that_came_and_has_no_outcome_yet(self):
        day = await self.start()
        self.seed({day: {"s": {str(SRC): {"in": 1}}}})
        self.assertIn("\n• Source: آمد 1\n", await self.cmd("/stats"))

    async def test_a_day_without_numbers_for_a_destination_counts_nothing(self):
        day = await self.start()
        d1 = "2026-12-01"
        self.seed({d1: {"s": {str(SRC): {"in": 1}}, "d": {str(DST): {"dup": 1}}},
                   day: {"s": {str(SRC): {"in": 1, "out": 1}}, "d": {str(DST): {"out": 1}}}})
        text = await self.cmd("/stats 2")
        self.assertIn(f"{d1}: 1 → 0", text)
        self.assertIn(f"{day}: 1 → 1", text)

    async def test_the_header_of_a_channel_page(self):
        day = await self.start()
        self.seed({day: {"s": {str(SRC): {"in": 1}}}})
        text = await self.cmd("/stats @src")
        self.assertEqual(text.splitlines()[0], f"📊 آمار مبدأ Source (@src) — امروز ({day})")
        text = await self.cmd("/stats @src 30")
        self.assertEqual(text.splitlines()[0],
                         f"📊 آمار مبدأ Source (@src) — 1 روزِ آخر (آمار فقط {insight.STATS_DAYS} روزِ آخر نگه داشته می‌شود)")

    async def test_a_plain_source_has_no_extra_lines(self):
        day = await self.start()
        self.seed({day: {"s": {str(SRC): {"in": 2, "out": 1, "dup": 1}}}})
        self.g._last_in[SRC] = self.g._now() - 90
        text = await self.cmd("/stats @src")
        self.assertEqual(text, "\n".join([
            f"📊 آمار مبدأ Source (@src) — امروز ({day})",
            "آمد: 2 پست",
            "• رفت: 1",
            "• تکراری: 1",
            f"آخرین پست: {texts.fmt_remaining(90)} پیش"]))
        for word in ("🔕", "سقف", "اولویت", "🔒", "هشدار"):
            self.assertNotIn(word, text, word)

    async def test_the_extra_lines_of_a_source(self):
        day = await self.start()
        self.seed({day: {"s": {str(SRC): {"in": 1}}}})
        kn.put(self.src(), "cap", 5)
        kn.put(self.src(), "prio", 6)
        kn.put(self.src(), "silence", 3600)
        self.src()["nf"] = True
        text = await self.cmd("/stats @src")
        lines = text.splitlines()
        self.assertIn("سقفِ روزانه: 5 (امروز 0)", lines)
        self.assertIn("اولویت: 6", lines)
        self.assertIn("🔒 فوروارد را بسته؛ پست‌هایش خودکار کپی می‌شود.", lines)
        self.assertIn("هشدارِ بی‌خبری: بعد از 1 ساعت", lines)
        kn.put(self.src(), "prio", 5)                                      # the normal priority is not worth a line
        self.assertNotIn("اولویت", await self.cmd("/stats @src"))
        kn.put(self.src(), "prio", 4)
        self.assertIn("اولویت: 4", await self.cmd("/stats @src"))

    async def test_a_global_silence_alert_shows_on_the_source(self):
        await self.start()
        kn.put(self.state.settings, "silence", 7200)
        self.assertIn("هشدارِ بی‌خبری: بعد از 2 ساعت", await self.cmd("/stats @src"))

    async def test_a_muted_source_says_so_and_an_unmuted_one_does_not(self):
        await self.start()
        self.assertNotIn("🔕", await self.cmd("/stats @src"))
        await self.cmd("/mute @src 1h")
        self.assertTrue((await self.cmd("/stats @src")).splitlines()[1].startswith("🔕 در سکوت است"))

    async def test_a_plain_destination(self):
        day = await self.start()
        self.seed({day: {"d": {str(DST): {"out": 2, "dup": 1}}}})
        text = await self.cmd("/stats @dst")
        self.assertEqual(text, "\n".join([
            f"📊 آمار مقصد Dest (@dst) — امروز ({day})",
            "• فرستاده شد: 2",
            "• تکراری: 1",
            "حالت: فوروارد"]))

    async def test_a_destination_that_got_nothing(self):
        day = await self.start()
        text = await self.cmd("/stats @dst")
        self.assertEqual(text.splitlines()[1], "چیزی به این کانال نرفت.")
        self.seed({day: {"d": {str(DST): {"out": 1}}}})
        self.assertNotIn("چیزی به این کانال نرفت.", await self.cmd("/stats @dst"))

    async def test_the_pace_of_a_destination(self):
        await self.start()
        self.assertNotIn("فاصلهٔ دو پست", await self.cmd("/stats @dst"))          # no gap at all
        kn.put(self.dst(), "rate", 3600)                                          # one post a second: a gap of 1 s
        self.assertIn("فاصلهٔ دو پست: 1 ثانیه", await self.cmd("/stats @dst"))
        kn.put(self.dst(), "rate", 1800)
        self.assertIn("فاصلهٔ دو پست: 2 ثانیه", await self.cmd("/stats @dst"))

    async def test_the_last_post_of_a_destination(self):
        await self.start()
        self.assertNotIn("آخرین پست", await self.cmd("/stats @dst"))
        self.g._last_post[DST] = time.monotonic() - 125
        self.assertIn(f"آخرین پست: {texts.fmt_remaining(125)} پیش", await self.cmd("/stats @dst"))

    async def test_nothing_waits_nothing_is_said(self):
        await self.start()
        self.assertNotIn("منتظر", await self.cmd("/stats @dst"))

    async def test_the_brake_ends_at_its_moment(self):
        await self.start()
        info = self.dst()
        with mock.patch("insight.time.monotonic", return_value=1000.0):
            self.g._brake[DST] = (1000.5, 2)
            self.assertIn("🐢", self.g._stats_of_channel(DST, info, "dst", 1, ""))
            self.g._brake[DST] = (1000.0, 2)                          # it ends right now
            self.assertNotIn("🐢", self.g._stats_of_channel(DST, info, "dst", 1, ""))

    async def test_the_mode_of_a_destination(self):
        await self.start()
        self.assertIn("حالت: فوروارد", await self.cmd("/stats @dst"))
        await self.cmd("/dstset @dst mode copy")
        self.assertIn("حالت: کپی", await self.cmd("/stats @dst"))
        await self.cmd("/dstset @dst mode forward")
        await self.cmd("/mode copy")
        self.assertIn("حالت: فوروارد", await self.cmd("/stats @dst"))             # its own setting wins
        await self.cmd("/dstset @dst mode default")
        self.assertIn("حالت: کپی", await self.cmd("/stats @dst"))                 # the global one

    async def test_the_wait_count_of_a_destination_without_a_queue(self):
        await self.start()
        self.assertEqual(self.g._wait_count(DST), 0)
        self.assertEqual(self.g._wait_count(DST2), 0)

    async def test_days_label(self):
        day = await self.start()
        self.assertEqual(self.g._days_label(1), f"امروز ({day})")
        self.assertEqual(self.g._days_label(0), f"امروز ({day})")
        self.seed({"2026-12-01": {}, "2026-12-02": {}, "2026-12-03": {}})
        self.assertEqual(self.g._days_label(2), "2 روزِ آخر")
        self.assertEqual(self.g._days_label(5), "3 روزِ آخر")
        self.state.settings["stats"] = {}
        self.assertEqual(self.g._days_label(5), "5 روزِ آخر")


if __name__ == "__main__":
    unittest.main()
