"""Product roles listed on a company's own careers page, for the many startups
(most Indian ones) that don't use Greenhouse, Lever, Ashby or Workable.

The page is read as plain HTML: a link or heading that reads like a product
role ("Associate Product Manager", "Product Intern") is a posting, and a link
is followed once for its full description. Pages that only render with
JavaScript yield nothing, which is fine: nothing is guessed. robots.txt is
respected for every page read.
"""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

from coldhunt.net import allowed, domain_of, get, html_to_text
from coldhunt.sources.boards import Posting, classify

# Hosted careers sites a company page may link to; read like the company's own page.
HOSTED = ("keka.com", "zohorecruit.com", "zohorecruit.in", "freshteam.com", "darwinbox.in",
          "darwinbox.com", "recruitee.com", "breezy.hr", "teamtailor.com", "smartrecruiters.com",
          "turbohire.co", "superset.com", "hirist.tech", "kula.ai", "springworks.in")
# A careers link: a path segment that IS careers/jobs/..., not one that merely contains it
# ("/hiring-software", "/discover/genres/career" are product and content pages), at most one level deep.
CAREERS_LINK = re.compile(
    r"""href=["']((?:https?://[^/"']+)?(?:/[^/"'?#]+)?/(?:careers?|jobs|join-us|joinus|join-the-team|"""
    r"""work-with-us|we-are-hiring|openings|open-positions|open-roles)/?(?:[?#][^"']*)?)["']""", re.I)
_ANCHOR = re.compile(r"<a\b[^>]*?href=[\"']([^\"'#][^\"']*)[\"'][^>]*>(.*?)</a>", re.S | re.I)
_HEADING = re.compile(r"<h[1-5]\b[^>]*>(.*?)</h[1-5]>", re.S | re.I)
_ROLE = re.compile(r"\bproduct\b.*\b(manager|management|intern(ship)?|analyst|associate|owner|specialist|"
                   r"fellow|apm)\b|\b(apm|associate product)\b", re.I)
_NOT_ROLE = re.compile(r"\b(view all|see all|apply now|learn more|read more|our products?|pricing|"
                       r"jobs in|jobs at|open roles|salary|salaries|interview questions|job description template)\b", re.I)
_PLACE = re.compile(r"\b(remote|work from home|wfh|hybrid|on-?site|india|bengaluru|bangalore|gurugram|gurgaon|"
                    r"delhi|new delhi|ncr|noida|mumbai|hyderabad|pune|chennai|kolkata|ahmedabad|jaipur)\b", re.I)
MAX_POSTINGS = 4


def hosted(domain: str) -> bool:
    return any(domain == h or domain.endswith("." + h) for h in HOSTED)


def same_site(url: str, domain: str) -> bool:
    d = domain_of(url)
    return d == domain or d.endswith("." + domain) or hosted(d)


def _line(raw: str) -> str:
    return re.sub(r"\s+", " ", html_to_text(raw)).strip()


def looks_like_role(text: str) -> bool:
    return 8 <= len(text) <= 120 and bool(_ROLE.search(text)) and not _NOT_ROLE.search(text)


def role_title(text: str) -> str:
    """'Associate Product Manager Bengaluru · Full-time' → 'Associate Product Manager'."""
    m = _PLACE.search(text)
    head = text[: m.start()] if m and m.start() > 8 else text
    head = re.split(r"\s+[|·•–—]\s+", head)[0]
    return head.strip(" ,|·•-–—:")[:100]


def place_of(*texts: str) -> str:
    found: list[str] = []
    for t in texts:
        for m in _PLACE.finditer(t or ""):
            w = m.group(0).strip()
            if w.lower() not in (f.lower() for f in found):
                found.append(w)
    return ", ".join(found[:4])


def listings(html: str, page_url: str, domain: str) -> list[tuple[str, str, str]]:
    """(title, url, anchor text) for role-like links, else role-like headings (url = the page)."""
    out: dict[str, tuple[str, str, str]] = {}
    for href, inner in _ANCHOR.findall(html or ""):
        text = _line(inner)
        if not looks_like_role(text):
            continue
        url = urljoin(page_url, href.strip())
        if urlparse(url).scheme in ("http", "https") and same_site(url, domain) and url not in out:
            out[url] = (role_title(text), url, text)
    if not out:
        for inner in _HEADING.findall(html or ""):
            text = _line(inner)
            if looks_like_role(text):
                title = role_title(text)
                key = f"{page_url}#{re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')}"
                out.setdefault(key, (title, key, text))
    return list(out.values())[:MAX_POSTINGS]


def section_after(page_text: str, title: str, lines: int = 60) -> str:
    rows = page_text.splitlines()
    for i, row in enumerate(rows):
        if title.lower() in row.lower():
            return "\n".join(rows[i:i + lines])
    return ""


async def find_page(domain: str, home_html: str) -> str:
    """The careers page a company's home page links to (or /careers, /jobs), '' if none answers."""
    base = f"https://{domain}/"
    tried: list[str] = []
    fallback = ""
    links = [m.group(1) for m in CAREERS_LINK.finditer(home_html or "")]
    hosts = [m.group(1) for m in re.finditer(r"""href=["'](https?://[^"']+)["']""", home_html or "")
             if hosted(domain_of(m.group(1)))]
    for href in list(dict.fromkeys(links + hosts)) + ["/careers", "/jobs"]:
        url = urljoin(base, href.strip())
        if url in tried or not same_site(url, domain) or url.rstrip("/") == base.rstrip("/"):
            continue
        tried.append(url)
        if len(tried) > 4:
            break
        if not await allowed(url):
            continue
        status, ctype, page = await get(url, accept="text/html")
        if status == 200 and page and "html" in (ctype or "text/html"):
            if _ROLE.search(html_to_text(page)):
                return url
            fallback = fallback or url
    return fallback


async def read_page(url: str, company: str) -> list[Posting]:
    """Product postings on one careers page, each with the fullest description it can read."""
    if not await allowed(url):
        return []
    status, _, html = await get(url, accept="text/html")
    if status != 200 or not html:
        return []
    domain = domain_of(url)
    page_text = html_to_text(html)
    out: list[Posting] = []
    for title, link, anchor in listings(html, url, domain):
        desc = ""
        if "#" not in link and link.rstrip("/") != url.rstrip("/") and await allowed(link):
            s, _, job = await get(link, accept="text/html")
            if s == 200 and job:
                desc = html_to_text(job)[:15000]
        desc = desc or section_after(page_text, title)
        location = place_of(anchor, desc[:500])
        remote, emp = classify(title, location, desc)
        out.append(Posting(company=company or domain, title=title, url=link, location=location,
                           description=desc, remote=remote, employment=emp, ats="page", token=url))
    return out
