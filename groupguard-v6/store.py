"""Where the state is kept between restarts.

Render's free plan wipes the disk on every restart, so by default the state
is stored as a compressed JSON document in the account's own "Saved Messages".
Older uncompressed JSON backups remain readable.
"""
from __future__ import annotations

import gzip
import logging
import os
from typing import List, Optional

log = logging.getLogger("groupguard.store")

STATE_FILENAME = "groupguard_state.json.gz"
LEGACY_STATE_FILENAME = "groupguard_state.json"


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
    """Compressed state document in 'Saved Messages' (newest valid copy wins)."""

    def __init__(self, client):
        self.client = client
        self._ids: List[int] = []

    @staticmethod
    def _decode(data: bytes) -> str:
        # gzip magic bytes; plain JSON is retained for backward compatibility.
        if data[:2] == b"\\x1f\\x8b":
            data = gzip.decompress(data)
        return data.decode("utf-8")

    async def load(self) -> Optional[str]:
        from telethon.tl.types import InputMessagesFilterDocument

        # Do not cap this search at an arbitrary number of documents. Saved
        # Messages may contain more than 300 documents, and treating an older
        # state file as missing would start the bot with an empty configuration.
        found_ids = []
        async for m in self.client.iter_messages("me", limit=None, filter=InputMessagesFilterDocument):
            f = getattr(m, "file", None)
            if f is None or f.name not in (STATE_FILENAME, LEGACY_STATE_FILENAME):
                continue
            found_ids.append(m.id)
            data = await self.client.download_media(m, file=bytes)
            try:
                text = self._decode(data)
                # Syntax alone is not enough: a JSON document with an invalid
                # state shape must not hide an older, recoverable backup.
                from state import State
                State.from_json(text)
                self._ids = found_ids
                return text
            except Exception:
                log.warning("state copy (message %s) is unreadable or invalid, trying an older one", m.id)
        if not found_ids:
            return None
        self._ids = found_ids
        # Never fall back to "empty": the next save would bury the real data.
        raise RuntimeError(
            "every saved copy of the state in Saved Messages is unreadable. "
            "Delete the 'groupguard_state.json' file(s) from Saved Messages to start from scratch."
        )

    async def save(self, text: str) -> None:
        raw = text.encode("utf-8")
        compressed = gzip.compress(raw, compresslevel=9, mtime=0)
        bio = __import__("io").BytesIO(compressed)
        bio.name = STATE_FILENAME
        sent = await self.client.send_file(
            "me", bio, caption="GroupGuard state (compressed) - do not delete",
            force_document=True, silent=True,
        )
        log.info("state saved: %d bytes -> %d bytes (gzip)", len(raw), len(compressed))
        old, self._ids = self._ids, [sent.id]
        if old:
            try:
                await self.client.delete_messages("me", old)
            except Exception as e:  # not fatal: the newest copy still wins
                log.warning("could not delete old state copies: %s", e)
                self._ids += old
