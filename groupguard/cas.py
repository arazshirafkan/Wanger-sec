"""Lookup in the CAS ("Combot Anti-Spam") list of known spammers.

Only the standard library is used. The reply is read very carefully: the
answer is "banned" ONLY when the reply clearly says so. Anything unclear means
"could not tell", and the bot then lets the person in (a wrong "banned" would
remove an innocent user).

The page https://cas.chat/api says: GET https://api.cas.chat/check?user_id=ID
with an API key (header "Authorization: Bearer KEY"), and the reply has `ok`,
`result`, `description`, `error_code`. It does not describe `result`, so the
common shapes are handled and the owner can test with `/castest ID`.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional, Tuple

API_URL = "https://api.cas.chat/check"


class CasAuthError(Exception):
    """The API key was refused (HTTP 401)."""


def parse_reply(payload: Any) -> Optional[bool]:
    """True = listed as a spammer, False = not listed, None = cannot tell."""
    if not isinstance(payload, dict):
        return None
    ok = payload.get("ok")
    if ok is True:
        result = payload.get("result")
        if isinstance(result, dict):
            for key in ("banned", "is_banned"):
                if result.get(key) is True:
                    return True
                if result.get(key) is False:
                    return False
            offenses = result.get("offenses")
            if isinstance(offenses, (int, float)) and not isinstance(offenses, bool):
                return offenses > 0
        return None
    if ok is False:
        text = str(payload.get("description") or "").lower()
        if "not found" in text or payload.get("error_code") == 404:
            return False          # the classic answer for "not in the list"
    return None


def check(user_id: int, api_key: str, timeout: float = 6.0) -> Tuple[Optional[bool], str]:
    """Blocking request (run it in a thread). Returns (verdict, short text for
    the logs / the /castest command). Raises CasAuthError if the key is bad."""
    url = API_URL + "?" + urllib.parse.urlencode({"user_id": int(user_id)})
    req = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {api_key}", "User-Agent": "groupguard/2"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(65536)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise CasAuthError("HTTP 401") from None
        try:
            body = e.read(65536)
        except Exception:
            body = b""
        if not body:
            return None, f"HTTP {e.code}"
    except Exception as e:
        return None, type(e).__name__
    text = body.decode("utf-8", "replace")
    try:
        payload = json.loads(text)
    except ValueError:
        return None, "not JSON: " + text[:120]
    return parse_reply(payload), text[:300]
