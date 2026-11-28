"""Agent 5: Follow-up. Keeps each sent thread moving until someone answers
(replies themselves are read first, by coldhunt.replies).

- day +3: follow-up 1, 25-40 words of fresh value, never "bumping this";
- day +7: follow-up 2, 15-30 words, close the loop or ask who's right;
- day +10, no reply: the thread ends; if it was the founder or hiring
  manager, the company's HR contact is unlocked for a fresh first email.
Same Gmail thread, same inbox. Queued approved (auto-send) or for your
approval, per tier. An out-of-office thread resumes when they're back.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from coldhunt.agents.writer import draft, finish, load_examples, product_blurb
from coldhunt.db import (CANCELLED, DROPPED, EXHAUSTED, FAILED, FU1_QUEUED, FU1_SENT, FU2_QUEUED, FU2_SENT,
                         OOO_PAUSED, QUEUED, REJECTED, RESUME_READY, SENT)
from coldhunt.replies import unlock_backup
from coldhunt.resume import ats

WAITING = {QUEUED: 1, FU1_QUEUED: 2, FU2_QUEUED: 3}
DUE_AFTER = {SENT: "fu1_day", FU1_SENT: "fu2_day", FU2_SENT: "pivot_day"}


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _at(v) -> datetime | None:
    try:
        return datetime.fromisoformat(str(v)) if v else None
    except ValueError:
        return None


def due_at(c: dict, cfg) -> datetime | None:
    first = _at(c.get("first_sent_at"))
    return first + timedelta(days=getattr(cfg.followup, DUE_AFTER[c["state"]])) \
        if first and c["state"] in DUE_AFTER else None


async def queue_followup(ctx, c: dict, step: int, examples: list[str]) -> bool:
    store = ctx.store
    first, prev = await store.outbox_step(c["id"], 1), await store.outbox_step(c["id"], step - 1)
    role, resume = await store.get_role(c["role_id"]), await store.get_resume(c["role_id"])
    if not (first and prev and prev["status"] == "sent" and role and resume):
        return False
    if ctx.dry_run:
        ctx.say(f"would write follow-up {step - 1} to {c['first_name']} at {role['company']}")
        return False
    _, resume_text = ats.extract(resume["pdf_path"])
    thread = "\n\n".join(f"Email {r['step']}:\n{r['body']}" for r in ([first] if first["id"] == prev["id"] else [first, prev]))
    email, problems = await draft(ctx, step=step, angle="", role=role, contact=c, resume=resume,
                                  blurb=await product_blurb(c["domain"]), examples=examples,
                                  resume_text=resume_text, prior=thread, subject=first["subject"])
    if email is None:
        ctx.say(f"{role['company']}: follow-up {step - 1} dropped: {'; '.join(problems[:3])}")
        return False
    auto = ctx.cfg.followup.auto_send_tier1 if c["tier"] == "tier1" else ctx.cfg.followup.auto_send_tier2
    oid = await store.queue_email(contact_id=c["id"], step=step, inbox=c["inbox"], to_email=c["email"],
                                  subject=first["subject"], body=finish(email["body"], ctx.cfg, step),
                                  approved=auto, thread_id=c["thread_id"], in_reply_to=c["last_message_id"])
    if not oid:
        return False
    await store.transition("contact", c["id"], FU1_QUEUED if step == 2 else FU2_QUEUED, agent="followup",
                           detail="auto-send" if auto else "waiting for approval")
    ctx.say(f"follow-up {step - 1} for {c['first_name']} at {role['company']} "
            f"({'auto-send' if auto else 'waiting for your approval'})")
    return True


async def run(ctx, args=None) -> None:
    cfg, store = ctx.cfg, ctx.store
    examples = load_examples(cfg.writer.examples_file)
    now = _now()
    contacts = await store.contacts_in(QUEUED, SENT, FU1_QUEUED, FU1_SENT, FU2_QUEUED, FU2_SENT, OOO_PAUSED)
    for c in contacts:
        if c["state"] == OOO_PAUSED:
            back = _at(c["next_action_at"])
            if not back or now < back or ctx.dry_run:
                continue
            to = c["paused_from"] or SENT
            # Shift the clock so the next follow-up is due now.
            first = (now - timedelta(days=getattr(cfg.followup, DUE_AFTER[to]))).isoformat(timespec="seconds")
            if await store.transition("contact", c["id"], to, agent="followup", detail="back from out of office",
                                      first_sent_at=first):
                ctx.say(f"{c['first_name']} at {c['domain']} should be back: resuming")
                c = {**c, "state": to, "first_sent_at": first}
        if c["state"] in WAITING:
            row = await store.outbox_step(c["id"], WAITING[c["state"]])
            if row and row["status"] in (REJECTED, DROPPED, FAILED) and not ctx.dry_run:
                if c["state"] == QUEUED:
                    to = RESUME_READY if row["status"] == REJECTED else CANCELLED
                else:
                    to = EXHAUSTED
                await store.transition("contact", c["id"], to, agent="followup",
                                       detail=f"email {row['step']} {row['status']}: {row['error'][:100]}")
                if to == EXHAUSTED:
                    await unlock_backup(ctx, c, "you stopped the follow-ups")
            continue
        due = due_at(c, cfg)
        if due is None or now < due:
            continue
        if c["state"] in (SENT, FU1_SENT):
            if cfg.writer.require_examples and not examples:
                continue
            await queue_followup(ctx, c, 2 if c["state"] == SENT else 3, examples)
        elif c["state"] == FU2_SENT and not ctx.dry_run:
            await store.transition("contact", c["id"], EXHAUSTED, agent="followup",
                                   detail=f"no reply by day {cfg.followup.pivot_day}")
            await unlock_backup(ctx, c, f"no reply by day {cfg.followup.pivot_day}")
