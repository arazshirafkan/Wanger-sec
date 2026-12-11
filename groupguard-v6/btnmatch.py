"""Which button of a robot's message should be pressed? No Telethon in here.

Some robots (a music-channel robot, for example) send their admins messages that carry *inline
buttons*, e.g.  «📭 1 post waits in the queue»  [📥 ارسال صف انتشار (1)].  In "press mode" this
account presses such a button itself instead of re-publishing the robot's message.

This file only decides WHICH button. The owner names the button by (a part of) its text:
    /botbtn @robot ارسال صف انتشار
and a button matches when those WORDS appear in its text, in that order, next to each other.
Emoji, punctuation, digits written in other scripts, ZWNJ and Arabic letter variants do not matter, and
neither does the changing counter «(1)», «(2)» ... in the label. Whole words only, so «رد» finds the button
«❌ رد» but not «برد» or «مورد».

Only inline *callback* buttons are ever pressed. A link button, a "switch inline" button, a game button
and the buttons of a reply keyboard are left alone, and so is a button that wants the account's 2FA
password.
"""
from __future__ import annotations

import unicodedata
from typing import List, NamedTuple, Optional, Sequence

from commands import norm

MAX_PATTERN_LEN = 60            # characters of a button text the owner may name
MIN_PATTERN_LETTERS = 2         # letters/digits a named button text must have at least
MAX_BUTTONS_PER_MESSAGE = 3     # more matches than this in ONE message is taken as a mistake: nothing is pressed


class Button(NamedTuple):
    text: str        # as the robot wrote it
    data: bytes      # what Telegram sends to the robot when the button is pressed
    locked: bool     # it wants the account's 2FA password, so it is never pressed


class Choice(NamedTuple):
    chosen: List[Button]     # the buttons to press (empty when `too_many`)
    too_many: bool           # more than `limit` buttons match: pressing none is the safe answer
    locked: List[Button]     # matching buttons that cannot be pressed (they want a password)


def callback_buttons(msg) -> List[Button]:
    """Every inline callback button of a message, in reading order (top row first, left to right)."""
    markup = getattr(msg, "reply_markup", None)
    if type(markup).__name__ != "ReplyInlineMarkup":     # no keyboard, a reply keyboard, force-reply ...
        return []
    out: List[Button] = []
    for row in getattr(markup, "rows", None) or ():
        for btn in getattr(row, "buttons", None) or ():
            if type(btn).__name__ != "KeyboardButtonCallback":     # a link, a game, "switch inline" ...
                continue
            data = getattr(btn, "data", None)
            if not isinstance(data, (bytes, bytearray)) or not data:
                continue
            out.append(Button(str(getattr(btn, "text", "") or ""), bytes(data),
                              bool(getattr(btn, "requires_password", False))))
    return out


def words(text: str) -> List[str]:
    """The words of a text in the form in which they are compared: lower case, Persian letters,
    ASCII digits - and nothing else (emoji and punctuation only separate words)."""
    t = norm(unicodedata.normalize("NFKC", text or ""))
    return "".join(ch if ch.isalnum() else " " for ch in t).split()


def label(text: str) -> str:
    """A button text in its comparable form. It changes when the button text changes (a counter!)."""
    return " ".join(words(text))


def stem(text: str) -> str:
    """Like `label`, but without the pure numbers: «ارسال صف انتشار (1)» and «(2)» give the same stem."""
    return " ".join(w for w in words(text) if not w.isdigit())


def matches(text: str, pattern: str) -> bool:
    """True if the words of `pattern` appear, in this order and next to each other, in `text`."""
    want = words(pattern)
    have = words(text)
    n = len(want)
    if n == 0 or n > len(have):
        return False
    return any(have[i:i + n] == want for i in range(len(have) - n + 1))


def clean_pattern(text: str) -> Optional[str]:
    """A button text typed by the owner -> the form that is stored, or None if it is unusable
    (empty, only emoji, a single letter, or very long)."""
    t = " ".join((text or "").split())
    if not t or len(t) > MAX_PATTERN_LEN:
        return None
    if sum(len(w) for w in words(t)) < MIN_PATTERN_LETTERS:
        return None
    return t


def same_pattern(a: str, b: str) -> bool:
    return label(a) == label(b)


def choose(buttons: Sequence[Button], patterns: Sequence[str], limit: int = MAX_BUTTONS_PER_MESSAGE) -> Choice:
    """The buttons of ONE message that match at least one pattern.

    A button that appears twice (the same callback data) is pressed once. If more than `limit` different
    buttons match, none is pressed: it looks like a pattern that is too general."""
    hits: List[Button] = []
    locked: List[Button] = []
    seen = set()
    for b in buttons:
        if b.data in seen or not any(matches(b.text, p) for p in patterns):
            continue
        seen.add(b.data)
        (locked if b.locked else hits).append(b)
    if len(hits) > limit:
        return Choice([], True, locked)
    return Choice(hits, False, locked)


def empty_counter(text: str) -> bool:
    """True if the label carries a counter and every counter says zero: «ارسال صف انتشار (0)».
    There is nothing to send then, so such a button is not pressed."""
    numbers = [w for w in words(text) if w.isdecimal()]
    return bool(numbers) and all(int(n) == 0 for n in numbers)


def approving(pattern: str) -> bool:
    """True if the button text sounds like «approve / accept»: pressing it by itself means every
    submission is accepted without a human looking at it."""
    return bool(set(words(pattern)) & {"تایید", "تاییدیه", "قبول", "approve", "approved", "accept", "ok"})
