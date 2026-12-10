"""Agent 4: Writer. For each RESUME_READY contact, write one short, casual,
high-signal first email in your voice and put it in the outbox.

- Voice: your own examples (prompts/email_examples.md), re-read every draft.
- Rules: prompts/writer.md and prompts/job_hunt.md.
- Angle: rotates product_observation / funding_hiring / builder_note, using
  only angles the facts support (builder_note only with writer.allow_builder_note).
  The model may decline a role whose facts give it nothing specific to say;
  that contact is cancelled rather than sent a generic email.
- Proof: 1-2 achievements from the tailored resume's own text.
- Linter: a draft that breaks the rules is rewritten (writer.max_lint_retries
  times), then dropped.
"""

from __future__ import annotations

import html as htmllib
import re

from coldhunt import lint, paths, routing, scoring
from coldhunt.db import CANCELLED, QUEUED, RESUME_READY
from coldhunt.net import get
from coldhunt.resume import ats
from coldhunt.untrusted import fence


def load_examples(name: str) -> list[str]:
    path = paths.prompt_file(name)
    if not path.is_file():
        return []
    parts = re.split(r"^##\s+.*$", path.read_text(encoding="utf-8"), flags=re.M)[1:]
    return [p.strip() for p in parts if p.strip() and "PASTE YOUR" not in p.upper() and len(p.split()) >= 12]


def _prompt(name: str) -> str:
    p = paths.prompt_file(name)
    return p.read_text(encoding="utf-8") if p.is_file() else ""


async def product_blurb(domain: str) -> str:
    if not domain:
        return ""
    status, _, page = await get(f"https://{domain}/", accept="text/html")
    if status != 200 or not page:
        return ""
    title = re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)
    desc = (re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)', page, re.I)
            or re.search(r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)', page, re.I))
    return " | ".join(htmllib.unescape(re.sub(r"\s+", " ", m.group(1))).strip() for m in (title, desc) if m)[:400]


def available_angles(role: dict, blurb: str, builder_note: bool = True) -> list[str]:
    angles = ["builder_note"] if builder_note else []
    if blurb or role.get("jd_text"):
        angles.insert(0, "product_observation")
    if role.get("signal") in ("funding", "linkedin"):
        angles.insert(0, "funding_hiring")
    return angles


async def choose_angle(store, options: list[str]) -> str:
    used = {r["angle"]: r["n"] for r in await store.rows(
        "SELECT angle, COUNT(*) AS n FROM contacts WHERE angle != '' GROUP BY angle")}
    return min(options, key=lambda a: (used.get(a, 0), options.index(a)))


def pitch_line(role: dict) -> str:
    if not scoring.is_pitch(role):
        return ""
    return ("Open pitch: they have NOT posted any internship or role for this. Never say or imply they are "
            "hiring interns or that a role exists. Use the OPEN PITCH ASK.")


def start_line(role: dict, cfg) -> str:
    if cfg.availability.late_start_policy != "ask" or not scoring.needs_start_ask(
            role.get("title", ""), role.get("jd_text", ""), role.get("employment", ""), cfg):
        return ""
    grad = cfg.graduation()
    return (f"Start date: this is a full-time role and the JD doesn't say it takes a {grad:%B %Y} start. "
            f"Use the START DATE ASK: ask whether a {grad:%B %Y} start could work for their team.")


def facts(role: dict, contact: dict, resume: dict, blurb: str, availability: str, start: str = "") -> str:
    jd = resume.get("jd_json") or {}
    lines = [f"Company: {role['company']} ({role['domain']})",
             f"Their site says: {blurb}" if blurb else "",
             (f"Pitching for: a remote {role['title'].replace(' (open pitch)', '')} (nothing posted)"
              if scoring.is_pitch(role) else
              f"Role: {role['title']} ({role['location'] or 'location not stated'}{', remote' if role['remote'] else ''})"),
             f"Signal: {role['signal']}: {role['signal_detail']}" if role.get("signal_detail") else "",
             "What the role does: " + "; ".join((jd.get("core_responsibilities") or [])[:5]),
             f"Writing to: {contact['first_name']} {contact['last_name']}, {contact['title']}",
             f"Availability: {availability}" if availability else "",
             start]
    return "\n".join(x for x in lines if x)


async def draft(ctx, *, step: int, angle: str, role: dict, contact: dict, resume: dict, blurb: str,
                examples: list[str], resume_text: str, prior: str = "", subject: str = "") -> tuple[dict | None, list[str]]:
    cfg = ctx.cfg
    me = cfg.identity
    rules = _prompt("writer.md").replace("{{name}}", me.first_name or "the candidate") \
                                .replace("{{headline}}", me.headline or "")
    link = (resume.get("drive_link") or "") if cfg.writer.resume_link_in_first_email else ""
    fu = cfg.followup
    task = {1: f"Write EMAIL 1 with the {angle} angle. "
               + (f"Put this resume link in it exactly once: {link}" if link else "No link and no resume in it."),
            2: f"Write EMAIL 2 (the day {fu.fu1_day} follow-up, 25 to 40 words). No link.",
            3: f"Write EMAIL 3 (the day {fu.fu2_day} close-the-loop, 15 to 30 words). No link."}[min(step, 3)]
    availability = getattr(ctx.cfg, "availability_note", "")
    base = (rules + "\n\n# Background\n" + _prompt("job_hunt.md")
            + "\n\n# EXAMPLES (copy the voice, never the facts)\n" + fence("\n\n---\n\n".join(examples), "example emails")
            + "\n\n# FACTS\n" + fence(facts(role, contact, resume, blurb, availability, (start_line(role, cfg) + "\n" + pitch_line(role)).strip()),
                                       "facts about them")
            + "\n\n# MATCHED KEYWORDS\n" + ", ".join(resume.get("matched_keywords") or [])
            + "\n\n# RESUME TEXT\n" + fence(resume_text[:6000], "tailored resume")
            + (f"\n\n# ALREADY SENT IN THIS THREAD\n{fence(prior, 'earlier emails')}" if prior else "")
            + f"\n\n# TASK\n{task}\n" + 'JSON: {"subject": "...", "body": "..."} (body without a sign-off)'
            + ('\nIf the FACTS hold nothing specific enough to write this honestly, return {"skip": "<why>"} instead.'
               if step == 1 else ""))
    names = [role["company"], contact["first_name"], contact["last_name"]]
    prompt, problems = base, []
    for _ in range(cfg.writer.max_lint_retries + 1):
        data = await ctx.llm.json(prompt)
        if step == 1 and isinstance(data, dict) and data.get("skip") and not data.get("body"):
            return None, [f"skipped, nothing specific to say: {str(data['skip'])[:150]}"]
        if not isinstance(data, dict) or not data.get("body"):
            problems = ["the model returned no draft"]
            continue
        subj = str(data.get("subject") or subject).strip() if step == 1 else subject
        if step == 1 and cfg.writer.subject_lowercase:
            subj = subj.lower()
        body = str(data["body"]).replace("’", "'").strip()
        problems = lint.lint(subj, body, step=step, wcfg=cfg.writer, angle=angle, names=names,
                             resume_link=link if step == 1 else "", link_domains=cfg.sending.link_domains)
        if not problems:
            return {"subject": subj, "body": body}, []
        prompt = (base + "\n\n# YOUR LAST DRAFT BROKE THESE RULES; FIX EXACTLY THESE\n- " + "\n- ".join(problems)
                  + f"\n\nLast draft:\nSubject: {subj}\n{body}")
    return None, problems


def finish(body: str, cfg, step: int) -> str:
    body = lint.with_sign_off(body, cfg.identity.first_name, cfg.writer.signature)
    if step == 1 and cfg.sending.opt_out_line:
        body += "\n\n" + cfg.sending.opt_out_line
    return body


async def run(ctx, args=None) -> None:
    cfg, store = ctx.cfg, ctx.store
    examples = load_examples(cfg.writer.examples_file)
    if cfg.writer.require_examples and not examples:
        ctx.say(f"Outreach paused: add 3-5 of your own cold emails to prompts/{cfg.writer.examples_file}.")
        return
    contacts = await store.contacts_in(RESUME_READY, unlocked_only=True)
    if not contacts:
        ctx.say("No RESUME_READY contacts to write to.")
        return
    contacts.sort(key=lambda c: (c["tier"] != "tier1", c["priority"]))
    queued = 0
    for c in contacts:
        role, resume = await store.get_role(c["role_id"]), await store.get_resume(c["role_id"])
        if not role or not resume:
            continue
        if await store.company_replied(c["domain"]):
            if not ctx.dry_run:
                await store.transition("contact", c["id"], "CANCELLED", agent="writer", detail="the company already replied")
            continue
        if await store.company_in_flight(c["domain"], except_contact=c["id"]):
            continue
        if not resume.get("drive_link"):
            ctx.say(f"{role['company']}: resume ready but not on Drive yet")
            continue
        inbox, why = await routing.pick_inbox(store, cfg, c["tier"])
        if inbox is None:
            ctx.say(f"{role['company']}: waiting ({why})")
            continue
        blurb = await product_blurb(c["domain"])
        options = available_angles(role, blurb, cfg.writer.allow_builder_note)
        if not options:
            ctx.say(f"{role['company']}: nothing specific to hook on, not writing")
            if not ctx.dry_run:
                await store.transition("contact", c["id"], CANCELLED, agent="writer", detail="no specific hook")
            continue
        angle = await choose_angle(store, options)
        if ctx.dry_run:
            ctx.say(f"would write to {c['first_name']} {c['last_name']} at {role['company']} ({angle}, {why})")
            continue
        _, resume_text = ats.extract(resume["pdf_path"])
        email, problems = await draft(ctx, step=1, angle=angle, role=role, contact=c, resume=resume, blurb=blurb,
                                      examples=examples, resume_text=resume_text)
        if email is None:
            ctx.say(f"{role['company']}: draft dropped: {'; '.join(problems[:3])}")
            if problems and problems[0].startswith("skipped"):
                await store.transition("contact", c["id"], CANCELLED, agent="writer", detail=problems[0][:200])
            continue
        oid = await store.queue_email(contact_id=c["id"], step=1, inbox=inbox, to_email=c["email"],
                                      subject=email["subject"], body=finish(email["body"], cfg, 1),
                                      approved=not cfg.sending.require_approval)
        if oid and await store.transition("contact", c["id"], QUEUED, agent="writer", detail=f"{angle}; {why}",
                                          inbox=inbox, angle=angle):
            queued += 1
            ctx.say(f"queued for {c['first_name']} at {role['company']} ({angle}): \"{email['subject']}\"")
    if queued:
        ctx.say(f"{queued} email(s) in the outbox" + (" waiting for approval" if cfg.sending.require_approval else ""))
