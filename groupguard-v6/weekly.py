"""Weekly timer posts - the pure part: day / time / time-zone words and the arithmetic of
"this week's Thursday". No Telethon in here (so it can be tested without Telegram)."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import List, Optional, Tuple

from commands import norm

try:                                    # Python 3.9+
    from zoneinfo import ZoneInfo
except ImportError:                     # pragma: no cover
    ZoneInfo = None                     # type: ignore

DEFAULT_TZ = "Asia/Tehran"
DEFAULT_WEEKSTART = 5                   # Saturday: the week of Iran begins on Saturday

# Monday = 0 ... Sunday = 6 (the numbering of datetime.weekday())
DAY_NAMES = ("دوشنبه", "سه‌شنبه", "چهارشنبه", "پنج‌شنبه", "جمعه", "شنبه", "یک‌شنبه")

_DAY_WORDS = {
    0: ("monday", "mon", "دوشنبه"),
    1: ("tuesday", "tue", "tues", "سهشنبه"),
    2: ("wednesday", "wed", "چهارشنبه"),
    3: ("thursday", "thu", "thur", "thurs", "پنجشنبه"),
    4: ("friday", "fri", "جمعه"),
    5: ("saturday", "sat", "شنبه"),
    6: ("sunday", "sun", "یکشنبه"),
}
_DAY_LOOKUP = {norm(w): d for d, words in _DAY_WORDS.items() for w in words}
# "پنج شنبه" written with a space (two words)
_DAY_PAIRS = {("دو", "شنبه"): "دوشنبه", ("سه", "شنبه"): "سهشنبه", ("چهار", "شنبه"): "چهارشنبه",
              ("پنج", "شنبه"): "پنجشنبه", ("یک", "شنبه"): "یکشنبه"}


def parse_day(token: Optional[str]) -> Optional[int]:
    """'پنجشنبه' / 'thursday' / 'پنج‌شنبه‌ها' -> 3 (Monday = 0); anything else -> None."""
    n = norm(token or "")
    if n in _DAY_LOOKUP:
        return _DAY_LOOKUP[n]
    if n.endswith("ها") and n[:-2] in _DAY_LOOKUP:          # "پنجشنبه‌ها" = every Thursday
        return _DAY_LOOKUP[n[:-2]]
    return None


def join_day_words(tokens: List[str]) -> List[str]:
    """['پنج', 'شنبه', '12:12'] -> ['پنجشنبه', '12:12']."""
    out: List[str] = []
    i = 0
    while i < len(tokens):
        if i + 1 < len(tokens):
            joined = _DAY_PAIRS.get((norm(tokens[i]), norm(tokens[i + 1])))
            if joined:
                out.append(joined)
                i += 2
                continue
        out.append(tokens[i])
        i += 1
    return out


_TIME_RE = re.compile(r"^(\d{1,2})[:.](\d{2})$")


def parse_time(token: Optional[str]) -> Optional[Tuple[int, int]]:
    """'12:12' / '۱۲:۱۲' / '9.05' -> (12, 12) / (9, 5) (24-hour clock); anything else -> None."""
    m = _TIME_RE.match(norm(token or ""))
    if not m:
        return None
    hour, minute = int(m.group(1)), int(m.group(2))
    return (hour, minute) if hour <= 23 and minute <= 59 else None


def fmt_time(hour: int, minute: int) -> str:
    return f"{hour:02d}:{minute:02d}"


# ---------------------------------------------------------------- time zones
# Cities people write instead of "Europe/Rome" (keys are compared without spaces).
_CITIES = {
    "تهران": "Asia/Tehran", "ایران": "Asia/Tehran", "tehran": "Asia/Tehran",
    "کابل": "Asia/Kabul", "افغانستان": "Asia/Kabul",
    "دبی": "Asia/Dubai", "امارات": "Asia/Dubai", "دوحه": "Asia/Qatar", "قطر": "Asia/Qatar",
    "استانبول": "Europe/Istanbul", "ترکیه": "Europe/Istanbul", "آنکارا": "Europe/Istanbul",
    "باکو": "Asia/Baku", "مسکو": "Europe/Moscow",
    "لندن": "Europe/London", "انگلیس": "Europe/London",
    "برلین": "Europe/Berlin", "آلمان": "Europe/Berlin",
    "پاریس": "Europe/Paris", "فرانسه": "Europe/Paris",
    "رم": "Europe/Rome", "ایتالیا": "Europe/Rome", "میلان": "Europe/Rome",
    "مادرید": "Europe/Madrid", "اسپانیا": "Europe/Madrid",
    "آمستردام": "Europe/Amsterdam", "هلند": "Europe/Amsterdam",
    "بروکسل": "Europe/Brussels", "بلژیک": "Europe/Brussels",
    "وین": "Europe/Vienna", "اتریش": "Europe/Vienna",
    "زوریخ": "Europe/Zurich", "سوئیس": "Europe/Zurich",
    "استکهلم": "Europe/Stockholm", "سوئد": "Europe/Stockholm",
    "تورنتو": "America/Toronto", "ونکوور": "America/Vancouver", "کانادا": "America/Toronto",
    "نیویورک": "America/New_York", "لسآنجلس": "America/Los_Angeles", "لسانجلس": "America/Los_Angeles",
    "سیدنی": "Australia/Sydney", "ملبورن": "Australia/Melbourne",
}
_CITY_LOOKUP = {norm(k).replace(" ", ""): v for k, v in _CITIES.items()}
_OFFSET_RE = re.compile(r"^(?:utc|gmt)?([+-])(\d{1,2})(?::?(\d{2}))?$")
_IANA_RE = re.compile(r"^[A-Za-z][A-Za-z_]*(?:/[A-Za-z0-9_+\-]+){0,2}$")
_FIXED_TEHRAN = timezone(timedelta(hours=3, minutes=30), "Asia/Tehran")   # Iran has no daylight saving any more


def _fixed(minutes: int) -> Tuple[tzinfo, str]:
    sign = "+" if minutes >= 0 else "-"
    a = abs(minutes)
    name = f"UTC{sign}{a // 60:02d}:{a % 60:02d}"
    return timezone(timedelta(minutes=minutes), name), name


def _zone(key: str) -> Optional[Tuple[tzinfo, str]]:
    if ZoneInfo is not None:
        try:
            z = ZoneInfo(key)
            return z, getattr(z, "key", None) or key
        except Exception:
            pass
    if key == "Asia/Tehran":
        return _FIXED_TEHRAN, "Asia/Tehran"
    return None


def resolve_tz(text: Optional[str]) -> Optional[Tuple[tzinfo, str]]:
    """What the owner typed -> (tzinfo, canonical name) or None.
    Understands a city / country («رم»), an IANA name («Europe/Rome»), «UTC», and an offset («+3:30»)."""
    raw = (text or "").strip()
    if not raw:
        return None
    n = norm(raw).replace(" ", "")
    if n in ("utc", "gmt", "z"):
        return timezone.utc, "UTC"
    city = _CITY_LOOKUP.get(n)
    if city:
        return _zone(city)
    m = _OFFSET_RE.match(n)
    if m:
        hours, minutes = int(m.group(2)), int(m.group(3) or 0)
        if hours > 14 or minutes > 59:
            return None
        total = hours * 60 + minutes
        return _fixed(-total if m.group(1) == "-" else total)
    if not _IANA_RE.match(raw):
        return None
    got = _zone(raw)
    if got is None:                                       # "europe/rome" -> "Europe/Rome"
        title = "/".join("_".join(w.capitalize() for w in part.split("_")) for part in raw.split("/"))
        got = _zone(title)
    return got


def tz_label(name: str) -> str:
    """'به وقت تهران' / 'به وقت Europe/Rome'."""
    return "به وقت تهران" if name == "Asia/Tehran" else f"به وقت {name}"


# --------------------------------------------------------------- the week
def week_start(day: date, weekstart: int) -> date:
    """The first day of the week that contains `day` (weekstart: Monday = 0 ... Sunday = 6)."""
    return day - timedelta(days=(day.weekday() - weekstart) % 7)


def occurrence(wk: date, weekday: int, weekstart: int, hhmm: Tuple[int, int], tz: tzinfo) -> datetime:
    """The moment in the week that starts on `wk` when `weekday` at `hhmm` happens."""
    d = wk + timedelta(days=(weekday - weekstart) % 7)
    return datetime(d.year, d.month, d.day, hhmm[0], hhmm[1], tzinfo=tz)


def plan(now: float, weekday: int, hhmm: Tuple[int, int], tz: tzinfo, weekstart: int,
         margin: float = 120) -> dict:
    """This week's moment for a timer:
       {"week": first day of this week (ISO), "at": the moment (unix time),
        "future": True if it is still at least `margin` seconds away}"""
    local = datetime.fromtimestamp(now, tz)
    wk = week_start(local.date(), weekstart)
    at = occurrence(wk, weekday, weekstart, hhmm, tz).timestamp()
    return {"week": wk.isoformat(), "at": at, "future": at - now >= margin}


def week_start_ts(now: float, tz: tzinfo, weekstart: int) -> float:
    """Unix time of 00:00 on the first day of the current week."""
    wk = week_start(datetime.fromtimestamp(now, tz).date(), weekstart)
    return datetime(wk.year, wk.month, wk.day, tzinfo=tz).timestamp()


def next_publish(now: float, weekday: int, hhmm: Tuple[int, int], tz: tzinfo, weekstart: int,
                 margin: float = 120) -> float:
    """The next moment the timer will publish: this week's if it is still ahead, else next week's."""
    p = plan(now, weekday, hhmm, tz, weekstart, margin)
    if p["future"]:
        return p["at"]
    wk = week_start(datetime.fromtimestamp(now, tz).date(), weekstart) + timedelta(days=7)
    return occurrence(wk, weekday, weekstart, hhmm, tz).timestamp()


def fmt_when(ts: float, tz: tzinfo, tz_name: str) -> str:
    """'پنج‌شنبه 2026-11-26 ساعت 12:12 (به وقت تهران)'."""
    dt = datetime.fromtimestamp(ts, tz)
    return f"{DAY_NAMES[dt.weekday()]} {dt:%Y-%m-%d} ساعت {dt:%H:%M} ({tz_label(tz_name)})"
