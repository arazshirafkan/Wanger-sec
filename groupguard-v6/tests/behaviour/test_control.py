"""Behaviour tests for the owner's commands of version 6 (fake Telethon, no network):

  /set      the settings of everybody          /srcset  the settings of one source (or all)
  /dstset   the settings of one destination    /mute /unmute  silence a channel for a while
  and what these settings do to real posts.

Run:  python tests/behaviour/test_control.py
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fakes import DST, DST2, MEMBER, OWNER, SRC, SRC2, Msg  # noqa: E402
from test_delivery import NEWS, OTHER, THIRD, DBase, at  # noqa: E402
import commands  # noqa: E402
import knobs as kn  # noqa: E402
from state import State  # noqa: E402


class CBase(DBase):
    async def cmd(self, text, sender=OWNER):
        """What the owner types in a private chat -> the answer of the bot (all its messages)."""
        m, ev = await self.private_msg(text, sender=sender)
        return "\n".join(ev.replies)

    def g_value(self, name):
        return kn.get(self.state.settings, name)


# ============================================================================================== /set
class SetTests(CBase):
    async def test_the_list_shows_every_global_setting(self):
        text = await self.cmd("/set")
        for name in ("hold", "stale", "rate", "quiet", "footer", "poll", "catchup", "report", "dry", "only", "ad"):
            self.assertIn(f"[{name}]", text, name)
        self.assertNotIn("[cap]", text)                         # a setting of a source
        self.assertNotIn("[mode]", text)                        # a setting of a destination
        self.assertIn("/srcset", text)
        self.assertIn("/dstset", text)

    async def test_the_list_says_where_a_value_comes_from(self):
        await self.cmd("/set rate 30")
        text = await self.cmd("/set")
        self.assertIn("[rate]: 30 پست در ساعت\n", text + "\n")          # set here: no note
        self.assertIn("[poll]: 10 دقیقه (پیش‌فرض)", text)

    async def test_one_setting_is_explained(self):
        text = await self.cmd("/set hold")
        self.assertIn("[hold]", text)
        self.assertIn("الان: خاموش (پیش‌فرض)", text)
        self.assertIn("/set hold 90s", text)                    # an example
        self.assertIn("/set hold off", text)
        self.assertIn("/set hold default", text)
        self.assertIn("ثانیه", text)                            # a bare number means seconds here

    async def test_a_duration(self):
        self.assertIn("✅", await self.cmd("/set hold 90s"))
        self.assertEqual(self.g_value("hold"), 90)
        await self.cmd("/set hold 2m")
        self.assertEqual(self.g_value("hold"), 120)
        await self.cmd("/set hold ۳ دقیقه")
        self.assertEqual(self.g_value("hold"), 180)
        await self.cmd("/set hold 45")                          # a bare number: seconds
        self.assertEqual(self.g_value("hold"), 45)
        await self.cmd("/set stale 10")                         # ... minutes for «stale»
        self.assertEqual(self.g_value("stale"), 600)
        await self.cmd("/set silence 6")                        # ... hours for «silence»
        self.assertEqual(self.g_value("silence"), 6 * 3600)

    async def test_the_answer_says_what_was_set(self):
        text = await self.cmd("/set hold 90s")
        self.assertIn("1 دقیقه و 30 ثانیه", text)

    async def test_off_is_a_value_and_default_removes_it(self):
        await self.cmd("/set stale 10")
        await self.cmd("/set stale off")
        self.assertTrue(kn.has(self.state.settings, "stale"))
        self.assertEqual(self.g_value("stale"), 0)
        text = await self.cmd("/set stale default")
        self.assertFalse(kn.has(self.state.settings, "stale"))
        self.assertIn("الان: 30 دقیقه", text)                  # the built-in default again
        self.assertNotIn("o", self.state.settings)              # nothing is left behind

    async def test_other_kinds_of_values(self):
        await self.cmd("/set rate 30")
        await self.cmd("/set srclink on")
        await self.cmd("/set clean links")
        await self.cmd("/set quiet 23 تا 7")
        await self.cmd("/set report 21:30")
        await self.cmd("/set footer 📢 کانال ما")
        await self.cmd("/set lang فارسی")
        await self.cmd("/set ad strict")
        self.assertEqual(self.g_value("rate"), 30)
        self.assertIs(self.g_value("srclink"), True)
        self.assertEqual(self.g_value("clean"), "links")
        self.assertEqual(self.g_value("quiet"), "23:00-07:00")
        self.assertEqual(self.g_value("report"), "21:30")
        self.assertEqual(self.g_value("footer"), "📢 کانال ما")
        self.assertEqual(self.g_value("lang"), "fa")
        self.assertEqual(self.g_value("ad"), "strict")

    async def test_a_footer_may_have_several_lines(self):
        await self.cmd("/set footer 📢 کانال ما\n@mychannel")
        self.assertEqual(self.g_value("footer"), "📢 کانال ما\n@mychannel")

    async def test_the_footer_can_be_switched_off(self):
        await self.cmd("/set footer x")
        await self.cmd("/set footer off")
        self.assertEqual(self.g_value("footer"), "")

    async def test_lists(self):
        text = await self.cmd("/set only طلا | دلار")
        self.assertIn("طلا، دلار", text)
        self.assertEqual(self.g_value("only"), ["طلا", "دلار"])
        await self.cmd("/set only add سکه")
        self.assertEqual(self.g_value("only"), ["طلا", "دلار", "سکه"])
        await self.cmd("/set only rm دلار")
        self.assertEqual(self.g_value("only"), ["طلا", "سکه"])
        self.assertIn("❌", await self.cmd("/set only rm نقره"))      # not in the list
        self.assertEqual(self.g_value("only"), ["طلا", "سکه"])
        text = await self.cmd("/set only")                          # the list is shown
        self.assertIn("طلا، سکه", text)
        await self.cmd("/set only off")
        self.assertEqual(self.g_value("only"), [])
        await self.cmd("/set only default")
        self.assertFalse(kn.has(self.state.settings, "only"))

    async def test_a_wrong_value_is_explained_and_nothing_changes(self):
        for line in ("/set hold zzz", "/set hold 2h", "/set rate 99999", "/set rate x", "/set srclink maybe",
                     "/set quiet 23", "/set report 25:00", "/set lang xx", "/set poll abc"):
            text = await self.cmd(line)
            self.assertIn("❌", text, line)
            self.assertIn("عوض‌کردن:", text, line)                 # with an example of a good value
        self.assertNotIn("o", self.state.settings)

    async def test_a_missing_value(self):
        text = await self.cmd("/set hold")                          # no value: the help, not an error
        self.assertNotIn("❌", text)
        self.assertNotIn("o", self.state.settings)

    async def test_an_unknown_name(self):
        text = await self.cmd("/set foo 1")
        self.assertIn("❌", text)
        self.assertIn("hold", text)                                 # the names that exist are listed

    async def test_a_setting_of_another_level_points_to_its_command(self):
        text = await self.cmd("/set mode copy")
        self.assertIn("/dstset", text)
        text = await self.cmd("/set cap 5")
        self.assertIn("/srcset", text)
        text = await self.cmd("/set skip x")                        # a source or a destination, not everybody
        self.assertIn("/srcset", text)
        self.assertIn("/dstset", text)
        self.assertNotIn("o", self.state.settings)

    async def test_persian_names(self):
        await self.cmd("/set نگهداری 90")
        self.assertEqual(self.g_value("hold"), 90)
        await self.cmd("/تنظیم کهنه 10")
        self.assertEqual(self.g_value("stale"), 600)
        await self.cmd("/تنظیمات امضا سلام")
        self.assertEqual(self.g_value("footer"), "سلام")
        await self.cmd("/set فقط‌لینک روشن")
        self.assertIs(self.g_value("linkonly"), True)

    async def test_the_values_survive_a_restart(self):
        await self.cmd("/set hold 90s")
        await self.cmd("/set only add طلا")
        await self.cmd("/set quiet 23-7")
        again = State.from_json(self.state.to_json())
        self.assertEqual(kn.get(again.settings, "hold"), 90)
        self.assertEqual(kn.get(again.settings, "only"), ["طلا"])
        self.assertEqual(kn.get(again.settings, "quiet"), "23:00-07:00")

    async def test_a_change_is_saved(self):
        self.g._dirty.clear()
        await self.cmd("/set hold 90s")
        self.assertTrue(self.g._dirty.is_set())

    async def test_a_wrong_value_is_not_saved(self):
        self.g._dirty.clear()
        await self.cmd("/set hold zzz")
        self.assertFalse(self.g._dirty.is_set())

    async def test_only_the_owner_may_use_it(self):
        self.assertEqual(await self.cmd("/set hold 90s", sender=MEMBER), "")
        self.assertEqual(await self.cmd("/mute @src", sender=MEMBER), "")
        self.assertNotIn("o", self.state.settings)

    async def test_set_source_with_a_space_is_srcset(self):
        await self.chans()
        await self.cmd("/تنظیم مبدا @src cap 3")
        self.assertEqual(kn.get(self.src(), "cap"), 3)
        await self.cmd("/set مقصد @dst rate 20")
        self.assertEqual(kn.get(self.dst(), "rate"), 20)
        self.assertIn("[cap]", await self.cmd("/set src @src"))

    # ---------------------------------------------------------------------- hints
    async def test_a_hint_when_the_setting_only_works_for_copies(self):
        text = await self.cmd("/set footer 📢 x")
        self.assertIn("«کپی‌شده»", text)
        self.assertIn("/mode copy", text)

    async def test_no_hint_when_posts_are_copied(self):
        self.state.set_setting("copy_mode", "copy")
        text = await self.cmd("/set footer 📢 x")
        self.assertNotIn("«کپی‌شده»", text)

    async def test_no_hint_when_a_destination_copies(self):
        await self.chans()
        await self.cmd("/dstset @dst mode copy")
        self.assertNotIn("«کپی‌شده»", await self.cmd("/set footer 📢 x"))

    async def test_no_hint_when_a_source_forbids_forwarding(self):
        await self.chans()
        self.src()["nf"] = True
        self.assertNotIn("«کپی‌شده»", await self.cmd("/set footer 📢 x"))

    async def test_switching_such_a_setting_off_has_no_hint(self):
        self.assertNotIn("«کپی‌شده»", await self.cmd("/set footer off"))

    async def test_the_dry_run_is_warned_about(self):
        text = await self.cmd("/set dry on")
        self.assertIn("هیچ پستی منتشر نمی‌شود", text)
        self.assertNotIn("هیچ پستی منتشر نمی‌شود", await self.cmd("/set dry off"))

    async def test_clock_settings_name_the_time_zone(self):
        self.assertIn("Asia/Tehran", await self.cmd("/set quiet 23-7"))
        self.assertIn("Asia/Tehran", await self.cmd("/set report 21"))

    async def test_switching_the_poll_off_is_explained(self):
        self.assertIn("فقط یک‌بار", await self.cmd("/set poll off"))

    async def test_the_effect_is_seen_in_the_router(self):
        await self.chans()
        await self.cmd("/set dry on")
        await self.post(NEWS)
        self.assertEqual(self.fwd(), [])                    # nothing is sent in the dry run
        await self.cmd("/set dry off")
        await self.post(OTHER)
        self.assertEqual(len(self.fwd()), 1)


# ============================================================================================== /srcset /dstset
class ChannelSetTests(CBase):
    async def test_the_index_of_sources(self):
        await self.chans(sources=2)
        text = await self.cmd("/srcset")
        self.assertIn("Source (@src)", text)
        self.assertIn("Source 2 (@src2)", text)
        self.assertIn("/srcset @channel", text)

    async def test_the_index_marks_what_is_special(self):
        await self.chans(sources=2)
        await self.cmd("/mute @src")
        await self.cmd("/srcset @src2 cap 5")
        self.src()["nf"] = True
        text = await self.cmd("/srcset")
        line1 = next(ln for ln in text.splitlines() if "@src)" in ln)
        line2 = next(ln for ln in text.splitlines() if "@src2)" in ln)
        self.assertIn("🔕", line1)
        self.assertIn("🔒", line1)
        self.assertNotIn("⚙️", line1.split("@src)")[1])               # no settings of its own: only the marks
        self.assertIn("⚙️", line2)
        self.assertIn("1 تنظیمِ مخصوص", line2)

    async def test_the_index_without_channels(self):
        self.assertIn("/addsrc", await self.cmd("/srcset"))
        self.assertIn("/adddst", await self.cmd("/dstset"))

    async def test_the_settings_of_one_source(self):
        await self.chans()
        text = await self.cmd("/srcset @src")
        for name in ("cap", "prio", "hold", "silence", "autocopy", "only", "skip", "minlen", "ad", "lang"):
            self.assertIn(f"[{name}]", text, name)
        self.assertNotIn("[rate]", text)                            # a setting of a destination
        self.assertNotIn("[footer]", text)

    async def test_the_settings_of_one_destination(self):
        await self.chans()
        text = await self.cmd("/dstset @dst")
        for name in ("mode", "rate", "stale", "quiet", "footer", "digest", "review", "only", "skip", "clean"):
            self.assertIn(f"[{name}]", text, name)
        self.assertNotIn("[cap]", text)
        self.assertIn("forward (از /mode)", text)                   # the sending mode comes from /mode

    async def test_the_global_mode_is_shown_as_the_default_of_a_destination(self):
        await self.chans()
        self.state.set_setting("copy_mode", "copy")
        self.assertIn("copy (از /mode)", await self.cmd("/dstset @dst"))
        await self.cmd("/dstset @dst mode forward")
        self.assertIn("[mode]: forward\n", await self.cmd("/dstset @dst") + "\n")

    async def test_a_value_is_set_on_that_channel_only(self):
        await self.chans(sources=2)
        text = await self.cmd("/srcset @src cap 20")
        self.assertIn("✅", text)
        self.assertIn("Source (@src)", text)
        self.assertEqual(kn.get(self.src(), "cap"), 20)
        self.assertFalse(kn.has(self.src(SRC2), "cap"))
        self.assertNotIn("o", self.state.settings)

    async def test_a_channel_may_be_written_in_every_way(self):
        await self.chans()
        for token in ("@src", "@SRC", "https://t.me/src", "t.me/src", str(SRC)):
            await self.cmd(f"/srcset {token} cap off")
            await self.cmd(f"/srcset {token} cap 7")
            self.assertEqual(kn.get(self.src(), "cap"), 7, token)
            kn.put(self.src(), "cap", kn.UNSET)

    async def test_off_and_default_on_a_channel(self):
        await self.chans()
        await self.cmd("/set stale 10")
        await self.cmd("/dstset @dst stale off")                    # this destination keeps everything
        self.assertEqual(kn.get(self.dst(), "stale"), 0)
        text = await self.cmd("/dstset @dst stale default")
        self.assertFalse(kn.has(self.dst(), "stale"))
        self.assertIn("الان: 10 دقیقه", text)                      # the global value is back
        self.assertNotIn("o", self.dst())

    async def test_the_detail_of_one_setting_of_a_channel(self):
        await self.chans()
        await self.cmd("/set rate 60")
        text = await self.cmd("/dstset @dst rate")
        self.assertIn("الان: 60 پست در ساعت (از سطح بالاتر)", text)
        self.assertIn("/dstset @dst rate 30", text)
        await self.cmd("/dstset @dst rate 10")
        self.assertIn("الان: 10 پست در ساعت\n", await self.cmd("/dstset @dst rate") + "\n")

    async def test_a_wrong_value_changes_nothing(self):
        await self.chans()
        for line in ("/srcset @src cap x", "/srcset @src cap 5000", "/srcset @src prio 10", "/dstset @dst mode zzz",
                     "/dstset @dst mode off", "/dstset @dst digest 30h", "/dstset @dst quiet 5"):
            self.assertIn("❌", await self.cmd(line), line)
        self.assertNotIn("o", self.src())
        self.assertNotIn("o", self.dst())

    async def test_an_unknown_setting(self):
        await self.chans()
        text = await self.cmd("/srcset @src foo 1")
        self.assertIn("❌", text)
        self.assertIn("cap", text)

    async def test_a_setting_of_another_level(self):
        await self.chans()
        text = await self.cmd("/srcset @src rate 30")               # «rate» is for destinations
        self.assertIn("/dstset", text)
        text = await self.cmd("/dstset @dst cap 30")                # «cap» is for sources
        self.assertIn("/srcset", text)
        text = await self.cmd("/srcset @src report 21:00")          # «report» is for everybody
        self.assertIn("/set", text)
        self.assertNotIn("o", self.src())

    async def test_an_unknown_channel(self):
        await self.chans()
        self.assertIn("❌", await self.cmd("/srcset @nobody cap 5"))
        self.assertIn("/srcs", await self.cmd("/srcset @nobody cap 5"))

    async def test_a_destination_given_to_srcset_and_the_other_way(self):
        await self.chans()
        text = await self.cmd("/srcset @dst cap 5")
        self.assertIn("/dstset", text)
        text = await self.cmd("/dstset @src rate 5")
        self.assertIn("/srcset", text)

    async def test_the_channel_is_forgotten(self):
        await self.chans()
        self.assertIn("اول کانال را بنویس", await self.cmd("/srcset cap 5"))

    async def test_all_sources(self):
        await self.chans(sources=2)
        text = await self.cmd("/srcset all cap 5")
        self.assertIn("2 کانال", text)
        self.assertEqual(kn.get(self.src(), "cap"), 5)
        self.assertEqual(kn.get(self.src(SRC2), "cap"), 5)
        await self.cmd("/srcset همه cap default")
        self.assertNotIn("o", self.src())
        self.assertNotIn("o", self.src(SRC2))

    async def test_all_destinations(self):
        await self.chans(dests=2)
        await self.cmd("/dstset all mode copy")
        self.assertEqual(kn.get(self.dst(), "mode"), "copy")
        self.assertEqual(kn.get(self.dst(DST2), "mode"), "copy")

    async def test_all_needs_a_value(self):
        await self.chans(sources=2)
        self.assertIn("مقدار", await self.cmd("/srcset all"))
        self.assertIn("مقدار", await self.cmd("/srcset all cap"))
        self.assertNotIn("o", self.src())

    async def test_all_without_channels(self):
        self.assertIn("/addsrc", await self.cmd("/srcset all cap 5"))

    async def test_a_list_is_changed_for_each_channel_by_itself(self):
        await self.chans(sources=2)
        await self.cmd("/srcset @src skip add الف")
        await self.cmd("/srcset @src2 skip add ب")
        text = await self.cmd("/srcset all skip add ج")
        self.assertEqual(kn.get(self.src(), "skip"), ["الف", "ج"])
        self.assertEqual(kn.get(self.src(SRC2), "skip"), ["ب", "ج"])
        text = await self.cmd("/srcset all skip rm الف")            # only one of them had it
        self.assertEqual(kn.get(self.src(), "skip"), ["ج"])
        self.assertEqual(kn.get(self.src(SRC2), "skip"), ["ب", "ج"])
        self.assertIn("❌", text)
        self.assertIn("✅", text)

    async def test_the_settings_of_a_channel_survive_adding_it_again(self):
        await self.chans()
        await self.cmd("/srcset @src cap 5")
        await self.cmd("/dstset @dst footer سلام")
        self.state.add_source(SRC, {"title": "Source (new name)", "username": "src", "hash": 1})
        self.state.add_target(DST, {"title": "Dest (new name)", "username": "dst", "hash": 2})
        self.assertEqual(kn.get(self.src(), "cap"), 5)
        self.assertEqual(kn.get(self.dst(), "footer"), "سلام")

    async def test_the_settings_survive_a_restart(self):
        await self.chans()
        await self.cmd("/srcset @src cap 5")
        await self.cmd("/dstset @dst rate 30")
        again = State.from_json(self.state.to_json())
        self.assertEqual(kn.get(again.sources[SRC], "cap"), 5)
        self.assertEqual(kn.get(again.targets[DST], "rate"), 30)

    async def test_a_channel_that_is_removed_takes_its_settings_with_it(self):
        await self.chans()
        await self.cmd("/srcset @src cap 5")
        await self.cmd("/rmsrc @src")
        self.state.add_source(SRC, {"title": "Source", "username": "src", "hash": 1})
        self.assertNotIn("o", self.src())

    async def test_the_overview_tells_about_a_mute_and_a_closed_channel(self):
        await self.chans()
        self.src()["nf"] = True
        await self.cmd("/mute @src 2h")
        text = await self.cmd("/srcset @src")
        self.assertIn("🔕", text)
        self.assertIn("2 ساعت", text)
        self.assertIn("🔒", text)

    # ---------------------------------------------------------------------- hints
    async def test_hints_for_a_destination(self):
        await self.chans()
        self.assertIn("mode copy", await self.cmd("/dstset @dst footer سلام"))     # it still forwards
        await self.cmd("/dstset @dst mode copy")
        self.assertNotIn("«کپی‌شده»", await self.cmd("/dstset @dst srclink on"))

    async def test_digest_and_review_do_not_work_together(self):
        await self.chans()
        await self.cmd("/dstset @dst digest 30m")
        self.assertIn("با هم کار نمی‌کنند", await self.cmd("/dstset @dst review 10m"))

    async def test_the_review_is_explained(self):
        await self.chans()
        self.assertIn("۱۰۰", await self.cmd("/dstset @dst review 10m"))

    # ---------------------------------------------------------------------- what it does to posts
    async def test_a_destination_that_copies_with_its_own_footer(self):
        await self.chans(dests=2)
        await self.cmd("/dstset @dst mode copy")
        await self.cmd("/dstset @dst footer 📢 کانال ما")
        await self.post(NEWS)
        [copy] = self.copies(DST)
        self.assertEqual(copy.text, NEWS + "\n\n📢 کانال ما")
        self.assertEqual(self.copies(DST2), [])                     # the other one still gets a forward
        self.assertEqual(len(self.fwd(DST2)), 1)

    async def test_a_cap_stops_one_source_only(self):
        await self.chans(sources=2)
        await self.cmd("/srcset @src cap 1")
        await self.post(NEWS)
        await self.post(OTHER)
        await self.post(THIRD, chat=SRC2)
        self.assertEqual(len(self.fwd()), 2)                        # the 2nd post of @src was stopped

    async def test_a_filter_of_one_destination(self):
        await self.chans(dests=2)
        await self.cmd("/dstset @dst2 only دلار")
        await self.post(NEWS)
        await self.post(OTHER)
        self.assertEqual(len(self.fwd(DST)), 2)
        self.assertEqual(len(self.fwd(DST2)), 1)

    async def test_the_priority_of_a_source(self):
        await self.chans(sources=2)
        await self.cmd("/srcset @src2 prio 9")
        self.assertEqual(kn.get(self.src(SRC2), "prio"), 9)

    # ---------------------------------------------------------------------- the rules of one destination
    async def test_a_replace_rule_of_one_destination(self):
        await self.chans(dests=2)
        await self.cmd("/dstset @dst mode copy")
        await self.cmd("/dstset @dst2 mode copy")
        text = await self.cmd("/dstset @dst rep دلار => ارز")
        self.assertIn("✅", text)
        self.assertEqual(kn.get(self.dst(), "reps"), [["دلار", "ارز"]])
        await self.post("قیمت دلار بالا رفت")
        self.assertEqual(self.copies(DST)[0].text, "قیمت ارز بالا رفت")
        self.assertEqual(self.copies(DST2)[0].text, "قیمت دلار بالا رفت")        # the other one is untouched

    async def test_the_rules_of_a_destination_come_after_the_global_ones(self):
        await self.chans()
        await self.cmd("/mode copy")
        await self.cmd("/addrep دلار => ارز")
        await self.cmd("/dstset @dst rep ارز => سکه")
        await self.post("قیمت دلار بالا رفت")
        self.assertEqual(self.copies(DST)[0].text, "قیمت سکه بالا رفت")

    async def test_a_strip_rule_of_one_destination(self):
        await self.chans()
        await self.cmd("/dstset @dst mode copy")
        await self.cmd("/dstset @dst strip تبلیغ")
        await self.post("خبر مهم\nتبلیغ: بخرید\nپایان")
        self.assertEqual(self.copies(DST)[0].text, "خبر مهم\nپایان")

    async def test_a_rule_without_a_new_text_deletes_the_old_one(self):
        await self.chans()
        await self.cmd("/dstset @dst mode copy")
        await self.cmd("/dstset @dst rep @oldname")
        self.assertEqual(kn.get(self.dst(), "reps"), [["@oldname", ""]])
        await self.post("سلام @oldname خوبی")
        self.assertEqual(self.copies(DST)[0].text, "سلام  خوبی")

    async def test_a_replace_rule_that_is_written_again_is_updated(self):
        await self.chans()
        await self.cmd("/dstset @dst rep a => b")
        text = await self.cmd("/dstset @dst rep A => c")
        self.assertIn("به‌روز شد", text)
        self.assertEqual(kn.get(self.dst(), "reps"), [["a", "c"]])

    async def test_the_rules_are_listed_and_removed(self):
        await self.chans()
        self.assertIn("قانونِ متنیِ مخصوص", await self.cmd("/dstset @dst rules"))      # none yet
        await self.cmd("/dstset @dst rep a => b")
        await self.cmd("/dstset @dst strip تبلیغ")
        text = await self.cmd("/dstset @dst rules")
        self.assertIn("«a» ← «b»", text)
        self.assertIn("«تبلیغ»", text)
        self.assertIn("«a» ← «b»", await self.cmd("/dstset @dst"))              # shown in the overview too
        self.assertIn("✅", await self.cmd("/dstset @dst unrep a"))
        self.assertIn("✅", await self.cmd("/dstset @dst unstrip تبلیغ"))
        self.assertFalse(kn.has(self.dst(), "reps"))
        self.assertFalse(kn.has(self.dst(), "strips"))
        self.assertNotIn("o", self.dst())

    async def test_removing_a_rule_that_is_not_there(self):
        await self.chans()
        self.assertIn("نیست", await self.cmd("/dstset @dst unrep a"))
        self.assertIn("نیست", await self.cmd("/dstset @dst unstrip a"))

    async def test_a_rule_that_is_already_there(self):
        await self.chans()
        await self.cmd("/dstset @dst strip تبلیغ")
        self.assertIn("از قبل", await self.cmd("/dstset @dst strip تبلیغ"))
        self.assertEqual(kn.get(self.dst(), "strips"), ["تبلیغ"])

    async def test_the_number_of_rules_is_limited(self):
        await self.chans()
        for i in range(20):
            self.assertIn("✅", await self.cmd(f"/dstset @dst rep w{i} => x"))
            self.assertIn("✅", await self.cmd(f"/dstset @dst strip s{i}"))
        self.assertIn("❌", await self.cmd("/dstset @dst rep extra => x"))
        self.assertIn("❌", await self.cmd("/dstset @dst strip extra"))
        self.assertEqual(len(kn.get(self.dst(), "reps")), 20)
        self.assertEqual(len(kn.get(self.dst(), "strips")), 20)

    async def test_too_long_rules(self):
        await self.chans()
        self.assertIn("خیلی بلند", await self.cmd("/dstset @dst rep " + "a" * 201 + " => b"))
        self.assertIn("خیلی بلند", await self.cmd("/dstset @dst strip " + "a" * 201))

    async def test_the_rules_need_copy_mode_and_the_answer_says_so(self):
        await self.chans()
        text = await self.cmd("/dstset @dst rep a => b")
        self.assertIn("/dstset @dst mode copy", text)
        await self.cmd("/dstset @dst mode copy")
        self.assertNotIn("حالتِ کپی", await self.cmd("/dstset @dst rep c => d"))

    async def test_rules_are_for_one_destination_not_for_all(self):
        await self.chans(dests=2)
        self.assertIn("❌", await self.cmd("/dstset all rep a => b"))               # «rep» is no setting for «all»
        self.assertFalse(kn.has(self.dst(), "reps"))
        self.assertFalse(kn.has(self.dst(DST2), "reps"))

    async def test_a_rule_usage(self):
        await self.chans()
        text = await self.cmd("/dstset @dst rep")
        self.assertIn("/dstset @dst rep", text)
        self.assertIn("unstrip", text)


# ============================================================================================== /mute /unmute
class MuteCommandTests(CBase):
    async def test_a_source_is_silenced_for_a_while(self):
        await self.chans()
        ts = self.clock(12)
        text = await self.cmd("/mute @src 2h")
        self.assertIn("2 ساعت", text)
        self.assertIn("پست‌هایی که در این مدت بیایند", text)
        self.assertAlmostEqual(self.src()["muted"], ts + 7200, delta=1)
        self.assertTrue(self.g._is_muted(self.src()))

    async def test_a_bare_number_is_hours(self):
        await self.chans()
        ts = self.clock(12)
        await self.cmd("/mute @src 3")
        self.assertAlmostEqual(self.src()["muted"], ts + 3 * 3600, delta=1)

    async def test_other_units(self):
        await self.chans()
        ts = self.clock(12)
        await self.cmd("/mute @src 30m")
        self.assertAlmostEqual(self.src()["muted"], ts + 1800, delta=1)
        await self.cmd("/mute @src 1d")
        self.assertAlmostEqual(self.src()["muted"], ts + 86400, delta=1)
        await self.cmd("/mute @src ۲ ساعت")
        self.assertAlmostEqual(self.src()["muted"], ts + 7200, delta=1)

    async def test_without_a_time_it_lasts_until_unmute(self):
        await self.chans()
        text = await self.cmd("/mute @src")
        self.assertEqual(self.src()["muted"], -1)
        self.assertIn("/unmute", text)
        self.assertTrue(self.g._is_muted(self.src()))
        await self.cmd("/mute @dst دائم")
        self.assertEqual(self.dst()["muted"], -1)

    async def test_a_destination_can_be_silenced(self):
        await self.chans(dests=2)
        text = await self.cmd("/mute @dst 1h")
        self.assertIn("مقصد", text)
        self.assertIn("هیچ پستی به آن نمی‌رود", text)
        self.assertIn("muted", self.dst())
        self.assertNotIn("muted", self.dst(DST2))

    async def test_the_time_is_shown_in_the_clock_of_the_bot(self):
        await self.chans()
        self.clock(12)                                              # 12:00 in Tehran
        text = await self.cmd("/mute @src 2h")
        self.assertIn("2026-12-03 14:00", text)
        self.assertIn("Asia/Tehran", text)

    async def test_a_channel_may_be_written_in_every_way(self):
        await self.chans()
        for token in ("@src", "https://t.me/src", str(SRC)):
            await self.cmd("/unmute all")
            await self.cmd(f"/mute {token} 1h")
            self.assertIn("muted", self.src(), token)

    async def test_a_wrong_time(self):
        await self.chans()
        for line in ("/mute @src zzz", "/mute @src 0", "/mute @src 0h", "/mute @src 100d", "/mute @src 91d"):
            self.assertIn("❌", await self.cmd(line), line)
        self.assertNotIn("muted", self.src())

    async def test_the_longest_time(self):
        await self.chans()
        ts = self.clock(12)
        await self.cmd("/mute @src 90d")
        self.assertAlmostEqual(self.src()["muted"], ts + 90 * 86400, delta=1)

    async def test_an_unknown_channel(self):
        await self.chans()
        self.assertIn("❌", await self.cmd("/mute @nobody 1h"))
        self.assertIn("❌", await self.cmd("/unmute @nobody"))

    async def test_the_list_of_silenced_channels(self):
        await self.chans(dests=2)
        self.assertIn("هیچ کانالی در سکوت نیست", await self.cmd("/mute"))
        self.clock(12)
        await self.cmd("/mute @src 2h")
        await self.cmd("/mute @dst")
        text = await self.cmd("/mute")
        self.assertIn("Source (@src) — مبدأ", text)
        self.assertIn("Dest (@dst) — مقصد", text)
        self.assertNotIn("dst2", text)
        self.assertIn("/unmute", text)
        again = await self.cmd("/unmute")                           # without a channel: the same list
        self.assertIn("Source (@src) — مبدأ", again)
        self.assertIn("Dest (@dst) — مقصد", again)
        self.assertIn("/unmute all", again)

    async def test_unmute(self):
        await self.chans()
        await self.cmd("/mute @src 2h")
        text = await self.cmd("/unmute @src")
        self.assertIn("🔔", text)
        self.assertNotIn("muted", self.src())
        self.assertFalse(self.g._is_muted(self.src()))
        self.assertIn("سکوت نبود", await self.cmd("/unmute @src"))

    async def test_unmute_all(self):
        await self.chans(dests=2)
        await self.cmd("/mute @src")
        await self.cmd("/mute @dst 1h")
        self.assertIn("2 کانال", await self.cmd("/unmute all"))
        self.assertNotIn("muted", self.src())
        self.assertNotIn("muted", self.dst())
        self.assertIn("نبود", await self.cmd("/unmute همه"))

    async def test_persian_names(self):
        await self.chans()
        await self.cmd("/سکوت @src 1d")
        self.assertIn("muted", self.src())
        await self.cmd("/رفع‌سکوت @src")
        self.assertNotIn("muted", self.src())

    async def test_muting_changes_the_stored_state(self):
        await self.chans()
        self.g._dirty.clear()
        await self.cmd("/mute @src 1h")
        self.assertTrue(self.g._dirty.is_set())
        self.g._dirty.clear()
        await self.cmd("/unmute @src")
        self.assertTrue(self.g._dirty.is_set())
        again = State.from_json(self.state.to_json())
        self.assertNotIn("muted", again.sources[SRC])

    async def test_the_mute_survives_a_restart(self):
        await self.chans()
        await self.cmd("/mute @src")
        again = State.from_json(self.state.to_json())
        self.assertEqual(again.sources[SRC]["muted"], -1)

    async def test_a_muted_source_gives_nothing_until_unmute(self):
        await self.chans()
        await self.cmd("/mute @src 2h")
        await self.post(NEWS)
        self.assertEqual(self.fwd(), [])
        await self.cmd("/unmute @src")
        await self.post(OTHER)
        self.assertEqual(self.fwd_texts(), [[OTHER]])

    async def test_a_muted_destination_gets_nothing_the_other_one_does(self):
        await self.chans(dests=2)
        await self.cmd("/mute @dst")
        await self.post(NEWS)
        self.assertEqual(self.fwd(DST), [])
        self.assertEqual(len(self.fwd(DST2)), 1)
        await self.cmd("/unmute @dst")
        await self.post(OTHER)
        self.assertEqual(len(self.fwd(DST)), 1)

    async def test_a_mute_with_an_end_ends(self):
        await self.chans()
        self.clock(12)
        await self.cmd("/mute @src 1h")
        await self.post(NEWS)
        self.assertEqual(self.fwd(), [])
        self.clock(13, 1)                                           # an hour later
        await self.post(OTHER)
        self.assertEqual(len(self.fwd()), 1)

    async def test_the_lists_of_channels_show_the_mute(self):
        await self.chans()
        await self.cmd("/mute @src")
        self.assertIn("🔕", await self.cmd("/srcs"))
        self.assertNotIn("🔕", await self.cmd("/dsts"))
        await self.cmd("/mute @dst")
        text = await self.cmd("/dsts")
        self.assertIn("🔕", text)
        self.assertIn("= در سکوت", text)                            # the key to the marks

    async def test_plain_lists_have_no_marks(self):
        await self.chans()
        text = await self.cmd("/srcs")
        self.assertNotIn("🔕", text)
        self.assertNotIn("⚙️ =", text)


# ============================================================================================== names
class CommandNameTests(unittest.TestCase):
    def test_names(self):
        for text, name in (("/set", "set"), ("/تنظیم", "set"), ("/تنظیمات", "set"), ("!set", "set"),
                           ("/srcset @a", "srcset"), ("/تنظیم‌مبدا @a", "srcset"), ("/تنظیم‌مبدأ @a", "srcset"),
                           ("/dstset @a", "dstset"), ("/تنظیم‌مقصد @a", "dstset"),
                           ("/mute @a", "mute"), ("/سکوت @a", "mute"),
                           ("/unmute @a", "unmute"), ("/رفع‌سکوت @a", "unmute"), ("/رفع_سکوت", None)):
            cmd = commands.parse(text)
            self.assertEqual(cmd.name if cmd else None, name, text)

    def test_nothing_else_changed(self):
        # the words of the older commands still mean what they meant
        self.assertEqual(commands.parse("/dry on").name, "dry")
        self.assertEqual(commands.parse("/report").name, "report")
        self.assertEqual(commands.parse("/مبدا @a").name, "addsrc")
        self.assertEqual(commands.parse("/ادامه").name, "resume")


if __name__ == "__main__":
    unittest.main()
