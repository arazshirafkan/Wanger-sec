"""GroupGuard - the Telethon part: receives events and acts on them.

The work is split over several files that are mixed into one class:
  moderation.py  - the automatic checks in groups (spam, new members, join requests ...)
  groupcmds.py   - the commands managers type in a group (trust, lock, notes ...)
  publishing.py  - channels and robots: forwarding / publishing and its rules
  pressing.py    - robots with an admin panel: press their buttons instead of publishing their messages
This file holds what they share (helpers, permissions) and the event handlers.
"""
from __future__ import annotations

import asyncio
import hmac
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional, Tuple

from telethon import events, utils
from telethon.tl import types

import texts
from commands import (ANYONE_COMMANDS, GROUP_COMMANDS, GROUP_ONLY, LIMITED_LEVELS, OWNER_ONLY_GROUP,
                      PUBLIC_COMMANDS, SWITCH_COMMANDS, Command, norm, parse, parse_days, parse_switch)
from common import (DEAD_SESSION_ERRORS, RIGHTS_ERRORS, SERVICE_SENDERS, PickError, SessionDead,  # noqa: F401
                    is_session_dead, log, safe)
from control import ControlMixin
from delivery import DeliveryMixin
from groupcmds import GroupCommandsMixin
from insight import InsightMixin
from moderation import CONTENT_FEATURES, ModerationMixin
from filling import FillMixin
from pressing import PressMixin
from publishing import PublishingMixin
from rules import FloodTracker
from scheduling import ScheduleMixin
from state import FEATURES, State

PERM_ERROR_TTL = 5           # throttle failed Telegram permission lookups during outages
MAX_DAYS = 3650
CLAIM_TTL = 30 * 60            # a one-time "become bot admin" code is valid for 30 minutes
CLAIM_MAX_FAILS = 10           # ... and after this many wrong codes in CLAIM_FAIL_WINDOW claiming is paused
CLAIM_FAIL_WINDOW = 600


class GroupGuard(ModerationMixin, GroupCommandsMixin, DeliveryMixin, ControlMixin, InsightMixin, PublishingMixin,
                 PressMixin, ScheduleMixin, FillMixin):
    def __init__(self, cfg, client, state: State, store, health):
        self.cfg = cfg
        self.client = client
        self.state = state
        self.store = store
        self.health = health
        self.me = None
        self.flood = FloodTracker(cfg.flood_max, cfg.flood_window, cfg.spam_repeat, cfg.spam_window)
        self._dirty = asyncio.Event()
        state.on_change = self._dirty.set
        self._bg = set()
        self._perm_cache: Dict[Tuple[int, int], Tuple[float, Optional[Tuple[bool, bool]]]] = {}
        self._perm_outages: Dict[int, float] = {}
        self._throttles: Dict[tuple, float] = {}
        self._claim: Optional[Tuple[str, float]] = None     # (one-time code, expiry on the monotonic clock)
        self._claim_fails: list = []                         # monotonic times of wrong codes
        self._claim_lock_until = 0.0
        self._init_publishing()
        self._init_delivery()
        self._init_press()
        self._init_schedule()
        self._init_fill()
        self._init_moderation()
        self._owner_handlers = {
            "help": self._o_help,
            "status": self._o_status,
            "groups": self._o_groups,
            "addadmin": self._o_addadmin,
            "rmadmin": self._o_rmadmin,
            "admins": self._o_admins,
            "gban": self._o_gban,
            "ungban": self._o_ungban,
            "gbans": self._o_gbans,
            "castest": self._o_castest,
        }
        self._owner_handlers.update(self._publishing_handlers())
        self._owner_handlers.update(self._press_handlers())
        self._owner_handlers.update(self._schedule_handlers())
        self._owner_handlers.update(self._fill_handlers())
        self._owner_handlers.update(self._control_handlers())
        self._owner_handlers.update(self._insight_handlers())
        # commands a manager types in a group (the ones not handled in _group_command itself)
        self._group_handlers = {
            "trust": self._g_trust, "trusted": self._g_trusted, "markspam": self._g_markspam,
            "antispam": self._g_antispam, "lock": self._g_lock, "unlock": self._g_unlock,
            "slow": self._g_slow, "welcome": self._g_welcome, "rules": self._g_rules,
            "note": self._g_note, "delnote": self._g_delnote, "notes": self._g_notes,
            "gban": self._g_gban, "ungban": self._g_ungban, "gadmins": self._g_gadmins,
        }

    # ================================================================ life cycle
    async def start(self) -> None:
        self.client.parse_mode = None  # our texts are plain; markdown only where asked
        self.me = await self.client.get_me()
        log.info("logged in as id=%s; owner id=%s", self.me.id, self.cfg.owner_id)
        try:
            dialogs = await self.client.get_dialogs()
            log.info("loaded %d dialogs", len(dialogs))
        except Exception as e:
            log.warning("get_dialogs failed (continuing): %s", e)
        c = self.client
        c.add_event_handler(self.on_message, events.NewMessage())
        c.add_event_handler(self.on_edit, events.MessageEdited())
        c.add_event_handler(self.on_album, events.Album())
        c.add_event_handler(self.on_chat_action, events.ChatAction())
        c.add_event_handler(self.on_raw, events.Raw((
            types.UpdatePendingJoinRequests, types.UpdateChannelParticipant, types.UpdateChatParticipantAdmin
        )))
        for coro in (self._worker(), self._press_worker(), self._saver(), self._maintenance(),
                     self._joinreq_poller(), self._sched_loop(), self._fill_worker(), self._poller()):
            self._spawn(coro)
        # a quiet "I am up" message: proves to the owner that the login works
        self._spawn(self.notify_owner("🟢 ربات آنلاین شد. برای راهنما بنویس: /help", silent=True))

    async def shutdown(self) -> None:
        try:
            self._save_floor(True)        # what still waits in memory is read again after the next start
        except Exception:
            log.exception("could not note the waiting posts")
        for t in list(self._bg):
            t.cancel()
        await asyncio.gather(*list(self._bg), return_exceptions=True)
        if self._dirty.is_set():
            try:
                await asyncio.wait_for(self.store.save(self.state.to_json()), 10)
                self._dirty.clear()
            except Exception as e:
                log.warning("final state save failed: %s", e)

    def _task_done(self, task: asyncio.Task) -> None:
        """Retrieve and log failures from background tasks instead of silently losing them."""
        self._bg.discard(task)
        if task.cancelled():
            return
        try:
            exc = task.exception()
        except asyncio.CancelledError:
            return
        if exc is not None:
            log.error(
                "background task failed",
                exc_info=(type(exc), exc, exc.__traceback__),
            )

    def _spawn(self, coro) -> asyncio.Task:
        t = asyncio.ensure_future(coro)
        self._bg.add(t)
        t.add_done_callback(self._task_done)
        return t

    async def _saver(self) -> None:
        while True:
            await self._dirty.wait()
            await asyncio.sleep(2)  # let several changes pile up into one save
            self._dirty.clear()
            try:
                await self.store.save(self.state.to_json())
                log.info("state saved")
            except asyncio.CancelledError:
                self._dirty.set()
                raise
            except Exception as e:
                log.error("saving state failed: %s", e)
                self._dirty.set()
                await asyncio.sleep(30)

    async def _maintenance(self) -> None:
        while True:
            await asyncio.sleep(60)
            try:
                for cid, title in self.state.expire_due():
                    await self.notify_owner(f"⏰ مدت فعالیت ربات در گروه «{title or cid}» تمام شد و غیرفعال شد.")
                await self._unlock_due()
                self.flood.sweep()
                now = time.monotonic()
                self._perm_cache = {k: v for k, v in self._perm_cache.items() if v[0] > now}
                self._perm_outages = {k: v for k, v in self._perm_outages.items() if v > now}
                self._throttles = {k: v for k, v in self._throttles.items() if v > now}
                self._prune_moderation(now)
                self._prune_publishing()
                self._prune_press()
                self._prune_fill()
                await self._maintain_delivery()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("maintenance failed")

    # ================================================================== helpers
    def _allow(self, key: tuple, every: float) -> bool:
        """True at most once per `every` seconds for the same key."""
        now = time.monotonic()
        if self._throttles.get(key, 0) > now:
            return False
        self._throttles[key] = now + every
        return True

    def _level(self, uid: Optional[int]) -> Optional[str]:
        if uid is not None and uid == self.cfg.owner_id:
            return "owner"
        if uid is not None and self.state.is_admin(uid):
            return "admin"
        return None

    def _exempt(self, uid: int) -> bool:
        return self._level(uid) is not None or (self.me is not None and uid == self.me.id)

    async def _kind(self, event) -> Optional[str]:
        if event.is_private:
            return "private"
        if event.is_group is None and event.is_channel:
            try:  # not enough info yet: fetch the chat once (cached afterwards)
                await event.get_chat()
            except Exception:
                pass
        if event.is_group:
            return "group"
        if event.is_channel:
            return "channel"
        return None

    async def _reply(self, event, text: str, md: bool = False) -> None:
        try:
            for part in texts.chunk(text):
                try:
                    if md:
                        await event.reply(part, parse_mode="md")
                    else:
                        await event.reply(part)
                except Exception:
                    if not md:
                        raise
                    await event.reply(part)       # broken markdown: send it as plain text
        except Exception as e:
            log.warning("reply failed: %s", e)

    async def notify_owner(self, text: str, silent: bool = False) -> None:
        try:
            await self.client.send_message(self.cfg.owner_id, text, silent=silent or None)
        except Exception as e:
            log.warning("could not message the owner: %s", e)

    async def _notice(self, chat_id: int, text: str, md: bool = False, keep: bool = False,
                      ttl: Optional[int] = None):
        """Short message in a group that deletes itself after `ttl` seconds
        (default NOTICE_TTL; `keep` = never). Returns the sent message or None."""
        if ttl is None and not keep and self.cfg.notice_ttl <= 0:
            return None
        try:
            m = await self.client.send_message(chat_id, text, parse_mode="md" if md else None)
        except Exception as e:
            log.debug("notice failed in %s: %s", chat_id, e)
            m = None
            if md and type(e).__name__ not in RIGHTS_ERRORS:      # maybe broken markdown: try plain text
                try:
                    m = await self.client.send_message(chat_id, text)
                except Exception:
                    m = None
            if m is None:
                return None
        if not keep:
            self._spawn(self._delete_later(m, ttl if ttl is not None else self.cfg.notice_ttl))
        return m

    async def _delete_later(self, message, seconds: int) -> None:
        await asyncio.sleep(seconds)
        try:
            await message.delete()
        except Exception:
            pass

    async def _mention(self, event, uid: int) -> str:
        name = ""
        try:
            s = await event.get_sender()
            name = getattr(s, "first_name", None) or getattr(s, "title", None) or ""
        except Exception:
            pass
        return self._md_mention(uid, name)

    def _invalidate_perm(self, chat_id: int, uid: int) -> None:
        """Forget a cached Telegram group role after a participant update."""
        self._perm_cache.pop((chat_id, uid), None)

    async def _perm(self, chat_id: int, uid: int) -> Optional[Tuple[bool, bool]]:
        """(is_admin, is_creator) of a user in a chat, cached briefly as a fallback.
        Participant updates invalidate this entry immediately when Telegram reports them."""
        key = (chat_id, uid)
        now = time.monotonic()
        hit = self._perm_cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
        outage_until = self._perm_outages.get(chat_id, 0.0)
        if outage_until > now:
            self._perm_cache[key] = (outage_until, None)
            return None
        try:
            p = await self.client.get_permissions(chat_id, uid)
        except Exception as e:
            # Unknown is never treated as an admin. Cache the failure briefly so a
            # Telegram/API outage does not trigger one permission request per message.
            log.debug("get_permissions(%s, %s) failed: %s", chat_id, uid, e)
            outage_until = now + PERM_ERROR_TTL
            self._perm_outages[chat_id] = outage_until
            self._perm_cache[key] = (outage_until, None)
            return None
        val = (bool(p and p.is_admin), bool(p and p.is_creator))
        self._perm_cache[key] = (now + 60, val)
        return val

    async def _is_group_admin(self, chat_id: int, uid: int) -> Optional[bool]:
        v = await self._perm(chat_id, uid)
        return None if v is None else v[0]

    async def _my_rights(self, chat_id: int) -> Optional[dict]:
        try:
            p = await self.client.get_permissions(chat_id, self.me.id)
        except Exception:
            return None
        if p is None:
            return None
        admin = bool(p.is_admin)
        return {
            "admin": admin,
            "delete": admin and bool(getattr(p, "delete_messages", False)),
            "ban": admin and bool(getattr(p, "ban_users", False)),
            "invite": admin and bool(getattr(p, "invite_users", True)),
        }

    async def _rights_hint(self, chat_id: int) -> str:
        """Warn when a switched-on feature cannot work for lack of admin rights."""
        g = self.state.group(chat_id) or {}
        if not any(g.get(f) for f in FEATURES):
            return ""
        r = await self._my_rights(chat_id)
        if r is None:
            return ""
        if not r["admin"]:
            return "\n⚠️ من هنوز ادمین این گروه نیستم؛ بدون ادمین بودن نمی‌توانم پیام حذف کنم یا کاربری را محدود کنم."
        missing = []
        if not r["delete"] and any(g.get(f) for f in (
                "links", "service", "signals", "similar", "alphabet", "antichannel", "reports", "flood")):
            missing.append("«حذف پیام‌ها»")
        if not r["ban"] and any(g.get(f) for f in (
                "flood", "similar", "reports", "names", "cas", "kickbots")):
            missing.append("«محدود کردن کاربران»")
        if g.get("joinreq") and not r["invite"]:
            missing.append("«افزودن اعضا»")
        return f"\n⚠️ دسترسی {' و '.join(missing)} را به من بدهید." if missing else ""

    def _rights_problem(self, chat_id: int, exc: Exception) -> None:
        name = type(exc).__name__
        if name not in RIGHTS_ERRORS:
            log.debug("action failed in %s: %s", chat_id, name)
            return
        log.info("missing admin rights in %s (%s)", chat_id, name)
        if self._allow(("no-rights", chat_id), 6 * 3600):
            self._spawn(self._notice(
                chat_id,
                "⚠️ برای اجرای امکانات امنیتی باید من را ادمین گروه کنید و دسترسی «حذف پیام‌ها» "
                "(و برای ضد فلود «محدود کردن کاربران») را بدهید.",
                keep=True,
            ))

    async def _delete(self, chat_id: int, ids) -> bool:
        try:
            await self.client.delete_messages(chat_id, list(ids))
            return True
        except Exception as e:
            self._rights_problem(chat_id, e)
            return False

    async def _mute(self, chat_id: int, uid: int, minutes: int) -> bool:
        until = datetime.now(timezone.utc) + timedelta(minutes=minutes)
        try:
            await self.client.edit_permissions(
                chat_id, uid, until_date=until,
                send_messages=False, send_media=False, send_stickers=False,
                send_gifs=False, send_polls=False, send_inline=False,
            )
            return True
        except Exception as e:
            self._rights_problem(chat_id, e)
            return False

    # ================================================================== handlers
    @safe
    async def on_message(self, event) -> None:
        kind = await self._kind(event)
        if kind == "private":
            await self._private(event)
        elif kind == "group":
            await self._group(event)
        elif kind == "channel":
            await self._channel(event)

    @safe
    async def on_edit(self, event) -> None:
        kind = await self._kind(event)
        if kind == "group":
            await self._group(event, edited=True)
        elif kind == "private":
            await self._private_edit(event)
        elif kind == "channel" and event.chat_id in self.state.sources and not event.out:
            await self._edit_sync(event.chat_id, event.message)      # a copy of the post is edited too

    @safe
    async def on_album(self, event) -> None:
        msgs = list(event.messages)
        if not msgs or msgs[0].out:
            return
        kind = await self._kind(event)
        if kind == "private" and msgs[0].sender_id in self.state.bots:
            if self.state.bot_mode(msgs[0].sender_id) == "press":
                return      # "press mode": the robot's messages are never published (and an album has no buttons)
            self._enqueue("publish", event.chat_id, msgs)
        elif kind == "channel" and event.chat_id in self.state.sources:
            self._enqueue("mirror", event.chat_id, msgs)

    @safe
    async def on_chat_action(self, event) -> None:
        """Somebody joined / left / was added / was removed."""
        joined = event.user_joined or event.user_added
        if not (joined or event.user_left or event.user_kicked) or event.is_private:
            return
        chat_id = event.chat_id
        if event.action_message is not None and self.state.feature_on(chat_id, "service"):
            await self._delete(chat_id, [event.action_message.id])
        if joined and self.state.is_active(chat_id):
            await self._new_members(event)

    # ------------------------------------------------------------ private chat
    async def _private(self, event) -> None:
        sender = event.sender_id
        if event.out:
            # Our own message counts only if the owner IS this account and it
            # was written in "Saved Messages".
            if self.cfg.owner_id != self.me.id or event.chat_id != self.me.id:
                return
            sender = self.me.id
        if sender == self.cfg.owner_id:
            await self._owner_private(event)
        elif not event.out and sender in self.state.bots:
            if self.state.bot_mode(sender) == "press":
                # a robot with an admin panel: its messages are NOT published; its buttons are pressed
                await self._robot_message(event.message, sender)
                return
            if event.grouped_id:
                return  # albums are handled by on_album
            self._enqueue("publish", event.chat_id, [event.message])
        elif not event.out and sender is not None and sender > 0:
            cmd = parse(event.raw_text)             # anybody else: only «!پذیرش کد» is understood
            if cmd is not None and cmd.name in ANYONE_COMMANDS:
                await self._claim_code(event, cmd, sender)

    async def _private_edit(self, event) -> None:
        """A message in a private chat was edited. Only a robot in "press mode" matters: when it edits
        its message (the counter on a button, a new button ...) the button may have to be pressed now."""
        sender = event.sender_id
        if event.out or sender is None or sender not in self.state.bots:
            return
        if self.state.bot_mode(sender) == "press":
            await self._robot_message(event.message, sender)

    async def _run_owner_handler(self, event, cmd: Command) -> Optional[str]:
        handler = self._owner_handlers.get(cmd.name)
        if handler is None:
            return None
        try:
            return await handler(event, cmd)
        except Exception as e:
            log.exception("owner command %s failed", cmd.name)
            return f"⚠️ خطا: {type(e).__name__}: {e}"

    async def _owner_private(self, event) -> None:
        cmd = parse(event.raw_text)
        if cmd is None:
            return
        if cmd.name in GROUP_ONLY:
            await self._reply(event, "این دستور را داخل خود گروه بنویس.")
            return
        text = await self._run_owner_handler(event, cmd)
        if text:
            await self._reply(event, text)

    # ------------------------------------------------------------------ channel
    async def _channel(self, event) -> None:
        if event.out or event.chat_id not in self.state.sources:
            return
        if event.grouped_id:
            return  # albums are handled by on_album
        self._enqueue("mirror", event.chat_id, [event.message])

    # -------------------------------------------------------------------- group
    async def _group(self, event, edited: bool = False) -> None:
        chat_id = event.chat_id
        sender = event.sender_id
        if event.out:
            # our own message: only commands, and only if the owner is this account
            if edited or self.cfg.owner_id != self.me.id:
                return
            sender = self.me.id
        cmd = None if edited else parse(event.raw_text)
        if cmd is not None and cmd.name in ANYONE_COMMANDS:
            if not event.out and await self._claim_code(event, cmd, sender):
                return  # a right code: this person is a bot admin now
            # a wrong code (or no code handed out) is an ordinary message: the normal rules apply
        elif cmd is not None and cmd.name in GROUP_COMMANDS:
            if await self._group_command(event, cmd, sender):
                return  # a command from someone who may give it
            # anybody else typing "!on" is an ordinary member: the normal rules apply

        # ---- everything below: only in active groups, never for our own messages
        if event.out or sender is None or sender in SERVICE_SENDERS:
            return
        if not self.state.is_active(chat_id):
            return
        g = self.state.group(chat_id)
        if sender <= 0:                     # a channel (or an anonymous admin) writing
            if g["antichannel"] and not edited:
                await self._antichannel(event, g, sender)
            return
        if not edited:
            await self._note_lookup(event, sender)       # "#name" shows a saved note
        if self._exempt(sender) or self.state.is_trusted(chat_id, sender):
            return
        if not any(g[f] for f in CONTENT_FEATURES):
            return
        await self._screen(event, g, sender, edited)

    # ------------------------------------------------------------ group commands
    @staticmethod
    def _management_form(cmd: Command) -> bool:
        """True if a command that is open to everybody is used the way only
        managers may use it («!گزارش روشن», «!قوانین متن…»)."""
        if cmd.name == "report":
            return bool(cmd.args) and parse_switch(cmd.args[0]) is not None
        if cmd.name == "rules":
            return bool(cmd.rest.strip())
        return True

    def _gadmins_on(self, chat_id: int) -> bool:
        """The group's creator let the group's own (Telegram) admins command the bot. It counts only while
        the bot is active in the group, so a deactivated group is back to «owner and bot admins only»."""
        g = self.state.group(chat_id)
        return bool(g and g.get("gadmins") and self.state.is_active(chat_id))

    def _lookup_ok(self, chat_id: int) -> bool:
        """Asking Telegram «is this person an admin here?» costs an API call, so strangers typing commands
        cannot make the bot do it without limit: a few lookups per group at a time (4 in 6 seconds)."""
        return any(self._allow(("lookup", chat_id, slot), 6) for slot in range(4))

    def _perm_known(self, chat_id: int, uid: int) -> bool:
        """Is the answer to «is this person an admin here?» already in the cache (no lookup needed)?"""
        hit = self._perm_cache.get((chat_id, uid))
        return bool(hit and hit[0] > time.monotonic())

    async def _manager_level(self, event, sender: Optional[int]) -> Optional[str]:
        """'owner' | 'admin' | 'creator' (the group's real creator) | 'gadmin' (an ordinary admin of the
        group, when the creator switched «!مدیران روشن» on) | None."""
        level = self._level(sender)
        if level is not None:
            return level
        if sender is None or sender <= 0:
            return None
        if not self._perm_known(event.chat_id, sender) and not self._lookup_ok(event.chat_id):
            return None
        perm = await self._perm(event.chat_id, sender)
        if perm and perm[1]:
            return "creator"
        if perm and perm[0] and self._gadmins_on(event.chat_id):
            return "gadmin"
        return None

    async def _group_command(self, event, cmd: Command, sender: Optional[int]) -> bool:
        """Answer a command typed in a group. Returns True if it came from
        someone who may give it, False if it should be treated like any message."""
        chat_id = event.chat_id
        if cmd.name in PUBLIC_COMMANDS and not self._management_form(cmd):
            if cmd.name == "rules":
                await self._public_rules(event, sender)
            else:
                await self._public_report(event, sender)
            return self._level(sender) is not None   # members' commands still go through the rules
        level = await self._manager_level(event, sender)
        if cmd.name == "on" and (level is None or level in LIMITED_LEVELS) and not event.out:
            self._note_activation_attempt(event, sender, level)     # the owner hears about it
        if level is None:
            return False

        if cmd.name == "help":
            text = (texts.help_topic(cmd.args[0]) if cmd.args else None) or texts.HELP_GROUP
        elif cmd.name in OWNER_ONLY_GROUP:
            if level != "owner":
                text = "این دستور فقط برای مالک ربات است."
            else:
                text = await self._run_owner_handler(event, cmd)
        elif cmd.name in ("on", "off"):
            if level in LIMITED_LEVELS:
                text = "فعال/غیرفعال کردن ربات فقط با مالک ربات یا ادمین‌های ربات است."
            elif cmd.name == "on":
                text = await self._g_on(event, cmd, sender)
            else:
                text = await self._g_off(chat_id)
        elif cmd.name == "status":
            text = await self._status_text(chat_id)
        elif cmd.name in ("gban", "ungban") and level in LIMITED_LEVELS:
            text = "این دستور فقط برای مالک ربات و ادمین‌های ربات است."
        elif cmd.name in SWITCH_COMMANDS or cmd.name == "report":
            text = await self._g_feature(event, cmd, level)
        else:
            handler = self._group_handlers.get(cmd.name)
            text = await handler(event, cmd, sender, level) if handler else None
        if text:
            await self._reply(event, text)
        return True

    def _note_activation_attempt(self, event, sender: Optional[int], level: Optional[str]) -> None:
        """Somebody who may not activate the bot typed «!فعال 30». The bot stays silent in the group,
        but tells the owner once (per person and per group), so that he can make that person a bot admin."""
        if sender is None or sender <= 0 or sender in SERVICE_SENDERS:
            return
        if not self._allow(("attempt", event.chat_id, sender), 6 * 3600):
            return
        if not self._allow(("attempt-any",), 30):          # never more than a few such messages
            return
        self._spawn(self._tell_attempt(event, sender, level))

    async def _tell_attempt(self, event, sender: int, level: Optional[str]) -> None:
        who = ""
        try:
            who = self._label(await event.get_sender())
        except Exception:
            pass
        title = await self._chat_title(event)
        role = {"creator": " (سازندهٔ گروه)", "gadmin": " (ادمین گروه)"}.get(level, "")
        await self.notify_owner(
            f"ℹ️ {who or sender} ({sender}){role} در گروه «{title}» «!فعال» را نوشت، ولی ادمین ربات نیست "
            "و ربات در گروه جوابی نداد.\n"
            "اگر می‌خواهی او بتواند ربات را فعال کند: در همان گروه روی پیامش ریپلای کن و بنویس !ادمین\n"
            f"(یا در پیوی: /addadmin {sender})")

    async def _chat_title(self, event) -> str:
        try:
            chat = await event.get_chat()
            return getattr(chat, "title", None) or str(event.chat_id)
        except Exception:
            return str(event.chat_id)

    async def _g_on(self, event, cmd: Command, sender: int) -> str:
        arg = parse_days(cmd.args[0]) if cmd.args else None
        if arg is None:
            return "فرمت درست:\n!فعال 30  ← ۳۰ روز\n!فعال دائم  ← دائمی"
        if arg == "perm":
            days = None
        elif 1 <= arg <= MAX_DAYS:
            days = arg
        else:
            return f"تعداد روز باید بین 1 تا {MAX_DAYS} باشد."
        title = await self._chat_title(event)
        self.state.activate(event.chat_id, title, days, sender, self.cfg.default_features)
        return "✅ ربات در این گروه فعال شد.\n" + self._active_line(event.chat_id) + await self._rights_hint(event.chat_id)

    async def _g_off(self, chat_id: int) -> str:
        if not self.state.deactivate(chat_id):
            return "ربات در این گروه از قبل غیرفعال بود."
        text = "⛔️ فعالیت ربات در این گروه متوقف شد."
        if (self.state.group(chat_id) or {}).get("lock"):
            ok, _err = await self._unlock_group(chat_id)       # never leave a group locked behind us
            text += "\n🔓 قفل گروه هم برداشته شد." if ok else \
                "\n⚠️ گروه قفل بود و نتوانستم قفل را بردارم؛ دسترسی «ارسال پیام» اعضا را خودت روشن کن."
        return text

    async def _g_feature(self, event, cmd: Command, level: str) -> str:
        chat_id = event.chat_id
        feat = "reports" if cmd.name == "report" else cmd.name
        label = texts.FEATURE_LABELS[feat]
        word = texts.FEATURE_COMMANDS[feat]
        active = self.state.is_active(chat_id)
        if level in LIMITED_LEVELS and not active:
            return "⛔️ ربات در این گروه فعال نیست. برای فعال‌سازی با مالک ربات هماهنگ کنید."
        g = self.state.group(chat_id)
        current = bool(g and g[feat])
        arg = cmd.args[0] if cmd.args else None

        if feat == "joinreq" and arg in ("خودکار", "auto", "دستی", "manual"):
            auto = arg in ("خودکار", "auto")
            title = await self._chat_title(event)
            self.state.set_value(chat_id, "joinreq_auto", auto, title)
            if auto:
                self.state.set_feature(chat_id, "joinreq", True, title)
            self._jr_seen.clear()
            text = ("✅ درخواست‌های عضویتِ سالم خودکار تأیید می‌شوند (مشکوک‌ها رد می‌شوند)." if auto
                    else "✅ درخواست‌ها فقط بررسی می‌شوند: مشکوک‌ها رد می‌شوند و بقیه برای تأیید خودِ شما می‌مانند.")
            return text + (await self._rights_hint(chat_id) if active else "")

        sw = parse_switch(arg)
        if sw is None:
            state_txt = "✅ روشن" if current else "⛔️ خاموش"
            extra = ""
            if feat == "joinreq":
                extra = ("\nتأیید خودکار افراد سالم: " + ("✅" if g and g.get("joinreq_auto") else "⛔️")
                         + "  (تغییر: !درخواست خودکار | !درخواست دستی)")
            return f"{label}: {state_txt}{extra}\nبرای تغییر: !{word} روشن  یا  !{word} خاموش"
        self.state.set_feature(chat_id, feat, sw, await self._chat_title(event))
        if feat in ("joinreq", "cas"):
            self._jr_seen.clear()
        text = f"{'✅' if sw else '⛔️'} {label} {'روشن' if sw else 'خاموش'} شد."
        if sw and feat == "cas" and not self.cfg.cas_api_key:
            text += "\n⚠️ CAS_API_KEY تنظیم نشده؛ تا آن را در تنظیمات سرور نگذاری، این بررسی کاری نمی‌کند."
        if sw and feat == "dry":
            text += "\nℹ️ تا وقتی این حالت روشن است، ربات هیچ پیامی را حذف/کسی را محدود نمی‌کند و فقط می‌گوید چه کار می‌کرد."
        if not active:
            text += "\nℹ️ ربات هنوز در این گروه فعال نیست؛ بعد از «!فعال 30» اعمال می‌شود."
        elif sw:
            text += await self._rights_hint(chat_id)
        return text

    def _active_line(self, chat_id: int) -> str:
        g = self.state.group(chat_id)
        if self.state.is_active(chat_id):
            if g["until"] is None:
                return "• فعالیت: ✅ فعال (دائمی ♾)"
            left = texts.fmt_remaining(g["until"] - time.time())
            return f"• فعالیت: ✅ فعال — {left} باقی‌مانده\n• پایان: {texts.fmt_until(g['until'])}"
        if g and g.get("until") is not None and g["until"] <= time.time():
            return "• فعالیت: ⛔️ غیرفعال (مدت فعالیت تمام شده)"
        return "• فعالیت: ⛔️ غیرفعال"

    def _stats_line(self, chat_id: int) -> str:
        parts = []
        for (cid, key), n in sorted(self.stats.items(), key=lambda kv: -kv[1]):
            if cid != chat_id:
                continue
            if key.startswith("member_"):
                name = texts.WHY_MEMBER.get(key[7:], key)
            elif key.startswith("request_"):
                name = "درخواست ردشده: " + texts.WHY_MEMBER.get(key[8:], key)
            else:
                name = texts.WHY.get(key, key)
            parts.append(f"{name} ({n})")
        return ("• اقدام‌های خودکار از آخرین راه‌اندازی: " + "، ".join(parts[:8])) if parts else ""

    async def _status_text(self, chat_id: int) -> str:
        g = self.state.group(chat_id) or {}
        lines = ["📊 وضعیت ربات در این گروه", self._active_line(chat_id)]
        for f in FEATURES:
            lines.append(f"• {texts.FEATURE_LABELS[f]}: {'✅ روشن' if g.get(f) else '⛔️ خاموش'}")
        if g.get("joinreq"):
            lines.append("   ↳ تأیید خودکار درخواستِ افراد سالم: " + ("✅ بله" if g.get("joinreq_auto") else "⛔️ نه (دستی)"))
        lock = g.get("lock")
        if lock:
            until = lock.get("until")
            lines.append("• قفل گروه: 🔒 قفل است" + (f" — تا {texts.fmt_until(until)}" if until else " — تا «!باز»"))
        else:
            lines.append("• قفل گروه: 🔓 باز")
        slow = g.get("slow") or 0
        lines.append(f"• حالت آهسته: {f'{slow} ثانیه' if slow else 'خاموش'}")
        anti = {True: "✅ روشن", False: "⛔️ خاموش"}.get(g.get("antispam"), "نامشخص")
        lines.append(f"• ضداسپم خودِ تلگرام: {anti}")
        lines.append(
            f"• معتمدها: {len(self.state.trusted(chat_id))} | نمونه‌های اسپم: {len(self.state.samples(chat_id))}"
            f" | یادداشت‌ها: {len(self.state.notes(chat_id))}")
        lines.append(f"• پیام خوشامد: {'✅' if g.get('welcome') else '⛔️'} | قوانین: {'✅' if g.get('rules') else '⛔️'}")
        lines.append("• دستور دادن ادمین‌های گروه به ربات: "
                     + ("✅ روشن (کلید: !مدیران)" if g.get("gadmins") else "⛔️ خاموش (فقط سازندهٔ گروه روشنش می‌کند)"))
        stats = self._stats_line(chat_id)
        if stats:
            lines.append(stats)
        r = await self._my_rights(chat_id)
        if r is not None:
            lines.append(
                f"• دسترسی‌های من: {'ادمین' if r['admin'] else 'ادمین نیستم'}"
                f" | حذف پیام {'✅' if r['delete'] else '❌'}"
                f" | محدود کردن کاربر {'✅' if r['ban'] else '❌'}"
            )
        return "\n".join(lines)

    # ------------------------------------------------------------ owner commands
    async def _o_help(self, event, cmd) -> str:
        if cmd.args:
            topic = texts.help_topic(cmd.args[0])
            if topic:
                return topic
            return "این موضوع را نمی‌شناسم؛ این‌ها را بنویس:\n\n" + texts.HELP_OWNER
        return texts.HELP_OWNER

    async def _o_status(self, event, cmd) -> str:
        s = self.state
        active = sum(1 for c in s.groups if s.is_active(c))
        lines = ["✅ ربات آنلاین است"]
        if s.paused:
            lines.append("⏸ انتشار متوقف است (/resume)")
        lines += [
            f"• گروه‌های فعال: {active} از {len(s.groups)}",
            f"• ادمین‌های ربات: {len(s.admins)}",
            f"• کانال‌های مبدأ: {len(s.sources)} | مقصد: {len(s.targets)} | دسته‌ها: {len(s.categories())}",
            f"• ربات‌های مجاز: {len(s.bots)}",
            f"• تایمرهای هفتگی: {len(s.schedules)} (فعال: {sum(1 for r in s.schedules.values() if r.get('on', True))})"
            " | منطقهٔ زمانی: " + (s.settings.get("tz") or self.cfg.timezone),
            f"• صف ارسال: {self.queue.qsize()}",
            f"• حالت انتشار: {self._copy_mode()} | جلوگیری از تکرار: "
            f"{f'{self._dedup_hours()} ساعت' if self._dedup_hours() else 'خاموش'}",
            f"• از آخرین راه‌اندازی: {self._fwd_stats.get('dup', 0)} پست تکراری ارسال نشد، "
            f"{self._fwd_stats.get('skip', 0)} پست با کلمهٔ ممنوع فیلتر شد",
            f"• فهرست بن‌همه: {len(s.gbans)} نفر",
        ]
        if s.fills:
            running = sum(1 for r in s.fills.values() if r.get("state") == "run")
            paused = sum(1 for r in s.fills.values() if r.get("state") == "pause")
            sent = sum(int(r.get("sent") or 0) for r in s.fills.values())
            lines.append(f"• «پر کردن»: {len(s.fills)} کار (در حال اجرا: {running}، متوقف: {paused}) | "
                         f"روی‌هم {sent} پست فرستاده شده (/fills)")
        lines += self._status_lines()                      # version 6: today's numbers, waiting posts, mutes ...
        return "\n".join(lines)

    async def _o_groups(self, event, cmd) -> str:
        s = self.state
        if not s.groups:
            return "هنوز هیچ گروهی ثبت نشده. داخل یک گروه بنویس: !فعال 30"
        rows = sorted(s.groups.items(), key=lambda kv: (not s.is_active(kv[0]), kv[1].get("title") or ""))
        lines = []
        for cid, g in rows[:60]:
            if s.is_active(cid):
                if g["until"] is None:
                    st = "✅ دائمی"
                else:
                    st = f"✅ {texts.fmt_remaining(g['until'] - time.time())} مانده"
            else:
                st = "⛔️ غیرفعال"
            flags = [f"{texts.FEATURE_COMMANDS[f]}{'✔' if g[f] else '✘'}" for f in texts.CORE_FEATURES]
            flags += [f"{texts.FEATURE_COMMANDS[f]}✔" for f in FEATURES if f not in texts.CORE_FEATURES and g.get(f)]
            if g.get("gadmins"):
                flags.append("مدیران✔")             # the group's creator let the group's admins command the bot
            lines.append(f"{g.get('title') or '؟'} ({cid})\n   {st} | {' '.join(flags)}")
        if len(rows) > 60:
            lines.append(f"… و {len(rows) - 60} گروه دیگر")
        return "\n".join(lines)

    # --- users (admins)
    async def _resolve_entity(self, token: str):
        """@username, t.me link or numeric id -> Telethon entity."""
        token = token.strip()
        candidates: list = []
        if re.fullmatch(r"-?\d+", token):
            n = int(token)
            candidates.append(n)
            if n > 0:
                candidates.append(int("-100" + token))
        else:
            candidates.append(token)
        last: Optional[Exception] = None
        for refresh in (False, True):
            if refresh:
                try:
                    await self.client.get_dialogs()
                except Exception:
                    pass
            for c in candidates:
                try:
                    return await self.client.get_entity(c)
                except Exception as e:
                    last = e
        raise ValueError(type(last).__name__ if last else "not found")

    @staticmethod
    def _label(ent) -> str:
        username = getattr(ent, "username", None)
        if username:
            return "@" + username
        return (getattr(ent, "first_name", None) or getattr(ent, "title", None) or "").strip()

    async def _best_label(self, uid: int, msg=None) -> str:
        """@username or first name of a user, as far as it can be found out cheaply ('' if not)."""
        try:
            if msg is not None and hasattr(msg, "get_sender"):
                return self._label(await msg.get_sender())
            return self._label(await self.client.get_entity(uid))
        except Exception:
            return ""

    async def _pick_user(self, event, cmd: Command) -> Tuple[Optional[int], str]:
        """Who a command is about: a numeric id or an @username typed in the command, else
        - in a group: the author of the message that was replied to,
        - in a private chat: the person a replied-to forwarded message (or contact card) came from.
        -> (user id, label); (None, "") if the command names nobody.
        Raises PickError (with a Persian explanation) if somebody was named but cannot be found."""
        if cmd.raw:
            tok = norm(cmd.raw[0])
            if re.fullmatch(r"\d{3,}", tok):
                return int(tok), ""
            try:
                ent = await self._resolve_entity(cmd.raw[0])
            except Exception:
                raise PickError("نتوانستم این کاربر را پیدا کنم (ربات فقط کسانی را می‌شناسد که قبلاً دیده یا یوزرنیمشان درست است).")
            if not isinstance(ent, types.User):
                raise PickError("این یک کاربر نیست.")
            return ent.id, self._label(ent)
        if not event.is_reply:
            return None, ""
        r = await event.get_reply_message()
        if r is None:
            return None, ""
        if event.is_private:
            fwd = getattr(r, "fwd_from", None)
            fid = getattr(fwd, "from_id", None)
            uid = fid.user_id if isinstance(fid, types.PeerUser) else None
            media = getattr(r, "media", None)
            if uid is None and type(media).__name__ == "MessageMediaContact":
                uid = getattr(media, "user_id", None) or None
            if uid is None:
                if fwd is not None:
                    raise PickError("این شخص در تنظیمات تلگرامش جلوی نمایش «فوروارد از» را گرفته و آیدی‌اش پیدا نمی‌شود.")
                return None, ""
            return uid, await self._best_label(uid)
        uid = getattr(r, "sender_id", None)
        if not isinstance(uid, int) or uid <= 0 or uid in SERVICE_SENDERS:
            raise PickError("این پیام از طرف یک کاربر عادی نیست (کانال یا ادمینِ «ناشناس» است).")
        return uid, await self._best_label(uid, r)

    # --- bot admins: people who may type «!فعال 30» (only the owner appoints them)
    def _admin_howto(self) -> str:
        return ("ساده‌ترین راه: داخل گروه روی یکی از پیام‌های آن شخص ریپلای کن و بنویس: !ادمین\n"
                "یا آیدی عددی‌اش را بده: /addadmin 123456789\n"
                "راهنمای کامل: /help ادمین")

    def _new_claim(self) -> str:
        code = f"{secrets.randbelow(10 ** 6):06d}"
        self._claim = (code, time.monotonic() + CLAIM_TTL)
        self._claim_fails = []
        return code

    async def _o_addadmin(self, event, cmd) -> str:
        try:
            uid, label = await self._pick_user(event, cmd)
        except PickError as e:
            return f"❌ {e}\n{self._admin_howto()}"
        if uid is None:
            if not event.is_private:
                return "روی پیامِ آن شخص ریپلای کن و فقط بنویس: !ادمین"
            code = self._new_claim()
            return (
                "برای ساختن «ادمین ربات» یکی از این راه‌ها را برو:\n\n"
                "۱) با کد (ساده): کد را خصوصی به آن شخص بده تا فقط در پیوی همین اکانت بفرستد (نه داخل گروه):\n"
                f"!پذیرش {code}\n"
                "این کد ۳۰ دقیقه اعتبار دارد و فقط یک‌بار کار می‌کند. اگر در گروه فرستاده شود، برای امنیت باطل می‌شود.\n\n"
                "۲) با ریپلای: داخل گروه روی یکی از پیام‌های او ریپلای کن و بنویس: !ادمین\n\n"
                "۳) با آیدی: /addadmin 123456789   یا   /addadmin @username\n\n"
                "راهنمای کامل: /help ادمین")
        if uid == self.cfg.owner_id:
            return "مالک ربات خودش دسترسی کامل دارد."
        if self.me is not None and uid == self.me.id:
            return "این خودِ اکانت ربات است؛ لازم نیست ادمین شود."
        new = self.state.add_admin(uid, label)
        return (f"✅ {label or uid} ({uid}) {'ادمین ربات شد' if new else 'از قبل ادمین ربات بود'}.\n"
                "حالا او داخل گروه‌هایی که اکانت ربات عضوشان است می‌تواند بنویسد: !فعال 30")

    async def _claim_code(self, event, cmd: Command, sender: Optional[int]) -> bool:
        """Somebody types «!پذیرش 123456». With the code the owner handed out (valid 30 minutes,
        one use) he becomes a bot admin. True = it worked."""
        now = time.monotonic()
        claim = self._claim
        if claim is None or sender is None or sender <= 0 or sender in SERVICE_SENDERS:
            return False                                  # no code was handed out: an ordinary message
        if now > claim[1]:
            self._claim = None
            return False
        if self._level(sender) is not None or now < self._claim_lock_until:
            return False
        given = cmd.args[0] if cmd.args else ""
        if not event.is_private:
            # A claim code posted in a group is visible to every member. If the
            # correct code is exposed there, revoke it rather than let someone
            # else race the intended recipient to become a bot admin.
            if hmac.compare_digest(given.encode("utf-8"), claim[0].encode("utf-8")):
                self._claim = None
                self._claim_fails = []
                await self._reply(
                    event,
                    "⚠️ این کد در گروه دیده می‌شود و برای امنیت باطل شد. از مالک کد تازه بگیر و آن را فقط در پیوی همین اکانت بفرست.",
                )
                self._spawn(self.notify_owner(
                    f"⚠️ کد یک‌بارمصرف ادمین‌شدن در گروه {event.chat_id} منتشر شد و باطل شد. "
                    "در صورت نیاز، کد تازه را فقط خصوصی به فرد موردنظر بده."
                ))
                return True
            return False
        if not hmac.compare_digest(given.encode("utf-8"), claim[0].encode("utf-8")):
            self._claim_fails = [t for t in self._claim_fails if now - t < CLAIM_FAIL_WINDOW] + [now]
            if len(self._claim_fails) >= CLAIM_MAX_FAILS:       # somebody is guessing
                self._claim = None
                self._claim_fails = []
                self._claim_lock_until = now + CLAIM_FAIL_WINDOW
                self._spawn(self.notify_owner(
                    "⚠️ چند بار کدِ اشتباه برای «ادمین شدن» فرستاده شد؛ کد باطل شد و تا ۱۰ دقیقه کدی پذیرفته نمی‌شود. "
                    "اگر لازم است، بعداً دوباره /addadmin بزن."))
            elif self._allow(("claim-fail", sender), 20):
                await self._reply(event, "❌ کد درست نیست یا منقضی شده. از مالک ربات یک کد تازه بگیر.")
            return False
        self._claim = None
        self._claim_fails = []
        label = ""
        try:
            label = self._label(await event.get_sender())
        except Exception:
            pass
        self.state.add_admin(sender, label)
        await self._reply(event, "✅ تو حالا ادمین ربات هستی.\n"
                                 "داخل هر گروهی که اکانت ربات عضوش است بنویس: !فعال 30   (برای همیشه: !فعال دائم)")
        self._spawn(self.notify_owner(f"✅ {label or sender} ({sender}) با کدِ شما ادمین ربات شد."))
        return True

    async def _o_rmadmin(self, event, cmd) -> str:
        tok = cmd.raw[0].lstrip("@").lower() if cmd.raw else ""
        uid = None
        if tok:
            for k, label in self.state.admins.items():
                if label.lstrip("@").lower() == tok:
                    uid = k
        if uid is None:
            try:
                uid, _ = await self._pick_user(event, cmd)
            except PickError as e:
                return f"❌ {e}\nآیدی عددی‌اش را بنویس: /rmadmin 123456789  (فهرست: /admins)"
        if uid is None:
            return ("فرمت: /rmadmin 123456789  (یا @username)\n"
                    "داخل گروه: روی پیام او ریپلای کن و بنویس !حذف‌ادمین")
        return "✅ ادمین حذف شد." if self.state.remove_admin(uid) else "این کاربر ادمین ربات نبود."

    async def _o_admins(self, event, cmd) -> str:
        if not self.state.admins:
            return "هنوز ادمینی برای ربات ثبت نشده.\nساختن: /addadmin   (راهنما: /help ادمین)"
        return ("ادمین‌های ربات (این‌ها می‌توانند !فعال 30 بزنند):\n"
                + "\n".join(f"• {lbl or '-'} ({uid})" for uid, lbl in self.state.admins.items()))
