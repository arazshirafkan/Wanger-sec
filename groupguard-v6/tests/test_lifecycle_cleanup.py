"""Lifecycle cleanup must not leak tasks or Telegram connections after partial startup."""
import asyncio
import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import main


class SessionDead(Exception):
    pass


class FakeClient:
    def __init__(self):
        self.connected = False
        self.disconnect_calls = 0

    async def connect(self):
        self.connected = True

    async def is_user_authorized(self):
        return True

    def is_connected(self):
        return self.connected

    async def disconnect(self):
        self.disconnect_calls += 1
        self.connected = False


class FakeHealth:
    def __init__(self):
        self.values = []

    def set(self, status, detail=""):
        self.values.append((status, detail))


class FakeGuard:
    failure = RuntimeError("startup failed")
    instances = []

    def __init__(self, cfg, client, state, store, health):
        self.client = client
        self.shutdown_calls = 0
        type(self).instances.append(self)

    async def start(self):
        raise type(self).failure

    async def shutdown(self):
        self.shutdown_calls += 1


class FakeState:
    pass


class FakeStore:
    def __init__(self, *args, **kwargs):
        pass


class LifecycleCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        FakeGuard.failure = RuntimeError("startup failed")
        FakeGuard.instances = []
        self.client = FakeClient()
        self.health = FakeHealth()
        self.stop = asyncio.Event()
        self.cfg = SimpleNamespace(
            session="not-a-real-session",
            api_id=123,
            api_hash="not-a-real-hash",
            state_backend="telegram",
            state_file="unused.json",
        )
        telethon = types.ModuleType("telethon")
        telethon.__path__ = []
        telethon.TelegramClient = lambda *args, **kwargs: self.client
        sessions = types.ModuleType("telethon.sessions")
        sessions.StringSession = lambda value: value
        bot = types.ModuleType("bot")
        bot.GroupGuard = FakeGuard
        bot.SessionDead = SessionDead
        bot.is_session_dead = lambda error: isinstance(error, SessionDead)
        state = types.ModuleType("state")
        state.State = FakeState
        store = types.ModuleType("store")
        store.FileStore = FakeStore
        store.TelegramStore = FakeStore
        self.modules = patch.dict(
            sys.modules,
            {
                "telethon": telethon,
                "telethon.sessions": sessions,
                "bot": bot,
                "state": state,
                "store": store,
            },
        )
        self.modules.__enter__()
        self.load_state = patch(
            "main._load_state", new=AsyncMock(return_value=FakeState())
        )
        self.load_state.__enter__()

    async def asyncTearDown(self):
        self.load_state.__exit__(None, None, None)
        self.modules.__exit__(None, None, None)

    async def test_cancel_and_wait_retrieves_cancelled_task(self):
        finalized = asyncio.Event()

        async def worker():
            try:
                await asyncio.Event().wait()
            finally:
                finalized.set()

        task = asyncio.create_task(worker())
        await asyncio.sleep(0)
        await main._cancel_and_wait(task)

        self.assertTrue(task.done())
        self.assertTrue(finalized.is_set())

    async def test_unexpected_partial_startup_shuts_down_guard_and_client(self):
        with self.assertRaisesRegex(RuntimeError, "startup failed"):
            await main.run_bot(self.cfg, self.health, self.stop)

        self.assertEqual(len(FakeGuard.instances), 1)
        self.assertEqual(FakeGuard.instances[0].shutdown_calls, 1)
        self.assertEqual(self.client.disconnect_calls, 1)
        self.assertFalse(self.client.connected)

    async def test_dead_session_during_startup_also_cleans_up(self):
        FakeGuard.failure = SessionDead("session revoked")
        asyncio.get_running_loop().call_soon(self.stop.set)

        await main.run_bot(self.cfg, self.health, self.stop)

        self.assertEqual(FakeGuard.instances[0].shutdown_calls, 1)
        self.assertEqual(self.client.disconnect_calls, 1)
        self.assertFalse(self.client.connected)
        self.assertIn(("session_invalid", "SessionDead"), self.health.values)


if __name__ == "__main__":
    unittest.main()
