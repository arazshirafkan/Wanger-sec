"""Content filters for forwarded posts: whitelist words, skip words, minimum length, link-only posts, posts the
source itself forwarded, advertisements and the language of the text. Plain text logic, no Telethon in here.

`check` looks at one level of settings (the global one, the one of a source channel or the one of a destination
channel); the bot asks it for every level and a post must pass all of them."""
from __future__ import annotations

import re
from typing import Iterable, List, Mapping, Optional, Tuple

import btnmatch
import dupes
from rules import MENTION_RE, URL_RE
from spam import count_emoji, longest_spaced_run
from textnorm import deobfuscate

AD_LEVELS = ("off", "on", "strict")
LANGS = ("any", "fa", "en")
MIN_LETTERS_FOR_LANG = 8           # a text with fewer letters is never judged by its language
LANG_SHARE = 0.5                   # share of the letters that must belong to the wanted language

# reason code -> what it means (for /why and /check)
REASONS = {
    "only": "هیچ‌کدام از کلمه‌های «فقط‌با‌این‌کلمه‌ها» در پست نبود",
    "skip": "کلمهٔ ممنوعه داشت",
    "short": "متنش از حدِ کمینه کوتاه‌تر بود",
    "linkonly": "فقط یک لینک بود و هیچ حرفی نداشت",
    "fwd": "پستی بود که خودِ آن کانال از جای دیگر فوروارد کرده بود",
    "ad": "شبیه تبلیغ بود",
    "lang": "زبانِ متنش با زبانِ انتخاب‌شده نمی‌خواند",
}

_INVITE_RE = re.compile(r"(?:t|telegram)\.(?:me|dog)/(?:\+|joinchat/)", re.IGNORECASE)
# call-to-action / sales words (compared as whole words, see btnmatch.matches)
_PROMO = (
    "تبلیغات", "تبلیغ", "تبادل", "عضو شو", "عضو شوید", "عضویت", "جوین شو", "جوین بشید", "کانال ما",
    "پیج ما", "ثبت نام", "کد تخفیف", "تخفیف ویژه", "فروش ویژه", "سفارش", "رایگان", "درآمد", "بدون سرمایه",
    "join", "subscribe", "promo", "discount", "giveaway", "earn money", "free",
)
_STRIP_FOR_LANG = re.compile(r"https?://\S+|www\.\S+|(?:t|telegram)\.me/\S*|@\w+|#\w+", re.IGNORECASE)


def _plain(text: str) -> str:
    return text or ""


def _links_removed(text: str) -> str:
    return URL_RE.sub(" ", deobfuscate(text))


def is_link_only(text: str) -> bool:
    """A text that holds a link and (almost) nothing else: fewer than two words once the links are gone."""
    t = _plain(text)
    if not t.strip() or not URL_RE.search(deobfuscate(t)):
        return False
    rest = _links_removed(t)
    return len(btnmatch.words(rest)) < 2


def _script_counts(text: str) -> Tuple[int, int, int]:
    """(Persian/Arabic letters, Latin letters, other letters) of a text without its links and @names."""
    fa = en = other = 0
    for ch in _STRIP_FOR_LANG.sub(" ", text or ""):
        if not ch.isalpha():
            continue
        cp = ord(ch)
        if 0x600 <= cp <= 0x6FF or 0x750 <= cp <= 0x77F or 0xFB50 <= cp <= 0xFDFF or 0xFE70 <= cp <= 0xFEFF:
            fa += 1
        elif cp < 0x250:
            en += 1
        else:
            other += 1
    return fa, en, other


def wrong_language(text: str, lang: str) -> bool:
    """True if `text` is clearly not in the wanted language ("fa" / "en"). Short texts are never judged."""
    if lang not in ("fa", "en"):
        return False
    fa, en, other = _script_counts(text)
    total = fa + en + other
    if total < MIN_LETTERS_FOR_LANG:
        return False
    mine = fa if lang == "fa" else en
    return mine / total < LANG_SHARE


def ad_score(text: str) -> int:
    """How much the text looks like an advertisement (0 = not at all). Conservative: one link or one @name on
    its own scores nothing; an invitation link, many @names, sales words and a heap of emoji do."""
    t = _plain(text)
    if not t.strip():
        return 0
    plain = deobfuscate(t)
    score = 0
    if _INVITE_RE.search(t) or _INVITE_RE.search(plain):
        score += 2
    mentions = {m.lower() for m in MENTION_RE.findall(plain)}
    if len(mentions) >= 3:
        score += 2
    elif len(mentions) == 2:
        score += 1
    hits = sum(1 for phrase in _PROMO if btnmatch.matches(t, phrase))
    score += min(hits, 3)
    if count_emoji(t) >= 12:
        score += 1
    if longest_spaced_run(t) >= 5:
        score += 1
    return score


def looks_like_ad(text: str, level: str) -> bool:
    need = {"on": 3, "strict": 2}.get(level)
    return need is not None and ad_score(text) >= need


def check(text: str, opts: Mapping, *, has_media: bool = False, forwarded: bool = False,
          extra_texts: Iterable[str] = ()) -> Optional[Tuple[str, str]]:
    """The first filter of `opts` that stops this post: (code, detail) - or None if it may pass.

    `text` is the words of the post (all captions joined); `extra_texts` are other places words may hide in
    (the addresses behind linked words). `opts` keys (all optional): only, skip (lists of phrases), minlen
    (int), linkonly, nofwd (bool), ad ("off"|"on"|"strict"), lang ("any"|"fa"|"en")."""
    if not opts:
        return None
    text = text or ""
    both = [text, *extra_texts]
    if opts.get("nofwd") and forwarded:
        return "fwd", ""
    only: List[str] = list(opts.get("only") or [])
    if only and not any(btnmatch.matches(" ".join(t for t in both if t), p) for p in only):
        return "only", "، ".join(only[:3])
    skip: List[str] = list(opts.get("skip") or [])
    if skip:
        hit = dupes.skip_hit(both, skip)
        if hit:
            return "skip", hit
    minlen = int(opts.get("minlen") or 0)
    if minlen and not has_media and len(text.strip()) < minlen:
        return "short", str(len(text.strip()))
    if opts.get("linkonly") and not has_media and is_link_only(text):
        return "linkonly", ""
    ad = opts.get("ad")
    if ad in ("on", "strict") and looks_like_ad(text, ad):
        return "ad", str(ad_score(text))
    lang = opts.get("lang")
    if lang in ("fa", "en") and wrong_language(text, lang):
        return "lang", lang
    return None


def describe(code: str, detail: str = "") -> str:
    base = REASONS.get(code, code)
    if code in ("skip", "only") and detail:
        return f"{base} («{detail}»)"
    return base
