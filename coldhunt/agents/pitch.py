"""Open pitches: a recently funded (or YC-backed, or hiring-post) startup that
has posted no role for you can still get a cold email asking whether they'd
take a remote product intern.

Each lead with a website is assessed once by the model from what the company
says about itself and the funding headline: does it build a software product
a product intern could do real work on? A pass becomes a role titled
"<pitch.title> (open pitch)" whose JD text says plainly that nothing is
posted, so the resume tool and the writer never pretend otherwise. Every
assessed company is stored (qualified or skipped) so it is never assessed twice.
"""

from __future__ import annotations

from coldhunt import scoring
from coldhunt.agents.writer import product_blurb
from coldhunt.db import JD_QUALIFIED, SKIPPED
from coldhunt.scoring import PITCH_PREFIX, is_pitch  # noqa: F401  (is_pitch re-exported)
from coldhunt.untrusted import fence


def pitch_jd(company: str, title: str, builds: str, work: list[str]) -> str:
    lines = [f"No internship is posted. This is an open pitch for a remote {title} at {company}.",
             f"What {company} builds: {builds}" if builds else ""]
    if work:
        lines.append("Product work a remote intern could plausibly help with (our guess, not their posting):")
        lines += [f"- {w}" for w in work]
    return "\n".join(x for x in lines if x)


async def assess(ctx, company: str, blurb: str, detail: str) -> dict | None:
    cfg = ctx.cfg
    data = await ctx.llm.json(
        f"A candidate wants to cold-pitch {company} for a remote product-management internship. "
        f"Candidate: {cfg.identity.headline or 'an early-career product person'}; strengths: "
        f"{', '.join(cfg.profile_keywords[:20])}.\n"
        "Score 0-100 how sensible that pitch is. High: the company builds a software product, app, "
        "platform or AI product that real users touch, so a product intern could do real work (discovery, "
        "specs, data, user research). Low (under 30): pharma or chemicals manufacturing, hardware with no "
        "software product, hospitality or retail operations, services firms, funds and investors, job boards "
        "or aggregators that mostly list other companies' vacancies, or too little information to tell. Use ONLY the facts below; invent nothing.\n\n"
        + fence(f"Company: {company}\nTheir site says: {blurb}\nNews: {detail}", "facts about the company")
        + '\n\nJSON: {"score": 0-100, "builds": "what they build, one short line, from the facts only", '
          '"intern_work": ["2-3 short items of product work an intern could help with"], '
          '"reason": "one short sentence"}')
    if not isinstance(data, dict):
        return None
    try:
        data["score"] = max(0, min(100, int(data.get("score"))))
    except (TypeError, ValueError):
        return None
    work = data.get("intern_work") if isinstance(data.get("intern_work"), list) else []
    data["intern_work"] = [str(w)[:120] for w in work if str(w).strip()][:3]
    data["builds"] = str(data.get("builds") or "")[:200]
    data["reason"] = str(data.get("reason") or "")[:200]
    return data


async def run(ctx, leads: list[tuple[str, str, str, str]], skip_domains: set[str]) -> int:
    """leads: (company, domain, signal, detail). Returns how many pitches qualified."""
    cfg, store, p = ctx.cfg, ctx.store, ctx.cfg.pitch
    if not p.enabled or not leads:
        return 0
    seen: set[str] = set()
    assessed = qualified = 0
    for company, domain, signal, detail in leads:
        if qualified >= p.max_per_run or assessed >= p.max_per_run * 3:
            break
        if not domain or domain in seen or domain in skip_domains:
            continue
        seen.add(domain)
        url = PITCH_PREFIX + domain
        if await store.role_known(url) or await store.one(
                "SELECT 1 AS x FROM roles WHERE domain = ? AND state != ?", (domain, SKIPPED)):
            continue
        blurb = await product_blurb(domain)
        if not blurb:
            ctx.say(f"pitch: {company} ({domain}): site says nothing readable about itself, skipped")
            continue
        if ctx.dry_run:
            ctx.say(f"pitch: would assess {company} ({domain}): {blurb[:90]}")
            continue
        assessed += 1
        verdict = await assess(ctx, company, blurb, detail)
        if verdict is None:
            continue
        ok = verdict["score"] >= p.min_fit
        qualified += ok
        title = f"{p.title} (open pitch)"
        ctx.say(f"pitch: {'QUALIFIED' if ok else 'skip':9} {verdict['score']:>3}  {company} ({domain}): "
                f"{verdict['builds'] or verdict['reason']}")
        await store.add_role(
            company=company, domain=domain, title=title, location="Remote", remote=1, employment="intern",
            jd_url=url, jd_text=pitch_jd(company, p.title, verdict["builds"], verdict["intern_work"]),
            source="pitch", signal=signal, signal_detail=detail[:400], posted="", fit_score=verdict["score"],
            fit_reasons=[f"open pitch, model {verdict['score']}: {verdict['reason']}"],
            tier=scoring.tier_for(verdict["score"], cfg), state=JD_QUALIFIED if ok else SKIPPED)
    if assessed or qualified:
        ctx.say(f"pitch: {qualified} of {assessed} startups worth pitching")
    return qualified
