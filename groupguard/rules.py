"""Link/ad detection and flood/spam counting. No Telethon in here."""
from __future__ import annotations

import re
import time
from collections import deque
from typing import Callable, Deque, Dict, FrozenSet, Iterable, List, Optional, Tuple

from textnorm import TLDS as _TLDS, deobfuscate

URL_RE = re.compile(
    r"(?:https?://|ftp://|tg://|www\.)\S+"
    r"|\b(?:t|telegram)\.(?:me|dog)/\S*"
    r"|\b[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.(?:" + _TLDS + r")\b(?:/\S*)?",
    re.IGNORECASE,
)

# @username of a channel/bot/user (Telegram usernames are 5-32 characters)
MENTION_RE = re.compile(r"(?<![\w@./])@[A-Za-z][A-Za-z0-9_]{4,31}(?![\w@])")

# Telethon entity class names that mean "there is a link in this message"
LINK_ENTITIES = frozenset({"MessageEntityUrl", "MessageEntityTextUrl"})
MENTION_ENTITIES = frozenset({"MessageEntityMention"})


def detect_ad(
    text: str,
    entity_names: Iterable[str] = (),
    forwarded_from_channel: bool = False,
    rules: FrozenSet[str] = frozenset({"url", "mention", "forward"}),
) -> Optional[str]:
    """Return why the message looks like a link/ad ('url', 'mention',
    'forward') or None if it looks fine.

    The text is also looked at in its "plain" form (invisible characters
    removed, "t . me / abc" and "example dot com" turned back into links), so
    the usual tricks do not get a link past the filter."""
    names = set(entity_names)
    text = text or ""
    plain = deobfuscate(text) if ("url" in rules or "mention" in rules) else ""
    if "url" in rules and (names & LINK_ENTITIES or URL_RE.search(text) or URL_RE.search(plain)):
        return "url"
    if "mention" in rules and (names & MENTION_ENTITIES or MENTION_RE.search(text) or MENTION_RE.search(plain)):
        return "mention"
    if "forward" in rules and forwarded_from_channel:
        return "forward"
    return None


def _norm_text(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().lower()


class FloodTracker:
    """Remembers recent messages per (chat, user).

    hit() returns ("flood" | "spam", [message ids to delete]) when the user
    went over a limit, otherwise None.
    """

    def __init__(
        self,
        max_msgs: int = 5,
        window: float = 6.0,
        repeat: int = 3,
        repeat_window: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.max_msgs = max_msgs
        self.window = window
        self.repeat = repeat
        self.repeat_window = repeat_window
        self.clock = clock
        self._hist: Dict[Tuple[int, int], Deque[Tuple[float, int, str]]] = {}

    def hit(self, chat_id: int, user_id: int, msg_id: int, text: str = "") -> Optional[Tuple[str, List[int]]]:
        now = self.clock()
        q = self._hist.setdefault((chat_id, user_id), deque())
        key = _norm_text(text)
        q.append((now, msg_id, key))
        horizon = max(self.window, self.repeat_window)
        while q and now - q[0][0] > horizon:
            q.popleft()

        recent = [e for e in q if now - e[0] <= self.window]
        if len(recent) > self.max_msgs:
            ids = [e[1] for e in recent]
            q.clear()
            return "flood", ids

        if len(key) >= 6:
            same = [e for e in q if e[2] == key and now - e[0] <= self.repeat_window]
            if len(same) >= self.repeat:
                ids = [e[1] for e in same]
                q.clear()
                return "spam", ids
        return None

    def sweep(self) -> None:
        """Forget users that have been quiet for a while."""
        now = self.clock()
        horizon = max(self.window, self.repeat_window)
        for k in [k for k, q in self._hist.items() if not q or now - q[-1][0] > horizon]:
            del self._hist[k]
