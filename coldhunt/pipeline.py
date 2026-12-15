"""One full run, in the order that keeps it safe: read replies first (so a
reply stops a company before anything new is written to it), then follow-ups,
discovery, contacts, resumes, first emails, and finally sending."""

from __future__ import annotations

import os
import time

from coldhunt import mailwatch, paths, replies, sender, telegram
from coldhunt.agents import contacts, followup, resume, scraper, writer
from coldhunt.db import now_iso


def _pidfile():
    return paths.data_dir() / "run.pid"


def running() -> bool:
    try:
        os.kill(int(_pidfile().read_text().strip()), 0)
        return True
    except (OSError, ValueError):
        return False


async def run_all(ctx, args=None) -> None:
    store = ctx.store
    force = bool(getattr(args, "scrape", False))
    await telegram.handle_updates(ctx)
    ctx.say("— replies —")
    await replies.sync(ctx, args)
    await mailwatch.run(ctx, args)
    ctx.say("— follow-ups —")
    await followup.run(ctx, args)
    last = float(await store.get_setting("last_scrape", "0") or 0)
    if force or time.time() - last > ctx.cfg.scrape_every_hours * 3600:
        ctx.say("— discovery —")
        await scraper.run(ctx, args)
        if not ctx.dry_run:
            await store.set_setting("last_scrape", str(time.time()))
    ctx.say("— contacts —")
    await contacts.run(ctx, args)
    ctx.say("— resumes —")
    await resume.run(ctx, args)
    ctx.say("— first emails —")
    await writer.run(ctx, args)
    n = await telegram.notify_drafts(ctx)
    if n:
        ctx.say(f"{n} draft(s) sent to Telegram for approval")
    ctx.say("— sending —")
    since = now_iso()
    await sender.drain(ctx, args)
    await telegram.report_sent(ctx, since)
    await telegram.remind(ctx)
    if not ctx.dry_run:
        await store.set_setting("last_run", now_iso())


class RunLock:
    def __enter__(self):
        if running():
            raise RuntimeError("another coldhunt run is going (data/run.pid)")
        _pidfile().write_text(str(os.getpid()))
        return self

    def __exit__(self, *exc):
        try:
            _pidfile().unlink()
        except OSError:
            pass
