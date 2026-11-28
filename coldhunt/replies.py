"""Reading replies in the threads coldhunt started, before anything else runs.

Each new message from someone else is one of:
- human: a real answer. The contact is REPLIED, everyone else at that company
  is cancelled, the role is closed. You answer them yourself.
- optout: "not interested", "stop", "unsubscribe". Same, and the address is
  never emailed again.
- ooo: an automatic out-of-office. The thread pauses for
  ``followup.ooo_pause_days`` and resumes; nothing is cancelled for good.
- bounce: the address doesn't exist. Cancelled and suppressed; if it was the
  founder or hiring manager, the HR contact is unlocked.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from coldhunt import google
from coldhunt.db import (CANCELLED, CLOSED, FU1_QUEUED, FU1_SENT, FU2_QUEUED, FU2_SENT, OOO_PAUSED, QUEUED,
                         REPLIED, SENT, THREAD_STATES)

_OOO = re.compile(r"\b(out of (the )?office|on (annual |paternity |maternity |sick )?leave|on vacation|"
                  r"away (from|until)|auto(matic)?[- ]?reply|currently travel+ing|limited access to (my )?email|"
                  r"will (be back|return)|back (in|on) (the )?office)\b", re.I)
_OPTOUT = re.compile(r"\b(unsubscribe|not interested|stop (emailing|contacting|sending)|remove me|"
                     r"take me off|do not (email|contact)|don't (email|contact)|no thanks)\b", re.I)
_BOUNCE_FROM = re.compile(r"mailer-daemon|postmaster|mail delivery", re.I)
_BOUNCE_SUBJ = re.compile(r"(delivery status notification|undeliver|delivery (has )?failed|returned mail|"
                          r"address not found)", re.I)


def classify(msg) -> str:
    h = msg.headers
    if _BOUNCE_FROM.search(msg.sender) or _BOUNCE_SUBJ.search(msg.subject):
        return "bounce"
    auto = h.get("auto-submitted", "no").lower() != "no" or "x-autoreply" in h or "x-autorespond" in h \
        or h.get("precedence", "").lower() in ("auto_reply", "bulk", "junk")
    first_lines = "\n".join(msg.text.strip().splitlines()[:12])
    if (auto or _OOO.search(msg.subject)) and _OOO.search(f"{msg.subject}\n{first_lines}"):
        return "ooo"
    if auto and not _OPTOUT.search(first_lines):
        return "ooo"
    if _OPTOUT.search(first_lines):
        return "optout"
    return "human"


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def stop_company(ctx, contact: dict, who: str) -> None:
    store = ctx.store
    for other in await store.contacts_for_domain(contact["domain"]):
        if other["id"] != contact["id"] and await store.transition("contact", other["id"], CANCELLED, agent="replies",
                                                                   detail=f"{who} at the company replied"):
            await store.cancel_pending_for(other["id"], f"{who} at the company replied")
    await store.transition("role", contact["role_id"], CLOSED, agent="replies", detail=f"{who} replied")


async def unlock_backup(ctx, contact: dict, why: str) -> None:
    """The founder/hiring manager won't answer: unlock the company's HR contact."""
    if contact["priority"] != 1 or await ctx.store.company_replied(contact["domain"]):
        return
    for other in await ctx.store.contacts_for_role(contact["role_id"]):
        if other["priority"] == 2 and not other["unlocked"] and other["state"] not in (CANCELLED, REPLIED):
            await ctx.store.update("contact", other["id"], unlocked=1)
            await ctx.store.log("followup", "contact", other["id"], other["state"], other["state"], f"pivot: {why}")
            ctx.say(f"{contact['domain']}: unlocked {other['first_name']} ({other['title']}): {why}")


async def apply(ctx, c: dict, kind: str, snippet: str) -> None:
    store, cfg = ctx.store, ctx.cfg
    name = f"{c['first_name']} {c['last_name']}"
    if kind == "ooo":
        if c["state"] == OOO_PAUSED:
            return
        paused_from = {QUEUED: SENT, FU1_QUEUED: SENT, FU2_QUEUED: FU1_SENT}.get(c["state"], c["state"])
        if paused_from not in (SENT, FU1_SENT, FU2_SENT):
            return
        back = _now() + timedelta(days=cfg.followup.ooo_pause_days)
        if await store.transition("contact", c["id"], OOO_PAUSED, agent="replies", detail=f"out of office until {back.date()}",
                                  paused_from=paused_from, next_action_at=back.isoformat(timespec="seconds"),
                                  reply_kind="ooo", reply_snippet=snippet):
            await store.cancel_pending_for(c["id"], "out of office")
            ctx.say(f"{name} at {c['domain']} is out of office: paused until {back.date()}")
        return
    if kind == "bounce":
        await store.suppress(c["email"], "bounced")
        if await store.transition("contact", c["id"], CANCELLED, agent="replies", detail="bounced",
                                  reply_kind="bounce", reply_snippet=snippet):
            await store.cancel_pending_for(c["id"], "bounced")
            ctx.say(f"{c['email']} bounced")
            await unlock_backup(ctx, c, "the first address bounced")
        return
    if kind == "optout":
        await store.suppress(c["email"], "asked not to be emailed")
    if await store.transition("contact", c["id"], REPLIED, agent="replies", detail=kind,
                              reply_kind=kind, reply_snippet=snippet):
        await store.cancel_pending_for(c["id"], f"they replied ({kind})")
        ctx.say(f"REPLY from {name} at {c['domain']} ({kind}): {snippet[:120]!r}")
    await stop_company(ctx, c, name)


async def sync(ctx, args=None) -> None:
    store = ctx.store
    contacts = [c for c in await store.contacts_in(*THREAD_STATES, QUEUED, FU1_QUEUED, FU2_QUEUED)
                if c["thread_id"] and c["inbox"]]
    accounts: dict[str, google.Account] = {}
    for c in contacts:
        acct = accounts.setdefault(c["inbox"], google.Account(c["inbox"], ctx.keys))
        try:
            messages = await google.thread_replies(acct, c["thread_id"])
        except google.GoogleError as e:
            ctx.say(f"can't read {c['inbox']}: {e}")
            continue
        seen_key = f"seen:{c['id']}"
        seen = int(await store.get_setting(seen_key, "0") or 0)
        for msg in sorted(messages, key=lambda m: m.internal_ms):
            if msg.internal_ms <= seen:
                continue
            kind = classify(msg)
            snippet = re.sub(r"\s+", " ", msg.text)[:300]
            if ctx.dry_run:
                ctx.say(f"would record a {kind} reply from {c['email']}")
                continue
            await store.set_setting(seen_key, str(msg.internal_ms))
            await apply(ctx, await store.get_contact(c["id"]), kind, snippet)
