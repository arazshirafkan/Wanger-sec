"""Delivery of posts (version 6): from a source channel (or a robot) into the destination channels.

Version 5 had ONE worker for everything: a destination that was slow (a flood wait, a network problem) held up
all the others. Now the work is split in two:

  router   (`_worker` -> `_deliver`)  decides what happens to a post: filters, muted channels, the daily cap of a
           source, the destinations it goes to, an optional short «hold». It never waits for Telegram.
  workers  (`_dest_worker`, one per destination)  each destination has its own queue and its own worker: repeat
           check, pace (gap / posts per hour / brake after a flood wait), the sending itself, the notices.

Around them: quiet hours (posts wait for the night to end), a digest (one summary message instead of many
posts), a review delay (Telegram's own scheduled messages), catching up on posts missed while the bot was
off, a periodic look at the sources, edit sync and reply threading for copies, per-channel statistics, the
log of decisions (/why) and the owner's daily report. Everything is additive: with no new setting touched the
posts take the same road as in version 5.
"""
from __future__ import annotations

import asyncio
import time
from collections import OrderedDict, deque
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Set, Tuple

import dupes
import filters
import knobs as kn
import textops
import texts
import windows
from common import log, media_kind
from state import chan_cats

# the destination whose worker is running now (the flood-wait brake needs to know whose fault it was)
CUR_DEST: ContextVar[Optional[int]] = ContextVar("cur_dest", default=None)

QUEUE_LIMIT = 500           # posts waiting for the router
DEST_LIMIT = 200            # posts waiting for one destination
PARK_LIMIT = 100            # posts held back by quiet hours, per destination
HELD_LIMIT = 300            # posts in the short «hold» at the same time
DIGEST_LIMIT = 60           # items one digest may collect
CMAP_LIMIT = 3000           # copies remembered for edit sync / reply threading
LOG_LIMIT = 80              # decisions kept for /why
STATS_DAYS = 8
FLOOR_AFTER = 90.0          # a post that waits longer than this (seconds) is protected against a restart
QUIET_RELEASE_GAP = 20.0    # seconds between posts that were held back by quiet hours
BRAKE_SECONDS = 1800.0      # how long a flood wait slows a destination down
BRAKE_BASE_GAP = 4.0        # the gap a brake multiplies when no gap is set
BRAKE_MAX = 8
POLL_FIRST_DELAY = 5.0
POLL_TICK = 30.0            # the poller looks at its own setting this often
POLL_BATCH = 30
POLL_FAILS_BEFORE_NOTICE = 3
MAX_HOLD_EXTENSIONS = 3     # an edit gives the hold more time, but not endlessly (x the hold time)

# why a destination got nothing (codes of `_close`)
OUTCOME_TEXT = {
    "sent": "فرستاده شد",
    "review": "برای بازبینی زمان‌بندی شد",
    "dup": "تکراری بود",
    "stale": "خیلی دیر شد و کهنه حذف شد",
    "muted": "کانال در سکوت است",
    "filt": "فیلتر رد کرد",
    "fail": "فرستاده نشد",
    "gone": "مقصد دیگر وجود ندارد",
    "paused": "انتشار متوقف است",
    "overflow": "صف پر بود",
    "dry": "حالت آزمایشی: نمی‌فرستادم",
    "empty": "چیزی برای فرستادن نماند",
    "digest": "در خلاصهٔ دوره‌ای آمد",
    "better": "نسخهٔ بهتری از همین خبر رفت",
    "deleted": "نویسنده پست را در همین مدت پاک کرد؛ نفرستادم",
}


# ------------------------------------------------------------------------------------ data
@dataclass(eq=False)
class Ticket:
    """One incoming post. Its jobs (one per destination) share it."""
    tid: int
    kind: str
    src: int
    msgs: list
    label: str
    snippet: str
    src_info: Optional[dict] = None
    left: int = 0                                  # jobs still open
    failures: List[str] = field(default_factory=list)
    tally: Set[str] = field(default_factory=set)   # what happened to its jobs ("out" | "dup" | "fail" | "stale")
    counted: bool = False                          # the statistics of its source were written
    deleted: bool = False                          # its author deleted it while it waited (nothing is sent any more)


@dataclass(eq=False)
class Job:
    ticket: Ticket
    cid: int
    info: dict
    post: "dupes.Post"
    fp: Optional[str]
    mode: str
    hide: bool
    prio: int
    t0: float                                      # monotonic time the job was made (for «stale»)
    slow: bool = False                             # let out of quiet hours: gently
    digest: Optional[str] = None                   # a digest message instead of a post
    digest_items: int = 0


@dataclass(eq=False)
class Entry:
    cid: int
    info: dict
    mode: str
    blocked: Optional[str] = None                  # why this destination is skipped ("muted" | "filt")
    detail: str = ""


@dataclass(eq=False)
class Plan:
    """What would happen to a post (made by `_plan`, which changes nothing; /check shows it)."""
    kind: str
    src: int
    msgs: list
    label: str = ""
    src_info: Optional[dict] = None
    bot_uid: Optional[int] = None
    skip: Optional[str] = None                     # why the post is not forwarded at all
    detail: str = ""
    entries: List[Entry] = field(default_factory=list)
    hide: bool = False
    text: str = ""


@dataclass(eq=False)
class Held:
    ticket: Ticket
    pre: "dupes.Post"
    fp: Optional[str]
    quality: tuple
    targets: Set[int]
    drop: Set[int] = field(default_factory=set)
    due: float = 0.0
    seconds: float = 0.0
    first: float = 0.0
    task: Optional[asyncio.Task] = None


@dataclass
class SendCtx:
    """How one post is sent to one destination (see publishing._send_copy)."""
    reps: Optional[list] = None
    strips: Optional[list] = None
    footer: Optional[str] = None
    srcline: str = ""
    buttons: bool = False
    clean: str = "off"
    schedule: Optional[datetime] = None
    reply_to: Optional[int] = None
    ids: List[int] = field(default_factory=list)
    extra_at: int = 0                              # the message of an album that carries the footer / source line
    sent_sig: Optional[tuple] = None               # the text of a single copy as it was sent (see textops.signature)


class DestQueue:
    """The waiting posts of one destination (most important first, otherwise in order of arrival)."""

    def __init__(self, cid: int):
        self.cid = cid
        self.items: List[Job] = []
        self.current: Optional[Job] = None         # the post that is being sent right now
        self.wake = asyncio.Event()
        self.busy = False
        self.task: Optional[asyncio.Task] = None
        self._idle = asyncio.Event()
        self._idle.set()
        self.stale = 0                             # stale posts dropped since the last notice
        self.overflow = 0

    def add(self, job: Job) -> None:
        i = len(self.items)
        while i > 0 and self.items[i - 1].prio < job.prio:
            i -= 1
        self.items.insert(i, job)
        self.refresh()
        self.wake.set()

    def refresh(self) -> None:
        if self.items or self.busy:
            self._idle.clear()
        else:
            self._idle.set()

    @property
    def idle(self) -> bool:
        return not self.items and not self.busy

    async def join(self) -> None:
        await self._idle.wait()


class PipelineQueue(asyncio.Queue):
    """The queue in front of the router. `join()` also waits for the destination queues, so that «everything
    is delivered» means what it always meant."""

    def __init__(self, owner):
        super().__init__()
        self._owner = owner

    async def join(self) -> None:
        while True:
            await super().join()
            await self._owner._settle()
            if self._unfinished_tasks == 0 and self._owner._pipeline_idle():
                return


def _ids_of(res) -> List[int]:
    if res is None:
        return []
    items = res if isinstance(res, (list, tuple)) else [res]
    return [i for i in (getattr(x, "id", None) for x in items) if isinstance(i, int)]


def _snippet(msgs: list) -> str:
    for m in msgs:
        h = textops.headline(getattr(m, "message", "") or "", 40)
        if h:
            return h
    kind = media_kind(msgs[0]) if msgs else "none"
    return {"file": "[عکس/فایل]", "other": "[نظرسنجی/موقعیت…]"}.get(kind, "[بدون متن]")


class DeliveryMixin:
    # ================================================================================ set-up
    def _init_delivery(self) -> None:
        self.queue = PipelineQueue(self)
        self._dests: Dict[int, DestQueue] = {}
        self._tids = iter(range(1, 10 ** 12))
        self._held: Dict[int, Held] = {}
        self._parked: Dict[int, List[Job]] = {}
        self._unpark_tasks: Dict[int, asyncio.Task] = {}
        self._digests: Dict[int, dict] = {}
        self._brake: Dict[int, Tuple[float, int]] = {}
        self._cmap: "OrderedDict[Tuple[int, int], Dict[int, list]]" = OrderedDict()
        self._edited_text: Dict[Tuple[int, int, int], tuple] = {}
        self._decisions: deque = deque(maxlen=LOG_LIMIT)
        self._cap_day: Dict[int, list] = {}
        self._last_in: Dict[int, float] = {}
        self._silent_told: Set[int] = set()
        self._poll_fails: Dict[int, int] = {}
        self._replay: Dict[int, Tuple[int, int]] = {}      # after a restart: ids (first, last) that are read again
        self._stats_dirty = False
        self._restore_pending: Optional[Tuple[dict, float]] = None

    def _task(self, coro) -> asyncio.Task:
        t = asyncio.ensure_future(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)
        return t

    # ================================================================================ settings
    def _g(self, name: str):
        """A version-6 setting of the global level."""
        return kn.effective(name, self.state.settings)

    def _is_muted(self, info: Optional[dict]) -> bool:
        m = (info or {}).get("muted")
        return m is not None and (m < 0 or self._now() < m)

    def _quiet_gap(self) -> float:
        v = self.state.settings.get("quiet_gap")
        return QUIET_RELEASE_GAP if v is None else float(v)

    def _quiet_left(self, info: dict) -> Optional[float]:
        """Seconds until the quiet hours of this destination end - None if it is not quiet now."""
        win_s = kn.effective("quiet", info, self.state.settings)
        win = windows.parse_window(win_s) if win_s else None
        if win is None:
            return None
        tz, _name = self._tz()
        mod = windows.minute_of_day(self._now(), tz)
        if not windows.in_window(win, int(mod)):
            return None
        return windows.seconds_to_end(win, mod)

    def _gap_for(self, cid: int, slow: bool = False) -> float:
        """Seconds between two posts into this destination: the gap (/gap), the hourly rate, a brake after a
        flood wait, and the gentle pace of posts let out of the quiet hours."""
        info = self.state.targets.get(cid) or {}
        gap = self._publish_gap()
        rate = int(kn.effective("rate", info, self.state.settings) or 0)
        if rate > 0:
            gap = max(gap, 3600.0 / rate)
        if slow:
            gap = max(gap, self._quiet_gap())
        b = self._brake.get(cid)
        if b and time.monotonic() < b[0]:
            gap = max(gap, BRAKE_BASE_GAP) * b[1]
        return gap

    # ================================================================================ queues
    def _dq(self, cid: int) -> DestQueue:
        dq = self._dests.get(cid)
        if dq is None:
            dq = self._dests[cid] = DestQueue(cid)
            dq.task = self._task(self._dest_worker(dq))
        return dq

    async def _settle(self) -> None:
        for dq in list(self._dests.values()):
            await dq.join()
        await asyncio.sleep(0)

    def _pipeline_idle(self) -> bool:
        return all(dq.idle for dq in self._dests.values())

    def _forget_destination(self, cid: int) -> None:
        dq = self._dests.pop(cid, None)
        if dq is not None and dq.task is not None:
            dq.task.cancel()
        self._parked.pop(cid, None)
        t = self._unpark_tasks.pop(cid, None)
        if t is not None:
            t.cancel()
        buf = self._digests.pop(cid, None)
        if buf and buf.get("task"):
            buf["task"].cancel()
        self._brake.pop(cid, None)

    def _drop_pending(self) -> int:
        """/pause: everything that waits anywhere (not the queue of the router: the caller empties it)."""
        n = 0
        for dq in self._dests.values():
            n += len(dq.items)
            dq.items.clear()
            dq.refresh()
        for h in list(self._held.values()):
            n += 1
            if h.task is not None:
                h.task.cancel()
        self._held.clear()
        for jobs in self._parked.values():
            n += len(jobs)
        self._parked.clear()
        for buf in self._digests.values():
            n += len(buf["items"])
            if buf.get("task"):
                buf["task"].cancel()
        self._digests.clear()
        return n

    def pending_count(self) -> int:
        return (sum(len(dq.items) + (1 if dq.busy else 0) for dq in self._dests.values())
                + len(self._held) + sum(len(j) for j in self._parked.values())
                + sum(len(b["items"]) for b in self._digests.values()))

    # ================================================================================ entry
    def _enqueue(self, kind: str, chat_id: int, msgs: list) -> None:
        if not msgs:
            return
        cursor_key = str(chat_id)
        previous_cursor = None
        if kind == "mirror":
            previous_cursor = self.state.settings.setdefault("cur", {}).get(cursor_key, 0)
            self._advance(chat_id, msgs)
        if self.state.paused:
            self._paused_note()
            return
        key = (chat_id, msgs[0].id)
        if key in self._seen_set:
            return  # already queued (duplicate delivery)
        if self.queue.qsize() >= QUEUE_LIMIT:
            log.warning("forward queue is full, dropping a message")
            # A source cursor must not move past a post that was rejected before
            # entering the router queue; otherwise the poller can never replay it.
            if kind == "mirror":
                top = max((int(m.id) for m in msgs), default=0)
                cur = self.state.settings.setdefault("cur", {})
                if cur.get(cursor_key) == top and top > previous_cursor:
                    cur[cursor_key] = previous_cursor
                    self._stats_dirty = True
            if self._allow(("queue-full",), 3600):
                self._spawn(self.notify_owner(
                    "⚠️ صفِ ارسال پر شد و بعضی پست‌ها دور ریخته شدند؛ احتمالاً چیزی خیلی کند است یا پست‌ها بی‌نهایت زیاد "
                    "آمده‌اند. وضعیت: /status"))
            self._why_add("⚠️", "صفِ ربات پر بود؛ یک پست دور ریخته شد")
            return
        # Remember only accepted jobs. A rejected item can be replayed after
        # capacity returns instead of being suppressed as an already-seen post.
        if len(self._seen) == self._seen.maxlen:
            self._seen_set.discard(self._seen[0])
        self._seen.append(key)
        self._seen_set.add(key)
        self.queue.put_nowait((kind, chat_id, msgs))

    def _advance(self, chat_id: int, msgs: list) -> None:
        """A post of a source was seen: move its cursor (what is older is never fetched again) and note when."""
        cur = self.state.settings.setdefault("cur", {})
        top = max((int(m.id) for m in msgs), default=0)
        if top > cur.get(str(chat_id), 0):
            cur[str(chat_id)] = top
            self._stats_dirty = True
        self._last_in[chat_id] = self._now()
        self._silent_told.discard(chat_id)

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

    # ================================================================================ the plan
    @staticmethod
    def _post_text(msgs: list) -> Tuple[str, List[str]]:
        """(the words of a post, the addresses hidden behind linked words)."""
        text = "\n".join((getattr(m, "message", "") or "") for m in msgs if getattr(m, "message", ""))
        extra: List[str] = []
        for m in msgs:
            for e in getattr(m, "entities", None) or ():
                url = getattr(e, "url", None)
                if isinstance(url, str) and url:
                    extra.append(url)
        return text, extra

    def _content_hit(self, level: Optional[dict], text: str, extra: List[str], msgs: list) -> Optional[Tuple[str, str]]:
        opts = kn.filter_opts(level)
        if not opts:
            return None
        has_media = any(media_kind(m) in ("file", "other") for m in msgs)
        forwarded = any(getattr(m, "fwd_from", None) is not None for m in msgs)
        return filters.check(text, opts, has_media=has_media, forwarded=forwarded, extra_texts=extra)

    def _plan(self, kind: str, chat_id: int, msgs: list) -> Plan:
        """What would happen to this post. Reads, never changes (except nothing): /check shows it."""
        p = Plan(kind, chat_id, msgs)
        p.text, extra = self._post_text(msgs)
        p.hide = True if kind == "publish" else self.cfg.hide_source
        if self.state.paused:
            p.skip = "paused"
            return p
        mirror = kind != "publish"
        if not mirror:
            p.bot_uid = chat_id
            p.label = self._bot_label(chat_id)
            if self.state.bot_mode(chat_id) == "press":
                p.skip = "press"                 # the robot was switched to "press mode" while this post waited
                return p
            targets = self.state.bot_targets(chat_id)
            if not targets:
                p.skip = "notargets"
                return p
        else:
            src = self.state.sources.get(chat_id)
            if src is None:                      # it was removed from the sources while the post waited
                p.skip = "nosrc"
                return p
            p.src_info = src
            p.label = src.get("title") or str(chat_id)
            targets = self.state.source_targets(chat_id)
            if not targets:
                p.skip = "notargets"
                return p
            if self._is_muted(src):
                p.skip = "muted"
                return p
            hit = self._skip_reason(msgs)        # the owner's «do not forward» words (/addskip)
            if hit:
                p.skip, p.detail = "skipword", hit
                return p
            for level in (self.state.settings, src):
                got = self._content_hit(level, p.text, extra, msgs)
                if got:
                    p.skip, p.detail = "filt:" + got[0], filters.describe(*got)
                    return p
            cap = int(kn.effective("cap", src) or 0)
            if cap and self._cap_count(chat_id) >= cap:
                p.skip, p.detail = "cap", str(cap)
                return p
        default_mode = self._copy_mode()
        autocopy = bool(p.src_info and p.src_info.get("nf") and kn.effective("autocopy", p.src_info, self.state.settings))
        for cid, info in targets.items():
            if cid == chat_id:
                continue
            mode = kn.get(info, "mode") or ("copy" if autocopy else default_mode)
            e = Entry(cid, info, mode)
            if self._is_muted(info):
                e.blocked = "muted"
            elif mirror:
                got = self._content_hit(info, p.text, extra, msgs)
                if got:
                    e.blocked, e.detail = "filt", filters.describe(*got)
            p.entries.append(e)
        return p

    def _cap_count(self, cid: int) -> int:
        rec = self._cap_day.get(cid)
        return rec[1] if rec and rec[0] == self._today() else 0

    def _cap_add(self, cid: int) -> None:
        day = self._today()
        rec = self._cap_day.get(cid)
        if rec is None or rec[0] != day:
            rec = self._cap_day[cid] = [day, 0]
        rec[1] += 1

    # ================================================================================ the router
    async def _deliver(self, kind: str, chat_id: int, msgs: list) -> None:
        plan = self._plan(kind, chat_id, msgs)
        await self._act(plan)

    async def _act(self, plan: Plan, held: Optional[Held] = None) -> None:
        kind, chat_id, msgs = plan.kind, plan.src, plan.msgs
        if plan.skip:
            await self._skipped(plan)
            return
        if plan.bot_uid is not None and not self._cap_ok(plan.bot_uid):
            return
        tk = held.ticket if held else Ticket(next(self._tids), kind, chat_id, msgs, plan.label, _snippet(msgs),
                                             plan.src_info)
        tk.msgs = msgs
        if not held:
            self._stat("s", chat_id, "in") if kind == "mirror" else None
        live: List[Entry] = []
        for e in plan.entries:
            if held and e.cid in held.drop:
                continue
            if e.blocked:
                self._decide("⏭", tk, e.cid, e.info, e.blocked, e.detail)
                self._stat("d", e.cid, "filt" if e.blocked == "filt" else "mute")
                continue
            live.append(e)
        if not live:
            return
        fp = self._fingerprint(msgs)
        src = plan.src_info
        hold = float(kn.effective("hold", src, self.state.settings) or 0) if kind == "mirror" else 0.0
        prio = int(kn.effective("prio", src) or 5) if kind == "mirror" else 5
        if hold > 0 and not held and len(self._held) < HELD_LIMIT:
            await self._hold(plan, tk, live, fp, prio, hold)
            return
        if kind == "mirror":
            self._cap_add(chat_id)
        cache: Dict[tuple, "dupes.Post"] = {}
        for e in live:
            reps, strips = self._rules_for(e.info)
            key = (e.mode, tuple(map(tuple, reps)), tuple(strips))
            post = cache.get(key)
            if post is None:
                post = cache[key] = self._make_post(msgs, e.mode, reps, strips)
            job = Job(tk, e.cid, e.info, post, fp, e.mode, plan.hide, prio, time.monotonic())
            tk.left += 1
            await self._to_dest(job)
        if tk.left == 0:
            await self._finish(tk)

    def _rules_for(self, info: dict) -> Tuple[list, list]:
        reps = [tuple(p) for p in self.state.rewrites] + [tuple(p) for p in (kn.get(info, "reps") or [])]
        strips = list(self.state.strips) + list(kn.get(info, "strips") or [])
        return reps, strips

    async def _skipped(self, plan: Plan) -> None:
        why, kind, chat_id = plan.skip, plan.kind, plan.src
        if why == "paused":
            self._paused_note()
        elif why == "nosrc":
            log.info("a post of %s is dropped: it is not a source channel any more", chat_id)
        elif why == "notargets":
            await self._no_targets_notice(plan)
        elif why == "skipword":
            self._count("skip")
            self._stat("s", chat_id, "filt")
            log.info("a post of %s is not forwarded: it contains %r", chat_id, plan.detail)
            self._why_add("⏭", f"«{plan.label}»: «{_snippet(plan.msgs)}» ← کلمهٔ ممنوعه «{plan.detail}» داشت")
        elif why == "muted":
            self._stat("s", chat_id, "mute")
            self._why_add("🔕", f"«{plan.label}»: «{_snippet(plan.msgs)}» ← این کانال در سکوت است")
        elif why == "cap":
            self._stat("s", chat_id, "cap")
            if self._allow(("cap-src", chat_id), 3600):
                self._spawn(self.notify_owner(
                    f"⛔️ کانال «{plan.label}» به سقف روزانه ({plan.detail} پست) رسید؛ پست‌های بعدی‌اش تا فردا نمی‌رود. "
                    "(/srcset)"))
            self._why_add("⛔️", f"«{plan.label}»: «{_snippet(plan.msgs)}» ← سقفِ روزانه ({plan.detail}) پر بود")
        elif why and why.startswith("filt:"):
            self._stat("s", chat_id, "filt")
            self._why_add("⏭", f"«{plan.label}»: «{_snippet(plan.msgs)}» ← {plan.detail}")

    async def _no_targets_notice(self, plan: Plan) -> None:
        chat_id = plan.src
        if plan.bot_uid is None:
            src = plan.src_info or self.state.sources.get(chat_id) or {}
            if self._allow(("src-no-dst", chat_id), 3600):
                cats = "، ".join(chan_cats(src))
                await self.notify_owner(
                    f"⚠️ از کانال «{src.get('title') or chat_id}» پیامی آمد، ولی برای دستهٔ «{cats}» "
                    "هیچ کانال مقصدی تعریف نشده، پس منتشر نشد.\n"
                    f"اضافه‌کردن مقصد: /adddst @channel {chan_cats(src)[0]}\nمسیرها: /routes")
            return
        uid = plan.bot_uid
        if self.state.bot_restricted(uid):
            if self._allow(("bot-no-dst", uid), 3600):
                await self.notify_owner(f"⚠️ ربات {self._bot_label(uid)} پیامی فرستاد، ولی هیچ مقصد مجازی ندارد. (/botdst)")
        elif self._allow(("no-targets",), 3600):
            await self.notify_owner("⚠️ پیامی آمد که باید منتشر شود، ولی هیچ کانال مقصدی تعریف نشده. /adddst @channel")

    # ================================================================================ hold
    @staticmethod
    def _quality(msgs: list, prio: int) -> tuple:
        """Which of two copies of the same news is the better one: the more important source, the one with
        more pictures/files, the longer text."""
        files = sum(1 for m in msgs if media_kind(m) == "file")
        words = sum(len((getattr(m, "message", "") or "").split()) for m in msgs)
        return prio, files, words

    async def _hold(self, plan: Plan, tk: Ticket, live: List[Entry], fp: Optional[str], prio: int, hold: float) -> None:
        pre = dupes.make_post([m.message or "" for m in plan.msgs], plan.msgs)
        h = Held(tk, pre, fp, self._quality(plan.msgs, prio), {e.cid for e in live})
        near = self._dedup_similar() / 100.0
        for other in list(self._held.values()):
            shared = h.targets & other.targets
            if not shared or not self._dedup_hours():
                continue
            why = dupes.same_story(pre, other.pre, near, fp, other.fp)
            if not why:
                continue
            if h.quality > other.quality:                  # the new copy is the better one: the held one gives way
                other.drop |= shared
                self._decide("♻️", other.ticket, None, None, "better", "نسخهٔ بهتر از «%s» رسید" % plan.label)
                if other.targets <= other.drop:
                    self._cancel_held(other)
            else:                                           # the held one stays; the new one gives way
                h.drop |= shared
                self._decide("♻️", tk, None, None, "better", "نسخهٔ بهتری از همین خبر در انتظار است")
        self._count("dup") if h.targets <= h.drop else None
        if h.targets <= h.drop:
            self._stat("s", plan.src, "dup")
            return
        now = time.monotonic()
        h.first, h.seconds = now, float(hold)
        h.due = now + hold
        self._held[tk.tid] = h
        h.task = self._task(self._release_after(h))
        self._decide("⏳", tk, None, None, "hold", f"{windows.fmt_duration(hold)} نگه داشته شد")

    def _cancel_held(self, h: Held) -> None:
        self._held.pop(h.ticket.tid, None)
        if h.task is not None and h.task is not asyncio.current_task():
            h.task.cancel()

    async def _release_after(self, h: Held) -> None:
        while True:
            wait = h.due - time.monotonic()
            if wait <= 0:
                break
            await asyncio.sleep(wait)
        await self._release(h)

    async def _release(self, h: Held) -> None:
        if self._held.pop(h.ticket.tid, None) is None:
            return
        tk = h.ticket
        if self.state.paused:
            return
        msgs, state = await self._refetch(tk.kind, tk.src, tk.msgs)
        if state == "gone":
            self._decide("🗑", tk, None, None, "gone", "نویسنده پست را در همین مدت پاک کرد؛ نفرستادم")
            self._stat("s", tk.src, "gone")
            return
        plan = self._plan(tk.kind, tk.src, msgs)
        await self._act(plan, held=h)

    async def _refetch(self, kind: str, src: int, msgs: list) -> Tuple[list, str]:
        """The newest version of the messages of a post: (messages, "ok" | "gone" | "same")."""
        if kind != "mirror":
            return msgs, "same"
        info = self.state.sources.get(src) or {}
        peer = await self._peer_for(src, info)
        if peer is None:
            return msgs, "same"
        try:
            got = await self.client.get_messages(peer, ids=[m.id for m in msgs])
        except Exception as e:
            log.info("could not read the held post again: %s", type(e).__name__)
            return msgs, "same"
        if not isinstance(got, (list, tuple)):
            got = [got]
        if len(got) != len(msgs) or any(g is None or getattr(g, "action", None) is not None for g in got):
            return msgs, "gone"
        return list(got), "ok"

    def _held_edited(self, src: int, msg_id: int) -> bool:
        """The author edited a post that is in the hold: give it a little more time (the edits settle)."""
        for h in self._held.values():
            if h.ticket.src == src and any(m.id == msg_id for m in h.ticket.msgs):
                now = time.monotonic()
                h.due = min(max(h.due, now + h.seconds), h.first + h.seconds * (1 + MAX_HOLD_EXTENSIONS))
                return True
        return False

    # ================================================================================ to a destination
    async def _to_dest(self, job: Job) -> None:
        """A job is ready: muted? quiet hours? a digest? else into the queue of its destination."""
        info = self.state.targets.get(job.cid)
        if info is None:
            await self._close(job, "gone")
            return
        job.info = info
        if self._is_muted(info):
            await self._close(job, "muted")
            return
        if job.digest is None:
            left = self._quiet_left(info)
            if left is not None:
                await self._park(job, left)
                return
            span = float(kn.effective("digest", info) or 0)
            if span > 0:
                await self._digest_add(job, span)
                return
        dq = self._dq(job.cid)
        if dq.items and len(dq.items) >= DEST_LIMIT:
            # full: the least important post goes; among equals the oldest (old news is worth the least)
            low = min(j.prio for j in dq.items)
            if job.prio < low:
                victim = job
            else:
                victim = next(j for j in dq.items if j.prio == low)
                dq.items.remove(victim)
            dq.overflow += 1
            await self._close(victim, "overflow")
            if self._allow(("dest-full", job.cid), 3600):
                self._spawn(self.notify_owner(
                    f"⚠️ صفِ کانال «{self._label_of(job.cid)}» پر است ({DEST_LIMIT} پست منتظر)؛ پست‌های تازه جای قدیمی‌ها را "
                    "می‌گیرند. سرعتِ این مقصد را بیشتر کن (/dstset) یا مبدأها را کم کن."))
            if victim is job:
                dq.refresh()
                return
        dq.add(job)

    def _label_of(self, cid: int) -> str:
        info = self.state.targets.get(cid) or self.state.sources.get(cid) or {}
        return info.get("title") or str(cid)

    async def _park(self, job: Job, left: float) -> None:
        jobs = self._parked.setdefault(job.cid, [])
        if len(jobs) >= PARK_LIMIT:
            old = jobs.pop(0)
            await self._close(old, "overflow")
        jobs.append(job)
        self._decide("🌙", job.ticket, job.cid, job.info, "park", "ساعتِ خاموشی؛ بعد از آن می‌رود")
        if job.cid not in self._unpark_tasks:
            self._unpark_tasks[job.cid] = self._task(self._unpark_after(job.cid, left))

    async def _unpark_after(self, cid: int, seconds: float) -> None:
        await asyncio.sleep(seconds + 1)
        self._unpark_tasks.pop(cid, None)
        await self._unpark(cid)

    async def _unpark(self, cid: int) -> None:
        """Quiet hours are over: the held posts go out, oldest first, one by one (gently)."""
        jobs = self._parked.pop(cid, [])
        for job in jobs:
            if not await self._reread(job):
                continue
            job.slow = True
            job.t0 = time.monotonic()
            await self._to_dest(job)

    async def _reread(self, job: Job) -> bool:
        """A post that waited all night is read once more. False: its author deleted it meanwhile (it is not
        sent). Otherwise the newest version of it is what goes (an edit, fresh references of its files)."""
        tk = job.ticket
        if not tk.deleted:
            try:
                msgs, state = await self._refetch(tk.kind, tk.src, tk.msgs)
            except Exception as e:
                log.info("could not read the waiting post again: %s", type(e).__name__)
                return True                                # as it was is better than losing it
            if state == "gone":
                tk.deleted = True
                self._stat("s", tk.src, "gone")            # once for the post, however many destinations wait
            elif state == "ok":
                tk.msgs = msgs
                reps, strips = self._rules_for(job.info)
                job.post, job.fp = self._make_post(msgs, job.mode, reps, strips), self._fingerprint(msgs)
        if tk.deleted:
            await self._close(job, "deleted")
            return False
        return True

    # ================================================================================ the worker of a destination
    async def _dest_worker(self, dq: DestQueue) -> None:
        while True:
            while not dq.items:
                dq.wake.clear()
                dq.refresh()
                await dq.wake.wait()
            job = dq.items.pop(0)
            dq.busy = True
            dq.current = job
            dq.refresh()
            tok = CUR_DEST.set(dq.cid)
            try:
                await self._run_job(dq, job)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("sending to %s failed", dq.cid)
                try:
                    await self._close(job, "fail", "خطای داخلی")
                except Exception:
                    pass
            finally:
                CUR_DEST.reset(tok)
                dq.busy = False
                dq.current = None
                dq.refresh()

    async def _run_job(self, dq: DestQueue, job: Job) -> None:
        cid = job.cid
        info = self.state.targets.get(cid)
        if info is None:
            await self._close(job, "gone")
            return
        job.info = info
        if self.state.paused:
            await self._close(job, "paused")
            return
        if self._is_muted(info):
            await self._close(job, "muted")
            return
        stale = float(kn.effective("stale", info, self.state.settings) or 0)
        if stale and job.digest is None and time.monotonic() - job.t0 > stale:
            dq.stale += 1
            await self._close(job, "stale")
            await self._stale_notice(dq, stale)
            return
        if job.digest is not None:
            await self._send_digest(job)
            return
        why_dup = await self._dup_reason(cid, info, job.post, job.fp)
        if why_dup:
            self._count("dup")
            log.info("skipping a repeated post (%s) for %s", why_dup, cid)
            await self._close(job, "dup", dupes.REASONS.get(why_dup, why_dup))
            return
        if self._g("dry"):
            await self._close(job, "dry")
            return
        peer = await self._peer_for(cid, info)
        if peer is None:
            await self._fail(job, "invalid", "کانال پیدا نشد (آیدی یا دسترسی نامعتبر)")
            return
        await (self._pace(cid, True) if job.slow else self._pace(cid))
        if self.state.paused:                               # /pause while this post waited for its turn
            await self._close(job, "paused")
            return
        if self._is_muted(self.state.targets.get(cid)):
            await self._close(job, "muted")
            return
        ctx = self._ctx_for(job)
        try:
            sent = await self._send_job(peer, job, ctx)
        except Exception as e:
            log.warning("forward to %s failed: %s", cid, type(e).__name__)
            key, why = await self._why(e, cid, info)
            await self._fail(job, key, why)
            return
        if not sent:
            await self._close(job, "empty")
            return
        self._remember_post(cid, job.post, job.fp)
        self._map_copy(job, ctx)
        await self._close(job, "review" if ctx.schedule is not None else "sent")

    async def _send_job(self, peer, job: Job, ctx: SendCtx) -> bool:
        tk = job.ticket
        try:
            return await self._send(peer, tk.msgs, job.hide, job.mode, ctx=ctx)
        except Exception as e:
            if (type(e).__name__ == "ChatForwardsRestrictedError" and job.mode == "forward" and tk.kind == "mirror"
                    and kn.effective("autocopy", tk.src_info, self.state.settings)):
                await self._learn_noforward(tk)
                ctx2 = self._ctx_for(job, mode="copy")
                ctx.ids, ctx.reps, ctx.strips, ctx.footer = ctx2.ids, ctx2.reps, ctx2.strips, ctx2.footer
                ctx.srcline, ctx.buttons, ctx.clean = ctx2.srcline, ctx2.buttons, ctx2.clean
                job.mode = "copy"
                return await self._send(peer, tk.msgs, True, "copy", ctx=ctx)
            raise

    async def _learn_noforward(self, tk: Ticket) -> None:
        src = self.state.sources.get(tk.src)
        if src is None or src.get("nf"):
            return
        src["nf"] = True
        self.state.touch()
        await self.notify_owner(
            f"ℹ️ کانال «{tk.label}» فوروارد را بسته (محدودیت «ذخیره/فوروارد»).\n"
            "از این به بعد پست‌هایش خودکار «کپی» می‌شود (بدون «فوروارد از»).\n"
            "• متن‌ها حتماً کپی می‌شوند؛ عکس و فایل معمولاً هم، ولی ممکن است بعضی‌ها نشوند.\n"
            "• نظرسنجی و موقعیت قابل کپی نیستند.\n"
            "برای خاموش‌کردن: /srcset @کانال autocopy off")

    def _ctx_for(self, job: Job, mode: Optional[str] = None) -> SendCtx:
        tk, info = job.ticket, job.info
        g = self.state.settings
        mode = mode or job.mode
        ctx = SendCtx()
        if mode == "copy":
            ctx.reps, ctx.strips = self._rules_for(info)
            ctx.footer = kn.effective("footer", info, g) or None
            if kn.effective("srclink", info, g) and tk.kind == "mirror":
                ctx.srcline = textops.source_line(tk.src_info or {}, tk.msgs[0].id)
            ctx.buttons = bool(kn.effective("buttons", info, g))
            ctx.clean = kn.effective("clean", info, g) or "off"
            ctx.reply_to = self._reply_target(job)
        review = int(kn.effective("review", info) or 0)
        if review > 0:
            ctx.schedule = datetime.now(timezone.utc) + timedelta(seconds=max(60, review))
        return ctx

    # ---------------------------------------------------------------- copies: edit sync, reply threading
    def _map_copy(self, job: Job, ctx: SendCtx) -> None:
        tk = job.ticket
        if job.mode != "copy" or tk.kind != "mirror" or ctx.schedule is not None or not ctx.ids:
            return
        for i, m in enumerate(tk.msgs):
            if i < len(ctx.ids):
                # [id of the copy, does this copy carry the footer / source line]
                self._cmap.setdefault((tk.src, m.id), {})[job.cid] = [ctx.ids[i], i == ctx.extra_at]
                self._cmap.move_to_end((tk.src, m.id))
                if len(tk.msgs) == 1 and ctx.sent_sig is not None:
                    self._edited_text[(tk.src, m.id, job.cid)] = ctx.sent_sig      # an edit that changes nothing is skipped
        while len(self._cmap) > CMAP_LIMIT:
            self._cmap.popitem(last=False)

    def _reply_target(self, job: Job) -> Optional[int]:
        tk = job.ticket
        if tk.kind != "mirror" or not tk.msgs:
            return None
        rt = getattr(getattr(tk.msgs[0], "reply_to", None), "reply_to_msg_id", None)
        if not rt:
            return None
        ids = (self._cmap.get((tk.src, rt)) or {}).get(job.cid)
        return ids[0] if ids else None

    async def _edit_sync(self, chat_id: int, msg) -> None:
        """A post of a source channel was edited: edit its copies (copy mode only; deleting is not synced)."""
        if self._held_edited(chat_id, msg.id) or not kn.effective("edits", self.state.settings):
            return
        copies = self._cmap.get((chat_id, msg.id))
        src = self.state.sources.get(chat_id)
        if not copies or src is None:
            return
        for cid, ids in list(copies.items()):
            info = self.state.targets.get(cid)
            if info is None or not ids:
                continue
            tk = Ticket(0, "mirror", chat_id, [msg], src.get("title") or str(chat_id), "", src)
            job = Job(tk, cid, info, dupes.make_post([], []), None, "copy", True, 5, 0.0)
            ctx = self._ctx_for(job)
            ctx.reply_to = None
            if not ids[1]:                                  # an album: only one of its messages carries the extras
                ctx.footer, ctx.srcline, ctx.buttons = None, "", False
            text, ents = self._compose(msg, ctx)
            sig = textops.signature(text, ents)
            if not text.strip() or self._edited_text.get((chat_id, msg.id, cid)) == sig:
                continue
            peer = await self._peer_for(cid, info)
            if peer is None:
                continue
            try:
                await self._retry(lambda: self.client.edit_message(peer, ids[0], text, formatting_entities=ents or None))
            except Exception as e:
                log.info("could not edit the copy in %s: %s", cid, type(e).__name__)
                continue
            self._edited_text[(chat_id, msg.id, cid)] = sig
            self._why_add("✏️", f"«{src.get('title') or chat_id}» → «{self._label_of(cid)}»: ویرایشِ پست در کپی هم اعمال شد")

    # ================================================================================ closing a job
    async def _close(self, job: Job, outcome: str, detail: str = "") -> None:
        tk = job.ticket
        self._decide({"sent": "✅", "review": "🕘", "dup": "♻️", "stale": "⌛️", "fail": "⚠️", "dry": "🧪",
                      "deleted": "🗑"}.get(outcome, "⏭"), tk, job.cid, job.info, outcome, detail)
        what = {"sent": "out", "review": "out", "dup": "dup", "stale": "stale", "fail": "fail",
                "muted": "mute", "digest": "out"}.get(outcome)
        if what and tk.tid:
            self._stat("d", job.cid, what)
            tk.tally.add(what)
        tk.left -= 1
        if tk.left <= 0:
            await self._finish(tk)

    async def _fail(self, job: Job, key: str, why: str) -> None:
        self._note_failure(job.ticket.failures, job.cid, job.info, key, why)
        await self._close(job, "fail", why)

    async def _finish(self, tk: Ticket) -> None:
        if tk.tid and tk.kind == "mirror" and not tk.counted:
            tk.counted = True                          # one line per POST for its source, whatever the destinations did
            for what in ("out", "dup", "fail", "stale"):
                if what in tk.tally:
                    self._stat("s", tk.src, what)
                    break
        if tk.failures:
            lines, tk.failures = tk.failures, []
            await self.notify_owner("⚠️ ارسال به بعضی کانال‌ها انجام نشد:\n" + "\n".join(lines)
                                    + "\nبعد از درست‌کردن، وضعیت دسترسی را ببین: /checkdst")

    async def _stale_notice(self, dq: DestQueue, stale: int) -> None:
        if dq.stale and self._allow(("stale", dq.cid), 1800):
            n, dq.stale = dq.stale, 0
            await self.notify_owner(
                f"⌛️ کانال «{self._label_of(dq.cid)}» کند است: {n} پست بیشتر از {windows.fmt_duration(stale)} منتظر ماند و "
                "حذف شد (خبرِ کهنه نمی‌فرستم).\nبرای سرعت بیشتر: /dstset @کانال rate 60  — یا مدتِ انتظار: "
                "/dstset @کانال stale 2h")

    # ================================================================================ flood-wait brake
    def _flood_hit(self, cid: Optional[int], wait: int) -> None:
        """Telegram said «wait N seconds» while sending into `cid`: slow that destination down for a while."""
        if cid is None:
            return
        now = time.monotonic()
        old = self._brake.get(cid)
        factor = min(BRAKE_MAX, (old[1] * 2) if old and now < old[0] else 2)
        self._brake[cid] = (now + max(BRAKE_SECONDS, wait * 4), factor)
        if self._allow(("brake", cid), 3600):
            self._spawn(self.notify_owner(
                f"🐢 تلگرام سرعتِ ارسال به «{self._label_of(cid)}» را محدود کرد ({wait} ثانیه صبر). برای نیم ساعت "
                f"سرعتِ این مقصد را {factor} برابر کم کردم تا دوباره قفل نشود."))

    # ================================================================================ digest
    async def _digest_add(self, job: Job, span: float) -> None:
        cid, tk = job.cid, job.ticket
        info = job.info
        why_dup = await self._dup_reason(cid, info, job.post, job.fp)
        if why_dup:
            self._count("dup")
            await self._close(job, "dup", dupes.REASONS.get(why_dup, why_dup))
            return
        if self._g("dry"):
            await self._close(job, "dry")
            return
        buf = self._digests.setdefault(cid, {"items": [], "task": None})
        if len(buf["items"]) < DIGEST_LIMIT:
            text, _ = self._post_text(tk.msgs)
            head = textops.headline(text) or _snippet(tk.msgs)
            item = {"h": head, "link": textops.post_link(tk.src_info or {}, tk.msgs[0].id),
                    "src": tk.label if tk.kind == "mirror" else ""}
            if tk.kind == "mirror":
                item["sid"], item["mid"] = tk.src, min(int(m.id) for m in tk.msgs)      # for _pending_floor
            buf["items"].append(item)
            self._remember_post(cid, job.post, job.fp, gap=False)
            await self._close(job, "digest")
        else:
            await self._close(job, "overflow")
        if buf["task"] is None:
            buf["task"] = self._task(self._digest_after(cid, span))

    async def _digest_after(self, cid: int, span: float) -> None:
        while True:
            await asyncio.sleep(span)
            info = self.state.targets.get(cid)
            left = self._quiet_left(info) if info else None
            if left is None:
                break
            span = left + 1                               # quiet hours: the digest waits for them to end
        buf = self._digests.get(cid)
        if buf is not None:
            buf["task"] = None
        await self._flush_digest(cid)

    async def _flush_digest(self, cid: int) -> None:
        buf = self._digests.pop(cid, None)
        if buf and buf.get("task") is not None and buf["task"] is not asyncio.current_task():
            buf["task"].cancel()                          # flushed by hand: the timer of this buffer is not needed
        info = self.state.targets.get(cid)
        if not buf or not buf["items"] or info is None or self.state.paused:
            return
        text, used = textops.make_digest(buf["items"], info.get("title") or "")
        tk = Ticket(0, "digest", 0, [], info.get("title") or "", "خلاصه")
        tk.left = 1
        job = Job(tk, cid, info, dupes.make_post([], []), None, "copy", True, 5, time.monotonic(), digest=text,
                  digest_items=len(buf["items"]))
        dq = self._dq(cid)
        dq.add(job)

    async def _send_digest(self, job: Job) -> None:
        cid, info = job.cid, job.info
        peer = await self._peer_for(cid, info)
        if peer is None:
            await self._fail(job, "invalid", "کانال پیدا نشد (آیدی یا دسترسی نامعتبر)")
            return
        await self._pace(cid)
        try:
            await self._retry(lambda: self.client.send_message(peer, job.digest, link_preview=False))
        except Exception as e:
            key, why = await self._why(e, cid, info)
            await self._fail(job, key, why)
            return
        self._last_post[cid] = time.monotonic()
        self._why_add("📰", f"«{self._label_of(cid)}»: خلاصهٔ {job.digest_items} پست فرستاده شد")
        await self._close(job, "sent")

    # ================================================================================ log and statistics
    def _why_add(self, icon: str, text: str) -> None:
        self._decisions.append((self._now(), f"{icon} {text}"))

    def _decide(self, icon: str, tk: Ticket, cid: Optional[int], info: Optional[dict], outcome: str, detail: str = "") -> None:
        what = OUTCOME_TEXT.get(outcome, outcome)
        to = f" → «{self._label_of(cid)}»" if cid is not None else ""
        extra = f" ({detail})" if detail and outcome not in ("hold",) else ""
        if outcome in ("hold", "park", "gone", "better"):
            what, extra = detail or what, ""
        self._why_add(icon, f"«{tk.label}»{to}: «{tk.snippet}» ← {what}{extra}")

    def _stat(self, side: str, cid: int, what: str, n: int = 1) -> None:
        st = self.state.settings.setdefault("stats", {})
        day = self._today()
        rec = st.setdefault(day, {"s": {}, "d": {}})
        slot = rec[side].setdefault(str(cid), {})
        slot[what] = slot.get(what, 0) + n
        if len(st) > STATS_DAYS:
            for old in sorted(st)[:-STATS_DAYS]:
                st.pop(old, None)
        self._stats_dirty = True

    def _stats_of(self, side: str, cid: int, days: int = 1) -> Dict[str, int]:
        st = self.state.settings.get("stats") or {}
        out: Dict[str, int] = {}
        for day in sorted(st)[-days:]:
            for k, v in (st[day].get(side, {}).get(str(cid)) or {}).items():
                out[k] = out.get(k, 0) + v
        return out

    # ================================================================================ a restart in the middle of the night
    def _pending_floor(self, everything: bool = False) -> Dict[str, int]:
        """For every source: the first id of its oldest post that waits in memory for long (a quiet night, a digest,
        a slow queue, a hold) and would be lost by a restart. It is saved; after a restart the poller reads from there.
        `everything`: we are stopping right now, so every post that is not finished counts, however young."""
        now = time.monotonic()
        min_age = 0.0 if everything else FLOOR_AFTER
        low: Dict[int, int] = {}

        def see(src: int, first: int) -> None:
            if first < low.get(src, first + 1):
                low[src] = first

        def ticket(tk: Ticket) -> None:
            if tk.kind == "mirror" and tk.msgs and not tk.deleted:
                see(tk.src, min(int(m.id) for m in tk.msgs))

        for jobs in self._parked.values():
            for job in jobs:
                ticket(job.ticket)
        for dq in self._dests.values():
            for job in dq.items + ([dq.current] if dq.current is not None else []):
                if now - job.t0 >= min_age:
                    ticket(job.ticket)
        for h in self._held.values():
            if now - h.first >= min_age:
                ticket(h.ticket)
        if everything:
            for kind, chat_id, msgs in list(getattr(self.queue, "_queue", ())):      # not yet looked at by the router
                if kind == "mirror" and msgs:
                    see(chat_id, min(int(m.id) for m in msgs))
        for buf in self._digests.values():
            for item in buf["items"]:
                if "mid" in item:
                    see(item["sid"], item["mid"])
        return {str(k): v for k, v in low.items()}

    def _save_floor(self, everything: bool = False) -> None:
        floor = self._pending_floor(everything)
        if floor != (self.state.settings.get("floor") or {}):
            if floor:
                self.state.settings["floor"] = floor
            else:
                self.state.settings.pop("floor", None)
            self.state.touch()

    def _begin_replay(self) -> None:
        """The first look after a start: whatever was still waiting when the last run ended is read again (what was
        sent meanwhile is known as a repeat)."""
        cur = self.state.settings.setdefault("cur", {})
        for key, first in (self.state.settings.get("floor") or {}).items():
            try:
                cid, first = int(key), int(first)
            except (TypeError, ValueError):
                continue
            top = cur.get(key)
            if top is not None and first - 1 < top:
                self._replay[cid] = (first, int(top))
                cur[key] = first - 1
                self._stats_dirty = True

    # ================================================================================ catching up and looking
    def _cursor(self, cid: int) -> Optional[int]:
        v = (self.state.settings.get("cur") or {}).get(str(cid))
        return int(v) if v is not None else None

    def _set_cursor(self, cid: int, mid: int) -> None:
        self.state.settings.setdefault("cur", {})[str(cid)] = int(mid)
        self._stats_dirty = True

    async def _poller(self) -> None:
        """After the start, and then every few minutes: look at every source for posts the updates did not
        bring (the bot was off, Telegram skipped an update ...). What the live updates already brought is
        known by the cursor of the source and is not taken twice."""
        await asyncio.sleep(POLL_FIRST_DELAY)
        first = True
        last = 0.0
        while True:
            interval = float(self._g("poll") or 0)
            if first or (interval > 0 and time.monotonic() - last >= interval):
                try:
                    await self._poll_once(first)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("looking at the sources failed")
                first = False
                last = time.monotonic()
                interval = float(self._g("poll") or 0)
            # a short sleep, so that a changed /set poll is noticed within POLL_TICK seconds
            await asyncio.sleep(min(interval, POLL_TICK) if interval > 0 else POLL_TICK)

    async def _poll_once(self, first: bool = False) -> int:
        """One round over the sources. -> how many posts were handed to the router."""
        interval = float(self._g("poll") or 0)
        if not first and interval <= 0:
            return 0
        catch = int(self._g("catchup") or 0)
        cutoff = self._now() - (catch if catch > 0 else 3600)
        discard = bool(self.state.paused)                # a pause means: what happens meanwhile is not published
        if first:
            self._begin_replay()
        handed = 0
        for cid, info in list(self.state.sources.items()):
            peer = await self._peer_for(cid, info)
            if peer is None:
                continue
            cur = self._cursor(cid)
            try:
                if cur is None:                          # a new source: start from now, do not pour out its history
                    top = [m for m in (await self.client.get_messages(peer, limit=1) or []) if m is not None]
                    if top:
                        self._set_cursor(cid, max(int(m.id) for m in top))
                    self._poll_ok(cid)
                    continue
                got = await self.client.get_messages(peer, limit=POLL_BATCH, min_id=cur, reverse=True)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                await self._poll_failed(cid, info, e)
                continue
            self._poll_ok(cid)
            fresh = [m for m in (got or []) if m is not None and int(m.id) > cur and getattr(m, "action", None) is None
                     and not getattr(m, "out", False)]
            fresh.sort(key=lambda m: int(m.id))
            rp = self._replay.get(cid)
            for post in dupes.group_posts(fresh):
                date = getattr(post[0], "date", None)
                stamp = date.timestamp() if hasattr(date, "timestamp") else self._now()
                again = rp is not None and rp[0] <= int(post[0].id) <= rp[1]       # it was waiting when we stopped
                if discard or (stamp < cutoff and not again):
                    self._advance(cid, post)             # too old (or paused): seen, not published
                    if not discard:
                        self._why_add("⏭", f"«{info.get('title') or cid}»: «{_snippet(post)}» ← خیلی قدیمی بود (جبران نشد)")
                    continue
                before = self.queue.qsize()
                self._enqueue("mirror", cid, post)
                if self.queue.qsize() > before:
                    handed += 1
                    self._why_add("📥", f"«{info.get('title') or cid}»: «{_snippet(post)}» ← " + (
                        "موقعِ خاموش‌شدنِ ربات هنوز منتظر بود؛ دوباره خوانده شد" if again else "از قلم افتاده بود؛ جبران شد"))
            seen = [int(m.id) for m in (got or []) if m is not None]
            if seen and max(seen) > cur:                  # service messages, our own ...: looked at, never again
                self._set_cursor(cid, max(seen))
            if rp is not None and (self._cursor(cid) or 0) >= rp[1]:
                self._replay.pop(cid, None)               # everything that was waiting has been read again
        return handed

    def _poll_ok(self, cid: int) -> None:
        self._poll_fails.pop(cid, None)

    async def _poll_failed(self, cid: int, info: dict, exc: Exception) -> None:
        n = self._poll_fails[cid] = self._poll_fails.get(cid, 0) + 1
        log.info("could not look at source %s (%d): %s", cid, n, type(exc).__name__)
        if n >= POLL_FAILS_BEFORE_NOTICE and self._allow(("poll-fail", cid), 6 * 3600):
            _key, why = await self._why(exc, cid, info)
            await self.notify_owner(
                f"⚠️ نمی‌توانم به کانالِ مبدأ «{info.get('title') or cid}» سر بزنم: {why}\n"
                "شاید ربات از آن بیرون شده یا کانال پاک شده؛ اگر دیگر لازمش نداری: /rmsrc")

    # ================================================================================ upkeep (every minute)
    async def _maintain_delivery(self) -> None:
        now = self._now()
        for store in (self.state.sources, self.state.targets):
            for cid, info in list(store.items()):
                m = info.get("muted")
                if m is not None and m >= 0 and now >= m:
                    info.pop("muted", None)
                    self.state.touch()
                    await self.notify_owner(f"🔔 سکوتِ کانال «{info.get('title') or cid}» تمام شد؛ دوباره کار می‌کند.")
        await self._check_silence(now)
        await self._report_tick(now)
        self._save_floor()
        if self._stats_dirty:
            self._stats_dirty = False
            self.state.touch()
        self._edited_text = {k: v for k, v in list(self._edited_text.items())[-2000:]}

    async def _check_silence(self, now: float) -> None:
        for cid, info in list(self.state.sources.items()):
            limit = int(kn.effective("silence", info, self.state.settings) or 0)
            if limit <= 0 or cid in self._silent_told or self._is_muted(info):
                continue
            last = self._last_in.get(cid)
            if last is None:                              # not known since when: count from now
                self._last_in[cid] = now
                continue
            if now - last >= limit:
                self._silent_told.add(cid)
                await self.notify_owner(
                    f"🤫 از کانال «{info.get('title') or cid}» {windows.fmt_duration(now - last)} است پستی نیامده. "
                    "شاید کانال ساکت است، شاید ربات دیگر آن را نمی‌بیند (/checkdst).")

    # (`_report_tick`, the owner's daily report of /set report, lives in insight.py)
