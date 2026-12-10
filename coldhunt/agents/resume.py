"""Agent 3: Resume and ATS gate. Every role a CONTACT_VERIFIED contact is
about gets one tailored resume:

1. Read the JD into JSON (must-have skills, preferred skills, tools, core
   responsibilities).
2. Your resume tool writes a one-page resume from your own profile files.
3. ATS check: one page, parseable, email and phone as text, no forbidden text
   (CGPA by default), a 0-100 score. Below the bar, only missing keywords your
   own profile files already support go back for a rewrite (up to
   ``resume.max_retries`` times); everything else stays a visible gap.
4. Pass: uploaded to the Drive folder, contacts move to RESUME_READY. Still
   failing: NEEDS_REVIEW, for you.
"""

from __future__ import annotations

from coldhunt import google, scoring
from coldhunt.db import CONTACT_VERIFIED, NEEDS_REVIEW, RESUME_PENDING, RESUME_READY
from coldhunt.resume import adapter, ats
from coldhunt.resume.jd_parser import parse_jd


def drive_account(ctx) -> str:
    tier1 = [i.address for i in ctx.cfg.inboxes if i.tier == "tier1"]
    return (tier1 or [i.address for i in ctx.cfg.inboxes] or [""])[0]


async def upload(ctx, role: dict, resume: dict, pdf: str) -> tuple[str, str, str]:
    """(file_id, link, problem)."""
    cfg = ctx.cfg
    address = drive_account(ctx)
    if not cfg.drive.enabled:
        return "", "", "Drive upload is off"
    if not address or not google.is_connected(address):
        return "", "", f"connect {address or 'an inbox'} with Drive first (coldhunt connect --drive)"
    try:
        acct = google.Account(address, ctx.keys)
        folder = await google.drive_folder(acct, cfg.drive.folder_name, ctx.store)
        name = f"{cfg.identity.first_name or 'resume'} - {role['company']} - {role['title']}.pdf"[:120]
        fid, link = await google.upload_pdf(acct, pdf, name=name, folder=folder,
                                            share=cfg.drive.share_anyone_with_link,
                                            replace_id=resume.get("drive_file_id") or "")
        return fid, link, ""
    except google.GoogleError as e:
        return "", "", str(e)


def min_score(ctx, role: dict) -> int:
    return ctx.cfg.pitch.ats_min_score if scoring.is_pitch(role) else ctx.cfg.resume.ats_min_score


async def tailor_role(ctx, role: dict) -> str:
    s = ctx.cfg.resume
    store = ctx.store
    resume = await store.ensure_resume(role["id"])
    parsed = resume["jd_json"] if resume["jd_json"].get("must_have_skills") is not None else None
    if not parsed:
        parsed = await parse_jd(ctx, role["title"], role["company"], role["jd_text"])
        if not ctx.dry_run:
            await store.update("resume", role["id"], jd_json=parsed)
    ctx.say(f"{role['company']} / {role['title']}: {len(parsed['must_have_skills'])} must-have, "
            f"{len(parsed['tools'])} tools, {len(parsed['preferred_skills'])} preferred ({parsed.get('_source')})")
    if ctx.dry_run:
        return RESUME_PENDING

    stem = "main_ch_" + adapter.slug(role["company"], role["title"])
    corpus = adapter.profile_corpus(s)
    feedback: list[str] = []
    report = result = None
    attempts = 0
    for attempt in range(s.max_retries + 1):
        attempts = attempt + 1
        result = await adapter.tailor(s, stem=stem, role=role, parsed_jd=parsed, feedback=feedback, attempt=attempt)
        if not result.ok:
            ctx.say(f"  attempt {attempts}: tailoring failed: {result.error}")
            feedback = ["The last attempt produced no usable PDF: " + result.error[:200]]
            continue
        report = ats.check_pdf(result.pdf_path, parsed, min_score=min_score(ctx, role), forbid=s.forbid_patterns)
        ctx.say(f"  attempt {attempts}: ATS {report.score} (keywords {report.keyword_score:.0%}, "
                f"context {report.context_score:.0%}), {report.pages} page(s)"
                + (f"; {'; '.join(report.hard_failures)}" if report.hard_failures else ""))
        if report.passed:
            break
        honest = ats.legit_missing(report.missing, corpus)
        gaps = [k for k in report.missing if k not in honest]
        if gaps:
            ctx.say(f"  real gaps, left out on purpose: {', '.join(gaps[:8])}")
        feedback = list(report.hard_failures) + (
            [f"Missing keywords your profile supports: {', '.join(honest)}"] if honest else [])
        if not feedback:
            break

    fields = {"attempts": attempts}
    if result and result.ok:
        fields.update(pdf_path=result.pdf_path, tex_path=result.tex_path)
    if report:
        fields.update(ats_score=report.score, matched_keywords=report.matched,
                      missing_keywords=report.missing, report=report.as_dict())
    if report and report.passed:
        fid, link, problem = await upload(ctx, role, resume, result.pdf_path)
        if link:
            fields.update(drive_file_id=fid, drive_link=link)
            ctx.say(f"  on Drive: {link}")
        else:
            ctx.say(f"  not uploaded: {problem} (emails wait for the link)")
        await store.transition("resume", role["id"], RESUME_READY, agent="resume", detail=f"ATS {report.score}", **fields)
        return RESUME_READY
    await store.transition("resume", role["id"], NEEDS_REVIEW, agent="resume",
                           detail=f"ATS {report.score if report else 'n/a'} after {attempts} attempt(s)", **fields)
    return NEEDS_REVIEW


async def run(ctx, args=None) -> None:
    store = ctx.store
    retry = bool(getattr(args, "retry", False))
    groups: dict[str, list[dict]] = {}
    for c in await store.contacts_in(*((CONTACT_VERIFIED, NEEDS_REVIEW) if retry else (CONTACT_VERIFIED,))):
        groups.setdefault(c["role_id"], []).append(c)
    if not groups:
        ctx.say("No contacts waiting for a resume.")
        return
    tailored = 0
    for role_id, members in groups.items():
        role = await store.get_role(role_id)
        if not role:
            continue
        resume = await store.get_resume(role_id)
        state = resume["state"] if resume else RESUME_PENDING
        if retry and state == NEEDS_REVIEW and not ctx.dry_run:
            # A PDF that now passes (e.g. a pitch, judged by the hard checks only) goes on as it is.
            if resume.get("pdf_path"):
                report = ats.check_pdf(resume["pdf_path"], resume["jd_json"], min_score=min_score(ctx, role),
                                       forbid=ctx.cfg.resume.forbid_patterns)
                if report.passed:
                    ctx.say(f"{role['company']} / {role['title']}: existing resume passes now (ATS {report.score})")
                    ctx.say("  " + await approve(ctx, role_id))
                    continue
            await store.transition("resume", role_id, RESUME_PENDING, agent="resume", detail="retry")
            state = RESUME_PENDING
        if state == RESUME_PENDING:
            if tailored >= ctx.cfg.resume.max_per_run:
                continue
            tailored += 1
            state = await tailor_role(ctx, role)
        if ctx.dry_run or state == RESUME_PENDING:
            continue
        for c in members:
            await store.transition("contact", c["id"], RESUME_READY if state == RESUME_READY else NEEDS_REVIEW,
                                   agent="resume", detail=f"resume {state}")


async def approve(ctx, role_id: str) -> str:
    """You fixed a NEEDS_REVIEW resume by hand: re-check it and pass it on."""
    role, resume = await ctx.store.get_role(role_id), await ctx.store.get_resume(role_id)
    if not role or not resume or not resume.get("pdf_path"):
        return "no resume PDF recorded for that role"
    report = ats.check_pdf(resume["pdf_path"], resume["jd_json"], min_score=min_score(ctx, role),
                           forbid=ctx.cfg.resume.forbid_patterns)
    if report.hard_failures:
        return "still failing: " + "; ".join(report.hard_failures)
    fid, link, problem = await upload(ctx, role, resume, resume["pdf_path"])
    fields = {"ats_score": report.score, "matched_keywords": report.matched, "report": report.as_dict()}
    if link:
        fields.update(drive_file_id=fid, drive_link=link)
    await ctx.store.transition("resume", role_id, RESUME_READY, agent="you", detail=f"approved at ATS {report.score}", **fields)
    for c in await ctx.store.contacts_for_role(role_id):
        await ctx.store.transition("contact", c["id"], RESUME_READY, agent="you", detail="resume approved")
    return f"RESUME_READY at ATS {report.score}" + (f" ({problem})" if problem else "")
