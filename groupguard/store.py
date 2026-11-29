"""Where the state is kept between restarts.

Render's free plan wipes the disk on every restart, so by default the state
is stored as a small JSON file in the account's own "Saved Messages".
For running on your own computer/VPS there is also a plain-file store.
"""
from __future__ import annotations

import io
import json
import logging
import os
from typing import List, Optional

log = logging.getLogger("groupguard.store")

STATE_FILENAME = "groupguard_state.json"


class FileStore:
    def __init__(self, path: str):
        self.path = path

    async def load(self) -> Optional[str]:
        try:
            with open(self.path, encoding="utf-8") as f:
                return f.read()
        except FileNotFoundError:
            return None

    async def save(self, text: str) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, self.path)


class TelegramStore:
    """State as a document in 'Saved Messages' (newest copy wins)."""

    def __init__(self, client):
        self.client = client
        self._ids: List[int] = []

    async def load(self) -> Optional[str]:
        from telethon.tl.types import InputMessagesFilterDocument

        found = []
        async for m in self.client.iter_messages("me", limit=300, filter=InputMessagesFilterDocument):
            f = getattr(m, "file", None)
            if f is not None and f.name == STATE_FILENAME:
                found.append(m)
        if not found:
            return None
        self._ids = [m.id for m in found]
        for m in sorted(found, key=lambda m: m.id, reverse=True):  # newest first
            data = await self.client.download_media(m, file=bytes)
            try:
                text = data.decode("utf-8")
                json.loads(text)
                return text
            except Exception:
                log.warning("state copy (message %s) is unreadable, trying an older one", m.id)
        # Never fall back to "empty": the next save would bury the real data.
        raise RuntimeError(
            "every saved copy of the state in Saved Messages is unreadable. "
            "Delete the 'groupguard_state.json' file(s) from Saved Messages to start from scratch."
        )

    async def save(self, text: str) -> None:
        bio = io.BytesIO(text.encode("utf-8"))
        bio.name = STATE_FILENAME
        sent = await self.client.send_file(
            "me", bio, caption="GroupGuard state - do not delete",
            force_document=True, silent=True,
        )
        old, self._ids = self._ids, [sent.id]
        if old:
            try:
                await self.client.delete_messages("me", old)
            except Exception as e:  # not fatal: the newest copy still wins
                log.warning("could not delete old state copies: %s", e)
                self._ids += old
