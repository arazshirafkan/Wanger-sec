"""Entry point:  python main.py"""
from __future__ import annotations

import asyncio
import logging
import signal
import sys

from config import ConfigError, load_config
from health import Health, start_server

log = logging.getLogger("groupguard")


def _create_telegram_client(cfg, TelegramClient, StringSession):
    """Build a client and select its DC before connecting.

    Test mode uses only TG_TEST_SESSION and the explicit Test DC endpoint.
    Production keeps the original TG_SESSION path unchanged.
    """
    client = TelegramClient(
        StringSession(cfg.session),
        cfg.api_id,
        cfg.api_hash,
        flood_sleep_threshold=120,
    )
    if getattr(cfg, "telegram_test_mode", False):
        client.session.set_dc(cfg.test_dc_id, cfg.test_dc_ip, cfg.test_dc_port)
    return client


async def _sleep_or_stop(stop: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        pass


async def _cancel_and_wait(*tasks: asyncio.Task) -> None:
    """Cancel companion tasks and retrieve every result before leaving their scope."""
    active = [task for task in tasks if task is not None]
    for task in active:
        if not task.done():
            task.cancel()
    if active:
        await asyncio.gather(*active, return_exceptions=True)


async def _disconnect_quietly(client) -> None:
    """Close a partially-open or connected Telegram client without masking the original error."""
    try:
        await client.disconnect()
    except Exception as e:
        log.debug("Telegram disconnect cleanup failed: %s", type(e).__name__)


async def _load_state(store, stop, State, is_session_dead):
    """Load the saved state. A temporary failure is retried - never start
    from an empty state just because Telegram hiccuped, or the next save
    would overwrite the real one."""
    while not stop.is_set():
        try:
            raw = await store.load()
        except Exception as e:
            if is_session_dead(e):
                raise
            log.warning("loading the saved state failed (%s) - retrying", e)
            await _sleep_or_stop(stop, 15)
            continue
        if raw is None:
            log.info("no saved state yet - starting fresh")
            return State()
        try:
            state = State.from_json(raw)
            log.info("state loaded: %d groups, %d admins", len(state.groups), len(state.admins))
            return state
        except Exception as e:
            # Never replace an unreadable saved state with an empty one: the
            # next autosave would destroy the owner's existing configuration.
            raise RuntimeError(
                "the saved state is unreadable; refusing to start with an empty state"
            ) from e
    return None


async def run_bot(cfg, health: Health, stop: asyncio.Event) -> None:
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    from bot import GroupGuard, SessionDead, is_session_dead
    from state import State
    from store import FileStore, TelegramStore

    def dead(e: BaseException) -> None:
        session_name = "TG_TEST_SESSION" if getattr(cfg, "telegram_test_mode", False) else "TG_SESSION"
        log.error(
            "the Telegram session is not usable (%s). Create a new %s with the "
            "appropriate session helper, put it in the environment variables and redeploy.",
            type(e).__name__,
            session_name,
        )
        health.set("session_invalid", type(e).__name__)

    try:
        client = _create_telegram_client(cfg, TelegramClient, StringSession)
    except Exception as e:
        dead(e)
        await stop.wait()
        return

    if getattr(cfg, "telegram_test_mode", False):
        log.warning("TELEGRAM TEST MODE enabled: connecting only to Test DC%d at %s:%s",
                    cfg.test_dc_id, cfg.test_dc_ip, cfg.test_dc_port)

    # ---- connect (retry on network trouble, give up on a dead session)
    delay = 10
    connected = False
    while not stop.is_set() and not connected:
        try:
            await client.connect()
            if not await client.is_user_authorized():
                raise SessionDead("not logged in")
            connected = True
        except Exception as e:
            await _disconnect_quietly(client)
            if is_session_dead(e):
                dead(e)
                await stop.wait()
                return
            log.warning("could not connect (%s); retrying in %ss", e, delay)
            health.set("reconnecting", type(e).__name__)
            await _sleep_or_stop(stop, delay)
            delay = min(delay * 2, 120)
    if not connected:
        await _disconnect_quietly(client)
        return

    store = TelegramStore(client) if cfg.state_backend == "telegram" else FileStore(cfg.state_file)
    try:
        state = await _load_state(store, stop, State, is_session_dead)
    except Exception as e:
        if is_session_dead(e):
            dead(e)
        else:
            log.exception("could not load the saved state; refusing to start")
            health.set("state_invalid", type(e).__name__)
        await _disconnect_quietly(client)
        await stop.wait()
        return
    if state is None:
        await _disconnect_quietly(client)
        return

    guard = GroupGuard(cfg, client, state, store, health)
    try:
        await guard.start()
    except Exception as e:
        # start() may have registered handlers or spawned only some workers before
        # failing. Always unwind that partial startup before returning or retrying.
        try:
            await guard.shutdown()
        finally:
            await _disconnect_quietly(client)
        if is_session_dead(e):
            dead(e)
            await stop.wait()
            return
        raise

    # ---- run until we are told to stop; reconnect if the link drops
    guard_shutdown = False
    try:
        while not stop.is_set():
            try:
                if not client.is_connected():
                    await client.connect()
                if not client.is_connected():
                    raise ConnectionError("Telegram connect returned without an active connection")
                health.set("connected")
                runner = asyncio.create_task(client.run_until_disconnected())
                stopper = asyncio.create_task(stop.wait())
                try:
                    done, _pending = await asyncio.wait(
                        {runner, stopper}, return_when=asyncio.FIRST_COMPLETED
                    )
                    if stopper in done:
                        break
                    runner.result()  # raises if Telegram ended the session
                    log.warning("disconnected from Telegram - reconnecting")
                finally:
                    # Do not leave an orphaned run_until_disconnected()/stop.wait()
                    # task behind when either side of the race completes.
                    await _cancel_and_wait(runner, stopper)
            except Exception as e:
                if is_session_dead(e):
                    dead(e)
                    await guard.shutdown()
                    guard_shutdown = True
                    await _disconnect_quietly(client)
                    await stop.wait()
                    return
                log.exception("connection problem - will retry")
                health.set("reconnecting", type(e).__name__)
                await _disconnect_quietly(client)
            if not stop.is_set():
                await _sleep_or_stop(stop, 15)
    finally:
        log.info("shutting down")
        try:
            if not guard_shutdown:
                await guard.shutdown()
                guard_shutdown = True
        finally:
            await _disconnect_quietly(client)


async def amain() -> int:
    try:
        cfg = load_config()
    except ConfigError as e:
        print(f"خطای تنظیمات: {e}", file=sys.stderr)
        return 1
    logging.basicConfig(
        level=getattr(logging, cfg.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("telethon").setLevel(logging.WARNING)

    health = Health()
    start_server(health, cfg.port)
    log.info("web server listening on port %s", cfg.port)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError, ValueError):
            pass  # e.g. Windows

    if cfg.startup_delay > 0:
        # During a deploy Render starts the new instance before the old one is
        # gone. Two logins with the same session at the same time can make
        # Telegram revoke it, so wait until the old one has left.
        log.info("waiting %ss before connecting to Telegram", cfg.startup_delay)
        await _sleep_or_stop(stop, cfg.startup_delay)

    if stop.is_set():
        return 0
    try:
        await run_bot(cfg, health, stop)
    except Exception as e:
        log.exception("fatal error")
        health.set("error", type(e).__name__)
        await asyncio.sleep(30)  # do not restart in a tight loop
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(amain()))
