"""Telegram: drafts come to your phone with buttons, and coldhunt tells you
when your Mac has to be awake for a send window.

- ``coldhunt telegram link``: send /start to your bot once; that chat becomes
  the only one coldhunt listens to or writes to. Every other chat is ignored.
- Each email waiting for approval arrives as one message with buttons:
  Approve / Redraft (reject this draft, write a new one) / Skip company
  (reject it and never email this contact again).
- When approved emails wait for a send window, you get one message saying when
  to have the Mac open, and a reminder when the window is close (if coldhunt is
  running then). After a send, a short report.
- Approved emails and every email that goes out are shown in full, exactly
  as sent, so you never need Gmail to see what went where.
- /status, /drafts, /approved in the chat.

The bot token lives in .env (TELEGRAM_BOT_TOKEN), never in coldhunt.yaml.
Nothing is sent to Telegram on a dry run.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from coldhunt import lint, sender
from coldhunt.db import APPROVED, CANCELLED, DONE, PENDING_REVIEW

logger = logging.getLogger("coldhunt.telegram")
API = "https://api.telegram.org/bot{token}/{method}"
CHAT_KEY, OFFSET_KEY = "tg_chat", "tg_offset"
MAX_TEXT = 3900


def enabled(ctx) -> bool:
    return bool(ctx.cfg.telegram.enabled and ctx.keys.telegram)


async def call(token: str, method: str, timeout: float = 30, **params) -> dict | list | None:
    try:
        async with httpx.AsyncClient(timeout=timeout + 10) as c:
            r = await c.post(API.format(token=token, method=method), json=params)
        data = r.json()
    except (httpx.HTTPError, ValueError) as e:
        logger.warning(f"telegram {method} failed: {type(e).__name__}")
        return None
    if not data.get("ok"):
        logger.warning(f"telegram {method}: {str(data.get('description'))[:120]}")
        return None
    return data.get("result")


async def chat(ctx) -> str:
    return str(ctx.cfg.telegram.chat_id or await ctx.store.get_setting(CHAT_KEY, ""))


async def send(ctx, text: str, buttons: list[list[dict]] | None = None, reply_to: int | None = None) -> dict | None:
    cid = await chat(ctx)
    if not enabled(ctx) or not cid or ctx.dry_run:
        return None
    params = {"chat_id": cid, "text": text[:MAX_TEXT], "disable_web_page_preview": True}
    if reply_to:
        params["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
    if buttons:
        params["reply_markup"] = {"inline_keyboard": buttons}
    return await call(ctx.keys.telegram, "sendMessage", **params)


# ── drafts ──

def full_signed(item: dict, cfg) -> tuple[str, int]:
    """The whole email exactly as it will go out (sign-off and signature included), and its word count."""
    bare = lint.without_sign_off(item["body"], cfg.identity.first_name, cfg.writer.signature)
    return lint.with_sign_off(bare, cfg.identity.first_name, cfg.writer.signature), lint.word_count(bare)


def draft_text(item: dict, contact: dict | None, role: dict | None, cfg, title: str = "") -> str:
    body, words = full_signed(item, cfg)
    who = f"{contact['first_name']} {contact['last_name']}, {contact['title']}" if contact else item["to_email"]
    title = title or f"✉️ Email {item['step']} for approval"
    head = (f"{title}\n{(role or {}).get('company', '')}: {who}\n"
            f"From: {item['inbox']}\nTo: {item['to_email']}\nSubject: {item['subject']}\n({words} words)")
    flag = f"\n\n⚠️ {item['error']}" if item.get("error") else ""
    return f"{head}{flag}\n━━━━━━━━━━\n{body}"


async def _describe(ctx, item: dict, title: str = "") -> str:
    contact = await ctx.store.get_contact(item["contact_id"])
    role = await ctx.store.get_role(contact["role_id"]) if contact else None
    return draft_text(item, contact, role, ctx.cfg, title)


def pull_back_button(outbox_id: str) -> list[list[dict]]:
    return [[{"text": "↩️ Pull back (redraft)", "callback_data": f"re:{outbox_id}"},
             {"text": "🚫 Skip company", "callback_data": f"no:{outbox_id}"}]]


def draft_buttons(outbox_id: str) -> list[list[dict]]:
    return [[{"text": "✅ Approve", "callback_data": f"ok:{outbox_id}"},
             {"text": "✍️ Redraft", "callback_data": f"re:{outbox_id}"},
             {"text": "🚫 Skip company", "callback_data": f"no:{outbox_id}"}]]


async def notify_drafts(ctx) -> int:
    """Each email waiting for approval, sent once."""
    if not enabled(ctx) or not await chat(ctx):
        return 0
    store, sent = ctx.store, 0
    for item in await store.outbox(PENDING_REVIEW):
        key = f"tg_draft:{item['id']}:{item['updated_at']}"
        if await store.get_setting(key):
            continue
        if await send(ctx, await _describe(ctx, item), draft_buttons(item["id"])):
            await store.set_setting(key, "1")
            sent += 1
    return sent


async def show_approved(ctx) -> int:
    """Every approved email in full, with a button to pull it back before it goes."""
    n = 0
    for item in await ctx.store.outbox(APPROVED):
        if await send(ctx, await _describe(ctx, item, "✅ Approved, goes out in the next send window"),
                      pull_back_button(item["id"])):
            n += 1
    return n


async def _confirm(ctx, label: str, outbox_id: str) -> str:
    """The line the bot replies with after a tap: what happened, to whom, and when it goes."""
    item = await ctx.store.one("SELECT * FROM outbox WHERE id = ?", (outbox_id,))
    if not item:
        return label
    contact = await ctx.store.get_contact(item["contact_id"])
    role = await ctx.store.get_role(contact["role_id"]) if contact else None
    who = f"{(role or {}).get('company', '')}: {item['to_email']}"
    if label.startswith("✅"):
        if sender.in_window(ctx.cfg):
            when = "It goes out within a minute (send window is open)."
        else:
            start, end = next_window(ctx.cfg)
            when = f"It goes out {start:%a %d %b}, {start:%H:%M}-{end:%H:%M}. Keep the Mac awake with coldhunt running."
        return f"{label}. {who}\n{when}"
    return f"{label}. {who}"


async def _act(ctx, action: str, outbox_id: str) -> str:
    store = ctx.store
    if action == "ok":
        return "✅ Approved" if await store.approve(outbox_id) else "Already handled"
    if not await store.reject(outbox_id):
        return "Already handled"
    if action == "no":
        item = await store.one("SELECT contact_id FROM outbox WHERE id = ?", (outbox_id,))
        if item:
            await store.transition("contact", item["contact_id"], CANCELLED, agent="you", detail="skipped on Telegram")
        return "🚫 Skipped this company"
    return "✍️ Rejected; a new draft comes next run"


# ── incoming ──

async def handle_updates(ctx, timeout: int = 0) -> int:
    """Read button presses and commands from your chat. Returns how many emails were approved."""
    if not enabled(ctx) or ctx.dry_run:
        return 0
    cid, store, token = await chat(ctx), ctx.store, ctx.keys.telegram
    if not cid:                 # not linked yet: leave /start for `coldhunt telegram link`
        return 0
    offset = int(await store.get_setting(OFFSET_KEY, "0") or 0)
    updates = await call(token, "getUpdates", timeout=timeout, offset=offset,
                         allowed_updates=["message", "callback_query"]) or []
    approved = 0
    for u in updates:
        await store.set_setting(OFFSET_KEY, str(u["update_id"] + 1))
        cb, msg = u.get("callback_query"), u.get("message")
        if cb:
            from_chat = str(((cb.get("message") or {}).get("chat") or {}).get("id", ""))
            if not cid or from_chat != cid:
                continue
            action, _, oid = str(cb.get("data") or "").partition(":")
            m = cb.get("message") or {}
            await call(token, "answerCallbackQuery", callback_query_id=cb["id"])   # stop the spinner first
            if action not in ("ok", "re", "no") or not oid:
                continue
            label = await _act(ctx, action, oid)
            approved += label.startswith("✅")
            await call(token, "editMessageReplyMarkup", chat_id=cid, message_id=m.get("message_id"),
                       reply_markup={"inline_keyboard": [[{"text": label, "callback_data": "done"}]]})
            await send(ctx, await _confirm(ctx, label, oid), reply_to=m.get("message_id"))
        elif msg and str((msg.get("chat") or {}).get("id", "")) == cid:
            text = (msg.get("text") or "").strip().lower()
            if text.startswith("/status"):
                await send(ctx, await status_text(ctx))
            elif text.startswith("/drafts"):
                for item in await store.outbox(PENDING_REVIEW):
                    await send(ctx, await _describe(ctx, item), draft_buttons(item["id"]))
            elif text.startswith("/approved"):
                if not await show_approved(ctx):
                    await send(ctx, "Nothing approved is waiting.")
    return approved


async def link(ctx, wait_s: int = 180) -> str:
    """Wait for /start in a chat with the bot and remember that chat."""
    if not ctx.keys.telegram:
        return "Put TELEGRAM_BOT_TOKEN in .env first (from @BotFather)."
    me = await call(ctx.keys.telegram, "getMe") or {}
    print(f"  Open Telegram, find @{me.get('username', 'your bot')} and send it /start (waiting {wait_s}s)...")
    offset = int(await ctx.store.get_setting(OFFSET_KEY, "0") or 0)
    deadline = datetime.now().timestamp() + wait_s
    while datetime.now().timestamp() < deadline:
        for u in await call(ctx.keys.telegram, "getUpdates", timeout=25, offset=offset,
                            allowed_updates=["message"]) or []:
            offset = u["update_id"] + 1
            await ctx.store.set_setting(OFFSET_KEY, str(offset))
            msg = u.get("message") or {}
            if (msg.get("text") or "").strip().startswith("/start") and (msg.get("chat") or {}).get("type") == "private":
                cid = str(msg["chat"]["id"])
                await ctx.store.set_setting(CHAT_KEY, cid)
                await call(ctx.keys.telegram, "sendMessage", chat_id=cid,
                           text="✅ coldhunt is linked. Drafts for approval and send-window reminders will come here.")
                return f"Linked to {msg['chat'].get('first_name', 'your')} chat."
    return "No /start arrived; run `coldhunt telegram link` again."


# ── send windows ──

def next_window(cfg, now: datetime | None = None) -> tuple[datetime, datetime]:
    """(start, end) of the window you're in, or the next one."""
    tz = ZoneInfo(cfg.identity.timezone)
    now = now or datetime.now(tz)
    w = cfg.sending.window
    start_t, end_t = (datetime.strptime(x, "%H:%M").time() for x in (w.start, w.end))
    for d in range(0, 15):
        day = (now + timedelta(days=d)).date()
        probe = datetime.combine(day, start_t, tz)
        if not sender.in_window(cfg, probe):
            continue
        start, end = probe, datetime.combine(day, end_t, tz)
        if end > now:
            return start, end
    return now, now


async def status_text(ctx) -> str:
    store = ctx.store
    pending, approved = await store.outbox(PENDING_REVIEW), await store.outbox(APPROVED)
    start, end = next_window(ctx.cfg)
    lines = [f"📬 {len(pending)} waiting for your approval, {len(approved)} approved and waiting to send.",
             f"🕘 Next send window: {start:%a %d %b %H:%M}-{end:%H:%M} {ctx.cfg.identity.timezone}"]
    for i in approved[:10]:
        lines.append(f"  • {i['to_email']}: {i['subject']}")
    return "\n".join(lines)


async def remind(ctx, now: datetime | None = None) -> None:
    """Tell you when the Mac must be awake: once when emails start waiting for a window, again
    within ``remind_hours_before`` of it (if coldhunt is running then)."""
    if not enabled(ctx) or ctx.dry_run or not await chat(ctx):
        return
    cfg, store = ctx.cfg, ctx.store
    now = now or datetime.now(ZoneInfo(cfg.identity.timezone))
    waiting = await store.outbox(APPROVED)
    if not waiting or sender.in_window(cfg, now):
        return
    start, end = next_window(cfg, now)
    when = f"{start:%A %d %b}, {start:%H:%M}-{end:%H:%M} IST" if cfg.identity.timezone == "Asia/Kolkata" \
        else f"{start:%A %d %b}, {start:%H:%M}-{end:%H:%M} {cfg.identity.timezone}"
    plan_key, soon_key = f"tg_plan:{start.isoformat()}", f"tg_soon:{start.isoformat()}"
    open_line = (f"💻 Open your Mac and keep coldhunt running on {when}: "
                 f"{len(waiting)} approved email(s) go out then.\n"
                 "Run: cd ~/Desktop/coldhunt-home && caffeinate -i ~/Desktop/coldhunt/.venv/bin/coldhunt daemon")
    if not await store.get_setting(plan_key):
        if await send(ctx, open_line):
            await store.set_setting(plan_key, "1")
    elif start - now <= timedelta(hours=cfg.telegram.remind_hours_before) and not await store.get_setting(soon_key):
        if await send(ctx, "⏰ Reminder. " + open_line):
            await store.set_setting(soon_key, "1")


async def report_sent(ctx, since: str) -> int:
    """Each email sent since ``since``, in full, so you can read what went out without Gmail."""
    rows = await ctx.store.rows("SELECT * FROM outbox WHERE status = ? AND sent_at >= ? ORDER BY sent_at",
                                (DONE, since))
    for item in rows:
        await send(ctx, await _describe(ctx, item, f"🚀 Sent at {item['sent_at'][11:16]} UTC"))
    return len(rows)
