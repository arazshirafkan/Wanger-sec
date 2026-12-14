"""Settings, read from environment variables (or a local .env file)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import FrozenSet, Tuple

from spam import SCRIPT_NAMES
from state import FEATURES
from weekly import resolve_tz


class ConfigError(Exception):
    pass


AD_RULE_NAMES = {"url", "mention", "forward"}
FEATURE_NAMES = set(FEATURES)
COPY_MODES = ("forward", "copy")
TEST_DC2_IP = "149.154.167.40"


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


def _float(name: str, default: float, minimum: float = 0.0, maximum: float = 1e9) -> float:
    raw = _get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ConfigError(f"مقدار {name} باید عدد باشد (الان: {raw!r}).")
    if not minimum <= value <= maximum:
        raise ConfigError(f"مقدار {name} باید بین {minimum:g} و {maximum:g} باشد.")
    return value


def _names(name: str, allowed: set, default: str) -> FrozenSet[str]:
    raw = _get(name, default) or ""
    items = {x.strip().lower() for x in raw.split(",") if x.strip()}
    bad = items - allowed
    if bad:
        raise ConfigError(f"مقدار نامعتبر در {name}: {', '.join(sorted(bad))} (مجاز: {', '.join(sorted(allowed))})")
    return frozenset(items)


def _enabled(name: str, default: bool = False) -> bool:
    raw = _get(name, "true" if default else "false")
    value = raw.lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"مقدار {name} باید true یا false باشد.")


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
    # ---- added in version 2 (all have a default, so older code keeps working)
    cas_api_key: str = ""                  # CAS_API_KEY; without it the CAS check is unavailable
    cas_timeout: int = 6
    max_emoji: int = 15                    # "signals": more than this many emoji in one message
    max_mentions: int = 3                  # ... more than this many @mentions
    max_links: int = 2                     # ... more than this many links
    spaced_run: int = 5                    # ... this many one-letter words in a row
    newbie_minutes: int = 10               # a new member may not post a bare photo/file for this long
    similarity: int = 65                   # percent; a message this similar to a marked spam is removed
    max_samples: int = 200                 # marked spam texts kept per group
    banned_scripts: FrozenSet[str] = frozenset({"cyrillic", "cjk"})
    alphabet_min: int = 3                  # letters of a banned alphabet that make a message "foreign"
    report_threshold: int = 3              # members who must report a message before it is removed
    welcome_ttl: int = 60                  # seconds a welcome message stays
    dedup_hours: int = 24                  # same post is not sent twice to a channel within this time (0 = off)
    copy_mode: str = "forward"             # "forward" or "copy" (copy = no "forwarded from")
    joinreq_poll: int = 120                # seconds between looks at pending join requests (0 = off)
    timezone: str = "Asia/Tehran"          # clock of the weekly timer posts (changeable with /tz)
    # ---- added in version 5
    dedup_file_days: int = 90              # the same picture/file is not posted twice in a channel within this many days
    dedup_similar: int = 85                # percent: two long texts this much alike are the same post (0 = off)
    dedup_scan: int = 1000                 # latest posts of a destination read at the start to know what it holds (0 = off)
    publish_gap: float = 4.0               # seconds between two posts into the same channel
    fill_per_day: int = 100                # posts a day of a new "fill" job (changeable per job)
    # ---- isolated Telegram Test DC support; disabled unless explicitly enabled
    telegram_test_mode: bool = False
    test_dc_id: int = 2
    test_dc_ip: str = TEST_DC2_IP
    test_dc_port: int = 80


def _similar_percent() -> int:
    value = _int("DEDUP_SIMILAR", default=85)
    if value != 0 and not 50 <= value <= 100:
        raise ConfigError("مقدار DEDUP_SIMILAR باید 0 (خاموش) یا بین ۵۰ و ۱۰۰ باشد.")
    return value


def load_config() -> Config:
    load_dotenv()
    api_hash = _get("API_HASH")
    if not api_hash:
        raise ConfigError("متغیر API_HASH تنظیم نشده است.")

    test_mode = _enabled("TELEGRAM_TEST_MODE", default=False)
    if test_mode:
        session = _get("TG_TEST_SESSION")
        if not session:
            raise ConfigError("TELEGRAM_TEST_MODE روشن است اما TG_TEST_SESSION تنظیم نشده است؛ Session آزمایشی مستقل لازم است.")
        test_dc_id = _int("TEST_DC_ID", default=2, minimum=1)
        if test_dc_id != 2:
            raise ConfigError("در حال حاضر فقط TEST_DC_ID=2 پشتیبانی می‌شود.")
        test_dc_ip = _get("TEST_DC_IP", TEST_DC2_IP)
        if test_dc_ip != TEST_DC2_IP:
            raise ConfigError(f"برای Test DC2، مقدار TEST_DC_IP باید {TEST_DC2_IP} باشد.")
        test_dc_port = _int("TEST_DC_PORT", default=80, minimum=1)
        if test_dc_port not in (80, 443):
            raise ConfigError("TEST_DC_PORT باید 80 یا 443 باشد.")
    else:
        session = _get("TG_SESSION")
        if not session:
            raise ConfigError("متغیر TG_SESSION تنظیم نشده است (با make_session.py بساز).")
        test_dc_id, test_dc_ip, test_dc_port = 2, TEST_DC2_IP, 80

    backend = (_get("STATE_BACKEND", "telegram") or "").lower()
    if backend not in ("telegram", "file"):
        raise ConfigError("STATE_BACKEND باید telegram یا file باشد.")
    copy_mode = (_get("COPY_MODE", "forward") or "forward").lower()
    if copy_mode not in COPY_MODES:
        raise ConfigError("COPY_MODE باید forward یا copy باشد.")
    tz_raw = _get("TIMEZONE", "Asia/Tehran") or "Asia/Tehran"
    got = resolve_tz(tz_raw)
    if got is None:
        raise ConfigError(f"مقدار TIMEZONE شناخته نشد: {tz_raw!r} (مثال: Asia/Tehran یا Europe/Rome یا +3:30).")
    tz_name = got[1]
    similarity = _int("SIMILARITY", default=65, minimum=30)
    if similarity > 100:
        raise ConfigError("مقدار SIMILARITY باید بین ۳۰ و ۱۰۰ باشد.")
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
        cas_api_key=_get("CAS_API_KEY", "") or "",
        cas_timeout=_int("CAS_TIMEOUT", default=6, minimum=1),
        max_emoji=_int("MAX_EMOJI", default=15),
        max_mentions=_int("MAX_MENTIONS", default=3),
        max_links=_int("MAX_LINKS", default=2),
        spaced_run=_int("SPACED_RUN", default=5),
        newbie_minutes=_int("NEWBIE_MINUTES", default=10),
        similarity=similarity,
        max_samples=_int("MAX_SAMPLES", default=200, minimum=10),
        banned_scripts=_names("BANNED_SCRIPTS", set(SCRIPT_NAMES), "cyrillic,cjk"),
        alphabet_min=_int("ALPHABET_MIN", default=3, minimum=1),
        report_threshold=_int("REPORT_THRESHOLD", default=3, minimum=2),
        welcome_ttl=_int("WELCOME_TTL", default=60, minimum=5),
        dedup_hours=_int("DEDUP_HOURS", default=24),
        copy_mode=copy_mode,
        joinreq_poll=_int("JOINREQ_POLL", default=120),
        timezone=tz_name,
        dedup_file_days=_int("DEDUP_FILE_DAYS", default=90),
        dedup_similar=_similar_percent(),
        dedup_scan=min(_int("DEDUP_SCAN", default=1000), 3000),
        publish_gap=_float("PUBLISH_GAP", 4.0, 0.0, 60.0),
        fill_per_day=min(_int("FILL_PER_DAY", default=100, minimum=1), 1000),
        telegram_test_mode=test_mode,
        test_dc_id=test_dc_id,
        test_dc_ip=test_dc_ip,
        test_dc_port=test_dc_port,
    )
