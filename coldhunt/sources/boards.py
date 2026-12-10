"""Job postings with full description text, from the public JSON feeds of
Greenhouse, Lever, Ashby and Workable, and spotting which of those a
company's own site links to."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote, urlparse

from coldhunt.net import get_json, html_to_text


@dataclass
class Posting:
    company: str
    title: str
    url: str
    location: str = ""
    posted: str = ""
    description: str = ""
    remote: bool = False
    employment: str = "unknown"      # intern | fulltime | unknown
    ats: str = ""
    token: str = ""


_POSTING = (
    ("greenhouse", re.compile(r"^(?:boards|job-boards)\.greenhouse\.io$"), re.compile(r"^/([^/]+)/jobs/(\d+)")),
    ("lever", re.compile(r"^jobs\.lever\.co$"), re.compile(r"^/([^/]+)/([0-9a-f-]{36})")),
    ("ashby", re.compile(r"^jobs\.ashbyhq\.com$"), re.compile(r"^/([^/]+)/([0-9a-f-]{36})")),
    ("workable", re.compile(r"^apply\.workable\.com$"), re.compile(r"^/([^/]+)/j/([A-Z0-9]+)")),
)
# A board linked or embedded on a company's own page.
_BOARD_LINK = (
    ("greenhouse", re.compile(r"(?:boards|job-boards)\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=)?([A-Za-z0-9_-]+)")),
    ("lever", re.compile(r"jobs\.lever\.co/([A-Za-z0-9_.-]+)")),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)")),
    ("workable", re.compile(r"apply\.workable\.com/([A-Za-z0-9_-]+)")),
)
_SKIP_TOKENS = {"embed", "api", "v1", "j", "jobs", "js", "static", "assets"}


def board_from_posting_url(url: str) -> tuple[str, str] | None:
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    for ats, host_re, path_re in _POSTING:
        if host_re.match(host):
            m = path_re.match(parsed.path or "")
            if m and m.group(1).lower() not in _SKIP_TOKENS:
                return ats, m.group(1)
    return None


def board_on_page(html: str) -> tuple[str, str] | None:
    """The first job board a page links to or embeds."""
    for ats, rx in _BOARD_LINK:
        for m in rx.finditer(html or ""):
            token = m.group(1).strip(".")
            if token.lower() not in _SKIP_TOKENS:
                return ats, token
    return None


_INTERN = re.compile(r"\bintern(ship)?\b|\btrainee\b|\bapprentice", re.I)
_NOT_REMOTE = re.compile(r"\b(hybrid|on-?site|in-?office|work from (the )?office)\b", re.I)
_REMOTE = re.compile(r"\b(remote|work from home|wfh|anywhere|distributed)\b", re.I)


def classify(title: str, location: str, description: str, *, remote_flag=None,
             employment_hint: str = "") -> tuple[bool, str]:
    """(fully_remote, employment). Hybrid or on-site anywhere in the title or
    location means not fully remote, even next to the word "remote"."""
    where = f"{title} {location}"
    if _NOT_REMOTE.search(where):
        remote = False
    elif remote_flag is True:
        remote = True
    else:
        remote = bool(_REMOTE.search(where)) or bool(re.search(
            r"\b(fully remote|100% remote|remote[- ]first|this role is remote)\b", description, re.I))
    hint = (employment_hint or "").lower()
    if _INTERN.search(title) or "intern" in hint:
        emp = "intern"
    elif "full" in hint or "permanent" in hint or re.search(r"\bfull[- ]time\b", description, re.I):
        emp = "fulltime"
    else:
        emp = "unknown"
    return remote, emp


def _s(v) -> str:
    return re.sub(r"\s+", " ", v).strip() if isinstance(v, str) else ""


def _day(v) -> str:
    if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
        try:
            return datetime.fromtimestamp(v / 1000, tz=timezone.utc).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return ""
    s = _s(v)
    return s[:10] if re.match(r"\d{4}-\d{2}-\d{2}", s) else ""


async def read_board(ats: str, token: str, company: str = "") -> list[Posting]:
    if ats == "page":
        from coldhunt.sources.careers import read_page
        return await read_page(token, company)
    t = quote(token, safe="")
    out: list[Posting] = []

    def add(title, url, location, posted, desc, remote_flag=None, hint="", workplace=""):
        if not _s(title) or not _s(url):
            return
        remote, emp = classify(title, f"{location} {workplace}", desc, remote_flag=remote_flag,
                               employment_hint=hint)
        if workplace.lower() in ("hybrid", "onsite", "on-site"):
            remote = False
        out.append(Posting(company=company or token, title=_s(title), url=_s(url), location=_s(location),
                           posted=posted, description=desc, remote=remote, employment=emp, ats=ats, token=token))

    if ats == "greenhouse":
        data = await get_json(f"https://boards-api.greenhouse.io/v1/boards/{t}/jobs?content=true")
        meta = await get_json(f"https://boards-api.greenhouse.io/v1/boards/{t}")
        company = (_s(meta.get("name")) if isinstance(meta, dict) else "") or company
        for j in (data or {}).get("jobs", []) if isinstance(data, dict) else []:
            if isinstance(j, dict):
                loc = (j.get("location") or {}).get("name", "") if isinstance(j.get("location"), dict) else ""
                add(j.get("title"), j.get("absolute_url"), loc,
                    _day(j.get("first_published")) or _day(j.get("updated_at")), html_to_text(j.get("content") or ""))
    elif ats == "lever":
        data = await get_json(f"https://api.lever.co/v0/postings/{t}?mode=json")
        for j in data if isinstance(data, list) else []:
            if not isinstance(j, dict):
                continue
            cats = j.get("categories") if isinstance(j.get("categories"), dict) else {}
            parts = [j.get("descriptionPlain") or html_to_text(j.get("description") or "")]
            parts += [_s(b.get("text")) + "\n" + html_to_text(b.get("content") or "")
                      for b in j.get("lists") or [] if isinstance(b, dict)]
            parts.append(j.get("additionalPlain") or "")
            wt = _s(j.get("workplaceType")).lower()
            add(j.get("text"), j.get("hostedUrl"), _s(cats.get("location")), _day(j.get("createdAt")),
                "\n\n".join(p for p in parts if p).strip(), remote_flag=True if wt == "remote" else None,
                hint=_s(cats.get("commitment")), workplace=wt)
    elif ats == "ashby":
        data = await get_json(f"https://api.ashbyhq.com/posting-api/job-board/{t}")
        for j in (data or {}).get("jobs", []) if isinstance(data, dict) else []:
            if isinstance(j, dict) and j.get("isListed") is not False:
                add(j.get("title"), j.get("jobUrl"), _s(j.get("location")), _day(j.get("publishedAt")),
                    j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml") or ""),
                    remote_flag=True if j.get("isRemote") else None, hint=_s(j.get("employmentType")),
                    workplace=_s(j.get("workplaceType")))
    elif ats == "workable":
        data = await get_json(f"https://apply.workable.com/api/v1/widget/accounts/{t}?details=true")
        if isinstance(data, dict):
            company = _s(data.get("name")) or company
        for j in (data or {}).get("jobs", []) if isinstance(data, dict) else []:
            if isinstance(j, dict):
                loc = ", ".join(p for p in (_s(j.get(k)) for k in ("city", "state", "country")) if p)
                add(j.get("title"), j.get("url") or j.get("shortlink"), loc,
                    _day(j.get("published_on")) or _day(j.get("created_at")), html_to_text(j.get("description") or ""),
                    remote_flag=True if j.get("telecommuting") else None, hint=_s(j.get("employment_type")))
    return out
