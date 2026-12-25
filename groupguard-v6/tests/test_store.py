"""Telegram state storage must find backups beyond an arbitrary history window."""
import asyncio
import gzip
import json
import unittest
from types import SimpleNamespace

from store import LEGACY_STATE_FILENAME, STATE_FILENAME, TelegramStore


class Message:
    def __init__(self, message_id, data, filename=STATE_FILENAME):
        self.id = message_id
        self.file = SimpleNamespace(name=filename)
        self.data = data


class Client:
    def __init__(self, messages):
        self.messages = messages
        self.limit = "not-called"
        self.yielded = 0
        self.sent = None
        self.deleted = None

    async def iter_messages(self, entity, *, limit, filter):
        self.limit = limit
        for message in self.messages:
            self.yielded += 1
            yield message

    async def download_media(self, message, file=None):
        return message.data

    async def send_file(self, entity, bio, **kwargs):
        self.sent = (bio.read(), bio.name, kwargs)
        return SimpleNamespace(id=999)

    async def delete_messages(self, entity, ids):
        self.deleted = ids


class TelegramStoreTests(unittest.TestCase):
    def test_finds_state_after_more_than_300_documents(self):
        async def run():
            raw = json.dumps({"groups": {"-100123": {"active": True}}})
            messages = [
                Message(i, b"unrelated", filename=f"document-{i}.pdf")
                for i in range(400, 0, -1)
            ]
            messages.append(Message(0, raw.encode("utf-8")))
            client = Client(messages)
            store = TelegramStore(client)

            self.assertEqual(await store.load(), raw)
            self.assertIsNone(client.limit)
            self.assertEqual(client.yielded, 401)
            self.assertEqual(store._ids, [0])

        asyncio.run(run())

    def test_reads_compressed_state(self):
        async def run():
            raw = json.dumps({"admins": {"123": "owner"}})
            client = Client([Message(12, gzip.compress(raw.encode("utf-8")))])
            store = TelegramStore(client)
            self.assertEqual(await store.load(), raw)
            self.assertEqual(store._ids, [12])
        asyncio.run(run())

    def test_reads_legacy_uncompressed_filename(self):
        async def run():
            raw = json.dumps({"admins": {"123": "owner"}})
            client = Client([Message(12, raw.encode("utf-8"), LEGACY_STATE_FILENAME)])
            store = TelegramStore(client)
            self.assertEqual(await store.load(), raw)
        asyncio.run(run())

    def test_save_uploads_gzip_and_removes_previous_copy(self):
        async def run():
            raw = json.dumps({"admins": {"123": "owner"}}) * 100
            client = Client([])
            store = TelegramStore(client)
            store._ids = [1, 2]
            await store.save(raw)
            payload, filename, kwargs = client.sent
            self.assertEqual(filename, STATE_FILENAME)
            self.assertEqual(gzip.decompress(payload).decode("utf-8"), raw)
            self.assertLess(len(payload), len(raw))
            self.assertEqual(client.deleted, [1, 2])
        asyncio.run(run())

    def test_skips_corrupt_newer_copy_and_uses_older_valid_copy(self):
        async def run():
            raw = json.dumps({"admins": {"123": "owner"}})
            newest = Message(12, b"{broken")
            older = Message(8, raw.encode("utf-8"))
            client = Client([newest, older])
            store = TelegramStore(client)

            self.assertEqual(await store.load(), raw)
            self.assertEqual(store._ids, [12, 8])

        asyncio.run(run())

    def test_skips_newer_json_with_invalid_state_shape_and_uses_older_copy(self):
        async def run():
            raw = json.dumps({"admins": {"123": "owner"}})
            invalid = Message(12, b'{"groups": {"-10": null}}')
            older = Message(8, raw.encode("utf-8"))
            client = Client([invalid, older])
            store = TelegramStore(client)

            self.assertEqual(await store.load(), raw)
            self.assertEqual(store._ids, [12, 8])

        asyncio.run(run())

    def test_returns_none_only_after_full_history_has_no_state_file(self):
        async def run():
            client = Client([
                Message(i, b"unrelated", filename=f"document-{i}.pdf")
                for i in range(450, 0, -1)
            ])
            store = TelegramStore(client)

            self.assertIsNone(await store.load())
            self.assertEqual(client.yielded, 450)
            self.assertEqual(store._ids, [])

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
