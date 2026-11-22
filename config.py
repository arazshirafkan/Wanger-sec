"""Settings, read from environment variables (or a local .env file)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import FrozenSet, Tuple


class ConfigError(Exception):
    pass


AD_RULE_NAMES = {"url", "mention", "forward"}
FEATURE_NAMES = {"links", "flood", "service"}


def load_dotenv(path: str = ".env") -> None:
    """Tiny .env reader for running on your own computer. Real environment
    variables always win."""
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                value = value.strip().strip('"').strip("'")
                os.environ.setdefault(key.strip(), value)
    except FileNotFoundError:
        pass


def _get(name: str, default=None):
    v = os.environ.get(name)
    if v is None or not v.strip():
        return default
    return v.strip()


def _int(name: str, default=None, minimum: int = 0) -> int:
    raw = _get(name)
    if raw is None:
        if default is None:
            raise ConfigError(f"متغیر {name} تنظیم نشده است.")
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"مقدار {name} باید عدد باشد (الان: {raw!r}).")
    if value < minimum:
        raise ConfigError(f"مقدار {name} باید حداقل {minimum} باشد.")
    return value


def _names(name: str, allowed: set, default: str) -> FrozenSet[str]:
    raw = _get(name, default) or ""
    items = {x.strip().lower() for x in raw.split(",") if x.strip()}
    bad = items - allowed
    if bad:
        raise ConfigError(f"مقدار نامعتبر در {name}: {', '.join(sorted(bad))} (مجاز: {', '.join(sorted(allowed))})")
    return frozenset(items)


@dataclass(frozen=True)
class Config:
    api_id: int
    api_hash: str
    session: str
    owner_id: int
    port: int
    startup_delay: int
    state_backend: str
    state_file: str
    flood_max: int
    flood_window: int
    spam_repeat: int
    spam_window: int
    mute_minutes: int
    notice_ttl: int
    ad_rules: FrozenSet[str]
    default_features: Tuple[str, ...]
    hide_source: bool
    log_level: str


def load_config() -> Config:
    load_dotenv()
    api_hash = _get("API_HASH")
    session = _get("TG_SESSION")
    if not api_hash:
        raise ConfigError("متغیر API_HASH تنظیم نشده است.")
    if not session:
        raise ConfigError("متغیر TG_SESSION تنظیم نشده است (با make_session.py بساز).")
    backend = (_get("STATE_BACKEND", "telegram") or "").lower()
    if backend not in ("telegram", "file"):
        raise ConfigError("STATE_BACKEND باید telegram یا file باشد.")
    return Config(
        api_id=_int("API_ID", minimum=1),
        api_hash=api_hash,
        session=session,
        owner_id=_int("OWNER_ID", minimum=1),
        port=_int("PORT", default=10000, minimum=1),
        startup_delay=_int("STARTUP_DELAY", default=40),
        state_backend=backend,
        state_file=_get("STATE_FILE", "state.json"),
        flood_max=_int("FLOOD_MAX", default=5, minimum=1),
        flood_window=_int("FLOOD_WINDOW", default=6, minimum=1),
        spam_repeat=_int("SPAM_REPEAT", default=3, minimum=2),
        spam_window=_int("SPAM_WINDOW", default=60, minimum=5),
        mute_minutes=_int("MUTE_MINUTES", default=10, minimum=1),
        notice_ttl=_int("NOTICE_TTL", default=12),
        ad_rules=_names("AD_RULES", AD_RULE_NAMES, "url,mention,forward"),
        default_features=tuple(sorted(_names("DEFAULT_FEATURES", FEATURE_NAMES, ""))),
        hide_source=(_get("FORWARD_HIDE_SOURCE", "0") or "0").lower() in ("1", "true", "yes"),
        log_level=(_get("LOG_LEVEL", "INFO") or "INFO").upper(),
    )
