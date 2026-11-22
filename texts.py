"""Persian texts and small formatting helpers. No Telethon in here."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import List

# Iran has no daylight saving time any more, so a fixed offset is fine.
TEHRAN = timezone(timedelta(hours=3, minutes=30))

FEATURE_LABELS = {
    "links": "حذف لینک و تبلیغ",
    "flood": "ضد فلود و اسپم",
    "service": "حذف پیام ورود و خروج",
}

# the command word that controls each feature
FEATURE_COMMANDS = {"links": "لینک", "flood": "فلود", "service": "سرویس"}

HELP_GROUP = """🛡 دستورهای ربات (داخل گروه؛ با ! یا / شروع کن)

!وضعیت — نمایش وضعیت ربات در این گروه
!لینک روشن | خاموش — حذف لینک و تبلیغ
!فلود روشن | خاموش — ضد فلود و اسپم
!سرویس روشن | خاموش — حذف پیام ورود و خروج

فقط مالک ربات و ادمین‌های ربات:
!فعال 30 — فعال‌سازی برای ۳۰ روز
!فعال دائم — فعال‌سازی دائمی
!غیرفعال — توقف فعالیت در این گروه

🔹 مالک اصلی گروه هم می‌تواند وضعیت را ببیند و سه قابلیت بالا را روشن/خاموش کند (وقتی ربات در گروهش فعال باشد)."""

HELP_OWNER = """🛡 راهنمای مالک ربات

— داخل هر گروه (با ! یا / شروع کن) —
!فعال 30 ← فعال‌سازی برای ۳۰ روز
!فعال دائم ← فعال‌سازی دائمی
!غیرفعال ← توقف فعالیت در آن گروه
!وضعیت ← وضعیت گروه
!لینک روشن|خاموش ← حذف لینک و تبلیغ
!فلود روشن|خاموش ← ضد فلود و اسپم
!سرویس روشن|خاموش ← حذف پیام ورود و خروج

— همین‌جا در پیوی (فقط مالک) —
/addadmin ID ← ادمین ربات (یا @username، یا ریپلای روی پیام فوروارد‌شدهٔ او)
/rmadmin ID ← حذف ادمین
/admins ← فهرست ادمین‌ها

/addsrc @channel ← کانال مبدأ (از آن فوروارد می‌شود)
   (کانال خصوصی: یک پیامش را فوروارد کن، ریپلای بزن و فقط /addsrc بنویس)
/rmsrc @channel
/srcs

/adddst @channel ← کانال مقصد (فوروارد و انتشار در آن)
/rmdst @channel
/dsts

/addbot @bot ← ربات مجاز (پیام خصوصی‌اش خودکار منتشر می‌شود)
/rmbot @bot
/bots

/groups ← فهرست گروه‌ها
/status ← وضعیت کلی ربات"""


def fmt_remaining(seconds: float) -> str:
    # Round to the nearest minute, so "7 days" typed a moment ago reads "7 روز",
    # not "6 روز و 23 ساعت".
    seconds = int((max(0.0, seconds) + 30) // 60) * 60
    d, rest = divmod(seconds, 86400)
    h, rest = divmod(rest, 3600)
    m = rest // 60
    parts = []
    if d:
        parts.append(f"{d} روز")
    if h:
        parts.append(f"{h} ساعت")
    if not d and m:
        parts.append(f"{m} دقیقه")
    return " و ".join(parts) or "کمتر از یک دقیقه"


def fmt_until(ts: float) -> str:
    return datetime.fromtimestamp(ts, TEHRAN).strftime("%Y-%m-%d %H:%M") + " (به وقت تهران)"


def chunk(text: str, limit: int = 3900) -> List[str]:
    """Split long text on line breaks so each piece fits in a Telegram message."""
    if len(text) <= limit:
        return [text]
    out, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) + 1 > limit:
            out.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        out.append(cur)
    return out
