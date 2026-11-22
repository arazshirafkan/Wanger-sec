"""Chat command parsing (English + Persian). No Telethon in here."""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Union

# A command must start with one of these, directly followed by the word.
PREFIXES = ("!", "/")

# canonical name -> accepted spellings (already normalised, see norm())
ALIASES = {
    "help": ("help", "start", "راهنما"),
    "on": ("on", "activate", "فعال", "فعالسازی"),
    "off": ("off", "deactivate", "غیرفعال", "غیرفعالسازی"),
    "status": ("status", "وضعیت"),
    "links": ("links", "link", "لینک"),
    "flood": ("flood", "spam", "فلود", "اسپم"),
    "service": ("service", "سرویس"),
    # owner-only, private chat
    "groups": ("groups",),
    "addadmin": ("addadmin",),
    "rmadmin": ("rmadmin",),
    "admins": ("admins",),
    "addsrc": ("addsrc",),
    "rmsrc": ("rmsrc",),
    "srcs": ("srcs",),
    "adddst": ("adddst",),
    "rmdst": ("rmdst",),
    "dsts": ("dsts",),
    "addbot": ("addbot",),
    "rmbot": ("rmbot",),
    "bots": ("bots",),
}

# commands that make sense inside a group
GROUP_COMMANDS = frozenset({"help", "on", "off", "status", "links", "flood", "service"})
# group commands that are meaningless in private chat
GROUP_ONLY = frozenset({"on", "off", "links", "flood", "service"})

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


def parse(text: Optional[str]) -> Optional[Command]:
    """Return a Command if `text` starts with a known command, else None."""
    if not text:
        return None
    t = text.strip()
    if len(t) < 2 or t[0] not in PREFIXES or t[1].isspace():
        return None
    parts = t[1:].split()
    word = norm(parts[0].split("@", 1)[0])
    name = _LOOKUP.get(word)
    if name is None:
        # "غیر فعال" written with a space instead of the half-space
        if word == "غیر" and len(parts) > 1 and _LOOKUP.get(norm(parts[1])) == "on":
            return Command("off", [norm(p) for p in parts[2:]], parts[2:])
        return None
    raw = parts[1:]
    return Command(name, [norm(p) for p in raw], raw)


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
    """'30' -> 30, 'دائم'/'perm' -> 'perm', anything else -> None."""
    if token is None:
        return None
    token = norm(token)
    if token in _PERMANENT:
        return "perm"
    if token.isdigit() and len(token) <= 6:
        return int(token)
    return None
