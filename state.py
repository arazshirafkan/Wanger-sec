"""Everything the bot must remember between restarts. No Telethon in here."""
from __future__ import annotations

import json
import time
from typing import Callable, Dict, List, Optional, Tuple

FEATURES = ("links", "flood", "service")
SCHEMA_VERSION = 1


def _int_keys(d) -> Dict[int, object]:
    return {int(k): v for k, v in (d or {}).items()}


class State:
    def __init__(self, data: Optional[dict] = None, clock: Callable[[], float] = time.time,
                 on_change: Optional[Callable[[], None]] = None):
        data = data or {}
        self._clock = clock
        self.on_change = on_change or (lambda: None)
        self.admins: Dict[int, str] = _int_keys(data.get("admins"))     # id -> label
        self.bots: Dict[int, str] = _int_keys(data.get("bots"))         # id -> label
        self.sources: Dict[int, dict] = _int_keys(data.get("sources"))  # channel id -> info
        self.targets: Dict[int, dict] = _int_keys(data.get("targets"))
        self.groups: Dict[int, dict] = _int_keys(data.get("groups"))
        for g in self.groups.values():
            g.setdefault("title", "")
            g.setdefault("active", False)
            g.setdefault("until", None)
            for f in FEATURES:
                g.setdefault(f, False)

    # ------------------------------------------------------------ storage
    def to_dict(self) -> dict:
        def sk(d):
            return {str(k): v for k, v in d.items()}
        return {
            "v": SCHEMA_VERSION,
            "admins": sk(self.admins),
            "bots": sk(self.bots),
            "sources": sk(self.sources),
            "targets": sk(self.targets),
            "groups": sk(self.groups),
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
        self._changed()
        return True

    # --------------------------------------------------------- channels
    def add_source(self, chat_id: int, info: dict) -> str:
        """'ok' | 'exists' | 'conflict' (already a destination)."""
        if chat_id in self.targets:
            return "conflict"
        exists = chat_id in self.sources
        self.sources[chat_id] = info
        self._changed()
        return "exists" if exists else "ok"

    def add_target(self, chat_id: int, info: dict) -> str:
        if chat_id in self.sources:
            return "conflict"
        exists = chat_id in self.targets
        self.targets[chat_id] = info
        self._changed()
        return "exists" if exists else "ok"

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
        self._changed()
        return True

    # ----------------------------------------------------------- groups
    def group(self, chat_id: int) -> Optional[dict]:
        return self.groups.get(chat_id)

    def ensure_group(self, chat_id: int, title: str = "") -> dict:
        g = self.groups.get(chat_id)
        if g is None:
            g = {"title": title, "active": False, "until": None, "by": None, "at": None}
            for f in FEATURES:
                g[f] = False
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
