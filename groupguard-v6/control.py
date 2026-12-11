"""The owner's commands for the settings of version 6 (the table of settings is in knobs.py):

  /set            the settings for everybody (the global level)
  /srcset @ch     the settings of one source channel     (/srcset all ... = every source)
  /dstset @ch     the settings of one destination        (/dstset all ... = every destination); also the
                  replace / strip rules of that destination alone
  /mute @ch 2h    silence one channel (a source or a destination) for a while, or until /unmute
  /unmute @ch     bring it back

A setting that is not set on a channel is taken from the level above (destination > source > global > built-in
default); «off» is a value of its own, so one channel can switch off what the global level switched on.
"""
from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional, Tuple

import knobs as kn
import texts
import windows
from commands import Command, norm, parse_days
from knobs import Knob

ALL_WORDS = frozenset({"all", "همه", "*"})
MAX_MUTE = 90 * 86400
MAX_RULES = 20                      # replace rules / strip rules of one destination
SCOPE_COMMAND = {"g": "/set", "s": "/srcset @کانال", "d": "/dstset @کانال"}
UNIT_WORD = {"s": "ثانیه", "m": "دقیقه", "h": "ساعت"}

SRC_WORDS = frozenset({"src", "source", "مبدا", "مبدأ", "مبداها"})
DST_WORDS = frozenset({"dst", "destination", "مقصد", "مقصدها"})
REP_WORDS = frozenset({"rep", "جایگزین", "جایگزینی"})
UNREP_WORDS = frozenset({"unrep", "حذفجایگزین", "حذفجایگزینی"})
STRIP_WORDS = frozenset({"strip", "حذفخط"})
UNSTRIP_WORDS = frozenset({"unstrip", "نگهخط"})
RULES_WORDS = frozenset({"rules", "قانونها", "قوانین"})

# what a settings that only works for copied posts is called (the hint after setting it)
COPY_ONLY = frozenset({"footer", "srclink", "buttons", "clean"})

# an example value for the help of each setting (any not listed here: made from its kind)
EXAMPLES = {
    "hold": "90s", "stale": "30m", "rate": "30", "quiet": "23:00-07:00", "mode": "copy",
    "footer": "📢 @mychannel", "srclink": "on", "buttons": "on", "clean": "all", "digest": "30m",
    "review": "10m", "cap": "20", "prio": "9", "silence": "6h", "autocopy": "on", "edits": "on",
    "minlen": "30", "linkonly": "on", "nofwd": "on", "ad": "on", "lang": "fa", "poll": "10m",
    "catchup": "6h", "report": "21:00", "dry": "on",
}


def _after(rest: str, n: int) -> str:
    """`rest` without its first n words (line breaks inside what is left are kept)."""
    s = (rest or "").lstrip()
    for _ in range(n):
        parts = s.split(None, 1)
        s = parts[1].lstrip() if len(parts) > 1 else ""
    return s.strip()


def split_rule(text: str) -> Tuple[str, str]:
    """«old => new» / «old new» / «old»  ->  (old, new); the same reading as /addrep."""
    text = (text or "").strip()
    for sep in ("=>", "→", "->"):
        if sep in text:
            find, to = (p.strip() for p in text.split(sep, 1))
            return find, to
    parts = text.split(None, 1)
    if not parts:
        return "", ""
    return parts[0], (parts[1].strip() if len(parts) > 1 else "")


class ControlMixin:
    def _control_handlers(self) -> dict:
        return {
            "set": self._o_set,
            "srcset": lambda e, c: self._o_chanset(e, c, "s"),
            "dstset": lambda e, c: self._o_chanset(e, c, "d"),
            "mute": self._o_mute,
            "unmute": self._o_unmute,
        }

    # ================================================================================ showing
    def _fmt_when(self, ts: float) -> str:
        tz, name = self._tz()
        return datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d %H:%M") + f" به وقتِ {name}"

    def _mute_text(self, info: Optional[dict]) -> str:
        m = (info or {}).get("muted")
        if m is None:
            return ""
        if m < 0:
            return "در سکوت است (تا وقتی /unmute بزنی)"
        return f"در سکوت است؛ {texts.fmt_remaining(m - self._now())} دیگر برمی‌گردد (تا {self._fmt_when(m)})"

    def _chan_note(self, info: dict) -> str:
        """Small marks after a channel in lists (/srcs, /dsts): muted, own settings."""
        marks = []
        if self._is_muted(info):
            marks.append("🔕")
        if info.get("nf"):
            marks.append("🔒")
        o = info.get("o")
        if isinstance(o, dict) and o:
            marks.append("⚙️")
        return (" " + "".join(marks)) if marks else ""

    def _defaults_for(self, scope: str) -> dict:
        """What a setting is when nothing is set anywhere, but the answer does not come from the table."""
        return {"mode": (self._copy_mode(), "از /mode")} if scope == "d" else {}

    def _example_lines(self, knob: Knob, prefix: str) -> List[str]:
        name = knob.name
        ex = EXAMPLES.get(name, "on" if knob.kind == "bool" else "")
        out: List[str] = []
        if knob.kind == "list":
            out += [f"اضافه‌کردن: {prefix} {name} add عبارت",
                    f"حذفِ یکی: {prefix} {name} rm عبارت",
                    f"جایگزینِ همه: {prefix} {name} عبارت۱ | عبارت۲",
                    f"پاک‌کردنِ همه: {prefix} {name} off"]
            return out
        out.append(f"عوض‌کردن: {prefix} {name} {ex}".rstrip())
        if knob.kind == "choice":
            out.append("یکی از این‌ها: " + "، ".join(knob.choices))
        if knob.kind == "dur":
            out.append(f"(عدد بدون واحد یعنی {UNIT_WORD.get(knob.dunit, 'دقیقه')}؛ مثل 30m، 2h، 90s)")
        if knob.name != "mode":
            out.append(f"خاموش: {prefix} {name} off")
        out.append(f"برگشت به حالتِ پیش‌فرض / سطحِ بالاتر: {prefix} {name} default")
        return out

    def _where(self, name: str, levels: Tuple[Optional[dict], ...]) -> str:
        if kn.has(levels[0], name):
            return ""
        if any(kn.has(lv, name) for lv in levels[1:]):
            return " (از سطح بالاتر)"
        return " (پیش‌فرض)"

    def _knob_detail(self, knob: Knob, scope: str, levels: Tuple[Optional[dict], ...], prefix: str,
                     target: str) -> str:
        lines = [f"📌 {knob.label} [{knob.name}]" + (f" — {target}" if target else ""), knob.help]
        if knob.kind == "list":
            mine = kn.get(levels[0], knob.name)
            lines.append("فهرستِ همین‌جا: " + kn.show(knob, mine))
            for i, words in kn.lists(knob.name, *levels[1:]):
                lines.append("فهرستِ سطح بالاتر: " + "، ".join(words))
        else:
            val = kn.effective(knob.name, *levels)
            if knob.name == "mode" and not any(kn.has(lv, "mode") for lv in levels):
                val = self._copy_mode()
            lines.append(f"الان: {kn.show(knob, val)}{self._where(knob.name, levels)}")
        lines.append("")
        lines += self._example_lines(knob, prefix)
        return "\n".join(lines)

    def _overview(self, scope: str, levels: Tuple[Optional[dict], ...], prefix: str, title: str,
                  head: Optional[List[str]] = None) -> str:
        lines = [title] + (head or [])
        lines += kn.lines(scope, *levels, defaults=self._defaults_for(scope))
        if scope == "d":
            rules = self._rule_lines(levels[0])
            if rules:
                lines.append("")
                lines += rules
        lines.append("")
        lines.append(f"یک تنظیم را ببین: {prefix} نام   |   عوض‌کردن: {prefix} نام مقدار")
        lines.append(f"خاموش: {prefix} نام off   |   برگشت به پیش‌فرض: {prefix} نام default")
        return "\n".join(lines)

    @staticmethod
    def _rule_lines(info: Optional[dict]) -> List[str]:
        reps = kn.get(info, "reps") or []
        strips = kn.get(info, "strips") or []
        lines: List[str] = []
        if reps:
            lines.append("جایگزینی‌های مخصوصِ این مقصد (فقط برای پست‌های کپی‌شده):")
            lines += [f"• «{a}» ← «{b}»" for a, b in reps]
        if strips:
            lines.append("خط‌هایی که فقط برای این مقصد حذف می‌شوند:")
            lines += [f"• «{s}»" for s in strips]
        return lines

    # ================================================================================ /set /srcset /dstset
    async def _o_set(self, event, cmd: Command) -> str:
        g = self.state.settings
        if cmd.raw and cmd.args[0] in SRC_WORDS | DST_WORDS:        # «/تنظیم مبدأ @channel ...» = /srcset ...
            src = cmd.args[0] in SRC_WORDS
            shifted = Command("srcset" if src else "dstset", cmd.args[1:], cmd.raw[1:], _after(cmd.rest, 1))
            return await self._o_chanset(event, shifted, "s" if src else "d")
        if not cmd.raw:
            return (self._overview("g", (g,), "/set", "⚙️ تنظیم‌های کلی (برای همهٔ کانال‌ها؛ هر مبدأ و مقصد می‌تواند "
                                   "تنظیمِ خودش را هم داشته باشد)")
                    + "\nمبدأها: /srcset   |   مقصدها: /dstset   |   سکوت: /mute")
        return self._knob_command("g", [(None, g)], cmd, 0, "/set")

    def _scope_store(self, scope: str) -> Dict[int, dict]:
        return self.state.sources if scope == "s" else self.state.targets

    async def _o_chanset(self, event, cmd: Command, scope: str) -> str:
        store = self._scope_store(scope)
        word = "srcset" if scope == "s" else "dstset"
        role = "مبدأ" if scope == "s" else "مقصد"
        add = "/addsrc" if scope == "s" else "/adddst"
        if not cmd.raw:
            return self._chan_index(scope, word, role, add)
        tok = cmd.raw[0]
        if norm(tok) in ALL_WORDS:
            ids = list(store)
            if not ids:
                return f"هنوز کانال {role} ثبت نشده. {add} @channel"
        else:
            cid = self._find_channel(store, tok)
            if cid is None:
                other = self.state.targets if scope == "s" else self.state.sources
                if self._find_channel(other, tok) is not None:
                    return (f"❌ «{tok}» کانال {'مقصد' if scope == 's' else 'مبدأ'} است؛ "
                            f"برایش از /{'dstset' if scope == 's' else 'srcset'} استفاده کن.")
                if kn.find(tok) is not None:
                    return f"❌ اول کانال را بنویس:  /{word} @channel {tok} مقدار"
                return f"❌ «{tok}» جزو کانال‌های {role} نیست. فهرست: /{'srcs' if scope == 's' else 'dsts'}"
            ids = [cid]
        prefix = f"/{word} {tok}"
        if len(cmd.raw) == 1:
            if len(ids) > 1:
                return f"برای «همه» یک تنظیم و مقدار بنویس. مثال:  /{word} all {'cap 30' if scope == 's' else 'mode copy'}"
            cid = ids[0]
            info = store[cid]
            head = []
            if self._is_muted(info):
                head.append("🔕 " + self._mute_text(info))
            if scope == "s" and info.get("nf"):
                head.append("🔒 این کانال فوروارد را بسته؛ پست‌هایش خودکار کپی می‌شود (autocopy).")
            return self._overview(scope, (info, self.state.settings), prefix,
                                  f"⚙️ تنظیم‌های {role} {self._chan_label(cid, info)}", head)
        sub = norm(cmd.raw[1])
        if scope == "d" and len(ids) == 1:
            if sub in REP_WORDS | UNREP_WORDS | STRIP_WORDS | UNSTRIP_WORDS | RULES_WORDS:
                return self._dst_rules(ids[0], store[ids[0]], sub, _after(cmd.rest, 2), prefix)
        return self._knob_command(scope, [(c, store[c]) for c in ids], cmd, 1, prefix)

    def _chan_index(self, scope: str, word: str, role: str, add: str) -> str:
        store = self._scope_store(scope)
        if not store:
            return f"هنوز کانال {role} ثبت نشده. {add} @channel"
        lines = [f"⚙️ کانال‌های {role} و تنظیم‌هایشان:"]
        for cid, info in store.items():
            n = len(info.get("o") or {})
            extra = f" — {n} تنظیمِ مخصوص" if n else ""
            lines.append(f"• {self._chan_label(cid, info)}{self._chan_note(info)}{extra}")
        lines.append("")
        lines.append(f"دیدنِ تنظیم‌های یکی: /{word} @channel")
        lines.append(f"عوض‌کردن: /{word} @channel نام مقدار   (مثال: /{word} @channel "
                     f"{'cap 30' if scope == 's' else 'mode copy'})")
        lines.append(f"برای همه: /{word} all نام مقدار")
        lines.append("🔕 = در سکوت   🔒 = فوروارد را بسته   ⚙️ = تنظیمِ مخصوصِ خودش را دارد")
        return "\n".join(lines)

    def _knob_command(self, scope: str, holders: List[Tuple[Optional[int], dict]], cmd: Command, skip: int,
                      prefix: str) -> str:
        """`/set name value`, `/srcset @ch name value` ...: `skip` words (the channel) come before the name."""
        raw = cmd.raw
        name_word = raw[skip] if len(raw) > skip else ""
        knob = kn.find(name_word)
        names = "، ".join(k.words[0] for k in kn.for_scope(scope))
        if knob is None:
            return f"❌ «{name_word}» را نمی‌شناسم. تنظیم‌های این بخش:\n{names}\n(توضیحِ هرکدام: {prefix} نام)"
        if scope not in knob.scopes:
            where = [SCOPE_COMMAND[s] for s in "gsd" if s in knob.scopes]
            return f"❌ «{knob.label}» اینجا نیست؛ آن را با " + " یا ".join(where) + " بزن."
        words = cmd.args[skip + 1:]
        text = _after(cmd.rest, skip + 1)
        single = len(holders) == 1
        levels_of = lambda info: (info, self.state.settings) if scope != "g" else (info,)     # noqa: E731
        if not words:
            if not single:
                return "یک مقدار هم بنویس. مثال:  " + prefix + f" {knob.name} {EXAMPLES.get(knob.name, 'on')}"
            cid, info = holders[0]
            target = self._chan_label(cid, info) if cid is not None else ""
            return self._knob_detail(knob, scope, levels_of(info), prefix, target)
        results: List[str] = []
        changed = 0
        shown = None
        for cid, info in holders:
            cur = kn.get(info, knob.name)
            ok, val, err = kn.parse_value(knob, words, text, cur)
            label = self._chan_label(cid, info) if cid is not None else ""
            if not ok:
                if single:
                    return "❌ " + err + "\n\n" + "\n".join(self._example_lines(knob, prefix))
                results.append(f"❌ {label}: {err}")
                continue
            kn.put(info, knob.name, val)
            changed += 1
            shown = (val, info)
            if single:
                results.append(self._done_line(knob, scope, val, info, label))
        if changed:
            self.state.touch()
        if single and changed:
            val, info = shown
            hint = self._hints(knob, scope, val, info)
            return "\n".join(results + ([hint] if hint else []))
        if single:
            return "\n".join(results)
        if changed:
            val, info = shown
            head = (f"✅ {knob.label}: " + ("به حالت پیش‌فرض برگشت" if val is kn.UNSET else kn.show(knob, val))
                    + f" — برای {changed} کانال")
            hint = self._hints(knob, scope, val, info)
            return "\n".join([head] + results + ([hint] if hint else []))
        return "\n".join(results)

    def _done_line(self, knob: Knob, scope: str, val, info: dict, label: str) -> str:
        where = "" if scope == "g" else f" — {label}"
        if val is kn.UNSET:
            levels = (info, self.state.settings) if scope != "g" else (info,)
            now = kn.effective(knob.name, *levels)
            if knob.name == "mode" and not any(kn.has(lv, "mode") for lv in levels):
                now = self._copy_mode()
            if knob.kind == "list":
                return f"✅ {knob.label}: فهرستِ همین‌جا پاک شد{where}"
            return f"✅ {knob.label}: به حالتِ پیش‌فرض / سطحِ بالاتر برگشت{where}. الان: {kn.show(knob, now)}"
        return f"✅ {knob.label}: {kn.show(knob, val)}{where}"

    # ------------------------------------------------------------------ hints after a change
    def _copies_anywhere(self) -> bool:
        """Is there any way a post is copied now (the global mode, a destination with its own mode, a source that
        forbids forwarding)?"""
        if self._copy_mode() == "copy":
            return True
        if any(kn.get(i, "mode") == "copy" for i in self.state.targets.values()):
            return True
        return any(i.get("nf") for i in self.state.sources.values())

    def _hints(self, knob: Knob, scope: str, val, info: dict) -> str:
        name = knob.name
        if val is kn.UNSET:
            return ""
        out: List[str] = []
        on = val not in (False, 0, "", "off", "any", None, [])
        if name in COPY_ONLY and on:
            if scope == "d":
                mode = kn.get(info, "mode") or self._copy_mode()
                if mode != "copy":
                    out.append("ℹ️ این فقط روی پست‌های «کپی‌شده» اثر دارد؛ برای این مقصد حالتِ ارسال الان فوروارد است: "
                               "/dstset @کانال mode copy")
            elif not self._copies_anywhere():
                out.append("ℹ️ این فقط روی پست‌های «کپی‌شده» اثر دارد؛ حالتِ انتشار الان فوروارد است. "
                           "برای کپی: /mode copy  (یا فقط برای یک مقصد: /dstset @کانال mode copy)")
        if name in ("quiet", "report") and on:
            _tz, tzname = self._tz()
            out.append(f"🕒 ساعت‌ها به وقتِ {tzname} است (تغییر: /tz).")
        if name == "quiet" and on:
            out.append("پست‌ها در این ساعت‌ها نگه داشته می‌شوند و بعد از پایانش یکی‌یکی (با فاصله) می‌روند.")
        if name == "dry" and on:
            out.append("⚠️ حالتِ آزمایشی روشن است: هیچ پستی منتشر نمی‌شود! برای برگشت: /set dry off")
        if name == "poll" and not on:
            out.append("ℹ️ ربات فقط یک‌بار بعد از روشن‌شدن سر می‌زند؛ پست‌هایی که خبرشان نرسد بعداً جبران نمی‌شوند.")
        if name == "hold" and on:
            out.append("ℹ️ این برای پست‌های کانال‌هاست (برای ربات‌های مجاز اثری ندارد).")
        if name == "review" and on:
            out.append("ℹ️ پست در «زمان‌بندی‌شده‌ها»ی همان کانال می‌ماند (تلگرام: حداکثر ۱۰۰ پست در هر کانال)؛ "
                       "می‌توانی آن‌جا ببینی، ویرایش یا حذف کنی.")
        if name == "digest" and on and scope == "d" and kn.get(info, "review"):
            out.append("ℹ️ «خلاصهٔ دوره‌ای» و «بازبینی» با هم کار نمی‌کنند؛ خلاصه جلو می‌افتد.")
        if name == "review" and on and scope == "d" and kn.get(info, "digest"):
            out.append("ℹ️ «خلاصهٔ دوره‌ای» و «بازبینی» با هم کار نمی‌کنند؛ خلاصه جلو می‌افتد.")
        if name == "cap" and on:
            out.append("ℹ️ شمارش هر روز از نیمه‌شب (به وقت تهران) از نو شروع می‌شود.")
        return "\n".join(out)

    # ================================================================================ rules of one destination
    def _dst_rules(self, cid: int, info: dict, sub: str, text: str, prefix: str) -> str:
        reps = [list(p) for p in (kn.get(info, "reps") or [])]
        strips = list(kn.get(info, "strips") or [])
        label = self._chan_label(cid, info)
        usage = ("قانون‌های متنِ مخصوصِ یک مقصد (بعد از قانون‌های همگانیِ /addrep و /addstrip اجرا می‌شوند):\n"
                 f"{prefix} rep متنِ قدیم => متنِ جدید\n"
                 f"{prefix} unrep متنِ قدیم\n"
                 f"{prefix} strip متن   ← هر خطی که این متن را دارد حذف شود\n"
                 f"{prefix} unstrip متن\n"
                 f"{prefix} rules   ← دیدنِ قانون‌ها")
        warn = ""
        mode = kn.get(info, "mode") or self._copy_mode()
        if mode != "copy":
            warn = ("\n⚠️ برای این مقصد حالتِ ارسال الان فوروارد است و قانون‌های متنی فقط در حالتِ کپی کار می‌کنند: "
                    f"{prefix.split()[0]} {prefix.split()[1]} mode copy")
        if sub in RULES_WORDS:
            lines = self._rule_lines(info)
            if not lines:
                return f"این مقصد قانونِ متنیِ مخصوصِ خودش را ندارد.\n\n{usage}"
            return f"📝 قانون‌های {label}:\n" + "\n".join(lines) + warn
        if sub in REP_WORDS:
            find, to = split_rule(text)
            if not find:
                return usage
            if len(find) > 200 or len(to) > 500:
                return "متن‌ها خیلی بلند است."
            for pair in reps:
                if pair[0].lower() == find.lower():
                    pair[1] = to
                    verb = "به‌روز شد"
                    break
            else:
                if len(reps) >= MAX_RULES:
                    return f"❌ برای هر مقصد حداکثر {MAX_RULES} جایگزینی می‌شود؛ اول چندتا را با unrep پاک کن."
                reps.append([find, to])
                verb = "ثبت شد"
            kn.put(info, "reps", reps)
            self.state.touch()
            return f"✅ جایگزینیِ مخصوصِ {label} {verb}: «{find}» ← «{to}»" + warn
        if sub in UNREP_WORDS:
            if not text:
                return usage
            left = [p for p in reps if p[0].lower() != text.strip().lower()]
            if len(left) == len(reps):
                return "چنین جایگزینی‌ای برای این مقصد نیست."
            kn.put(info, "reps", left or kn.UNSET)
            self.state.touch()
            return "✅ حذف شد."
        if sub in STRIP_WORDS:
            if not text:
                return usage
            if len(text) > 200:
                return "متن خیلی بلند است."
            if any(s.lower() == text.lower() for s in strips):
                return "این قانون از قبل بود."
            if len(strips) >= MAX_RULES:
                return f"❌ برای هر مقصد حداکثر {MAX_RULES} قانونِ حذفِ خط می‌شود؛ اول چندتا را با unstrip پاک کن."
            strips.append(text)
            kn.put(info, "strips", strips)
            self.state.touch()
            return f"✅ در {label} هر خطی که «{text}» داشته باشد حذف می‌شود." + warn
        # unstrip
        if not text:
            return usage
        left = [s for s in strips if s.lower() != text.lower()]
        if len(left) == len(strips):
            return "چنین قانونی برای این مقصد نیست."
        kn.put(info, "strips", left or kn.UNSET)
        self.state.touch()
        return "✅ حذف شد."

    # ================================================================================ /mute /unmute
    def _find_any(self, token: str) -> Optional[Tuple[int, dict, str]]:
        """A source or destination by @username / link / id -> (id, its dict, "src" | "dst")."""
        cid = self._find_channel(self.state.sources, token)
        if cid is not None:
            return cid, self.state.sources[cid], "src"
        cid = self._find_channel(self.state.targets, token)
        if cid is not None:
            return cid, self.state.targets[cid], "dst"
        return None

    def _muted_list(self) -> List[str]:
        lines = []
        for store, role in ((self.state.sources, "مبدأ"), (self.state.targets, "مقصد")):
            for cid, info in store.items():
                if self._is_muted(info):
                    lines.append(f"• {self._chan_label(cid, info)} — {role} — {self._mute_text(info)}")
        return lines

    async def _o_mute(self, event, cmd: Command) -> str:
        usage = ("فرمت: /mute @channel 2h   ← این کانال دو ساعت در سکوت باشد\n"
                 "/mute @channel   ← تا وقتی /unmute بزنی\n"
                 "مدت: 30m  2h  1d  (عدد بدون واحد = ساعت؛ حداکثر ۹۰ روز)\n"
                 "کانال مبدأ در سکوت: پست‌هایش فوروارد نمی‌شود (بعداً هم جبران نمی‌شود).\n"
                 "کانال مقصد در سکوت: هیچ پستی نمی‌گیرد.\n"
                 "برداشتن: /unmute @channel")
        if not cmd.raw:
            lines = self._muted_list()
            if not lines:
                return "هیچ کانالی در سکوت نیست.\n\n" + usage
            return "🔕 کانال‌های در سکوت:\n" + "\n".join(lines) + "\n\n" + usage
        found = self._find_any(cmd.raw[0])
        if found is None:
            return f"❌ «{cmd.raw[0]}» جزو مبدأها و مقصدها نیست. (/srcs  /dsts)"
        cid, info, kind = found
        words = cmd.args[1:]
        if not words or parse_days(words[0]) == "perm":
            until = -1
            when = "تا وقتی /unmute بزنی"
        else:
            secs = windows.parse_duration("".join(words), "h")
            if secs is None or secs <= 0:
                return "❌ مدت را مثل 30m، 2h یا 1d بنویس.\n\n" + usage
            if secs > MAX_MUTE:
                return "❌ حداکثر ۹۰ روز می‌شود؛ برای بیشتر، /unmute را خودت بزن."
            until = self._now() + secs
            when = f"{windows.fmt_duration(secs)} (تا {self._fmt_when(until)})"
        info["muted"] = until
        self.state.touch()
        label = self._chan_label(cid, info)
        if kind == "src":
            return (f"🔕 کانال مبدأ {label} در سکوت است: {when}.\n"
                    "پست‌هایی که در این مدت بیایند فوروارد نمی‌شوند و بعد از آن هم جبران نمی‌شوند.\n"
                    f"برداشتن: /unmute {cmd.raw[0]}")
        return (f"🔕 کانال مقصد {label} در سکوت است: {when}.\n"
                "در این مدت هیچ پستی به آن نمی‌رود (و بعداً هم برایش فرستاده نمی‌شود).\n"
                f"برداشتن: /unmute {cmd.raw[0]}")

    async def _o_unmute(self, event, cmd: Command) -> str:
        if not cmd.raw:
            lines = self._muted_list()
            if not lines:
                return "هیچ کانالی در سکوت نیست."
            return "🔕 کانال‌های در سکوت:\n" + "\n".join(lines) + "\n\nبرداشتن: /unmute @channel   یا   /unmute all"
        if norm(cmd.raw[0]) in ALL_WORDS:
            n = 0
            for store in (self.state.sources, self.state.targets):
                for info in store.values():
                    if info.pop("muted", None) is not None:
                        n += 1
            if n:
                self.state.touch()
                return f"🔔 سکوتِ {n} کانال برداشته شد."
            return "هیچ کانالی در سکوت نبود."
        found = self._find_any(cmd.raw[0])
        if found is None:
            return f"❌ «{cmd.raw[0]}» جزو مبدأها و مقصدها نیست. (/srcs  /dsts)"
        cid, info, _kind = found
        if info.pop("muted", None) is None:
            return f"{self._chan_label(cid, info)} در سکوت نبود."
        self.state.touch()
        return f"🔔 سکوتِ {self._chan_label(cid, info)} برداشته شد؛ دوباره کار می‌کند."
