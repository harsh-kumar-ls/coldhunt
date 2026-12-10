"""Fetching public web pages safely, and reading them as text.

Every request goes to a public address only (no localhost, private ranges or
link-local metadata endpoints, also after redirects), with a size cap.
"""

from __future__ import annotations

import asyncio
import html as htmllib
import ipaddress
import json
import logging
import re
import socket
from urllib.parse import urljoin, urlparse

import httpx

logger = logging.getLogger("coldhunt.net")
MAX_BYTES = 3 * 1024 * 1024
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) coldhunt/0.1 (personal job search)"


async def _public(host: str) -> bool:
    if not host:
        return False
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global or ip.is_multicast:
            return False
    return bool(infos)


async def get(url: str, *, accept: str = "*/*", timeout: float = 20.0, hops: int = 5) -> tuple[int, str, str]:
    """(status, content_type, text). Never raises: (0, "", "") on any failure."""
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False,
                                     headers={"User-Agent": USER_AGENT, "Accept": accept}) as client:
            for _ in range(hops + 1):
                parsed = urlparse(url)
                if parsed.scheme not in ("http", "https") or not await _public(parsed.hostname or ""):
                    return 0, "", ""
                body = bytearray()
                async with client.stream("GET", url) as resp:
                    if resp.is_redirect and resp.headers.get("location"):
                        url = urljoin(url, resp.headers["location"])
                        continue
                    async for chunk in resp.aiter_bytes():
                        body += chunk
                        if len(body) > MAX_BYTES:
                            break
                    return resp.status_code, resp.headers.get("content-type", ""), body.decode("utf-8", "replace")
    except (httpx.HTTPError, ValueError, OSError) as e:
        logger.debug(f"GET {url} failed: {e}")
    return 0, "", ""


async def get_json(url: str, timeout: float = 20.0):
    status, _, text = await get(url, accept="application/json", timeout=timeout)
    if status != 200 or not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


_BLOCK = re.compile(r"<(script|style|noscript|svg)[^>]*>.*?</\1>", re.S | re.I)
_BREAK = re.compile(r"<\s*(br|/p|/li|/h[1-6]|/div|/tr|/section)\s*/?>", re.I)
_LI = re.compile(r"<\s*li[^>]*>", re.I)
_TAG = re.compile(r"<[^>]+>")


def html_to_text(raw: str) -> str:
    """Readable text, list items and paragraphs kept on their own lines."""
    if not raw:
        return ""
    text = htmllib.unescape(raw)          # some boards double-escape their HTML
    text = _BLOCK.sub(" ", text)
    text = _LI.sub("\n- ", text)
    text = _BREAK.sub("\n", text)
    text = htmllib.unescape(_TAG.sub(" ", text))
    out, blank = [], False
    for line in text.splitlines():
        line = re.sub(r"[ \t ]+", " ", line).strip()
        if not line:
            if out and not blank:
                out.append("")
            blank = True
            continue
        out.append(line)
        blank = False
    return "\n".join(out).strip()


_ROBOTS: dict[str, object] = {}
ROBOTS_AGENT = "coldhunt"


async def allowed(url: str) -> bool:
    """robots.txt lets coldhunt read this URL. No robots.txt (or an unreadable one) allows;
    401/403 on robots.txt disallows the site, as the standard says."""
    from urllib.robotparser import RobotFileParser
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if origin not in _ROBOTS:
        status, _, text = await get(origin + "/robots.txt", accept="text/plain")
        rp = RobotFileParser()
        if status in (401, 403):
            rp.disallow_all = True
        elif status == 200 and text and "<html" not in text[:500].lower():
            rp.parse(text.splitlines())
        else:
            rp.allow_all = True
        _ROBOTS[origin] = rp
    return _ROBOTS[origin].can_fetch(ROBOTS_AGENT, url)


def domain_of(url: str) -> str:
    """'https://www.Acme.io/careers' → 'acme.io'."""
    try:
        host = urlparse(url if "://" in url else "https://" + url).hostname or ""
    except ValueError:
        return ""
    host = host.lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host
