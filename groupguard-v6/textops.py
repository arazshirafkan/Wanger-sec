"""Text tools for copied posts: cleaning links and @names, a footer, the link to the source, URL buttons as
text, a headline for digests, the digest itself, and cutting a text to Telegram's limits.

No Telethon in here: the formatting "entities" are any objects with `offset` and `length` (and maybe `url`);
their kind is recognised by the class name. Telegram counts positions in UTF-16 units (see rewrite.py)."""
from __future__ import annotations

import copy
import re
from typing import Iterable, List, Optional, Sequence, Tuple

from rewrite import _splice, from_utf16, to_utf16
from rules import MENTION_RE, URL_RE

CAPTION_LIMIT = 1024            # a picture / file caption
MESSAGE_LIMIT = 4096            # a text message
MAX_BUTTON_LINES = 8
CLEAN_MODES = ("off", "mentions", "links", "all")

_URL_ENTITIES = frozenset({"MessageEntityUrl"})
_MENTION_ENTITIES = frozenset({"MessageEntityMention"})
# a link that hides behind words / a mention by id: the words stay, the link goes
_UNLINK_ENTITIES = frozenset({"MessageEntityTextUrl", "MessageEntityMentionName"})


def _units(text: str) -> int:
    return len(to_utf16(text or ""))


def _build(s: str, spans: list) -> Tuple[str, list]:
    out: List = []
    for st, en, obj in spans:
        en = min(en, len(s))
        if st < 0 or en <= st:
            continue
        obj.offset, obj.length = st, en - st
        out.append(obj)
    return from_utf16(s), out


# ------------------------------------------------------------------------------ cleaning
def clean_text(text: str, entities: Sequence = (), what: str = "all") -> Tuple[str, list, bool]:
    """Remove @names and/or links from a post. `what`: "mentions" | "links" | "all" ("off" changes nothing).
    A word that only hides a link ("click here") stays as a plain word. -> (text, entities, changed)."""
    entities = list(entities or [])
    if what not in ("mentions", "links", "all") or not text:
        return text, entities, False
    drop_links = what in ("links", "all")
    drop_names = what in ("mentions", "all")
    s = to_utf16(text)
    spans = [[int(e.offset), int(e.offset) + int(e.length), copy.copy(e)] for e in entities]
    cuts: List[Tuple[int, int]] = []
    keep: List = []
    changed = False
    for st, en, obj in spans:
        name = type(obj).__name__
        if drop_links and name in _URL_ENTITIES or drop_names and name in _MENTION_ENTITIES:
            cuts.append((st, en))
            continue
        if name in _UNLINK_ENTITIES and (drop_links if name == "MessageEntityTextUrl" else drop_names):
            changed = True                         # the words stay, the link behind them goes
            continue
        keep.append([st, en, obj])
    spans = keep
    if drop_links:
        cuts += [(m.start(), m.end()) for m in URL_RE.finditer(s)]
    if drop_names:
        cuts += [(m.start(), m.end()) for m in MENTION_RE.finditer(s)]
    merged: List[List[int]] = []
    for a, b in sorted(cuts):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    for a, b in reversed(merged):
        s, spans = _splice(s, spans, a, b, "")
        changed = True
    if not changed:
        return text, entities, False
    for m in reversed(list(re.finditer(r"[ \t]{2,}", s))):         # "word  word" left by a removed link
        s, spans = _splice(s, spans, m.start(), m.end(), " ")
    for m in reversed(list(re.finditer(r"[ \t]+(?=\n)|\n{3,}", s))):
        s, spans = _splice(s, spans, m.start(), m.end(), "\n\n" if s[m.start()] == "\n" else "")
    tail = len(s.rstrip())
    if tail < len(s):
        s, spans = _splice(s, spans, tail, len(s), "")
    head = len(s) - len(s.lstrip())
    if head:
        s, spans = _splice(s, spans, 0, head, "")
    new_text, ents = _build(s, spans)
    return new_text, ents, True


# ------------------------------------------------------------------------------ adding lines
MIN_BODY = 40                   # a text is never cut shorter than this to make room for a footer


def append_lines(text: str, entities: Sequence, lines: Iterable[str], limit: Optional[int] = None) -> Tuple[str, list]:
    """Put lines (a footer, the link to the source ...) under the text. The formatting of the text is kept.
    With `limit` (Telegram's limit of the message / caption) it is the TEXT that is cut when both do not fit
    together - the footer stays whole (unless the lines alone are longer than the limit)."""
    lines = [ln for ln in lines if ln and ln.strip()]
    entities = list(entities or [])
    if not lines:
        return text, entities
    extra = "\n".join(lines)
    if not (text or "").strip():
        return extra, []
    if limit is not None:
        room = limit - _units(extra) - 2
        if room >= MIN_BODY:
            text, entities = fit(text, entities, room)
    return text.rstrip() + "\n\n" + extra, entities


def fit(text: str, entities: Sequence, limit: int) -> Tuple[str, list]:
    """Cut a text to `limit` UTF-16 units (at the end of a word, with «…»); the formatting that is cut off goes
    with it."""
    entities = list(entities or [])
    s = to_utf16(text or "")
    if len(s) <= limit:
        return text, entities
    cut = max(1, limit - 1)
    if 0xD800 <= ord(s[cut - 1]) <= 0xDBFF:               # do not cut an emoji in half
        cut -= 1
    window = s[max(0, cut - max(20, cut // 4)):cut]
    ws = max(window.rfind(" "), window.rfind("\n"))
    if ws > 0:
        cut = max(0, cut - len(window) + ws)
    body = s[:cut].rstrip()
    spans = [[int(e.offset), min(int(e.offset) + int(e.length), len(body)), copy.copy(e)] for e in entities]
    new_text, ents = _build(body + "…", spans)
    return new_text, ents


def signature(text: str, entities: Sequence = ()) -> tuple:
    """A comparable form of a text with its formatting (to see whether an edit changed anything)."""
    return (text or "", tuple((type(e).__name__, int(getattr(e, "offset", 0)), int(getattr(e, "length", 0)),
                               getattr(e, "url", None)) for e in (entities or ())))


# ------------------------------------------------------------------------------ small lines
def buttons_lines(reply_markup) -> List[str]:
    """The URL buttons of a post as lines of text («🔗 title: address»); other buttons are ignored."""
    out: List[str] = []
    for row in getattr(reply_markup, "rows", None) or ():
        for b in getattr(row, "buttons", None) or ():
            url = getattr(b, "url", None)
            title = getattr(b, "text", None)
            if isinstance(url, str) and url and isinstance(title, str):
                line = f"🔗 {title.strip()}: {url}" if title.strip() else f"🔗 {url}"
                if line not in out:
                    out.append(line)
    return out[:MAX_BUTTON_LINES]


def source_line(info: dict, msg_id: Optional[int] = None) -> str:
    """«🔗 منبع: ...» for a channel: a link when it is public, its name otherwise."""
    user = (info or {}).get("username")
    if user:
        return f"🔗 منبع: https://t.me/{user}" + (f"/{msg_id}" if msg_id else "")
    title = ((info or {}).get("title") or "").strip()
    return f"🔗 منبع: {title}" if title else ""


def post_link(info: dict, msg_id: Optional[int]) -> Optional[str]:
    user = (info or {}).get("username")
    if user and msg_id:
        return f"https://t.me/{user}/{msg_id}"
    return None


# ------------------------------------------------------------------------------ digest
def headline(text: str, limit: int = 100) -> str:
    """The first meaningful line of a post, without links and @names, cut to `limit` characters."""
    for line in (text or "").splitlines():
        t = MENTION_RE.sub(" ", URL_RE.sub(" ", line))
        t = " ".join(t.split()).strip(" -–—:|•·")
        if len(t) >= 2:
            if len(t) > limit:
                t = t[:limit - 1].rstrip() + "…"
            return t
    return ""


def make_digest(items: Sequence[dict], title: str, limit: int = 3800) -> Tuple[str, int]:
    """A list of headlines as one message. `items`: dicts with "h" (headline), "link" (or None) and "src" (the
    name of the channel). -> (text, how many items fit)."""
    head = f"📰 {title} — {len(items)} مورد" if title else f"📰 {len(items)} مورد"
    lines = [head, ""]
    used = 0
    size = len(head) + 2
    for i, it in enumerate(items, 1):
        h = it.get("h") or "(بدون متن)"
        block = f"{i}. {h}"
        if it.get("src"):
            block += f" — {it['src']}"
        if it.get("link"):
            block += f"\n{it['link']}"
        if size + len(block) + 1 > limit - 40:
            break
        lines.append(block)
        size += len(block) + 1
        used += 1
    if used < len(items):
        lines.append(f"… و {len(items) - used} مورد دیگر")
    return "\n".join(lines).rstrip(), used
