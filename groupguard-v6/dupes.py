"""Is this post a repeat of something the destination channel already has?  No Telethon in here.

When several source channels feed one destination, the same news arrives more than once: forwarded from
one channel to the other, re-typed with another signature line, or posted with a picture that was uploaded
again. A plain "same text, same file" test misses most of that. This file decides, from a post and from what
the destination holds, whether the post is a repeat:

  same      exactly the same text and the same picture/file (the old rule)
  file      every picture/file of the post is already there (the same file id, or the same file uploaded again:
            the same size and name, the same song title and length, the same tiny preview picture)
  text      the same words: signature lines, links, @mentions, #hashtags, emoji, punctuation and
            spacing are ignored.  A text with 8 words or more is enough even if the picture is another one;
            a shorter text counts only when both posts have no picture
  similar   (almost) the same long text: a word or two changed, a line added or removed - but only if the
            NUMBERS in it are the same (a price list with other prices is another post). Within 15 minutes
            a looser percent is enough: the same news re-typed by another channel is rarely word for word
  origin    the same ORIGINAL post: two channels forwarded the same post of a third channel

Two things keep it from throwing away real posts: a file that comes back with a clearly DIFFERENT long
caption is a new post, and nothing is compared for posts without any text or file (polls, locations...).

The memory (`Memory`) is a plain dictionary `(destination, key) -> time` plus, per destination, the list of the
latest posts for the "similar" test. Times are given by the caller, so the tests do not need to wait.
"""
from __future__ import annotations

import hashlib
import itertools
import re
import unicodedata
from collections import deque
from typing import Dict, FrozenSet, Iterable, List, NamedTuple, Optional, Sequence, Tuple

import btnmatch
from commands import norm

LONG_WORDS = 8                  # a text with at least this many words is "long": it can be compared roughly
SHINGLE = 3                     # words in one piece when texts are compared roughly
DIFFERENT_CAPTIONS = 0.5        # long captions less alike than this are different stories (even on the same file)
MAX_KEYS = 60000                # entries kept in memory; above this the oldest ones are dropped
RECORDS_PER_DESTINATION = 3000  # latest posts of a destination kept for the "similar" test
RECENT_SECONDS = 15 * 60        # a post this young is compared more loosely (news is re-typed within minutes)
RECENT_DROP = 0.15              # ... by this much below the owner's «similar» percent
RECENT_FLOOR = 0.65             # ... but never below this

_URL_RE = re.compile(r"(?:https?://|www\.|t\.me/|telegram\.me/)\S+", re.I)
_MENTION_RE = re.compile(r"@\w+")
_HASHTAG_RE = re.compile(r"#[\w]+")
# attributes of a document that make it "ordinary chat content": the same sticker twice is normal
_EPHEMERAL_ATTRS = frozenset({"DocumentAttributeSticker", "DocumentAttributeAnimated", "DocumentAttributeCustomEmoji"})


def _digest(data) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha1(data).hexdigest()[:16]


# ------------------------------------------------------------------------------- text
def text_words(text: str) -> List[str]:
    """The words of a text in the form in which two texts are compared: lower case, Persian letters,
    ASCII digits - and without links, @mentions, #hashtags, emoji and punctuation (they only separate
    words). Numbers stay: «dollar 50000» and «dollar 51000» are different news."""
    t = unicodedata.normalize("NFKC", text or "")
    t = _HASHTAG_RE.sub(" ", _MENTION_RE.sub(" ", _URL_RE.sub(" ", t)))
    t = norm(t)
    return "".join(ch if ch.isalnum() else " " for ch in t).split()


def text_key(words: Sequence[str]) -> Optional[str]:
    return _digest(" ".join(words)) if words else None


def shingles(words: Sequence[str]) -> Optional[FrozenSet[int]]:
    """Pieces of three words in a row, for long texts only (None for a short text)."""
    if len(words) < LONG_WORDS:
        return None
    n = SHINGLE
    return frozenset(hash(" ".join(words[i:i + n])) for i in range(len(words) - n + 1))


def similarity(a: Optional[FrozenSet[int]], b: Optional[FrozenSet[int]]) -> float:
    """0.0 .. 1.0: how much of the two texts is the same (the share of the pieces they have in common,
    counted over both texts: 2 x common / (pieces of a + pieces of b))."""
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return 2 * inter / (len(a) + len(b)) if inter else 0.0


def numbers(words: Sequence[str]) -> Tuple[str, ...]:
    """The numbers of a text, sorted: two texts with other numbers are never "similar"."""
    return tuple(sorted(w for w in words if w.isdecimal()))


# ----------------------------------------------------------------------------- files
def _attr_name(attr) -> str:
    return type(attr).__name__


def file_keys(obj, kind: str) -> FrozenSet[str]:
    """The keys by which one photo/document is recognised. `kind` is "photo" or "document".

    The id is the strong key. The others catch a file that was uploaded again (its id is new): a document with
    the same size, name and length; a song with the same performer, title and length; a photo with the same
    tiny preview. Stickers, GIFs and voice messages have no keys: repeating them is normal."""
    keys = set()
    ident = getattr(obj, "id", None)
    if ident is not None:
        keys.add(f"{kind}:{ident}")
    if kind == "photo":
        for size in getattr(obj, "sizes", None) or ():
            if _attr_name(size) == "PhotoStrippedSize":
                data = getattr(size, "bytes", None)
                if isinstance(data, (bytes, bytearray)) and data:
                    keys.add("pthumb:" + _digest(bytes(data)))
                break
        return frozenset(keys)
    name = ""
    duration = 0
    perf = title = ""
    for attr in getattr(obj, "attributes", None) or ():
        an = _attr_name(attr)
        if an in _EPHEMERAL_ATTRS:
            return frozenset()
        if an == "DocumentAttributeAudio":
            if getattr(attr, "voice", False):
                return frozenset()
            duration = int(getattr(attr, "duration", 0) or 0)
            perf = " ".join(text_words(getattr(attr, "performer", "") or ""))
            title = " ".join(text_words(getattr(attr, "title", "") or ""))
        elif an == "DocumentAttributeVideo":
            if getattr(attr, "round_message", False):
                return frozenset()
            duration = int(getattr(attr, "duration", 0) or 0)
        elif an == "DocumentAttributeFilename":
            name = " ".join(str(getattr(attr, "file_name", "") or "").lower().split())
    size = getattr(obj, "size", None)
    if isinstance(size, int) and size > 0 and (name or duration):
        keys.add(f"docw:{size}:{getattr(obj, 'mime_type', '') or ''}:{name}:{duration}")
    if title and duration:
        keys.add(f"audio:{perf}|{title}|{duration}")
    return frozenset(keys)


def media_items(msgs: Sequence) -> Tuple[FrozenSet[str], ...]:
    """One set of keys for every photo/file of a post, in order. (A message without a photo or a file adds
    nothing: a link preview, a poll ...)"""
    items: List[FrozenSet[str]] = []
    for m in msgs:
        photo = getattr(m, "photo", None)
        if photo is not None:
            items.append(file_keys(photo, "photo"))
            continue
        doc = getattr(m, "document", None)
        if doc is not None:
            items.append(file_keys(doc, "document"))
    return tuple(items)


def origin_key(msg) -> Optional[str]:
    """The key of the ORIGINAL post a forwarded message came from (a channel and the number of its post)."""
    fwd = getattr(msg, "fwd_from", None)
    if fwd is None:
        return None
    channel = getattr(getattr(fwd, "from_id", None), "channel_id", None)
    post = getattr(fwd, "channel_post", None)
    if channel and post:
        return f"o:{channel}:{post}"
    return None


def origins_of(msgs: Sequence) -> Tuple[str, ...]:
    out: List[str] = []
    for m in msgs:
        k = origin_key(m)
        if k and k not in out:
            out.append(k)
    return tuple(out)


# ----------------------------------------------------------------------------- a post
class Post(NamedTuple):
    tkey: Optional[str]                     # key of the words (None: no words at all)
    words: int                              # how many words
    shingles: Optional[FrozenSet[int]]      # for the rough comparison (long texts only)
    items: Tuple[FrozenSet[str], ...]       # the keys of every picture/file
    nums: Tuple[str, ...] = ()              # the numbers in the text (sorted)
    origins: Tuple[str, ...] = ()           # the original posts it was forwarded from (see origin_key)

    @property
    def empty(self) -> bool:
        """Nothing to compare: no words and no keys (a poll, a location ...)."""
        return self.tkey is None and not any(self.items)

    @property
    def keys(self) -> FrozenSet[str]:
        return frozenset(k for item in self.items for k in item)


def make_post(texts: Iterable[str], msgs: Sequence = ()) -> Post:
    """A post from the texts of its messages (their captions, as they appear in the destination) and the
    messages (for the files)."""
    words = text_words(" ".join(t for t in texts if t))
    return Post(text_key(words), len(words), shingles(words), media_items(msgs), numbers(words), origins_of(msgs))


def group_posts(msgs: Sequence) -> List[list]:
    """Messages in the order they were given -> posts: neighbours with the same album number are one post."""
    out: List[list] = []
    last_group = None
    for m in msgs:
        gid = getattr(m, "grouped_id", None)
        if out and gid is not None and gid == last_group:
            out[-1].append(m)
        else:
            out.append([m])
        last_group = gid
    return out


def skip_hit(texts: Iterable[str], phrases: Sequence[str]) -> Optional[str]:
    """The first of the owner's «do not forward» phrases found in the texts (whole words, in this order,
    next to each other; case, emoji, punctuation and Arabic letter variants do not matter)."""
    joined = " ".join(t for t in texts if t)
    if not joined or not phrases:
        return None
    for phrase in phrases:
        if btnmatch.matches(joined, phrase):
            return phrase
    return None


# --------------------------------------------------------------------------- memory
class Known(NamedTuple):
    """A post a destination already holds (for the rough comparison)."""
    anchor: str                             # its key in `Memory.times`: the time it was posted
    shingles: Optional[FrozenSet[int]]
    keys: FrozenSet[str]
    nums: Tuple[str, ...] = ()


class Memory:
    """What the destinations already hold. `times` maps (destination, key) -> time (unix seconds).

    The keys: the old fingerprint of text+file (as it is), "t:<words>" (the words of a long text),
    "x:<words>" (the words of a post without a picture/file), "m:<file key>" (one per file) and
    "p:<n>" (the post itself, the anchor of its record)."""

    def __init__(self, times: Optional[dict] = None):
        self.times: Dict[Tuple[int, str], float] = {} if times is None else times
        self.records: Dict[int, deque] = {}
        self._ids = itertools.count(1)

    # ---- writing
    def remember(self, dst: int, post: Post, t: float, fp: Optional[str] = None) -> None:
        """Note that `post` was put into `dst` at time `t`."""
        if fp:
            self.times[(dst, fp)] = t
        for key in post.origins:
            self.times[(dst, key)] = t
        if post.empty and not fp:
            return
        if post.tkey:
            if post.words >= LONG_WORDS:
                self.times[(dst, "t:" + post.tkey)] = t
            if not post.items:
                self.times[(dst, "x:" + post.tkey)] = t
        for key in post.keys:
            self.times[(dst, "m:" + key)] = t
        if post.shingles is not None or post.keys:
            anchor = f"p:{next(self._ids)}"
            self.times[(dst, anchor)] = t
            self.records.setdefault(dst, deque(maxlen=RECORDS_PER_DESTINATION)).append(
                Known(anchor, post.shingles, post.keys, post.nums))
        if len(self.times) > MAX_KEYS * 1.2:
            self._drop_oldest()

    def _drop_oldest(self) -> None:
        keep = sorted(self.times.items(), key=lambda kv: kv[1], reverse=True)[:MAX_KEYS]
        self.times.clear()
        self.times.update(keep)

    def prune(self, now: float, text_window: float, file_window: float) -> None:
        """Forget what is older than its window (in place: `times` may be shared)."""
        longest = max(text_window, file_window)
        for key, t in list(self.times.items()):
            kind = key[1][:2]
            window = file_window if kind in ("m:", "o:") else longest if kind == "p:" else text_window
            if now - t >= window:
                del self.times[key]
        for dst, recs in list(self.records.items()):
            alive = [r for r in recs if (dst, r.anchor) in self.times]
            if alive:
                self.records[dst] = deque(alive, maxlen=RECORDS_PER_DESTINATION)
            else:
                del self.records[dst]
        if len(self.times) > MAX_KEYS:
            self._drop_oldest()

    def forget(self, dst: int) -> None:
        """Everything about one destination (it was removed)."""
        for key in [k for k in self.times if k[0] == dst]:
            del self.times[key]
        self.records.pop(dst, None)

    # ---- reading
    def _fresh(self, dst: int, key: str, now: float, window: float) -> bool:
        t = self.times.get((dst, key))
        return t is not None and now - t < window

    def verdict(self, dst: int, post: Post, now: float, text_window: float, file_window: float,
                near: float = 0.85, fp: Optional[str] = None, recent: bool = False) -> Optional[str]:
        """Why this post is a repeat in `dst`: "origin" | "same" | "file" | "text" | "similar" - or None (new).

        `near` is the share (0..1) of two long texts that must be the same for "similar"; 0 switches that off.
        With `recent` a looser share is enough for an earlier post younger than 15 minutes (see near_for)."""
        if fp and self._fresh(dst, fp, now, text_window):
            return "same"
        if any(self._fresh(dst, o, now, file_window) for o in post.origins):
            return "origin"
        if post.empty:
            return None
        if post.items and all(item for item in post.items):
            if all(any(self._fresh(dst, "m:" + k, now, file_window) for k in item) for item in post.items):
                if not self._captions_differ(dst, post, now, file_window):
                    return "file"
        if post.tkey:
            if post.words >= LONG_WORDS:
                if self._fresh(dst, "t:" + post.tkey, now, text_window):
                    return "text"
            elif not post.items and self._fresh(dst, "x:" + post.tkey, now, text_window):
                return "text"
        if near and post.shingles is not None:
            for rec in reversed(self.records.get(dst, ())):
                t = self.times.get((dst, rec.anchor))
                if t is None or now - t >= text_window or rec.shingles is None or rec.nums != post.nums:
                    continue
                if similarity(post.shingles, rec.shingles) >= (near_for(near, now - t) if recent else near):
                    return "similar"
        return None

    def best_similar(self, dst: int, post: Post, now: float, text_window: float) -> Optional[Tuple[float, float]]:
        """For /check: how alike is the most alike earlier post of `dst` (with the same numbers)?
        -> (similarity 0..1, its age in seconds) or None when there is nothing to compare."""
        if post.shingles is None:
            return None
        best: Optional[Tuple[float, float]] = None
        for rec in self.records.get(dst, ()):
            t = self.times.get((dst, rec.anchor))
            if t is None or now - t >= text_window or rec.shingles is None or rec.nums != post.nums:
                continue
            sim = similarity(post.shingles, rec.shingles)
            if best is None or sim > best[0]:
                best = (sim, now - t)
        return best

    def _captions_differ(self, dst: int, post: Post, now: float, file_window: float) -> bool:
        """True if the post shares a file with earlier posts, but its long caption is clearly another one in
        every one of them: the same picture used for a different story."""
        if post.shingles is None:
            return False
        mine = post.keys
        matched = 0
        for rec in self.records.get(dst, ()):
            if not (rec.keys & mine):
                continue
            t = self.times.get((dst, rec.anchor))
            if t is None or now - t >= file_window:
                continue
            matched += 1
            if rec.shingles is None or similarity(post.shingles, rec.shingles) >= DIFFERENT_CAPTIONS:
                return False
        return matched > 0


RECENT_UNTIL = 0.90             # an owner who asked for more than this percent gets exactly that, always


def near_for(near: float, age: float) -> float:
    """The «similar» limit for an earlier post of this age: young posts are compared more loosely (unless the
    owner asked for a very strict limit)."""
    if near and near <= RECENT_UNTIL and age < RECENT_SECONDS:
        return min(near, max(RECENT_FLOOR, near - RECENT_DROP))
    return near


def same_story(a: Post, b: Post, near: float = 0.85, fp_a: Optional[str] = None,
               fp_b: Optional[str] = None) -> Optional[str]:
    """Are two posts that arrived within minutes of each other the same news? -> why ("same" | "origin" |
    "file" | "text" | "similar") or None. The loose limit of young posts is used."""
    if fp_a and fp_a == fp_b:
        return "same"
    if a.origins and set(a.origins) & set(b.origins):
        return "origin"
    if a.empty or b.empty:
        return None
    if a.shingles is not None and b.shingles is not None and similarity(a.shingles, b.shingles) < DIFFERENT_CAPTIONS:
        return None                                   # clearly two different stories (even on the same picture)
    if a.items and b.items and all(item for item in a.items) and all(item for item in b.items):
        if all(any(item & other for other in b.items) for item in a.items):
            return "file"
    if a.tkey and a.tkey == b.tkey and (a.words >= LONG_WORDS or (not a.items and not b.items)):
        return "text"
    if near and a.shingles is not None and b.shingles is not None and a.nums == b.nums:
        if similarity(a.shingles, b.shingles) >= near_for(near, 0.0):
            return "similar"
    return None


REASONS = {
    "origin": "همان پستِ اصلی (دو کانال یک پست را فوروارد کرده بودند)",
    "same": "همان متن و همان فایل",
    "file": "همان عکس/فایل",
    "text": "همان متن",
    "similar": "متنِ تقریباً یکسان",
}
