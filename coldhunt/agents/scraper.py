"""Agent 1: Scraper. Finds funded and hiring startups, pulls each matching
role's full JD, scores it 0-100 and marks it JD_QUALIFIED or SKIPPED.

Sources (each switchable under ``sources``):
- ats_boards: Google (Serper) for postings on Greenhouse, Lever, Ashby, Workable.
- yc_sites: startups that say "backed by Y Combinator" on their own site (never
  ycombinator.com or Work at a Startup, whose terms forbid scraping).
- techcrunch_rss / inc42_rss / entrackr_rss: funding headlines.
- linkedin_posts: Google results for LinkedIn hiring posts; linkedin.com
  itself is never fetched.
Every role is stored, qualified or not, so it's never scored twice.
"""

from __future__ import annotations

import re

from coldhunt import scoring
from coldhunt.db import JD_QUALIFIED, SKIPPED
from coldhunt.net import domain_of
from coldhunt.sources import news, resolve
from coldhunt.sources.boards import Posting, board_from_posting_url, read_board
from coldhunt.sources.serper import SerperBudget, search
from coldhunt.sources.serper import news as serper_news
from coldhunt.untrusted import fence

BOARD_SITES = ("(site:jobs.lever.co OR site:boards.greenhouse.io OR site:job-boards.greenhouse.io "
               "OR site:jobs.ashbyhq.com OR site:apply.workable.com)")


_JOBBY = re.compile(r"\b(intern(ship)?|manager|product|analyst|associate|engineer|designer|apm|summer|"
                    r"winter|fall|spring|graduate|trainee|role|job|hiring|remote|20\d\d)\b", re.I)


def company_from_result_title(title: str) -> str:
    """'Job Application for APM at Acme' / 'Product Intern @ Acme' / 'Acme - Product Intern' → 'Acme'.
    '' when the only candidate looks like a job title, not a company (the board then names it)."""
    title = re.sub(r"\s*[|·]\s*(greenhouse|lever|ashby|workable)\b.*$", "", title or "", flags=re.I).strip()
    m = re.search(r"(?:\bat|@)\s+([^@]+?)\s*$", title)
    if m:
        name = m.group(1).strip()
    elif " - " in title:
        name = title.split(" - ")[0].strip()
    else:
        return ""
    return "" if _JOBBY.search(name) or len(name) > 40 else name


def company_from_site_title(title: str, domain: str) -> str:
    """'Associate Product Manager - NextLeap' → 'NextLeap'; a job-like or long title → the domain's name."""
    parts = [p.strip() for p in re.split(r"\s+[|\-–—:]\s+|\s*\|\s*", title or "") if p.strip()]
    for part in parts:
        if not _JOBBY.search(part) and 1 < len(part) <= 30 and not re.search(r"\b(careers?|jobs|open roles)\b", part, re.I):
            return part
    return domain.split(".")[0].capitalize() if domain else ""


def _or(terms: list[str]) -> str:
    return "(" + " OR ".join(f'"{t}"' for t in terms) + ")"


def board_queries(cfg) -> list[tuple[str, int]]:
    """(query, page) for job-board postings."""
    src = cfg.sources
    roles = cfg.role_keywords()
    if not src.search_locations:
        return [(f'{BOARD_SITES} "{role}" {where}', 1) for role in roles[:4] for where in (src.search_region, "remote")]
    role_q = _or(roles[:6])
    queries = [f"{BOARD_SITES} {role_q} {_or(src.search_locations[:8])}",
               f'{BOARD_SITES} {role_q} ("remote" OR "work from home") "{src.search_region}"']
    return [(q, page) for q in queries for page in range(1, src.search_pages + 1)]


async def _companies_from_posts(ctx, results: list[dict]) -> list[str]:
    if not results or ctx.dry_run:
        return []
    blob = "\n\n".join(f"[{i}] {r['title']}\n{r['snippet']}" for i, r in enumerate(results))
    data = await ctx.llm.json(
        "These are Google results for LinkedIn posts. For each one where a specific startup says it "
        "raised money and is hiring, give the startup's name. Skip investors, round-ups and posts about "
        "several companies.\n\n" + fence(blob, "search results") + '\n\nJSON: {"companies": ["Name"]}')
    names = data.get("companies") if isinstance(data, dict) else None
    return [n.strip() for n in names or [] if isinstance(n, str) and 1 < len(n.strip()) <= 40]


async def _model_fit(ctx, p: Posting) -> tuple[int, str] | None:
    cfg = ctx.cfg
    data = await ctx.llm.json(
        f"Rate 0-100 how well this job fits the candidate. Candidate: {cfg.identity.headline or 'an early-career product person'}. "
        f"Target roles: {', '.join(cfg.target_roles)}. Strengths: {', '.join(cfg.profile_keywords[:25])}. "
        "Entry level fits, senior doesn't; judge the work and the skills asked.\n\n"
        + fence(f"{p.title} at {p.company}\n{p.location}\n\n{p.description[:6000]}", "job description")
        + '\n\nJSON: {"score": 0-100, "reason": "one short sentence"}')
    if not isinstance(data, dict):
        return None
    try:
        return max(0, min(100, int(data.get("score")))), str(data.get("reason") or "")[:200]
    except (TypeError, ValueError):
        return None


async def collect_boards(ctx, budget: SerperBudget, pitch_leads: list | None = None) -> list[tuple]:
    """(ats, token, company, domain, signal, detail) to read. Company leads (funding, YC, LinkedIn)
    with a website are also appended to ``pitch_leads`` as (company, domain, signal, detail), for pitching."""
    cfg, key = ctx.cfg, ctx.keys.serper
    boards: dict = {}

    def add(ats, token, company="", domain="", signal="hiring", detail=""):
        boards.setdefault((ats, token.lower()), (ats, token, company, domain, signal, detail))

    roles = cfg.role_keywords()[:4]
    region = cfg.sources.search_region
    gl = cfg.sources.search_country
    if cfg.sources.ats_boards:
        if not key:
            ctx.say("ats_boards: no SERPER_API_KEY in .env, skipped")
        for q, page in board_queries(cfg) if key else []:
            for r in await search(q, key, budget, tbs="qdr:m", gl=gl, page=page):
                hit = board_from_posting_url(r["link"])
                if hit:
                    add(*hit, company=company_from_result_title(r["title"]))

    found = {"no site": 0, "no jobs page": 0, "board": 0, "careers page": 0}

    async def via_site(company, signal, detail, domain=""):
        domain = domain or await resolve.resolve_domain(company, key, budget, hint=detail)
        hit = await resolve.find_jobs(domain, cfg.sources.careers_pages) if domain else None
        found["no site" if not domain else "no jobs page" if not hit else
              "careers page" if hit[0] == "page" else "board"] += 1
        if domain and pitch_leads is not None and signal != "hiring":
            pitch_leads.append((company, domain, signal, detail))
        if hit:
            add(*hit, company=company, domain=domain, signal=signal, detail=detail)

    for entry in cfg.sources.watchlist:
        entry = entry.strip()
        ats, _, token = entry.partition(":")
        if token and ats.lower() in ("greenhouse", "lever", "ashby", "workable"):
            add(ats.lower(), token, company=token.replace("-", " ").title(), signal="hiring",
                detail="on your watchlist")
        elif entry:
            d = domain_of(entry)
            await via_site(d.split(".")[0].capitalize(), "hiring", "on your watchlist", domain=d)

    leads = await news.funding_leads(cfg.sources.model_dump(), cfg.sources.rss_lookback_days)
    if cfg.sources.news_search and key:
        for q in cfg.sources.news_queries:
            for page in range(1, cfg.sources.news_pages + 1):
                leads += news.leads_from_news(
                    await serper_news(q.format(region=region), key, budget, gl=gl, page=page), "news_search")
    seen_names, fresh = set(), []
    for lead in leads:
        k = re.sub(r"[^a-z0-9]", "", lead.company.lower())
        if not k or k in seen_names:
            continue
        seen_names.add(k)
        # Already handled on an earlier run (a role, a pitch, a skip, no site): don't spend a search on it again.
        if await ctx.store.one("SELECT 1 AS x FROM roles WHERE lower(company) = ?", (lead.company.lower(),)) \
                or await ctx.store.one("SELECT 1 AS x FROM settings WHERE key = ?", (f"lead_seen:{k}",)):
            continue
        fresh.append((k, lead))
    if leads:
        ctx.say(f"funding news: {len(seen_names)} companies, {len(fresh)} not seen before")
    for k, lead in fresh[: cfg.max_companies_per_run]:
        if len(boards) >= cfg.max_companies_per_run * 2:
            break
        await via_site(lead.company, "funding", f"{lead.headline} ({lead.published}) {lead.url}")
        if not ctx.dry_run:
            await ctx.store.set_setting(f"lead_seen:{k}", lead.published or "seen")

    if cfg.sources.yc_sites and key:
        q = (f'"backed by Y Combinator" ("{roles[0] if roles else "product manager"}" OR "product intern") '
             f"careers {region} -site:ycombinator.com -site:workatastartup.com -site:linkedin.com")
        for r in await search(q, key, budget, gl=gl):
            d = domain_of(r["link"])
            if d and not resolve.blocked(d):
                await via_site(company_from_site_title(r["title"], d) or d, "yc",
                               "says it is backed by Y Combinator", domain=d)

    if cfg.sources.linkedin_posts and key:
        q = (f'site:linkedin.com/posts ("hiring" OR "we\'re hiring") ("raised" OR "funding") '
             f'("{roles[0] if roles else "product manager"}" OR "product intern") {region}')
        for name in await _companies_from_posts(ctx, await search(q, key, budget, tbs="qdr:m", gl=gl)):
            await via_site(name, "linkedin", "LinkedIn post: hiring after a raise")
    if any(found.values()):
        ctx.say("company sites: " + ", ".join(f"{v} {k}" for k, v in found.items()))
    return list(boards.values())


async def run(ctx, args=None) -> None:
    cfg = ctx.cfg
    if not cfg.target_roles:
        ctx.say("No target_roles in coldhunt.yaml.")
        return
    budget = SerperBudget(cfg.max_searches_per_run)
    leads: list[tuple] = []
    boards = await collect_boards(ctx, budget, leads)
    qualified_domains: set[str] = set()
    ctx.say(f"{len(boards)} job boards to read ({budget.used} searches)")
    qualified = skipped = model_calls = 0
    for ats, token, company, domain, signal, detail in boards[: cfg.max_companies_per_run * 2]:
        for p in await read_board(ats, token, company):
            if scoring.title_match(p.title, cfg) <= 0 or await ctx.store.role_known(p.url):
                continue
            fit = scoring.score(title=p.title, location=p.location, description=p.description,
                                remote=p.remote, employment=p.employment, signal=signal, cfg=cfg)
            reasons, total = list(fit.reasons), fit.score
            hard_skip = bool(fit.skip_reason) and not fit.skip_reason.startswith("score")
            if (cfg.llm_scoring and not hard_skip and not ctx.dry_run and total >= cfg.min_fit_score - 15
                    and model_calls < cfg.max_companies_per_run):
                model_calls += 1
                opinion = await _model_fit(ctx, p)
                if opinion:
                    total = round(0.6 * total + 0.4 * opinion[0])
                    reasons.append(f"model {opinion[0]}: {opinion[1]}")
            ok = not hard_skip and total >= cfg.min_fit_score
            qualified += ok
            if ok and domain:
                qualified_domains.add(domain)
            skipped += not ok
            ctx.say(f"{'QUALIFIED' if ok else 'skip':9} {total:>3}  {p.title} @ {p.company} "
                    f"[{p.location or '?'}{', remote' if p.remote else ''}]"
                    + ("" if ok else f"  ({fit.skip_reason or f'score {total} < {cfg.min_fit_score}'})"))
            if not ctx.dry_run:
                await ctx.store.add_role(
                    company=p.company, domain=domain, title=p.title, location=p.location, remote=int(p.remote),
                    employment=p.employment, jd_url=p.url, jd_text=p.description, source=f"{ats}:{token}",
                    signal=signal, signal_detail=detail[:400], posted=p.posted, fit_score=total,
                    fit_reasons=reasons, tier=scoring.tier_for(total, cfg),
                    state=JD_QUALIFIED if ok else SKIPPED)
    ctx.say(f"scrape done: {qualified} qualified, {skipped} skipped, {budget.used} searches, {model_calls} model calls")
    from coldhunt.agents import pitch
    await pitch.run(ctx, leads, qualified_domains)
