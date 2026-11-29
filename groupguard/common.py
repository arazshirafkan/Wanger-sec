"""Small things shared by bot.py and the feature modules."""
from __future__ import annotations

import asyncio
import functools
import logging

log = logging.getLogger("groupguard")

# Telegram's own service accounts (the automatic "linked channel" forwards in a
# discussion group, anonymous-admin posts, "send as channel" posts). Never punish them.
SERVICE_SENDERS = frozenset({777000, 1087968824, 136817688})
LEGACY_CHANNEL_BOT = 136817688   # older "send as channel" messages come from this account

# Errors that mean the Telegram login itself is dead (retrying is pointless).
DEAD_SESSION_ERRORS = frozenset({
    "AuthKeyDuplicatedError", "AuthKeyUnregisteredError", "AuthKeyInvalidError",
    "SessionRevokedError", "SessionExpiredError", "UserDeactivatedError",
    "UserDeactivatedBanError",
})
# Errors that mean "I am not allowed to do that in this chat".
RIGHTS_ERRORS = frozenset({
    "ChatAdminRequiredError", "MessageDeleteForbiddenError", "ChatWriteForbiddenError",
    "UserAdminInvalidError", "RightForbiddenError", "ChatRestrictedError",
    "ChannelPrivateError", "ChatForbiddenError",
})


class SessionDead(Exception):
    """The saved Telegram login does not work any more."""


class PickError(ValueError):
    """A person could not be found; the message (Persian) says why and is shown as it is."""


def is_session_dead(exc: BaseException) -> bool:
    return isinstance(exc, SessionDead) or type(exc).__name__ in DEAD_SESSION_ERRORS


def safe(fn):
    """Log an error inside a handler instead of letting it escape."""
    @functools.wraps(fn)
    async def wrapper(self, *args, **kwargs):
        try:
            return await fn(self, *args, **kwargs)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("error in %s", fn.__name__)
    return wrapper


def media_kind(msg) -> str:
    """'none' | 'web' (a link preview) | 'file' (photo, video, document, voice,
    sticker ...) | 'other' (poll, location, contact ...)."""
    media = getattr(msg, "media", None)
    if media is None:
        return "none"
    name = type(media).__name__
    if name in ("MessageMediaPhoto", "MessageMediaDocument"):
        return "file"
    if name == "MessageMediaWebPage":
        return "web"
    if name == "MessageMediaEmpty":
        return "none"
    return "other"


def plain_file(msg) -> bool:
    """A photo / video / document / audio file - but not a sticker, a GIF, a voice
    message or a round video (those are ordinary chat content)."""
    if media_kind(msg) != "file":
        return False
    return not any(getattr(msg, attr, None) for attr in ("sticker", "gif", "voice", "video_note"))
