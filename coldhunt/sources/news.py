"""Funding news from RSS (TechCrunch venture, Inc42, Entrackr, Indian Startup News) and,
when a Serper key is set, Google News searches for recent seed / Series A rounds.

Each headline that announces one company's raise becomes a lead: the company
name, the headline, the article link and the date. Round-ups ("Indian startups
raised $147 Mn this week") name no single company and are dropped.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from coldhunt.net import get

FEEDS = {
    "techcrunch_rss": "https://techcrunch.com/category/venture/feed/",
    "inc42_rss": "https://inc42.com/buzz/feed/",
    "entrackr_rss": "https://entrackr.com/rss",
    "indianstartupnews_rss": "https://indianstartupnews.com/rss",
}

_FUNDING = re.compile(
    r"\b(raises?|raised|secures?|bags?|nets?|lands?|closes?|mops up|picks up|"
    r"snags?|scores?|gets?)\b.*?(\$|₹|rs\.?|inr|usd|mn|million|cr\b|crore|seed|series [a-e]|"
    r"pre-?seed|funding|round)", re.I)
_SPLIT = re.compile(
    r"^(?:exclusive:\s*|funding alert:\s*|breaking:\s*)?(.+?)\s+(?:raises?|raised|secures?|bags?|nets?|"
    r"lands?|closes?|mops up|picks up|snags?|scores?|gets?)\b", re.I)
_ROUNDUP = re.compile(r"\b(startups|this week|weekly|funding galore|roundup|round-up|top \d+)\b", re.I)
_LEADING = re.compile(r"^(?:[A-Z][\w-]*-(?:based|backed)\s+|(?:ai|fintech|edtech|healthtech|saas|"
                      r"d2c|b2b|agritech|spacetech|deeptech|startup)\s+(?:startup|platform|firm|company)\s+)",
                      re.I)


@dataclass
class FundingLead:
    company: str
    headline: str
    url: str
    published: str
    source: str


def company_from_headline(title: str) -> str | None:
    title = re.sub(r"\s+", " ", title or "").strip()
    title = re.sub(r"^\[[^\]]{1,20}\]\s*", "", title)            # "[Update] ..."
    if not _FUNDING.search(title) or _ROUNDUP.search(title):
        return None
    if re.search(r"\bIPO\b|\banchor investors\b|\blisting\b", title, re.I):
        return None          # a listed company, not a startup to pitch
    if re.search(r"\b(fund|fund i+|maiden fund|corpus)\b", title, re.I):
        return None          # a VC raising its own fund, not a startup
    m = _SPLIT.match(title)
    if not m:
        return None
    name = _LEADING.sub("", m.group(1)).strip(" '\"‘’“”:,")
    # "IIT Delhi-incubated Acme" / "Mumbai brothers-founded Acme" / "Ex-Flipkart execs' Acme" → "Acme"
    name = re.sub(r"^.*?\b[\w.]+-(?:incubated|founded|led|owned|backed|based|focused|born)\s+", "", name, flags=re.I)
    # "Acme to" / "Acme set to" (raises, future tense): the company is before it.
    name = re.sub(r"\s+(?:is\s+)?(?:set\s+to|in\s+talks\s+to|plans\s+to|to)$", "", name, flags=re.I)
    # "Founder Name's Acme" → "Acme"
    name = re.split(r"[’']s?\s+", name)[-1]
    # "Bengaluru-based fintech startup Acme" / "Hospitality brand Bloom" → the name
    name = re.sub(r"^.*\b(startup|platform|firm|company|maker|provider|brand|backer|unicorn|"
                  r"app|player|marketplace|chain|label|venture)\s+", "", name, flags=re.I)
    if not name or len(name) > 40 or len(name.split()) > 4:
        return None
    if name.lower() in {"it", "this startup", "the startup", "company"}:
        return None
    return name


def parse_feed(xml_text: str, source: str, lookback_days: int) -> list[FundingLead]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    out = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        when = (item.findtext("pubDate") or "").strip()
        try:
            dt = parsedate_to_datetime(when) if when else None
        except (TypeError, ValueError):
            dt = None
        if dt is not None and dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        if dt is not None and dt < cutoff:
            continue
        name = company_from_headline(title)
        if name and link:
            out.append(FundingLead(company=name, headline=title, url=link,
                                   published=dt.date().isoformat() if dt else "", source=source))
    return out


def leads_from_news(results: list[dict], source: str) -> list[FundingLead]:
    """Serper news results → leads (the search already limits them to recent ones)."""
    out = []
    for r in results:
        name = company_from_headline(r.get("title", ""))
        if name:
            out.append(FundingLead(company=name, headline=r["title"], url=r["link"],
                                   published=r.get("date", ""), source=source))
    return out


async def funding_leads(enabled: dict[str, bool], lookback_days: int) -> list[FundingLead]:
    leads: list[FundingLead] = []
    for key, url in FEEDS.items():
        if not enabled.get(key):
            continue
        status, _, text = await get(url, accept="application/rss+xml, application/xml")
        if status == 200 and text:
            leads.extend(parse_feed(text, key, lookback_days))
    seen, unique = set(), []
    for lead in leads:
        k = lead.company.lower()
        if k not in seen:
            seen.add(k)
            unique.append(lead)
    return unique
