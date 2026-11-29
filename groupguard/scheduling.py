"""Weekly timer posts - one message, put into a channel every week, at a fixed day and time.

How it works (also explained to the owner in /help تایمر):
  * the owner forwards (or writes) the post to the bot and replies to it with
        /addsched @channel پنجشنبه 12:12
    The bot keeps a private copy of that message in this account's Saved Messages.
  * every week (from the first day of the week) the bot puts that message into the channel as a
    *scheduled* message for the chosen day and time. Telegram itself publishes it at that moment -
    even when this bot is asleep (Render Free) - so the bot only has to be awake once a week.
  * the bot never schedules closer than SCHED_MARGIN seconds to the moment (Telegram would send such
    a message at once), and never twice for the same moment (it looks at the channel's scheduled list).

Mixed into GroupGuard (see bot.py).
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from telethon import utils
from telethon.tl import functions, types

import weekly
from commands import Command, norm, parse_switch
from common import log, media_kind

SCHED_POLL = 300             # seconds between two looks at the timers
SCHED_RETRY = 1800           # a failed attempt is repeated after this many seconds
SCHED_MARGIN = 120           # never schedule a message closer than this to its moment
MAX_SCHEDULES = 20
# words that may be written in the command but mean nothing to it
_FILLER = frozenset({"ساعت", "هر", "هفته", "هفتگی", "برای", "روز", "در", "کانال"})
_MODE_FORWARD = frozenset({"forward", "فوروارد"})
_MODE_COPY = frozenset({"copy", "کپی"})
_MODE_TEXT = {"forward": "فوروارد (با «Forwarded from»)", "copy": "کپی (بدون «Forwarded from»)"}


class ScheduleMixin:
    # ----------------------------------------------------------------- set-up
    def _init_schedule(self) -> None:
        self._sched_lock = asyncio.Lock()
        self._loop_ready = False             # set by the loop a few seconds after start

    def _schedule_handlers(self) -> dict:
        return {
            "addsched": self._o_addsched,
            "scheds": self._o_scheds,
            "rmsched": self._o_rmsched,
            "editsched": self._o_editsched,
            "tz": self._o_tz,
            "weekstart": self._o_weekstart,
        }

    def _now(self) -> float:
        return time.time()

    def _tz(self):
        """(tzinfo, name) of the clock the timers use."""
        name = self.state.settings.get("tz") or self.cfg.timezone or weekly.DEFAULT_TZ
        return weekly.resolve_tz(name) or weekly.resolve_tz(weekly.DEFAULT_TZ)

    def _weekstart(self) -> int:
        v = self.state.settings.get("weekstart")
        return v if isinstance(v, int) and 0 <= v <= 6 else weekly.DEFAULT_WEEKSTART

    def _sched_poke(self) -> None:
        """Look at all timers soon (after /pause, /resume ...)."""
        if getattr(self, "_loop_ready", False):
            self._spawn(self._sched_tick())

    # ---------------------------------------------------------- the background loop
    async def _sched_loop(self) -> None:
        await asyncio.sleep(3)                 # let the connection settle
        self._loop_ready = True
        while True:
            try:
                await self._sched_tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("timer loop failed")
            await asyncio.sleep(SCHED_POLL)

    async def _sched_tick(self) -> None:
        for sid in list(self.state.schedules):
            try:
                async with self._sched_lock:
                    await self._sched_one(sid)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("timer %s failed", sid)

    # ------------------------------------------------------------- Telegram calls
    @staticmethod
    def _first_id(res) -> Optional[int]:
        if isinstance(res, (list, tuple)):
            res = res[0] if res else None
        mid = getattr(res, "id", None)
        return mid if isinstance(mid, int) else None

    async def _scheduled_list(self, peer) -> Optional[List[Tuple[int, float]]]:
        """[(message id, unix time)] of the messages Telegram holds back in this channel; None if unknown."""
        try:
            res = await self.client(functions.messages.GetScheduledHistoryRequest(peer=peer, hash=0))
        except Exception as e:
            log.debug("scheduled list failed: %s", type(e).__name__)
            return None
        out: List[Tuple[int, float]] = []
        for m in getattr(res, "messages", None) or []:
            mid, date = getattr(m, "id", None), getattr(m, "date", None)
            ts = date.timestamp() if hasattr(date, "timestamp") else date
            if isinstance(mid, int) and isinstance(ts, (int, float)):
                out.append((mid, float(ts)))
        return out

    async def _save_content(self, event, r, mode: str) -> int:
        """Keep a private copy of the post in this account's Saved Messages (so that it survives the
        owner clearing the chat). -> the id of the copy there."""
        if event.chat_id == getattr(self.me, "id", None):
            return r.id                                    # it already is in Saved Messages
        if mode == "copy":
            res = await self._retry(lambda: self.client.send_message("me", r))
        else:
            res = await self._retry(lambda: self.client.forward_messages("me", r))
        mid = self._first_id(res)
        if mid is None:                                    # Telegram did not say: take the newest message
            last = await self.client.get_messages("me", limit=1)
            mid = self._first_id(last)
        if mid is None:
            raise RuntimeError("no id")
        return mid

    async def _arm(self, rec: dict, at: float) -> Tuple[bool, str, Optional[int]]:
        """Put this week's post into the channel's own schedule at `at`.
        -> (ok, reason when not ok / "adopted" when it was already there, id of the scheduled message)"""
        if at - self._now() < SCHED_MARGIN:
            return False, "زمان خیلی نزدیک است.", None
        info = rec.get("info") or {}
        peer = await self._peer_for(rec["chan"], info)
        if peer is None:
            return False, "کانال پیدا نشد (آیدی یا دسترسی نامعتبر).", None
        try:
            msg = await self.client.get_messages("me", ids=rec["src"])
        except Exception as e:
            return False, f"نتوانستم پیام ذخیره‌شده را بخوانم ({type(e).__name__}).", None
        if isinstance(msg, (list, tuple)):
            msg = msg[0] if msg else None
        if msg is None:
            return False, ("نسخهٔ ذخیره‌شدهٔ پیام (در Saved Messages) پیدا نشد؛ شاید پاک شده. "
                           "پیام را دوباره بفرست، روی آن ریپلای کن و بنویس: /editsched شماره‌ی‌تایمر"), None
        # an earlier, half-finished try (or a lost state file) may already have put it there
        existing = await self._scheduled_list(peer)
        for mid, ts in existing or []:
            if abs(ts - at) < 1:
                return True, "adopted", mid
        when = datetime.fromtimestamp(at, timezone.utc)
        try:
            if rec.get("mode") == "copy":
                if getattr(msg, "entities", None):
                    msg.entities = self._sendable(msg.entities)      # a mention-by-id cannot be re-sent
                res = await self._retry(lambda: self.client.send_message(peer, msg, schedule=when))
            else:
                res = await self._retry(lambda: self.client.forward_messages(peer, msg, schedule=when))
        except Exception as e:
            log.warning("scheduling for %s failed: %s", rec["chan"], type(e).__name__)
            _key, why = await self._why(e, rec["chan"], info)
            return False, why, None
        mid = self._first_id(res)
        if mid is None:                                    # find it by its time
            for m, ts in (await self._scheduled_list(peer)) or []:
                if abs(ts - at) < 1:
                    mid = m
        return True, "", mid

    async def _disarm(self, rec: dict, armed: dict) -> bool:
        """Take the message that is waiting in the channel's schedule away. True if it is gone."""
        peer = await self._peer_for(rec["chan"], rec.get("info") or {})
        if peer is None:
            return False
        mid = armed.get("mid")
        at = armed.get("at", 0)
        waiting = await self._scheduled_list(peer)                # None = Telegram did not say
        if waiting is not None:
            # only a message waiting for exactly OUR moment is ours (ids of scheduled messages can be reused)
            hit = [m for m, ts in waiting if abs(ts - at) < 1]
            if not hit:
                return True                                        # published, or already removed by hand
            mid = mid if mid in hit else hit[0]
        if mid is None:
            return False
        try:
            await self.client(functions.messages.DeleteScheduledMessagesRequest(peer=peer, id=[mid]))
            return True
        except Exception as e:
            log.warning("could not remove a scheduled message: %s", type(e).__name__)
            return False

    # --------------------------------------------------------------- the heart
    async def _sched_one(self, sid: int, notify: bool = True) -> Tuple[str, str]:
        """Bring ONE timer into the right state for this week.  (Call it with _sched_lock held.)
        -> (state, detail): "armed" | "late" | "error" | "off" | "paused" | "gone"."""
        rec = self.state.schedules.get(sid)
        if rec is None:
            return "gone", ""
        tz, _name = self._tz()
        now = self._now()
        hhmm = weekly.parse_time(rec.get("time")) or (12, 12)
        p = weekly.plan(now, int(rec["day"]), hhmm, tz, self._weekstart(), SCHED_MARGIN)
        armed = rec.get("armed") or None
        on = bool(rec.get("on", True))
        want = on and not self.state.paused

        # a message waiting in Telegram that must not stay: the timer was switched off / paused,
        # or it was put there for another moment than the one the settings say now
        if armed and armed.get("st") == "armed" and armed.get("at", 0) > now and (
                not want or armed.get("at") != p["at"]):
            gone = await self._disarm(rec, armed)
            rec["armed"] = armed = None
            self.state.touch()
            if not gone and notify:
                self._spawn(self.notify_owner(
                    f"⚠️ تایمر {sid}: نتوانستم پیام زمان‌بندی‌شدهٔ قبلی را از کانال پاک کنم. "
                    "داخل خود کانال کنار جعبهٔ پیام روی آیکون ساعت بزن و آن را پاک کن، وگرنه در زمان قبلی منتشر می‌شود."))
        if not want:
            return ("paused" if on else "off"), ""

        same = bool(armed) and armed.get("week") == p["week"] and armed.get("at") == p["at"]
        if same and armed.get("st") in ("armed", "late"):
            return armed["st"], ""

        if not p["future"]:                                # this week's moment is gone (or too close)
            failed = same and armed.get("st") == "error"
            rec["armed"] = {"week": p["week"], "at": p["at"], "st": "late"}
            self.state.touch()
            since = max(rec.get("since") or rec.get("made") or 0, self.state.settings.get("resumed_at") or 0)
            if notify and (failed or since < weekly.week_start_ts(now, tz, self._weekstart())):
                self._spawn(self.notify_owner(
                    f"⚠️ تایمر {sid}: پست این هفته ({weekly.fmt_when(p['at'], tz, _name)}) در تلگرام ثبت نشد"
                    + (f" ({armed.get('err')})" if failed and armed.get("err") else "")
                    + ". از هفتهٔ بعد دوباره ادامه می‌دهد."))
            return "late", ""

        if same and now < armed.get("retry", 0):           # failed a moment ago: wait before trying again
            return "error", armed.get("err", "")

        ok, why, mid = await self._arm(rec, p["at"])
        if ok:
            rec["armed"] = {"week": p["week"], "at": p["at"], "mid": mid, "st": "armed"}
            if why == "adopted":
                rec["armed"]["adopted"] = True
            self.state.touch()
            return "armed", why
        rec["armed"] = {"week": p["week"], "at": p["at"], "st": "error", "err": why, "retry": now + SCHED_RETRY}
        self.state.touch()
        if notify and self._allow(("sched-err", sid, p["week"], why[:30]), 6 * 3600):
            self._spawn(self.notify_owner(
                f"⚠️ تایمر {sid}: نتوانستم پست این هفته را در تلگرام ثبت کنم.\n{why}\n"
                "بعد از درست‌کردنش خودم دوباره تلاش می‌کنم (یا /scheds بزن)."))
        return "error", why

    async def _clear_armed(self, rec: dict, notify: bool = True) -> bool:
        """Take away what is waiting in Telegram for this timer and forget it. True if nothing is left there."""
        armed = rec.get("armed") or None
        gone = True
        if armed and armed.get("st") == "armed" and armed.get("at", 0) > self._now():
            gone = await self._disarm(rec, armed)
        rec["armed"] = None
        self.state.touch()
        return gone

    async def _rearm_all(self) -> List[str]:
        """After the clock or the first day of the week changed: put every timer back."""
        lines = []
        tz, name = self._tz()
        for sid, rec in list(self.state.schedules.items()):
            async with self._sched_lock:
                if not await self._clear_armed(rec):
                    lines.append(f"⚠️ تایمر {sid}: پیام قبلی از کانال پاک نشد؛ خودت پاکش کن (آیکون ساعت داخل کانال).")
                code, _d = await self._sched_one(sid, notify=False)
            lines.append(f"• تایمر {sid}: {self._sched_state_text(rec, code, _d)}")
        return lines

    # ---------------------------------------------------------------- display
    def _sched_state_text(self, rec: dict, code: str, detail: str = "") -> str:
        tz, name = self._tz()
        hhmm = weekly.parse_time(rec.get("time")) or (12, 12)
        nxt = weekly.next_publish(self._now(), int(rec["day"]), hhmm, tz, self._weekstart(), SCHED_MARGIN)
        armed = rec.get("armed") or {}
        if code == "armed":
            at = armed.get("at", nxt)
            if at <= self._now():                      # its moment has passed: Telegram has published it
                return (f"✅ پست این هفته ({weekly.fmt_when(at, tz, name)}) طبق برنامه منتشر شده؛ "
                        f"پست بعدی: {weekly.fmt_when(nxt, tz, name)}")
            return f"✅ در تلگرام ثبت شد برای {weekly.fmt_when(at, tz, name)}"
        if code == "late":
            return f"⏳ زمان این هفته گذشته؛ پست بعدی: {weekly.fmt_when(nxt, tz, name)}"
        if code == "error":
            return f"⚠️ ثبت نشد: {detail or armed.get('err') or '؟'}"
        if code == "paused":
            return "⏸ انتشار متوقف است (/resume)"
        if code == "off":
            return "⏸ خاموش"
        return "؟"

    def _sched_label(self, sid: int, rec: dict) -> str:
        day = weekly.DAY_NAMES[int(rec["day"])]
        return (f"{sid}) {self._chan_label(rec['chan'], rec.get('info') or {})}\n"
                f"   هر {day} ساعت {rec['time']} — {_MODE_TEXT.get(rec.get('mode'), rec.get('mode'))}")

    def _sched_usage(self) -> str:
        return ("⏰ تایمر هفتگی — هر هفته یک پیام را در یک کانال می‌گذارد.\n\n"
                "۱) پیام را برای من بفرست (یا یک پیام فوروارد‌شده را همین‌جا برایم فوروارد کن).\n"
                "۲) روی همان پیام ریپلای کن و بنویس:\n"
                "/addsched @channel پنجشنبه 12:12\n"
                "(فارسی: /تایمر @channel پنجشنبه 12:12)\n\n"
                "• کانال: @username یا آیدی عددی (-100...)\n"
                "• اگر پیام فوروارد‌شده باشد «فوروارد» می‌شود؛ اگر خودت نوشته باشی «کپی» می‌شود. "
                "با نوشتن «فوروارد» یا «کپی» آخر دستور می‌شود عوضش کرد.\n"
                "راهنمای کامل: /help تایمر")

    # ---------------------------------------------------------------- parsing
    def _parse_sched_words(self, raw: List[str]) -> Tuple[dict, Optional[str]]:
        """The words of /addsched or /editsched -> ({"chan", "day", "time", "mode", "on"}, error)."""
        out: dict = {}
        for tok in weekly.join_day_words(list(raw)):
            n = norm(tok)
            if n in _FILLER:
                continue
            if self._is_chan_token(tok):
                if "chan" in out:
                    return out, "فقط یک کانال بنویس."
                out["chan"] = tok
            elif weekly.parse_day(n) is not None:
                if "day" in out:
                    return out, "فقط یک روز بنویس."
                out["day"] = weekly.parse_day(n)
            elif weekly.parse_time(n) is not None:
                if "time" in out:
                    return out, "فقط یک ساعت بنویس."
                out["time"] = weekly.parse_time(n)
            elif n in _MODE_FORWARD:
                out["mode"] = "forward"
            elif n in _MODE_COPY:
                out["mode"] = "copy"
            elif parse_switch(n) is not None:
                out["on"] = parse_switch(n)
            else:
                return out, (f"«{tok}» را نفهمیدم. روز را مثل «پنجشنبه» و ساعت را مثل «12:12» بنویس "
                             "(ساعت ۲۴ساعته).")
        return out, None

    async def _pick_broadcast(self, tok: str):
        """A token -> (channel entity, None) or (None, Persian error)."""
        try:
            ent = await self._resolve_entity(tok)
        except Exception as e:
            return None, (f"❌ کانال «{tok}» پیدا نشد ({e}). مطمئن شو اکانت ربات عضو آن کانال است، "
                          "یا آیدی عددی (-100...) بده.")
        if not (isinstance(ent, types.Channel) and getattr(ent, "broadcast", False)):
            return None, "❌ این یک «کانال» نیست (گروه یا کاربر است)."
        return ent, None

    def _dup_schedule(self, chan: int, day: int, time_str: str, ignore: Optional[int] = None) -> Optional[int]:
        for sid, rec in self.state.schedules.items():
            if sid != ignore and rec.get("chan") == chan and rec.get("day") == day and rec.get("time") == time_str:
                return sid
        return None

    async def _content_of(self, event, mode_given: Optional[str]) -> Tuple[Optional[object], Optional[str], str]:
        """The message the command was written as a reply to -> (message, error, mode)."""
        r = await event.get_reply_message() if event.is_reply else None
        if r is None:
            return None, None, mode_given or "forward"
        mode = mode_given or ("forward" if getattr(r, "fwd_from", None) else "copy")
        if getattr(r, "grouped_id", None):
            return None, ("❌ آلبوم (چند عکس/فایل با هم) را نمی‌توانم تایمری کنم. "
                          "یک پیام تکی بفرست (اگر چند عکس می‌خواهی، آن‌ها را در یک عکس یا یک پیام جمع کن)."), mode
        if mode == "copy" and media_kind(r) == "other":
            return None, "❌ نظرسنجی/موقعیت/مخاطب را فقط می‌شود «فوروارد» کرد؛ آخر دستور بنویس: فوروارد", mode
        if not (r.message or "").strip() and media_kind(r) == "none":
            return None, "❌ این پیام متن یا فایلی ندارد.", mode
        return r, None, mode

    # --------------------------------------------------------------- commands
    async def _o_addsched(self, event, cmd: Command) -> str:
        if not cmd.raw:
            return self._sched_usage()
        f, err = self._parse_sched_words(cmd.raw)
        if err:
            return "❌ " + err + "\n\n" + self._sched_usage()
        if "chan" not in f or "day" not in f or "time" not in f:
            return "❌ کانال، روز و ساعت هر سه لازم است.\n\n" + self._sched_usage()
        if len(self.state.schedules) >= MAX_SCHEDULES:
            return f"❌ حداکثر {MAX_SCHEDULES} تایمر می‌شود ساخت. یکی را با /rmsched پاک کن."
        r, err, mode = await self._content_of(event, f.get("mode"))
        if err:
            return err
        if r is None:
            return ("❌ اول باید پیام را مشخص کنی: آن را برای من بفرست (یا فوروارد کن)، "
                    "روی همان پیام ریپلای کن و دستور را بنویس.\n\n" + self._sched_usage())
        ent, err = await self._pick_broadcast(f["chan"])
        if err:
            return err
        cid = utils.get_peer_id(ent)
        info = {"title": ent.title, "username": ent.username, "hash": ent.access_hash}
        time_str = weekly.fmt_time(*f["time"])
        dup = self._dup_schedule(cid, f["day"], time_str)
        if dup is not None:
            return (f"❌ برای این کانال در همین روز و ساعت از قبل تایمر {dup} هست. "
                    f"آن را عوض کن (/editsched {dup}) یا پاک کن (/rmsched {dup}).")
        try:
            mid = await self._save_content(event, r, mode)
        except Exception as e:
            _k, why = await self._why(e, cid, info)
            return f"❌ نتوانستم نسخهٔ پیام را در Saved Messages نگه دارم: {why}"
        now = self._now()
        sid = self.state.add_schedule({
            "chan": cid, "info": info, "day": f["day"], "time": time_str, "mode": mode, "src": mid,
            "on": True, "made": now, "since": now, "armed": None})
        rec = self.state.schedules[sid]
        verdict, why = await self._channel_access(ent, cid, info)
        async with self._sched_lock:
            code, detail = await self._sched_one(sid, notify=False)
        tz, name = self._tz()
        lines = [f"✅ تایمر {sid} ساخته شد.",
                 f"• کانال: {self._chan_label(cid, info)}",
                 f"• هر {weekly.DAY_NAMES[f['day']]} ساعت {time_str} ({weekly.tz_label(name)})",
                 f"• نوع: {_MODE_TEXT[mode]}"]
        if mode == "forward" and not getattr(r, "fwd_from", None):
            lines.append("  (این پیام فوروارد‌شده نبود؛ در کانال با اسم فرستنده‌اش دیده می‌شود. "
                         "اگر نمی‌خواهی، ریپلای را با «کپی» تکرار کن.)")
        lines.append("")
        lines.append(self._sched_state_text(rec, code, detail))
        if code == "armed":
            lines.append("(داخل کانال، کنار جعبهٔ پیام، آیکون ساعت ← پیام زمان‌بندی‌شده را می‌بینی.)")
        if verdict == "no" and code != "error":
            lines.append(f"⚠️ {why}؛ {self._me_label()} را ادمین کانال کن و «ارسال پیام‌ها» را بده (/checkdst).")
        lines.append("")
        lines.append(f"🔁 از این پس هر هفته (از {weekly.DAY_NAMES[self._weekstart()]}) ربات همین پیام را برای "
                     f"{weekly.DAY_NAMES[f['day']]} ساعت {time_str} در کانال می‌گذارد؛ لازم نیست دوباره چیزی بنویسی.")
        lines.append("📌 نسخهٔ پیام در Saved Messages همین اکانت نگه‌داری می‌شود؛ آن را پاک نکن.")
        if not self.state.settings.get("tz_set"):
            lines.append(f"🕐 ساعت را {weekly.tz_label(name)} حساب کردم (الان آنجا {datetime.fromtimestamp(now, tz):%H:%M} است). "
                         "اگر شهر دیگری هستی بنویس: /tz رم  (همهٔ تایمرها خودکار درست می‌شوند). فهرست: /scheds")
        return "\n".join(lines)

    async def _o_scheds(self, event, cmd: Command) -> str:
        if not self.state.schedules:
            return "هنوز تایمری نساخته‌ای.\n\n" + self._sched_usage()
        tz, name = self._tz()
        now = self._now()
        lines = [f"⏰ تایمرهای هفتگی — ساعت‌ها {weekly.tz_label(name)}؛ اول هفته: {weekly.DAY_NAMES[self._weekstart()]}",
                 f"الان: {datetime.fromtimestamp(now, tz):%Y-%m-%d %H:%M}"]
        async with self._sched_lock:
            for sid, rec in self.state.schedules.items():
                code, detail = await self._sched_one(sid, notify=False)
                text = self._sched_state_text(rec, code, detail)
                waiting = code == "armed" and (rec.get("armed") or {}).get("at", 0) > now
                live = await self._live_check(sid, rec) if waiting else ""
                lines.append("\n" + self._sched_label(sid, rec) + "\n   " + text + live)
        lines.append("\nعوض‌کردن: /editsched 1 ...   |   حذف: /rmsched 1   |   راهنما: /help تایمر")
        return "\n".join(lines)

    async def _live_check(self, sid: int, rec: dict) -> str:
        """Ask Telegram whether the message is really waiting in the channel."""
        armed = rec.get("armed") or {}
        peer = await self._peer_for(rec["chan"], rec.get("info") or {})
        lst = await self._scheduled_list(peer) if peer is not None else None
        if lst is None:
            return ""
        if any(abs(ts - armed.get("at", 0)) < 1 for _m, ts in lst):
            return " (در تلگرام تأیید شد)"
        return ("\n   ⚠️ ولی در فهرست زمان‌بندی‌شدهٔ کانال پیدایش نکردم (شاید خودت پاکش کرده‌ای). "
                f"برای ثبت دوباره: /editsched {sid}")

    async def _o_rmsched(self, event, cmd: Command) -> str:
        n = norm(cmd.raw[0]) if cmd.raw else ""
        if not n.isdigit():
            return "فرمت: /rmsched 1   (شمارهٔ تایمر را از /scheds ببین)"
        sid = int(n)
        rec = self.state.schedules.get(sid)
        if rec is None:
            return f"تایمر {sid} وجود ندارد. /scheds"
        async with self._sched_lock:
            gone = await self._clear_armed(rec)
            self.state.remove_schedule(sid)
        text = f"✅ تایمر {sid} حذف شد."
        if not gone:
            text += ("\n⚠️ نتوانستم پیام زمان‌بندی‌شده را از کانال پاک کنم؛ داخل کانال (آیکون ساعت کنار جعبهٔ پیام) "
                     "خودت پاکش کن، وگرنه در زمانش منتشر می‌شود.")
        return text

    async def _o_editsched(self, event, cmd: Command) -> str:
        usage = ("فرمت: /editsched 1 جمعه 18:30   ← روز/ساعت عوض شود\n"
                 "/editsched 1 @otherchannel   ← کانال عوض شود\n"
                 "/editsched 1 خاموش   |   /editsched 1 روشن\n"
                 "/editsched 1 کپی   |   /editsched 1 فوروارد\n"
                 "برای عوض‌کردنِ خودِ پیام: پیام تازه را بفرست، رویش ریپلای کن و بنویس: /editsched 1\n"
                 "(شمارهٔ تایمر را از /scheds ببین)")
        n = norm(cmd.raw[0]) if cmd.raw else ""
        if not n.isdigit():
            return usage
        sid = int(n)
        rec = self.state.schedules.get(sid)
        if rec is None:
            return f"تایمر {sid} وجود ندارد. /scheds"
        f, err = self._parse_sched_words(cmd.raw[1:])
        if err:
            return "❌ " + err + "\n\n" + usage
        r = None
        mode = f.get("mode") or rec.get("mode") or "forward"
        if event.is_reply:
            r, err, mode = await self._content_of(event, f.get("mode"))
            if err:
                return err
        info, cid = rec.get("info") or {}, rec["chan"]
        if "chan" in f:
            ent, err = await self._pick_broadcast(f["chan"])
            if err:
                return err
            cid = utils.get_peer_id(ent)
            info = {"title": ent.title, "username": ent.username, "hash": ent.access_hash}
        day = f.get("day", rec["day"])
        time_str = weekly.fmt_time(*f["time"]) if "time" in f else rec["time"]
        dup = self._dup_schedule(cid, day, time_str, ignore=sid)
        if dup is not None:
            return f"❌ برای این کانال در همین روز و ساعت از قبل تایمر {dup} هست."
        content = None
        if r is not None:
            try:
                content = await self._save_content(event, r, mode)
            except Exception as e:
                _k, why = await self._why(e, cid, info)
                return f"❌ نتوانستم نسخهٔ پیام را نگه دارم: {why}"
        nothing = not f and r is None              # "/editsched 1" alone: put it into Telegram's schedule again
        changed = (nothing or cid != rec["chan"] or day != rec["day"] or time_str != rec["time"]
                   or content is not None or mode != rec.get("mode")
                   or ("on" in f and f["on"] != rec.get("on", True)))
        async with self._sched_lock:
            if changed:
                gone = await self._clear_armed(rec)
                rec.update({"chan": cid, "info": info, "day": day, "time": time_str, "mode": mode})
                if content is not None:
                    rec["src"] = content
                if "on" in f:
                    rec["on"] = f["on"]
                    if f["on"]:
                        rec["since"] = self._now()
                self.state.touch()
            else:
                gone = True
            code, detail = await self._sched_one(sid, notify=False)
        head = "دوباره ثبت شد." if nothing else ("تغییر کرد." if changed else "بررسی شد (تغییری لازم نبود).")
        lines = [f"✅ تایمر {sid} {head}", self._sched_label(sid, rec), self._sched_state_text(rec, code, detail)]
        if not gone:
            lines.append("⚠️ پیام زمان‌بندی‌شدهٔ قبلی از کانال پاک نشد؛ داخل کانال (آیکون ساعت) خودت پاکش کن.")
        return "\n".join(lines)

    async def _o_tz(self, event, cmd: Command) -> str:
        tz, name = self._tz()
        now = datetime.fromtimestamp(self._now(), tz)
        if not cmd.raw:
            return (f"منطقهٔ زمانی تایمرها: {name} ({weekly.tz_label(name)})\n"
                    f"الان در این منطقه: {now:%Y-%m-%d %H:%M}\n"
                    "اگر این ساعت با ساعت شهرت نمی‌خواند، عوضش کن:\n"
                    "/tz تهران   |   /tz رم   |   /tz Europe/Rome   |   /tz +3:30")
        got = weekly.resolve_tz(" ".join(cmd.raw))
        if got is None:
            return ("❌ این منطقهٔ زمانی را نشناختم. مثال‌ها:\n"
                    "/tz تهران   |   /tz رم   |   /tz استانبول   |   /tz Europe/Berlin   |   /tz +3:30")
        new_tz, new_name = got
        self.state.set_setting("tz", new_name)
        self.state.set_setting("tz_set", True)
        text = (f"✅ منطقهٔ زمانی: {new_name} ({weekly.tz_label(new_name)})\n"
                f"الان در این منطقه: {datetime.fromtimestamp(self._now(), new_tz):%Y-%m-%d %H:%M}")
        if self.state.schedules:
            text += "\n\nتایمرها دوباره تنظیم شدند:\n" + "\n".join(await self._rearm_all())
        return text

    async def _o_weekstart(self, event, cmd: Command) -> str:
        cur = weekly.DAY_NAMES[self._weekstart()]
        usage = (f"اول هفته الان: {cur}\nعوض‌کردن: /weekstart شنبه   |   /weekstart دوشنبه\n"
                 "(ربات هر هفته، از همین روز به بعد، پیام آن هفته را در تلگرام ثبت می‌کند.)")
        if not cmd.raw:
            return usage
        day = weekly.parse_day(" ".join(weekly.join_day_words(list(cmd.raw))))
        if day is None:
            return "❌ روز را نشناختم.\n" + usage
        self.state.set_setting("weekstart", day)
        text = f"✅ اول هفته: {weekly.DAY_NAMES[day]}"
        if self.state.schedules:
            text += "\n\nتایمرها دوباره تنظیم شدند:\n" + "\n".join(await self._rearm_all())
        return text
