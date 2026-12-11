"""Robots with an admin panel: press their buttons instead of publishing their messages.

Some robots (for example a music-channel robot) send their admins messages such as
    «📭 1 post waits in the queue. Sending is manual: press the button when you want.»
    [📥 ارسال صف انتشار (1)]
When this account is one of the robot's admins and the robot is switched to "press mode"
(/botmode @robot press), the account presses the button the owner named (/botbtn @robot ارسال صف انتشار)
by itself. The robot's messages are NOT forwarded / published to the destination channels.

Mixed into GroupGuard (see bot.py). Which button to press is decided in btnmatch.py (pure logic),
the settings of each robot live in state.py. Only inline *callback* buttons are ever pressed.

Safety, in short: nothing is pressed unless the owner named the button; a message that matches more
than three buttons is left alone; the same button of the same message is pressed once (again only if
its label changed, e.g. the counter, and at most three times); /pause stops everything; /botcap and an
hourly limit stop a runaway loop.
"""
from __future__ import annotations

import asyncio
import time
from collections import deque
from datetime import datetime
from typing import Dict, List, Tuple

from telethon.tl import functions

import btnmatch
from commands import Command, norm, split_first
from common import log
from state import MAX_BOT_BTNS

PRESS_DELAY = 3.0               # seconds to wait after a robot's message before pressing (it may still be editing it)
PRESS_GAP = 2.0                 # seconds between two presses
MAX_PRESSES_PER_MESSAGE = 3     # a message that keeps changing is pressed at most this often
PRESS_HOURLY_MAX = 30           # at most this many presses per robot in an hour (a loop breaker)
PRESS_QUEUE_LIMIT = 200
SEEN_LIMIT = 30                 # button texts remembered per robot (shown by /botbtn)
LOG_LIMIT = 8                   # presses remembered per robot (shown by /botbtn)
MANUAL_LOOK = 15                # /botpress looks at this many of the robot's latest messages ...
MANUAL_MAX_AGE = 24 * 3600      # ... if they are not older than this (seconds)

_PRESS_WORDS = frozenset({"press", "button", "buttons", "click", "btn", "دکمه", "دکمهزدن", "دکمهها", "زدن"})
_FORWARD_WORDS = frozenset({"forward", "publish", "fwd", "فوروارد", "انتشار", "پیشفرض"})
_ADD_WORDS = frozenset({"add", "افزودن", "اضافه"})
_RM_WORDS = frozenset({"rm", "remove", "del", "delete", "حذف", "لغو"})
_CLEAR_WORDS = frozenset({"clear", "پاک", "پاککن", "همه"})
_NETWORK_ERRORS = frozenset({"TimeoutError", "ConnectionError", "OSError"})


def _short(text: str, n: int = 40) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


class PressMixin:
    # ----------------------------------------------------------------- set-up
    def _init_press(self) -> None:
        self.press_queue: asyncio.Queue = asyncio.Queue()
        self.press_delay = PRESS_DELAY
        self.press_gap = PRESS_GAP
        self._press_pending = set()                              # (robot id, message id) waiting in the queue
        self._pressed: Dict[Tuple[int, int, bytes], list] = {}   # (robot, message, data) -> [label, presses, time]
        self._press_times: Dict[int, deque] = {}                 # robot -> monotonic times of its recent presses
        self._press_seen: Dict[int, Dict[str, str]] = {}         # robot -> {stem of a button text: latest text}
        self._press_log: Dict[int, deque] = {}                   # robot -> (time, button text, outcome) ...
        self._press_told: set = set()                            # robots whose first press the owner was told about

    def _press_handlers(self) -> dict:
        return {"botmode": self._o_botmode, "botbtn": self._o_botbtn, "botpress": self._o_botpress}

    def _prune_press(self) -> None:
        horizon = time.time() - 24 * 3600
        self._pressed = {k: v for k, v in self._pressed.items() if v[2] > horizon}
        if len(self._pressed) > 1000:
            newest = sorted(self._pressed.items(), key=lambda kv: kv[1][2])[-1000:]
            self._pressed = dict(newest)
        now = time.monotonic()
        for uid in list(self._press_times):
            q = self._press_times[uid]
            while q and now - q[0] > 3600:
                q.popleft()
            if not q:
                del self._press_times[uid]

    # ------------------------------------------------- what the robot sends us
    async def _robot_message(self, msg, uid: int) -> None:
        """A new or edited message of a robot in "press mode". It is never published. If it carries a
        button we were told to press, the press is queued."""
        buttons = btnmatch.callback_buttons(msg)
        if not buttons:
            return
        self._press_see(uid, buttons)
        patterns = self.state.bot_btns(uid)
        if not patterns:
            if self._allow(("press-nobtn", uid), 24 * 3600):
                label = self._bot_label(uid)
                seen = "\n".join(f"• {t}" for t in reversed(list(self._press_seen.get(uid, {}).values())))
                self._spawn(self.notify_owner(
                    f"ℹ️ ربات {label} در حالت دکمه‌زدن است ولی هنوز نگفته‌ای کدام دکمه را بزنم. "
                    f"دکمه‌هایی که دیدم:\n{seen}\nمثال: /botbtn {label} ارسال صف انتشار", silent=True))
            return
        if any(btnmatch.matches(b.text, p) for b in buttons for p in patterns):
            self._press_enqueue(uid, msg)

    def _press_enqueue(self, uid: int, msg) -> None:
        if self.state.paused:
            self._paused_note()
            return
        key = (uid, msg.id)
        if key in self._press_pending:
            return                          # waiting already; the job reads the message as it is by then
        if self.press_queue.qsize() >= PRESS_QUEUE_LIMIT:
            log.warning("press queue is full, dropping a message")
            return
        self._press_pending.add(key)
        self.press_queue.put_nowait((uid, msg.id, msg, time.monotonic() + self.press_delay))

    async def _press_worker(self) -> None:
        while True:
            uid, mid, msg, due = await self.press_queue.get()
            try:
                wait = due - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                self._press_pending.discard((uid, mid))
                await self._press_job(uid, mid, msg)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("pressing a button failed")
            finally:
                self.press_queue.task_done()

    async def _press_job(self, uid: int, mid: int, fallback) -> None:
        if self.state.paused:
            self._paused_note()
            return
        if uid not in self.state.bots or self.state.bot_mode(uid) != "press":
            return                           # switched back to forwarding (or removed) while it waited
        patterns = self.state.bot_btns(uid)
        if not patterns:
            return
        msg = await self._press_fetch(uid, mid, fallback)
        if msg is None:
            return
        await self._press_message(uid, msg, patterns)

    async def _press_fetch(self, uid: int, mid: int, fallback):
        """The message as it is NOW: the robot may have changed its buttons meanwhile.
        None if the robot deleted it; the message that arrived, if it cannot be read again."""
        try:
            return await self.client.get_messages(uid, ids=mid)
        except Exception as e:
            log.info("could not read message %s of robot %s again (%s)", mid, uid, type(e).__name__)
            return fallback

    # ------------------------------------------------------------- pressing
    async def _press_message(self, uid: int, msg, patterns: List[str]) -> List[str]:
        """Press the matching buttons of one message. Returns a line per button (for /botpress)."""
        buttons = btnmatch.callback_buttons(msg)
        self._press_see(uid, buttons)
        pick = btnmatch.choose(buttons, patterns)
        label = self._bot_label(uid)
        lines: List[str] = []
        if pick.too_many:
            lines.append("بیش از ۳ دکمهٔ این پیام با متن‌های مشخص‌شده جور است؛ هیچ‌کدام زده نشد")
            if self._allow(("press-many", uid), 3600):
                self._spawn(self.notify_owner(
                    f"⚠️ در یک پیام از {label} بیش از {btnmatch.MAX_BUTTONS_PER_MESSAGE} دکمه با متن‌های "
                    f"مشخص‌شده جور بود؛ از ترس اشتباه هیچ‌کدام را نزدم. متن دکمه را دقیق‌تر کن: /botbtn {label}"))
        for b in pick.locked:
            lines.append(f"«{_short(b.text)}» رمز دومرحله‌ای می‌خواهد؛ نمی‌توانم بزنم")
            if self._allow(("press-locked", uid), 24 * 3600):
                self._spawn(self.notify_owner(
                    f"⚠️ دکمهٔ «{_short(b.text)}» ربات {label} رمز دومرحله‌ای (2FA) می‌خواهد و من نمی‌توانم آن را بزنم."))
        pressed = 0
        for b in pick.chosen:
            if btnmatch.empty_counter(b.text):          # «(0)»: nothing waits, nothing to send
                lines.append(f"«{_short(b.text)}» ← شمارنده صفر است؛ چیزی برای ارسال نیست، نزدم")
                continue
            if pressed:
                await asyncio.sleep(self.press_gap)
            pressed += 1
            lines.append(f"«{_short(b.text)}» ← " + await self._press_one(uid, msg, b))
        return lines

    def _press_rate_ok(self, uid: int) -> bool:
        now = time.monotonic()
        q = self._press_times.setdefault(uid, deque())
        while q and now - q[0] > 3600:
            q.popleft()
        if len(q) >= PRESS_HOURLY_MAX:
            if self._allow(("press-hourly", uid), 3600):
                self._spawn(self.notify_owner(
                    f"⛔️ دکمه‌زدن برای {self._bot_label(uid)} در یک ساعت از {PRESS_HOURLY_MAX} بار گذشت؛ "
                    "برای جلوگیری از حلقه تا کمی بعد نمی‌زنم. اگر عادی است، چند دقیقه بعد خودش ادامه می‌دهد."))
            return False
        return True

    async def _press_one(self, uid: int, msg, b: btnmatch.Button, force: bool = False) -> str:
        """Press one button. Returns a short Persian outcome (for /botpress and the history).
        `force` (the owner asked for it) ignores "already pressed" but not the limits."""
        key = (uid, msg.id, b.data)
        now_label = btnmatch.label(b.text)
        prev = self._pressed.get(key)
        if prev is not None and not force:
            if prev[0] == now_label:
                return "قبلاً زده شده بود"
            if prev[1] >= MAX_PRESSES_PER_MESSAGE:
                return "این پیام چند بار زده شده؛ دیگر نمی‌زنم"
        if not self._press_rate_ok(uid):
            return "نزدم: سقف ساعتی"
        if not self._cap_ok(uid):
            return "نزدم: سقف روزانه (/botcap)"
        self._press_times.setdefault(uid, deque()).append(time.monotonic())
        self._pressed[key] = [now_label, (prev[1] if prev else 0) + 1, time.time()]
        try:
            ans = await self._retry(lambda: self.client(functions.messages.GetBotCallbackAnswerRequest(
                peer=uid, msg_id=msg.id, data=b.data)))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            return self._press_failed(uid, key, prev, b, e)
        toast = " ".join((getattr(ans, "message", None) or "").split())
        self._press_done(uid, b, toast, answered=True)
        return "زده شد" + (f" — جواب ربات: «{toast}»" if toast else "")

    def _press_done(self, uid: int, b: btnmatch.Button, toast: str, answered: bool) -> None:
        outcome = "زده شد" if answered else "زده شد (ربات جواب نداد)"
        if toast:
            outcome += f" — «{_short(toast, 60)}»"
        self._press_log.setdefault(uid, deque(maxlen=LOG_LIMIT)).append((time.time(), b.text, outcome))
        label = self._bot_label(uid)
        if uid not in self._press_told:
            self._press_told.add(uid)
            text = f"🔘 دکمهٔ «{_short(b.text)}» ربات {label} را زدم."
            if toast:
                text += f"\nجواب ربات: «{toast}»"
            text += f"\n(از این به بعد هر بار خبر نمی‌دهم؛ تاریخچه: /botbtn {label})"
            self._spawn(self.notify_owner(text, silent=True))
        if not answered and self._allow(("press-noanswer", uid), 6 * 3600):
            self._spawn(self.notify_owner(
                f"⚠️ دکمهٔ «{_short(b.text)}» ربات {label} را زدم ولی تلگرام می‌گوید ربات جواب نداد. "
                "ممکن است کارش را کرده باشد (کانال را ببین)؛ اگر ربات خاموش بود، بعداً: "
                f"/botpress {label}"))

    def _press_failed(self, uid: int, key, prev, b: btnmatch.Button, exc: Exception) -> str:
        name = type(exc).__name__
        if name == "BotResponseTimeoutError":
            # the press reached the robot; it only did not answer Telegram in time
            self._press_done(uid, b, "", answered=False)
            return "زده شد، ولی ربات جواب نداد"
        if name != "DataInvalidError":           # not delivered: a later edit or /botpress may try again
            if prev is None:
                self._pressed.pop(key, None)
            else:
                self._pressed[key] = prev
        if name in ("MessageIdInvalidError", "MsgIdInvalidError"):
            log.info("a message of robot %s is gone", uid)
            return "پیام دیگر وجود ندارد"
        if name == "FloodWaitError":
            why = "تلگرام موقتاً سرعت را محدود کرد؛ چند دقیقه بعد دوباره امتحان کن"
        elif name == "DataInvalidError":
            why = "تلگرام دادهٔ این دکمه را نپذیرفت"
        elif name == "PeerIdInvalidError":
            why = "ربات پیدا نشد؛ از همین اکانت یک‌بار روی آن ربات Start بزن"
        elif name in _NETWORK_ERRORS:
            why = "مشکل شبکه"
        else:
            why = f"خطای ناشناخته ({name})"
        self._press_log.setdefault(uid, deque(maxlen=LOG_LIMIT)).append((time.time(), b.text, "نشد: " + why))
        log.warning("pressing a button of robot %s failed: %s", uid, name)
        if self._allow(("press-fail", uid, name), 3600):
            self._spawn(self.notify_owner(
                f"⚠️ نتوانستم دکمهٔ «{_short(b.text)}» ربات {self._bot_label(uid)} را بزنم: {why}."))
        return "نشد: " + why

    # -------------------------------------------- what has been seen / done
    def _press_see(self, uid: int, buttons: List[btnmatch.Button]) -> None:
        """Remember the button texts a robot sends, so /botbtn can show them (the counter is folded)."""
        if not buttons:
            return
        seen = self._press_seen.setdefault(uid, {})
        for b in buttons:
            text = " ".join(b.text.split())
            if not text:
                continue
            key = btnmatch.stem(text) or text
            seen.pop(key, None)             # put it last again: the newest are the most useful
            seen[key] = text
        while len(seen) > SEEN_LIMIT:
            seen.pop(next(iter(seen)))

    def _press_report(self, uid: int) -> str:
        label = self._bot_label(uid)
        patterns = self.state.bot_btns(uid)
        lines = [f"🔘 دکمه‌های ربات {label}"]
        if self.state.bot_mode(uid) == "press":
            lines.append("حالت: دکمه‌زدن ✅ (پیام‌های این ربات در کانال‌ها منتشر نمی‌شود)")
        else:
            lines.append(f"حالت: فوروارد (پیام‌های ربات منتشر می‌شود). برای دکمه‌زدن: /botmode {label} press")
        if patterns:
            lines.append("دکمه‌هایی که می‌زنم:")
            lines += [f" {i}) {p}" for i, p in enumerate(patterns, 1)]
        else:
            lines.append("هنوز نگفته‌ای کدام دکمه را بزنم.")
        seen = list(reversed(list(self._press_seen.get(uid, {}).values())))
        if seen:
            lines.append("دکمه‌هایی که تا حالا در پیام‌های این ربات دیده‌ام (تازه‌ترین بالا):")
            for text in seen:
                mark = "   ← می‌زنم" if any(btnmatch.matches(text, p) for p in patterns) else ""
                lines.append(f" • {text}{mark}")
        else:
            lines.append("هنوز دکمه‌ای در پیام‌های این ربات ندیده‌ام (از وقتی که من روشن شده‌ام).")
        history = list(self._press_log.get(uid, ()))
        if history:
            tz = self._tz()[0]
            lines.append("آخرین دکمه‌زدن‌ها:")
            for ts, text, outcome in reversed(history[-5:]):
                when = datetime.fromtimestamp(ts, tz).strftime("%m-%d %H:%M")
                lines.append(f" • {when}  «{_short(text)}» ← {outcome}")
        return "\n".join(lines)

    # ------------------------------------------------------------- commands
    async def _o_botmode(self, event, cmd: Command) -> str:
        usage = ("فرمت (حالت یک ربات):\n"
                 "/botmode @robot press  ← به‌جای منتشرکردن پیام‌های این ربات، دکمه‌های مشخص‌شده‌اش را بزن\n"
                 "/botmode @robot press ارسال صف انتشار  ← همین را بزن، و متن دکمه را هم ثبت کن\n"
                 "/botmode @robot forward  ← (حالت عادی) پیام‌های ربات در کانال‌ها منتشر شود")
        first, rest = split_first(cmd.rest)
        if not first:
            return usage
        uid = self._find_bot(first)
        if uid is None:
            return "این ربات در فهرست نیست. اول /addbot @robot  (فهرست: /bots)"
        label = self._bot_label(uid)
        word, text = split_first(rest)
        w = norm(word)
        if not w:
            now = ("دکمه‌زدن" if self.state.bot_mode(uid) == "press" else "فوروارد (انتشار پیام‌ها)")
            return f"حالتِ {label} الان: {now}\n" + usage
        if w in _FORWARD_WORDS:
            self.state.set_bot_mode(uid, "forward")
            return f"✅ {label} در حالت فوروارد است: پیام‌هایش در کانال‌های مقصد منتشر می‌شود. (دکمه‌ها دیگر زده نمی‌شود.)"
        if w not in _PRESS_WORDS:
            return f"❌ «{word}» را نفهمیدم.\n" + usage
        self.state.set_bot_mode(uid, "press")
        out = [f"✅ {label} در «حالت دکمه‌زدن» است: پیام‌هایش دیگر در کانال‌های مقصد منتشر نمی‌شود؛ "
               "به‌جایش دکمه‌هایی را که مشخص کنی خودم می‌زنم."]
        if text:
            out.append(self._add_btn(uid, text))
        if not self.state.bot_btns(uid):
            out.append(f"⚠️ هنوز نگفته‌ای کدام دکمه را بزنم؛ تا نگویی هیچ دکمه‌ای را نمی‌زنم. مثال:\n"
                       f"/botbtn {label} ارسال صف انتشار")
        out.append("ℹ️ اکانت ربات (یوزربات) باید در خودِ آن ربات «ادمین» باشد تا پیام‌های مدیریتی‌اش را برای "
                   "این اکانت هم بفرستد (از پنل خود آن ربات ادمین‌اش کن). راهنما: /help ربات")
        return "\n".join(out)

    def _add_btn(self, uid: int, text: str) -> str:
        """Name one more button for a robot; the answer is a line of text for the owner."""
        label = self._bot_label(uid)
        res = self.state.add_bot_btn(uid, text)
        shown = " ".join(text.split())
        if res == "invalid":
            return ("❌ متن دکمه باید حداقل دو حرف باشد (فقط ایموجی کافی نیست) و بیشتر از "
                    f"{btnmatch.MAX_PATTERN_LEN} حرف نباشد.\nمثال: /botbtn {label} ارسال صف انتشار")
        if res == "exists":
            return f"ℹ️ «{shown}» از قبل در فهرست دکمه‌های {label} بود."
        if res == "full":
            return f"❌ برای هر ربات حداکثر {MAX_BOT_BTNS} متن دکمه می‌شود؛ یکی را حذف کن: /botbtn {label} rm 1"
        out = [f"✅ از این پس در پیام‌های {label} دکمه‌ای را که «{shown}» در متنش باشد می‌زنم."]
        if btnmatch.approving(shown):
            out.append("⚠️ حواست باشد: این دکمه «تأیید» است؛ یعنی هر چیزی که برای تأیید بیاید، بدون اینکه آدمی "
                       "نگاهش کند، خودکار تأیید می‌شود.")
        seen = list(self._press_seen.get(uid, {}).values())
        if not any(btnmatch.matches(t, shown) for t in seen):
            out.append("ℹ️ هنوز دکمه‌ای با این متن در پیام‌های ربات ندیده‌ام. درست نوشته‌ای؟ "
                       f"با /botbtn {label} دکمه‌هایی که دیده‌ام را ببین.")
        if self.state.bot_mode(uid) != "press":
            out.append(f"⚠️ حالت این ربات هنوز «فوروارد» است و دکمه‌ای زده نمی‌شود. برای دکمه‌زدن: /botmode {label} press")
        return "\n".join(out)

    async def _o_botbtn(self, event, cmd: Command) -> str:
        usage = ("فرمت:\n"
                 "/botbtn @robot  ← دکمه‌هایی که می‌زنم و دکمه‌هایی که دیده‌ام\n"
                 "/botbtn @robot ارسال صف انتشار  ← این دکمه را بزن (متنِ دکمه، یا بخشی از آن)\n"
                 "/botbtn @robot rm 1  ← حذف (شمارهٔ فهرست یا خودِ متن)   |   /botbtn @robot clear  ← حذف همه\n"
                 "اول حالت ربات را روی دکمه‌زدن بگذار: /botmode @robot press")
        first, rest = split_first(cmd.rest)
        if not first:
            return usage
        uid = self._find_bot(first)
        if uid is None:
            return "این ربات در فهرست نیست. اول /addbot @robot  (فهرست: /bots)"
        label = self._bot_label(uid)
        word, text = split_first(rest)
        w = norm(word)
        if not w:
            return self._press_report(uid) + "\n\n" + usage
        if w in _CLEAR_WORDS and not text:
            n = self.state.clear_bot_btns(uid)
            return f"✅ {n} متن دکمه حذف شد؛ تا متن تازه‌ای نگویی چیزی را نمی‌زنم." if n else "فهرست از قبل خالی بود."
        if w in _RM_WORDS:
            if not text:
                return f"کدام؟ مثال: /botbtn {label} rm 1"
            have = self.state.bot_btns(uid)
            target = text
            n = norm(text)
            if n.isdigit() and 1 <= int(n) <= len(have):
                target = have[int(n) - 1]
            if self.state.remove_bot_btn(uid, target):
                return f"✅ «{target}» از دکمه‌های {label} حذف شد."
            return "این متن در فهرست نیست.\n" + self._press_report(uid)
        if w in _ADD_WORDS:
            if not text:
                return usage
        else:
            text = rest
        return self._add_btn(uid, text)

    async def _o_botpress(self, event, cmd: Command) -> str:
        usage = ("فرمت: /botpress @robot\n"
                 "← همین حالا، در ۱۵ پیام آخر ربات (تا ۲۴ ساعت پیش)، آخرین پیامی را که دکمهٔ مشخص‌شده دارد پیدا می‌کنم "
                 "و دکمه را می‌زنم. برای وقتی که سرور خواب بود و پیام ربات را از دست داده‌ام.")
        first, _ = split_first(cmd.rest)
        if not first:
            return usage
        uid = self._find_bot(first)
        if uid is None:
            return "این ربات در فهرست نیست. /bots"
        label = self._bot_label(uid)
        if self.state.bot_mode(uid) != "press":
            return f"{label} در حالت دکمه‌زدن نیست: /botmode {label} press"
        patterns = self.state.bot_btns(uid)
        if not patterns:
            return f"هنوز نگفته‌ای کدام دکمه را بزنم: /botbtn {label} ارسال صف انتشار"
        if self.state.paused:
            return "⏸ انتشار متوقف است؛ دکمه‌ای نمی‌زنم. برای ادامه: /resume"
        try:
            msgs = list(await self.client.get_messages(uid, limit=MANUAL_LOOK) or [])
        except Exception as e:
            return (f"❌ نتوانستم پیام‌های ربات را بخوانم ({type(e).__name__}). "
                    "از همین اکانت یک‌بار روی آن ربات Start بزن.")
        cutoff = time.time() - MANUAL_MAX_AGE
        fresh = []
        for m in msgs:
            when = getattr(m, "date", None)
            if getattr(m, "out", False) or (when is not None and when.timestamp() < cutoff):
                continue
            fresh.append(m)
        lines: List[str] = []
        done = set()
        for p in patterns:
            found = False
            for m in fresh:                           # newest first
                pick = btnmatch.choose(btnmatch.callback_buttons(m), [p])
                if pick.too_many:
                    lines.append(f"• «{p}» ← بیش از ۳ دکمهٔ یک پیام را می‌گیرد؛ دقیق‌ترش کن")
                    found = True
                    break
                if not pick.chosen:
                    continue
                found = True
                for b in pick.chosen:
                    if (m.id, b.data) in done:
                        continue
                    if btnmatch.empty_counter(b.text):
                        lines.append(f"• «{_short(b.text)}» ← شمارنده صفر است؛ چیزی برای ارسال نیست، نزدم")
                        continue
                    if done:
                        await asyncio.sleep(self.press_gap)
                    done.add((m.id, b.data))
                    lines.append(f"• «{_short(b.text)}» ← " + await self._press_one(uid, m, b, force=True))
                break
            if not found:
                lines.append(f"• «{p}» ← در پیام‌های اخیر ربات پیدا نشد")
        return f"🔘 {label}:\n" + "\n".join(lines)
