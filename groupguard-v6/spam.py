"""Smarter spam detectors. Plain text logic, no Telethon in here."""
from __future__ import annotations

from typing import FrozenSet, Iterable, List, Optional, Sequence, Tuple

from rules import MENTION_RE, URL_RE, detect_ad
from textnorm import deobfuscate, match_form

# ----------------------------------------------------------------- emoji count
_EMOJI_RANGES = (
    (0x1F000, 0x1F2FF),   # mahjong, cards, enclosed symbols
    (0x1F300, 0x1FAFF),   # pictographs, emoticons, transport, supplemental
    (0x2600, 0x27BF),     # misc symbols, dingbats
    (0x2B00, 0x2BFF),     # arrows & stars
    (0x2300, 0x23FF),     # misc technical (watch, hourglass ...)
)
_SKIN_TONES = range(0x1F3FB, 0x1F400)
_REGIONAL = range(0x1F1E6, 0x1F200)


def count_emoji(text: str) -> int:
    n = flags = 0
    for ch in text or "":
        cp = ord(ch)
        if cp in _REGIONAL:
            flags += 1                     # two letters make one flag
        elif cp in _SKIN_TONES:
            continue                       # a modifier, not another emoji
        elif any(lo <= cp <= hi for lo, hi in _EMOJI_RANGES):
            n += 1
    return n + (flags + 1) // 2


# ------------------------------------------------------------ spaced-out text
def longest_spaced_run(text: str) -> int:
    """Longest run of one-character words ("ل ی ن ک", "0 9 1 2 3 ...")."""
    run = best = 0
    for tok in (text or "").split():
        if len(tok) == 1 and tok.isalnum():
            run += 1
            best = max(best, run)
        else:
            run = 0
    return best


# --------------------------------------------------------------- signal check
def signals_reason(
    text: str,
    entity_names: Iterable[str] = (),
    *,
    max_emoji: int = 15,
    max_mentions: int = 3,
    max_links: int = 2,
    spaced_run: int = 5,
) -> Optional[str]:
    """'emoji' | 'mentions' | 'links' | 'spaced' | None. A limit of 0 switches
    that check off."""
    text = text or ""
    names = list(entity_names)
    if max_emoji and count_emoji(text) > max_emoji:
        return "emoji"
    plain = deobfuscate(text)
    if max_mentions:
        mentions = max(
            len(MENTION_RE.findall(plain)),
            names.count("MessageEntityMention") + names.count("MessageEntityMentionName"),
        )
        if mentions > max_mentions:
            return "mentions"
    if max_links:
        links = max(
            len(URL_RE.findall(plain)),
            names.count("MessageEntityUrl") + names.count("MessageEntityTextUrl"),
        )
        if links > max_links:
            return "links"
    if spaced_run and longest_spaced_run(text) >= spaced_run:
        return "spaced"
    return None


# ------------------------------------------------------------ banned alphabets
SCRIPT_RANGES = {
    "cyrillic": ((0x0400, 0x052F), (0x1C80, 0x1C8F), (0x2DE0, 0x2DFF), (0xA640, 0xA69F)),
    "cjk": ((0x2E80, 0x2FDF), (0x3040, 0x30FF), (0x31F0, 0x31FF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF),
            (0xF900, 0xFAFF), (0x1100, 0x11FF), (0x3130, 0x318F), (0xAC00, 0xD7AF), (0x20000, 0x2FA1F)),
    "thai": ((0x0E00, 0x0E7F),),
    "devanagari": ((0x0900, 0x097F),),
    "hebrew": ((0x0590, 0x05FF),),
    "greek": ((0x0370, 0x03FF), (0x1F00, 0x1FFF)),
}
SCRIPT_NAMES = frozenset(SCRIPT_RANGES)


def script_letters(text: str, scripts: Iterable[str]) -> int:
    """How many letters of `text` belong to the given alphabets."""
    ranges: List[Tuple[int, int]] = []
    for s in scripts:
        ranges.extend(SCRIPT_RANGES.get(s, ()))
    if not ranges:
        return 0
    n = 0
    for ch in text or "":
        if ch.isalpha():
            cp = ord(ch)
            if any(lo <= cp <= hi for lo, hi in ranges):
                n += 1
    return n


# ----------------------------------------------------------- similar to a spam
MIN_MATCH_LEN = 20          # shorter texts are never compared (too many false alarms)


def shingles(form: str, n: int = 3) -> FrozenSet[str]:
    if len(form) < n:
        return frozenset()
    return frozenset(form[i:i + n] for i in range(len(form) - n + 1))


class SampleSet:
    """Spam texts an admin has marked. `best(text)` says how much a new
    message looks like the most similar of them (0.0 .. 1.0)."""

    def __init__(self, samples: Iterable[str] = ()):
        self._items: List[Tuple[str, FrozenSet[str]]] = []
        for s in samples:
            self.add(s)

    def __len__(self) -> int:
        return len(self._items)

    def add(self, text: str) -> bool:
        form = match_form(text)
        if len(form) < MIN_MATCH_LEN:
            return False
        self._items.append((form, shingles(form)))
        return True

    def best(self, text: str) -> float:
        form = match_form(text)
        if len(form) < MIN_MATCH_LEN or not self._items:
            return 0.0
        mine = shingles(form)
        top = 0.0
        for _, theirs in self._items:
            inter = len(mine & theirs)
            if inter:
                top = max(top, inter / len(mine | theirs))
        return top


def sample_key(text: str) -> Optional[str]:
    """The text to store for a marked spam (None if it is too short to be useful)."""
    form = match_form(text)
    return form[:400] if len(form) >= MIN_MATCH_LEN else None


# ------------------------------------------------------------------ user names
def name_reason(first: Optional[str], last: Optional[str] = "") -> Optional[str]:
    """'url' | 'mention' when a user's display name carries an ad, else None."""
    full = f"{first or ''} {last or ''}".strip()
    if not full:
        return None
    return detect_ad(full, (), False, frozenset({"url", "mention"}))
