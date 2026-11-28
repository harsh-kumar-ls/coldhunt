"""Tiered inbox routing. tier1 contacts (fit >= tier1_min_score) start from
the tier1 inbox (your primary address, a hard daily cap), tier2 from the
warmed-up tier2 inboxes, spread evenly. A thread's follow-ups always stay on
the inbox its first email left from."""

from __future__ import annotations


async def pick_inbox(store, cfg, tier: str) -> tuple[str | None, str]:
    """(inbox address, why). None: nothing can take a first email today."""
    boxes = [i for i in cfg.inboxes if i.tier == tier] or (
        [i for i in cfg.inboxes if i.tier == "tier1"] if tier == "tier2" else [])
    if not boxes:
        return None, f"no {tier} inbox in coldhunt.yaml"
    usage = []
    for box in boxes:
        cap = min(box.daily_cap, 20) if box.tier == "tier1" else box.daily_cap
        used = await store.first_emails_today(box.address)
        if used < cap:
            usage.append((used, box.address, cap))
    if not usage:
        return None, f"every {tier} inbox reached its daily cap"
    used, address, cap = sorted(usage)[0]
    return address, f"{address} ({used + 1}/{cap} today)"
