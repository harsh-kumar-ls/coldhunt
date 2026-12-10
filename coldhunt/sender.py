"""Sending approved emails, one checked email at a time.

Before each email, in order (any "no" holds or cancels it, never sends it):
1. inside your send window (identity.timezone), and under the run's limit;
2. the address isn't suppressed (bounced, opted out);
3. the contact is still waiting for exactly this email, and nobody at the
   company has replied;
4. company cooldown: no first email while a colleague's thread is live;
5. the resume passed the ATS check and is on Drive, and its link is in the
   email (unless writer.resume_link_in_first_email is false);
6. the linter passes (catches hand edits) - otherwise back to you for review;
7. the inbox is connected and under today's cap (tier1 hard cap 20).
"""

from __future__ import annotations

from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo

from coldhunt import google, lint
from coldhunt.config import DAYS
from coldhunt.db import (APPROVED, DONE, DROPPED, FAILED, FU1_QUEUED, FU1_SENT, FU2_QUEUED, FU2_SENT,
                         PENDING_REVIEW, QUEUED, RESUME_READY, SENT, now_iso)

WAITING_FOR = {1: (QUEUED, SENT), 2: (FU1_QUEUED, FU1_SENT), 3: (FU2_QUEUED, FU2_SENT)}


def in_window(cfg, now: datetime | None = None) -> bool:
    w = cfg.sending.window
    now = now or datetime.now(ZoneInfo(cfg.identity.timezone))
    if w.weekdays_only and now.weekday() >= 5:
        return False
    if w.days and DAYS[now.weekday()] not in w.days:
        return False
    start, end = dtime.fromisoformat(w.start), dtime.fromisoformat(w.end)
    return start <= now.time() <= end


async def check(ctx, item: dict, contact: dict | None) -> tuple[str, str] | None:
    """(new_status, reason) when the email must not go now, else None."""
    store, cfg = ctx.store, ctx.cfg
    if contact is None:
        return DROPPED, "contact gone"
    reason = await store.suppressed(item["to_email"])
    if reason:
        return DROPPED, f"suppressed: {reason}"
    waiting, _ = WAITING_FOR.get(item["step"], (None, None))
    if contact["state"] != waiting:
        return DROPPED, f"contact is {contact['state']}, not waiting for email {item['step']}"
    if await store.company_replied(contact["domain"]):
        return DROPPED, "someone at the company replied"
    if item["step"] == 1:
        other = await store.company_in_flight(contact["domain"], except_contact=contact["id"])
        if other and other["state"] != QUEUED:
            return APPROVED, f"held: {other['first_name']} at {contact['domain']} has a live thread"
    resume = await store.get_resume(contact["role_id"])
    if not resume or resume["state"] != RESUME_READY or not resume.get("drive_link"):
        return APPROVED, "held: resume not ready or not on Drive"
    sig = cfg.writer.signature
    body = lint.without_sign_off(item["body"], cfg.identity.first_name, sig)
    if cfg.sending.opt_out_line and body.endswith(cfg.sending.opt_out_line):
        body = lint.without_sign_off(body[: -len(cfg.sending.opt_out_line)].rstrip(), cfg.identity.first_name, sig)
    needs_link = item["step"] == 1 and cfg.writer.resume_link_in_first_email
    problems = lint.lint(item["subject"], body, step=item["step"], wcfg=cfg.writer, angle=contact["angle"],
                         names=[contact["first_name"], contact["last_name"]],
                         resume_link=resume["drive_link"] if needs_link else "",
                         link_domains=cfg.sending.link_domains)
    if problems:
        return PENDING_REVIEW, "needs an edit: " + "; ".join(problems)[:250]
    box = cfg.inbox(item["inbox"])
    if not box:
        return APPROVED, f"held: {item['inbox']} isn't in coldhunt.yaml inboxes"
    if not google.is_connected(box.address):
        return APPROVED, f"held: {box.address} isn't connected (coldhunt connect {box.address})"
    if item["step"] == 1:
        cap = min(box.daily_cap, 20) if box.tier == "tier1" else box.daily_cap
        if await store.first_emails_today(box.address, sent_only=True) >= cap:
            return APPROVED, f"held: {box.address} reached today's cap ({cap})"
    return None


async def drain(ctx, args=None) -> None:
    store, cfg = ctx.store, ctx.cfg
    items = [i for i in await store.outbox(APPROVED) if i["send_at"] <= now_iso()]
    if not items:
        return
    if not in_window(cfg):
        ctx.say(f"{len(items)} approved email(s) wait for the send window "
                f"({cfg.sending.window.start}-{cfg.sending.window.end} {cfg.identity.timezone})")
        return
    sent = 0
    accounts: dict[str, google.Account] = {}
    for item in sorted(items, key=lambda i: (i["step"] != 1, i["created_at"])):
        if sent >= cfg.sending.max_per_run:
            break
        contact = await store.get_contact(item["contact_id"])
        verdict = await check(ctx, item, contact)
        if verdict:
            status, reason = verdict
            if ctx.dry_run:
                ctx.say(f"{item['to_email']} step {item['step']}: {reason}")
            else:
                await store.update("outbox", item["id"], status=status, error=reason)
                if status != APPROVED:
                    ctx.say(f"{item['to_email']} step {item['step']}: {reason}")
            continue
        if ctx.dry_run:
            ctx.say(f"would send step {item['step']} to {item['to_email']} from {item['inbox']}")
            continue
        if not await store.claim(item["id"]):
            continue
        acct = accounts.setdefault(item["inbox"], google.Account(item["inbox"], ctx.keys))
        try:
            result = await google.send(acct, to=item["to_email"], subject=item["subject"], body=item["body"],
                                       sender_name=cfg.identity.name, thread_id=item["thread_id"],
                                       in_reply_to=item["in_reply_to"])
        except Exception as e:      # it may have gone out: never retry blindly
            await store.update("outbox", item["id"], status=FAILED, error=f"send error, check Sent: {e}"[:300])
            ctx.say(f"send to {item['to_email']} failed: {e}")
            continue
        stamp = now_iso()
        await store.update("outbox", item["id"], status=DONE, sent_at=stamp, thread_id=result.thread_id,
                           message_id=result.message_id, error="")
        fields = {"last_sent_at": stamp, "thread_id": result.thread_id, "last_message_id": result.message_id,
                  "inbox": item["inbox"]}
        if item["step"] == 1:
            fields["first_sent_at"] = stamp
        await store.transition("contact", contact["id"], WAITING_FOR[item["step"]][1], agent="sender",
                               detail=f"email {item['step']} sent from {item['inbox']}", **fields)
        sent += 1
        ctx.say(f"sent email {item['step']} to {item['to_email']} from {item['inbox']}")
