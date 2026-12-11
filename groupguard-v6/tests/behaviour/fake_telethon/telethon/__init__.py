"""A tiny stand-in for Telethon, only for exercising GroupGuard's own logic offline."""
from . import events, utils, errors, sessions  # noqa: F401
from .tl import types, functions  # noqa: F401
__version__ = "0-fake"
