"""«پر کردن» (fill): pour the OLD content of one channel, slowly, into another channel.

This is a section of its own. The owner names both channels inside the command:

    /fill @old_channel @new_channel            (or in Persian:  !پر کردن @old_channel @new_channel)

It does NOT use, read or change the forwarding settings (/addsrc, /adddst, the categories). Only three
global settings are read, never written: the forward/copy mode and the replace/strip rules (/mode,
/addrep, /addstrip; a job can have its own mode), the «do not forward» words (/addskip), and the duplicate
protection (/dedup), because a repeated post should not be poured into a channel either.

How it works, in short
  * The job starts at the very first post of the old channel and goes on, oldest first. An album is one unit.
  * It sends ONE post every few minutes (default 100 a day, spread evenly, with a random +-40 %): slow on
    purpose, so that Telegram does not limit the account. It may take weeks or months; that is fine.
  * The posts are sent without a notification sound for the members.
  * Where it stopped is saved after every post: after a restart the job goes on from there. A day has a
    limit (the speed), whatever happens, and there is no "catching up" after a pause.
  * If Telegram says "wait" (flood) the job rests and halves its speed; after 3 such warnings in a day, or
    a "spam limit" warning, it rests for a long time or pauses itself and tells the owner. Without the right
    to post, or without access to the old channel, it pauses itself and tells the owner what to fix.
  * /pause (the kill switch of all publishing) stops the jobs too.

Mixed into GroupGuard (see bot.py). The jobs live in `state.fills`; everything else is in memory.
"""
from __future__ import annotations

import asyncio
import random
import time
from datetime import datetime, time as dtime, timedelta
from typing import Dict, List, Optional, Tuple

from telethon import utils
from telethon.tl import types

import dupes
import windows
from commands import Command, norm, parse_days
from common import log, media_kind
from delivery import _snippet
from publishing import FLOOD_CAP
from state import MAX_FILLS
import texts

FILL_BATCH = 30                 # messages read from the old channel at once
FILL_POLL = 5.0                 # seconds between two looks at the jobs
JITTER = (0.6, 1.4)             # the wait before the next post = the even gap x a number in this range
MIN_PER_DAY = 1
MAX_PER_DAY = 1000
FIRST_POST_IN = 15              # seconds from a new job to its first post
MAX_PASSED = 200                # service messages / repeats passed over in one step (no sending, no wait)
FLOOD_CAP_SECONDS = 120         # a Telegram wait longer than this is not slept through inside a call
FLOOD_EXTRA = 60                # extra seconds of rest after a Telegram "wait"
MAX_FLOODS_PER_DAY = 3          # after this many warnings in 24 hours the job pauses itself
PEER_FLOOD_REST = 12 * 3600     # rest after a «spam limit» warning
ERROR_RETRY = 300               # seconds before a failed step is tried again
MAX_ERRORS_IN_ROW = 5           # then the job pauses itself
RETRIES_BEFORE_SKIP = 3         # a post that fails this many times is passed over (counted as «ناموفق»)
ALBUM_EXTRA = 10                # an album has at most this many pictures
PREVIEW_UNITS = 6               # posts the preview shows
MIN_ACTIVE = 0.05               # a rest window never takes more than this much of the day's pace away

_COPY_WORDS = frozenset({"copy", "کپی"})
_PREVIEW_WORDS = frozenset({"preview", "پیشنمایش"})
_OFF_WORDS = frozenset({"off", "0", "no", "none", "خاموش", "نه", "هیچ", "حذف"})
_FORWARD_WORDS = frozenset({"forward", "فوروارد"})
_DEFAULT_WORDS = frozenset({"default", "global", "پیشفرض", "عادی"})
_ALL_WORDS = frozenset({"all", "همه"})
_NETWORK_ERRORS = frozenset({"TimeoutError", "ConnectionError", "OSError"})
_GONE_ERRORS = frozenset({"MessageIdInvalidError", "MsgIdInvalidError"})


def interval(per_day: int, rng: random.Random) -> float:
    """Seconds to wait after a post: 86400 / per_day, spread by the jitter."""
    base = 86400.0 / max(MIN_PER_DAY, per_day)
    return base * (JITTER[0] + (JITTER[1] - JITTER[0]) * rng.random())


def take_unit(buf: list) -> list:
    """Remove and return the first unit of a list of messages: one message, or the messages of one album."""
    first = buf[0]
    gid = getattr(first, "grouped_id", None)
    n = 1
    if gid is not None:
        while n < len(buf) and getattr(buf[n], "grouped_id", None) == gid:
            n += 1
    unit = buf[:n]
    del buf[:n]
    return unit


def sendable(unit: list) -> list:
    """The messages of a unit that are real posts (service messages and empty places are left out)."""
    return [m for m in unit if getattr(m, "action", None) is None and type(m).__name__ != "MessageEmpty"]


def fmt_count(n: int) -> str:
    return f"{n:,}".replace(",", "٬")


def clip_text(text: str, limit: int = 700) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


class FillMixin:
    # ----------------------------------------------------------------- set-up
    def _init_fill(self) -> None:
        self._fill_buf: Dict[int, list] = {}             # job -> messages read but not handled yet
        self._fill_full: Dict[int, bool] = {}            # job -> the last read was full (an album may go on)
        self._fill_rng = random.Random()
        self.fill_poll = FILL_POLL
        self.fill_batch = FILL_BATCH

    def _fill_handlers(self) -> dict:
        return {"fill": self._o_fill, "fills": self._o_fills, "fillpause": self._o_fillpause,
                "fillgo": self._o_fillgo, "fillrm": self._o_fillrm, "fillspeed": self._o_fillspeed,
                "fillmode": self._o_fillmode, "fillpreview": self._o_fillpreview, "fillhours": self._o_fillhours}

    def _prune_fill(self) -> None:
        for fid in [f for f in self._fill_buf if f not in self.state.fills]:
            self._fill_buf.pop(fid, None)
            self._fill_full.pop(fid, None)
        now = time.time()
        for rec in self.state.fills.values():
            rec["floods"] = [t for t in rec.get("floods", []) if now - t < 86400]

    # --------------------------------------------------------------- the clock
    def _fill_day(self, now: float) -> str:
        return datetime.fromtimestamp(now, self._tz()[0]).strftime("%Y-%m-%d")

    def _fill_tomorrow(self, now: float) -> float:
        """A little after the next midnight (the day's limit starts again)."""
        tz = self._tz()[0]
        today = datetime.fromtimestamp(now, tz).date()
        midnight = datetime.combine(today + timedelta(days=1), dtime(0, 0), tzinfo=tz)
        return midnight.timestamp() + self._fill_rng.random() * 600

    def _fill_gap(self, rec: dict) -> float:
        gap = interval(int(rec.get("per_day") or self.cfg.fill_per_day), self._fill_rng)
        win = windows.parse_window(rec.get("rest") or "")
        if win is not None:                           # the day's posts are spread over the hours it does not rest
            gap *= max(MIN_ACTIVE, 1.0 - ((win[1] - win[0]) % 1440) / 1440.0)
        return gap

    def _fill_resting(self, rec: dict, now: float) -> bool:
        """Is this job in its rest hours (/fillhours) now?"""
        win = windows.parse_window(rec.get("rest") or "")
        if win is None:
            return False
        return windows.in_window(win, int(windows.minute_of_day(now, self._tz()[0])))

    # ------------------------------------------------------------ the background loop
    async def _fill_worker(self) -> None:
        await asyncio.sleep(10)                      # let the connection settle
        while True:
            try:
                await self._fill_tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("fill step failed")
            await asyncio.sleep(self.fill_poll)

    async def _fill_tick(self, now: Optional[float] = None) -> bool:
        """One step: at most ONE post of ONE job is sent. True if a post was sent."""
        if self.state.paused or not self.state.fills:
            return False
        now = time.time() if now is None else now
        due = sorted((rec.get("next_at") or 0.0, fid) for fid, rec in self.state.fills.items()
                     if rec.get("state") == "run" and (rec.get("next_at") or 0.0) <= now
                     and not self._fill_resting(rec, now))
        if not due:
            return False
        token = FLOOD_CAP.set(FLOOD_CAP_SECONDS)
        try:
            return await self._fill_step(due[0][1], now)
        finally:
            FLOOD_CAP.reset(token)

    # ------------------------------------------------------------------ one step
    async def _fill_step(self, fid: int, now: float) -> bool:
        rec = self.state.fills.get(fid)
        if rec is None:
            return False
        day = self._fill_day(now)
        if rec.get("day") != day:
            rec["day"], rec["day_n"] = day, 0
        if rec.get("day_n", 0) >= int(rec.get("per_day") or 1):       # the day's limit
            rec["next_at"] = self._fill_tomorrow(now)
            self.state.touch()
            return False
        src = await self._peer_for(rec["src"], rec.get("src_info") or {})
        dst = await self._peer_for(rec["dst"], rec.get("dst_info") or {})
        if src is None or dst is None:
            await self._fill_pause(fid, rec, "یکی از دو کانال پیدا نشد (آیدی یا دسترسی نامعتبر)")
            return False
        for _ in range(MAX_PASSED):
            unit = await self._fill_next_unit(fid, rec, src, now)
            if unit is None:
                return False
            before = int(rec.get("cursor") or 0)
            if await self._fill_unit(fid, rec, unit, dst, now):
                return True
            if int(rec.get("cursor") or 0) == before:
                # the post was neither sent nor passed over (a rest, a pause, /pause ...): it is read again later
                self._fill_buf.pop(fid, None)
                return False
            if rec.get("state") != "run" or (rec.get("next_at") or 0.0) > now:
                return False                                            # it paused or rests: leave it
        return False

    async def _fill_next_unit(self, fid: int, rec: dict, src, now: float) -> Optional[list]:
        """The next post (one message or one album) of the old channel, or None if there is none for now."""
        buf = self._fill_buf.get(fid)
        if not buf:
            try:
                got = await self.client.get_messages(src, limit=self.fill_batch, offset_id=rec["cursor"], reverse=True)
            except Exception as e:
                await self._fill_trouble(fid, rec, e, now, reading=True)
                return None
            got = [m for m in (got or []) if m is not None and getattr(m, "id", 0) > rec["cursor"]]
            got.sort(key=lambda m: m.id)
            self._fill_full[fid] = len(got) >= self.fill_batch
            if not got:
                self._fill_buf.pop(fid, None)
                await self._fill_finish(fid, rec, now)
                return None
            self._fill_buf[fid] = buf = got
            rec["top"] = max(int(rec.get("top") or 0), got[-1].id)
        unit = take_unit(buf)
        gid = getattr(unit[0], "grouped_id", None)
        if gid is not None and not buf and self._fill_full.get(fid):       # the album may go on in the next read
            try:
                more = await self.client.get_messages(src, limit=ALBUM_EXTRA, offset_id=unit[-1].id, reverse=True)
            except Exception:
                more = []
            more = sorted((m for m in (more or []) if m is not None and getattr(m, "id", 0) > unit[-1].id),
                          key=lambda m: m.id)
            while more and getattr(more[0], "grouped_id", None) == gid:
                unit.append(more.pop(0))
            buf.extend(more)
        return unit

    async def _fill_unit(self, fid: int, rec: dict, unit: list, dst, now: float) -> bool:
        """Deal with one post. True if it was sent (the step is over then); False if it was passed over,
        or if the job rests / pauses (the caller looks at the record)."""
        last_id = max(getattr(m, "id", 0) for m in unit)
        msgs = sendable(unit)
        if not msgs:                                                     # service messages only
            self._fill_advance(rec, last_id, "skipped", fid)
            return False
        hit = self._skip_reason(msgs)
        if hit:
            self._count("skip")
            self._fill_advance(rec, last_id, "skipped", fid)
            return False
        mode = rec.get("mode") or self._copy_mode()
        hide = self.cfg.hide_source
        fp = self._fingerprint(msgs)
        post = self._make_post(msgs, mode)
        why = await self._dup_reason(rec["dst"], rec.get("dst_info") or {}, post, fp)
        if why:
            self._count("dup")
            self._fill_advance(rec, last_id, "dups", fid)
            return False
        await self._pace(rec["dst"])
        if self.state.paused:
            return False
        try:
            sent = await self._send(dst, msgs, hide, mode, silent=True)
        except Exception as e:
            if type(e).__name__ == "ChatForwardsRestrictedError" and mode == "forward":
                sent = await self._fill_copy_instead(fid, rec, msgs, dst, now)
                if sent is None:
                    return False
            else:
                await self._fill_trouble(fid, rec, e, now, unit=unit)
                return False
        rec["errors"] = 0
        if not sent:                                                     # nothing was left of it (a strip rule)
            self._fill_advance(rec, last_id, "skipped", fid)
            return False
        self._remember_post(rec["dst"], post, fp)
        rec["sent"] = int(rec.get("sent") or 0) + 1
        rec["day_n"] = int(rec.get("day_n") or 0) + 1
        rec["cursor"] = last_id
        rec["last"] = now
        rec["next_at"] = now + self._fill_gap(rec)
        self._fill_pop(fid, last_id)
        self.state.touch()
        return True

    def _fill_advance(self, rec: dict, last_id: int, counter: str, fid: int) -> None:
        """Leave a post behind without sending it."""
        rec[counter] = int(rec.get(counter) or 0) + 1
        rec["cursor"] = last_id
        self._fill_pop(fid, last_id)
        self.state.touch()

    def _fill_pop(self, fid: int, last_id: int) -> None:
        buf = self._fill_buf.get(fid)
        if buf is not None:
            buf[:] = [m for m in buf if getattr(m, "id", 0) > last_id]

    async def _fill_copy_instead(self, fid: int, rec: dict, msgs: list, dst, now: float) -> Optional[bool]:
        """The old channel forbids forwarding: this job goes on in copy mode from now on."""
        try:
            sent = await self._send(dst, msgs, True, "copy", silent=True)
        except Exception as e:
            await self._fill_trouble(fid, rec, e, now, unit=msgs)
            return None
        rec["mode"] = "copy"
        self.state.touch()
        await self.notify_owner(f"ℹ️ پر کردن #{fid}: کانال قدیمی «محدودیت فوروارد» دارد؛ این کار خودکار روی حالت "
                                "«کپی» رفت (بدون «Forwarded from»).", silent=True)
        return sent

    # ------------------------------------------------------------- things going wrong
    async def _fill_trouble(self, fid: int, rec: dict, exc: Exception, now: float,
                            unit: Optional[list] = None, reading: bool = False) -> None:
        name = type(exc).__name__
        if name in ("FloodWaitError", "PeerFloodError"):
            await self._fill_flood(fid, rec, exc, now)
            return
        if name in self._RIGHTS_FAILS:
            if reading:
                why = ("به کانال قدیمی دسترسی ندارم (عضو نیستم یا بیرونم کرده‌اند). "
                       f"{self._me_label()} باید عضو آن کانال باشد.")
            else:
                _key, why = await self._why(exc, rec["dst"], rec.get("dst_info") or {})
            await self._fill_pause(fid, rec, why)
            return
        if unit is not None and name in _GONE_ERRORS:                    # the post vanished: pass it
            self._fill_advance(rec, max(getattr(m, "id", 0) for m in unit), "failed", fid)
            return
        if name in _NETWORK_ERRORS:
            rec["next_at"] = now + ERROR_RETRY
            self.state.touch()
            return
        rec["errors"] = int(rec.get("errors") or 0) + 1
        log.warning("fill #%s: %s failed: %s (%d in a row)", fid, "reading" if reading else "sending",
                    name, rec["errors"])
        if rec["errors"] >= MAX_ERRORS_IN_ROW:
            await self._fill_pause(fid, rec, f"چند بار پشت‌سرهم خطا گرفتم (آخرین خطا: {name})")
            return
        if unit is not None and rec["errors"] >= RETRIES_BEFORE_SKIP:    # this post cannot be sent: pass it
            self._fill_advance(rec, max(getattr(m, "id", 0) for m in unit), "failed", fid)
        rec["next_at"] = now + ERROR_RETRY
        self.state.touch()

    async def _fill_flood(self, fid: int, rec: dict, exc: Exception, now: float) -> None:
        """Telegram asked this account to slow down: rest, and go slower from now on."""
        peer_flood = type(exc).__name__ == "PeerFloodError"
        wait = PEER_FLOOD_REST if peer_flood else int(getattr(exc, "seconds", 60) or 60) + FLOOD_EXTRA
        rec["floods"] = [t for t in rec.get("floods", []) if now - t < 86400] + [now]
        old = int(rec.get("per_day") or self.cfg.fill_per_day)
        rec["per_day"] = max(MIN_PER_DAY, old // 2)
        rec["next_at"] = now + wait
        self.state.touch()
        log.warning("fill #%s: Telegram says wait (%s); resting %ds, %d -> %d a day", fid, type(exc).__name__,
                    wait, old, rec["per_day"])
        if len(rec["floods"]) >= MAX_FLOODS_PER_DAY:
            await self._fill_pause(fid, rec, f"تلگرام در ۲۴ ساعت {len(rec['floods'])} بار سرعت را محدود کرد؛ "
                                             "برای ایمنی اکانت متوقف شد. چند ساعت صبر کن و /fillgo بزن")
            return
        if self._allow(("fill-flood", fid), 6 * 3600):
            what = ("تلگرام اکانت را موقتاً «محدود» کرده (PeerFlood)" if peer_flood
                    else "تلگرام گفت سرعت ارسال زیاد است")
            await self.notify_owner(
                f"⚠️ پر کردن #{fid}: {what}.\n"
                f"استراحت {texts.fmt_remaining(wait)} و بعد با سرعتِ کمتر ({rec['per_day']} پست در روز) ادامه می‌دهم. "
                "نگران نباش، خودش ادامه پیدا می‌کند.")

    async def _fill_pause(self, fid: int, rec: dict, why: str) -> None:
        rec["state"], rec["why"] = "pause", why
        self.state.touch()
        log.info("fill #%s paused: %s", fid, why)
        await self.notify_owner(f"⏸ پر کردن #{fid} ({self._fill_names(rec)}) متوقف شد:\n{why}\n"
                                f"بعد از درست‌کردنش: /fillgo {fid}")

    async def _fill_finish(self, fid: int, rec: dict, now: float) -> None:
        rec["state"], rec["why"], rec["done_at"] = "done", "", now
        self.state.touch()
        await self.notify_owner(
            f"✅ پر کردن #{fid} تمام شد ({self._fill_names(rec)}).\n"
            f"{fmt_count(int(rec.get('sent') or 0))} پست فرستاده شد؛ {int(rec.get('dups') or 0)} تکراری، "
            f"{int(rec.get('skipped') or 0)} ردشده، {int(rec.get('failed') or 0)} ناموفق.\n"
            "اگر کانال قدیمی بعداً پست تازه گرفت: /fillgo " + str(fid))

    # -------------------------------------------------------------- texts
    def _fill_names(self, rec: dict) -> str:
        return (f"{self._chan_label(rec['src'], rec.get('src_info') or {})} ← "
                f"{self._chan_label(rec['dst'], rec.get('dst_info') or {})}")

    def _fill_mode_text(self, rec: dict) -> str:
        mode = rec.get("mode")
        if mode:
            return "کپی (بدون «Forwarded from»)" if mode == "copy" else "فوروارد (با «Forwarded from»)"
        now_mode = self._copy_mode()
        return ("کپی" if now_mode == "copy" else "فوروارد") + " (مثل /mode)"

    @staticmethod
    def _fill_left(rec: dict) -> int:
        """At most this many messages of the old channel are still to come (gaps of deleted ones included)."""
        return max(0, int(rec.get("top") or 0) - int(rec.get("cursor") or 0))

    def _fill_eta(self, rec: dict) -> str:
        left = self._fill_left(rec)
        per_day = max(1, int(rec.get("per_day") or 1))
        if not left:
            return "کمتر از یک روز"
        days = -(-left // per_day)
        return f"حداکثر حدود {days} روز" if days > 1 else "کمتر از یک روز"

    def _fill_line(self, fid: int, rec: dict, now: float) -> str:
        state = rec.get("state")
        if state == "done":
            head = "✅ تمام شد"
        elif state == "pause":
            head = "⏸ متوقف"
        elif self._fill_resting(rec, now):
            head = "🌙 ساعتِ استراحت"
        elif (rec.get("next_at") or 0.0) > now + 3600:
            head = "⏳ در حال استراحت"
        else:
            head = "▶️ در حال اجرا"
        lines = [f"#{fid} {head} — {self._fill_names(rec)}"]
        if state == "pause" and rec.get("why"):
            lines.append(f"   علت: {rec['why']}")
        top = int(rec.get("top") or 0)
        cursor = int(rec.get("cursor") or 0)
        pct = min(100, cursor * 100 // top) if top else 0
        lines.append(f"   فرستاده‌شده: {fmt_count(int(rec.get('sent') or 0))} پست | "
                     f"تکراری: {int(rec.get('dups') or 0)} | ردشده: {int(rec.get('skipped') or 0)} | "
                     f"ناموفق: {int(rec.get('failed') or 0)}")
        lines.append(f"   پیشرفت: حدود {pct}٪ (پیام {fmt_count(cursor)} از {fmt_count(top)})")
        per_day = int(rec.get("per_day") or 0)
        today = int(rec.get("day_n") or 0) if rec.get("day") == self._fill_day(now) else 0
        lines.append(f"   سرعت: {per_day} پست در روز (امروز: {today}) | حالت: {self._fill_mode_text(rec)}")
        win = windows.parse_window(rec.get("rest") or "")
        if win is not None:
            lines.append(f"   ساعتِ استراحت: {windows.fmt_window(win)} (به وقتِ {self._tz()[1]})")
        if state == "run":
            if self._fill_resting(rec, now):
                lines.append(f"   پست بعدی: بعد از پایانِ ساعتِ استراحت | تا پایان: {self._fill_eta(rec)}")
            else:
                wait = max(0.0, (rec.get("next_at") or 0.0) - now)
                lines.append(f"   پست بعدی: {texts.fmt_remaining(wait) if wait >= 60 else 'تا چند لحظهٔ دیگر'}"
                             f" | تا پایان: {self._fill_eta(rec)}")
        return "\n".join(lines)

    # ---------------------------------------------------------------- commands
    def _fill_usage(self) -> str:
        return (
            "📦 «پر کردن»: محتوای قدیمیِ یک کانال را آرام‌آرام در یک کانال دیگر می‌ریزد.\n"
            "بخشِ جداست؛ به تنظیمات فوروارد (مبدأ، مقصد، دسته‌ها) کاری ندارد.\n\n"
            "فرمت:  /fill @کانال_قدیمی @کانال_جدید\n"
            "فارسی:  !پر کردن @کانال_قدیمی @کانال_جدید\n"
            f"اختیاری: یک عدد = تعداد پست در روز (پیش‌فرض {self.cfg.fill_per_day}، حداکثر {MAX_PER_DAY})\n"
            "         copy = بدون «Forwarded from»  |  forward = با «Forwarded from»\n"
            "مثال:  /fill @old_channel @new_channel 50 copy\n"
            "کانال خصوصی: آیدی عددی یا لینک بنویس (اکانت ربات باید عضو آن باشد).\n\n"
            "وضعیت: /fills   |   توقف: /fillpause 1   |   ادامه: /fillgo 1\n"
            "سرعت: /fillspeed 1 50   |   حالت: /fillmode 1 copy   |   حذف: /fillrm 1\n"
            "پیش‌نمایش (چیزی نمی‌فرستد): /fillpreview @کانال_قدیمی @کانال_جدید\n"
            "ساعتِ استراحت: /fillhours 1 23:00-07:00\n"
            "راهنمای کامل: /help پرکردن")

    async def _o_fill(self, event, cmd: Command) -> str:
        chans = [t for t in cmd.raw if self._is_chan_token(t)]
        others = [t for t in cmd.raw if not self._is_chan_token(t)]
        if len(chans) != 2:
            return self._fill_usage()
        per_day: Optional[int] = None
        mode: Optional[str] = None
        preview = False
        for tok in others:
            word = norm(tok)
            if word in _COPY_WORDS:
                mode = "copy"
            elif word in _FORWARD_WORDS:
                mode = "forward"
            elif word in _PREVIEW_WORDS:
                preview = True
            elif word.isdigit():
                per_day = int(word)
            else:
                return f"❌ «{tok}» را نفهمیدم.\n\n" + self._fill_usage()
        if per_day is not None and not MIN_PER_DAY <= per_day <= MAX_PER_DAY:
            return f"❌ تعداد پست در روز باید بین {MIN_PER_DAY} و {MAX_PER_DAY} باشد."
        if not preview and len(self.state.fills) >= MAX_FILLS:
            return f"❌ حداکثر {MAX_FILLS} کار «پر کردن» همزمان ثبت می‌شود؛ اول یکی را با /fillrm پاک کن."
        ents = []
        for tok, role in zip(chans, ("قدیمی", "جدید")):
            try:
                ent = await self._resolve_entity(tok)
            except Exception as e:
                return (f"❌ کانال {role} ({tok}) پیدا نشد ({e}).\n"
                        "مطمئن شو اکانت ربات عضو آن کانال است، یا به‌جای @username آیدی عددی بفرست.")
            if not isinstance(ent, types.Channel):
                return f"❌ {tok}: این یک «کانال» نیست (گروه کوچک یا کاربر است)."
            ents.append(ent)
        old, new = ents
        old_id, new_id = utils.get_peer_id(old), utils.get_peer_id(new)
        if old_id == new_id:
            return "❌ کانال قدیمی و جدید یکی هستند."
        for fid, rec in self.state.fills.items():
            if rec.get("src") == old_id and rec.get("dst") == new_id and rec.get("state") != "done":
                return (f"این کار از قبل هست: پر کردن #{fid}. وضعیت: /fills" if not preview else
                        f"این کار از قبل هست: پر کردن #{fid}. پست‌های بعدی‌اش را ببین: /fillpreview {fid}")
        old_info = {"title": old.title, "username": old.username, "hash": old.access_hash}
        new_info = {"title": new.title, "username": new.username, "hash": new.access_hash}
        verdict, why = await self._channel_access(new, new_id, new_info)
        if verdict == "no":
            return (f"❌ {self._chan_label(new_id, new_info)}: {why}.\n"
                    f"{self._me_label()} را ادمین کانال جدید کن و «ارسال پیام‌ها» را بده؛ بعد دوباره بزن.")
        try:
            peek = await self.client.get_messages(old, limit=1)
        except Exception as e:
            return (f"❌ نتوانستم کانال قدیمی را بخوانم ({type(e).__name__}).\n"
                    f"{self._me_label()} باید عضو آن کانال باشد.")
        top = int(peek[0].id) if peek else 0
        if not top:
            return "❌ کانال قدیمی هیچ پیامی ندارد."
        total = int(getattr(peek, "total", 0) or 0)
        if preview:
            return await self._fill_preview_new(old_id, old_info, new_id, new_info, mode, per_day, top, total,
                                                verdict, why)
        now = time.time()
        rec = {
            "src": old_id, "src_info": old_info, "dst": new_id, "dst_info": new_info,
            "cursor": 0, "sent": 0, "dups": 0, "skipped": 0, "failed": 0,
            "per_day": per_day or self.cfg.fill_per_day, "mode": mode,
            "state": "run", "why": "", "next_at": now + FIRST_POST_IN,
            "day": self._fill_day(now), "day_n": 0, "top": top, "total": total,
            "created": now, "last": 0.0, "floods": [], "errors": 0,
        }
        fid = self.state.add_fill(rec)
        lines = [
            f"✅ پر کردن #{fid} شروع شد",
            f"از: {self._chan_label(old_id, old_info)}   ←   به: {self._chan_label(new_id, new_info)}",
            f"• در کانال قدیمی حدود {fmt_count(total or top)} پیام هست؛ از اولین پست شروع می‌کنم و به‌ترتیب می‌روم جلو.",
            f"• سرعت: روزی {rec['per_day']} پست، آرام و با فاصلهٔ نامنظم؛ بی‌صدا (بدون نوتیفیکیشن برای اعضا). "
            f"تقریباً {self._fill_eta(rec)} طول می‌کشد؛ اشکالی ندارد.",
            f"• حالت: {self._fill_mode_text(rec)}",
            "• پست تکراری (/dedup) و پستی که کلمهٔ ممنوع دارد (/skips) ردّ می‌شود.",
            "• تنظیمات فورواردِ فعلی دست‌نخورده می‌مانند.",
            f"• ببین اولین پست‌ها چه می‌شوند: /fillpreview {fid}   |   ساعتِ استراحت (مثلاً شب‌ها): /fillhours {fid} 23:00-07:00",
            "💡 «پر کردن» هفته‌ها پشتِ‌سرهم از همین اکانت پست می‌فرستد؛ اگر نمی‌خواهی اکانتِ اصلی‌ات کوچک‌ترین ریسکی "
            "داشته باشد، یک نسخهٔ دیگر از ربات را با یک اکانتِ جدا اجرا کن و «پر کردن» را آنجا بزن (/help پرکردن).",
        ]
        if verdict == "unknown":
            lines.append(f"ℹ️ نتوانستم بررسی کنم که در کانال جدید اجازهٔ ارسال دارم یا نه ({why}). "
                         "اگر پستی نرفت، /checkdst را بزن.")
        lines.append(f"وضعیت: /fills   |   توقف: /fillpause {fid}   |   حذف: /fillrm {fid}")
        return "\n".join(lines)

    async def _o_fills(self, event, cmd: Command) -> str:
        if not self.state.fills:
            return "هنوز کاری برای «پر کردن» ثبت نشده.\n\n" + self._fill_usage()
        now = time.time()
        lines = ["📦 کارهای «پر کردن»" + (" (⏸ همهٔ انتشار با /pause متوقف است)" if self.state.paused else "") + ":", ""]
        for fid in sorted(self.state.fills):
            lines.append(self._fill_line(fid, self.state.fills[fid], now))
            lines.append("")
        lines.append("/fillpause N  |  /fillgo N  |  /fillspeed N 50  |  /fillmode N copy  |  /fillrm N")
        return "\n".join(lines)

    def _fill_pick(self, cmd: Command, allow_all: bool = False,
                   value_follows: bool = False) -> Tuple[List[int], Optional[str], List[str]]:
        """The job(s) a command is about -> (ids, an explanation if it is not clear, the other words).
        With only one job its number may be left out (`value_follows`: the first word may be a value then)."""
        if not self.state.fills:
            return [], "هیچ کاری برای «پر کردن» ثبت نشده. /fills", []
        first = cmd.args[0] if cmd.args else ""
        rest = list(cmd.raw[1:])
        if allow_all and first in _ALL_WORDS:
            return sorted(self.state.fills), None, rest
        n = parse_days(first)
        if isinstance(n, int) and n in self.state.fills:
            return [n], None, rest
        if isinstance(n, int) and not (value_follows and len(self.state.fills) == 1):
            return [], f"کاری با شمارهٔ {n} نیست. /fills", rest
        if len(self.state.fills) == 1:                      # one job only: the number may be left out
            return [next(iter(self.state.fills))], None, list(cmd.raw)
        return [], f"شمارهٔ کار را بنویس: /{cmd.name} 1   (فهرست: /fills)", rest

    async def _o_fillpause(self, event, cmd: Command) -> str:
        ids, err, _ = self._fill_pick(cmd, allow_all=True)
        if err:
            return err
        lines = []
        for fid in ids:
            rec = self.state.fills[fid]
            if rec.get("state") == "done":
                lines.append(f"#{fid} قبلاً تمام شده.")
                continue
            rec["state"], rec["why"] = "pause", ""
            self.state.touch()
            lines.append(f"⏸ پر کردن #{fid} متوقف شد (جای کار ذخیره است). ادامه: /fillgo {fid}")
        return "\n".join(lines)

    async def _o_fillgo(self, event, cmd: Command) -> str:
        ids, err, _ = self._fill_pick(cmd, allow_all=True)
        if err:
            return err
        lines = []
        for fid in ids:
            rec = self.state.fills[fid]
            if rec.get("state") == "run":
                lines.append(f"#{fid} همین حالا در حال اجراست.")
                continue
            rec["state"], rec["why"], rec["errors"] = "run", "", 0
            rec["next_at"] = time.time() + FIRST_POST_IN
            self.state.touch()
            lines.append(f"▶️ پر کردن #{fid} ادامه پیدا می‌کند (از جایی که مانده بود).")
        if self.state.paused:
            lines.append("⚠️ ولی انتشار با /pause متوقف است؛ تا /resume نزنی پستی نمی‌رود.")
        return "\n".join(lines)

    async def _o_fillrm(self, event, cmd: Command) -> str:
        ids, err, _ = self._fill_pick(cmd)
        if err:
            return err
        fid = ids[0]
        rec = self.state.remove_fill(fid)
        self._fill_buf.pop(fid, None)
        self._fill_full.pop(fid, None)
        return (f"🗑 پر کردن #{fid} حذف شد ({self._fill_names(rec)}).\n"
                f"{fmt_count(int(rec.get('sent') or 0))} پست قبلاً فرستاده شده بود؛ آن‌ها در کانال جدید می‌مانند.")

    async def _o_fillspeed(self, event, cmd: Command) -> str:
        ids, err, rest = self._fill_pick(cmd, value_follows=True)
        if err:
            return err
        fid = ids[0]
        n = parse_days(norm(rest[0])) if rest else None
        if not isinstance(n, int) or not MIN_PER_DAY <= n <= MAX_PER_DAY:
            return f"فرمت: /fillspeed {fid} 50   (تعداد پست در روز، بین {MIN_PER_DAY} و {MAX_PER_DAY})"
        rec = self.state.fills[fid]
        rec["per_day"] = n
        self.state.touch()
        return (f"✅ پر کردن #{fid}: سرعت شد روزی {n} پست؛ تا پایان {self._fill_eta(rec)}.\n"
                "سرعتِ بالا خطر محدودشدنِ اکانت را بیشتر می‌کند؛ آرام بهتر است.")

    async def _o_fillmode(self, event, cmd: Command) -> str:
        ids, err, rest = self._fill_pick(cmd)
        if err:
            return err
        fid = ids[0]
        word = norm(rest[0]) if rest else ""
        if word in _COPY_WORDS:
            mode = "copy"
        elif word in _FORWARD_WORDS:
            mode = "forward"
        elif word in _DEFAULT_WORDS:
            mode = None
        else:
            return (f"فرمت: /fillmode {fid} copy      (بدون «Forwarded from»)\n"
                    f"      /fillmode {fid} forward   (با «Forwarded from»)\n"
                    f"      /fillmode {fid} default   (مثل /mode)")
        rec = self.state.fills[fid]
        rec["mode"] = mode
        self.state.touch()
        return f"✅ پر کردن #{fid}: حالت = {self._fill_mode_text(rec)}"

    # ---------------------------------------------------------------- preview and rest hours (version 6)
    async def _fill_preview_units(self, rec: dict) -> List[str]:
        """The next posts of a job (or of a job that is only planned) and what would happen to each one: it goes,
        it is a repeat of something the new channel already holds, or it contains a «do not forward» word.
        Reads only; nothing is sent and nothing is remembered."""
        src = await self._peer_for(rec["src"], rec.get("src_info") or {})
        if src is None:
            return ["❌ کانال قدیمی پیدا نشد (آیدی یا دسترسی نامعتبر)."]
        cursor = int(rec.get("cursor") or 0)
        try:
            got = await self.client.get_messages(src, limit=self.fill_batch, offset_id=cursor, reverse=True)
        except Exception as e:
            return [f"❌ نتوانستم کانال قدیمی را بخوانم ({type(e).__name__}). {self._me_label()} باید عضو آن باشد."]
        buf = sorted((m for m in (got or []) if m is not None and getattr(m, "id", 0) > cursor), key=lambda m: m.id)
        if not buf:
            return ["پستی برای فرستادن نمانده."]
        mode = rec.get("mode") or self._copy_mode()
        near = self._dedup_similar() / 100.0
        lines: List[str] = []
        shown: List[Tuple["dupes.Post", Optional[str]]] = []          # the posts of this list that would go
        first_text: Optional[str] = None
        counts = {"go": 0, "dup": 0, "skip": 0}
        n = 0
        while buf and n < PREVIEW_UNITS:
            msgs = sendable(take_unit(buf))
            if not msgs:                                                # service messages only
                continue
            n += 1
            snip = f"«{_snippet(msgs)}»" + (f" ({len(msgs)} فایل)" if len(msgs) > 1 else "")
            hit = self._skip_reason(msgs)
            if hit:
                counts["skip"] += 1
                lines.append(f"{n}) {snip} — ⏭ ردّ می‌شود: کلمهٔ ممنوعهٔ «{hit}»")
                continue
            fp = self._fingerprint(msgs)
            post = self._make_post(msgs, mode)
            why = await self._dup_reason(rec["dst"], rec.get("dst_info") or {}, post, fp)
            if why:
                counts["dup"] += 1
                lines.append(f"{n}) {snip} — ♻️ ردّ می‌شود: در کانال جدید هست ({dupes.REASONS.get(why, why)})")
                continue
            twin = next((i for i, (p, f) in enumerate(shown, 1)
                         if self._dedup_hours() > 0 and dupes.same_story(post, p, near, fp, f)), None)
            if twin is not None:                                        # the job itself would stop the second one
                counts["dup"] += 1
                lines.append(f"{n}) {snip} — ♻️ ردّ می‌شود: شبیهِ یکی از پست‌های بالاست")
                continue
            shown.append((post, fp))
            counts["go"] += 1
            if any(media_kind(m) == "other" for m in msgs):
                how = "فوروارد می‌شود (نظرسنجی/موقعیت کپی نمی‌شود)"
            else:
                how = "می‌رود"
            lines.append(f"{n}) {snip} — ✅ {how}")
            if first_text is None and mode == "copy" and how == "می‌رود":
                first_text = self._copy_text(msgs, None)
        lines.append("")
        lines.append(f"از {n} پستِ اول: {counts['go']} می‌رود، {counts['dup']} تکراری، {counts['skip']} ردشده.")
        if first_text:
            lines += ["", "✍️ متنِ اولین پستی که می‌رود (کپی):", "┄┄┄┄┄┄┄┄", clip_text(first_text), "┄┄┄┄┄┄┄┄"]
        return lines

    async def _fill_preview_new(self, old_id: int, old_info: dict, new_id: int, new_info: dict,
                                mode: Optional[str], per_day: Optional[int], top: int, total: int,
                                verdict: str, why: str) -> str:
        """`/fill @old @new preview`: what a new job would do first. Nothing is started."""
        rec = {"src": old_id, "src_info": old_info, "dst": new_id, "dst_info": new_info, "cursor": 0, "top": top,
               "per_day": per_day or self.cfg.fill_per_day, "mode": mode}
        head = ["👀 پیش‌نمایشِ «پر کردن» — چیزی فرستاده یا ثبت نمی‌شود",
                f"از: {self._chan_label(old_id, old_info)}   ←   به: {self._chan_label(new_id, new_info)}",
                f"• در کانال قدیمی حدود {fmt_count(total or top)} پیام هست؛ از اولین پست شروع می‌شود.",
                f"• حالت: {self._fill_mode_text(rec)} | سرعت: روزی {rec['per_day']} پست "
                f"(تا پایان {self._fill_eta(rec)})"]
        if verdict == "yes":
            head.append("• ✅ در کانال جدید اجازهٔ ارسال دارم.")
        elif verdict == "unknown":
            head.append(f"• ℹ️ نتوانستم بررسی کنم که در کانال جدید اجازهٔ ارسال دارم یا نه ({why}).")
        body = await self._fill_preview_units(rec)
        tail = ["", "اگر خوب بود، همین دستور را بدونِ preview بزن تا شروع شود.",
                "برای عوض‌کردن: حالت (copy / forward) و تعدادِ پست در روز را آخرِ همان دستور بنویس."]
        return "\n".join(head + ["", "پست‌های اول:"] + body + tail)

    async def _o_fillpreview(self, event, cmd: Command) -> str:
        usage = ("👀 /fillpreview — ببین «پر کردن» چه می‌کند، بی‌آنکه چیزی بفرستد.\n"
                 "پیش از شروع:  /fillpreview @کانال_قدیمی @کانال_جدید   (می‌توانی copy و عدد هم بنویسی)\n"
                 "یک کارِ ثبت‌شده (پست‌های بعدی‌اش):  /fillpreview 1")
        if any(self._is_chan_token(t) for t in cmd.raw):                # = /fill @old @new ... preview
            shifted = Command("fill", list(cmd.args) + ["preview"], list(cmd.raw) + ["preview"],
                              (cmd.rest + " preview").strip())
            return await self._o_fill(event, shifted)
        if not self.state.fills:
            return usage
        ids, err, _ = self._fill_pick(cmd)
        if err:
            return err + "\n\n" + usage
        fid = ids[0]
        rec = self.state.fills[fid]
        if rec.get("state") == "done":
            return f"پر کردن #{fid} تمام شده؛ اگر کانال قدیمی پست تازه گرفته: /fillgo {fid}"
        head = [f"👀 پیش‌نمایشِ پر کردن #{fid} — چیزی فرستاده یا ثبت نمی‌شود",
                self._fill_names(rec),
                f"• حالت: {self._fill_mode_text(rec)} | سرعت: روزی {int(rec.get('per_day') or 0)} پست",
                "", "پست‌های بعدی:"]
        return "\n".join(head + await self._fill_preview_units(rec))

    async def _o_fillhours(self, event, cmd: Command) -> str:
        usage = ("🌙 /fillhours — ساعت‌هایی که «پر کردن» استراحت می‌کند و پستی نمی‌فرستد.\n"
                 "مثال:  /fillhours 1 23:00-07:00      (شماره کار؛ اگر یک کار داری لازم نیست)\n"
                 "برای همه:  /fillhours all 23:00-07:00      |      برداشتن:  /fillhours 1 off\n"
                 "سرعتِ روزانه حفظ می‌شود: پست‌های روز در ساعت‌های دیگر فرستاده می‌شوند.")
        if not self.state.fills:
            return "هیچ کاری برای «پر کردن» ثبت نشده. /fills\n\n" + usage
        number = parse_days(cmd.args[0]) if cmd.args else None
        if isinstance(number, int) and len(cmd.args) > 1 and number not in self.state.fills:
            return f"کاری با شمارهٔ {number} نیست. /fills"          # (a number followed by a time is a job number)
        if cmd.args:
            ids, err, rest = self._fill_pick(cmd, allow_all=True, value_follows=True)
            if err:
                return err + "\n\n" + usage
        else:                                                         # just /fillhours: how every job stands
            ids, rest = sorted(self.state.fills), []
        if not rest:
            lines = []
            for fid in ids:
                win = windows.parse_window(self.state.fills[fid].get("rest") or "")
                lines.append(f"#{fid}: " + (f"استراحت {windows.fmt_window(win)} (به وقتِ {self._tz()[1]})" if win
                                           else "ساعتِ استراحت ندارد"))
            return "\n".join(lines) + "\n\n" + usage
        words = [norm(t) for t in rest]
        if words[0] in _OFF_WORDS and len(words) == 1:
            win = None
        else:
            win = windows.parse_window(" ".join(words))
            if win is None:
                return "❌ بازه را مثل 23:00-07:00 بنویس (یا off).\n\n" + usage
        lines = []
        for fid in ids:
            rec = self.state.fills[fid]
            if win is None:
                rec.pop("rest", None)
                lines.append(f"✅ پر کردن #{fid}: ساعتِ استراحت برداشته شد.")
            else:
                rec["rest"] = windows.fmt_window(win)
                lines.append(f"✅ پر کردن #{fid}: از {windows.fmt_clock(win[0])} تا {windows.fmt_clock(win[1])} "
                             f"استراحت می‌کند (به وقتِ {self._tz()[1]}) و بقیهٔ ساعت‌ها روزی "
                             f"{int(rec.get('per_day') or 0)} پست می‌فرستد.")
        self.state.touch()
        return "\n".join(lines)
