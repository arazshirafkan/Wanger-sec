"""The owner's tools for looking and testing (version 6):

  /why [N] [@channel | word]   the decisions the bot made lately: for every post - sent, repeat, filtered ...
  /stats [days] [@channel]     how many posts came, went, were repeats ... per source and per destination
  /check ...                   what WOULD happen to a post (nothing is sent, nothing is remembered)
  /daily [HH:MM | off]         the report of the day (now), and the nightly report to the owner
  /backup  /restore            the whole state as a file, and back from it (with a confirmation)

Everything here only reads - except /daily HH:MM (it sets the same setting as /set report) and /restore.
"""
from __future__ import annotations

import asyncio
import io
import json
import re
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Dict, List, Optional, Tuple, Union

from telethon import utils
from telethon.tl import types

import dupes
import knobs as kn
import texts
import windows
from commands import Command, norm
from common import media_kind
from control import _after
from delivery import LOG_LIMIT, STATS_DAYS, Job, Ticket, _snippet
from state import SCHEMA_VERSION, State

SRC_COUNTERS = (("out", "رفت"), ("dup", "تکراری"), ("filt", "فیلتر"), ("mute", "سکوت"), ("cap", "سقف"),
                ("stale", "کهنه"), ("fail", "ناموفق"), ("gone", "پاک‌شده"))
DST_COUNTERS = (("out", "فرستاده شد"), ("dup", "تکراری"), ("filt", "فیلتر"), ("mute", "سکوت"),
                ("stale", "کهنه"), ("fail", "ناموفق"))

WHY_DEFAULT = 15
WHY_MAX = 50
SHOW_TEXT = 700                      # characters of a final text that /check shows
BACKUP_MAX = 4 * 1024 * 1024         # a backup file bigger than this is not read
RESTORE_WAIT = 300                   # seconds the owner has to confirm a restore
REPORT_LINES = 8                     # sources / destinations named in the daily report
REPORT_LATE = 3 * 3600               # the daily report is still sent this long after its time (the bot was off)

YES_WORDS = frozenset({"yes", "y", "ok", "confirm", "بله", "تایید", "تاییدمیکنم", "باشه"})
NO_WORDS = frozenset({"no", "n", "cancel", "نه", "لغو", "انصراف"})

# a link to one post of a channel: t.me/name/123  or  t.me/c/1234567890/123
_POST_LINK = re.compile(r"^(?:https?://)?(?:t|telegram)\.me/(?:s/)?(?:c/(\d+)|([A-Za-z0-9_]{3,}))/(\d+)(?:[/?#].*)?$", re.I)
_LINKISH = re.compile(r"(?:^|/)(?:t|telegram)\.me/", re.I)
_DIGITS = re.compile(r"^\d{1,12}$")

_BACKUP_DICTS = ("admins", "bots", "bot_opts", "sources", "targets", "groups", "gbans", "schedules", "fills", "settings")
_BACKUP_LISTS = ("rewrites", "strips", "skips")


# ------------------------------------------------------------------------------------ pure helpers
def received(rec: Dict[str, int]) -> int:
    """How many posts a source brought: the ones that went on to the destinations and the ones stopped at once."""
    return int(rec.get("in", 0)) + int(rec.get("filt", 0)) + int(rec.get("mute", 0)) + int(rec.get("cap", 0))


def counter_line(rec: Dict[str, int], counters) -> str:
    """«رفت 9 | تکراری 2» - only what is not zero."""
    return " | ".join(f"{label} {rec[key]}" for key, label in counters if rec.get(key))


def add_counts(total: Dict[str, int], rec: Dict[str, int]) -> None:
    for k, v in rec.items():
        total[k] = total.get(k, 0) + int(v)


def post_link(token: str) -> Optional[Tuple[str, int]]:
    """'https://t.me/name/123' -> ('@name', 123);  't.me/c/123456/7' -> ('-100123456', 7);  else None."""
    m = _POST_LINK.match((token or "").strip())
    if not m:
        return None
    chan = "-100" + m.group(1) if m.group(1) else "@" + m.group(2)
    return chan, int(m.group(3))


def clip(text: str, limit: int = SHOW_TEXT) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def read_backup(data: Optional[bytes]) -> Tuple[Optional[dict], str]:
    """The bytes of a backup file -> (the state it holds, "") or (None, why it is not usable)."""
    if not data:
        return None, "فایل خالی است یا نتوانستم آن را بگیرم."
    if len(data) > BACKUP_MAX:
        return None, "فایل خیلی بزرگ است؛ این پشتیبانِ ربات نیست."
    try:
        obj = json.loads(data.decode("utf-8"))
    except Exception:
        return None, "این فایل خوانده نشد؛ پشتیبانی که با /backup گرفته شده یک فایل متنیِ json است."
    if not isinstance(obj, dict) or not (set(obj) & (set(_BACKUP_DICTS) | set(_BACKUP_LISTS))):
        return None, "این پشتیبانِ GroupGuard نیست."
    v = obj.get("v", 1)
    if not isinstance(v, int) or v > SCHEMA_VERSION:
        return None, "این فایل را نسخهٔ جدیدتری از ربات ساخته؛ این نسخه نمی‌تواند آن را بخواند."
    if any(k in obj and not isinstance(obj[k], dict) for k in _BACKUP_DICTS) or \
            any(k in obj and not isinstance(obj[k], list) for k in _BACKUP_LISTS):
        return None, "محتوای فایل درست نیست (یک بخشش شکل دیگری دارد)."
    try:
        State(json.loads(json.dumps(obj)))                       # it must load
    except Exception as e:
        return None, f"محتوای فایل درست نیست ({type(e).__name__})."
    return obj, ""


def backup_counts(obj: dict) -> str:
    """One line with what a stored state holds."""
    n = lambda k: len(obj.get(k) or ())                           # noqa: E731
    return (f"مبدأ {n('sources')} | مقصد {n('targets')} | گروه {n('groups')} | ادمین {n('admins')} | "
            f"ربات مجاز {n('bots')} | تایمر {n('schedules')} | «پر کردن» {n('fills')} | "
            f"جایگزینی {n('rewrites')} | حذفِ خط {n('strips')} | کلمهٔ ممنوعه {n('skips')}")


class PostView:
    """A message as the router should see it when /check is given a copy of it: with the id the post has in its
    channel, and with a «forwarded from» mark only if the channel itself had forwarded it from somewhere."""

    def __init__(self, msg, post_id: Optional[int] = None, own_forward: bool = False):
        self._m = msg
        self.id = post_id or getattr(msg, "id", 0)
        self.fwd_from = None if own_forward else getattr(msg, "fwd_from", None)

    def __getattr__(self, name: str):
        return getattr(self._m, name)


def text_post(text: str):
    """A made-up text post for /check."""
    return SimpleNamespace(id=0, message=text, entities=None, media=None, fwd_from=None, reply_markup=None,
                           grouped_id=None, date=datetime.now(timezone.utc), reply_to=None, action=None, out=False)


class InsightMixin:
    def _insight_handlers(self) -> dict:
        return {"why": self._o_why, "stats": self._o_stats, "check": self._o_check, "daily": self._o_daily,
                "backup": self._o_backup, "restore": self._o_restore}

    # ================================================================================ small helpers
    def _when_text(self, ts: float) -> str:
        tz, _name = self._tz()
        d = datetime.fromtimestamp(ts, tz)
        if d.date() == datetime.fromtimestamp(self._now(), tz).date():
            return d.strftime("%H:%M")
        return d.strftime("%m-%d %H:%M")

    def _ago(self, ts: Optional[float]) -> str:
        if ts is None:
            return "از وقتی ربات روشن شده پستی نیامده"
        return f"{texts.fmt_remaining(self._now() - ts)} پیش"

    def _wait_count(self, cid: int) -> int:
        """Posts of a destination that wait: in its queue, sending now, parked for the night, in a digest."""
        dq = self._dests.get(cid)
        n = (len(dq.items) + (1 if dq.busy else 0)) if dq else 0
        n += len(self._parked.get(cid, ()))
        n += len((self._digests.get(cid) or {}).get("items", ()))
        return n

    # ================================================================================ /why
    async def _o_why(self, event, cmd: Command) -> str:
        n = WHY_DEFAULT
        words: List[str] = []
        for tok in cmd.raw:
            if _DIGITS.match(norm(tok)):
                n = max(1, min(WHY_MAX, int(norm(tok))))
            else:
                words.append(tok)
        name = ""                                     # what the owner asked about (shown)
        needle = ""                                   # what a line must contain (a channel is written «like this»)
        if words:
            found = self._find_any(words[0]) if len(words) == 1 else None
            name = (found[1].get("title") or str(found[0])) if found else " ".join(words)
            needle = f"«{name}»" if found else name
        rows = [(ts, line) for ts, line in reversed(self._decisions) if not needle or needle.lower() in line.lower()]
        if not self._decisions:
            return ("🧾 هنوز تصمیمی ثبت نشده. هر پستی که برسد (فرستاده شد، تکراری بود، فیلتر شد ...) اینجا می‌آید.\n"
                    f"(تا {LOG_LIMIT} تصمیمِ آخر و فقط از آخرین روشن‌شدنِ ربات نگه داشته می‌شود.)")
        if not rows:
            return f"🧾 در {len(self._decisions)} تصمیمِ آخر چیزی دربارهٔ «{name}» نیست."
        shown = rows[:n]
        head = (f"🧾 تصمیم‌های اخیرِ ربات دربارهٔ «{name}» ({len(shown)} از {len(rows)})" if needle
                else f"🧾 {len(shown)} تصمیمِ آخرِ ربات (تازه‌ترین بالاست)")
        lines = [head, ""] + [f"{self._when_text(ts)}  {line}" for ts, line in shown]
        lines += ["", "بیشتر: /why 40   |   یک کانال: /why @کانال   |   یک کلمه: /why تکراری",
                  "✅ رفت  ♻️ تکراری  ⏭ رد شد  🔕 سکوت  ⌛️ کهنه  ⚠️ خطا  🌙 شب  📰 خلاصه  🕘 بازبینی  ⏳ نگه‌داری"]
        return "\n".join(lines)

    # ================================================================================ /stats
    def _stat_totals(self, days: int) -> Tuple[Dict[str, int], Dict[str, int]]:
        """The numbers of all the present sources / destinations for the last `days` days."""
        s_tot: Dict[str, int] = {}
        d_tot: Dict[str, int] = {}
        for cid in self.state.sources:
            add_counts(s_tot, self._stats_of("s", cid, days))
        for cid in self.state.targets:
            add_counts(d_tot, self._stats_of("d", cid, days))
        return s_tot, d_tot

    def _days_label(self, days: int) -> str:
        if days <= 1:
            return f"امروز ({self._today()})"
        have = sorted(self.state.settings.get("stats") or {})[-days:]
        return f"{len(have) or days} روزِ آخر"

    async def _o_stats(self, event, cmd: Command) -> str:
        days = 1
        chan: Optional[Tuple[int, dict, str]] = None
        note = ""
        for tok in cmd.raw:
            w = norm(tok)
            if w in ("today", "امروز"):
                days = 1
            elif w in ("week", "هفته"):
                days = 7
            elif _DIGITS.match(w):
                days = int(w)
                if days > STATS_DAYS:
                    days, note = STATS_DAYS, f"(آمار فقط {STATS_DAYS} روزِ آخر نگه داشته می‌شود)"
                days = max(1, days)
            else:
                chan = self._find_any(tok)
                if chan is None:
                    return f"❌ «{tok}» جزو مبدأها و مقصدها نیست. (/srcs  /dsts)"
        if chan is not None:
            return self._stats_of_channel(*chan, days, note)
        if not self.state.sources and not self.state.targets:
            return "هنوز کانالی ثبت نشده. /addsrc @channel  و  /adddst @channel"
        lines = [f"📊 آمار {self._days_label(days)}" + (f" {note}" if note else "")]
        s_tot, d_tot = self._stat_totals(days)
        if not received(s_tot) and not d_tot:
            return (lines[0] + "\nهنوز پستی شمرده نشده؛ با رسیدنِ پست‌ها اینجا پر می‌شود.\n"
                    "(آمار ذخیره می‌شود و تا ۸ روزِ آخر می‌ماند، حتی بعد از ری‌استارت؛ ربات‌های مجاز در آن نیستند.)")
        lines.append("")
        lines.append("📥 مبدأها")
        for cid, info in self.state.sources.items():
            rec = self._stats_of("s", cid, days)
            tag = self._chan_note(info)
            body = counter_line(rec, SRC_COUNTERS)
            if received(rec):
                lines.append(f"• {info.get('title') or cid}{tag}: آمد {received(rec)}" + (f" | {body}" if body else ""))
            else:
                lines.append(f"• {info.get('title') or cid}{tag}: پستی نیامد")
        lines.append("")
        lines.append("📤 مقصدها")
        for cid, info in self.state.targets.items():
            rec = self._stats_of("d", cid, days)
            wait = self._wait_count(cid)
            body = counter_line(rec, DST_COUNTERS)
            extra = f" | منتظر {wait}" if wait else ""
            lines.append(f"• {info.get('title') or cid}{self._chan_note(info)}: " + ((body + extra) if body or extra
                                                                                       else "چیزی نرفت"))
        if days > 1:
            lines += ["", "روز به روز (آمد → رفت به مقصدها):"]
            st = self.state.settings.get("stats") or {}
            for day in sorted(st)[-days:]:
                came = sent = 0
                for cid in self.state.sources:
                    came += received((st[day].get("s") or {}).get(str(cid)) or {})
                for cid in self.state.targets:
                    sent += int(((st[day].get("d") or {}).get(str(cid)) or {}).get("out", 0))
                lines.append(f"{day}: {came} → {sent}")
        lines += ["", "یک کانال: /stats @کانال   |   چند روز: /stats 7   |   چرا؟ /why   |   گزارشِ روز: /daily"]
        return "\n".join(lines)

    def _stats_of_channel(self, cid: int, info: dict, kind: str, days: int, note: str) -> str:
        label = self._chan_label(cid, info)
        role = "مبدأ" if kind == "src" else "مقصد"
        lines = [f"📊 آمار {role} {label} — {self._days_label(days)}" + (f" {note}" if note else "")]
        if self._is_muted(info):
            lines.append("🔕 " + self._mute_text(info))
        if kind == "src":
            rec = self._stats_of("s", cid, days)
            lines.append(f"آمد: {received(rec)} پست")
            for key, name in SRC_COUNTERS:
                if rec.get(key):
                    lines.append(f"• {name}: {rec[key]}")
            lines.append(f"آخرین پست: {self._ago(self._last_in.get(cid))}")
            cap = int(kn.effective("cap", info) or 0)
            if cap:
                lines.append(f"سقفِ روزانه: {cap} (امروز {self._cap_count(cid)})")
            prio = int(kn.effective("prio", info) or 5)
            if prio != 5:
                lines.append(f"اولویت: {prio}")
            if info.get("nf"):
                lines.append("🔒 فوروارد را بسته؛ پست‌هایش خودکار کپی می‌شود.")
            quiet = int(kn.effective("silence", info, self.state.settings) or 0)
            if quiet:
                lines.append(f"هشدارِ بی‌خبری: بعد از {windows.fmt_duration(quiet)}"
                             + (" (هشدار داده شد)" if cid in self._silent_told else ""))
        else:
            rec = self._stats_of("d", cid, days)
            if not rec:
                lines.append("چیزی به این کانال نرفت.")
            for key, name in DST_COUNTERS:
                if rec.get(key):
                    lines.append(f"• {name}: {rec[key]}")
            wait = self._wait_count(cid)
            if wait:
                lines.append(f"منتظرِ فرستادن: {wait} پست")
            last = self._last_post.get(cid)
            if last is not None:
                lines.append(f"آخرین پست: {texts.fmt_remaining(time.monotonic() - last)} پیش")
            b = self._brake.get(cid)
            if b and time.monotonic() < b[0]:
                lines.append(f"🐢 بعد از محدودیتِ تلگرام الان {b[1]} برابر آهسته‌تر می‌فرستد.")
            gap = self._gap_for(cid)
            if gap >= 1:
                lines.append(f"فاصلهٔ دو پست: {windows.fmt_duration(gap)}")
            lines.append(f"حالت: {'کپی' if (kn.get(info, 'mode') or self._copy_mode()) == 'copy' else 'فوروارد'}")
        if days > 1:
            st = self.state.settings.get("stats") or {}
            lines += ["", "روز به روز:"]
            side = "s" if kind == "src" else "d"
            for day in sorted(st)[-days:]:
                r = (st[day].get(side) or {}).get(str(cid)) or {}
                lines.append(f"{day}: " + (f"آمد {received(r)} | " if kind == "src" else "")
                             + f"رفت {int(r.get('out', 0))}")
        return "\n".join(lines)

    # ================================================================================ /check
    def _check_usage(self) -> str:
        return ("🔎 /check — ببین یک پست چه سرنوشتی خواهد داشت (چیزی فرستاده یا ثبت نمی‌شود).\n\n"
                "سه راه:\n"
                "۱) یک پست از کانالِ مبدأ را برای ربات فوروارد کن و در جوابش بنویس:  /check\n"
                "۲) لینکِ پست:  /check https://t.me/channel/123   (یا  /check @مبدأ 123)\n"
                "۳) یک متنِ آزمایشی:  /check @مبدأ متنِ پست\n\n"
                "می‌گوید: کدام مقصدها می‌گیرند، تکراری است یا نه (و چند درصد شبیه)، کلمهٔ ممنوعه یا فیلتر، "
                "سکوت و سقف، ساعتِ خاموشی و متنِ نهایی در حالتِ کپی.\n"
                "اگر چند مبدأ داری و ربات نمی‌تواند حدس بزند پست از کجاست، مبدأ را بنویس: /check @مبدأ")

    async def _fetch_post(self, cid: int, info: dict, post_id: int) -> Optional[list]:
        """The messages of one post of a source (all the files of an album), or None."""
        peer = await self._peer_for(cid, info)
        if peer is None:
            return None
        got = await self.client.get_messages(peer, ids=[post_id])
        m = got[0] if isinstance(got, (list, tuple)) and got else (got if got and not isinstance(got, (list, tuple)) else None)
        if m is None or getattr(m, "action", None) is not None:
            return None
        gid = getattr(m, "grouped_id", None)
        if gid is None:
            return [m]
        near = await self.client.get_messages(peer, ids=list(range(max(1, post_id - 9), post_id + 10)))
        album = [x for x in (near or []) if x is not None and getattr(x, "grouped_id", None) == gid]
        return sorted(album, key=lambda x: x.id) or [m]

    async def _check_input(self, event, cmd: Command) -> Union[str, Tuple[int, list, str]]:
        """What /check is about -> (source id, messages, a note) - or the text of an explanation."""
        if not self.state.sources:
            return "هنوز مبدأیی ثبت نشده. /addsrc @channel"
        raw = list(cmd.raw)
        src_id: Optional[int] = None
        post_no: Optional[int] = None
        used = 0
        if raw:
            link = post_link(raw[0])
            if link is not None:
                chan, post_no = link
                used = 1
            elif _LINKISH.search(raw[0]):
                return ("❌ لینکِ خودِ پست را بده، با شمارهٔ پست؛ مثل  https://t.me/channel/123\n"
                        "(در تلگرام روی پست بزن ← Copy Link)")
            elif self._is_chan_token(raw[0]):
                chan = raw[0]
                used = 1
                if len(raw) == 2 and _DIGITS.match(norm(raw[1])):
                    post_no, used = int(norm(raw[1])), 2
            else:
                chan = None
            if chan is not None:
                src_id = self._find_channel(self.state.sources, chan)
                if src_id is None:
                    if self._find_channel(self.state.targets, chan) is not None:
                        return f"❌ «{chan}» کانالِ مقصد است؛ /check برای پستِ یک مبدأ است."
                    return f"❌ «{chan}» جزو مبدأها نیست. (/srcs)"
        text = _after(cmd.rest, used)
        if post_no is not None:
            info = self.state.sources[src_id]
            try:
                msgs = await self._fetch_post(src_id, info, post_no)
            except Exception as e:
                return f"❌ نتوانستم پست را بخوانم ({type(e).__name__}). ربات باید عضو آن کانال باشد."
            if not msgs:
                return f"❌ پستِ شمارهٔ {post_no} در این کانال پیدا نشد (پاک شده یا شماره اشتباه است)."
            return src_id, msgs, ""
        if event.is_reply:
            r = await event.get_reply_message()
            if r is None:
                return "❌ پیامی که جوابش را دادی پیدا نشد."
            fwd = getattr(r, "fwd_from", None)
            fid = getattr(fwd, "from_id", None)
            origin = utils.get_peer_id(fid) if isinstance(fid, types.PeerChannel) else None
            if src_id is None and origin in self.state.sources:
                src_id = origin
            if src_id is None:
                src_id = self._only_source()
                if src_id is None:
                    return ("❌ نتوانستم بفهمم این پست از کدام مبدأ است (فوروارد از یک کانالِ مبدأ نیست).\n"
                            "مبدأ را بنویس:  /check @مبدأ   (در جوابِ همان پیام)")
            own = origin == src_id
            note = ""
            if getattr(r, "grouped_id", None) is not None:
                note = "(این یک تکه از آلبوم است؛ فقط همین تکه را سنجیدم. برای کلِ آلبوم لینکِ پست را بده.)"
            post_id = getattr(fwd, "channel_post", None) if own else None
            return src_id, [PostView(r, post_id, own_forward=own)], note
        if text:
            if src_id is None:
                src_id = self._only_source()
                if src_id is None:
                    return "❌ چند مبدأ داری؛ مبدأ را هم بنویس:  /check @مبدأ متنِ پست"
            return src_id, [text_post(text)], "(یک متنِ آزمایشی بود)"
        return self._check_usage()

    def _only_source(self) -> Optional[int]:
        return next(iter(self.state.sources)) if len(self.state.sources) == 1 else None

    async def _o_check(self, event, cmd: Command) -> str:
        got = await self._check_input(event, cmd)
        if isinstance(got, str):
            return got
        src_id, msgs, note = got
        return await self._check_report(src_id, msgs, note)

    def _check_skip_text(self, plan) -> Optional[str]:
        why = plan.skip
        if not why:
            return None
        info = plan.src_info or {}
        if why == "paused":
            return "⏸ انتشار متوقف است (/resume)."
        if why == "notargets":
            return f"⚠️ برای دسته‌های این مبدأ ({self._cats_text(info)}) هیچ مقصدی تعریف نشده. (/routes)"
        if why == "muted":
            return "🔕 این مبدأ " + self._mute_text(info)
        if why == "skipword":
            return f"⏭ کلمهٔ ممنوعهٔ «{plan.detail}» دارد. (/skips)"
        if why == "cap":
            return f"⛔️ سقفِ روزانهٔ این مبدأ ({plan.detail} پست) پر شده؛ تا فردا چیزی از آن نمی‌رود."
        if why.startswith("filt:"):
            return f"⏭ {plan.detail}"
        return f"⏭ ({why})"

    def _final_text(self, plan, entry, msgs: list, fp) -> Optional[str]:
        """The text a copy gets in this destination (None if it is not a copy or there is no text to show)."""
        info = plan.src_info or {}
        tk = Ticket(0, "mirror", plan.src, msgs, plan.label, "", info)
        job = Job(tk, entry.cid, entry.info, dupes.make_post([], []), fp, "copy", True, 5, 0.0)
        return self._copy_text(msgs, self._ctx_for(job, mode="copy"))

    def _copy_text(self, msgs: list, ctx) -> Optional[str]:
        """What a copy of this post says, as it would be sent with `ctx` (a short mark stands for the files);
        None when the post is not copied as text (a poll, a location ...). Also used by the «پر کردن» preview."""
        kinds = [media_kind(m) for m in msgs]
        if "other" in kinds:
            return None
        if len(msgs) > 1:
            parts = self._album_parts(msgs, ctx)
            if parts is None:
                return None
            _files, captions, _formats, at = parts
            cap = captions[at] if captions[at].strip() else next((c for c in captions if c.strip()), "")
            return f"[آلبوم با {len(msgs)} فایل]" + (f"\n{cap}" if cap.strip() else "")
        text, _ents = self._compose(msgs[0], ctx)
        if kinds[0] == "file":
            return "[فایل]" + (f"\n{text}" if text.strip() else "")
        return text if text.strip() else "(چیزی از متن نمی‌ماند؛ این پست فرستاده نمی‌شود)"

    async def _check_report(self, src_id: int, msgs: list, note: str) -> str:
        plan = self._plan("mirror", src_id, msgs)
        info = self.state.sources.get(src_id) or {}
        out = ["🔎 بررسیِ یک پست — چیزی فرستاده یا ثبت نمی‌شود",
               f"مبدأ: {self._chan_label(src_id, info)}",
               f"پست: «{_snippet(msgs)}»" + (f" ({len(msgs)} فایل)" if len(msgs) > 1 else "")]
        if note:
            out.append(note)
        stop = self._check_skip_text(plan)
        if stop:
            return "\n".join(out + ["", stop, "پس این پست به هیچ مقصدی نمی‌رود."])
        if self._g("dry"):
            out.append("🧪 حالتِ آزمایشی روشن است: در واقعیت هیچ پستی نمی‌رود. (/set dry off)")
        hold = float(kn.effective("hold", plan.src_info, self.state.settings) or 0)
        if hold > 0:
            out.append(f"⏳ اول {windows.fmt_duration(hold)} نگه داشته می‌شود (تا ویرایش‌های نویسنده جا بیفتد).")
        prio = int(kn.effective("prio", plan.src_info) or 5)
        if prio != 5:
            out.append(f"اولویتِ این مبدأ: {prio}")
        cap = int(kn.effective("cap", plan.src_info) or 0)
        if cap:
            out.append(f"سقفِ روزانهٔ این مبدأ: {self._cap_count(src_id)} از {cap} پست امروز رفته است.")
        near = self._dedup_similar() / 100.0
        recent_on = self._setting_int("dedup_recent", 1) == 1
        fp = self._fingerprint(msgs)
        text_w, _files_w = self._windows()
        now_t = time.time()
        pre = dupes.make_post([m.message or "" for m in msgs], msgs)
        mine = {e.cid for e in plan.entries if not e.blocked}
        if self._dedup_hours() > 0:
            for h in self._held.values():
                if mine & h.targets and dupes.same_story(pre, h.pre, near, fp, h.fp):
                    out.append(f"⏳ همین خبر (یا مشابهش) از «{h.ticket.label}» الان در حالتِ نگه‌داری است؛ "
                               "اگر این هم برسد فقط بهترین نسخه می‌رود.")
                    break
        out.append("")
        goes = 0
        finals: Dict[str, List[int]] = {}
        forward_with_extras = False
        if not plan.entries:
            out.append("این مبدأ مقصدی ندارد. (/routes)")
        for i, e in enumerate(plan.entries, 1):
            mode_word = "کپی" if e.mode == "copy" else "فوروارد"
            out.append(f"{i}) {self._chan_label(e.cid, e.info)} — {mode_word}")
            if e.blocked:
                if e.blocked == "muted":
                    out.append("   🔕 این مقصد در سکوت است؛ چیزی نمی‌گیرد.")
                else:
                    out.append(f"   ⏭ نمی‌رود: {e.detail}")
                continue
            reps, strips = self._rules_for(e.info)
            post = self._make_post(msgs, e.mode, reps, strips)
            why = await self._dup_reason(e.cid, e.info, post, fp)
            best = self._mem.best_similar(e.cid, post, now_t, text_w) if self._dedup_hours() > 0 else None
            if why:
                line = f"   ♻️ تکراری است: {dupes.REASONS.get(why, why)}"
                if why == "similar" and best:
                    line += f" ({int(best[0] * 100)}٪ شبیه، {texts.fmt_remaining(best[1])} پیش)"
                out.append(line)
                continue
            goes += 1
            out.append("   ✅ می‌رود" + ("" if self._dedup_hours() > 0 else " (جلوگیری از تکرار خاموش است: /dedup)"))
            if best and near and best[0] >= 0.4:
                limit = dupes.near_for(near, best[1]) if recent_on else near
                out.append(f"   شبیه‌ترین پستِ قبلی: {int(best[0] * 100)}٪ ({texts.fmt_remaining(best[1])} پیش)؛ "
                           f"از {int(round(limit * 100))}٪ به بالا تکراری حساب می‌شود.")
            left = self._quiet_left(e.info)
            if left is not None:
                out.append(f"   🌙 الان ساعتِ خاموشیِ این کانال است؛ {texts.fmt_remaining(left)} دیگر که تمام شد می‌رود.")
            span = float(kn.effective("digest", e.info) or 0)
            review = float(kn.effective("review", e.info) or 0)
            if span > 0:
                out.append(f"   📰 جدا نمی‌رود؛ در خلاصهٔ هر {windows.fmt_duration(span)} می‌آید.")
            elif review > 0:
                out.append(f"   🕘 با {windows.fmt_duration(max(60.0, review))} تأخیر در «زمان‌بندی‌شده‌ها»ی کانال می‌ماند.")
            gap = self._gap_for(e.cid)
            if gap >= 1:
                out.append(f"   ⏱ فاصلهٔ دو پست در این کانال {windows.fmt_duration(gap)} است.")
            b = self._brake.get(e.cid)
            if b and time.monotonic() < b[0]:
                out.append(f"   🐢 بعد از محدودیتِ تلگرام الان {b[1]} برابر آهسته‌تر می‌فرستد.")
            wait = self._wait_count(e.cid)
            if wait:
                out.append(f"   صف: {wait} پست جلوتر از این است.")
            if e.mode == "copy" and span <= 0:
                text = self._final_text(plan, e, msgs, fp)
                if text is not None:
                    finals.setdefault(text, []).append(i)
            elif e.mode != "copy":
                g = self.state.settings
                if (self.state.rewrites or self.state.strips or kn.get(e.info, "reps") or kn.get(e.info, "strips")
                        or kn.effective("footer", e.info, g) or kn.effective("srclink", e.info, g)
                        or kn.effective("buttons", e.info, g) or kn.effective("clean", e.info, g) != "off"):
                    forward_with_extras = True
        out.append("")
        out.append(f"نتیجه: به {goes} از {len(plan.entries)} مقصد می‌رود.")
        for text, idx in list(finals.items())[:3]:
            who = " و ".join(str(i) for i in idx)
            out += ["", f"✍️ متنِ نهایی در مقصدِ {who} (کپی):", "┄┄┄┄┄┄┄┄", clip(text), "┄┄┄┄┄┄┄┄"]
        if len(finals) > 3:
            out.append(f"(متنِ نهایی در {len(finals) - 3} مقصدِ دیگر هم کمی فرق دارد؛ نشان ندادم.)")
        if forward_with_extras:
            out += ["", "ℹ️ در مقصدهای «فوروارد» امضا، قانون‌های متنی و پاک‌سازی کار نمی‌کنند؛ برای آن‌ها: "
                        "/dstset @کانال mode copy"]
        return "\n".join(out)

    # ================================================================================ /daily
    def _daily_report(self) -> str:
        s_tot, d_tot = self._stat_totals(1)
        came = received(s_tot)
        lines = [f"📋 گزارشِ روز — {self._today()}", ""]
        if not came and not d_tot:
            lines.append("امروز هنوز پستی از مبدأها نرسیده است.")
        else:
            lines.append(f"📥 از مبدأها {came} پست آمد؛ 📤 {d_tot.get('out', 0)} بار به مقصدها فرستاده شد.")
            other = []
            for key, name, icon in (("dup", "تکراری", "♻️"), ("filt", "فیلتر", "⏭"), ("mute", "سکوت", "🔕"),
                                    ("stale", "کهنه", "⌛️"), ("fail", "ناموفق", "⚠️")):
                # a post can be stopped before it reaches the destinations (counted at its source) or by one
                # destination (counted there): both are «stopped»
                n = int(d_tot.get(key, 0)) + (int(s_tot.get(key, 0)) if key in ("filt", "mute") else 0)
                if n:
                    other.append(f"{icon} {name} {n}")
            if s_tot.get("cap"):
                other.append(f"⛔️ سقفِ روزانه {s_tot['cap']}")
            if other:
                lines.append("   " + "   ".join(other))
            srcs = sorted(((received(self._stats_of("s", c)), i.get("title") or str(c), self._stats_of("s", c))
                           for c, i in self.state.sources.items()), key=lambda t: -t[0])
            srcs = [t for t in srcs if t[0]][:REPORT_LINES]
            if srcs:
                lines += ["", "مبدأها:"]
                for n, title, rec in srcs:
                    body = counter_line(rec, SRC_COUNTERS)
                    lines.append(f"• {title}: آمد {n}" + (f" | {body}" if body else ""))
            dsts = sorted(((int(self._stats_of("d", c).get("out", 0)), i.get("title") or str(c), self._stats_of("d", c))
                           for c, i in self.state.targets.items()), key=lambda t: -t[0])
            dsts = [t for t in dsts if t[2]][:REPORT_LINES]
            if dsts:
                lines += ["", "مقصدها:"]
                for n, title, rec in dsts:
                    lines.append(f"• {title}: {counter_line(rec, DST_COUNTERS)}")
        notes = []
        if self.state.paused:
            notes.append("⏸ انتشار متوقف است (/resume)")
        if self._g("dry"):
            notes.append("🧪 حالتِ آزمایشی روشن است؛ هیچ پستی نمی‌رود (/set dry off)")
        waiting = self.pending_count()
        if waiting:
            notes.append(f"⏳ {waiting} پست هنوز منتظر است")
        notes += [f"🔕 {ln[2:]}" for ln in self._muted_list()]
        for cid, (until, factor) in self._brake.items():
            if time.monotonic() < until:
                notes.append(f"🐢 «{self._label_of(cid)}» به‌خاطر محدودیتِ تلگرام {factor} برابر آهسته است")
        for cid in sorted(self._silent_told):
            if cid in self.state.sources:
                notes.append(f"🤫 «{self._label_of(cid)}» ساکت است (پستی نیامده)")
        for fid in sorted(self.state.fills):
            rec = self.state.fills[fid]
            if rec.get("state") == "run" and rec.get("day") == self._fill_day(self._now()):
                notes.append(f"📦 پر کردن #{fid}: امروز {int(rec.get('day_n') or 0)} پست")
            elif rec.get("state") == "pause":
                notes.append(f"⏸ پر کردن #{fid} متوقف است")
        if notes:
            lines += ["", "نکته‌ها:"] + [f"• {n}" for n in notes]
        lines += ["", "جزئیات: /stats   |   چرا؟ /why   |   خاموش‌کردنِ این گزارش: /set report off"]
        return "\n".join(lines)

    async def _o_daily(self, event, cmd: Command) -> str:
        if cmd.raw:                                          # /daily 21:00  /daily off  = /set report ...
            shifted = Command("set", ["report"] + list(cmd.args), ["report"] + list(cmd.raw), "report " + cmd.rest)
            return await self._o_set(event, shifted)
        clock = kn.effective("report", self.state.settings)
        if clock:
            when = f"هر شب ساعت {clock} (به وقتِ {self._tz()[1]}) برایت می‌فرستمش"
        else:
            when = "ارسالِ خودکار خاموش است؛ برای روشن‌کردن: /daily 21:00"
        return self._daily_report() + f"\n\n🕘 {when}."

    async def _report_tick(self, now: float) -> None:
        """Once a day, at the time of /set report: the owner's daily report. When the bot was off or asleep at that
        time it is still sent, up to REPORT_LATE seconds late (never after midnight); after that the day is
        skipped - so switching the report on long after its time does not send one at once. /daily shows it
        any time."""
        clock = kn.effective("report", self.state.settings)
        at = windows.parse_clock(clock) if clock else None
        if at is None:
            return
        tz, _name = self._tz()
        day = datetime.fromtimestamp(now, tz).strftime("%Y-%m-%d")
        if self.state.settings.get("report_day") == day:
            return
        minute = windows.minute_of_day(now, tz)
        if minute < at or minute >= min(at + REPORT_LATE // 60, 1440):
            return
        self.state.settings["report_day"] = day
        self.state.touch()
        await self.notify_owner(self._daily_report(), silent=True)

    # ================================================================================ /backup /restore
    def _backup_file(self) -> io.BytesIO:
        tz, _name = self._tz()
        bio = io.BytesIO(self.state.to_json().encode("utf-8"))
        bio.name = "groupguard-backup-" + datetime.fromtimestamp(self._now(), tz).strftime("%Y-%m-%d-%H%M") + ".json"
        return bio

    async def _send_backup(self, chat_id, caption: str) -> None:
        await self.client.send_file(chat_id, self._backup_file(), caption=caption, force_document=True)

    async def _o_backup(self, event, cmd: Command) -> str:
        s = self.state
        caption = ("💾 پشتیبانِ همهٔ تنظیم‌های ربات (کانال‌ها، قانون‌ها، گروه‌ها، ادمین‌ها، تایمرها ...).\n"
                   f"{backup_counts(s.to_dict())}\n"
                   "برای برگرداندن: همین فایل را در جوابش /restore بزن (یا فایل را بفرست و در جوابش /restore بنویس).")
        try:
            await self._send_backup(event.chat_id, caption)
        except Exception as e:
            return f"❌ نتوانستم فایل را بفرستم ({type(e).__name__}). کمی بعد دوباره امتحان کن."
        return ""

    @staticmethod
    def _has_file(msg) -> bool:
        return msg is not None and getattr(msg, "document", None) is not None

    async def _o_restore(self, event, cmd: Command) -> str:
        word = cmd.args[0] if cmd.args else ""
        if word in YES_WORDS:
            return await self._restore_apply(event)
        if word in NO_WORDS:
            had = self._restore_pending is not None
            self._restore_pending = None
            return "✅ بازیابی لغو شد؛ هیچ چیزی عوض نشد." if had else "چیزی برای لغو نبود."
        msg = event.message if self._has_file(getattr(event, "message", None)) else None
        if msg is None and event.is_reply:
            r = await event.get_reply_message()
            msg = r if self._has_file(r) else None
        if msg is None:
            return ("♻️ /restore — برگرداندنِ تنظیم‌ها از یک پشتیبان.\n"
                    "۱) با /backup فایل را بگیر (یا فایلی که قبلاً گرفتی را پیدا کن)\n"
                    "۲) در جوابِ همان فایل بنویس:  /restore\n"
                    "۳) ربات می‌گوید داخلش چیست؛ اگر درست بود بنویس:  /restore yes")
        size = getattr(getattr(msg, "file", None), "size", None)
        if isinstance(size, int) and size > BACKUP_MAX:
            return "❌ فایل خیلی بزرگ است؛ این پشتیبانِ ربات نیست."
        try:
            data = await msg.download_media(file=bytes)
        except Exception as e:
            return f"❌ نتوانستم فایل را بگیرم ({type(e).__name__})."
        obj, why = read_backup(data if isinstance(data, (bytes, bytearray)) else None)
        if obj is None:
            return "❌ " + why
        self._restore_pending = (obj, time.monotonic() + RESTORE_WAIT)
        lines = ["♻️ این فایل پشتیبانِ ربات است.",
                 "داخلِ فایل:  " + backup_counts(obj),
                 "الان:           " + backup_counts(self.state.to_dict()), ""]
        if (obj.get("settings") or {}).get("paused"):
            lines.append("⏸ در این پشتیبان انتشار متوقف بود؛ بعد از بازیابی باید /resume بزنی.")
        lines += ["⚠️ با تأیید، همهٔ تنظیم‌های الان (کانال‌ها، قانون‌ها، گروه‌ها، ادمین‌ها، تایمرها، «پر کردن»‌ها ...) "
                  "با محتوای این فایل عوض می‌شود. اول یک پشتیبان از حالتِ الان برایت می‌فرستم تا اگر خواستی برگردی.",
                  f"برای تأیید (تا {RESTORE_WAIT // 60} دقیقه):  /restore yes      |      لغو:  /restore no"]
        return "\n".join(lines)

    def _forget_waiting(self) -> int:
        """Nothing of the old world may stay in the pipes when a backup is put in. -> how many posts were waiting."""
        dropped = 0
        while True:                                       # the queue in front of the router
            try:
                self.queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            self.queue.task_done()
            dropped += 1
        dropped += self._drop_pending()                   # destination queues, the hold, the night, the digests
        self._fill_buf.clear()
        self._fill_full.clear()
        self._brake.clear()
        self._poll_fails.clear()
        self._silent_told.clear()
        self._cmap.clear()                                # copies of the old world: no edit sync / reply threading
        self._edited_text.clear()
        return dropped

    async def _restore_apply(self, event) -> str:
        pend = self._restore_pending
        if pend is None or time.monotonic() > pend[1]:
            self._restore_pending = None
            return "چیزی برای تأیید نیست (یا از فایل بیش از ۵ دقیقه گذشته). اول فایل را بفرست و /restore بزن."
        try:
            await self._send_backup(event.chat_id, "💾 نسخهٔ حالتِ قبل از بازیابی؛ اگر پشیمان شدی همین را /restore کن.")
        except Exception as e:
            return (f"❌ نتوانستم نسخهٔ حالتِ فعلی را برای ایمنی بفرستم ({type(e).__name__}); "
                    "برای همین بازیابی را انجام ندادم. کمی بعد دوباره امتحان کن.")
        data = json.loads(json.dumps(pend[0]))
        settings = data.setdefault("settings", {})
        settings.pop("cur", None)                            # the places in the sources: start from now again
        settings.pop("floor", None)
        old_targets = set(self.state.targets)
        had_timers = bool(self.state.schedules)
        self._restore_pending = None
        dropped = self._forget_waiting()
        self.state.replace_with(data)
        for cid in old_targets - set(self.state.targets):    # a destination the backup does not have
            self._mem.forget(cid)
            self._scanned.pop(cid, None)
            self._forget_destination(cid)
        for cid in set(self._last_in) - set(self.state.sources):
            self._last_in.pop(cid, None)
        self._sched_poke()                                   # the weekly timers are matched with Telegram soon
        lines = ["✅ بازیابی شد: " + backup_counts(self.state.to_dict()),
                 "• پست‌هایی که منتظر بودند دور ریخته شد." if dropped else "• هیچ پستی منتظر نبود.",
                 "• هر مبدأ از همین حالا شروع می‌کند؛ پست‌های بینِ زمانِ پشتیبان و الان جبران نمی‌شوند.",
                 "• اگر دسترسیِ ربات به کانال‌ها عوض شده: /checkdst"]
        if had_timers or self.state.schedules:
            lines.append("• تایمرهای هفتگی با پشتیبان هماهنگ می‌شوند؛ اگر در کانالی پیامِ زمان‌بندی‌شدهٔ اضافه ماند، "
                         "از «پیام‌های زمان‌بندی‌شده»ی همان کانال پاکش کن.")
        if self.state.paused:
            lines.append("⏸ انتشار متوقف است؛ برای ادامه: /resume")
        return "\n".join(lines)

    # ================================================================================ /status
    def _status_lines(self) -> List[str]:
        """The version-6 lines of /status."""
        s_tot, d_tot = self._stat_totals(1)
        lines: List[str] = []
        came = received(s_tot)
        if came or d_tot:
            bits = [f"{d_tot.get('out', 0)} بار فرستاده شد"]
            for key, name in (("dup", "تکراری"), ("fail", "ناموفق"), ("stale", "کهنه")):
                if d_tot.get(key):
                    bits.append(f"{d_tot[key]} {name}")
            lines.append(f"• امروز: {came} پست آمد؛ " + "، ".join(bits) + " (/stats)")
        waiting = self.pending_count()
        if waiting:
            parts = [f"صفِ مقصدها {sum(len(d.items) + (1 if d.busy else 0) for d in self._dests.values())}"]
            if self._held:
                parts.append(f"نگه‌داشته {len(self._held)}")
            parked = sum(len(j) for j in self._parked.values())
            if parked:
                parts.append(f"ساعتِ خاموشی {parked}")
            digest = sum(len(b["items"]) for b in self._digests.values())
            if digest:
                parts.append(f"خلاصه {digest}")
            lines.append(f"• منتظر: {waiting} پست ({'، '.join(parts)})")
        muted = self._muted_list()
        if muted:
            lines.append(f"• 🔕 در سکوت: {len(muted)} کانال (/mute)")
        if self._g("dry"):
            lines.append("• 🧪 حالتِ آزمایشی روشن است؛ هیچ پستی منتشر نمی‌شود (/set dry off)")
        slow = [cid for cid, (until, _f) in self._brake.items() if time.monotonic() < until]
        if slow:
            lines.append(f"• 🐢 {len(slow)} مقصد بعد از محدودیتِ تلگرام آهسته‌تر می‌فرستد")
        poll = int(self._g("poll") or 0)
        report = kn.effective("report", self.state.settings)
        lines.append("• پایشِ مبدأها: " + (f"هر {windows.fmt_duration(poll)}" if poll else "فقط یک‌بار بعد از روشن‌شدن")
                     + f" | گزارشِ روزانه: {report or 'خاموش'}")
        return lines
