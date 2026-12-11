"""The settings of version 6, one table: what each one is called (English and Persian), where it may be set
(everywhere = "g", on a source channel = "s", on a destination channel = "d"), what values it takes and how a
value is read and shown. The commands /set, /srcset and /dstset are built on it. No Telethon in here.

Values live in a dict `o` inside the holder: `state.settings["o"]` for the global level, `info["o"]` for a
channel. A name that is missing means «not set here: use the level above» (destination > source > global >
built-in default); «off» stores an explicit off-value, so a channel can switch off what the global level
switched on."""
from __future__ import annotations

from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from commands import norm, parse_switch
from windows import (fmt_clock, fmt_duration, fmt_window, parse_clock, parse_duration, parse_window)

UNSET = object()          # «go back to the level above»

_OFF_WORDS = frozenset({"off", "0", "no", "false", "خاموش", "نه", "هیچ", "none", "غیرفعال"})
_DEFAULT_WORDS = frozenset({"default", "reset", "unset", "پیشفرض", "حذف", "ازنو", "ریست"})
_ADD_WORDS = frozenset({"add", "+", "افزودن", "اضافه"})
_RM_WORDS = frozenset({"rm", "del", "remove", "-", "حذفکن", "پاککن"})


class Knob(NamedTuple):
    name: str
    scopes: str                       # letters of "gsd"
    kind: str                         # int | bool | choice | text | window | dur | list | clock
    words: Tuple[str, ...]            # accepted spellings (normalised: no half-spaces)
    label: str                        # Persian name
    help: str                         # what a value means
    default: Any = None
    lo: int = 0
    hi: int = 0
    unit: str = ""                    # unit of an int value
    dunit: str = "m"                  # unit of a bare number for a duration
    choices: Tuple[str, ...] = ()
    cwords: Optional[Dict[str, str]] = None      # extra spellings of the choices (Persian)
    off: Any = None                   # what «off» stores


def _k(*a, **kw) -> Knob:
    return Knob(*a, **kw)


KNOBS: Tuple[Knob, ...] = (
    _k("hold", "gs", "dur", ("hold", "نگهداری", "مکث"), "نگه‌داشتنِ پست قبل از ارسال",
       "پست چند ثانیه/دقیقه صبر می‌کند تا ویرایش‌های سریعِ نویسنده تمام شود، بهترین نسخه بماند و پستِ پاک‌شده نرود",
       default=0, hi=1800, dunit="s", off=0),
    _k("stale", "gd", "dur", ("stale", "کهنه", "انقضا"), "حذفِ پستِ کهنه",
       "پستی که بیشتر از این در صفِ یک مقصد بماند ارسال نمی‌شود (۰ = هیچ‌وقت حذف نشود)",
       default=1800, hi=86400, dunit="m", off=0),
    _k("rate", "gd", "int", ("rate", "نرخ", "سرعتساعتی"), "سرعتِ مقصد",
       "حداکثر چند پست در ساعت به یک مقصد برود (۰ = بدون محدودیت)", default=0, lo=0, hi=3600, unit="پست در ساعت", off=0),
    _k("quiet", "gd", "window", ("quiet", "خاموشی", "ساعتخاموشی", "شب"), "ساعتِ خاموشی",
       "در این ساعت‌ها پست‌ها نگه داشته می‌شوند و بعد از پایانِ آن آرام آرام می‌روند؛ مثال: 23:00-07:00", off=""),
    _k("mode", "d", "choice", ("mode", "حالت"), "حالتِ ارسال به این مقصد",
       "forward = فوروارد (با «فوروارد از») | copy = کپی (بدون «فوروارد از»)",
       choices=("forward", "copy"), cwords={"فوروارد": "forward", "کپی": "copy"}),
    _k("footer", "gd", "text", ("footer", "امضا", "پاورقی"), "امضا / متنِ پایین پست",
       "در حالت کپی، این متن زیرِ هر پست اضافه می‌شود", off=""),
    _k("srclink", "gd", "bool", ("srclink", "لینکمنبع", "منبع"), "لینکِ منبع",
       "در حالت کپی، زیرِ پست نوشته می‌شود از کدام کانال آمده", default=False, off=False),
    _k("buttons", "gd", "bool", ("buttons", "دکمهلینک", "دکمههاینوشته"), "دکمه‌های لینک به‌صورت متن",
       "در حالت کپی، دکمه‌های لینک‌دارِ پست (مثلاً «ثبت‌نام») به‌صورت خط‌هایی زیر پست نوشته می‌شوند", default=False, off=False),
    _k("clean", "gd", "choice", ("clean", "پاکسازی", "تمیز"), "پاک‌کردنِ آیدی و لینک",
       "در حالت کپی: mentions = آیدی‌های @ | links = لینک‌ها | all = هر دو | off = هیچ",
       default="off", choices=("off", "mentions", "links", "all"),
       cwords={"آیدی": "mentions", "لینک": "links", "همه": "all", "خاموش": "off"}, off="off"),
    _k("digest", "d", "dur", ("digest", "خلاصه", "دایجست"), "خلاصهٔ دوره‌ای",
       "پست‌ها یکی‌یکی نمی‌روند؛ هر چند دقیقه یک پیامِ خلاصه (فهرست تیترها) می‌رود", default=0, hi=86400, dunit="m", off=0),
    _k("review", "d", "dur", ("review", "بازبینی", "زمانبندی"), "بازبینی با زمان‌بندیِ تلگرام",
       "پست فوراً منتشر نمی‌شود؛ با این تأخیر در «زمان‌بندی‌شده‌ها»ی کانال می‌ماند تا خودت ببینی/ویرایش/حذف کنی",
       default=0, hi=7 * 86400, dunit="m", off=0),
    _k("cap", "s", "int", ("cap", "سقف", "سقفروزانه"), "سقفِ روزانهٔ این مبدأ",
       "حداکثر چند پست در روز از این کانال منتشر شود (۰ = بدون سقف)", default=0, lo=0, hi=1000, unit="پست در روز", off=0),
    _k("prio", "s", "int", ("prio", "priority", "اولویت"), "اولویتِ این مبدأ",
       "عدد ۱ تا ۹ (۹ = مهم‌ترین)؛ در صفِ یک مقصد پستِ مهم‌تر جلو می‌افتد و از دو نسخهٔ یک خبر، نسخهٔ مبدأ‌ِ مهم‌تر می‌ماند",
       default=5, lo=1, hi=9, unit="", off=5),
    _k("silence", "gs", "dur", ("silence", "بیخبری", "ساکتشدن"), "هشدارِ ساکت‌شدنِ مبدأ",
       "اگر از این مبدأ این‌قدر ساعت پستی نیامد به تو خبر بدهم (۰ = هشدار نده)", default=0, hi=30 * 86400, dunit="h", off=0),
    _k("autocopy", "gs", "bool", ("autocopy", "کپیخودکار"), "کپیِ خودکار از کانال‌های «ضدفوروارد»",
       "اگر کانالی فوروارد را بسته باشد، پست‌هایش خودکار کپی می‌شوند", default=True, off=False),
    _k("edits", "g", "bool", ("edits", "ویرایش", "همگامویرایش"), "همگام‌سازیِ ویرایش",
       "در حالت کپی، اگر پستِ مبدأ بعداً ویرایش شد، کپی هم ویرایش شود (حذف پست همگام نمی‌شود)", default=True, off=False),
    _k("only", "gsd", "list", ("only", "فقط", "کلماتمجاز"), "فقط با این کلمه‌ها",
       "فقط پست‌هایی که یکی از این کلمه/عبارت‌ها را دارند می‌روند؛ بقیه نمی‌روند"),
    _k("skip", "sd", "list", ("skip", "ممنوعه", "کلمهممنوع"), "کلمهٔ ممنوعهٔ این کانال",
       "پستِ دارای این کلمه/عبارت‌ها فقط برای این کانال رد می‌شود (برای همه‌جا: /addskip)"),
    _k("minlen", "gsd", "int", ("minlen", "حداقلطول", "کمترین"), "حداقلِ طولِ متن",
       "پستِ فقط‌متن که کوتاه‌تر از این تعداد حرف باشد نمی‌رود (عکس/فایل همیشه می‌رود)",
       default=0, lo=0, hi=2000, unit="حرف", off=0),
    _k("linkonly", "gsd", "bool", ("linkonly", "فقطلینک"), "رد کردنِ پستِ «فقط لینک»",
       "پستی که فقط یک لینک است و هیچ حرفی ندارد نمی‌رود", default=False, off=False),
    _k("nofwd", "gsd", "bool", ("nofwd", "بدونفوروارد", "فورواردنشده"), "رد کردنِ پست‌های فورواردشده",
       "پستی که خودِ کانالِ مبدأ از جای دیگر فوروارد کرده نمی‌رود", default=False, off=False),
    _k("ad", "gsd", "choice", ("ad", "تبلیغ", "تبلیغات"), "فیلترِ تبلیغ",
       "off = خاموش | on = فقط تبلیغ‌های واضح | strict = سخت‌گیرانه‌تر",
       default="off", choices=("off", "on", "strict"),
       cwords={"خاموش": "off", "روشن": "on", "سخت": "strict", "سختگیر": "strict"}, off="off"),
    _k("lang", "gsd", "choice", ("lang", "زبان"), "فقط یک زبان",
       "fa = فقط فارسی | en = فقط انگلیسی | any = همه", default="any", choices=("any", "fa", "en"),
       cwords={"فارسی": "fa", "انگلیسی": "en", "همه": "any"}, off="any"),
    _k("poll", "g", "dur", ("poll", "پایش", "بازدید"), "سر زدنِ دوره‌ایِ ربات به مبدأها",
       "هر چند دقیقه ربات خودش به مبدأها سر می‌زند تا پستی که خبرش نرسیده را بگیرد (۰ = خاموش)",
       default=600, hi=86400, dunit="m", off=0),
    _k("catchup", "g", "dur", ("catchup", "جبران", "عقبافتاده"), "جبرانِ پست‌های زمانِ خاموشی",
       "بعد از روشن‌شدن، پست‌هایی که تا این‌قدر ساعت پیش آمده‌اند و فرستاده نشده‌اند فرستاده می‌شوند (۰ = خاموش)",
       default=21600, hi=7 * 86400, dunit="h", off=0),
    _k("report", "g", "clock", ("report", "گزارشروزانه"), "گزارشِ روزانه",
       "هر روز در این ساعت (به وقت /tz) خلاصهٔ کار را برایت می‌فرستم؛ مثال: 21:00", off=None),
    _k("dry", "g", "bool", ("dry", "dryrun", "آزمایشی"), "حالتِ آزمایشی",
       "همه‌چیز را حساب می‌کنم و در /why می‌نویسم، ولی هیچ پستی نمی‌فرستم", default=False, off=False),
)

BY_NAME: Dict[str, Knob] = {k.name: k for k in KNOBS}
_LOOKUP: Dict[str, Knob] = {}
for _k_ in KNOBS:
    for _w in _k_.words:
        _LOOKUP[norm(_w)] = _k_


def find(word: str) -> Optional[Knob]:
    return _LOOKUP.get(norm(word or ""))


def for_scope(scope: str) -> List[Knob]:
    return [k for k in KNOBS if scope in k.scopes]


# -------------------------------------------------------------------------------- storage
def get(holder: Optional[dict], name: str) -> Any:
    """What is set on this level (None = nothing)."""
    o = (holder or {}).get("o")
    return o.get(name) if isinstance(o, dict) else None


def has(holder: Optional[dict], name: str) -> bool:
    o = (holder or {}).get("o")
    return isinstance(o, dict) and name in o


def put(holder: dict, name: str, value: Any) -> None:
    """Set a value on a level (UNSET removes it)."""
    if value is UNSET:
        o = holder.get("o")
        if isinstance(o, dict):
            o.pop(name, None)
            if not o:
                holder.pop("o", None)
        return
    holder.setdefault("o", {})[name] = value


def effective(name: str, *levels: Optional[dict]) -> Any:
    """The value from the first level (give them most specific first) that has one, else the built-in default."""
    for lv in levels:
        if has(lv, name):
            return get(lv, name)
    return BY_NAME[name].default


def lists(name: str, *levels: Optional[dict]) -> List[Tuple[int, list]]:
    """For the filters that add up: (level number, words) of every level that has some."""
    out = []
    for i, lv in enumerate(levels):
        v = get(lv, name)
        if v:
            out.append((i, list(v)))
    return out


def filter_opts(*levels: Optional[dict]) -> Dict[str, Any]:
    """The filter settings (only, skip, minlen, linkonly, nofwd, ad, lang) of ONE level, in the form
    filters.check wants. Levels are checked one by one by the caller."""
    out: Dict[str, Any] = {}
    for lv in levels:
        for name in ("only", "skip", "minlen", "linkonly", "nofwd", "ad", "lang"):
            if has(lv, name):
                out[name] = get(lv, name)
    return out


# -------------------------------------------------------------------------------- reading values
def _choice(knob: Knob, word: str) -> Optional[str]:
    w = norm(word)
    if w in knob.choices:
        return w
    if knob.cwords:
        for k, v in knob.cwords.items():
            if norm(k) == w:
                return v
    return None


def parse_value(knob: Knob, words: List[str], text: str, current: Any = None) -> Tuple[bool, Any, str]:
    """Read what the owner typed after the setting's name.

    `words`: the normalised words; `text`: the same as typed (after the name). `current`: the value now on
    this level (for the add/remove of list settings). -> (ok, value, error). The value may be UNSET."""
    first = words[0] if words else ""
    if not words:
        return False, None, "یک مقدار بنویس."
    if first in _DEFAULT_WORDS and knob.kind != "list":
        return True, UNSET, ""
    kind = knob.kind
    if kind == "list":
        return _parse_list(knob, words, text, current)
    if kind == "text":
        if first in _OFF_WORDS and len(words) == 1:
            return True, "", ""
        if len(text) > 300:
            return False, None, "این متن خیلی بلند است (حداکثر ۳۰۰ حرف)."
        return True, text.strip(), ""
    if first in _OFF_WORDS and kind != "bool" and not (kind == "choice" and knob.off is None):
        return True, knob.off, ""
    if kind == "bool":
        sw = parse_switch(first)
        if sw is None:
            return False, None, "روشن یا خاموش بنویس."
        return True, sw, ""
    if kind == "choice":
        c = _choice(knob, first)
        if c is None:
            return False, None, "یکی از این‌ها را بنویس: " + "، ".join(knob.choices)
        return True, c, ""
    if kind == "int":
        w0 = first
        if not w0.isdigit() or len(w0) > 6:
            return False, None, "یک عدد بنویس (یا off)."
        n = int(w0)
        if not knob.lo <= n <= knob.hi:
            return False, None, f"عدد باید بین {knob.lo} و {knob.hi} باشد (یا off)."
        return True, n, ""
    if kind == "dur":
        secs = parse_duration("".join(words), knob.dunit)
        if secs is None:
            return False, None, "مدت را مثل 30m، 2h، 90s یا «۱۰ دقیقه» بنویس (یا off)."
        if secs > knob.hi:
            return False, None, f"حداکثر {fmt_duration(knob.hi)} می‌شود."
        return True, secs, ""
    if kind == "window":
        win = parse_window(" ".join(words))
        if win is None:
            return False, None, "بازه را مثل 23:00-07:00 بنویس (یا off)."
        return True, fmt_window(win), ""
    if kind == "clock":
        c = parse_clock(first)
        if c is None:
            return False, None, "ساعت را مثل 21:00 بنویس (یا off)."
        return True, fmt_clock(c), ""
    return False, None, "نوع نامعلوم."


def _split_phrases(text: str) -> List[str]:
    out, seen = [], set()
    for p in text.replace("،", "|").replace("\n", "|").split("|"):
        p = " ".join(p.split())
        if p and p.lower() not in seen:
            seen.add(p.lower())
            out.append(p)
    return out


def _parse_list(knob: Knob, words: List[str], text: str, current: Any) -> Tuple[bool, Any, str]:
    cur = list(current or [])
    first = words[0]
    body = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else ""
    if first in _OFF_WORDS or first in ("clear", "پاک"):
        return True, [], ""
    if first in _DEFAULT_WORDS:
        return True, UNSET, ""
    if first in _ADD_WORDS:
        new = _split_phrases(body)
        if not new:
            return False, None, "بعد از add یک کلمه یا عبارت بنویس."
        for p in new:
            if not any(p.lower() == c.lower() for c in cur):
                cur.append(p)
        if len(cur) > 30:
            return False, None, "حداکثر ۳۰ کلمه/عبارت."
        return True, cur, ""
    if first in _RM_WORDS:
        gone = {p.lower() for p in _split_phrases(body)}
        left = [c for c in cur if c.lower() not in gone]
        if len(left) == len(cur):
            return False, None, "این کلمه در فهرست نبود."
        return True, left, ""
    items = _split_phrases(text)
    if not items:
        return False, None, "یک کلمه یا عبارت بنویس."
    if len(items) > 30:
        return False, None, "حداکثر ۳۰ کلمه/عبارت."
    return True, items, ""


# -------------------------------------------------------------------------------- showing values
def show(knob: Knob, value: Any) -> str:
    """A value in words (what /set prints)."""
    k = knob.kind
    if k == "list":
        return "، ".join(value) if value else "خاموش"
    if value is None or value == "":
        return "خاموش"
    if k == "bool":
        return "روشن" if value else "خاموش"
    if k == "dur":
        return fmt_duration(value) if value else "خاموش"
    if k == "int":
        if not value and knob.name != "prio":
            return "خاموش"
        return f"{value} {knob.unit}".strip()
    if k == "choice":
        return {"off": "خاموش", "any": "همه"}.get(value, str(value))
    return str(value)


def lines(scope: str, *levels: Optional[dict], defaults: Optional[Dict[str, Any]] = None) -> List[str]:
    """One line per setting that exists at this scope: «label: value» (and where it comes from).

    `defaults`: for a setting whose default does not come from the table (the sending mode is the global
    /mode): name -> value, or name -> (value, "where it comes from")."""
    out = []
    first = levels[0] if levels else None
    for k in for_scope(scope):
        if k.kind == "list":
            mine = get(first, k.name)
            out.append(f"• {k.label} [{k.words[0]}]: {show(k, mine)}")
            continue
        mine = has(first, k.name)
        val = effective(k.name, *levels)
        above = any(has(lv, k.name) for lv in levels[1:])
        mark = "" if mine else " (پیش‌فرض)" if not above else " (از سطح بالاتر)"
        if not mine and not above and defaults and k.name in defaults:
            d = defaults[k.name]
            val, note = d if isinstance(d, tuple) else (d, "")
            mark = f" ({note})" if note else mark
        out.append(f"• {k.label} [{k.words[0]}]: {show(k, val)}{mark}")
    return out
