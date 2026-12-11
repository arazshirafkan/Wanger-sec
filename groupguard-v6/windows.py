"""Small pure helpers for times: «2h» / «۳۰ دقیقه» durations, daily windows such as «23:00-07:00»
and clock times such as «21:30». No Telethon in here."""
from __future__ import annotations

import re
from typing import Optional, Tuple

from commands import norm

# unit word -> seconds
_UNITS = {
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1, "ثانیه": 1, "ثانیهها": 1,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60, "دقیقه": 60, "دقیقهها": 60,
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600, "ساعت": 3600,
    "d": 86400, "day": 86400, "days": 86400, "روز": 86400,
    "w": 604800, "week": 604800, "weeks": 604800, "هفته": 604800,
}
_DURATION_RE = re.compile(r"^(\d{1,7})([^\d]*)$")
MAX_DURATION = 365 * 86400


def parse_duration(text: str, default_unit: str = "m") -> Optional[int]:
    """'2h' / '2 ساعت' / '90' (in `default_unit`) -> seconds; None if it is not a duration (or is zero-length
    garbage). Zero is a valid duration ('0')."""
    t = norm("".join((text or "").split()))
    m = _DURATION_RE.match(t)
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    if not unit:
        unit = default_unit
    factor = _UNITS.get(unit)
    if factor is None:
        return None
    secs = n * factor
    return secs if secs <= MAX_DURATION else None


def fmt_duration(seconds: float) -> str:
    """Seconds -> «۲ ساعت و ۳۰ دقیقه» style text (ASCII digits, like the rest of the bot's texts)."""
    s = int(max(0, round(seconds)))
    if s < 60:
        return f"{s} ثانیه"
    d, rest = divmod(s, 86400)
    h, rest = divmod(rest, 3600)
    m, sec = divmod(rest, 60)
    parts = []
    if d:
        parts.append(f"{d} روز")
    if h:
        parts.append(f"{h} ساعت")
    if m and not d:
        parts.append(f"{m} دقیقه")
    if sec and not d and not h:                    # seconds only matter for short times («1 دقیقه و 30 ثانیه»)
        parts.append(f"{sec} ثانیه")
    return " و ".join(parts) or "کمتر از یک دقیقه"


# ---------------------------------------------------------------- clock times and windows
_CLOCK_RE = re.compile(r"^(\d{1,2})(?::(\d{2}))?$")


def parse_clock(text: str) -> Optional[int]:
    """'21:30' / '9' / '۰۹:۰۵' -> minutes after midnight (0..1439); None if it is not a time of day."""
    m = _CLOCK_RE.match(norm((text or "").replace("٫", ":").replace("：", ":")))
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    if h > 23 or mi > 59:
        return None
    return h * 60 + mi


def fmt_clock(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


_SEP_RE = re.compile(r"\s*(?:-|–|—|تا|to|until)\s*", re.IGNORECASE)


def parse_window(text: str) -> Optional[Tuple[int, int]]:
    """'23:00-07:00' / '23 تا 7' -> (start, end) in minutes after midnight. The window may go over midnight.
    start == end is not a window (None)."""
    t = norm(text or "")
    parts = _SEP_RE.split(t)
    if len(parts) != 2:
        return None
    a, b = parse_clock(parts[0]), parse_clock(parts[1])
    if a is None or b is None or a == b:
        return None
    return a, b


def fmt_window(win: Tuple[int, int]) -> str:
    return f"{fmt_clock(win[0])}-{fmt_clock(win[1])}"


def in_window(win: Tuple[int, int], minute: int) -> bool:
    """Is this minute of the day inside the window (start included, end excluded)?"""
    a, b = win
    if a < b:
        return a <= minute < b
    return minute >= a or minute < b


def seconds_to_end(win: Tuple[int, int], minute_float: float) -> float:
    """Seconds until the window ends, counted from `minute_float` (minutes after midnight, may have a
    fraction). Only meaningful while the time is inside the window."""
    end = win[1]
    left = end - minute_float
    if left <= 0:
        left += 1440
    return left * 60.0


def seconds_to_start(win: Tuple[int, int], minute_float: float) -> float:
    """Seconds until the window starts next (0 if it is on now)."""
    if in_window(win, int(minute_float)):
        return 0.0
    left = win[0] - minute_float
    if left <= 0:
        left += 1440
    return left * 60.0


def minute_of_day(ts: float, tz) -> float:
    """Minutes after midnight (with a fraction) of a unix time in the given tzinfo."""
    from datetime import datetime
    d = datetime.fromtimestamp(ts, tz)
    return d.hour * 60 + d.minute + d.second / 60.0
