"""GroupGuard - the Telethon part: receives events and acts on them."""
from __future__ import annotations

import asyncio
import functools
import logging
import re
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from telethon import events, utils
from telethon.tl import types

import texts
from commands import GROUP_COMMANDS, GROUP_ONLY, Command, norm, parse, parse_days, parse_switch
from rules import FloodTracker, detect_ad
from state import FEATURES, State

log = logging.getLogger("groupguard")

MAX_DAYS = 3650

# Telegram's own service accounts (the automatic "linked channel" forwards in a
# discussion group, anonymous-admin posts, "send as channel" posts). Never touch them.
SERVICE_SENDERS = frozenset({777000, 1087968824, 136817688})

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


class GroupGuard:
    def __init__(self, cfg, client, state: State, store, health):
        self.cfg = cfg
        self.client = client
        self.state = state
        self.store = store
        self.health = health
        self.me = None
        self.queue: asyncio.Queue = asyncio.Queue()
        self.flood = FloodTracker(cfg.flood_max, cfg.flood_window, cfg.spam_repeat, cfg.spam_window)
        self._dirty = asyncio.Event()
        state.on_change = self._dirty.set
        self._bg = set()
        self._perm_cache: Dict[Tuple[int, int], Tuple[float, Tuple[bool, bool]]] = {}
        self._throttles: Dict[tuple, float] = {}
        self._seen = deque(maxlen=1000)
        self._seen_set = set()
        self._owner_handlers = {
            "help": self._o_help,
            "status": self._o_status,
            "groups": self._o_groups,
            "addadmin": self._o_addadmin,
            "rmadmin": self._o_rmadmin,
            "admins": self._o_admins,
            "addsrc": lambda e, c: self._o_chan_add(e, c, "src"),
            "rmsrc": lambda e, c: self._o_chan_rm(e, c, "src"),
            "srcs": lambda e, c: self._o_chan_list(e, c, "src"),
            "adddst": lambda e, c: self._o_chan_add(e, c, "dst"),
            "rmdst": lambda e, c: self._o_chan_rm(e, c, "dst"),
            "dsts": lambda e, c: self._o_chan_list(e, c, "dst"),
            "addbot": self._o_addbot,
            "rmbot": self._o_rmbot,
            "bots": self._o_bots,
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
        for coro in (self._worker(), self._saver(), self._maintenance()):
            self._spawn(coro)
        # a quiet "I am up" message: proves to the owner that the login works
        self._spawn(self.notify_owner("🟢 ربات آنلاین شد. برای راهنما بنویس: /help", silent=True))

    async def shutdown(self) -> None:
        for t in list(self._bg):
            t.cancel()
        await asyncio.gather(*list(self._bg), return_exceptions=True)
        if self._dirty.is_set():
            try:
                await asyncio.wait_for(self.store.save(self.state.to_json()), 10)
                self._dirty.clear()
            except Exception as e:
                log.warning("final state save failed: %s", e)

    def _spawn(self, coro) -> None:
        t = asyncio.ensure_future(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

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
                self.flood.sweep()
                now = time.monotonic()
                self._perm_cache = {k: v for k, v in self._perm_cache.items() if v[0] > now}
                self._throttles = {k: v for k, v in self._throttles.items() if v > now}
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

    async def _reply(self, event, text: str) -> None:
        try:
            for part in texts.chunk(text):
                await event.reply(part)
        except Exception as e:
            log.warning("reply failed: %s", e)

    async def notify_owner(self, text: str, silent: bool = False) -> None:
        try:
            await self.client.send_message(self.cfg.owner_id, text, silent=silent or None)
        except Exception as e:
            log.warning("could not message the owner: %s", e)

    async def _notice(self, chat_id: int, text: str, md: bool = False, keep: bool = False) -> None:
        """Short message in a group that deletes itself after NOTICE_TTL seconds."""
        if not keep and self.cfg.notice_ttl <= 0:
            return
        try:
            m = await self.client.send_message(chat_id, text, parse_mode="md" if md else None)
        except Exception as e:
            log.debug("notice failed in %s: %s", chat_id, e)
            return
        if not keep:
            self._spawn(self._delete_later(m, self.cfg.notice_ttl))

    async def _delete_later(self, message, seconds: int) -> None:
        await asyncio.sleep(seconds)
        try:
            await message.delete()
        except Exception:
            pass

    async def _mention(self, event, uid: int) -> str:
        name = "کاربر"
        try:
            s = await event.get_sender()
            name = getattr(s, "first_name", None) or getattr(s, "title", None) or name
        except Exception:
            pass
        name = re.sub(r"[\[\]()*_`~]", "", name).strip() or "کاربر"
        return f"[{name}](tg://user?id={uid})"

    async def _perm(self, chat_id: int, uid: int) -> Optional[Tuple[bool, bool]]:
        """(is_admin, is_creator) of a user in a chat, cached for 5 minutes.
        None if it could not be found out."""
        key = (chat_id, uid)
        now = time.monotonic()
        hit = self._perm_cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
        try:
            p = await self.client.get_permissions(chat_id, uid)
        except Exception as e:
            log.debug("get_permissions(%s, %s) failed: %s", chat_id, uid, e)
            return None
        val = (bool(p and p.is_admin), bool(p and p.is_creator))
        self._perm_cache[key] = (now + 300, val)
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
        if not r["delete"]:
            missing.append("«حذف پیام‌ها»")
        if g.get("flood") and not r["ban"]:
            missing.append("«محدود کردن کاربران»")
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

    async def _delete(self, chat_id: int, ids: List[int]) -> bool:
        try:
            await self.client.delete_messages(chat_id, ids)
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
        if await self._kind(event) == "group":
            await self._group(event, edited=True)

    @safe
    async def on_album(self, event) -> None:
        msgs = list(event.messages)
        if not msgs or msgs[0].out:
            return
        kind = await self._kind(event)
        if kind == "private" and msgs[0].sender_id in self.state.bots:
            self._enqueue("publish", event.chat_id, msgs)
        elif kind == "channel" and event.chat_id in self.state.sources:
            self._enqueue("mirror", event.chat_id, msgs)

    @safe
    async def on_chat_action(self, event) -> None:
        """Delete the 'X joined / X left' service messages."""
        if not (event.user_joined or event.user_added or event.user_left or event.user_kicked):
            return
        if event.action_message is None or event.is_private:
            return
        chat_id = event.chat_id
        if self.state.feature_on(chat_id, "service"):
            await self._delete(chat_id, [event.action_message.id])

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
            if event.grouped_id:
                return  # albums are handled by on_album
            self._enqueue("publish", event.chat_id, [event.message])

    async def _owner_private(self, event) -> None:
        cmd = parse(event.raw_text)
        if cmd is None:
            return
        if cmd.name in GROUP_ONLY:
            await self._reply(event, "این دستور را داخل خود گروه بنویس.")
            return
        handler = self._owner_handlers.get(cmd.name)
        if handler is None:
            return
        try:
            text = await handler(event, cmd)
        except Exception as e:
            log.exception("owner command %s failed", cmd.name)
            text = f"⚠️ خطا: {type(e).__name__}: {e}"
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
        if cmd is not None and cmd.name in GROUP_COMMANDS:
            if await self._group_command(event, cmd, sender):
                return  # a command from someone who may give it
            # anybody else typing "!on" is an ordinary member: the normal rules apply

        # ---- security rules (only in active groups, never for our own messages)
        if event.out or sender is None or sender <= 0 or sender in SERVICE_SENDERS:
            return
        if not self.state.is_active(chat_id):
            return
        g = self.state.group(chat_id)
        if not (g["links"] or g["flood"]) or self._exempt(sender):
            return
        msg = event.message
        text = msg.message or ""

        if g["links"] and self._ad_reason(msg, text):
            if await self._is_group_admin(chat_id, sender) is not False:
                return  # a group admin (or we could not tell): leave it alone
            if await self._delete(chat_id, [msg.id]) and self._allow(("ad-notice", chat_id, sender), 60):
                who = await self._mention(event, sender)
                await self._notice(chat_id, f"🚫 {who} ارسال لینک و تبلیغ در این گروه ممنوع است.", md=True)
            return

        if g["flood"] and not edited:
            hit = self.flood.hit(chat_id, sender, msg.id, text)
            if hit and await self._is_group_admin(chat_id, sender) is False:
                await self._punish_flood(event, sender, hit[0], hit[1])

    def _ad_reason(self, msg, text: str) -> Optional[str]:
        names = [type(e).__name__ for e in (msg.entities or [])]
        fwd = getattr(msg, "fwd_from", None)
        from_channel = bool(fwd and isinstance(getattr(fwd, "from_id", None), types.PeerChannel))
        return detect_ad(text, names, from_channel, self.cfg.ad_rules)

    async def _punish_flood(self, event, uid: int, kind: str, ids: List[int]) -> None:
        chat_id = event.chat_id
        await self._delete(chat_id, ids)
        muted = await self._mute(chat_id, uid, self.cfg.mute_minutes)
        if not self._allow(("flood-notice", chat_id, uid), 30):
            return
        who = await self._mention(event, uid)
        what = "ارسال پیام تکراری" if kind == "spam" else "ارسال پیاپی پیام"
        if muted:
            text = f"🔇 {who} به‌دلیل {what}، {self.cfg.mute_minutes} دقیقه محدود شد."
        else:
            text = f"🚫 {who} {what} در این گروه ممنوع است."
        await self._notice(chat_id, text, md=True)

    # ------------------------------------------------------------ group commands
    async def _group_command(self, event, cmd: Command, sender: Optional[int]) -> bool:
        """Answer a command typed in a group. Returns True if it came from
        someone who may give it, False if it should be treated like any message."""
        chat_id = event.chat_id
        level = self._level(sender)
        if level is None:
            if sender is None or sender <= 0:
                return False
            if not self._allow(("lookup", chat_id), 2):
                return False
            perm = await self._perm(chat_id, sender)
            if not (perm and perm[1]):
                return False  # not the group's real owner: stay silent
            level = "creator"

        if cmd.name == "help":
            text = texts.HELP_GROUP
        elif cmd.name in ("on", "off"):
            if level == "creator":
                text = "فعال/غیرفعال کردن ربات فقط با مالک ربات یا ادمین‌های ربات است."
            elif cmd.name == "on":
                text = await self._g_on(event, cmd, sender)
            else:
                text = self._g_off(chat_id)
        elif cmd.name == "status":
            text = await self._status_text(chat_id)
        else:
            text = await self._g_feature(event, cmd, level)
        await self._reply(event, text)
        return True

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

    def _g_off(self, chat_id: int) -> str:
        if self.state.deactivate(chat_id):
            return "⛔️ فعالیت ربات در این گروه متوقف شد."
        return "ربات در این گروه از قبل غیرفعال بود."

    async def _g_feature(self, event, cmd: Command, level: str) -> str:
        chat_id = event.chat_id
        feat = {"links": "links", "flood": "flood", "service": "service"}[cmd.name]
        label = texts.FEATURE_LABELS[feat]
        word = texts.FEATURE_COMMANDS[feat]
        active = self.state.is_active(chat_id)
        if level == "creator" and not active:
            return "⛔️ ربات در این گروه فعال نیست. برای فعال‌سازی با مالک ربات هماهنگ کنید."
        g = self.state.group(chat_id)
        current = bool(g and g[feat])
        sw = parse_switch(cmd.args[0]) if cmd.args else None
        if sw is None:
            state_txt = "✅ روشن" if current else "⛔️ خاموش"
            return f"{label}: {state_txt}\nبرای تغییر: !{word} روشن  یا  !{word} خاموش"
        self.state.set_feature(chat_id, feat, sw, await self._chat_title(event))
        text = f"{'✅' if sw else '⛔️'} {label} {'روشن' if sw else 'خاموش'} شد."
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

    async def _status_text(self, chat_id: int) -> str:
        g = self.state.group(chat_id) or {}
        lines = ["📊 وضعیت ربات در این گروه", self._active_line(chat_id)]
        for f in FEATURES:
            lines.append(f"• {texts.FEATURE_LABELS[f]}: {'✅ روشن' if g.get(f) else '⛔️ خاموش'}")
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
        return texts.HELP_OWNER

    async def _o_status(self, event, cmd) -> str:
        s = self.state
        active = sum(1 for c in s.groups if s.is_active(c))
        return (
            "✅ ربات آنلاین است\n"
            f"• گروه‌های فعال: {active} از {len(s.groups)}\n"
            f"• ادمین‌های ربات: {len(s.admins)}\n"
            f"• کانال‌های مبدأ: {len(s.sources)} | مقصد: {len(s.targets)}\n"
            f"• ربات‌های مجاز: {len(s.bots)}\n"
            f"• صف ارسال: {self.queue.qsize()}"
        )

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
            flags = " ".join(f"{texts.FEATURE_COMMANDS[f]}{'✔' if g[f] else '✘'}" for f in FEATURES)
            lines.append(f"{g.get('title') or '؟'} ({cid})\n   {st} | {flags}")
        if len(rows) > 60:
            lines.append(f"… و {len(rows) - 60} گروه دیگر")
        return "\n".join(lines)

    # --- users (admins) / robots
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

    async def _pick_user(self, event, cmd: Command) -> Tuple[Optional[int], str]:
        """User id from a numeric id, an @username, or a reply to a message
        that was forwarded from that user."""
        if not cmd.raw and event.is_reply:
            r = await event.get_reply_message()
            fid = getattr(getattr(r, "fwd_from", None), "from_id", None)
            if isinstance(fid, types.PeerUser):
                try:
                    return fid.user_id, self._label(await self.client.get_entity(fid.user_id))
                except Exception:
                    return fid.user_id, ""
            return None, ""
        if not cmd.raw:
            return None, ""
        tok = norm(cmd.raw[0])
        if re.fullmatch(r"\d{3,}", tok):
            return int(tok), ""
        ent = await self._resolve_entity(cmd.raw[0])
        if not isinstance(ent, types.User):
            raise ValueError("این یک کاربر نیست")
        return ent.id, self._label(ent)

    async def _o_addadmin(self, event, cmd) -> str:
        uid, label = await self._pick_user(event, cmd)
        if uid is None:
            return "فرمت: /addadmin 123456789  (یا @username، یا ریپلای روی پیام کاربر)"
        if uid == self.cfg.owner_id:
            return "مالک ربات خودش دسترسی کامل دارد."
        new = self.state.add_admin(uid, label)
        return f"✅ ادمین ربات {'اضافه شد' if new else 'از قبل بود'}: {label or uid} ({uid})"

    async def _o_rmadmin(self, event, cmd) -> str:
        tok = cmd.raw[0].lstrip("@").lower() if cmd.raw else ""
        uid = None
        if tok:
            for k, label in self.state.admins.items():
                if label.lstrip("@").lower() == tok:
                    uid = k
        if uid is None:
            uid, _ = await self._pick_user(event, cmd)
        if uid is None:
            return "فرمت: /rmadmin 123456789  (یا @username، یا ریپلای)"
        return "✅ ادمین حذف شد." if self.state.remove_admin(uid) else "این کاربر ادمین ربات نبود."

    async def _o_admins(self, event, cmd) -> str:
        if not self.state.admins:
            return "هنوز ادمینی برای ربات ثبت نشده. /addadmin"
        return "ادمین‌های ربات:\n" + "\n".join(f"• {lbl or '-'} ({uid})" for uid, lbl in self.state.admins.items())

    async def _o_addbot(self, event, cmd) -> str:
        if not cmd.raw:
            return "فرمت: /addbot @username_of_bot"
        try:
            ent = await self._resolve_entity(cmd.raw[0])
        except Exception as e:
            return f"❌ پیدا نشد ({e})."
        if not (isinstance(ent, types.User) and ent.bot):
            return "❌ این یوزر یک ربات نیست."
        new = self.state.add_bot(ent.id, self._label(ent))
        return (
            f"✅ ربات مجاز {'اضافه شد' if new else 'از قبل بود'}: {self._label(ent)} ({ent.id})\n"
            "ℹ️ از همین اکانت یک‌بار روی آن ربات Start بزن، وگرنه ربات نمی‌تواند به این اکانت پیام بدهد."
        )

    async def _o_rmbot(self, event, cmd) -> str:
        if not cmd.raw:
            return "فرمت: /rmbot @username_of_bot"
        tok = cmd.raw[0].lstrip("@").lower()
        uid = None
        if re.fullmatch(r"\d+", norm(tok)):
            uid = int(norm(tok))
        else:
            for k, label in self.state.bots.items():
                if label.lstrip("@").lower() == tok:
                    uid = k
        if uid is None:
            return "این ربات در فهرست نیست. /bots"
        return "✅ ربات حذف شد." if self.state.remove_bot(uid) else "این ربات در فهرست نیست."

    async def _o_bots(self, event, cmd) -> str:
        if not self.state.bots:
            return "هنوز رباتی مجاز نشده. /addbot @bot"
        return "ربات‌های مجاز:\n" + "\n".join(f"• {lbl or '-'} ({uid})" for uid, lbl in self.state.bots.items())

    # --- channels
    @staticmethod
    def _chan_label(cid: int, info: dict) -> str:
        who = "@" + info["username"] if info.get("username") else str(cid)
        return f"{info.get('title') or '؟'} ({who})"

    def _find_channel(self, store: Dict[int, dict], token: str) -> Optional[int]:
        t = re.sub(r"^(?:https?://)?(?:t|telegram)\.me/", "", token.strip(), flags=re.I).lstrip("@").lower()
        if re.fullmatch(r"-?\d+", norm(t)):
            n = int(norm(t))
            for cand in (n, int("-100" + str(n)) if n > 0 else n):
                if cand in store:
                    return cand
        for cid, info in store.items():
            if (info.get("username") or "").lower() == t:
                return cid
        return None

    async def _channel_from_forward(self, event):
        """The channel a replied-to forwarded post came from, or None."""
        if not event.is_reply:
            return None
        r = await event.get_reply_message()
        fid = getattr(getattr(r, "fwd_from", None), "from_id", None)
        if isinstance(fid, types.PeerChannel):
            return await self._resolve_entity(str(utils.get_peer_id(fid)))
        return None

    async def _o_chan_add(self, event, cmd: Command, kind: str) -> str:
        if not cmd.raw and not event.is_reply:
            return (f"فرمت: /{cmd.name} @channel  (یا لینک t.me/... یا آیدی عددی)\n"
                    "برای کانال خصوصی: یک پیام از آن کانال را برای من فوروارد کن، روی آن ریپلای کن و "
                    f"فقط /{cmd.name} بنویس.")
        try:
            ent = await (self._resolve_entity(cmd.raw[0]) if cmd.raw else self._channel_from_forward(event))
        except Exception as e:
            return ("❌ کانال پیدا نشد (" + str(e) + ").\nمطمئن شو اکانت ربات عضو آن کانال است، "
                    "یا به‌جای @username آیدی عددی (مثل -1001234567890) بفرست.")
        if ent is None:
            return "❌ روی یک پیامِ فوروارد‌شده از یک کانال ریپلای کن، یا @username / آیدی کانال را بنویس."
        if not (isinstance(ent, types.Channel) and getattr(ent, "broadcast", False)):
            return "❌ این یک «کانال» نیست (گروه یا کاربر است)."
        cid = utils.get_peer_id(ent)
        info = {"title": ent.title, "username": ent.username, "hash": ent.access_hash}
        res = (self.state.add_source if kind == "src" else self.state.add_target)(cid, info)
        label = self._chan_label(cid, info)
        if res == "conflict":
            return "❌ این کانال در فهرست دیگر (مبدأ/مقصد) است؛ یک کانال نمی‌تواند هم مبدأ باشد هم مقصد."
        role = "مبدأ" if kind == "src" else "مقصد"
        text = f"✅ کانال {role} {'قبلاً ثبت شده بود' if res == 'exists' else 'اضافه شد'}: {label}"
        if kind == "dst":
            try:
                p = await self.client.get_permissions(cid, self.me.id)
            except Exception:
                p = None
            if p is None or not p.is_admin or getattr(p, "post_messages", True) is False:
                text += "\n⚠️ من در این کانال ادمین با دسترسی «ارسال پیام» نیستم؛ بدون آن نمی‌توانم در آن منتشر کنم."
        else:
            text += "\nℹ️ اکانت ربات باید عضو این کانال باشد تا پیام‌هایش را ببیند."
        return text

    async def _o_chan_rm(self, event, cmd: Command, kind: str) -> str:
        if not cmd.raw:
            return f"فرمت: /{cmd.name} @channel  (یا آیدی عددی)"
        store = self.state.sources if kind == "src" else self.state.targets
        cid = self._find_channel(store, cmd.raw[0])
        if cid is None:
            return "این کانال در فهرست نیست."
        label = self._chan_label(cid, store[cid])
        (self.state.remove_source if kind == "src" else self.state.remove_target)(cid)
        return f"✅ حذف شد: {label}"

    async def _o_chan_list(self, event, cmd: Command, kind: str) -> str:
        store = self.state.sources if kind == "src" else self.state.targets
        role = "مبدأ (فوروارد از آن‌ها)" if kind == "src" else "مقصد (فوروارد/انتشار در آن‌ها)"
        if not store:
            return f"هنوز کانال {role} تعریف نشده.\n/add{'src' if kind == 'src' else 'dst'} @channel"
        return f"کانال‌های {role}:\n" + "\n".join(f"• {self._chan_label(c, i)}" for c, i in store.items())

    # ============================================================ forward queue
    def _enqueue(self, kind: str, chat_id: int, msgs: list) -> None:
        if not msgs:
            return
        key = (chat_id, msgs[0].id)
        if key in self._seen_set:
            return  # already queued (duplicate delivery)
        if len(self._seen) == self._seen.maxlen:
            self._seen_set.discard(self._seen[0])
        self._seen.append(key)
        self._seen_set.add(key)
        if self.queue.qsize() >= 500:
            log.warning("forward queue is full, dropping a message")
            return
        self.queue.put_nowait((kind, chat_id, msgs))

    async def _worker(self) -> None:
        while True:
            kind, chat_id, msgs = await self.queue.get()
            try:
                await self._deliver(kind, chat_id, msgs)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("delivery failed")
            finally:
                self.queue.task_done()

    async def _deliver(self, kind: str, chat_id: int, msgs: list) -> None:
        targets = dict(self.state.targets)
        if not targets:
            if self._allow(("no-targets",), 3600):
                await self.notify_owner("⚠️ پیامی آمد که باید منتشر شود، ولی هیچ کانال مقصدی تعریف نشده. /adddst @channel")
            return
        # "publish" = post the bot's text as ours (no 'forwarded from' header)
        hide = True if kind == "publish" else self.cfg.hide_source
        failures = []
        for cid, info in targets.items():
            if cid == chat_id:
                continue
            peer = await self._peer_for(cid, info)
            if peer is None:
                failures.append(f"{self._chan_label(cid, info)}: کانال پیدا نشد")
                continue
            try:
                await self._forward(peer, msgs, hide)
            except Exception as e:
                log.warning("forward to %s failed: %s", cid, type(e).__name__)
                failures.append(f"{self._chan_label(cid, info)}: {type(e).__name__}")
        if failures and self._allow(("fwd-fail", kind), 600):
            await self.notify_owner("⚠️ ارسال به بعضی کانال‌ها انجام نشد:\n" + "\n".join(failures)
                                    + "\n(ادمین بودن اکانت ربات و دسترسی «ارسال پیام» را بررسی کن.)")

    async def _peer_for(self, cid: int, info: dict):
        try:
            return await self.client.get_input_entity(cid)
        except Exception:
            h = info.get("hash")
            if h:
                real_id, _ = utils.resolve_id(cid)
                return types.InputPeerChannel(real_id, h)
            return None

    async def _forward(self, peer, msgs: list, hide: bool) -> None:
        kwargs = {"drop_author": True} if hide else {}
        for attempt in (1, 2):
            try:
                await self.client.forward_messages(peer, msgs, **kwargs)
                return
            except Exception as e:
                if type(e).__name__ == "FloodWaitError" and attempt == 1:
                    await asyncio.sleep(int(getattr(e, "seconds", 30)) + 1)
                    continue
                raise
