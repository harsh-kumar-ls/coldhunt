"""From a company name to its website, and from a website to its job board."""

from __future__ import annotations

import re
from urllib.parse import urljoin

from coldhunt.net import domain_of, get
from coldhunt.sources import careers
from coldhunt.sources.boards import board_from_posting_url, board_on_page
from coldhunt.sources.serper import SerperBudget, search

NOT_A_COMPANY = (
    "linkedin.com", "crunchbase.com", "tracxn.com", "pitchbook.com", "techcrunch.com", "inc42.com",
    "entrackr.com", "yourstory.com", "indiatimes.com", "moneycontrol.com", "livemint.com",
    "business-standard.com", "thehindubusinessline.com", "vccircle.com", "medium.com", "wikipedia.org",
    "glassdoor.com", "glassdoor.co.in", "indeed.com", "naukri.com", "wellfound.com", "angel.co",
    "ycombinator.com", "workatastartup.com", "greenhouse.io", "lever.co", "ashbyhq.com", "workable.com",
    "instagram.com", "facebook.com", "x.com", "twitter.com", "youtube.com", "github.com",
    "apps.apple.com", "play.google.com", "zaubacorp.com", "instahyre.com", "cutshort.io",
    "internshala.com", "foundit.in", "bloomberg.com", "reuters.com",
    # job aggregators and listing sites: they name many companies, not themselves
    "google.com", "notion.site", "notion.so", "substack.com", "docs.google.com", "sites.google.com",
    "weekday.works", "oneroadmap.io", "getinstartups.com", "hirist.tech", "iimjobs.com", "naukri.com",
    "shine.com", "timesjobs.com", "apna.co", "unstop.com", "simplyhired.com", "ziprecruiter.com",
    "builtin.com", "remoteok.com", "weworkremotely.com", "remotive.com", "jobgether.com", "himalayas.app",
    "otta.com", "welcometothejungle.com", "startup.jobs", "workingnomads.com", "jooble.org", "talent.com",
    "jobsora.com", "careerjet.co.in", "careerjet.com", "adzuna.in", "jora.com", "freshersworld.com",
    "monster.com", "foundit.com", "hiringcafe.com", "glassdoor.co.uk",
)


def blocked(domain: str) -> bool:
    return not domain or any(domain == d or domain.endswith("." + d) for d in NOT_A_COMPANY)


def _stem(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def plausible(domain: str, company: str) -> bool:
    label, stem = _stem(domain.split(".")[0]), _stem(company)
    return bool(label and stem) and (stem in label or label in stem or stem[:5] == label[:5])


def domain_from_text(text: str, company: str) -> str:
    for m in re.finditer(r"(?:https?://)?(?:www\.)?([a-z0-9-]+\.[a-z.]{2,12})(?=[/\s)]|$)", text or "", re.I):
        d = domain_of(m.group(0))
        if not blocked(d) and plausible(d, company):
            return d
    return ""


async def resolve_domain(company: str, api_key: str, budget: SerperBudget, *, hint: str = "") -> str:
    d = domain_from_text(hint, company)
    if d:
        return d
    for r in await search(f'"{company}" official website', api_key, budget, num=8):
        d = domain_of(r["link"])
        if not blocked(d) and plausible(d, company):
            return d
    return ""


_CAREERS = re.compile(r"""href=["']([^"']*(?:career|jobs|join-us|joinus|work-with-us|hiring)[^"']*)["']""", re.I)


async def find_jobs(domain: str, careers_pages: bool = True) -> tuple[str, str] | None:
    """(ats, token) for the job board the company's site links to, else ("page", careers URL)
    when careers_pages is on and the site has a careers page. None: nothing to read."""
    status, _, html = await get(f"https://{domain}/", accept="text/html")
    if status != 200 or not html:
        return None
    hit = await _board_from_site(domain, html)
    if hit or not careers_pages:
        return hit
    url = await careers.find_page(domain, html)
    if url:
        status, _, page = await get(url, accept="text/html")
        return board_on_page(page) or ("page", url)
    return None


async def find_board(domain: str) -> tuple[str, str] | None:
    """(ats, token) from links on the company's own site, never a guessed token."""
    return await find_jobs(domain, careers_pages=False)


async def _board_from_site(domain: str, html: str) -> tuple[str, str] | None:
    hit = board_on_page(html)
    if hit:
        return hit
    tried = 0
    for href in list(dict.fromkeys(m.group(1) for m in _CAREERS.finditer(html))) + ["/careers", "/jobs"]:
        if tried >= 3:
            break
        url = urljoin(f"https://{domain}/", href)
        if domain_of(url) not in (domain,) and not domain_of(url).endswith("." + domain):
            hit = board_from_posting_url(url) or board_on_page(url)
            if hit:
                return hit
            continue
        tried += 1
        status, _, page = await get(url, accept="text/html")
        if status == 200 and page:
            hit = board_on_page(page)
            if hit:
                return hit
    return None
