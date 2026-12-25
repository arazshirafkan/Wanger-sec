"""End-to-end smoke test of main.py with a fake Telethon client."""
import asyncio
import json
import os
import signal
import socket
import sys
import tempfile
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "fake_telethon"))
sys.path.insert(0, ROOT)

import telethon  # noqa: E402
from telethon.tl import types  # noqa: E402


class SmokeClient:
    authorized = True
    instances = []

    def __init__(self, session, api_id, api_hash, **kw):
        self.kw = kw
        self.parse_mode = ""
        self.connected = False
        self._done = None
        self.sent = []
        SmokeClient.instances.append(self)

    async def connect(self):
        self.connected = True
        self._done = asyncio.get_running_loop().create_future()

    def is_connected(self):
        return self.connected

    async def is_user_authorized(self):
        return self.authorized

    async def get_me(self):
        return types.User(999, first_name="Guard")

    async def get_dialogs(self):
        return []

    def add_event_handler(self, cb, ev):
        pass

    async def send_message(self, entity, text, **kw):
        self.sent.append((entity, text))

    async def run_until_disconnected(self):
        await self._done

    async def disconnect(self):
        self.connected = False
        if self._done and not self._done.done():
            self._done.set_result(None)


telethon.TelegramClient = SmokeClient

import main  # noqa: E402


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def get(port, path, method="GET"):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


async def scenario(authorized, expect_status, expect_status_code):
    SmokeClient.authorized = authorized
    SmokeClient.instances.clear()
    port = free_port()
    tmp = tempfile.mkdtemp()
    os.environ.update({
        "API_ID": "1", "API_HASH": "abc", "TG_SESSION": "sess", "OWNER_ID": "1000",
        "PORT": str(port), "STARTUP_DELAY": "0", "STATE_BACKEND": "file",
        "STATE_FILE": os.path.join(tmp, "state.json"),
    })
    loop = asyncio.get_running_loop()
    task = asyncio.ensure_future(main.amain())
    await asyncio.sleep(1.0)

    # /health is the zero-byte liveness probe used by Render and cron-job.org.
    code, body = await loop.run_in_executor(None, get, port, "/health")
    assert code == 200, code
    assert body == b"", body

    # Telegram readiness and diagnostics belong on /status, not /health.
    code, body = await loop.run_in_executor(None, get, port, "/status")
    assert code == expect_status_code, code
    snap = json.loads(body)
    assert snap["telegram"] == expect_status, snap

    code, body = await loop.run_in_executor(None, get, port, "/health", "HEAD")
    assert code == 200 and body == b"", (code, body)
    if authorized:
        c = SmokeClient.instances[0]
        assert c.kw.get("flood_sleep_threshold") == 120, c.kw
        assert any(t == 1000 and "آنلاین" in x for t, x in c.sent), c.sent
    os.kill(os.getpid(), signal.SIGTERM)
    rc = await asyncio.wait_for(task, 10)
    assert rc == 0, rc
    if authorized:
        assert not SmokeClient.instances[0].connected
    print(f"ok: authorized={authorized} -> telegram={snap['telegram']}, /status={expect_status_code}")


async def config_error():
    for k in ("API_ID", "API_HASH", "TG_SESSION", "OWNER_ID"):
        os.environ.pop(k, None)
    os.chdir(tempfile.mkdtemp())
    rc = await main.amain()
    assert rc == 1, rc
    print("ok: missing settings -> exit code 1")


async def run():
    await scenario(True, "connected", 200)
    await scenario(False, "session_invalid", 503)
    await config_error()


asyncio.run(run())
