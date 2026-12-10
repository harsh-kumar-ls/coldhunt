"""Agent 2: Contacts. For each JD_QUALIFIED company, find one or two people
who decide (priority 1: founder or hiring manager; priority 2: HR or
recruiter) and a verified email for each.

People come from the company's own team and about pages, Hunter's list for
the domain, and Apollo when enabled. Only a verified address becomes a
contact (catch-all "risky" ones only with ``contacts.send_to_risky``). The
priority-2 contact starts locked; the follow-up agent unlocks it if
priority 1 never answers. One company gets one outreach: its best role.
"""

from __future__ import annotations

import re

from coldhunt import emailfind, people
from coldhunt.db import CLOSED, CONTACTS_FOUND, JD_QUALIFIED, NO_CONTACTS
from coldhunt.net import get
from coldhunt.sources import resolve
from coldhunt.sources.serper import SerperBudget

TEAM_PATHS = ("/about", "/about-us", "/team", "/our-team", "/company")


# Near a decision-maker but not one: "Founder's Associate", "Founder's Office", "EA to the CEO".
_NOT_DECIDER = re.compile(r"founder['’]?s\b|\b(assistant|intern|trainee|ea to|executive assistant)\b", re.I)


def priority_of(title: str, cfg) -> tuple[int, int] | None:
    t = (title or "").lower()
    for prio, words in ((1, cfg.contacts.priority1_titles), (2, cfg.contacts.priority2_titles)):
        if prio == 1 and _NOT_DECIDER.search(t):
            continue
        for rank, w in enumerate(words):
            if re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", t):
                return prio, rank
    return None


async def site_people(domain: str) -> tuple[list[dict], list[str]]:
    base = f"https://{domain}/"
    status, _, home = await get(base, accept="text/html")
    if status != 200 or not home:
        return [], []
    pages = [home]
    urls = people.team_links(home, base)
    urls += [f"https://{domain}{p}" for p in TEAM_PATHS if f"https://{domain}{p}" not in urls]
    for url in urls[:6]:
        status, _, html = await get(url, accept="text/html")
        if status == 200 and html:
            pages.append(html)
    published = sorted({e for html in pages for e in people.emails_on(html, domain)})
    return people.find_people(pages), published


async def apollo_people(ctx, domain: str) -> list[dict]:
    if not (ctx.keys.apollo and ctx.cfg.contacts.use_apollo):
        return []
    import httpx
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post("https://api.apollo.io/api/v1/mixed_people/api_search",
                             headers={"X-Api-Key": ctx.keys.apollo, "Content-Type": "application/json"},
                             json={"q_organization_domains_list": [domain], "per_page": 10})
        data = r.json() if r.status_code == 200 else {}
    except (httpx.HTTPError, ValueError):
        data = {}
    return [{"first_name": p["first_name"], "last_name": p["last_name"], "title": p.get("title") or "",
             "email": "", "source": "apollo"}
            for p in data.get("people") or [] if isinstance(p, dict) and p.get("first_name") and p.get("last_name")]


def _key(p: dict) -> str:
    return f"{p['first_name']} {p['last_name']}".lower()


async def run(ctx, args=None) -> None:
    cfg, store = ctx.cfg, ctx.store
    allowed = {"verified", "risky"} if cfg.contacts.send_to_risky else {"verified"}
    budget = SerperBudget(max(3, cfg.max_searches_per_run // 3))
    states = (JD_QUALIFIED, NO_CONTACTS) if getattr(args, "retry", False) else (JD_QUALIFIED,)
    roles = await store.roles_in(*states, limit=cfg.max_companies_per_run * 3)
    if not roles:
        ctx.say("No JD_QUALIFIED roles waiting for contacts.")
        return
    handled: set[str] = set()
    done = 0
    for role in roles:
        if done >= cfg.max_companies_per_run:
            break
        domain = role["domain"]
        if not domain:
            domain = await resolve.resolve_domain(role["company"], ctx.keys.serper, budget, hint=role["jd_text"][:4000])
            if not domain:
                ctx.say(f"{role['company']}: no website found yet")
                continue
            if not ctx.dry_run:
                await store.update("role", role["id"], domain=domain)
        if domain in handled or await store.contacts_for_domain(domain):
            if not ctx.dry_run:
                await store.transition("role", role["id"], CLOSED, agent="contacts",
                                       detail="another role at this company is being pursued")
            continue
        handled.add(domain)
        done += 1

        site, published = await site_people(domain)
        hunter = await emailfind.hunter_domain(domain, ctx.keys, store, cfg.contacts.hunter_monthly_searches) \
            if cfg.contacts.use_hunter else {}
        candidates = site + hunter.get("people", []) + await apollo_people(ctx, domain)
        ranked: dict[str, tuple] = {}
        for p in candidates:
            pr = priority_of(p.get("title", ""), cfg)
            if pr and (_key(p) not in ranked or pr < ranked[_key(p)][0] or p.get("email")):
                ranked[_key(p)] = (pr, {**ranked.get(_key(p), (None, {}))[1], **p})
        picked: dict[int, tuple[dict, emailfind.Found]] = {}
        for (prio, _), person in sorted(ranked.values(), key=lambda x: x[0]):
            if prio in picked or len(picked) >= cfg.contacts.max_per_company:
                continue
            found = await emailfind.find(person["first_name"], person["last_name"], domain, ctx.keys,
                                         known=person.get("email", ""), pattern=hunter.get("pattern"),
                                         published=published)
            ok = found.status in allowed or (found.status == "risky" and cfg.contacts.send_to_risky_if_found
                                             and found.found_not_guessed())
            if found.email and ok:
                picked[prio] = (person, found)
        if not picked:
            ctx.say(f"{role['company']} ({domain}): {len(ranked)} people found, none with a verified email")
            if not ctx.dry_run:
                await store.transition("role", role["id"], NO_CONTACTS, agent="contacts",
                                       detail=f"{len(ranked)} candidates, none verified")
            continue
        for prio, (person, found) in sorted(picked.items()):
            ctx.say(f"{role['company']}: P{prio} {person['first_name']} {person['last_name']} "
                    f"({person.get('title', '')}) <{found.email}> {found.status} via {person.get('source')}")
        if ctx.dry_run:
            continue
        has_p1 = 1 in picked
        for prio, (person, found) in sorted(picked.items()):
            if await store.suppressed(found.email):
                continue
            await store.add_contact(role_id=role["id"], domain=domain, priority=prio,
                                    unlocked=1 if (prio == 1 or not has_p1) else 0,
                                    first_name=person["first_name"], last_name=person["last_name"],
                                    title=person.get("title", ""), email=found.email,
                                    email_status=found.status, source=person.get("source", ""),
                                    tier=role["tier"])
        await store.transition("role", role["id"], CONTACTS_FOUND, agent="contacts",
                               detail=f"{len(picked)} verified contact(s)")
