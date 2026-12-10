"""Finding a person's work email and grading it honestly.

Order: an address the company publishes for them, or Hunter has on file →
the company's pattern (learned from any address it publishes, or Hunter's
pattern) → common patterns, each checked by a verifier. Every result is
``verified`` / ``risky`` (catch-all domain) / ``invalid`` / ``unknown``.
Only ``verified`` (and ``risky`` if you allow it) is ever emailed.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass

import httpx

logger = logging.getLogger("coldhunt.emailfind")

PATTERNS = ("{first}.{last}", "{first}", "{f}{last}", "{first}{last}", "{f}.{last}",
            "{first}_{last}", "{first}{l}", "{last}.{first}", "{last}")
HUNTER_PATTERN = {
    "{first}.{last}": "{first}.{last}", "{first}": "{first}", "{f}{last}": "{f}{last}",
    "{first}{last}": "{first}{last}", "{f}.{last}": "{f}.{last}", "{first}_{last}": "{first}_{last}",
    "{first}{l}": "{first}{l}", "{last}.{first}": "{last}.{first}", "{last}": "{last}",
    "{first}-{last}": "{first}-{last}", "{last}{f}": "{last}{f}",
}
MAX_VERIFIES_PER_PERSON = 3
FOUND_KNOWN = "known address"            # Hunter (or Apollo) has it on file from public sources
FOUND_PUBLISHED = "published on their site"


@dataclass
class Found:
    email: str
    status: str          # verified / risky / invalid / unknown
    how: str = ""

    def found_not_guessed(self) -> bool:
        return self.how in (FOUND_KNOWN, FOUND_PUBLISHED)


def _ascii(name: str) -> str:
    name = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z]", "", name.lower())


def build(pattern: str, first: str, last: str, domain: str) -> str:
    f, l_ = _ascii(first), _ascii(last)
    if not f or not l_:
        return ""
    local = pattern.format(first=f, last=l_, f=f[0], l=l_[0])
    return f"{local}@{domain}"


def pattern_of(email: str, first: str, last: str) -> str | None:
    """Which pattern a known address follows, if any."""
    local, _, domain = email.lower().partition("@")
    for p in PATTERNS:
        if build(p, first, last, domain).partition("@")[0] == local:
            return p
    return None


async def has_mx(domain: str) -> bool:
    import dns.asyncresolver
    import dns.exception
    try:
        answer = await dns.asyncresolver.resolve(domain, "MX", lifetime=8)
        return any(str(r.exchange).strip(".") for r in answer)
    except (dns.exception.DNSException, OSError):
        return False


async def _get(url: str, **kw) -> dict | None:
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.get(url, **kw)
        return r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


async def verify(email: str, keys) -> str:
    """verified / risky / invalid / unknown, from the first verifier that answers."""
    if keys.reoon:
        d = await _get("https://emailverifier.reoon.com/api/v1/verify",
                       params={"email": email, "key": keys.reoon, "mode": "power"})
        s = (d or {}).get("status", "")
        if s == "safe":
            return "verified"
        if s in ("invalid", "disabled", "disposable", "spamtrap"):
            return "invalid"
        if s == "catch_all":
            return "risky"
    if keys.zerobounce:
        d = await _get("https://api.zerobounce.net/v2/validate",
                       params={"api_key": keys.zerobounce, "email": email})
        s = (d or {}).get("status", "")
        if s == "valid":
            return "verified"
        if s in ("invalid", "spamtrap", "abuse", "do_not_mail"):
            return "invalid"
        if s == "catch-all":
            return "risky"
    if keys.hunter:
        d = await _get("https://api.hunter.io/v2/email-verifier", params={"email": email},
                       headers={"X-API-KEY": keys.hunter})
        data = (d or {}).get("data") or {}
        if data.get("status") == "valid":
            return "verified"
        if data.get("status") in ("invalid", "disposable"):
            return "invalid"
        if data.get("status") == "accept_all":
            return "risky"
    return "unknown"


async def hunter_domain(domain: str, keys, store, monthly_cap: int) -> dict:
    """Hunter's pattern and named people for a domain (one search credit),
    within the monthly allowance. {} without a key or over the cap."""
    if not keys.hunter:
        return {}
    from datetime import datetime, timezone
    month_key = f"hunter_searches:{datetime.now(timezone.utc):%Y-%m}"
    used = int(await store.get_setting(month_key, "0") or 0)
    if used >= monthly_cap:
        return {}
    await store.set_setting(month_key, str(used + 1))
    d = await _get("https://api.hunter.io/v2/domain-search", params={"domain": domain, "limit": 10},
                   headers={"X-API-KEY": keys.hunter})
    data = (d or {}).get("data") or {}
    people = [{"first_name": e.get("first_name") or "", "last_name": e.get("last_name") or "",
               "title": e.get("position") or "", "email": (e.get("value") or "").lower(), "source": "hunter"}
              for e in data.get("emails") or [] if e.get("first_name") and e.get("last_name")]
    pattern = HUNTER_PATTERN.get(data.get("pattern") or "")
    return {"pattern": pattern, "people": people}


async def find(first: str, last: str, domain: str, keys, *, known: str = "", pattern: str | None = None,
               published: list[str] = ()) -> Found:
    if not (first and last and domain) or not await has_mx(domain):
        return Found("", "invalid", "no mail server")
    if known and known.endswith("@" + domain):
        return Found(known, await verify(known, keys), FOUND_KNOWN)
    learned = pattern
    for addr in published:
        p = pattern_of(addr, first, last)
        if p:
            return Found(addr, await verify(addr, keys), FOUND_PUBLISHED)
    for addr in published:
        local = addr.partition("@")[0]
        if "." in local or "_" in local:       # a colleague's address tells us the pattern
            learned = learned or ("{first}.{last}" if "." in local else "{first}_{last}")
    candidates = ([learned] if learned else []) + [p for p in PATTERNS if p != learned]
    tries = 0
    for p in candidates:
        email = build(p, first, last, domain)
        if not email:
            break
        tries += 1
        status = await verify(email, keys)
        if status == "verified":
            return Found(email, "verified", f"pattern {p}")
        if status == "risky":
            # Catch-all: every guess "exists"; only the known pattern is worth a risk.
            return Found(build(learned or PATTERNS[0], first, last, domain), "risky", "catch-all domain")
        if status == "unknown" or tries >= MAX_VERIFIES_PER_PERSON:
            break
    return Found(build(learned or PATTERNS[0], first, last, domain), "unknown", "could not verify")
