"""Chat command parsing (English + Persian). No Telethon in here."""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple, Union

# A command must start with one of these, directly followed by the word.
PREFIXES = ("!", "/")

# canonical name -> accepted spellings (already normalised, see norm():
# no half-spaces, Arabic letters mapped to the Persian ones)
ALIASES = {
    "help": ("help", "start", "راهنما"),
    "on": ("on", "activate", "فعال", "فعالسازی"),
    "off": ("off", "deactivate", "غیرفعال", "غیرفعالسازی"),
    "status": ("status", "وضعیت"),
    # on/off switches of a group
    "links": ("links", "link", "لینک"),
    "flood": ("flood", "spam", "فلود", "اسپم"),
    "service": ("service", "سرویس"),
    "signals": ("signals", "نشانه", "نشانهها"),
    "similar": ("similar", "شبیه", "شباهت"),
    "names": ("names", "اسم", "اسمها", "نام"),
    "alphabet": ("alphabet", "script", "الفبا"),
    "antichannel": ("antichannel", "ضدکانال"),
    "kickbots": ("kickbots", "antibot", "ضدربات"),
    "joinreq": ("joinreq", "درخواست", "درخواستها"),
    "cas": ("cas", "اسپمرها"),
    "dry": ("dry", "dryrun", "آزمایشی", "ازمایشی"),
    # actions inside a group
    "report": ("report", "reports", "گزارش", "گزارشها"),
    "antispam": ("antispam", "ضداسپم"),
    "lock": ("lock", "قفل"),
    "unlock": ("unlock", "باز"),
    "slow": ("slow", "slowmode", "آهسته", "اهسته"),
    "trust": ("trust", "اعتماد"),
    "trusted": ("trusted", "اعتمادها"),
    "markspam": ("markspam", "اسپمه"),
    "gban": ("gban", "بنهمه"),
    "ungban": ("ungban", "رفعبنهمه"),
    "welcome": ("welcome", "خوشامد", "خوشآمد"),
    "rules": ("rules", "قوانین"),
    "note": ("note", "یادداشت"),
    "delnote": ("delnote", "حذفیادداشت"),
    "notes": ("notes", "یادداشتها"),
    # bot admins: only the owner may appoint them (typed in private chat or in a group)
    "addadmin": ("addadmin", "ادمین", "افزودنادمین"),
    "rmadmin": ("rmadmin", "حذفادمین"),
    "admins": ("admins", "ادمینها"),
    # anybody who was given a code may use it once to become a bot admin
    "claim": ("claim", "پذیرش", "قبول"),
    # owner-only, private chat
    "groups": ("groups", "گروهها"),
    "addsrc": ("addsrc", "مبدا"),
    "rmsrc": ("rmsrc", "حذفمبدا"),
    "srcs": ("srcs", "مبداها"),
    "adddst": ("adddst", "مقصد"),
    "rmdst": ("rmdst", "حذفمقصد"),
    "dsts": ("dsts", "مقصدها"),
    "setcat": ("setcat", "دسته"),
    "routes": ("routes", "مسیرها", "دستهها"),
    "addbot": ("addbot",),
    "rmbot": ("rmbot",),
    "bots": ("bots",),
    "botdst": ("botdst",),
    "botcap": ("botcap",),
    # robots with an admin panel: press their buttons instead of publishing their messages
    "botmode": ("botmode", "حالتربات"),
    "botbtn": ("botbtn", "دکمهربات", "دکمهها", "دکمه"),
    "botpress": ("botpress", "زدندکمه"),
    "pause": ("pause", "توقف"),
    "resume": ("resume", "ادامه"),
    "dedup": ("dedup",),
    "mode": ("mode",),
    "addrep": ("addrep",),
    "rmrep": ("rmrep",),
    "reps": ("reps",),
    "addstrip": ("addstrip",),
    "rmstrip": ("rmstrip",),
    "strips": ("strips",),
    "gbans": ("gbans",),
    "castest": ("castest",),
    # weekly timer posts (owner only, private chat)
    "addsched": ("addsched", "تایمر", "تایمرجدید", "افزودنتایمر"),
    "scheds": ("scheds", "تایمرها"),
    "rmsched": ("rmsched", "حذفتایمر"),
    "editsched": ("editsched", "ویرایشتایمر"),
    "tz": ("tz", "timezone", "منطقهزمانی", "ساعتمحلی"),
    "weekstart": ("weekstart", "اولهفته"),
    # does the account really have the right to post in the destination / timer channels?
    "checkdst": ("checkdst", "checkchan", "بررسیمقصد", "بررسیکانالها", "بررسی"),
}

# the on/off switches of a group (the command name is also the feature name)
SWITCH_COMMANDS = (
    "links", "flood", "service", "signals", "similar", "names", "alphabet",
    "antichannel", "kickbots", "joinreq", "cas", "dry",
)

# commands that make sense inside a group
GROUP_COMMANDS = frozenset(
    {"help", "on", "off", "status", "report", "antispam", "lock", "unlock", "slow",
     "trust", "trusted", "markspam", "gban", "ungban", "welcome", "rules", "note",
     "delnote", "notes", "addadmin", "rmadmin", "admins"} | set(SWITCH_COMMANDS)
)
# group commands that only the bot's owner may use (a bot admin or the group's creator may not)
OWNER_ONLY_GROUP = frozenset({"addadmin", "rmadmin", "admins"})
# commands that anybody may type (they carry their own proof, e.g. a one-time code)
ANYONE_COMMANDS = frozenset({"claim"})
# group commands that are meaningless in private chat
GROUP_ONLY = frozenset(
    {"on", "off", "report", "antispam", "lock", "unlock", "slow", "trust", "trusted",
     "markspam", "welcome", "rules", "note", "delnote", "notes"} | set(SWITCH_COMMANDS)
)
# commands any member of a group may type (the rest need a manager)
PUBLIC_COMMANDS = frozenset({"rules", "report"})

_LOOKUP = {}
for _name, _words in ALIASES.items():
    for _w in _words:
        _LOOKUP[_w] = _name

_SWITCH_ON = frozenset({"on", "1", "yes", "true", "روشن", "فعال", "بله"})
_SWITCH_OFF = frozenset({"off", "0", "no", "false", "خاموش", "غیرفعال", "نه"})
_PERMANENT = frozenset({
    "perm", "permanent", "forever", "always", "unlimited",
    "دائم", "دایم", "همیشه", "همیشگی", "نامحدود",
})
# words that mean "take it away" in commands such as !اعتماد لغو
REMOVE_WORDS = frozenset({
    "remove", "delete", "del", "cancel", "off", "clear", "لغو", "حذف", "پاک", "خاموش",
})

# Invisible/format characters and diacritics are dropped; Arabic letter
# variants and Persian/Arabic digits are mapped to the usual ones.
_TABLE = {ord(c): None for c in "‌‍‎‏ـًٌٍَُِّْ"}
_TABLE.update({ord(a): b for a, b in {
    "ي": "ی", "ى": "ی", "ك": "ک", "ۀ": "ه", "ة": "ه", "أ": "ا", "إ": "ا",
}.items()})
_TABLE.update({ord(d): str(i) for i, d in enumerate("۰۱۲۳۴۵۶۷۸۹")})
_TABLE.update({ord(d): str(i) for i, d in enumerate("٠١٢٣٤٥٦٧٨٩")})


def norm(text: str) -> str:
    """Lower-case, strip invisible characters, ASCII digits."""
    return text.translate(_TABLE).strip().lower()


@dataclass
class Command:
    name: str          # canonical name, e.g. "on"
    args: List[str]    # normalised tokens
    raw: List[str]     # the same tokens, untouched (usernames, links)
    rest: str = ""     # everything after the command word, as typed (line breaks kept)


def parse(text: Optional[str]) -> Optional[Command]:
    """Return a Command if `text` starts with a known command, else None."""
    if not text:
        return None
    t = text.strip()
    if len(t) < 2 or t[0] not in PREFIXES or t[1].isspace():
        return None
    body = t[1:]
    parts = body.split()
    word = norm(parts[0].split("@", 1)[0])
    name = _LOOKUP.get(word)
    rest = body[len(parts[0]):].lstrip()
    if name is None:
        # "غیر فعال" written with a space instead of the half-space
        if word == "غیر" and len(parts) > 1 and _LOOKUP.get(norm(parts[1])) == "on":
            rest = rest[len(parts[1]):].lstrip()
            return Command("off", [norm(p) for p in parts[2:]], parts[2:], rest)
        return None
    raw = parts[1:]
    return Command(name, [norm(p) for p in raw], raw, rest)


def split_first(rest: str) -> Tuple[str, str]:
    """'قیمت  متن\\nخط دوم' -> ('قیمت', 'متن\\nخط دوم'): first word and the rest."""
    rest = rest.strip()
    if not rest:
        return "", ""
    parts = rest.split(None, 1)
    return parts[0], (parts[1].strip() if len(parts) > 1 else "")


def parse_switch(token: Optional[str]) -> Optional[bool]:
    """'on'/'روشن' -> True, 'off'/'خاموش' -> False, anything else -> None."""
    if token is None:
        return None
    token = norm(token)
    if token in _SWITCH_ON:
        return True
    if token in _SWITCH_OFF:
        return False
    return None


def parse_days(token: Optional[str]) -> Union[int, str, None]:
    """'30' -> 30, 'دائم'/'perm' -> 'perm', anything else -> None.
    (Also used for hours and minutes: any whole number up to 6 digits.)"""
    if token is None:
        return None
    token = norm(token)
    if token in _PERMANENT:
        return "perm"
    if token.isdigit() and len(token) <= 6:
        return int(token)
    return None
