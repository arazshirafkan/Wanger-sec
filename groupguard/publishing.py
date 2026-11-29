"""Channels and robots: forwarding / publishing posts to the destination channels.

Mixed into GroupGuard (see bot.py). Besides the queue and the delivery it holds
the owner's commands about channels, robots and the publishing rules.
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import time
from collections import deque
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from telethon import utils
from telethon.tl import types

import texts
from commands import Command, norm, parse_days, parse_switch
from common import log, media_kind
from rewrite import rewrite
from state import DEFAULT_CAT, cat_key, chan_cats, clean_cats

QUEUE_LIMIT = 500
MAX_CHANNELS_PER_COMMAND = 10
MAX_CATS = 5
MAX_CAT_NAME = 30
# a word that points at a channel (an @username, a t.me link or a long number) - anything else is a category name
_CHAN_TOKEN_RE = re.compile(r"^(?:@|(?:https?://)?(?:t|telegram)\.me/|-?\d{5,}$)", re.I)
# words that already mean something in /botdst, so they cannot be category names
RESERVED_CATS = frozenset({"all", "none", "off", "همه", "هیچ", "خاموش"})


class PublishingMixin:
    # ----------------------------------------------------------------- set-up
    def _init_publishing(self) -> None:
        self.queue: asyncio.Queue = asyncio.Queue()
        self._seen = deque(maxlen=1000)               # (chat, message id) already queued
        self._seen_set = set()
        self._recent: Dict[Tuple[int, str], float] = {}   # (destination, post fingerprint) -> time posted
        self._bot_day: Dict[int, list] = {}           # bot id -> [day, posts today]

    def _publishing_handlers(self) -> dict:
        return {
            "addsrc": lambda e, c: self._o_chan_add(e, c, "src"),
            "rmsrc": lambda e, c: self._o_chan_rm(e, c, "src"),
            "srcs": lambda e, c: self._o_chan_list(e, c, "src"),
            "adddst": lambda e, c: self._o_chan_add(e, c, "dst"),
            "rmdst": lambda e, c: self._o_chan_rm(e, c, "dst"),
            "dsts": lambda e, c: self._o_chan_list(e, c, "dst"),
            "setcat": self._o_setcat,
            "routes": self._o_routes,
            "addbot": self._o_addbot,
            "rmbot": self._o_rmbot,
            "bots": self._o_bots,
            "botdst": self._o_botdst,
            "botcap": self._o_botcap,
            "pause": self._o_pause,
            "resume": self._o_resume,
            "dedup": self._o_dedup,
            "mode": self._o_mode,
            "addrep": self._o_addrep,
            "rmrep": self._o_rmrep,
            "reps": self._o_reps,
            "addstrip": self._o_addstrip,
            "rmstrip": self._o_rmstrip,
            "strips": self._o_strips,
            "checkdst": self._o_checkdst,
        }

    # ---------------------------------------------------------------- settings
    def _dedup_hours(self) -> int:
        v = self.state.settings.get("dedup_hours")
        return self.cfg.dedup_hours if v is None else int(v)

    def _copy_mode(self) -> str:
        return self.state.settings.get("copy_mode") or self.cfg.copy_mode

    @staticmethod
    def _today() -> str:
        return datetime.now(texts.TEHRAN).strftime("%Y-%m-%d")

    def _bot_label(self, uid: int) -> str:
        return self.state.bots.get(uid) or str(uid)

    def _bot_posts_today(self, uid: int) -> int:
        rec = self._bot_day.get(uid)
        return rec[1] if rec and rec[0] == self._today() else 0

    def _cap_ok(self, uid: int) -> bool:
        """Count one more post of this robot today; False if its daily limit is used up."""
        day = self._today()
        rec = self._bot_day.get(uid)
        if rec is None or rec[0] != day:
            rec = [day, 0]
            self._bot_day[uid] = rec
        cap = self.state.bot_cap(uid)
        if cap and rec[1] >= cap:
            if self._allow(("cap", uid), 3600):
                if self.state.bot_mode(uid) == "press":
                    note = (f"⛔️ دکمه‌زدن برای ربات {self._bot_label(uid)} به سقف روزانه ({cap} بار) رسید؛ "
                            "تا فردا دکمه‌ای از آن را نمی‌زنم. (برای تغییر: /botcap)")
                else:
                    note = (f"⛔️ ربات {self._bot_label(uid)} به سقف روزانه ({cap} پست) رسید؛ "
                            "پست‌های بعدی‌اش تا فردا منتشر نمی‌شود. (برای تغییر: /botcap)")
                self._spawn(self.notify_owner(note))
            return False
        rec[1] += 1
        return True

    def _paused_note(self) -> None:
        if self._allow(("paused-note",), 3600):
            self._spawn(self.notify_owner("⏸ انتشار متوقف است؛ پیام‌های رسیده منتشر نمی‌شوند. برای ادامه: /resume"))

    def _prune_publishing(self) -> None:
        horizon = time.time() - max(self._dedup_hours(), 1) * 3600
        self._recent = {k: v for k, v in self._recent.items() if v > horizon}
        today = self._today()
        self._bot_day = {k: v for k, v in self._bot_day.items() if v[0] == today}

    # ------------------------------------------------------------ forward queue
    def _enqueue(self, kind: str, chat_id: int, msgs: list) -> None:
        if not msgs:
            return
        if self.state.paused:
            self._paused_note()
            return
        key = (chat_id, msgs[0].id)
        if key in self._seen_set:
            return  # already queued (duplicate delivery)
        if len(self._seen) == self._seen.maxlen:
            self._seen_set.discard(self._seen[0])
        self._seen.append(key)
        self._seen_set.add(key)
        if self.queue.qsize() >= QUEUE_LIMIT:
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

    @staticmethod
    def _fingerprint(msgs: list) -> Optional[str]:
        """The same text + the same photo/file give the same fingerprint."""
        parts = []
        for m in msgs:
            text = " ".join((getattr(m, "message", "") or "").split()).lower()
            media = ""
            for attr in ("photo", "document"):
                obj = getattr(m, attr, None)
                if obj is not None:
                    media = f"{attr}:{getattr(obj, 'id', '')}"
                    break
            parts.append(f"{text}|{media}")
        if not any(p.strip("|") for p in parts):
            return None
        return hashlib.sha1("\n".join(parts).encode("utf-8")).hexdigest()

    def _is_recent(self, dst: int, fp: str) -> bool:
        hours = self._dedup_hours()
        if hours <= 0:
            return False
        t = self._recent.get((dst, fp))
        return t is not None and time.time() - t < hours * 3600

    def _remember(self, dst: int, fp: str) -> None:
        if self._dedup_hours() > 0:
            self._recent[(dst, fp)] = time.time()

    async def _deliver(self, kind: str, chat_id: int, msgs: list) -> None:
        if self.state.paused:
            self._paused_note()
            return
        # a robot's private chat has the robot's id as chat id
        bot_uid = chat_id if kind == "publish" else None
        if bot_uid is not None and self.state.bot_mode(bot_uid) == "press":
            return                       # the robot was switched to "press mode" while this post waited
        if bot_uid is None:
            src = self.state.sources.get(chat_id)
            if src is None:                      # it was removed from the sources while the post waited
                log.info("a post of %s is dropped: it is not a source channel any more", chat_id)
                return
            targets = self.state.source_targets(chat_id)       # the destinations of its category
            if not targets:
                if self._allow(("src-no-dst", chat_id), 3600):
                    cats = "، ".join(chan_cats(src))
                    await self.notify_owner(
                        f"⚠️ از کانال «{src.get('title') or chat_id}» پیامی آمد، ولی برای دستهٔ «{cats}» "
                        "هیچ کانال مقصدی تعریف نشده، پس منتشر نشد.\n"
                        f"اضافه‌کردن مقصد: /adddst @channel {chan_cats(src)[0]}\nمسیرها: /routes")
                return
        else:
            targets = self.state.bot_targets(bot_uid)
            if not targets:
                if self.state.bot_restricted(bot_uid):
                    if self._allow(("bot-no-dst", bot_uid), 3600):
                        await self.notify_owner(
                            f"⚠️ ربات {self._bot_label(bot_uid)} پیامی فرستاد، ولی هیچ مقصد مجازی ندارد. "
                            "(/botdst)")
                elif self._allow(("no-targets",), 3600):
                    await self.notify_owner(
                        "⚠️ پیامی آمد که باید منتشر شود، ولی هیچ کانال مقصدی تعریف نشده. /adddst @channel")
                return
        if bot_uid is not None and not self._cap_ok(bot_uid):
            return
        mode = self._copy_mode()
        # "publish" = post the bot's text as ours (no 'forwarded from' header)
        hide = True if kind == "publish" else self.cfg.hide_source
        fp = self._fingerprint(msgs)
        failures: List[str] = []
        for cid, info in targets.items():
            if cid == chat_id:
                continue
            if fp and self._is_recent(cid, fp):
                log.info("skipping a repeated post for %s", cid)
                continue
            peer = await self._peer_for(cid, info)
            if peer is None:
                self._note_failure(failures, cid, info, "invalid", "کانال پیدا نشد (آیدی یا دسترسی نامعتبر)")
                continue
            try:
                sent = await self._send(peer, msgs, hide, mode)
            except Exception as e:
                log.warning("forward to %s failed: %s", cid, type(e).__name__)
                key, why = await self._why(e, cid, info)
                self._note_failure(failures, cid, info, key, why)
                continue
            if sent and fp:
                self._remember(cid, fp)
        if failures:
            await self.notify_owner("⚠️ ارسال به بعضی کانال‌ها انجام نشد:\n" + "\n".join(failures)
                                    + "\nبعد از درست‌کردن، وضعیت دسترسی را ببین: /checkdst")

    def _note_failure(self, failures: List[str], cid: int, info: dict, key: str, why: str) -> None:
        """Remember a line for the owner's notice - but the same problem of the same channel is
        reported only once in 6 hours (it used to repeat with every post)."""
        if self._allow(("fwd-fail", cid, key), 6 * 3600):
            failures.append(f"• {self._chan_label(cid, info)}: {why}")

    # ------------------------------------------------ "may I post in that channel?"
    # errors Telegram gives when the account has no right to post in a channel
    _RIGHTS_FAILS = frozenset({"ChatAdminRequiredError", "ChatWriteForbiddenError", "ChatRestrictedError",
                               "ChannelPrivateError", "ChatForbiddenError", "UserBannedInChannelError"})
    # other known failures: exception name -> (key, explanation)
    _KNOWN_FAILS = {
        "FloodWaitError": ("flood", "تلگرام موقتاً سرعت ارسال را محدود کرد (بعد از چند دقیقه خودش درست می‌شود)."),
        "ChatForwardsRestrictedError": (
            "noforward", "کانال مبدأ «محدودیت فوروارد/ذخیره» دارد؛ این پست فقط در حالت کپی می‌رود (/mode copy)."),
        "MessageIdInvalidError": ("gone", "پیام اصلی دیگر وجود ندارد."),
        "ChannelInvalidError": ("invalid", "کانال پیدا نشد (آیدی یا دسترسی نامعتبر)."),
        "PeerIdInvalidError": ("invalid", "کانال پیدا نشد (آیدی یا دسترسی نامعتبر)."),
        "ScheduleTooMuchError": ("toomany", "در این کانال بیش از حد پیامِ زمان‌بندی‌شده هست (حداکثر ۱۰۰)."),
        "ScheduleDateTooLateError": ("late", "تلگرام این تاریخ را نپذیرفت (خیلی دور است)."),
        "ScheduleDateInvalidError": ("date", "تلگرام این زمانِ زمان‌بندی را نپذیرفت."),
        "TimeoutError": ("net", "مشکل شبکه؛ ربات دوباره تلاش می‌کند."),
        "ConnectionError": ("net", "مشکل شبکه؛ ربات دوباره تلاش می‌کند."),
        "OSError": ("net", "مشکل شبکه؛ ربات دوباره تلاش می‌کند."),
    }

    def _me_label(self) -> str:
        """The account that must be an admin, in words the owner can recognise."""
        me = self.me
        if me is None:
            return "اکانت ربات"
        name = (getattr(me, "first_name", None) or "").strip()
        user = getattr(me, "username", None)
        parts = [p for p in (name, "@" + user if user else "") if p]
        return "«" + " ".join(parts) + "»" if parts else f"اکانت {me.id}"

    async def _channel_access(self, ent, cid: int, info: Optional[dict] = None) -> Tuple[str, str]:
        """May this account post in the channel?  -> ("yes" | "no" | "unknown", reason in Persian).

        "no" is said only when Telegram really showed it: the account is not a member, not an admin, or an
        admin without «ارسال پیام». If the check itself fails (network, an id that cannot be found ...)
        the answer is "unknown" - never a false "you are not admin"."""
        # 1) the channel object itself tells our own rights (no extra request; always fresh from Telegram)
        if ent is not None and not getattr(ent, "min", False):
            if getattr(ent, "creator", False):
                return "yes", ""
            rights = getattr(ent, "admin_rights", None)
            if rights is not None:
                if getattr(rights, "post_messages", False):
                    return "yes", ""
                return "no", "ادمین هستم ولی دسترسی «ارسال پیام» (Post Messages) را ندارم"
            if getattr(ent, "left", False):
                return "no", "عضو این کانال نیستم"
        # 2) otherwise ask Telegram about this account in this channel
        targets: list = [cid]
        h = (info or {}).get("hash")
        if h:
            try:
                real_id, _ = utils.resolve_id(cid)
                targets.append(types.InputPeerChannel(real_id, h))
            except Exception:
                pass
        last: Optional[Exception] = None
        perm = None
        for target in targets:
            try:
                perm = await self.client.get_permissions(target, self.me.id)
                last = None
                break
            except Exception as e:
                name = type(e).__name__
                if name == "UserNotParticipantError":
                    return "no", "عضو این کانال نیستم"
                if name in ("ChannelPrivateError", "ChatForbiddenError"):
                    return "no", "به این کانال دسترسی ندارم (عضو نیستم یا بیرونم کرده‌اند)"
                if name == "UserBannedInChannelError":
                    return "no", "در این کانال بن شده‌ام"
                last = e
        if last is not None:
            return "unknown", type(last).__name__
        if perm is None:
            return "unknown", "پاسخی از تلگرام نیامد"
        if getattr(perm, "is_creator", False):
            return "yes", ""
        if not getattr(perm, "is_admin", False):
            return "no", "ادمین این کانال نیستم"
        if getattr(perm, "post_messages", None) is False:
            return "no", "ادمین هستم ولی دسترسی «ارسال پیام» (Post Messages) را ندارم"
        return "yes", ""

    async def _access_of(self, cid: int, info: dict) -> Tuple[str, str]:
        """The same, for a channel that is already stored."""
        ent = None
        try:
            ent = await self._resolve_entity(str(cid))
        except Exception:
            ent = None
        if ent is not None and not isinstance(ent, types.Channel):
            ent = None
        return await self._channel_access(ent, cid, info)

    async def _why(self, exc: Exception, cid: int, info: dict) -> Tuple[str, str]:
        """A sending error -> (short key, explanation in Persian). For "no rights" errors the
        rights are checked again, so the owner hears what is really wrong."""
        name = type(exc).__name__
        if name in self._RIGHTS_FAILS:
            verdict, why = await self._access_of(cid, info)
            me = self._me_label()
            if verdict == "no":
                return "rights", f"{why}. {me} را ادمین این کانال کن و دسترسی «ارسال پیام» را بده."
            if verdict == "yes":
                return "rights-odd", ("تلگرام گفت اجازه ندارم، ولی الان ادمینِ این کانال به نظر می‌رسم؛ "
                                      "اگر تازه ادمین شده‌ام چند دقیقه صبر کن و دوباره امتحان کن.")
            return "rights?", (f"احتمالاً ادمین با دسترسی «ارسال پیام» نیستم ({name}). "
                               f"مطمئن شو {me} در این کانال ادمین است.")
        known = self._KNOWN_FAILS.get(name)
        if known:
            return known
        return name, f"خطای تلگرام: {name}"

    async def _o_checkdst(self, event, cmd: Command) -> str:
        """Does the account really have the right to post in each destination / timer channel?"""
        chans: Dict[int, Tuple[dict, List[str]]] = {}
        for cid, info in self.state.targets.items():
            chans[cid] = (info, ["مقصد"])
        for sid, rec in self.state.schedules.items():
            if rec.get("chan") is None:
                continue
            entry = chans.setdefault(rec["chan"], (rec.get("info") or {}, []))
            entry[1].append(f"تایمر {sid}")
        if not chans:
            return "هنوز کانال مقصد یا تایمری ثبت نشده. /adddst @channel"
        lines = [f"🔎 دسترسی {self._me_label()} در کانال‌های ثبت‌شده:"]
        bad = 0
        for cid, (info, uses) in list(chans.items())[:20]:
            verdict, why = await self._access_of(cid, info)
            icon = {"yes": "✅", "no": "⚠️"}.get(verdict, "❓")
            if verdict == "yes":
                note = "می‌توانم پست بگذارم"
            elif verdict == "no":
                note, bad = why, bad + 1
            else:
                note = f"نتوانستم بررسی کنم ({why})"
            lines.append(f"{icon} {self._chan_label(cid, info)} [{'، '.join(uses)}] — {note}")
        if len(chans) > 20:
            lines.append(f"… و {len(chans) - 20} کانال دیگر")
        if bad:
            lines.append(f"\nبرای درست‌کردن: در تلگرام وارد تنظیمات آن کانال شو ← ادمین‌ها ← {self._me_label()} را ادمین کن "
                         "و «ارسال پیام‌ها» (Post Messages) را روشن بگذار. بعد دوباره /checkdst بزن.")
        return "\n".join(lines)

    async def _peer_for(self, cid: int, info: dict):
        try:
            return await self.client.get_input_entity(cid)
        except Exception:
            h = info.get("hash")
            if h:
                real_id, _ = utils.resolve_id(cid)
                return types.InputPeerChannel(real_id, h)
            return None

    async def _retry(self, call):
        """Run an API call; if Telegram says 'wait N seconds', wait once and try again."""
        for attempt in (1, 2):
            try:
                return await call()
            except Exception as e:
                if type(e).__name__ == "FloodWaitError" and attempt == 1:
                    await asyncio.sleep(int(getattr(e, "seconds", 30)) + 1)
                    continue
                raise

    async def _send(self, peer, msgs: list, hide: bool, mode: str) -> bool:
        """Put the post into one channel. True if something was posted."""
        if mode == "copy":
            return await self._send_copy(peer, msgs)
        await self._forward(peer, msgs, hide)
        return True

    async def _forward(self, peer, msgs: list, hide: bool) -> None:
        kwargs = {"drop_author": True} if hide else {}
        await self._retry(lambda: self.client.forward_messages(peer, msgs, **kwargs))

    @staticmethod
    def _sendable(entities: list) -> list:
        # a mention-by-id entity cannot be sent as it was received (it needs an
        # access hash); everything else can
        return [e for e in entities if type(e).__name__ != "MessageEntityMentionName"]

    async def _send_copy(self, peer, msgs: list) -> bool:
        """Send the post as a new message of ours (no 'forwarded from'), after
        the replace / strip rules have been applied to its text."""
        reps = [tuple(p) for p in self.state.rewrites]
        strips = list(self.state.strips)
        kinds = [media_kind(m) for m in msgs]
        if "other" in kinds:          # polls, locations ... cannot be copied: forward them plainly
            await self._forward(peer, msgs, True)
            return True
        if len(msgs) > 1:             # an album: the captions are rewritten, their formatting is lost
            files, captions = [], []
            for m in msgs:
                if media_kind(m) != "file":
                    await self._forward(peer, msgs, True)
                    return True
                cap, _ents, _changed = rewrite(m.message or "", [], reps, strips)
                files.append(m.media)
                captions.append(cap)
            await self._retry(lambda: self.client.send_file(peer, files, caption=captions))
            return True
        m = msgs[0]
        text, ents, _changed = rewrite(m.message or "", m.entities or [], reps, strips)
        ents = self._sendable(ents)
        if kinds[0] == "file":
            await self._retry(lambda: self.client.send_file(
                peer, m.media, caption=text, formatting_entities=ents or None))
            return True
        if not text.strip():
            return False              # nothing is left of this post
        await self._retry(lambda: self.client.send_message(
            peer, text, formatting_entities=ents or None, link_preview=(kinds[0] == "web")))
        return True

    # --------------------------------------------------------------- channels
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

    @staticmethod
    def _is_chan_token(tok: str) -> bool:
        return bool(_CHAN_TOKEN_RE.match(norm(tok)))

    def _split_chan_args(self, raw: List[str]) -> Tuple[List[str], List[str]]:
        """The words of a command -> (the ones that point at channels, the category names)."""
        chans = [t for t in raw if self._is_chan_token(t)]
        cats = [t for t in raw if not self._is_chan_token(t)]
        return chans, cats

    @staticmethod
    def _check_cats(cats: List[str]) -> Optional[str]:
        """An explanation if the category names are not acceptable, else None."""
        cleaned = clean_cats(cats)
        for name in cleaned:
            key = cat_key(name)
            if len(name) > MAX_CAT_NAME:
                return f"اسم دسته خیلی بلند است (حداکثر {MAX_CAT_NAME} حرف)."
            if key in RESERVED_CATS:
                return f"«{name}» اسم مجاز برای دسته نیست؛ یک اسم دیگر انتخاب کن."
            if re.fullmatch(r"-?\d+", key):
                return "اسم دسته نباید فقط عدد باشد."
        if len(cleaned) > MAX_CATS:
            return f"هر کانال حداکثر در {MAX_CATS} دسته می‌تواند باشد."
        return None

    @staticmethod
    def _cats_text(info: dict) -> str:
        return "، ".join(chan_cats(info))

    async def _o_chan_add(self, event, cmd: Command, kind: str) -> str:
        word = cmd.name
        chans, cats = self._split_chan_args(cmd.raw)
        if not chans and not event.is_reply:
            return (f"فرمت: /{word} @channel دسته   (دسته اختیاری است؛ یک کلمه)\n"
                    f"چند کانال با هم: /{word} @a @b @c دسته\n"
                    "کانال خصوصی: یک پیام از آن کانال را برای من فوروارد کن، روی آن ریپلای کن و "
                    f"فقط /{word} (و دسته) بنویس.\n"
                    "بدون دسته، کانال در دستهٔ «عمومی» می‌رود.  راهنما: /help فوروارد")
        err = self._check_cats(cats)
        if err:
            return "❌ " + err
        if len(chans) > MAX_CHANNELS_PER_COMMAND:
            return f"❌ در هر دستور حداکثر {MAX_CHANNELS_PER_COMMAND} کانال بنویس."
        role = "مبدأ" if kind == "src" else "مقصد"
        add = self.state.add_source if kind == "src" else self.state.add_target
        lines: List[str] = []
        failed = False
        many = len(chans) > 1
        for tok in (chans or [None]):
            try:
                ent = await (self._resolve_entity(tok) if tok else self._channel_from_forward(event))
            except Exception as e:
                failed = True
                lines.append(f"❌ {tok or 'کانال'}: پیدا نشد ({e}).")
                continue
            if ent is None:
                lines.append("❌ روی یک پیامِ فوروارد‌شده از یک کانال ریپلای کن، یا @username / آیدی کانال را بنویس.")
                continue
            if not (isinstance(ent, types.Channel) and getattr(ent, "broadcast", False)):
                lines.append(f"❌ {tok + ': ' if many else ''}این یک «کانال» نیست (گروه یا کاربر است).")
                continue
            cid = utils.get_peer_id(ent)
            info = {"title": ent.title, "username": ent.username, "hash": ent.access_hash}
            res = add(cid, info, cats or None)
            label = self._chan_label(cid, info)
            if res == "conflict":
                lines.append(f"❌ {label}: این کانال در فهرست دیگر (مبدأ/مقصد) است؛ "
                             "یک کانال نمی‌تواند هم مبدأ باشد هم مقصد.")
                continue
            stored = (self.state.sources if kind == "src" else self.state.targets)[cid]
            verb = {"exists": "قبلاً ثبت شده بود", "updated": "دسته‌اش تغییر کرد"}.get(res, "اضافه شد")
            lines.append(f"✅ کانال {role} {verb}: {label} — دسته: {self._cats_text(stored)}")
            if kind == "dst":
                verdict, why = await self._channel_access(ent, cid, info)
                if verdict == "yes":
                    lines.append("   ✅ دسترسی «ارسال پیام» در این کانال را دارم.")
                elif verdict == "no":
                    lines.append(f"⚠️ {why}؛ بدون آن نمی‌توانم در این کانال منتشر کنم.\n"
                                 f"   {self._me_label()} را ادمین کانال کن و «ارسال پیام‌ها» را بده؛ بعدش /checkdst بزن.")
                else:
                    lines.append(f"ℹ️ نتوانستم بررسی کنم که اجازهٔ ارسال دارم یا نه ({why}). "
                                 "اگر پستی منتقل نشد، /checkdst را بزن.")
        if failed:
            lines.append("مطمئن شو اکانت ربات عضو آن کانال است، "
                         "یا به‌جای @username آیدی عددی (مثل -1001234567890) بفرست.")
        if kind == "src" and any(ln.startswith("✅") for ln in lines):
            lines.append("ℹ️ اکانت ربات باید عضو این کانال‌ها باشد تا پیام‌هایشان را ببیند.")
        if any(ln.startswith("✅") for ln in lines):
            lines.append("مسیرها را ببین: /routes")
        return "\n".join(lines)

    async def _o_chan_rm(self, event, cmd: Command, kind: str) -> str:
        if not cmd.raw:
            return f"فرمت: /{cmd.name} @channel  (یا آیدی عددی؛ چند کانال: /{cmd.name} @a @b)"
        store = self.state.sources if kind == "src" else self.state.targets
        lines = []
        for tok in cmd.raw[:MAX_CHANNELS_PER_COMMAND]:
            cid = self._find_channel(store, tok)
            if cid is None:
                lines.append("این کانال در فهرست نیست." if len(cmd.raw) == 1 else f"در فهرست نیست: {tok}")
                continue
            label = self._chan_label(cid, store[cid])
            (self.state.remove_source if kind == "src" else self.state.remove_target)(cid)
            lines.append(f"✅ حذف شد: {label}")
        return "\n".join(lines)

    async def _o_chan_list(self, event, cmd: Command, kind: str) -> str:
        store = self.state.sources if kind == "src" else self.state.targets
        role = "مبدأ (فوروارد از آن‌ها)" if kind == "src" else "مقصد (فوروارد/انتشار در آن‌ها)"
        if not store:
            return f"هنوز کانال {role} تعریف نشده.\n/add{'src' if kind == 'src' else 'dst'} @channel دسته"
        lines = [f"کانال‌های {role}:"]
        lines += [f"• {self._chan_label(c, i)} — دسته: {self._cats_text(i)}" for c, i in store.items()]
        lines.append("(دیدن مسیرها: /routes   |   تغییر دسته: /setcat)")
        return "\n".join(lines)

    async def _o_setcat(self, event, cmd: Command) -> str:
        chans, cats = self._split_chan_args(cmd.raw)
        usage = ("فرمت: /setcat @channel دسته   ← دستهٔ یک کانال (مبدأ یا مقصد) را عوض می‌کند\n"
                 "چند دسته: /setcat @channel خبر ورزش   |   چند کانال: /setcat @a @b خبر\n"
                 "برگشت به حالت پیش‌فرض: /setcat @channel عمومی\nراهنما: /help فوروارد")
        if not cats or (not chans and not event.is_reply):
            return usage
        err = self._check_cats(cats)
        if err:
            return "❌ " + err
        if len(chans) > MAX_CHANNELS_PER_COMMAND:
            return f"❌ در هر دستور حداکثر {MAX_CHANNELS_PER_COMMAND} کانال بنویس."
        found: List[int] = []
        lines: List[str] = []
        if chans:
            for tok in chans:
                cid = self._find_channel(self.state.sources, tok)
                if cid is None:
                    cid = self._find_channel(self.state.targets, tok)
                if cid is None:
                    lines.append(f"❌ «{tok}» جزو کانال‌های ثبت‌شده نیست (اول با /addsrc یا /adddst اضافه‌اش کن).")
                else:
                    found.append(cid)
        else:
            try:
                ent = await self._channel_from_forward(event)
            except Exception as e:
                return f"❌ کانال پیدا نشد ({e})."
            cid = utils.get_peer_id(ent) if ent is not None else None
            if cid is None or (cid not in self.state.sources and cid not in self.state.targets):
                return "❌ این کانال هنوز ثبت نشده (اول با /addsrc یا /adddst اضافه‌اش کن)."
            found.append(cid)
        for cid in found:
            kind = self.state.set_cats(cid, cats)
            info = (self.state.sources if kind == "src" else self.state.targets)[cid]
            role = "مبدأ" if kind == "src" else "مقصد"
            lines.append(f"✅ کانال {role} {self._chan_label(cid, info)} ← دسته: {self._cats_text(info)}")
        if found:
            lines.append("مسیرها را ببین: /routes")
        return "\n".join(lines)

    def _names(self, ids: List[int], store: Dict[int, dict]) -> str:
        return "، ".join(self._chan_label(c, store[c]) for c in ids)

    async def _o_routes(self, event, cmd: Command) -> str:
        """Which channels feed which: every category with its sources and destinations,
        and where the robots publish. Problems are marked with ⚠️."""
        s = self.state
        if not s.sources and not s.targets and not s.bots:
            return ("هنوز هیچ کانال یا رباتی ثبت نشده.\n"
                    "شروع: /addsrc @کانال_مبدأ خبر   و   /adddst @کانال_مقصد خبر\n"
                    "راهنما: /help فوروارد")
        general = cat_key(DEFAULT_CAT)
        cats = sorted(s.categories().items(), key=lambda kv: (kv[0] == general, kv[1]["name"]))
        lines = ["🔀 مسیرهای فوروارد (هر پست فقط به مقصدهای هم‌دسته‌اش می‌رود)"]
        for key, rec in cats:
            lines.append(f"\n📂 {rec['name']}")
            lines.append("   از: " + (self._names(rec["src"], s.sources) if rec["src"] else "—"))
            if rec["dst"]:
                lines.append("   به: " + self._names(rec["dst"], s.targets))
            else:
                lines.append(f"   به: ⚠️ هیچ مقصدی ندارد ← /adddst @کانال {rec['name']}")
            if not rec["src"] and not any(
                    c in s.bot_targets(u) for u in s.bots for c in rec["dst"]):
                lines.append(f"   ⚠️ مبدأیی ندارد ← /addsrc @کانال {rec['name']}")
        if s.bots:
            lines.append("\n🤖 ربات‌ها:")
            for uid in s.bots:
                lines.append(f"• {self._bot_label(uid)} ← {self._bot_where(uid)}")
        if s.paused:
            lines.append("\n⏸ انتشار الان متوقف است (/resume)")
        return "\n".join(lines)

    # ------------------------------------------------------------------ robots
    def _find_bot(self, token: str) -> Optional[int]:
        tok = token.lstrip("@").lower()
        n = norm(tok)
        if re.fullmatch(r"\d+", n) and int(n) in self.state.bots:
            return int(n)
        for k, label in self.state.bots.items():
            if label.lstrip("@").lower() == tok:
                return k
        return None

    async def _o_addbot(self, event, cmd: Command) -> str:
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

    async def _o_rmbot(self, event, cmd: Command) -> str:
        if not cmd.raw:
            return "فرمت: /rmbot @username_of_bot"
        uid = self._find_bot(cmd.raw[0])
        if uid is None:
            return "این ربات در فهرست نیست. /bots"
        return "✅ ربات حذف شد." if self.state.remove_bot(uid) else "این ربات در فهرست نیست."

    def _bot_where(self, uid: int) -> str:
        """Where a robot's posts go, in words."""
        if not self.state.bot_restricted(uid):
            return "همهٔ مقصدها"
        names = self._names(list(self.state.bot_targets(uid)), self.state.targets) or "هیچ مقصدی"
        cats = self.state.bot_cats(uid)
        return names + (f"   [دسته: {'، '.join(cats)}]" if cats else "")

    async def _o_bots(self, event, cmd: Command) -> str:
        if not self.state.bots:
            return "هنوز رباتی مجاز نشده. /addbot @bot"
        lines = []
        for uid, lbl in self.state.bots.items():
            cap = self.state.bot_cap(uid)
            if self.state.bot_mode(uid) == "press":
                btns = "، ".join(f"«{b}»" for b in self.state.bot_btns(uid))
                lines.append(
                    f"• {lbl or '-'} ({uid})\n   حالت: دکمه‌زدن ← "
                    f"{btns or '⚠️ هنوز دکمه‌ای مشخص نشده (/botbtn)'} (پیام‌هایش منتشر نمی‌شود)"
                    f"\n   سقف روزانه: {cap or 'بدون سقف'} | امروز: {self._bot_posts_today(uid)} بار")
                continue
            lines.append(f"• {lbl or '-'} ({uid})\n   مقصد: {self._bot_where(uid)} | سقف روزانه: {cap or 'بدون سقف'}"
                         f" | امروز: {self._bot_posts_today(uid)}")
        return "ربات‌های مجاز:\n" + "\n".join(lines)

    def _press_mode_note(self, uid: int) -> str:
        """A reminder for settings that only matter while the robot's messages are published."""
        if self.state.bot_mode(uid) != "press":
            return ""
        return (f"\nℹ️ {self._bot_label(uid)} الان در «حالت دکمه‌زدن» است و پیام‌هایش منتشر نمی‌شود؛ "
                f"این تنظیم فقط با /botmode {self._bot_label(uid)} forward کار می‌کند.")

    async def _o_botdst(self, event, cmd: Command) -> str:
        usage = ("فرمت:\n/botdst @bot خبر  ← این ربات فقط در مقصدهای دستهٔ «خبر» منتشر کند\n"
                 "/botdst @bot @کانال1 @کانال2  ← فقط در این کانال‌ها (باید با /adddst اضافه شده باشند)\n"
                 "/botdst @bot all  ← همهٔ مقصدها   |   /botdst @bot none  ← هیچ‌جا\n"
                 "دسته و کانال را می‌شود با هم نوشت.")
        if not cmd.raw:
            return usage
        uid = self._find_bot(cmd.raw[0])
        if uid is None:
            return "این ربات در فهرست نیست. /bots"
        rest = cmd.raw[1:]
        if not rest:
            if not self.state.bot_restricted(uid):
                return f"{self._bot_label(uid)} در همهٔ مقصدها منتشر می‌کند.\n" + usage
            return f"{self._bot_label(uid)} فقط در این مقصدها منتشر می‌کند: {self._bot_where(uid)}\n" + usage
        word = norm(rest[0])
        if word in ("all", "همه"):
            self.state.set_bot_dst(uid, None)
            return f"✅ {self._bot_label(uid)} از این پس در همهٔ مقصدها منتشر می‌کند." + self._press_mode_note(uid)
        if word in ("none", "هیچ", "off"):
            self.state.set_bot_dst(uid, [])
            return f"✅ {self._bot_label(uid)} از این پس در هیچ مقصدی منتشر نمی‌کند." + self._press_mode_note(uid)
        ids: List[int] = []
        cats: List[str] = []
        with_dst = {k: r for k, r in self.state.categories().items() if r["dst"]}
        for tok in rest:
            if not self._is_chan_token(tok):
                name = (clean_cats([tok]) or [tok])[0]
                rec = with_dst.get(cat_key(name))
                if rec is not None:
                    cats.append(rec["name"])
                    continue
            cid = self._find_channel(self.state.targets, tok)
            if cid is None:
                if self._is_chan_token(tok):
                    return f"❌ «{tok}» جزو کانال‌های مقصد نیست. (/dsts)"
                return f"❌ «{tok}» نه دسته‌ای است که مقصد داشته باشد و نه کانال مقصد. (/routes)"
            ids.append(cid)
        self.state.set_bot_dst(uid, ids or None, cats)
        return (f"✅ {self._bot_label(uid)} فقط در این مقصدها منتشر می‌کند: {self._bot_where(uid)}"
                + self._press_mode_note(uid))

    async def _o_botcap(self, event, cmd: Command) -> str:
        usage = "فرمت: /botcap @bot 20  ← حداکثر ۲۰ پست در روز\n/botcap @bot off  ← بدون سقف"
        if not cmd.raw:
            return usage
        uid = self._find_bot(cmd.raw[0])
        if uid is None:
            return "این ربات در فهرست نیست. /bots"
        if len(cmd.raw) < 2:
            cap = self.state.bot_cap(uid)
            return (f"سقف روزانهٔ {self._bot_label(uid)}: {cap or 'بدون سقف'} (امروز {self._bot_posts_today(uid)} پست)\n"
                    + usage)
        arg = cmd.raw[1]
        d = parse_days(arg)
        if parse_switch(arg) is False or d == "perm" or d == 0:
            self.state.set_bot_cap(uid, None)
            return f"✅ سقف روزانهٔ {self._bot_label(uid)} برداشته شد."
        if not isinstance(d, int) or not 1 <= d <= 10000:
            return usage
        self.state.set_bot_cap(uid, d)
        if self.state.bot_mode(uid) == "press":
            return f"✅ برای {self._bot_label(uid)} روزی حداکثر {d} بار دکمه می‌زنم (شمارش از نیمه‌شب به وقت تهران)."
        return f"✅ {self._bot_label(uid)} روزی حداکثر {d} پست می‌تواند منتشر کند (شمارش از نیمه‌شب به وقت تهران)."

    # --------------------------------------------------- kill switch and options
    async def _o_pause(self, event, cmd: Command) -> str:
        was = self.state.paused
        self.state.set_setting("paused", True)
        dropped = 0
        while True:                                   # empty the queue right away
            try:
                self.queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            self.queue.task_done()
            dropped += 1
        text = "⏸ انتشار متوقف شد؛ هیچ پستی (از کانال‌ها یا ربات‌ها) منتشر نمی‌شود تا وقتی که /resume بزنی."
        if dropped:
            text += f"\n{dropped} پستِ منتظر در صف حذف شد."
        if self.state.schedules:
            text += "\n⏰ تایمرهای هفتگی هم موقتاً از تلگرام برداشته می‌شوند و با /resume برمی‌گردند."
        self._sched_poke()
        return ("ℹ️ از قبل متوقف بود.\n" if was else "") + text

    async def _o_resume(self, event, cmd: Command) -> str:
        if not self.state.paused:
            return "انتشار از قبل در جریان است."
        self.state.set_setting("paused", None)
        self.state.set_setting("resumed_at", time.time())
        self._sched_poke()                            # the weekly timers are put back at once
        return "▶️ انتشار دوباره شروع شد (پست‌های زمانِ توقف منتشر نمی‌شوند)."

    async def _o_dedup(self, event, cmd: Command) -> str:
        usage = "فرمت: /dedup 24  ← یک پست تکراری تا ۲۴ ساعت دوباره در همان کانال منتشر نشود\n/dedup off  ← خاموش"
        if not cmd.raw:
            h = self._dedup_hours()
            return f"جلوگیری از پست تکراری: {f'{h} ساعت' if h else 'خاموش'}\n" + usage
        d = parse_days(cmd.raw[0])
        if parse_switch(cmd.raw[0]) is False or d == 0:
            self.state.set_setting("dedup_hours", 0)
            return "⛔️ جلوگیری از پست تکراری خاموش شد."
        if not isinstance(d, int) or not 1 <= d <= 24 * 30:
            return usage
        self.state.set_setting("dedup_hours", d)
        return f"✅ پست تکراری تا {d} ساعت در همان کانال دوباره منتشر نمی‌شود."

    async def _o_mode(self, event, cmd: Command) -> str:
        cur = self._copy_mode()
        usage = ("حالت انتشار:\n/mode forward  ← فوروارد (با «Forwarded from»)\n"
                 "/mode copy  ← کپی (بدون «Forwarded from»؛ لازم برای جایگزینی متن)")
        word = norm(cmd.raw[0]) if cmd.raw else ""
        if word not in ("forward", "copy", "فوروارد", "کپی"):
            return f"الان: {cur}\n{usage}"
        mode = "copy" if word in ("copy", "کپی") else "forward"
        self.state.set_setting("copy_mode", mode)
        text = f"✅ حالت انتشار: {mode}"
        if mode == "copy":
            text += ("\nℹ️ در این حالت قالب‌بندی زیرنویسِ آلبوم‌ها (چند عکس با هم) ساده می‌شود و "
                     "نظرسنجی/موقعیت مکانی فوروارد می‌شوند.")
        return text

    def _mode_warning(self) -> str:
        if (self.state.rewrites or self.state.strips) and self._copy_mode() != "copy":
            return "\n⚠️ حالت انتشار الان «forward» است و جایگزینی متن فقط در حالت copy کار می‌کند: /mode copy"
        return ""

    async def _o_addrep(self, event, cmd: Command) -> str:
        usage = ("فرمت: /addrep @old @new  ← هرجا @old بود @new شود\n"
                 "یا: /addrep متن قدیم => متن جدید  (برای عبارت‌های چندکلمه‌ای)\n"
                 "فقط /addrep @old  ← آن متن حذف شود")
        rest = cmd.rest.strip()
        if not rest:
            return usage
        for sep in ("=>", "→", "->"):
            if sep in rest:
                find, to = (p.strip() for p in rest.split(sep, 1))
                break
        else:
            parts = rest.split(None, 1)
            find, to = parts[0], (parts[1].strip() if len(parts) > 1 else "")
        if not find:
            return usage
        if len(find) > 200 or len(to) > 500:
            return "متن‌ها خیلی بلند است."
        res = self.state.add_rewrite(find, to)
        return (f"✅ جایگزینی {'به‌روز شد' if res == 'updated' else 'ثبت شد'}: «{find}» ← «{to}»"
                + self._mode_warning())

    async def _o_rmrep(self, event, cmd: Command) -> str:
        find = cmd.rest.strip()
        if not find:
            return "فرمت: /rmrep @old"
        return "✅ حذف شد." if self.state.remove_rewrite(find) else "چنین جایگزینی‌ای نیست. /reps"

    async def _o_reps(self, event, cmd: Command) -> str:
        if not self.state.rewrites and not self.state.strips:
            return "هیچ قانون جایگزینی یا حذف متنی ثبت نشده. /addrep  /addstrip"
        lines = [f"حالت انتشار: {self._copy_mode()}"]
        if self.state.rewrites:
            lines.append("جایگزینی‌ها:")
            lines += [f"• «{a}» ← «{b}»" for a, b in self.state.rewrites]
        if self.state.strips:
            lines.append("خط‌هایی که حذف می‌شوند (اگر این متن را داشته باشند):")
            lines += [f"• «{s}»" for s in self.state.strips]
        return "\n".join(lines) + self._mode_warning()

    async def _o_addstrip(self, event, cmd: Command) -> str:
        text = cmd.rest.strip()
        if not text:
            return "فرمت: /addstrip متن  ← هر خطی که این متن را داشته باشد از پست حذف شود (مثلاً خط امضا)"
        if len(text) > 200:
            return "متن خیلی بلند است."
        if not self.state.add_strip(text):
            return "این قانون از قبل بود."
        return f"✅ ثبت شد: هر خطی که «{text}» داشته باشد حذف می‌شود." + self._mode_warning()

    async def _o_rmstrip(self, event, cmd: Command) -> str:
        text = cmd.rest.strip()
        if not text:
            return "فرمت: /rmstrip متن"
        return "✅ حذف شد." if self.state.remove_strip(text) else "چنین قانونی نیست. /strips"

    async def _o_strips(self, event, cmd: Command) -> str:
        return await self._o_reps(event, cmd)
