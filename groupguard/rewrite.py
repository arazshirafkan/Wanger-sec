"""Edit a channel post before it is copied: replace words and drop lines while
the formatting (bold, links, ...) stays on the right words.

Telegram counts positions in UTF-16 units, so an emoji takes two places. The
text is converted to that form first. No Telethon in here: the formatting
"entities" are any objects with `offset` and `length` (and maybe `url`).
"""
from __future__ import annotations

import copy
import re
from typing import List, Sequence, Tuple


def to_utf16(text: str) -> str:
    """Characters outside the BMP become two surrogate characters, so that
    string positions equal Telegram's positions."""
    out = []
    for ch in text:
        cp = ord(ch)
        if cp >= 0x10000:
            cp -= 0x10000
            out.append(chr(0xD800 + (cp >> 10)))
            out.append(chr(0xDC00 + (cp & 0x3FF)))
        else:
            out.append(ch)
    return "".join(out)


def from_utf16(text: str) -> str:
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le")


def _splice(s: str, spans: list, start: int, end: int, repl: str) -> Tuple[str, list]:
    """Replace s[start:end] by `repl`; move every formatting span with it."""
    delta = len(repl) - (end - start)
    new_s = s[:start] + repl + s[end:]
    out = []
    for st, en, obj in spans:
        if st <= start:
            ns = st
        elif st >= end:
            ns = st + delta
        else:                      # starts inside the replaced part
            ns = start + len(repl)
        if en <= start:
            ne = en
        elif en >= end:
            ne = en + delta
        else:                      # ends inside the replaced part
            ne = start
        out.append([ns, ne, obj])
    return new_s, out


def _replace_plain(text: str, replacements: Sequence[Tuple[str, str]]) -> str:
    for find, to in replacements:
        if find:
            text = re.sub(re.escape(find), lambda _m, t=to: t, text, flags=re.IGNORECASE)
    return text


def rewrite(
    text: str,
    entities: Sequence,
    replacements: Sequence[Tuple[str, str]] = (),
    strips: Sequence[str] = (),
) -> Tuple[str, list, bool]:
    """Apply the rules. Returns (new_text, new_entities, changed).

    * `strips`: every line that contains one of these texts is removed.
    * `replacements`: (find, to) pairs, case-insensitive, applied in order.
    Entities are copied, never modified in place.
    """
    entities = list(entities or [])
    if not text or not (replacements or strips):
        return text, entities, False

    s = to_utf16(text)
    spans = [[int(e.offset), int(e.offset) + int(e.length), copy.copy(e)] for e in entities]
    changed = False

    for tok in strips:
        tok = (tok or "").strip()
        if not tok:
            continue
        pat = re.compile(re.escape(to_utf16(tok)), re.IGNORECASE)
        while True:
            m = pat.search(s)
            if not m:
                break
            line_start = s.rfind("\n", 0, m.start()) + 1
            nl = s.find("\n", m.end())
            if nl == -1:       # last line: take the line break before it too
                start, end = (line_start - 1 if line_start > 0 else 0), len(s)
            else:
                start, end = line_start, nl + 1
            s, spans = _splice(s, spans, start, end, "")
            changed = True

    for find, to in replacements:
        if not find:
            continue
        pat = re.compile(re.escape(to_utf16(find)), re.IGNORECASE)
        repl = to_utf16(to or "")
        for m in reversed(list(pat.finditer(s))):
            s, spans = _splice(s, spans, m.start(), m.end(), repl)
            changed = True

    if changed:
        tail = len(s.rstrip())
        if tail < len(s):
            s, spans = _splice(s, spans, tail, len(s), "")

    out: List = []
    for st, en, obj in spans:
        en = min(en, len(s))
        if st < 0 or en <= st:
            continue
        obj.offset, obj.length = st, en - st
        url = getattr(obj, "url", None)
        if isinstance(url, str) and url:
            new_url = _replace_plain(url, replacements)
            if new_url != url:
                obj.url = new_url
                changed = True
        out.append(obj)

    if not changed:
        return text, entities, False
    return from_utf16(s), out, True
