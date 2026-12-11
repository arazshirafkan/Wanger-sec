"""Commands that managers type in a group (trust, spam learning, lock, notes ...)
and the owner's private commands about the shared ban list and CAS.

Mixed into GroupGuard (see bot.py). Every group handler gets
(event, cmd, sender, level) and returns the answer text (or None if it has
already said what it wanted to say).
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import List, Optional, Tuple

from telethon.tl import functions, types

import cas as cas_mod
import texts
from commands import LIMITED_LEVELS, REMOVE_WORDS, Command, norm, parse_days, parse_switch, split_first
from common import SERVICE_SENDERS, PickError
from spam import sample_key

SLOW_VALUES = (0, 10, 30, 60, 300, 900, 3600)    # the only values Telegram accepts
MAX_LOCK_MINUTES = 10080                         # one week
MAX_TRUST_HOURS = 24 * 365
MAX_NOTES = 50

NOTE_NAME_RE = re.compile(r"^[\w؀-ۿ]{1,32}$")
NOTE_REQUEST_RE = re.compile(r"^#([\w؀-ۿ]{1,32})$")

# every right a group can take away from its members (older Telethon versions lack some)
RIGHTS_FIELDS = (
    "view_messages", "send_messages", "send_media", "send_stickers", "send_gifs", "send_games",
    "send_inline", "embed_links", "send_polls", "change_info", "invite_users", "pin_messages",
    "manage_topics", "send_photos", "send_videos", "send_roundvideos", "send_audios",
    "send_voices", "send_docs", "send_plain",
)
# the ones that are switched on to lock the group
LOCK_FIELDS = (
    "send_messages", "send_media", "send_stickers", "send_gifs", "send_games", "send_inline",
    "send_polls", "send_photos", "send_videos", "send_roundvideos", "send_audios",
    "send_voices", "send_docs", "send_plain",
)


def rights_dict(rights) -> dict:
    """{'send_messages': False, ...} for the rights that exist in this Telethon version.
    `None` (a group that has no default restrictions) means "nothing is restricted"."""
    if rights is None:
        rights = types.ChatBannedRights(until_date=None)
    return {k: bool(getattr(rights, k)) for k in RIGHTS_FIELDS if hasattr(rights, k)}


class GroupCommandsMixin:
    # ----------------------------------------------------------------- helpers
    def _need_active(self, chat_id: int, level: Optional[str]) -> Optional[str]:
        if self.state.is_active(chat_id):
            return None
        if level in LIMITED_LEVELS:
            return "⛔️ ربات در این گروه فعال نیست. برای فعال‌سازی با مالک ربات هماهنگ کنید."
        return "⛔️ ربات در این گروه فعال نیست. اول بنویس: !فعال 30"

    async def _target_user(self, event, cmd: Command) -> Tuple[Optional[int], str, List[str]]:
        """Who a command is about: the author of the replied message, or an @username /
        long numeric id in the command. -> (user id, label, the other words)."""
        if event.is_private:
            uid, label = await self._pick_user(event, cmd)
            return uid, label, list(cmd.raw[1:])
        others = list(cmd.raw)
        if event.is_reply:
            r = await event.get_reply_message()
            uid = getattr(r, "sender_id", None)
            if isinstance(uid, int) and uid > 0 and uid not in SERVICE_SENDERS:
                return uid, "", others
            return None, "", others
        for i, tok in enumerate(others):
            n = norm(tok)
            if tok.startswith("@") or re.fullmatch(r"\d{7,}", n):
                rest = others[:i] + others[i + 1:]
                if n.isdigit():
                    return int(n), "", rest
                try:
                    ent = await self._resolve_entity(tok)
                except Exception:
                    raise PickError("نتوانستم این کاربر را پیدا کنم؛ روی پیامش ریپلای کن یا آیدی عددی‌اش را بنویس.")
                if not isinstance(ent, types.User):
                    raise PickError("این یک کاربر نیست.")
                return ent.id, self._label(ent), rest
        return None, "", others

    # ------------------------------------------------------------------- trust
    async def _g_trust(self, event, cmd: Command, sender, level) -> Optional[str]:
        chat_id = event.chat_id
        err = self._need_active(chat_id, level)
        if err:
            return err
        usage = ("روی پیام آن شخص ریپلای کن و بنویس:\n"
                 "!اعتماد  ← دائمی\n!اعتماد 24  ← ۲۴ ساعت\n!اعتماد لغو  ← برداشتن اعتماد\n"
                 "یا بدون ریپلای: !اعتماد @username 24")
        try:
            uid, label, others = await self._target_user(event, cmd)
        except PickError as e:
            return f"❌ {e}"
        except Exception as e:
            return f"❌ کاربر پیدا نشد ({type(e).__name__})."
        if uid is None:
            return usage
        if any(norm(t) in REMOVE_WORDS for t in others):
            return "✅ اعتماد برداشته شد." if self.state.untrust(chat_id, uid) else "این کاربر در فهرست اعتماد نبود."
        hours: Optional[int] = None
        for tok in others:
            d = parse_days(tok)
            if d == "perm":
                hours = None
                break
            if isinstance(d, int):
                hours = d
                break
        if hours is not None and not 1 <= hours <= MAX_TRUST_HOURS:
            return f"مدت اعتماد باید بین 1 تا {MAX_TRUST_HOURS} ساعت باشد (یا «دائم»)."
        until = None if hours is None else time.time() + hours * 3600
        self.state.trust(chat_id, uid, until, await self._chat_title(event))
        span = "دائمی" if hours is None else f"{hours} ساعت"
        return (f"✅ {label or uid} از فیلترهای ربات معاف شد ({span}).\n"
                "برای برداشتن: !اعتماد لغو (روی پیامش ریپلای کن)")

    async def _g_trusted(self, event, cmd, sender, level) -> Optional[str]:
        items = self.state.trusted(event.chat_id)
        if not items:
            return "هیچ‌کس در فهرست اعتماد نیست."
        lines = []
        for uid, until in items:
            lines.append(f"• {uid} — " + ("دائمی" if until is None else "تا " + texts.fmt_until(until)))
        return "فهرست اعتماد:\n" + "\n".join(lines)

    # ---------------------------------------------------------- learn from spam
    async def _g_markspam(self, event, cmd: Command, sender, level) -> Optional[str]:
        chat_id = event.chat_id
        err = self._need_active(chat_id, level)
        if err:
            return err
        if cmd.args and cmd.args[0] in REMOVE_WORDS:
            n = self.state.clear_samples(chat_id)
            self._samples.pop(chat_id, None)
            return f"🧹 {n} نمونهٔ اسپم فراموش شد." if n else "نمونه‌ای ثبت نشده بود."
        reply = await event.get_reply_message() if event.is_reply else None
        if reply is None:
            n = len(self.state.samples(chat_id))
            return (f"📚 {n} نمونهٔ اسپم ثبت شده.\n"
                    "برای آموزش: روی پیام اسپم ریپلای کن و بنویس: !اسپمه\n"
                    "پیام حذف می‌شود، فرستنده چند دقیقه ساکت می‌شود و پیام‌های شبیه آن بعداً خودکار "
                    "حذف می‌شوند (کلید «!شبیه روشن» لازم است).\nبرای فراموش‌کردن همه: !اسپمه پاک")
        author = getattr(reply, "sender_id", None)
        if author is None or author <= 0 or author in SERVICE_SENDERS:
            return "❌ این پیام از یک کاربر معمولی نیست."
        if self._trusted_or_exempt(chat_id, author):
            return "❌ فرستندهٔ این پیام ادمین ربات یا فرد معتمد است."
        if await self._is_group_admin(chat_id, author) is not False:
            return "❌ فرستندهٔ این پیام ادمین گروه است (یا نتوانستم وضعیتش را بفهمم)."
        g = self.state.group(chat_id)
        key = sample_key(getattr(reply, "message", "") or "")
        if key:
            self.state.add_sample(chat_id, key, self.cfg.max_samples, await self._chat_title(event))
            self._samples.pop(chat_id, None)
        await self._delete(chat_id, [reply.id, event.message.id])
        muted = await self._mute(chat_id, author, self.cfg.mute_minutes)
        who = self._md_mention(author, await self._name_of(reply))
        lines = [f"🚫 پیام اسپم {who} حذف شد"
                 + (f" و او {self.cfg.mute_minutes} دقیقه ساکت شد." if muted else ".")]
        if key:
            lines.append("📚 یاد گرفتم؛ پیام‌های شبیه این "
                         + ("از این به بعد حذف می‌شوند." if g["similar"]
                            else "را وقتی «!شبیه روشن» باشد حذف می‌کنم."))
        else:
            lines.append("ℹ️ متنِ این پیام برای یادگرفتن خیلی کوتاه (یا بدون متن) بود.")
        await self._notice(chat_id, "\n".join(lines), md=True, ttl=max(20, self.cfg.notice_ttl))
        return None

    # ------------------------------------------------- Telegram's own anti-spam
    async def _g_antispam(self, event, cmd: Command, sender, level) -> Optional[str]:
        chat_id = event.chat_id
        err = self._need_active(chat_id, level)
        if err:
            return err
        sw = parse_switch(cmd.args[0]) if cmd.args else None
        if sw is None:
            cur = (self.state.group(chat_id) or {}).get("antispam")
            word = {True: "✅ روشن", False: "⛔️ خاموش"}.get(cur, "نامشخص")
            return (f"ضداسپم خودِ تلگرام: {word} (آخرین حالتی که با ربات تنظیم شد)\n"
                    "برای تغییر: !ضداسپم روشن  یا  !ضداسپم خاموش\n"
                    "این قابلیت فقط در سوپرگروه‌های به‌اندازهٔ کافی بزرگ و با ادمینِ دارای دسترسی کار می‌کند.")
        try:
            await self.client(functions.channels.ToggleAntiSpamRequest(channel=chat_id, enabled=sw))
        except Exception as e:
            self._rights_problem(chat_id, e)
            return (f"❌ انجام نشد ({type(e).__name__}).\n"
                    "ضداسپم تلگرام فقط در سوپرگروه‌های بزرگ‌تر و وقتی من ادمین با دسترسی کافی باشم کار می‌کند.")
        self.state.set_value(chat_id, "antispam", sw, await self._chat_title(event))
        return f"{'✅' if sw else '⛔️'} ضداسپم خودِ تلگرام {'روشن' if sw else 'خاموش'} شد."

    # ------------------------------------------------------- lock / slow mode
    async def _g_lock(self, event, cmd: Command, sender, level) -> Optional[str]:
        chat_id = event.chat_id
        err = self._need_active(chat_id, level)
        if err:
            return err
        g = self.state.group(chat_id)
        if g.get("lock"):
            return "🔒 گروه از قبل قفل است. برای باز‌کردن: !باز"
        minutes: Optional[int] = None
        if cmd.args:
            d = parse_days(cmd.args[0])
            if d is None:
                return "فرمت: !قفل  (تا «!باز»)  یا  !قفل 30  (۳۰ دقیقه)"
            if d != "perm":
                if not 1 <= d <= MAX_LOCK_MINUTES:
                    return f"مدت قفل باید بین 1 تا {MAX_LOCK_MINUTES} دقیقه باشد."
                minutes = d
        try:
            entity = await self.client.get_entity(chat_id)
            orig = rights_dict(getattr(entity, "default_banned_rights", None))
        except Exception as e:
            return f"❌ نتوانستم تنظیمات فعلی گروه را بخوانم ({type(e).__name__}); به همین دلیل قفل نکردم."
        if orig.get("send_messages"):
            return "ℹ️ گروه همین حالا «فقط‌خواندنی» است؛ ربات چیزی را تغییر نداد."
        flags = dict(orig)
        for k in LOCK_FIELDS:
            if k in flags:
                flags[k] = True
        try:
            await self.client(functions.messages.EditChatDefaultBannedRightsRequest(
                peer=chat_id, banned_rights=types.ChatBannedRights(until_date=None, **flags)))
        except Exception as e:
            self._rights_problem(chat_id, e)
            return (f"❌ قفل نشد ({type(e).__name__}). "
                    "من باید ادمین با دسترسی «محدود کردن کاربران» باشم.")
        until = None if minutes is None else time.time() + minutes * 60
        self.state.set_value(chat_id, "lock", {"at": time.time(), "until": until, "by": sender, "orig": orig},
                             await self._chat_title(event))
        if until is None:
            return "🔒 گروه قفل شد؛ فقط ادمین‌ها می‌توانند بنویسند.\nبرای باز‌کردن: !باز"
        return (f"🔒 گروه قفل شد؛ فقط ادمین‌ها می‌توانند بنویسند.\n"
                f"خودکار بعد از {texts.fmt_remaining(minutes * 60)} باز می‌شود (یا با !باز).")

    async def _unlock_group(self, chat_id: int) -> Tuple[bool, str]:
        """Put back the rights the group had before the lock. -> (ok, error name)"""
        g = self.state.group(chat_id) or {}
        lock = g.get("lock")
        if not lock:
            return False, "not locked"
        try:
            await self.client(functions.messages.EditChatDefaultBannedRightsRequest(
                peer=chat_id,
                banned_rights=types.ChatBannedRights(until_date=None, **(lock.get("orig") or {}))))
        except Exception as e:
            self._rights_problem(chat_id, e)
            return False, type(e).__name__
        self.state.set_value(chat_id, "lock", None)
        return True, ""

    async def _g_unlock(self, event, cmd, sender, level) -> Optional[str]:
        chat_id = event.chat_id
        g = self.state.group(chat_id) or {}
        if not g.get("lock"):
            return "گروه توسط ربات قفل نشده است."
        ok, err = await self._unlock_group(chat_id)
        if ok:
            return "🔓 گروه باز شد؛ همه دوباره می‌توانند بنویسند."
        return f"❌ باز نشد ({err}). من باید ادمین با دسترسی «محدود کردن کاربران» باشم."

    async def _unlock_due(self) -> None:
        """Called every minute: open groups whose timed lock is over (or that were
        deactivated while locked - the bot must not leave a group locked)."""
        now = time.time()
        for cid, g in list(self.state.groups.items()):
            lock = g.get("lock")
            if not lock:
                continue
            timed_out = lock.get("until") is not None and now >= lock["until"]
            if not (timed_out or not self.state.is_active(cid)):
                continue
            ok, err = await self._unlock_group(cid)
            if ok:
                await self._notice(cid, "🔓 قفل گروه برداشته شد.", ttl=60)
            elif self._allow(("unlock-fail", cid), 3600):
                await self.notify_owner(
                    f"⚠️ نتوانستم قفل گروه «{g.get('title') or cid}» را باز کنم ({err}). "
                    "دسترسی ادمین من را بررسی کن یا خودت دسترسی «ارسال پیام» اعضا را روشن کن.")

    async def _g_slow(self, event, cmd: Command, sender, level) -> Optional[str]:
        chat_id = event.chat_id
        err = self._need_active(chat_id, level)
        if err:
            return err
        allowed = "، ".join(str(v) for v in SLOW_VALUES if v)
        if not cmd.args:
            cur = (self.state.group(chat_id) or {}).get("slow") or 0
            return (f"🐢 حالت آهسته: {cur or 'خاموش'}{' ثانیه' if cur else ''} (آخرین مقدارِ تنظیم‌شده با ربات)\n"
                    f"برای تغییر: !آهسته 30\nمقدارهای مجاز (ثانیه): {allowed}\nبرای خاموش‌کردن: !آهسته خاموش")
        if parse_switch(cmd.args[0]) is False:
            secs = 0
        else:
            d = parse_days(cmd.args[0])
            if not isinstance(d, int) or d not in SLOW_VALUES:
                return f"تلگرام فقط این مقدارها را (به ثانیه) می‌پذیرد: {allowed}\nبرای خاموش‌کردن: !آهسته خاموش"
            secs = d
        try:
            await self.client(functions.channels.ToggleSlowModeRequest(channel=chat_id, seconds=secs))
        except Exception as e:
            self._rights_problem(chat_id, e)
            return (f"❌ انجام نشد ({type(e).__name__}). حالت آهسته فقط در سوپرگروه کار می‌کند "
                    "و من باید ادمین با دسترسی «تغییر اطلاعات گروه» باشم.")
        self.state.set_value(chat_id, "slow", secs, await self._chat_title(event))
        return f"🐢 حالت آهسته: {secs} ثانیه." if secs else "✅ حالت آهسته خاموش شد."

    # ------------------------------------------------- welcome, rules, notes
    async def _g_welcome(self, event, cmd: Command, sender, level) -> Optional[str]:
        chat_id = event.chat_id
        err = self._need_active(chat_id, level)
        if err:
            return err
        rest = cmd.rest.strip()
        how = ("برای تنظیم: !خوشامد سلام {name} 🌹 به {group} خوش آمدی\n"
               "({name} = اسم عضو، {group} = اسم گروه؛ می‌توانی **درشت** هم بنویسی)\n"
               "برای خاموش‌کردن: !خوشامد خاموش")
        cur = (self.state.group(chat_id) or {}).get("welcome")
        if not rest:
            return (f"پیام خوشامد فعلی:\n{cur}\n\n" if cur else "پیام خوشامد تنظیم نشده.\n") + how
        if norm(rest) in REMOVE_WORDS or parse_switch(rest) is False:
            self.state.set_welcome(chat_id, None)
            return "⛔️ پیام خوشامد خاموش شد."
        if parse_switch(rest) is True:
            return "متن خوشامد را بعد از دستور بنویس.\n" + how
        self.state.set_welcome(chat_id, rest[:1000], await self._chat_title(event))
        return f"✅ پیام خوشامد ذخیره شد؛ {self.cfg.welcome_ttl} ثانیه بعد از ورود هر عضو نمایش داده می‌شود."

    async def _g_rules(self, event, cmd: Command, sender, level) -> Optional[str]:
        """The management form of !قوانین (a text, or «حذف»)."""
        chat_id = event.chat_id
        err = self._need_active(chat_id, level)
        if err:
            return err
        rest = cmd.rest.strip()
        if norm(rest) in REMOVE_WORDS:
            self.state.set_rules(chat_id, "")
            return "🗑 قوانین پاک شد."
        self.state.set_rules(chat_id, rest[:3000], await self._chat_title(event))
        return "✅ قوانین ذخیره شد. هر عضو با نوشتن «!قوانین» آن را می‌بیند."

    async def _public_rules(self, event, sender) -> None:
        chat_id = event.chat_id
        if not self.state.is_active(chat_id) or not self._allow(("rules", chat_id), 15):
            return
        rules = (self.state.group(chat_id) or {}).get("rules") or ""
        if rules:
            await self._reply(event, "📜 قوانین گروه\n\n" + rules, md=True)
        else:
            await self._reply(event, "هنوز قوانینی برای این گروه ثبت نشده.")

    async def _g_note(self, event, cmd: Command, sender, level) -> Optional[str]:
        chat_id = event.chat_id
        err = self._need_active(chat_id, level)
        if err:
            return err
        usage = ("فرمت: !یادداشت نام متن یادداشت\n"
                 "یا روی یک پیام ریپلای کن و بنویس: !یادداشت نام\n"
                 "اعضا با نوشتنِ «#نام» آن را می‌بینند.")
        name_tok, text = split_first(cmd.rest)
        name = norm(name_tok).lstrip("#")
        if not name or not NOTE_NAME_RE.match(name):
            return usage
        if not text and event.is_reply:
            r = await event.get_reply_message()
            text = (getattr(r, "message", "") or "").strip()
        if not text:
            return usage
        notes = self.state.notes(chat_id)
        if name not in notes and len(notes) >= MAX_NOTES:
            return f"حداکثر {MAX_NOTES} یادداشت برای هر گروه ممکن است."
        new = self.state.set_note(chat_id, name, text[:2000], await self._chat_title(event))
        return f"✅ یادداشت «{name}» {'ذخیره شد' if new else 'به‌روز شد'}. اعضا با نوشتن #{name} آن را می‌بینند."

    async def _g_delnote(self, event, cmd: Command, sender, level) -> Optional[str]:
        name = norm(cmd.raw[0]).lstrip("#") if cmd.raw else ""
        if not name:
            return "فرمت: !حذف‌یادداشت نام"
        return f"🗑 یادداشت «{name}» حذف شد." if self.state.remove_note(event.chat_id, name) \
            else "چنین یادداشتی نیست."

    async def _g_notes(self, event, cmd, sender, level) -> Optional[str]:
        notes = self.state.notes(event.chat_id)
        if not notes:
            return "هنوز یادداشتی ثبت نشده. !یادداشت نام متن"
        return "یادداشت‌ها:\n" + "\n".join(f"#{n}" for n in sorted(notes))

    async def _note_lookup(self, event, sender) -> bool:
        """A member wrote '#name' and there is such a note: show it."""
        m = NOTE_REQUEST_RE.match(norm(event.raw_text or ""))
        if not m:
            return False
        chat_id = event.chat_id
        name = m.group(1)
        text = self.state.notes(chat_id).get(name)
        if text is None or not self._allow(("note", chat_id, name), 10):
            return False
        await self._reply(event, text, md=True)
        return True

    # --------------------------------------------- may the group's own admins command the bot?
    async def _g_gadmins(self, event, cmd: Command, sender, level) -> Optional[str]:
        """«!مدیران روشن / خاموش»: the group's creator decides (after the bot is active here) whether the
        group's Telegram admins may command the bot too. Everybody who may command the bot can ask what it is."""
        chat_id = event.chat_id
        err = self._need_active(chat_id, level)
        if err:
            return err
        g = self.state.group(chat_id) or {}
        current = bool(g.get("gadmins"))
        sw = parse_switch(cmd.args[0]) if cmd.args else None
        if sw is None:
            return ("👥 دستور دادن ادمین‌های گروه به ربات: " + ("✅ روشن" if current else "⛔️ خاموش") + "\n"
                    + ("ادمین‌های تلگراییِ این گروه می‌توانند کلیدها، قفل، یادداشت و ... را عوض کنند.\n" if current
                       else "فعلاً فقط سازندهٔ گروه و مالک/ادمین‌های ربات می‌توانند به ربات دستور بدهند.\n")
                    + "تغییر (فقط سازندهٔ گروه): !مدیران روشن  یا  !مدیران خاموش")
        if level == "gadmin":
            return "این کلید را فقط سازندهٔ گروه (یا مالک ربات) عوض می‌کند."
        self.state.set_value(chat_id, "gadmins", sw, await self._chat_title(event))
        if sw:
            return ("✅ از حالا ادمین‌های این گروه هم می‌توانند به ربات دستور بدهند "
                    "(کلیدهای امنیتی، قفل، حالت آهسته، اعتماد، یادداشت، قوانین و ...).\n"
                    "فقط دست سازندهٔ گروه و مالک ربات می‌ماند: فعال/غیرفعال‌کردن ربات، بن‌همه و همین کلید.\n"
                    "برای برداشتن: !مدیران خاموش")
        return "⛔️ از حالا فقط سازندهٔ گروه و مالک/ادمین‌های ربات می‌توانند به ربات دستور بدهند."

    # ---------------------------------------------------------- shared ban list
    async def _do_gban(self, event, cmd: Command, by: int) -> str:
        try:
            uid, label, others = await self._target_user(event, cmd)
        except PickError as e:
            return f"❌ {e}"
        except Exception as e:
            return f"❌ کاربر پیدا نشد ({type(e).__name__})."
        if uid is None:
            return ("روی پیام آن شخص ریپلای کن و بنویس: !بن‌همه  (می‌توانی بعدش دلیل را هم بنویسی)\n"
                    "یا: !بن‌همه @username  /  !بن‌همه 123456789")
        if uid == self.cfg.owner_id or self.state.is_admin(uid) or (self.me is not None and uid == self.me.id):
            return "❌ مالک و ادمین‌های ربات (و خودِ ربات) را نمی‌شود بن‌همه کرد."
        note = " ".join(others)[:100]
        new = self.state.gban(uid, by, note)
        done, failed = await self._gban_everywhere(uid)
        text = f"🚫 {label or uid} {'به فهرست بن‌همه اضافه شد' if new else 'از قبل در فهرست بن‌همه بود'}"
        text += f"؛ در {done} گروه مسدود شد" if done else "؛ در هیچ گروهی مسدود نشد"
        if failed:
            text += f" و در {failed} گروه نشد (دسترسی ادمین یا شناخت کاربر؟)"
        return text + ".\nاز این به بعد در گروه‌های فعال اجازهٔ ورود ندارد."

    async def _do_ungban(self, event, cmd: Command) -> str:
        try:
            uid, label, _ = await self._target_user(event, cmd)
        except PickError as e:
            return f"❌ {e}"
        except Exception as e:
            return f"❌ کاربر پیدا نشد ({type(e).__name__})."
        if uid is None:
            return "فرمت: !رفع‌بن‌همه @username  یا  !رفع‌بن‌همه 123456789  (یا ریپلای)"
        if not self.state.ungban(uid):
            return "این کاربر در فهرست بن‌همه نبود."
        n = await self._ungban_everywhere(uid)
        return f"✅ {label or uid} از فهرست بن‌همه برداشته شد و در {n} گروه رفع مسدودی شد."

    async def _g_gban(self, event, cmd, sender, level) -> Optional[str]:
        return await self._do_gban(event, cmd, sender)

    async def _g_ungban(self, event, cmd, sender, level) -> Optional[str]:
        return await self._do_ungban(event, cmd)

    async def _o_gban(self, event, cmd: Command) -> str:
        return await self._do_gban(event, cmd, self.cfg.owner_id)

    async def _o_ungban(self, event, cmd: Command) -> str:
        return await self._do_ungban(event, cmd)

    async def _o_gbans(self, event, cmd: Command) -> str:
        if not self.state.gbans:
            return "فهرست بن‌همه خالی است. /gban ID"
        lines = []
        for uid, info in list(self.state.gbans.items())[:80]:
            note = f" — {info['note']}" if info.get("note") else ""
            lines.append(f"• {uid}{note}")
        extra = f"\n… و {len(self.state.gbans) - 80} نفر دیگر" if len(self.state.gbans) > 80 else ""
        return f"فهرست بن‌همه ({len(self.state.gbans)} نفر):\n" + "\n".join(lines) + extra

    # -------------------------------------------------------------- CAS test
    async def _o_castest(self, event, cmd: Command) -> str:
        if not self.cfg.cas_api_key:
            return "CAS_API_KEY تنظیم نشده؛ بدون آن بررسی CAS کار نمی‌کند."
        tok = norm(cmd.raw[0]) if cmd.raw else ""
        if not tok.isdigit():
            return "فرمت: /castest 123456789  (آیدی عددی یک کاربر)"
        loop = asyncio.get_running_loop()
        try:
            verdict, info = await loop.run_in_executor(
                None, cas_mod.check, int(tok), self.cfg.cas_api_key, self.cfg.cas_timeout)
        except cas_mod.CasAuthError:
            return "❌ کلید API رد شد (HTTP 401)."
        word = {True: "🚫 در فهرست اسپمرها هست", False: "✅ در فهرست نیست", None: "❓ نتیجه مشخص نیست"}[verdict]
        return f"{word}\nپاسخ خام (برای اطمینان از فرمت): {info}"
