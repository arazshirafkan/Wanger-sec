"""Everything the bot must remember between restarts. No Telethon in here."""
from __future__ import annotations

import json
import time
from typing import Callable, Dict, List, Optional, Set, Tuple

import btnmatch                    # pure helpers (no Telethon): which button of a robot's message to press
from commands import norm          # a tiny pure helper (no Telethon)

# On/off switches of a group (all start switched OFF).
FEATURES = (
    "links", "flood", "service",
    "signals", "similar", "names", "alphabet", "antichannel",
    "reports", "kickbots", "joinreq", "cas", "dry",
)
SCHEMA_VERSION = 3          # 1 = first version, 2 = + weekly timers, 3 = + fill jobs, skip words; older files are still read
MAX_BOT_BTNS = 10           # button texts that may be named for one robot ("press mode")
# keys of a channel's dict that belong to the owner's settings, not to what Telegram says about the channel:
# "o" = its settings (knobs.py), "nf" = it forbids forwarding (learned), "muted" = silenced until (unix time)
CHANNEL_KEEPS = ("o", "nf", "muted")
MAX_SKIPS = 50              # «do not forward» phrases
MAX_FILLS = 8               # fill jobs (running, paused or finished) kept at the same time

# Other per-group values: key -> factory of the starting value.
GROUP_EXTRAS: Dict[str, Callable[[], object]] = {
    "joinreq_auto": lambda: False,   # approve the harmless join requests too
    "antispam": lambda: None,        # Telegram's own anti-spam, as last set by us
    "slow": lambda: 0,               # slow mode seconds, as last set by us
    "lock": lambda: None,            # {"at", "until", "by", "orig"} while locked
    "welcome": lambda: None,         # welcome text for new members
    "rules": lambda: "",             # the group rules text
    "notes": lambda: {},             # name -> text
    "trusted": lambda: {},           # str(user id) -> expiry timestamp or None
    "samples": lambda: [],           # spam texts marked by admins
    "gadmins": lambda: False,        # the group's Telegram admins may command the bot too (the creator decides)
}


# ---- forwarding categories ------------------------------------------------------
# A source channel sends its posts only to the destination channels that share a
# category with it. A channel without categories is in the category "عمومی", so a
# setup that never used categories keeps working exactly as before (all -> all).
DEFAULT_CAT = "عمومی"
_GENERAL_WORDS = frozenset({"عمومی", "general", "default"})


def cat_key(name: str) -> str:
    """The form in which two category names are compared (case, half-spaces, Arabic letters)."""
    return norm(name)


def clean_cats(names) -> List[str]:
    """Names as typed -> a tidy list: one spelling per category, 'general' words unified."""
    out: List[str] = []
    seen: Set[str] = set()
    for raw in names or ():
        name = str(raw).strip()
        if not name:
            continue
        if cat_key(name) in _GENERAL_WORDS:
            name = DEFAULT_CAT
        key = cat_key(name)
        if key not in seen:
            seen.add(key)
            out.append(name)
    return out


def chan_cats(info: dict) -> List[str]:
    """The categories of a channel; `["عمومی"]` if it has none."""
    return clean_cats((info or {}).get("cats")) or [DEFAULT_CAT]


def cat_keys(info: dict) -> Set[str]:
    return {cat_key(c) for c in chan_cats(info)}


def _int_keys(d) -> Dict[int, object]:
    return {int(k): v for k, v in (d or {}).items()}


def _fill_group(g: dict) -> dict:
    g.setdefault("title", "")
    g.setdefault("active", False)
    g.setdefault("until", None)
    for f in FEATURES:
        g.setdefault(f, False)
    for key, make in GROUP_EXTRAS.items():
        g.setdefault(key, make())
    return g


class State:
    def __init__(self, data: Optional[dict] = None, clock: Callable[[], float] = time.time,
                 on_change: Optional[Callable[[], None]] = None):
        self._clock = clock
        self.on_change = on_change or (lambda: None)
        self._load(data or {})

    def _load(self, data: dict) -> None:
        """Take every list and setting from a stored dict (also /restore: a backup replaces them all)."""
        self.admins: Dict[int, str] = _int_keys(data.get("admins"))     # id -> label
        self.bots: Dict[int, str] = _int_keys(data.get("bots"))         # id -> label
        # id -> {"dst": [...], "cats": [...], "cap": n, "mode": "press", "btn": ["button text", ...]}
        self.bot_opts: Dict[int, dict] = _int_keys(data.get("bot_opts"))
        self.sources: Dict[int, dict] = _int_keys(data.get("sources"))  # channel id -> info
        self.targets: Dict[int, dict] = _int_keys(data.get("targets"))
        self.groups: Dict[int, dict] = _int_keys(data.get("groups"))
        self.gbans: Dict[int, dict] = _int_keys(data.get("gbans"))      # user id -> {"by", "at", "note"}
        self.settings: dict = dict(data.get("settings") or {})          # paused / dedup_hours / copy_mode
        self.rewrites: List[List[str]] = [list(p) for p in (data.get("rewrites") or [])]
        self.strips: List[str] = list(data.get("strips") or [])
        self.schedules: Dict[int, dict] = _int_keys(data.get("schedules"))  # weekly timer posts: id -> record
        self.skips: List[str] = list(data.get("skips") or [])           # posts with these words are not forwarded
        self.fills: Dict[int, dict] = _int_keys(data.get("fills"))      # "fill" jobs: id -> record (see filling.py)
        for g in self.groups.values():
            _fill_group(g)

    def replace_with(self, data: dict) -> None:
        """/restore: everything this state holds is replaced by what a backup holds."""
        self._load(data)
        self._changed()

    # ------------------------------------------------------------ storage
    def to_dict(self) -> dict:
        def sk(d):
            return {str(k): v for k, v in d.items()}
        return {
            "v": SCHEMA_VERSION,
            "admins": sk(self.admins),
            "bots": sk(self.bots),
            "bot_opts": sk(self.bot_opts),
            "sources": sk(self.sources),
            "targets": sk(self.targets),
            "groups": sk(self.groups),
            "gbans": sk(self.gbans),
            "settings": self.settings,
            "rewrites": self.rewrites,
            "strips": self.strips,
            "schedules": sk(self.schedules),
            "skips": self.skips,
            "fills": sk(self.fills),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=1, sort_keys=True)

    @classmethod
    def from_json(cls, text: str, **kwargs) -> "State":
        return cls(json.loads(text), **kwargs)

    def _changed(self) -> None:
        self.on_change()

    # ------------------------------------------------------- bot admins
    def is_admin(self, uid: int) -> bool:
        return uid in self.admins

    def add_admin(self, uid: int, label: str = "") -> bool:
        new = uid not in self.admins
        self.admins[uid] = label or self.admins.get(uid, "")
        self._changed()
        return new

    def remove_admin(self, uid: int) -> bool:
        if uid not in self.admins:
            return False
        del self.admins[uid]
        self._changed()
        return True

    # ------------------------------------------------ authorised robots
    def add_bot(self, uid: int, label: str = "") -> bool:
        new = uid not in self.bots
        self.bots[uid] = label or self.bots.get(uid, "")
        self._changed()
        return new

    def remove_bot(self, uid: int) -> bool:
        if uid not in self.bots:
            return False
        del self.bots[uid]
        self.bot_opts.pop(uid, None)
        self._changed()
        return True

    def set_bot_dst(self, uid: int, dst: Optional[List[int]], cats: Optional[List[str]] = None) -> None:
        """Only these destination channels (and the destinations of these categories).
        `None` and no categories = all of them. An empty list means "none": the bot
        stays restricted, it is never widened by itself."""
        opts = self.bot_opts.setdefault(uid, {})
        cats = clean_cats(cats)
        if dst is None or (cats and not dst):
            opts.pop("dst", None)
        else:
            opts["dst"] = sorted(set(dst))
        if cats:
            opts["cats"] = cats
        else:
            opts.pop("cats", None)
        self._tidy_bot_opts(uid)
        self._changed()

    def set_bot_cap(self, uid: int, cap: Optional[int]) -> None:
        """At most `cap` posts per day (None or 0 = no limit)."""
        opts = self.bot_opts.setdefault(uid, {})
        if cap:
            opts["cap"] = int(cap)
        else:
            opts.pop("cap", None)
        self._tidy_bot_opts(uid)
        self._changed()

    # --- "press mode": press the robot's own buttons instead of publishing its messages
    def set_bot_mode(self, uid: int, mode: str) -> None:
        """"press" = this account presses the named buttons of the robot's messages and does NOT
        publish them; anything else = "forward" (the default: the robot's messages are published)."""
        opts = self.bot_opts.setdefault(uid, {})
        if mode == "press":
            opts["mode"] = "press"
        else:
            opts.pop("mode", None)
        self._tidy_bot_opts(uid)
        self._changed()

    def bot_mode(self, uid: int) -> str:
        return "press" if (self.bot_opts.get(uid) or {}).get("mode") == "press" else "forward"

    def bot_btns(self, uid: int) -> List[str]:
        """The button texts this robot's buttons are recognised by (see btnmatch.py)."""
        return list((self.bot_opts.get(uid) or {}).get("btn") or [])

    def add_bot_btn(self, uid: int, text: str) -> str:
        """Name one more button to press: 'ok' | 'exists' | 'full' | 'invalid'."""
        clean = btnmatch.clean_pattern(text)
        if clean is None:
            return "invalid"
        have = self.bot_btns(uid)
        if any(btnmatch.same_pattern(clean, h) for h in have):
            return "exists"
        if len(have) >= MAX_BOT_BTNS:
            return "full"
        self.bot_opts.setdefault(uid, {})["btn"] = have + [clean]
        self._changed()
        return "ok"

    def remove_bot_btn(self, uid: int, text: str) -> bool:
        have = self.bot_btns(uid)
        left = [h for h in have if not btnmatch.same_pattern(h, text)]
        if len(left) == len(have):
            return False
        self._set_bot_btns(uid, left)
        return True

    def clear_bot_btns(self, uid: int) -> int:
        n = len(self.bot_btns(uid))
        if n:
            self._set_bot_btns(uid, [])
        return n

    def _set_bot_btns(self, uid: int, btns: List[str]) -> None:
        opts = self.bot_opts.setdefault(uid, {})
        if btns:
            opts["btn"] = list(btns)
        else:
            opts.pop("btn", None)
        self._tidy_bot_opts(uid)
        self._changed()

    def _tidy_bot_opts(self, uid: int) -> None:
        if not self.bot_opts.get(uid):
            self.bot_opts.pop(uid, None)

    def bot_dst(self, uid: int) -> Optional[List[int]]:
        return (self.bot_opts.get(uid) or {}).get("dst")

    def bot_cats(self, uid: int) -> List[str]:
        return list((self.bot_opts.get(uid) or {}).get("cats") or [])

    def bot_restricted(self, uid: int) -> bool:
        """True if this robot may publish only to some destinations (possibly none)."""
        opts = self.bot_opts.get(uid) or {}
        return "dst" in opts or bool(opts.get("cats"))

    def bot_cap(self, uid: int) -> Optional[int]:
        return (self.bot_opts.get(uid) or {}).get("cap")

    def bot_targets(self, uid: int) -> Dict[int, dict]:
        """The destination channels a robot's posts go to."""
        if not self.bot_restricted(uid):
            return dict(self.targets)
        opts = self.bot_opts.get(uid) or {}
        ids = set(opts.get("dst") or [])
        keys = {cat_key(c) for c in opts.get("cats") or []}
        return {cid: info for cid, info in self.targets.items()
                if cid in ids or (keys & cat_keys(info))}

    # --------------------------------------------------------- channels
    def _add_channel(self, kind: str, chat_id: int, info: dict, cats: Optional[List[str]]) -> str:
        other = self.targets if kind == "src" else self.sources
        if chat_id in other:
            return "conflict"
        store = self.sources if kind == "src" else self.targets
        old = store.get(chat_id)
        info = dict(info)
        info.pop("cats", None)
        wanted = clean_cats(cats)
        if wanted and wanted != [DEFAULT_CAT]:
            info["cats"] = wanted
        elif not wanted and old and old.get("cats"):
            info["cats"] = list(old["cats"])          # re-adding without categories keeps them
        for key in CHANNEL_KEEPS:                     # settings of the channel survive a re-add
            if old and key in old and key not in info:
                info[key] = old[key]
        store[chat_id] = info
        self._changed()
        if old is None:
            return "ok"
        return "updated" if wanted and cat_keys(old) != cat_keys(info) else "exists"

    def add_source(self, chat_id: int, info: dict, cats: Optional[List[str]] = None) -> str:
        """'ok' | 'exists' | 'updated' (its categories changed) | 'conflict' (already a destination)."""
        return self._add_channel("src", chat_id, info, cats)

    def add_target(self, chat_id: int, info: dict, cats: Optional[List[str]] = None) -> str:
        return self._add_channel("dst", chat_id, info, cats)

    def set_cats(self, chat_id: int, cats: List[str]) -> Optional[str]:
        """Give a channel exactly these categories. -> 'src' | 'dst' | None (not a known channel)."""
        wanted = clean_cats(cats) or [DEFAULT_CAT]
        for kind, store in (("src", self.sources), ("dst", self.targets)):
            if chat_id in store:
                if wanted == [DEFAULT_CAT]:
                    store[chat_id].pop("cats", None)
                else:
                    store[chat_id]["cats"] = wanted
                self._changed()
                return kind
        return None

    def source_targets(self, chat_id: int) -> Dict[int, dict]:
        """The destination channels that get the posts of this source channel
        (those that share a category with it)."""
        src = self.sources.get(chat_id)
        if src is None:
            return {}
        keys = cat_keys(src)
        return {cid: info for cid, info in self.targets.items() if keys & cat_keys(info)}

    def categories(self) -> Dict[str, dict]:
        """category key -> {"name": ..., "src": [channel ids], "dst": [channel ids]}."""
        out: Dict[str, dict] = {}
        for kind, store in (("src", self.sources), ("dst", self.targets)):
            for cid, info in store.items():
                for name in chan_cats(info):
                    rec = out.setdefault(cat_key(name), {"name": name, "src": [], "dst": []})
                    rec[kind].append(cid)
        return out

    def remove_source(self, chat_id: int) -> bool:
        if chat_id not in self.sources:
            return False
        del self.sources[chat_id]
        self._changed()
        return True

    def remove_target(self, chat_id: int) -> bool:
        if chat_id not in self.targets:
            return False
        del self.targets[chat_id]
        for opts in self.bot_opts.values():      # a bot can no longer point at it
            dst = opts.get("dst")
            if dst is not None and chat_id in dst:
                rest = [c for c in dst if c != chat_id]
                if rest or not opts.get("cats"):
                    opts["dst"] = rest           # stays restricted - never widened by itself
                else:
                    opts.pop("dst")              # the robot's categories still limit it
        self._changed()
        return True

    # ----------------------------------------------------------- groups
    def group(self, chat_id: int) -> Optional[dict]:
        return self.groups.get(chat_id)

    def ensure_group(self, chat_id: int, title: str = "") -> dict:
        g = self.groups.get(chat_id)
        if g is None:
            g = _fill_group({"title": title, "active": False, "until": None, "by": None, "at": None})
            self.groups[chat_id] = g
        elif title and g.get("title") != title:
            g["title"] = title
        return g

    def activate(self, chat_id: int, title: str, days: Optional[int], by: int,
                 defaults: Tuple[str, ...] = ()) -> dict:
        """Allow the bot to work in this group for `days` days (None = forever)."""
        existed = chat_id in self.groups
        g = self.ensure_group(chat_id, title)
        if not existed:
            for f in defaults:
                g[f] = True
        now = self._clock()
        g["active"] = True
        g["until"] = None if days is None else now + days * 86400
        g["by"] = by
        g["at"] = now
        self._changed()
        return g

    def deactivate(self, chat_id: int) -> bool:
        g = self.groups.get(chat_id)
        if not g or not g["active"]:
            return False
        g["active"] = False
        g["at"] = self._clock()
        self._changed()
        return True

    def is_active(self, chat_id: int) -> bool:
        g = self.groups.get(chat_id)
        if not g or not g["active"]:
            return False
        until = g["until"]
        return until is None or self._clock() < until

    def active_groups(self) -> List[int]:
        return [cid for cid in self.groups if self.is_active(cid)]

    def set_feature(self, chat_id: int, feature: str, enabled: bool, title: str = "") -> dict:
        if feature not in FEATURES:
            raise ValueError(feature)
        g = self.ensure_group(chat_id, title)
        g[feature] = bool(enabled)
        self._changed()
        return g

    def feature_on(self, chat_id: int, feature: str) -> bool:
        """True only if the group is active AND the feature is switched on."""
        return self.is_active(chat_id) and bool(self.groups[chat_id].get(feature))

    def set_value(self, chat_id: int, key: str, value, title: str = "") -> dict:
        """Set one of the non-switch values of a group (see GROUP_EXTRAS)."""
        if key not in GROUP_EXTRAS:
            raise ValueError(key)
        g = self.ensure_group(chat_id, title)
        g[key] = value
        self._changed()
        return g

    def remaining(self, chat_id: int) -> Optional[float]:
        """Seconds left, or None if inactive/permanent."""
        g = self.groups.get(chat_id)
        if not g or not g["active"] or g["until"] is None:
            return None
        return max(0.0, g["until"] - self._clock())

    def expire_due(self) -> List[Tuple[int, str]]:
        """Flip groups whose time is over to inactive; return them."""
        now = self._clock()
        done = []
        for cid, g in self.groups.items():
            if g["active"] and g["until"] is not None and now >= g["until"]:
                g["active"] = False
                done.append((cid, g.get("title", "")))
        if done:
            self._changed()
        return done

    # ---------------------------------------------------- trusted people
    def trust(self, chat_id: int, uid: int, until: Optional[float] = None, title: str = "") -> None:
        """Exempt a person from the content rules of this group (until a time, or for ever)."""
        g = self.ensure_group(chat_id, title)
        g["trusted"][str(uid)] = until
        self._changed()

    def untrust(self, chat_id: int, uid: int) -> bool:
        g = self.groups.get(chat_id)
        if not g or str(uid) not in g["trusted"]:
            return False
        del g["trusted"][str(uid)]
        self._changed()
        return True

    def is_trusted(self, chat_id: int, uid: int) -> bool:
        g = self.groups.get(chat_id)
        if not g:
            return False
        key = str(uid)
        if key not in g["trusted"]:
            return False
        until = g["trusted"][key]
        if until is not None and self._clock() >= until:
            del g["trusted"][key]                 # expired
            self._changed()
            return False
        return True

    def trusted(self, chat_id: int) -> List[Tuple[int, Optional[float]]]:
        g = self.groups.get(chat_id)
        if not g:
            return []
        now = self._clock()
        return sorted(
            (int(k), v) for k, v in g["trusted"].items() if v is None or now < v
        )

    # -------------------------------------------------------- spam samples
    def add_sample(self, chat_id: int, text: str, limit: int = 200, title: str = "") -> bool:
        """Remember a spam text. False if it is already known."""
        g = self.ensure_group(chat_id, title)
        if text in g["samples"]:
            return False
        g["samples"].append(text)
        del g["samples"][:-max(1, limit)]         # keep only the newest `limit`
        self._changed()
        return True

    def clear_samples(self, chat_id: int) -> int:
        g = self.groups.get(chat_id)
        if not g or not g["samples"]:
            return 0
        n = len(g["samples"])
        g["samples"] = []
        self._changed()
        return n

    def samples(self, chat_id: int) -> List[str]:
        g = self.groups.get(chat_id)
        return g["samples"] if g else []

    # ------------------------------------------- welcome, rules and notes
    def set_welcome(self, chat_id: int, text: Optional[str], title: str = "") -> None:
        self.set_value(chat_id, "welcome", text or None, title)

    def set_rules(self, chat_id: int, text: str, title: str = "") -> None:
        self.set_value(chat_id, "rules", text or "", title)

    def set_note(self, chat_id: int, name: str, text: str, title: str = "") -> bool:
        """True if the note is new, False if it replaced an old one."""
        g = self.ensure_group(chat_id, title)
        new = name not in g["notes"]
        g["notes"][name] = text
        self._changed()
        return new

    def remove_note(self, chat_id: int, name: str) -> bool:
        g = self.groups.get(chat_id)
        if not g or name not in g["notes"]:
            return False
        del g["notes"][name]
        self._changed()
        return True

    def notes(self, chat_id: int) -> Dict[str, str]:
        g = self.groups.get(chat_id)
        return g["notes"] if g else {}

    # ------------------------------------------------- shared ban list
    def gban(self, uid: int, by: int, note: str = "") -> bool:
        """Put a user on the shared ban list. False if he was already there."""
        new = uid not in self.gbans
        self.gbans[uid] = {"by": by, "at": self._clock(), "note": note}
        self._changed()
        return new

    def ungban(self, uid: int) -> bool:
        if uid not in self.gbans:
            return False
        del self.gbans[uid]
        self._changed()
        return True

    def is_gbanned(self, uid: int) -> bool:
        return uid in self.gbans

    # ---------------------------------------------------- publishing settings
    @property
    def paused(self) -> bool:
        return bool(self.settings.get("paused"))

    def set_setting(self, key: str, value) -> None:
        if value is None:
            self.settings.pop(key, None)
        else:
            self.settings[key] = value
        self._changed()

    def add_rewrite(self, find: str, to: str) -> str:
        """'ok' | 'updated'."""
        for pair in self.rewrites:
            if pair[0].lower() == find.lower():
                pair[1] = to
                self._changed()
                return "updated"
        self.rewrites.append([find, to])
        self._changed()
        return "ok"

    def remove_rewrite(self, find: str) -> bool:
        for i, pair in enumerate(self.rewrites):
            if pair[0].lower() == find.lower():
                del self.rewrites[i]
                self._changed()
                return True
        return False

    def add_strip(self, text: str) -> bool:
        if any(t.lower() == text.lower() for t in self.strips):
            return False
        self.strips.append(text)
        self._changed()
        return True

    def remove_strip(self, text: str) -> bool:
        for i, t in enumerate(self.strips):
            if t.lower() == text.lower():
                del self.strips[i]
                self._changed()
                return True
        return False

    # ------------------------------------------------- «do not forward» words
    def add_skip(self, text: str) -> str:
        """'ok' | 'exists' | 'invalid' (empty, one letter, too long) | 'full'."""
        clean = btnmatch.clean_pattern(text)
        if clean is None:
            return "invalid"
        if any(btnmatch.same_pattern(clean, t) for t in self.skips):
            return "exists"
        if len(self.skips) >= MAX_SKIPS:
            return "full"
        self.skips.append(clean)
        self._changed()
        return "ok"

    def remove_skip(self, text: str) -> bool:
        left = [t for t in self.skips if not btnmatch.same_pattern(t, text)]
        if len(left) == len(self.skips):
            return False
        self.skips = left
        self._changed()
        return True

    # ------------------------------------------------------------ fill jobs
    def add_fill(self, rec: dict) -> int:
        """Store a new fill job; its number is never reused."""
        seq = max(int(self.settings.get("fill_seq") or 0), max(self.fills, default=0)) + 1
        self.settings["fill_seq"] = seq
        self.fills[seq] = rec
        self._changed()
        return seq

    def remove_fill(self, fid: int) -> Optional[dict]:
        rec = self.fills.pop(fid, None)
        if rec is not None:
            self._changed()
        return rec

    # ------------------------------------------------------- weekly timers
    def add_schedule(self, rec: dict) -> int:
        """Store a new weekly timer; its number is never reused."""
        seq = max(int(self.settings.get("sched_seq") or 0), max(self.schedules, default=0)) + 1
        self.settings["sched_seq"] = seq
        self.schedules[seq] = rec
        self._changed()
        return seq

    def remove_schedule(self, sid: int) -> Optional[dict]:
        rec = self.schedules.pop(sid, None)
        if rec is not None:
            self._changed()
        return rec

    def touch(self) -> None:
        """Something inside a stored record was changed in place: save it."""
        self._changed()

