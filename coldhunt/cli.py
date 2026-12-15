"""coldhunt's command line. Run it from your home folder (or set COLDHUNT_HOME)."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time

from coldhunt import paths

AGENTS = {
    "scrape": ("coldhunt.agents.scraper", "run", "Agent 1: find funded, hiring startups and score their JDs"),
    "contacts": ("coldhunt.agents.contacts", "run", "Agent 2: find and verify founder / hiring manager / HR emails"),
    "resume": ("coldhunt.agents.resume", "run", "Agent 3: tailor a one-page resume per role, gate it on ATS score"),
    "write": ("coldhunt.agents.writer", "run", "Agent 4: write casual first emails into the outbox"),
    "followup": ("coldhunt.agents.followup", "run", "Agent 5: day 3/7 follow-ups and the day 10 pivot"),
    "replies": ("coldhunt.replies", "sync", "Read replies: stop on answers, pause on out-of-office"),
    "send": ("coldhunt.sender", "drain", "Send approved emails that pass every check"),
    "mailwatch": ("coldhunt.mailwatch", "run", "Watch your inboxes: interview invites and meetings to Telegram"),
}


def _run(fn, args, *, dry=None) -> int:
    from coldhunt.config import ConfigError
    from coldhunt.context import make_ctx
    from coldhunt.llm import LLMUnavailable

    async def go():
        ctx = await make_ctx(dry_run=bool(getattr(args, "dry_run", False)) if dry is None else dry)
        await fn(ctx, args)
        if not ctx.report:
            print("  Nothing to do.")
    try:
        asyncio.run(go())
    except (ConfigError, LLMUnavailable, RuntimeError) as e:
        print(f"  {e}")
        return 1
    return 0


def cmd_agent(args) -> int:
    import importlib
    module, func, _ = AGENTS[args.command]
    return _run(getattr(importlib.import_module(module), func), args)


def cmd_run(args) -> int:
    from coldhunt.pipeline import RunLock, run_all
    try:
        with RunLock():
            return _run(run_all, args)
    except RuntimeError as e:
        print(f"  {e}")
        return 1


def cmd_daemon(args) -> int:
    print(f"  coldhunt runs every {args.every} minutes. Ctrl-C to stop.")
    while True:
        started = time.time()
        subprocess.run([sys.executable, "-m", "coldhunt", "run"], check=False)
        _listen_until(started + args.every * 60)


def _listen_until(deadline: float) -> None:
    """Between runs: answer Telegram buttons within seconds, and send right away
    when you approve something inside a send window. Plain sleep without Telegram."""
    from coldhunt import sender, telegram
    from coldhunt.context import make_ctx
    from coldhunt.db import now_iso

    async def go():
        ctx = await make_ctx()
        if not telegram.enabled(ctx) or not await telegram.chat(ctx):
            return False
        while time.time() < deadline - 5:
            approved = await telegram.handle_updates(ctx, timeout=int(min(ctx.cfg.telegram.poll_seconds,
                                                                        max(1, deadline - time.time()))))
            if approved and sender.in_window(ctx.cfg):
                since = now_iso()
                await sender.drain(ctx)
                await telegram.report_sent(ctx, since)
        return True
    try:
        if asyncio.run(go()):
            return
    except Exception as e:      # never let Telegram stop the daemon
        logging.getLogger("coldhunt").warning(f"telegram listener: {e}")
    time.sleep(max(60, deadline - time.time()))


def cmd_telegram(args) -> int:
    from coldhunt import telegram

    async def fn(ctx, a):
        if a.action == "link":
            ctx.say(await telegram.link(ctx))
        elif a.action == "test":
            sent = await telegram.send(ctx, "👋 coldhunt test message.\n\n" + await telegram.status_text(ctx))
            ctx.say("Sent." if sent else "Not sent: check TELEGRAM_BOT_TOKEN and run `coldhunt telegram link`.")
        elif a.action == "drafts":
            ctx.say(f"{await telegram.notify_drafts(ctx)} new draft(s) sent")
            ctx.say(f"{await telegram.handle_updates(ctx)} approved from earlier taps")
        elif a.action == "approved":
            ctx.say(f"{await telegram.show_approved(ctx)} approved email(s) sent to Telegram in full")
    return _run(fn, args, dry=False)


def cmd_init(args) -> int:
    home = paths.home()
    src = paths.PACKAGE_DIR / "defaults"
    made = []
    for name, target in (("coldhunt.example.yaml", home / "coldhunt.yaml"), ("env.example", home / ".env")):
        if not target.exists() or args.force:
            shutil.copyfile(src / name, target)
            if target.name == ".env":
                os.chmod(target, 0o600)
            made.append(target.name)
    (home / "prompts").mkdir(exist_ok=True)
    for name in ("writer.md", "job_hunt.md", "email_examples.md"):
        target = home / "prompts" / name
        if not target.exists():
            shutil.copyfile(src / name, target)
            made.append(f"prompts/{name}")
    paths.data_dir()
    print("  Created: " + (", ".join(made) or "nothing (already set up)"))
    print("  Next: fill in coldhunt.yaml and .env, paste your own emails into prompts/email_examples.md,\n"
          "  then `coldhunt connect you@example.com --drive` and `coldhunt run --dry-run --scrape`.")
    return 0


def cmd_connect(args) -> int:
    from coldhunt import google
    from coldhunt.config import load_keys
    return 0 if google.sign_in(args.address, load_keys(), drive=args.drive, read_only=args.read_only) else 1


def cmd_outbox(args) -> int:
    from coldhunt.context import make_ctx

    async def go():
        ctx = await make_ctx()
        store = ctx.store
        if args.action == "list":
            for i in await store.outbox("pending_review", "approved", "failed"):
                c = await store.get_contact(i["contact_id"])
                print(f"  {i['id']}  {i['status']:<14} step {i['step']}  {i['to_email']:<32} "
                      f"{(c or {}).get('domain', '')}  \"{i['subject']}\"" + (f"\n      ↳ {i['error']}" if i["error"] else ""))
        elif args.action == "show":
            i = await store.one("SELECT * FROM outbox WHERE id = ?", (args.id,))
            print(f"\n  To: {i['to_email']}  From: {i['inbox']}\n  Subject: {i['subject']}\n\n{i['body']}\n" if i else "  Not found.")
        elif args.action == "approve":
            print("  Approved." if await store.approve(args.id) else "  Not waiting for approval.")
        elif args.action == "approve-all":
            n = sum([await store.approve(i["id"]) for i in await store.outbox("pending_review") if not i["error"]])
            print(f"  Approved {n}. (Ones flagged for an edit stay put.)")
        elif args.action == "reject":
            print("  Rejected." if await store.reject(args.id) else "  Can't reject that one.")
        elif args.action == "edit":
            i = await store.one("SELECT * FROM outbox WHERE id = ?", (args.id,))
            if not i:
                print("  Not found.")
                return
            with tempfile.NamedTemporaryFile("w+", suffix=".txt", delete=False) as f:
                f.write(f"{i['subject']}\n\n{i['body']}")
                path = f.name
            subprocess.run([os.environ.get("EDITOR", "nano"), path], check=False)
            subject, _, body = open(path, encoding="utf-8").read().partition("\n\n")
            os.unlink(path)
            print("  Saved; it waits for your approval again." if await store.edit(args.id, subject.strip(), body.strip())
                  else "  Can't edit that one.")
    asyncio.run(go())
    return 0


def cmd_status(args) -> int:
    from coldhunt.context import make_ctx

    async def go():
        ctx = await make_ctx()
        for group, m in (await ctx.store.counts()).items():
            print(f"  {group:<9} " + (", ".join(f"{k} {v}" for k, v in sorted(m.items())) or "none"))
        rows = await ctx.store.rows(
            "SELECT c.*, r.company, r.title AS role, s.ats_score FROM contacts c JOIN roles r ON r.id = c.role_id "
            "LEFT JOIN resumes s ON s.role_id = c.role_id ORDER BY c.updated_at DESC LIMIT 20")
        for r in rows:
            print(f"  {r['state']:<16} {r['tier']} P{r['priority']}  {r['company']} / {r['role']} → "
                  f"{r['first_name']} {r['last_name']} ({r['title']})  ATS {r['ats_score'] or '-'}")
    asyncio.run(go())
    return 0


def cmd_approve_resume(args) -> int:
    from coldhunt.agents.resume import approve

    async def fn(ctx, a):
        ctx.say(await approve(ctx, a.role_id))
    return _run(fn, args, dry=False)


def cmd_suppress(args) -> int:
    async def fn(ctx, a):
        await ctx.store.suppress(a.value, "manual")
        ctx.say(f"{a.value} will never be emailed")
    return _run(fn, args, dry=False)


def cmd_dashboard(args) -> int:
    from coldhunt.dashboard import serve
    return serve(port=args.port)


def main(argv=None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="coldhunt", description="Five agents for a startup job hunt.")
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("init", help="Create coldhunt.yaml, .env and prompts/ here")
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_init)
    s = sub.add_parser("telegram", help="Approve drafts from Telegram: link, test, drafts")
    s.add_argument("action", choices=["link", "test", "drafts", "approved"])
    s.set_defaults(func=cmd_telegram)
    s = sub.add_parser("connect", help="Sign in to a Gmail inbox (one time)")
    s.add_argument("address")
    s.add_argument("--drive", action="store_true", help="also allow the resume folder on Drive")
    s.add_argument("--read-only", action="store_true", help="only read mail (an inbox you watch, never send from)")
    s.set_defaults(func=cmd_connect)
    for name, (_, _, help_text) in AGENTS.items():
        s = sub.add_parser(name, help=help_text)
        s.add_argument("--dry-run", action="store_true", help="show what would happen; change nothing")
        if name == "contacts":
            s.add_argument("--retry", action="store_true", help="also retry roles that found no contact before")
        if name == "resume":
            s.add_argument("--retry", action="store_true", help="re-check or re-tailor NEEDS_REVIEW resumes")
        if name == "mailwatch":
            s.add_argument("--days", type=int, help="look back this many days instead of since the last check")
        s.set_defaults(func=cmd_agent)
    s = sub.add_parser("run", help="Everything, in order")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--scrape", action="store_true", help="discover now, even if it ran recently")
    s.set_defaults(func=cmd_run)
    s = sub.add_parser("daemon", help="Run everything every N minutes")
    s.add_argument("--every", type=int, default=30)
    s.set_defaults(func=cmd_daemon)
    s = sub.add_parser("outbox", help="Review emails: list, show, approve, approve-all, reject, edit")
    s.add_argument("action", choices=["list", "show", "approve", "approve-all", "reject", "edit"])
    s.add_argument("id", nargs="?", default="")
    s.set_defaults(func=cmd_outbox)
    s = sub.add_parser("status", help="The pipeline at a glance")
    s.set_defaults(func=cmd_status)
    s = sub.add_parser("approve-resume", help="Pass a NEEDS_REVIEW resume you fixed by hand")
    s.add_argument("role_id")
    s.set_defaults(func=cmd_approve_resume)
    s = sub.add_parser("suppress", help="Never email this address or domain")
    s.add_argument("value")
    s.set_defaults(func=cmd_suppress)
    s = sub.add_parser("dashboard", help="Local web view: outbox, ATS scores, resume previews")
    s.add_argument("--port", type=int, default=8765)
    s.set_defaults(func=cmd_dashboard)
    args = p.parse_args(argv)
    return args.func(args) or 0


if __name__ == "__main__":
    raise SystemExit(main())
