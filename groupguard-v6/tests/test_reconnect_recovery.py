"""Offline regression tests for Telegram reconnect recovery in the main lifecycle."""
import asyncio
import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import main


class FakeState:
    groups = {}
    admins = {}


class ReconnectingClient:
    """First connection succeeds; two reconnects fail; the next one recovers."""

    def __init__(self, stop):
        self.stop = stop
        self.connected = False
        self.connect_calls = 0
        self.disconnect_calls = 0
        self.run_calls = 0
        self.reconnect_failures = 2

    async def connect(self):
        self.connect_calls += 1
        if self.connect_calls > 1 and self.reconnect_failures:
            self.reconnect_failures -= 1
            self.connected = False
            raise OSError("simulated temporary Telegram outage")
        self.connected = True

    async def is_user_authorized(self):
        return True

    def is_connected(self):
        return self.connected

    async def run_until_disconnected(self):
        self.run_calls += 1
        if self.run_calls == 1:
            self.connected = False
            raise ConnectionError("simulated dropped Telegram connection")
        self.stop.set()

    async def disconnect(self):
        self.disconnect_calls += 1
        self.connected = False


class CountingGuard:
    instances = []

    def __init__(self, cfg, client, state, store, health):
        self.start_calls = 0
        self.shutdown_calls = 0
        type(self).instances.append(self)

    async def start(self):
        self.start_calls += 1

    async def shutdown(self):
        self.shutdown_calls += 1


class FakeStore:
    def __init__(self, *args, **kwargs):
        pass


class TelegramReconnectRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_recovers_after_repeated_connect_failures_without_restarting_guard(self):
        stop = asyncio.Event()
        client = ReconnectingClient(stop)
        health = types.SimpleNamespace(values=[])
        health.set = lambda status, detail="": health.values.append((status, detail))
        CountingGuard.instances = []

        telethon = types.ModuleType("telethon")
        telethon.__path__ = []
        telethon.TelegramClient = lambda *args, **kwargs: client
        sessions = types.ModuleType("telethon.sessions")
        sessions.StringSession = lambda value: value

        bot = types.ModuleType("bot")
        bot.GroupGuard = CountingGuard
        bot.SessionDead = type("SessionDead", (Exception,), {})
        bot.is_session_dead = lambda error: isinstance(error, bot.SessionDead)

        state = types.ModuleType("state")
        state.State = FakeState
        store = types.ModuleType("store")
        store.FileStore = FakeStore
        store.TelegramStore = FakeStore

        modules = {
            "telethon": telethon,
            "telethon.sessions": sessions,
            "bot": bot,
            "state": state,
            "store": store,
        }
        delays = []

        async def record_retry_delay(_stop, seconds):
            delays.append(seconds)
            await asyncio.sleep(0)

        cfg = SimpleNamespace(
            session="fake-session",
            api_id=123,
            api_hash="fake-hash",
            state_backend="telegram",
            state_file="unused.json",
        )

        with patch.dict(sys.modules, modules):
            with patch("main._load_state", new=AsyncMock(return_value=FakeState())):
                with patch("main._sleep_or_stop", new=record_retry_delay):
                    await main.run_bot(cfg, health, stop)

        self.assertEqual(client.connect_calls, 4)
        self.assertEqual(client.run_calls, 2)
        self.assertEqual(delays, [15, 15, 15])
        self.assertEqual(
            [status for status, _detail in health.values],
            ["connected", "reconnecting", "reconnecting", "reconnecting", "connected"],
        )
        self.assertEqual(len(CountingGuard.instances), 1)
        self.assertEqual(CountingGuard.instances[0].start_calls, 1)
        self.assertEqual(CountingGuard.instances[0].shutdown_calls, 1)
        self.assertFalse(client.connected)
        self.assertGreaterEqual(client.disconnect_calls, 3)


if __name__ == "__main__":
    unittest.main()
