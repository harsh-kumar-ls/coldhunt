"""People a company's own site names, with their titles: from schema.org
data, from team-card style lines ("Priya Sharma, Co-founder & CEO"), and
from sentences ("founded by Priya Sharma and Arjun Rao")."""

from __future__ import annotations

import json
import re
from urllib.parse import urljoin, urlparse

from coldhunt.net import html_to_text

TITLE_WORDS = re.compile(
    r"\b(founder|co-?founder|ceo|cto|cpo|coo|chief|head|director|vp|vice president|lead|manager|"
    r"product|recruit\w*|talent|hr|human resources|people|engineering|partner)\b", re.I)
NAME = r"([A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?)\s+(?:[A-Z]\.\s+)?([A-Z][a-z]+(?:[-'][A-Z]?[a-z]+)?)"
_NAME_RE = re.compile(rf"^{NAME}$")
_PAIR = re.compile(rf"^{NAME}\s*(?:,|\||–|—|-|:)\s*(.{{3,80}})$")
_FOUNDED = re.compile(rf"(?:founded|started|built)\s+by\s+{NAME}(?:\s+and\s+{NAME})?", re.I)
_NOT_NAMES = {"About", "Our", "The", "Contact", "Join", "Meet", "Read", "Learn", "Privacy", "Terms",
              "Product", "Careers", "Team", "Home", "Blog", "Press", "Sign", "Get", "Book", "Free"}
_PAGE_HINTS = ("team", "about", "people", "leadership", "founders", "company", "who-we-are", "story")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


_DEPARTMENT = re.compile(r"\b(office|relations|success|operations|team|department|affairs|partnerships|"
                         r"growth|marketing|sales|support|finance|legal|policy|strategy|design|research)\b", re.I)
_NAME_TITLE = re.compile(rf"^{NAME}\s+(.{{3,70}})$")


def _person(first: str, last: str, title: str, source: str) -> dict | None:
    if first in _NOT_NAMES or last in _NOT_NAMES:
        return None
    if TITLE_WORDS.search(f"{first} {last}") or _DEPARTMENT.search(f"{first} {last}"):
        return None          # "Founder's Office", "People Success": a heading, not a person
    return {"first_name": first, "last_name": last, "title": title.strip(" ,.|-–—")[:80], "source": source}


def from_schema(html: str) -> list[dict]:
    out = []
    for block in re.findall(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", html, re.S | re.I):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue
        stack = [data]
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(node)
            elif isinstance(node, dict):
                types = node.get("@type")
                types = types if isinstance(types, list) else [types]
                if "Person" in types and isinstance(node.get("name"), str):
                    parts = node["name"].split()
                    if len(parts) >= 2:
                        p = _person(parts[0], parts[-1], str(node.get("jobTitle") or ""), "schema")
                        if p:
                            out.append(p)
                stack.extend(v for v in node.values() if isinstance(v, (dict, list)))
    return out


def from_text(html: str) -> list[dict]:
    lines = [ln.strip() for ln in html_to_text(html).splitlines() if ln.strip()]
    out = []
    for i, line in enumerate(lines):
        m = _PAIR.match(line)
        if m and TITLE_WORDS.search(m.group(3)):
            p = _person(m.group(1), m.group(2), m.group(3), "site")
            if p:
                out.append(p)
            continue
        m = _NAME_RE.match(line)
        if m and i + 1 < len(lines) and len(lines[i + 1]) <= 60 and TITLE_WORDS.search(lines[i + 1]):
            p = _person(m.group(1), m.group(2), lines[i + 1], "site")
            if p:
                out.append(p)
                continue
        m = _NAME_TITLE.match(line)
        if m and TITLE_WORDS.search(m.group(3)):
            p = _person(m.group(1), m.group(2), m.group(3), "site")
            if p:
                out.append(p)
    for m in _FOUNDED.finditer(" ".join(lines)):
        for first, last in ((m.group(1), m.group(2)), (m.group(3), m.group(4))):
            if first and last:
                p = _person(first, last, "Founder", "site")
                if p:
                    out.append(p)
    return out


def find_people(pages: list[str]) -> list[dict]:
    seen: dict[str, dict] = {}
    for html in pages:
        for p in from_schema(html) + from_text(html):
            key = f"{p['first_name']} {p['last_name']}".lower()
            if key not in seen or (not seen[key]["title"] and p["title"]):
                seen[key] = p
    return list(seen.values())


def team_links(html: str, base: str, limit: int = 4) -> list[str]:
    host = urlparse(base).hostname
    links = []
    for href in re.findall(r'href=["\']([^"\'#]+)["\']', html, re.I):
        url = urljoin(base, href)
        if urlparse(url).hostname != host:
            continue
        path = urlparse(url).path.lower()
        if any(h in path for h in _PAGE_HINTS) and url not in links and not path.endswith((".pdf", ".png", ".jpg")):
            links.append(url)
    return links[:limit]


def emails_on(html: str, domain: str) -> list[str]:
    found = {e.lower() for e in _EMAIL.findall(html.replace("[at]", "@").replace("(at)", "@"))}
    return sorted(e for e in found if e.endswith("@" + domain))
