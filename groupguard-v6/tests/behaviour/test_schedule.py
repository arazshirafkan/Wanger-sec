"""Behaviour tests for
  * the weekly timer posts (/addsched, /scheds, /editsched, /rmsched, /tz, /weekstart and the loop that
    puts each week's message into the channel's own Telegram schedule), and
  * the check "may this account post in that channel?" (/adddst, /checkdst and the failure notices),
    which used to say «I am not admin» when it only could not find out.
Fake Telethon, no network.

Run:  python tests/behaviour/test_schedule.py
"""
import asyncio
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fakes import DST, ME, OWNER, SRC, Base, Ev, Msg, Perm, errors, types  # noqa: E402

import knobs  # noqa: E402
import scheduling  # noqa: E402
import weekly  # noqa: E402
from state import State  # noqa: E402

TEHRAN = timezone(timedelta(hours=3, minutes=30))
THU = weekly.DAY_NAMES[3]
WEEKLY = (1000000300, "Weekly News", "weekly")
OTHER = (1000000301, "Other Channel", "other")
CHAN = -(10 ** 12 + WEEKLY[0])
CHAN2 = -(10 ** 12 + OTHER[0])


def ts(y, m, d, hh=0, mm=0, tz=TEHRAN):
    return datetime(y, m, d, hh, mm, tzinfo=tz).timestamp()


def local(d, tz=TEHRAN):
    return d.astimezone(tz).strftime("%Y-%m-%d %H:%M")


async def settle(n=4):
    for _ in range(n):
        await asyncio.sleep(0)


# ======================================================================= may I post in that channel?
class ChannelAccessTests(Base):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.ch = types.Channel(1000000400, "Dest A", "desta")
        self.cid = -(10 ** 12 + 1000000400)
        self.client.entities["@desta"] = self.ch
        self.client.entities[self.cid] = self.ch

    async def adddst(self):
        _, ev = await self.private_msg("/adddst @desta")
        return "\n".join(ev.replies)

    async def test_the_creator_may_post_and_nothing_more_is_asked(self):
        self.ch.creator = True
        text = await self.adddst()
        self.assertIn("دسترسی «ارسال پیام» در این کانال را دارم", text)
        self.assertNotIn("⚠️", text)
        self.assertEqual(self.client.perm_calls, [])          # the channel object itself said it

    async def test_an_admin_with_the_post_right_may_post(self):
        self.ch.admin_rights = types.ChatAdminRights(post_messages=True)
        text = await self.adddst()
        self.assertIn("دسترسی «ارسال پیام» در این کانال را دارم", text)
        self.assertNotIn("⚠️", text)

    async def test_an_admin_without_the_post_right_is_told_exactly_that(self):
        self.ch.admin_rights = types.ChatAdminRights(post_messages=False)
        text = await self.adddst()
        self.assertIn("⚠️", text)
        self.assertIn("Post Messages", text)
        self.assertIn("«Guard»", text)                        # which account has to be fixed
        self.assertIn("/checkdst", text)
        self.assertIn(self.cid, self.state.targets)           # the channel is still added

    async def test_a_plain_member_is_not_an_admin(self):
        self.client.perms[(self.cid, ME)] = Perm(admin=False)
        text = await self.adddst()
        self.assertIn("ادمین این کانال نیستم", text)

    async def test_a_channel_that_was_left(self):
        self.ch.left = True
        text = await self.adddst()
        self.assertIn("عضو این کانال نیستم", text)

    async def test_a_min_channel_object_is_not_trusted_and_telegram_is_asked(self):
        self.ch.min = True
        self.client.perms[(self.cid, ME)] = Perm(admin=True)
        text = await self.adddst()
        self.assertIn("دسترسی «ارسال پیام» در این کانال را دارم", text)
        self.assertEqual(self.client.perm_calls, [(self.cid, ME)])

    async def test_not_a_member_error_is_a_clear_no(self):
        self.client.perm_exc = errors.UserNotParticipantError()
        self.assertIn("عضو این کانال نیستم", await self.adddst())

    async def test_banned_and_no_access_errors(self):
        self.client.perm_exc = errors.UserBannedInChannelError()
        self.assertIn("بن شده‌ام", await self.adddst())
        self.client.perm_exc = errors.ChannelPrivateError()
        self.assertIn("دسترسی ندارم", await self.adddst())

    async def test_when_the_check_itself_fails_the_bot_does_not_claim_it_is_not_admin(self):
        # the old bug: ANY failure of the lookup was shown as «I am not admin here»
        self.client.perm_error = True                          # get_permissions raises ValueError
        text = await self.adddst()
        self.assertIn("نتوانستم بررسی کنم", text)
        self.assertIn("ValueError", text)
        self.assertIn("ℹ️", text)
        self.assertNotIn("⚠️", text)
        self.assertNotIn("ادمین این کانال نیستم", text)
        self.assertIn(self.cid, self.state.targets)

    async def test_the_stored_hash_is_tried_when_the_id_cannot_be_looked_up(self):
        self.ch.min = True
        calls = []

        async def perm(target, uid):
            calls.append(target)
            if not isinstance(target, types.InputPeerChannel):
                raise ValueError("no entity for this id")
            return Perm(admin=True)

        self.client.get_permissions = perm
        text = await self.adddst()
        self.assertIn("دسترسی «ارسال پیام» در این کانال را دارم", text)
        self.assertEqual(len(calls), 2)


# ======================================================================= failure notices
class FailureNoticeTests(Base):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.state.add_source(SRC, {"title": "Source", "username": "src", "hash": 1})
        self.state.add_target(DST, {"title": "Dest", "username": "dst", "hash": 2})
        self.n = 0

    async def post(self):
        self.n += 1
        m = Msg(f"a post {self.n}", sender=None, chat=SRC)
        await self.g.on_message(Ev(self.client, m, "channel"))
        await self.g.queue.join()

    def notices(self):
        return [t for t in self.client.texts(OWNER) if "ارسال به بعضی کانال‌ها انجام نشد" in t]

    async def test_not_admin_is_confirmed_before_it_is_said(self):
        self.client.fail_forward = errors.ChatAdminRequiredError()
        self.client.perms[(DST, ME)] = Perm(admin=False)
        await self.post()
        [text] = self.notices()
        self.assertIn("ادمین این کانال نیستم", text)
        self.assertIn("«Guard»", text)
        self.assertIn("/checkdst", text)

    async def test_the_same_problem_is_reported_once_and_not_with_every_post(self):
        self.client.fail_forward = errors.ChatAdminRequiredError()
        await self.post()
        await self.post()
        await self.post()
        self.assertEqual(len(self.notices()), 1)

    async def test_telegram_refuses_although_the_account_looks_like_an_admin(self):
        self.client.fail_forward = errors.ChatWriteForbiddenError()
        self.client.perms[(DST, ME)] = Perm(admin=True)
        await self.post()
        [text] = self.notices()
        self.assertIn("ادمینِ این کانال به نظر می‌رسم", text)
        self.assertNotIn("را ادمین این کانال کن", text)

    async def test_a_lookup_that_fails_is_not_turned_into_an_accusation(self):
        self.client.fail_forward = errors.ChatAdminRequiredError()
        self.client.perm_error = True
        await self.post()
        [text] = self.notices()
        self.assertIn("احتمالاً", text)
        self.assertNotIn("ادمین این کانال نیستم", text)

    async def test_other_errors_do_not_blame_the_admin_rights(self):
        knobs.put(self.g.state.settings, "autocopy", False)        # (with it on, the bot copies such a post instead)
        self.client.fail_forward = errors.ChatForwardsRestrictedError()
        await self.post()
        [text] = self.notices()
        self.assertIn("/mode copy", text)
        self.assertNotIn("را ادمین این کانال کن", text)
        self.client.fail_forward = RuntimeError("boom")
        self.throttles_off()
        await self.post()
        self.assertIn("خطای تلگرام: RuntimeError", self.notices()[-1])

    async def test_checkdst_shows_the_real_state_of_every_channel(self):
        ok = types.Channel(1000000401, "Dest Ok", "ok", creator=True)
        nopost = types.Channel(1000000402, "Dest NoPost", "nopost",
                               admin_rights=types.ChatAdminRights(post_messages=False))
        for ch in (ok, nopost):
            self.client.entities[-(10 ** 12 + ch.id)] = ch
            self.state.add_target(-(10 ** 12 + ch.id), {"title": ch.title, "username": ch.username, "hash": 5})
        self.state.targets.pop(DST)
        unknown = -(10 ** 12 + 1000000403)                      # cannot even be found, and the lookup fails
        self.state.add_target(unknown, {"title": "Dest Unknown", "username": None, "hash": None})
        self.client.perm_exc = RuntimeError("boom")
        _, ev = await self.private_msg("/checkdst")
        text = "\n".join(ev.replies)
        self.assertIn("✅ Dest Ok", text)
        self.assertIn("⚠️ Dest NoPost", text)
        self.assertIn("Post Messages", text)
        self.assertIn("❓ Dest Unknown", text)
        self.assertIn("RuntimeError", text)
        self.assertIn("«Guard»", text)
        self.assertIn("بعد دوباره /checkdst بزن", text)

    async def test_checkdst_without_channels(self):
        self.state.targets.clear()
        _, ev = await self.private_msg("/بررسی")                # the Persian name works too
        self.assertIn("هنوز کانال مقصد", "\n".join(ev.replies))


# ======================================================================= weekly timers
class TimerBase(Base):
    cfg_over = {}

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.now = ts(2026, 11, 23, 10, 0)                     # Monday morning (Tehran time)
        self.g._now = lambda: self.now
        for num, title, username in (WEEKLY, OTHER):
            ch = types.Channel(num, title, username, creator=True)
            self.client.entities["@" + username] = ch
            self.client.entities[-(10 ** 12 + num)] = ch
            self.client.perms[(-(10 ** 12 + num), ME)] = Perm(admin=True)

    async def cmd(self, text, reply_to=None):
        _, ev = await self.private_msg(text, reply_to=reply_to)
        return "\n".join(ev.replies)

    @staticmethod
    def post(text="the weekly post", forwarded=True, **kw):
        fwd = SimpleNamespace(from_id=types.PeerChannel(1)) if forwarded else None
        return Msg(text, sender=OWNER, chat=OWNER, fwd_from=fwd, **kw)

    async def add(self, words="@weekly پنجشنبه 12:12", **kw):
        return await self.cmd("/addsched " + words, reply_to=self.post(**kw))

    def when(self):
        """The scheduled messages of the fake channel list, as 'channel: time in Tehran'."""
        return [(x["peer"][1], local(x["date"])) for x in self.client.scheduled]

    async def tick(self):
        await self.g._sched_tick()
        await settle()

    def owner_said(self, word):
        return [t for t in self.client.texts(OWNER) if word in t]


class CreateTests(TimerBase):
    async def test_a_forwarded_post_is_forwarded_on_thursday_at_12_12(self):
        self.now = ts(2026, 11, 26, 4, 55)                      # Thursday 04:55 - this very request
        text = await self.add()
        self.assertIn("تایمر 1 ساخته شد", text)
        self.assertEqual(self.when(), [(CHAN, "2026-11-26 12:12")])
        s = self.client.scheduled[0]
        self.assertEqual(s["how"], "forward")
        self.assertEqual(s["date"].tzinfo, timezone.utc)
        rec = self.state.schedules[1]
        self.assertEqual((rec["chan"], rec["day"], rec["time"], rec["mode"]), (CHAN, 3, "12:12", "forward"))
        self.assertEqual(rec["armed"]["st"], "armed")
        self.assertIn(rec["src"], self.client.saved)           # a private copy in Saved Messages
        self.assertIsNotNone(self.client.saved[rec["src"]].fwd_from)
        self.assertEqual(s["msg"].id, rec["src"])              # and that copy is what is scheduled
        for word in (weekly.tz_label("Asia/Tehran"), "/tz", "Saved Messages", "هر هفته", "/scheds"):
            self.assertIn(word, text)
        self.assertIn(THU, text)

    async def test_a_message_the_owner_typed_is_copied_without_a_forward_header(self):
        text = await self.add(forwarded=False)
        self.assertEqual(self.client.scheduled[0]["how"], "copy")
        self.assertEqual(self.state.schedules[1]["mode"], "copy")
        self.assertIn("کپی", text)
        self.assertIsNone(self.client.saved[self.state.schedules[1]["src"]].fwd_from)

    async def test_the_mode_can_be_chosen_in_the_command(self):
        await self.add("@weekly پنجشنبه 12:12 کپی")                         # a forwarded post, but as a copy
        self.assertEqual(self.client.scheduled[0]["how"], "copy")
        text = await self.add("@other پنجشنبه 12:12 فوروارد", forwarded=False)
        self.assertEqual(self.client.scheduled[1]["how"], "forward")
        self.assertIn("فوروارد‌شده نبود", text)                          # warned: it will show the sender

    async def test_persian_digits_two_word_days_and_the_persian_command_name(self):
        text = await self.cmd("/تایمر @weekly پنج شنبه ۱۲:۱۲", reply_to=self.post())
        self.assertIn("تایمر 1 ساخته شد", text)
        self.assertEqual(self.when(), [(CHAN, "2026-11-26 12:12")])

    async def test_a_channel_can_be_given_by_its_id(self):
        await self.add(f"{CHAN} پنجشنبه 12:12")
        self.assertEqual(self.when(), [(CHAN, "2026-11-26 12:12")])

    async def test_after_the_moment_it_waits_for_next_week(self):
        self.now = ts(2026, 11, 26, 13, 0)                      # Thursday 13:00: 12:12 is over
        text = await self.add()
        self.assertEqual(self.client.scheduled, [])
        self.assertIn("زمان این هفته گذشته", text)
        self.assertIn("2026-12-03", text)
        self.assertEqual(self.state.schedules[1]["armed"]["st"], "late")
        await settle()
        self.assertEqual(self.owner_said("ثبت نشد"), [])        # a new timer is no "missed week"
        self.now = ts(2026, 11, 27, 9, 0)                        # Friday: still the same week
        await self.tick()
        self.assertEqual(self.client.scheduled, [])
        self.now = ts(2026, 11, 28, 0, 5)                        # Saturday: the new week begins
        await self.tick()
        self.assertEqual(self.when(), [(CHAN, "2026-12-03 12:12")])
        await self.tick()                                        # and never twice for the same week
        self.assertEqual(len(self.client.scheduled), 1)

    async def test_too_close_to_the_moment_counts_as_over(self):
        self.now = ts(2026, 11, 26, 12, 11) + 30                 # 12:11:30 - Telegram would send it at once
        await self.add()
        self.assertEqual(self.client.scheduled, [])

    async def test_every_week_a_new_message_is_put_into_telegram(self):
        await self.add()                                         # Monday: this week's Thursday
        self.assertEqual(self.when(), [(CHAN, "2026-11-26 12:12")])
        self.now = ts(2026, 11, 25, 9)
        await self.tick()
        self.assertEqual(len(self.client.scheduled), 1)          # nothing new in the middle of the week
        self.now = ts(2026, 11, 28, 0, 5)
        await self.tick()
        self.now = ts(2026, 11, 30, 8)
        await self.tick()
        self.assertEqual(self.when(), [(CHAN, "2026-11-26 12:12"), (CHAN, "2026-12-03 12:12")])
        self.now = ts(2026, 12, 5, 0, 5)
        await self.tick()
        self.assertEqual(self.when()[-1], (CHAN, "2026-12-10 12:12"))
        self.assertEqual(len(self.client.scheduled), 3)

    async def test_a_week_the_bot_slept_through_is_reported(self):
        saved = self.client._save(self.post(), True)
        self.state.add_schedule({"chan": CHAN, "info": {"title": "Weekly News", "username": "weekly", "hash": 1},
                                 "day": 3, "time": "12:12", "mode": "forward", "src": saved.id, "on": True,
                                 "made": ts(2026, 11, 10), "since": ts(2026, 11, 10), "armed": None})
        self.now = ts(2026, 11, 26, 13, 0)                       # the bot wakes up after the moment
        await self.tick()
        self.assertEqual(self.client.scheduled, [])
        self.assertEqual(len(self.owner_said("در تلگرام ثبت نشد")), 1)
        await self.tick()
        self.assertEqual(len(self.owner_said("در تلگرام ثبت نشد")), 1)        # said once
        self.now = ts(2026, 11, 28, 0, 5)
        await self.tick()
        self.assertEqual(self.when(), [(CHAN, "2026-12-03 12:12")])          # and the next week is fine

    async def test_a_timer_survives_a_restart(self):
        await self.add()
        again = State.from_json(self.state.to_json())
        self.assertEqual(again.schedules[1]["armed"]["st"], "armed")
        self.assertEqual(again.schedules[1]["chan"], CHAN)

    async def test_the_message_already_waiting_in_telegram_is_adopted_not_doubled(self):
        at = datetime.fromtimestamp(ts(2026, 11, 26, 12, 12), timezone.utc)
        self.client.scheduled.append({"id": 77, "peer": ("peer", CHAN), "date": at, "how": "forward", "msg": None})
        await self.add()                                         # e.g. the state file was lost and rebuilt
        self.assertEqual(len(self.client.scheduled), 1)
        self.assertTrue(self.state.schedules[1]["armed"].get("adopted"))
        self.assertEqual(self.state.schedules[1]["armed"]["mid"], 77)

    async def test_the_owner_may_be_the_bot_account_itself(self):
        # owner = this very account: the commands are typed in «Saved Messages»
        self.g.cfg = type(self.g.cfg)(**{**self.g.cfg.__dict__, "owner_id": ME})
        r = Msg("a post from a channel", sender=ME, chat=ME, out=True, fwd_from=SimpleNamespace(from_id=1))
        self.client.saved[r.id] = r
        m = Msg("/addsched @weekly پنجشنبه 12:12", sender=ME, chat=ME, out=True)
        ev = Ev(self.client, m, "private", reply_to=r)
        await self.g.on_message(ev)
        self.assertIn("تایمر 1 ساخته شد", "\n".join(ev.replies))
        self.assertEqual(self.state.schedules[1]["src"], r.id)    # no second copy is made
        self.assertEqual(list(self.client.saved), [r.id])
        self.assertEqual(len(self.client.scheduled), 1)


class RefusalTests(TimerBase):
    async def test_help_text_when_nothing_is_given(self):
        text = await self.cmd("/addsched")
        self.assertIn("/addsched @channel پنجشنبه 12:12", text)
        self.assertEqual(self.state.schedules, {})

    async def test_it_needs_the_message_it_is_a_reply_to(self):
        text = await self.cmd("/addsched @weekly پنجشنبه 12:12")
        self.assertIn("ریپلای", text)
        self.assertEqual(self.state.schedules, {})

    async def test_channel_day_and_time_are_all_needed(self):
        self.assertIn("هر سه لازم است", await self.add("@weekly پنجشنبه"))
        self.assertIn("هر سه لازم است", await self.add("پنجشنبه 12:12"))
        self.assertIn("هر سه لازم است", await self.add("@weekly 12:12"))
        self.assertEqual(self.state.schedules, {})

    async def test_words_that_mean_nothing(self):
        text = await self.add("@weekly پنجشنبه 12:12 بلهبله")
        self.assertIn("را نفهمیدم", text)
        self.assertIn("فقط یک ساعت", await self.add("@weekly پنجشنبه 12:12 13:00"))
        self.assertIn("فقط یک روز", await self.add("@weekly پنجشنبه جمعه 12:12"))
        self.assertIn("فقط یک کانال", await self.add("@weekly @other پنجشنبه 12:12"))
        self.assertEqual(self.state.schedules, {})

    async def test_an_album_cannot_be_a_timer(self):
        self.assertIn("آلبوم", await self.add(grouped=555))
        self.assertEqual(self.state.schedules, {})

    async def test_an_empty_message_cannot_be_a_timer(self):
        self.assertIn("متن یا فایلی ندارد", await self.add(text=""))

    async def test_a_poll_can_only_be_forwarded(self):
        poll = types.MessageMediaPoll()
        self.assertIn("فقط می‌شود «فوروارد»", await self.add("@weekly پنجشنبه 12:12 کپی", media=poll))
        self.assertIn("تایمر 1 ساخته شد", await self.add("@weekly پنجشنبه 12:12 فوروارد", media=poll))

    async def test_unknown_channel_and_not_a_channel(self):
        self.assertIn("پیدا نشد", await self.add("@nothere پنجشنبه 12:12"))
        group = types.Channel(1000000500, "A group", "agroup", broadcast=False)
        self.client.entities["@agroup"] = group
        self.assertIn("«کانال» نیست", await self.add("@agroup پنجشنبه 12:12"))
        self.assertEqual(self.state.schedules, {})

    async def test_the_same_channel_day_and_time_twice(self):
        await self.add()
        text = await self.add()
        self.assertIn("از قبل تایمر 1 هست", text)
        self.assertEqual(len(self.state.schedules), 1)
        await self.add("@weekly پنجشنبه 18:00")                   # another time is fine
        self.assertEqual(len(self.state.schedules), 2)

    async def test_the_number_of_timers_is_limited(self):
        for i in range(scheduling.MAX_SCHEDULES):
            self.state.add_schedule({"chan": CHAN, "day": i % 7, "time": f"{i:02d}:00", "armed": None, "src": 1})
        self.assertIn(f"حداکثر {scheduling.MAX_SCHEDULES}", await self.add())

    async def test_only_the_owner_can_use_the_timer_commands(self):
        m, ev = await self.private_msg("/addsched @weekly پنجشنبه 12:12", sender=4444, reply_to=self.post())
        self.assertEqual(ev.replies, [])
        self.assertEqual(self.state.schedules, {})

    async def test_when_the_copy_cannot_be_kept_nothing_is_created(self):
        self.client.fail_saved = RuntimeError("disk full")
        text = await self.add()
        self.assertIn("Saved Messages", text)
        self.assertEqual(self.state.schedules, {})


class ChangeTests(TimerBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.add()                                         # timer 1: Thursday 12:12 in @weekly
        self.assertEqual(len(self.client.scheduled), 1)

    async def test_day_and_time_can_be_changed(self):
        text = await self.cmd("/editsched 1 جمعه 18:30")
        self.assertIn("تایمر 1 تغییر کرد", text)
        self.assertEqual(self.when(), [(CHAN, "2026-11-27 18:30")])      # the old one is gone
        self.assertEqual((self.state.schedules[1]["day"], self.state.schedules[1]["time"]), (4, "18:30"))

    async def test_the_channel_can_be_changed(self):
        await self.cmd("/editsched 1 @other")
        self.assertEqual(self.when(), [(CHAN2, "2026-11-26 12:12")])

    async def test_switch_off_and_on(self):
        await self.cmd("/editsched 1 خاموش")
        self.assertEqual(self.client.scheduled, [])
        self.assertFalse(self.state.schedules[1]["on"])
        text = await self.cmd("/تایمرها")
        self.assertIn("خاموش", text)
        await self.cmd("/editsched 1 روشن")
        self.assertEqual(self.when(), [(CHAN, "2026-11-26 12:12")])

    async def test_the_mode_can_be_switched(self):
        await self.cmd("/editsched 1 کپی")
        self.assertEqual(self.state.schedules[1]["mode"], "copy")
        self.assertEqual([x["how"] for x in self.client.scheduled], ["copy"])

    async def test_the_message_itself_can_be_replaced(self):
        old = self.state.schedules[1]["src"]
        new = self.post("a different post")
        text = await self.cmd("/editsched 1", reply_to=new)
        self.assertIn("تایمر 1 تغییر کرد", text)
        self.assertNotEqual(self.state.schedules[1]["src"], old)
        [only] = self.client.scheduled
        self.assertEqual(only["msg"].message, "a different post")

    async def test_edit_without_changes_puts_it_into_telegram_again(self):
        self.client.scheduled.clear()                            # the owner removed it by hand in the channel
        text = await self.cmd("/تایمرها")
        self.assertIn("/editsched 1", text)                       # the list says how to repair it
        text = await self.cmd("/editsched 1")
        self.assertIn("دوباره ثبت شد", text)
        self.assertEqual(self.when(), [(CHAN, "2026-11-26 12:12")])
        self.assertNotIn("پاک نشد", text)                        # it was not there: nothing could "fail to be removed"

    async def test_a_clash_with_another_timer_is_refused(self):
        await self.add("@weekly جمعه 18:30")
        self.assertIn("از قبل تایمر 2 هست", await self.cmd("/editsched 1 جمعه 18:30"))

    async def test_unknown_numbers_and_words(self):
        self.assertIn("وجود ندارد", await self.cmd("/editsched 9 جمعه"))
        self.assertIn("فرمت", await self.cmd("/editsched"))
        self.assertIn("را نفهمیدم", await self.cmd("/editsched 1 چیزی"))

    async def test_removing_a_timer_removes_the_message_waiting_in_telegram(self):
        text = await self.cmd("/rmsched 1")
        self.assertIn("تایمر 1 حذف شد", text)
        self.assertEqual(self.client.scheduled, [])
        self.assertEqual(self.state.schedules, {})
        self.assertIn("وجود ندارد", await self.cmd("/rmsched 1"))
        self.assertIn("فرمت", await self.cmd("/rmsched"))

    async def test_a_message_that_cannot_be_removed_is_reported(self):
        self.client.fail_request["DeleteScheduledMessagesRequest"] = errors.RPCError("no")
        text = await self.cmd("/rmsched 1")
        self.assertIn("نتوانستم", text)
        self.assertEqual(self.state.schedules, {})

    async def test_pause_takes_the_message_away_and_resume_puts_it_back(self):
        self.g._loop_ready = True
        await self.cmd("/pause")
        await asyncio.sleep(0.05)
        self.assertEqual(self.client.scheduled, [])
        self.assertIsNone(self.state.schedules[1]["armed"])
        self.now = ts(2026, 11, 24, 9)
        await self.cmd("/resume")
        await asyncio.sleep(0.05)
        self.assertEqual(self.when(), [(CHAN, "2026-11-26 12:12")])

    async def test_a_timer_added_while_paused_waits(self):
        self.state.set_setting("paused", True)
        text = await self.add("@other جمعه 09:00")
        self.assertIn("/resume", text)
        self.assertIsNone(self.state.schedules[2]["armed"])      # nothing was put into Telegram for the new timer
        self.assertEqual(len(self.client.scheduled), 1)          # (timer 1's message goes when the loop looks at it)


class ClockTests(TimerBase):
    async def test_the_time_zone_moves_every_timer(self):
        await self.add()
        self.assertEqual(self.client.scheduled[0]["date"].astimezone(timezone.utc).strftime("%H:%M"), "08:42")
        text = await self.cmd("/tz رم")
        self.assertIn("Europe/Rome", text)
        self.assertEqual(self.state.settings["tz"], "Europe/Rome")
        self.assertEqual(len(self.client.scheduled), 1)
        self.assertEqual(self.client.scheduled[0]["date"].astimezone(timezone.utc).strftime("%H:%M"), "11:12")
        self.assertEqual(self.client.scheduled[0]["date"].astimezone(timezone.utc).strftime("%Y-%m-%d"), "2026-11-26")

    async def test_the_clock_note_is_shown_until_the_zone_was_chosen(self):
        self.assertIn("/tz", await self.add())
        await self.cmd("/tz تهران")
        self.assertNotIn("اگر شهر دیگری هستی", await self.add("@other جمعه 09:00"))

    async def test_tz_without_words_shows_the_clock(self):
        text = await self.cmd("/tz")
        self.assertIn("Asia/Tehran", text)
        self.assertIn("2026-11-23 10:00", text)

    async def test_an_unknown_zone_is_refused_and_nothing_changes(self):
        await self.add()
        text = await self.cmd("/tz Nowhere/Land")
        self.assertIn("نشناختم", text)
        self.assertNotIn("tz", self.state.settings)
        self.assertEqual(self.when(), [(CHAN, "2026-11-26 12:12")])

    async def test_the_first_day_of_the_week(self):
        await self.add()
        self.assertIn("شنبه", await self.cmd("/weekstart"))
        text = await self.cmd("/weekstart دوشنبه")
        self.assertIn("دوشنبه", text)
        self.assertEqual(self.state.settings["weekstart"], 0)
        self.assertEqual(self.when(), [(CHAN, "2026-11-26 12:12")])
        self.assertIn("نشناختم", await self.cmd("/weekstart سلام"))

    async def test_status_counts_the_timers(self):
        await self.add()
        self.assertIn("تایمرهای هفتگی: 1", await self.cmd("/status"))


class ListTests(TimerBase):
    async def test_the_list_shows_each_timer_and_checks_with_telegram(self):
        self.assertIn("هنوز تایمری نساخته‌ای", await self.cmd("/scheds"))
        await self.add()
        text = await self.cmd("/scheds")
        self.assertIn("Weekly News", text)
        self.assertIn(f"هر {THU} ساعت 12:12", text)
        self.assertIn("(در تلگرام تأیید شد)", text)
        self.assertIn(f"اول هفته: {weekly.DAY_NAMES[5]}", text)

    async def test_after_the_moment_the_list_does_not_cry_wolf(self):
        await self.add()
        self.client.scheduled.clear()                            # Telegram published it: it left the waiting list
        self.now = ts(2026, 11, 26, 15, 0)                       # Thursday afternoon
        text = await self.cmd("/scheds")
        self.assertIn("طبق برنامه منتشر شده", text)
        self.assertIn("2026-12-03", text)                        # and when the next one comes
        self.assertNotIn("پیدایش نکردم", text)
        self.assertEqual(self.owner_said("ثبت نشد"), [])

    async def test_a_message_removed_by_hand_is_noticed(self):
        await self.add()
        self.client.scheduled.clear()
        self.assertIn("پیدایش نکردم", await self.cmd("/scheds"))

    async def test_checkdst_includes_the_timer_channels(self):
        await self.add()
        text = await self.cmd("/checkdst")
        self.assertIn("Weekly News", text)
        self.assertIn("تایمر 1", text)
        self.assertIn("✅", text)


class ProblemTests(TimerBase):
    async def test_not_admin_is_explained_and_fixed_by_itself_later(self):
        ch = self.client.entities["@weekly"]
        ch.creator = None                                        # not an admin of the channel (yet)
        self.client.perms[(CHAN, ME)] = Perm(admin=False)
        self.client.fail_schedule = errors.ChatAdminRequiredError()
        text = await self.add()
        self.assertIn("تایمر 1 ساخته شد", text)                  # the timer exists, so it can be repaired
        self.assertIn("⚠️ ثبت نشد", text)
        self.assertIn("ادمین این کانال نیستم", text)
        self.assertIn("«Guard»", text)
        self.assertEqual(self.client.scheduled, [])
        self.assertEqual(self.state.schedules[1]["armed"]["st"], "error")
        # the owner makes the account an admin; the bot tries again by itself after a while
        self.client.fail_schedule = None
        self.client.perms[(CHAN, ME)] = Perm(admin=True)
        await self.tick()
        self.assertEqual(self.client.scheduled, [])              # too early to try again
        self.now += scheduling.SCHED_RETRY + 1
        await self.tick()
        self.assertEqual(self.when(), [(CHAN, "2026-11-26 12:12")])
        self.assertEqual(self.state.schedules[1]["armed"]["st"], "armed")

    async def test_the_owner_is_told_about_a_failure_of_the_loop(self):
        await self.add()
        rec = self.state.schedules[1]
        rec["armed"] = None
        self.client.scheduled.clear()                            # (nothing of ours is waiting in the channel)
        self.client.fail_schedule = errors.ScheduleTooMuchError()
        await self.tick()
        told = self.owner_said("نتوانستم پست این هفته را در تلگرام ثبت کنم")
        self.assertEqual(len(told), 1)
        self.assertIn("بیش از حد پیام", told[0])
        self.now += scheduling.SCHED_RETRY + 1
        await self.tick()
        self.assertEqual(len(self.owner_said("نتوانستم پست این هفته را در تلگرام ثبت کنم")), 1)   # not nagging

    async def test_a_lost_saved_copy_is_reported(self):
        await self.add()
        rec = self.state.schedules[1]
        del self.client.saved[rec["src"]]
        rec["armed"] = None
        await self.tick()
        self.assertIn("Saved Messages", rec["armed"]["err"])
        self.assertEqual(len(self.owner_said("نتوانستم پست این هفته")), 1)

    async def test_a_timer_that_fails_does_not_stop_the_others(self):
        await self.add()
        await self.add("@other پنجشنبه 12:12")
        for rec in self.state.schedules.values():
            rec["armed"] = None
        self.client.scheduled.clear()
        del self.client.saved[self.state.schedules[1]["src"]]
        await self.tick()
        self.assertEqual(self.when(), [(CHAN2, "2026-11-26 12:12")])


# ======================================================================= the guide
class GuideTests(TimerBase):
    async def test_the_timer_guide_is_reachable_by_several_words(self):
        pages = set()
        for word in ("تایمر", "timer", "زمان‌بندی", "هفتگی", "schedule"):
            text = await self.cmd(f"/help {word}")
            self.assertIn("/addsched @mychannel پنجشنبه 12:12", text, word)
            pages.add(text)
        self.assertEqual(len(pages), 1)
        for word in ("/checkdst", "/scheds", "/editsched", "/rmsched", "/tz", "/weekstart", "Saved Messages",
                     "Post Messages", "فوروارد", "کپی"):
            self.assertIn(word, text)

    async def test_the_main_help_and_the_lists_mention_the_new_things(self):
        self.assertIn("/help تایمر", await self.cmd("/help"))
        commands = await self.cmd("/help دستورها")
        for word in ("/addsched", "/checkdst", "/tz"):
            self.assertIn(word, commands)
        problems = await self.cmd("/help مشکل")
        self.assertIn("/checkdst", problems)
        self.assertIn("ادمین نیستم", problems)
        self.assertIn("/help فوروارد", await self.cmd("/help"))

    async def test_the_guide_fits_in_a_few_messages(self):
        import texts
        parts = texts.chunk(texts.HELP_TIMER)
        self.assertLessEqual(len(parts), 2)
        self.assertTrue(all(len(p) <= 3900 for p in parts))

    async def test_other_help_pages_are_still_found(self):
        for word, needle in (("ادمین", "!پذیرش"), ("فوروارد", "/addsrc"), ("ربات‌ها", "/addbot"),
                             ("امنیت", "!لینک")):
            self.assertIn(needle, await self.cmd(f"/help {word}"), word)


if __name__ == "__main__":
    unittest.main()
