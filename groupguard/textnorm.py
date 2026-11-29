"""Text clean-up used by the spam detectors. Plain Python, no Telethon in here.

Spammers hide links and words from simple filters: they put invisible
characters inside a link, write "t . me / abc", use full-width letters, or say
"example dot com". Everything here turns such text back into its plain form,
only for *looking at it*: the message itself is never changed.
"""
from __future__ import annotations

import re
import unicodedata

# Top-level domains that make "word.tld" look like a link.
TLDS = (
    "com|net|org|info|biz|io|ir|xyz|top|club|site|online|shop|store|link|live|app|"
    "dev|tv|cc|ru|vip|fun|icu|cloud|tech|page|click|space|website|mobi|win|bet"
)
_TLD = r"(?:" + TLDS + r")"

# Not "format" characters in Unicode terms, but invisible all the same.
_EXTRA_INVISIBLE = frozenset({0x115F, 0x1160, 0x3164, 0xFFA0, 0x2800, 0x180E})
_DROP_CATEGORIES = frozenset({"Cf", "Mn", "Me"})  # format chars, combining marks


def strip_invisible(text: str) -> str:
    """Remove zero-width / bidi / combining characters and variation selectors."""
    out = []
    for ch in text:
        cp = ord(ch)
        if cp in _EXTRA_INVISIBLE or 0xFE00 <= cp <= 0xFE0F:
            continue
        if unicodedata.category(ch) in _DROP_CATEGORIES:
            continue
        out.append(ch)
    return "".join(out)


def clean(text: str) -> str:
    """Compatibility-normalise (full-width -> ASCII ...), drop invisible
    characters, lower-case."""
    return strip_invisible(unicodedata.normalize("NFKC", text or "")).lower()


# "example[.]com", "example(dot)com", "example{.}com"
_BRACKET_DOT = re.compile(r"[\[\(\{]\s*(?:\.|dot|نقطه|دات)\s*[\]\)\}]", re.IGNORECASE)
# "h t t p s : / /"
_SPACED_SCHEME = re.compile(r"\bh\s*t\s*t\s*p\s*(s?)\s*:\s*/\s*/\s*")
# "t . me / abc", "telegram .me/ abc"
_TME_SPACED = re.compile(r"\b(t|telegram)\s*[.·•∙]\s*(me|dog)\s*/\s*", re.IGNORECASE)
# "t dot me / abc", "تی دات می / abc"
_TME_WORDS = re.compile(r"\b(?:t|تی)\s+(?:dot|دات)\s+(?:me|می)\b(\s*/\s*)?", re.IGNORECASE)
# "example . com"  (spaces on BOTH sides of the dot: ordinary sentences such as
# "I read it. Live music" do not have a space before the dot)
_SPACED_DOT = re.compile(r"\b([a-z0-9][a-z0-9-]{1,})\s+[.·•∙]\s+(" + _TLD + r")\b", re.IGNORECASE)
# "example dot com"
_WORD_DOT = re.compile(r"\b([a-z0-9][a-z0-9-]{2,})\s+(?:dot|دات)\s+(" + _TLD + r")\b", re.IGNORECASE)


def deobfuscate(text: str) -> str:
    """The plain form of a text that may hide a link or @username."""
    t = clean(text)
    if not t:
        return t
    t = _BRACKET_DOT.sub(".", t)
    t = _SPACED_SCHEME.sub(lambda m: "http" + m.group(1) + "://", t)
    t = _TME_SPACED.sub(lambda m: m.group(1) + "." + m.group(2) + "/", t)
    t = _TME_WORDS.sub(lambda m: "t.me/" if m.group(1) else "t.me", t)
    t = _SPACED_DOT.sub(lambda m: m.group(1) + "." + m.group(2), t)
    t = _WORD_DOT.sub(lambda m: m.group(1) + "." + m.group(2), t)
    return t


_NOT_LETTERS = re.compile(r"[\W\d_]+")


def match_form(text: str) -> str:
    """Letters only, one space between words: the form used to compare texts
    (so a spam that only changes a phone number or an emoji still matches)."""
    return " ".join(_NOT_LETTERS.sub(" ", clean(text)).split())
