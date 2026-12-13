"""Group protection: the automatic checks (content rules, new members, join requests).

This class is mixed into GroupGuard (see bot.py). It uses helpers that bot.py
provides: self.client, self.state, self.cfg, self._delete, self._mute, self._notice ...
"""
from __future__ import annotations

import asyncio
import re
import time
from collections import Counter
from typing import Dict, Optional, Set, Tuple

from telethon import utils
from telethon.tl import functions, types

import cas as cas_mod
import texts
from common import SERVICE_SENDERS, log, plain_file, safe
from rules import detect_ad
from spam import SampleSet, name_reason, script_letters, signals_reason

# switches whose checks look at the content of an ordinary message
CONTENT_FEATURES = ("links", "flood", "signals", "similar", "alphabet")


class ModerationMixin:
    # ----------------------------------------------------------------- set-up
    def _init_moderation(self) -> None:
        self._samples: Dict[int, SampleSet] = {}                  # chat -> marked spam texts
        self._joined: Dict[Tuple[int, int], float] = {}           # (chat, user) -> when he joined (monotonic)
        self._reports: Dict[Tuple[int, int], dict] = {}           # (chat, message id) -> who reported it
        self._linked: Dict[int, Tuple[float, Optional[int]]] = {}  # chat -> (valid until, linked channel id / 0)
        self._cas_cache: Dict[int, Tuple[float, Optional[bool]]] = {}
        self._cas_sem = asyncio.Semaphore(3)
        self._jr_running: Set[int] = set()                        # chats whose join requests are being looked at
        self._jr_seen: Dict[Tuple[int, int], float] = {}          # requests we looked at and left pending
        self._jr_fail: Dict[int, float] = {}                      # chat -> do not try again before (monotonic)
        self.stats: Counter = Counter()                           # (chat, reason) -> automatic actions since start

    def _prune_moderation(self, now: float) -> None:
        """Forget old in-memory records (called every minute)."""
        self._joined = {k: v for k, v in self._joined.items() if now - v < 86400}
        self._reports = {k: v for k, v in self._reports.items() if now - v["at"] < 86400}
        self._linked = {k: v for k, v in self._linked.items() if v[0] > now}
        self._cas_cache = {k: v for k, v in self._cas_cache.items() if v[0] > now}
        self._jr_seen = {k: v for k, v in self._jr_seen.items() if v > now}
        self._jr_fail = {k: v for k, v in self._jr_fail.items() if v > now}

    # -------------------------------------------------------------- small helpers
    @staticmethod
    def _uid_of(x) -> Optional[int]:
        """A user id from a User, a PeerUser or a plain number (None for anything else)."""
        if x is None or isinstance(x, bool):
            return None
        if isinstance(x, int):
            return x
        for attr in ("user_id", "id"):
            v = getattr(x, attr, None)
            if isinstance(v, int) and not isinstance(v, bool):
                return v
        return None

    @staticmethod
    def _md_name(name) -> str:
        return re.sub(r"[\[\]()*_`~]", "", name or "").strip() or "کاربر"

    def _md_mention(self, uid: int, name: str = "") -> str:
        return f"[{self._md_name(name)}](tg://user?id={uid})"

    async def _name_of(self, msg) -> str:
        try:
            s = await msg.get_sender()
            return getattr(s, "first_name", None) or getattr(s, "title", None) or ""
        except Exception:
            return ""

    def _trusted_or_exempt(self, chat_id: int, uid: int) -> bool:
        return self._exempt(uid) or self.state.is_trusted(chat_id, uid)

    def _sample_set(self, chat_id: int) -> SampleSet:
        s = self._samples.get(chat_id)
        if s is None:
            s = SampleSet(self.state.samples(chat_id))
            self._samples[chat_id] = s
        return s

    # ------------------------------------------------------- ban / kick / wipe
    async def _ban(self, chat_id: int, uid: int) -> bool:
        try:
            await self.client.edit_permissions(chat_id, uid, view_messages=False)
            return True
        except Exception as e:
            self._rights_problem(chat_id, e)
            log.debug("ban of %s in %s failed: %s", uid, chat_id, type(e).__name__)
            return False

    async def _unban(self, chat_id: int, uid: int) -> bool:
        try:
            await self.client.edit_permissions(chat_id, uid, view_messages=True)
            return True
        except Exception as e:
            log.debug("unban of %s in %s failed: %s", uid, chat_id, type(e).__name__)
            return False

    async def _kick(self, chat_id: int, uid: int) -> bool:
        try:
            await self.client.kick_participant(chat_id, uid)
            return True
        except Exception as e:
            self._rights_problem(chat_id, e)
            return False

    async def _wipe(self, chat_id: int, uid: int) -> None:
        """Delete everything a (banned) user wrote in the group."""
        try:
            for _ in range(40):
                res = await self.client(functions.channels.DeleteParticipantHistoryRequest(
                    channel=chat_id, participant=uid))
                if not getattr(res, "offset", 0):
                    break
                await asyncio.sleep(0.5)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.debug("wiping the messages of %s in %s failed: %s", uid, chat_id, type(e).__name__)

    async def _ban_and_wipe(self, chat_id: int, uid: int) -> bool:
        ok = await self._ban(chat_id, uid)
        if ok:
            self._spawn(self._wipe(chat_id, uid))
        return ok

    async def _gban_everywhere(self, uid: int) -> Tuple[int, int]:
        """Ban a user in every group where the bot is active. -> (done, failed)"""
        done = failed = 0
        for cid in self.state.active_groups():
            if await self._ban_and_wipe(cid, uid):
                done += 1
            else:
                failed += 1
            await asyncio.sleep(0.2)
        return done, failed

    async def _ungban_everywhere(self, uid: int) -> int:
        n = 0
        for cid in self.state.active_groups():
            if await self._unban(cid, uid):
                n += 1
            await asyncio.sleep(0.2)
        return n

    # ------------------------------------------------------------ content rules
    def _content_reason(self, g: dict, chat_id: int, sender: int, msg, text: str) -> Optional[str]:
        """The first content rule a message breaks (a key of texts.WHY), or None."""
        names = [type(e).__name__ for e in (msg.entities or [])]
        if g["links"]:
            fwd = getattr(msg, "fwd_from", None)
            from_channel = bool(fwd and isinstance(getattr(fwd, "from_id", None), types.PeerChannel))
            if detect_ad(text, names, from_channel, self.cfg.ad_rules):
                return "links"
        if g["signals"]:
            why = signals_reason(
                text, names,
                max_emoji=self.cfg.max_emoji, max_mentions=self.cfg.max_mentions,
                max_links=self.cfg.max_links, spaced_run=self.cfg.spaced_run,
            )
            if why:
                return "sig_" + why
            if self.cfg.newbie_minutes and not text.strip() and plain_file(msg):
                joined = self._joined.get((chat_id, sender))
                if joined is not None and time.monotonic() - joined < self.cfg.newbie_minutes * 60:
                    return "newbie_media"
        if g["alphabet"] and self.cfg.banned_scripts and text:
            if script_letters(text, self.cfg.banned_scripts) >= self.cfg.alphabet_min:
                return "alphabet"
        if g["similar"] and text:
            samples = self._sample_set(chat_id)
            if len(samples) and samples.best(text) >= self.cfg.similarity / 100.0:
                return "similar"
        return None

    async def _screen(self, event, g: dict, sender: int, edited: bool) -> None:
        """Content rules and flood control for a message of an ordinary member."""
        chat_id = event.chat_id
        msg = event.message
        text = msg.message or ""
        key = self._content_reason(g, chat_id, sender, msg, text)
        if key:
            if await self._is_group_admin(chat_id, sender) is not False:
                return  # a group admin (or we could not tell): leave it alone
            await self._punish(event, sender, key, mute=(key == "similar"))
            return
        if g["flood"] and not edited:
            hit = self.flood.hit(chat_id, sender, msg.id, text)
            if hit and await self._is_group_admin(chat_id, sender) is False:
                await self._punish_flood(event, sender, hit[0], hit[1])

    async def _dry_notice(self, chat_id: int, who: str, what: str) -> None:
        """In test mode nothing is done: only say what would have happened."""
        if not self._allow(("dry", chat_id, who, what), 60):
            return
        head = f"{who}: " if who else ""
        await self._notice(
            chat_id, f"🧪 [آزمایشی] {head}{what} — اگر حالت آزمایشی نبود، اقدام می‌شد.",
            md=True, ttl=max(60, self.cfg.notice_ttl),
        )

    async def _punish(self, event, sender: int, key: str, *, mute: bool = False) -> None:
        """A content rule was broken: delete the message (and maybe mute), tell the group."""
        chat_id = event.chat_id
        g = self.state.group(chat_id)
        what = texts.WHY.get(key, key)
        self.stats[(chat_id, key)] += 1
        named = sender > 0
        if g.get("dry"):
            who = await self._mention(event, sender) if named else ""
            await self._dry_notice(chat_id, who, what)
            return
        deleted = await self._delete(chat_id, [event.message.id])
        muted = False
        if deleted and mute:
            muted = await self._mute(chat_id, sender, self.cfg.mute_minutes)
        if deleted and self._allow(("notice", chat_id, sender, key), 60):
            if named:
                who = await self._mention(event, sender)
                text = f"🚫 {who} {what} در این گروه ممنوع است."
                if muted:
                    text += f"\n🔇 {self.cfg.mute_minutes} دقیقه محدود شد."
                await self._notice(chat_id, text, md=True)
            else:
                await self._notice(chat_id, f"🚫 {what} در این گروه ممنوع است.")

    async def _punish_flood(self, event, uid: int, kind: str, ids) -> None:
        chat_id = event.chat_id
        what = texts.WHY["spam" if kind == "spam" else "flood"]
        self.stats[(chat_id, "spam" if kind == "spam" else "flood")] += 1
        if self.state.group(chat_id).get("dry"):
            await self._dry_notice(chat_id, await self._mention(event, uid), what)
            return
        await self._delete(chat_id, ids)
        muted = await self._mute(chat_id, uid, self.cfg.mute_minutes)
        if not self._allow(("flood-notice", chat_id, uid), 30):
            return
        who = await self._mention(event, uid)
        if muted:
            text = f"🔇 {who} به‌دلیل {what}، {self.cfg.mute_minutes} دقیقه محدود شد."
        else:
            text = f"🚫 {who} {what} در این گروه ممنوع است."
        await self._notice(chat_id, text, md=True)

    # ------------------------------------------------------------- anti-channel
    async def _linked_chat(self, chat_id: int) -> Optional[int]:
        """Marked id of the channel linked to this group, 0 if there is none,
        None if it could not be found out."""
        now = time.monotonic()
        hit = self._linked.get(chat_id)
        if hit and hit[0] > now:
            return hit[1]
        try:
            res = await self.client(functions.channels.GetFullChannelRequest(channel=chat_id))
            linked = getattr(res.full_chat, "linked_chat_id", None)
            val = utils.get_peer_id(types.PeerChannel(linked)) if linked else 0
        except Exception as e:
            log.debug("could not read the linked channel of %s: %s", chat_id, type(e).__name__)
            return None
        self._linked[chat_id] = (now + 3600, val)
        return val

    async def _antichannel(self, event, g: dict, sender: int) -> None:
        """A message written 'as a channel'. The group itself (anonymous admins) and
        its linked channel are fine; any other channel is not."""
        chat_id = event.chat_id
        if sender == chat_id:
            return
        linked = await self._linked_chat(chat_id)
        if linked is None or sender == linked:
            return  # cannot tell, or it is the group's own channel: hands off
        await self._punish(event, sender, "antichannel")

    # -------------------------------------------------------------- new members
    async def _cas_banned(self, uid: int) -> Optional[bool]:
        """True if the CAS list has this user. None = could not tell (then he is let in)."""
        now = time.monotonic()
        hit = self._cas_cache.get(uid)
        if hit and hit[0] > now:
            return hit[1]
        loop = asyncio.get_running_loop()
        try:
            async with self._cas_sem:
                verdict, info = await loop.run_in_executor(
                    None, cas_mod.check, uid, self.cfg.cas_api_key, self.cfg.cas_timeout)
        except cas_mod.CasAuthError:
            if self._allow(("cas-auth",), 6 * 3600):
                self._spawn(self.notify_owner(
                    "⚠️ سرویس CAS کلید API (CAS_API_KEY) را قبول نکرد؛ بررسی CAS کار نمی‌کند. "
                    "کلید را بررسی کن."))
            return None
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.debug("CAS lookup failed: %s", type(e).__name__)
            return None
        self._cas_cache[uid] = (now + (3600 if verdict is not None else 300), verdict)
        log.info("CAS check of %s: %s", uid, verdict)
        return verdict

    async def _vet_user(self, chat_id: int, u, g: Optional[dict] = None) -> Optional[str]:
        """Why a person must not join: 'gban' | 'name' | 'cas', or None if he is fine."""
        g = g or self.state.group(chat_id) or {}
        uid = u.id
        if self.state.is_gbanned(uid):
            return "gban"
        if getattr(u, "bot", False):
            return None
        if g.get("names") and name_reason(getattr(u, "first_name", None), getattr(u, "last_name", None)):
            return "name"
        if g.get("cas") and self.cfg.cas_api_key and await self._cas_banned(uid):
            return "cas"
        return None

    async def _reject_member(self, chat_id: int, u, why: str) -> bool:
        """Remove a newcomer (ban + wipe; a bot is only kicked). In test mode only report."""
        g = self.state.group(chat_id)
        uid = u.id
        self.stats[(chat_id, "member_" + why)] += 1
        who = self._md_mention(uid, getattr(u, "first_name", "") or getattr(u, "title", ""))
        reason = texts.WHY_MEMBER[why]
        if g.get("dry"):
            await self._dry_notice(chat_id, who, f"{reason}")
            return False
        if why == "kickbot":
            ok = await self._kick(chat_id, uid)
        else:
            ok = await self._ban_and_wipe(chat_id, uid)
        if ok and self._allow(("member-notice", chat_id, uid), 60):
            await self._notice(chat_id, f"🚫 {who} {reason} و از گروه حذف شد.", md=True)
        return ok

    async def _new_members(self, event) -> None:
        """Somebody joined (or was added): look at him, then welcome him."""
        chat_id = event.chat_id
        g = self.state.group(chat_id)
        try:
            users = list(await event.get_users())
        except Exception as e:
            log.debug("could not read the new members of %s: %s", chat_id, e)
            return
        adder = self._uid_of(getattr(event, "added_by", None)) if event.user_added else None
        adder_ok = adder is not None and self._trusted_or_exempt(chat_id, adder)
        welcomed = []
        for u in users:
            uid = getattr(u, "id", None)
            if not isinstance(uid, int) or uid <= 0 or (self.me is not None and uid == self.me.id):
                continue
            if not self._allow(("join", chat_id, uid), 10):
                continue          # Telegram may report one join twice (service message + participant update)
            self._joined[(chat_id, uid)] = time.monotonic()
            if self._trusted_or_exempt(chat_id, uid) or adder_ok:
                welcomed.append(u)
                continue
            why = await self._vet_user(chat_id, u, g)
            if why:
                await self._reject_member(chat_id, u, why)
                continue
            if (getattr(u, "bot", False) and g["kickbots"] and adder is not None
                    and await self._is_group_admin(chat_id, adder) is False):
                await self._reject_member(chat_id, u, "kickbot")
                continue
            welcomed.append(u)
        await self._welcome(event, g, welcomed)

    async def _welcome(self, event, g: dict, users: list) -> None:
        text = g.get("welcome")
        humans = [u for u in users if not getattr(u, "bot", False)]
        if not text or not humans or not self._allow(("welcome", event.chat_id), 3):
            return
        names = "، ".join(self._md_mention(u.id, getattr(u, "first_name", "")) for u in humans[:5])
        title = self._md_name(await self._chat_title(event))
        out = (text.replace("{name}", names).replace("{اسم}", names)
                   .replace("{group}", title).replace("{گروه}", title))
        await self._notice(event.chat_id, out, md=True, ttl=self.cfg.welcome_ttl)

    # ------------------------------------------------------------ join requests
    @safe
    async def on_raw(self, update) -> None:
        """Handle join requests and invalidate cached roles after Telegram participant updates."""
        if isinstance(update, types.UpdateChatParticipantAdmin):
            self._invalidate_perm(update.chat_id, update.user_id)
            return
        if isinstance(update, types.UpdateChannelParticipant):
            try:
                chat_id = utils.get_peer_id(types.PeerChannel(update.channel_id))
            except Exception:
                return
            self._invalidate_perm(chat_id, update.user_id)
            return
        if not isinstance(update, types.UpdatePendingJoinRequests):
            return
        try:
            chat_id = utils.get_peer_id(update.peer)
        except Exception:
            return
        if self.state.feature_on(chat_id, "joinreq"):
            self._spawn(self._screen_requests(chat_id))

    async def _joinreq_poller(self) -> None:
        """A slow safety net: look at the waiting requests now and then."""
        interval = self.cfg.joinreq_poll
        if interval <= 0:
            return
        while True:
            await asyncio.sleep(interval)
            for chat_id in list(self.state.active_groups()):
                if self.state.feature_on(chat_id, "joinreq"):
                    await self._screen_requests(chat_id)
                    await asyncio.sleep(1)

    async def _screen_requests(self, chat_id: int) -> None:
        if chat_id in self._jr_running or self._jr_fail.get(chat_id, 0) > time.monotonic():
            return
        self._jr_running.add(chat_id)
        try:
            await self._screen_requests_now(chat_id)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._jr_fail[chat_id] = time.monotonic() + 1800
            log.info("join requests of %s could not be read: %s", chat_id, type(e).__name__)
            if self._allow(("jr-fail", chat_id), 6 * 3600):
                title = (self.state.group(chat_id) or {}).get("title") or chat_id
                self._spawn(self.notify_owner(
                    f"⚠️ در گروه «{title}» نمی‌توانم درخواست‌های عضویت را ببینم ({type(e).__name__}). "
                    "باید ادمین با دسترسی «افزودن اعضا» باشم."))
        finally:
            self._jr_running.discard(chat_id)

    async def _screen_requests_now(self, chat_id: int) -> None:
        g = self.state.group(chat_id)
        res = await self.client(functions.messages.GetChatInviteImportersRequest(
            peer=chat_id, offset_date=0, offset_user=types.InputUserEmpty(), limit=100, requested=True))
        users = {getattr(u, "id", None): u for u in getattr(res, "users", [])}
        now = time.monotonic()
        for imp in getattr(res, "importers", []):
            uid = imp.user_id
            u = users.get(uid)
            if u is None or self._jr_seen.get((chat_id, uid), 0) > now:
                continue
            if self._trusted_or_exempt(chat_id, uid):
                why = None
            else:
                why = await self._vet_user(chat_id, u, g)
            if why:
                self.stats[(chat_id, "request_" + why)] += 1
                if g.get("dry"):
                    self._jr_seen[(chat_id, uid)] = now + 3600
                    if self._allow(("jr-dry", chat_id), 60):
                        self._spawn(self.notify_owner(
                            f"🧪 [آزمایشی] در گروه «{g.get('title') or chat_id}» درخواست عضویت "
                            f"{getattr(u, 'first_name', '') or uid} ({uid}) رد می‌شد: {texts.WHY_MEMBER[why]}"))
                    continue
                await self._answer_request(chat_id, u, approved=False)
            elif g.get("joinreq_auto") and not g.get("dry"):
                await self._answer_request(chat_id, u, approved=True)
            else:
                self._jr_seen[(chat_id, uid)] = now + 3600   # left for a person to decide

    async def _answer_request(self, chat_id: int, u, approved: bool) -> bool:
        try:
            await self.client(functions.messages.HideChatJoinRequestRequest(
                peer=chat_id, user_id=utils.get_input_user(u), approved=approved))
            return True
        except Exception as e:
            self._jr_seen[(chat_id, u.id)] = time.monotonic() + 600
            log.info("answering the join request of %s in %s failed: %s", u.id, chat_id, type(e).__name__)
            return False

    # ----------------------------------------------------------- member reports
    async def _public_report(self, event, sender: Optional[int]) -> None:
        """'!گزارش' as a reply to a message, typed by an ordinary member."""
        chat_id = event.chat_id
        if sender is None or sender <= 0 or not self.state.feature_on(chat_id, "reports"):
            return
        reply = await event.get_reply_message() if event.is_reply else None
        if reply is None:
            if self._allow(("report-hint", chat_id, sender), 30):
                await self._notice(chat_id, "برای گزارش، روی پیام موردنظر ریپلای کن و بنویس: !گزارش")
            return
        author = getattr(reply, "sender_id", None)
        if (author is None or author <= 0 or author in SERVICE_SENDERS or author == sender
                or self._trusted_or_exempt(chat_id, author)):
            return
        if await self._is_group_admin(chat_id, author) is not False:
            return  # admins cannot be reported (and when unsure, hands off)
        rec = self._reports.setdefault(
            (chat_id, reply.id), {"uids": set(), "at": time.monotonic(), "author": author, "done": False})
        if rec["done"]:
            return
        rec["uids"].add(sender)
        n = len(rec["uids"])
        await self._delete(chat_id, [event.message.id])       # keep the report quiet
        if n >= self.cfg.report_threshold:
            rec["done"] = True
            await self._punish_reported(event, reply, author, n)
        elif self._allow(("report-ack", chat_id, sender), 10):
            await self._notice(chat_id, f"✅ گزارش ثبت شد ({n} از {self.cfg.report_threshold}).")

    async def _punish_reported(self, event, reply, author: int, n: int) -> None:
        chat_id = event.chat_id
        g = self.state.group(chat_id)
        self.stats[(chat_id, "reported")] += 1
        who = self._md_mention(author, await self._name_of(reply))
        if g.get("dry"):
            await self._dry_notice(chat_id, who, f"{n} عضو پیامش را گزارش کردند")
            return
        deleted = await self._delete(chat_id, [reply.id])
        muted = await self._mute(chat_id, author, self.cfg.mute_minutes)
        text = f"🚫 پیام {who} بعد از گزارش {n} عضو حذف شد"
        text += f" و او {self.cfg.mute_minutes} دقیقه محدود شد." if muted else "."
        if deleted or muted:
            await self._notice(chat_id, text, md=True)
        snippet = " ".join((getattr(reply, "message", "") or "").split())[:120]
        title = g.get("title") or chat_id
        self._spawn(self.notify_owner(
            f"🚨 گزارش اعضا: در گروه «{title}» پیام کاربر {author} بعد از {n} گزارش "
            f"{'حذف شد' if deleted else 'حذف نشد'}.\nمتن: {snippet or '(بدون متن)'}"))
