"""One SQLite database, and the strict state machine every agent moves through.

A role (one company's posting) and a contact (one person there) each carry a
``state``. Moves happen only through ``transition``, which updates a row only
while it is still in a state the move is allowed from, so a scheduled run and
a manual command can never move the same row twice. Every move is logged.
"""

from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import aiosqlite

# ── Role states ──
DISCOVERED = "DISCOVERED"
JD_QUALIFIED = "JD_QUALIFIED"
SKIPPED = "SKIPPED"
CONTACTS_FOUND = "CONTACTS_FOUND"
NO_CONTACTS = "NO_CONTACTS"
CLOSED = "CLOSED"

ROLE_TRANSITIONS: dict[str, set[str]] = {
    DISCOVERED: {JD_QUALIFIED, SKIPPED},
    JD_QUALIFIED: {CONTACTS_FOUND, NO_CONTACTS, CLOSED},
    NO_CONTACTS: {CONTACTS_FOUND, CLOSED},
    CONTACTS_FOUND: {CLOSED},
    SKIPPED: set(),
    CLOSED: set(),
}

# ── Contact states ──
CONTACT_VERIFIED = "CONTACT_VERIFIED"
RESUME_READY = "RESUME_READY"
NEEDS_REVIEW = "NEEDS_REVIEW"
QUEUED = "QUEUED"
SENT = "SENT"
FU1_QUEUED = "FU1_QUEUED"
FU1_SENT = "FU1_SENT"
FU2_QUEUED = "FU2_QUEUED"
FU2_SENT = "FU2_SENT"
EXHAUSTED = "EXHAUSTED"
OOO_PAUSED = "OOO_PAUSED"
REPLIED = "REPLIED"
CANCELLED = "CANCELLED"

_AFTER_SEND = {REPLIED, OOO_PAUSED, CANCELLED}
CONTACT_TRANSITIONS: dict[str, set[str]] = {
    CONTACT_VERIFIED: {RESUME_READY, NEEDS_REVIEW, CANCELLED, REPLIED},
    NEEDS_REVIEW: {RESUME_READY, CANCELLED, REPLIED},
    RESUME_READY: {QUEUED, NEEDS_REVIEW, CANCELLED, REPLIED},
    QUEUED: {SENT, RESUME_READY, CANCELLED, REPLIED},        # RESUME_READY: draft rejected
    SENT: {FU1_QUEUED} | _AFTER_SEND,
    FU1_QUEUED: {FU1_SENT, EXHAUSTED} | _AFTER_SEND,          # EXHAUSTED: follow-up rejected
    FU1_SENT: {FU2_QUEUED} | _AFTER_SEND,
    FU2_QUEUED: {FU2_SENT, EXHAUSTED} | _AFTER_SEND,
    FU2_SENT: {EXHAUSTED} | _AFTER_SEND,
    OOO_PAUSED: {SENT, FU1_SENT, FU2_SENT, REPLIED, CANCELLED},
    EXHAUSTED: {REPLIED},
    REPLIED: set(),
    CANCELLED: set(),
}
IN_FLIGHT = (QUEUED, SENT, FU1_QUEUED, FU1_SENT, FU2_QUEUED, FU2_SENT, OOO_PAUSED)
THREAD_STATES = (SENT, FU1_QUEUED, FU1_SENT, FU2_QUEUED, FU2_SENT, OOO_PAUSED, EXHAUSTED)

# ── Resume states ──
RESUME_PENDING = "PENDING"
RESUME_TRANSITIONS: dict[str, set[str]] = {
    RESUME_PENDING: {RESUME_READY, NEEDS_REVIEW},
    NEEDS_REVIEW: {RESUME_READY, RESUME_PENDING},
    RESUME_READY: {RESUME_PENDING},
}

# ── Outbox statuses ──
PENDING_REVIEW = "pending_review"
APPROVED = "approved"
SENDING = "sending"
DONE = "sent"
REJECTED = "rejected"
DROPPED = "cancelled"
FAILED = "failed"

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS roles (
    id TEXT PRIMARY KEY, company TEXT DEFAULT '', domain TEXT DEFAULT '', title TEXT DEFAULT '',
    location TEXT DEFAULT '', remote INTEGER DEFAULT 0, employment TEXT DEFAULT 'unknown',
    jd_url TEXT NOT NULL UNIQUE, jd_text TEXT DEFAULT '', source TEXT DEFAULT '',
    signal TEXT DEFAULT '', signal_detail TEXT DEFAULT '', posted TEXT DEFAULT '',
    fit_score INTEGER DEFAULT 0, fit_reasons TEXT DEFAULT '[]', tier TEXT DEFAULT 'tier2',
    state TEXT DEFAULT 'DISCOVERED', created_at TEXT, updated_at TEXT);
CREATE INDEX IF NOT EXISTS ix_roles_state ON roles(state);
CREATE INDEX IF NOT EXISTS ix_roles_domain ON roles(domain);

CREATE TABLE IF NOT EXISTS contacts (
    id TEXT PRIMARY KEY, role_id TEXT NOT NULL, domain TEXT DEFAULT '',
    priority INTEGER DEFAULT 1, unlocked INTEGER DEFAULT 1,
    first_name TEXT DEFAULT '', last_name TEXT DEFAULT '', title TEXT DEFAULT '',
    email TEXT NOT NULL UNIQUE, email_status TEXT DEFAULT '', source TEXT DEFAULT '',
    tier TEXT DEFAULT 'tier2', inbox TEXT DEFAULT '', angle TEXT DEFAULT '',
    thread_id TEXT DEFAULT '', last_message_id TEXT DEFAULT '',
    state TEXT DEFAULT 'CONTACT_VERIFIED', paused_from TEXT DEFAULT '',
    first_sent_at TEXT DEFAULT '', last_sent_at TEXT DEFAULT '', next_action_at TEXT DEFAULT '',
    reply_kind TEXT DEFAULT '', reply_snippet TEXT DEFAULT '', created_at TEXT, updated_at TEXT);
CREATE INDEX IF NOT EXISTS ix_contacts_state ON contacts(state);
CREATE INDEX IF NOT EXISTS ix_contacts_domain ON contacts(domain);

CREATE TABLE IF NOT EXISTS resumes (
    role_id TEXT PRIMARY KEY, state TEXT DEFAULT 'PENDING', jd_json TEXT DEFAULT '{}',
    tex_path TEXT DEFAULT '', pdf_path TEXT DEFAULT '', drive_file_id TEXT DEFAULT '',
    drive_link TEXT DEFAULT '', ats_score INTEGER DEFAULT 0, matched_keywords TEXT DEFAULT '[]',
    missing_keywords TEXT DEFAULT '[]', attempts INTEGER DEFAULT 0, report TEXT DEFAULT '{}',
    updated_at TEXT);

CREATE TABLE IF NOT EXISTS outbox (
    id TEXT PRIMARY KEY, contact_id TEXT NOT NULL, step INTEGER NOT NULL, inbox TEXT DEFAULT '',
    to_email TEXT NOT NULL, subject TEXT DEFAULT '', body TEXT DEFAULT '',
    status TEXT DEFAULT 'pending_review', approved_by TEXT DEFAULT '', error TEXT DEFAULT '',
    send_at TEXT DEFAULT '', sent_at TEXT DEFAULT '', thread_id TEXT DEFAULT '',
    message_id TEXT DEFAULT '', in_reply_to TEXT DEFAULT '', created_at TEXT, updated_at TEXT,
    UNIQUE(contact_id, step));
CREATE INDEX IF NOT EXISTS ix_outbox_status ON outbox(status, send_at);

CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY, ts TEXT NOT NULL, agent TEXT DEFAULT '', entity TEXT DEFAULT '',
    entity_id TEXT DEFAULT '', from_state TEXT DEFAULT '', to_state TEXT DEFAULT '',
    detail TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS suppressions (
    value TEXT PRIMARY KEY, reason TEXT DEFAULT '', created_at TEXT);
"""

_TABLES = {
    "role": ("roles", "id", ROLE_TRANSITIONS),
    "contact": ("contacts", "id", CONTACT_TRANSITIONS),
    "resume": ("resumes", "role_id", RESUME_TRANSITIONS),
}
_COLUMNS = {
    "roles": {"company", "domain", "title", "location", "remote", "employment", "jd_url", "jd_text",
              "source", "signal", "signal_detail", "posted", "fit_score", "fit_reasons", "tier"},
    "contacts": {"role_id", "domain", "priority", "unlocked", "first_name", "last_name", "title",
                 "email", "email_status", "source", "tier", "inbox", "angle", "thread_id",
                 "last_message_id", "paused_from", "first_sent_at", "last_sent_at",
                 "next_action_at", "reply_kind", "reply_snippet"},
    "resumes": {"jd_json", "tex_path", "pdf_path", "drive_file_id", "drive_link", "ats_score",
                "matched_keywords", "missing_keywords", "attempts", "report"},
    "outbox": {"inbox", "subject", "body", "status", "approved_by", "error", "send_at", "sent_at",
               "thread_id", "message_id", "in_reply_to"},
}


class TransitionError(RuntimeError):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")


def new_id() -> str:
    return uuid.uuid4().hex[:16]


def _enc(v):
    return json.dumps(v) if isinstance(v, (list, dict)) else v


class Store:
    def __init__(self, path):
        self.path = str(path)
        self._ready = False

    @asynccontextmanager
    async def connect(self):
        async with aiosqlite.connect(self.path, timeout=30) as db:
            db.row_factory = aiosqlite.Row
            yield db

    async def init(self) -> "Store":
        if not self._ready:
            async with self.connect() as db:
                await db.executescript(SCHEMA)
                await db.commit()
            self._ready = True
        return self

    async def rows(self, sql: str, args: tuple = ()) -> list[dict]:
        await self.init()
        async with self.connect() as db:
            async with db.execute(sql, args) as cur:
                return [dict(r) for r in await cur.fetchall()]

    async def one(self, sql: str, args: tuple = ()) -> dict | None:
        r = await self.rows(sql, args)
        return r[0] if r else None

    async def execute(self, sql: str, args: tuple = ()) -> int:
        await self.init()
        async with self.connect() as db:
            cur = await db.execute(sql, args)
            await db.commit()
            return cur.rowcount

    # ── events, settings, suppressions ──

    async def log(self, agent, entity, entity_id, from_state, to_state, detail="") -> None:
        await self.execute(
            "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (new_id(), now_iso(), agent, entity, entity_id, from_state, to_state, str(detail)[:500]))

    async def get_setting(self, key: str, default: str = "") -> str:
        r = await self.one("SELECT value FROM settings WHERE key = ?", (key,))
        return r["value"] if r else default

    async def set_setting(self, key: str, value: str) -> None:
        await self.execute("INSERT INTO settings VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = ?",
                           (key, value, value))

    async def suppress(self, value: str, reason: str) -> None:
        await self.execute("INSERT OR IGNORE INTO suppressions VALUES (?, ?, ?)",
                           (value.strip().lower(), reason, now_iso()))

    async def suppressed(self, email: str) -> str:
        email = email.strip().lower()
        domain = email.partition("@")[2]
        r = await self.one("SELECT reason FROM suppressions WHERE value IN (?, ?)", (email, domain))
        return r["reason"] if r else ""

    # ── state machine ──

    async def transition(self, entity: str, entity_id: str, to_state: str, *, agent: str,
                         detail: str = "", **fields) -> bool:
        table, key, graph = _TABLES[entity]
        sources = [s for s, targets in graph.items() if to_state in targets]
        if not sources:
            raise TransitionError(f"no {entity} state leads to {to_state}")
        current = await self.one(f"SELECT state FROM {table} WHERE {key} = ?", (entity_id,))
        if current is None or current["state"] not in sources:
            return False
        sets, args = self._sets(table, fields)
        marks = ",".join("?" for _ in sources)
        changed = await self.execute(
            f"UPDATE {table} SET state = ?, updated_at = ?{sets} WHERE {key} = ? AND state IN ({marks})",
            (to_state, now_iso(), *args, entity_id, *sources))
        if changed:
            await self.log(agent, entity, entity_id, current["state"], to_state, detail)
        return bool(changed)

    @staticmethod
    def _sets(table: str, fields: dict) -> tuple[str, list]:
        bad = set(fields) - _COLUMNS[table]
        if bad:
            raise ValueError(f"unknown {table} columns: {sorted(bad)}")
        return "".join(f", {k} = ?" for k in fields), [_enc(v) for v in fields.values()]

    async def update(self, entity: str, entity_id: str, **fields) -> None:
        table, key, _ = _TABLES[entity] if entity in _TABLES else ("outbox", "id", None)
        if fields:
            sets, args = self._sets(table, fields)
            await self.execute(f"UPDATE {table} SET updated_at = ?{sets} WHERE {key} = ?",
                               (now_iso(), *args, entity_id))

    async def _insert(self, table: str, row: dict, *, key="id") -> str | None:
        bad = set(row) - _COLUMNS[table] - {"state"}
        if bad:
            raise ValueError(f"unknown {table} columns: {sorted(bad)}")
        rid = new_id()
        cols = [key, "created_at", "updated_at", *row]
        vals = [rid, now_iso(), now_iso(), *(_enc(v) for v in row.values())]
        changed = await self.execute(
            f"INSERT OR IGNORE INTO {table} ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
            tuple(vals))
        return rid if changed else None

    # ── roles ──

    async def add_role(self, **row) -> str | None:
        row.setdefault("state", DISCOVERED)
        rid = await self._insert("roles", row)
        if rid:
            await self.log("scraper", "role", rid, "", row["state"], row.get("title", ""))
        return rid

    async def role_known(self, jd_url: str) -> bool:
        return await self.one("SELECT 1 AS x FROM roles WHERE jd_url = ?", (jd_url,)) is not None

    async def get_role(self, role_id: str) -> dict | None:
        return await self.one("SELECT * FROM roles WHERE id = ?", (role_id,))

    async def roles_in(self, *states: str, limit: int = 100) -> list[dict]:
        marks = ",".join("?" for _ in states)
        return await self.rows(f"SELECT * FROM roles WHERE state IN ({marks}) "
                               "ORDER BY fit_score DESC, created_at LIMIT ?", (*states, limit))

    # ── contacts ──

    async def add_contact(self, **row) -> str | None:
        row.setdefault("state", CONTACT_VERIFIED)
        row["email"] = row["email"].strip().lower()
        cid = await self._insert("contacts", row)
        if cid:
            await self.log("contacts", "contact", cid, "", row["state"], f"P{row.get('priority', 1)}")
        return cid

    async def get_contact(self, cid: str) -> dict | None:
        return await self.one("SELECT * FROM contacts WHERE id = ?", (cid,))

    async def contacts_in(self, *states: str, unlocked_only: bool = False, limit: int = 300) -> list[dict]:
        marks = ",".join("?" for _ in states)
        extra = " AND unlocked = 1" if unlocked_only else ""
        return await self.rows(f"SELECT * FROM contacts WHERE state IN ({marks}){extra} "
                               "ORDER BY priority, created_at LIMIT ?", (*states, limit))

    async def contacts_for_role(self, role_id: str) -> list[dict]:
        return await self.rows("SELECT * FROM contacts WHERE role_id = ? ORDER BY priority", (role_id,))

    async def contacts_for_domain(self, domain: str) -> list[dict]:
        return await self.rows("SELECT * FROM contacts WHERE domain = ? ORDER BY priority", (domain,))

    async def company_in_flight(self, domain: str, *, except_contact: str = "") -> dict | None:
        marks = ",".join("?" for _ in IN_FLIGHT)
        return await self.one(f"SELECT * FROM contacts WHERE domain = ? AND id != ? AND state IN ({marks})",
                              (domain, except_contact, *IN_FLIGHT))

    async def company_replied(self, domain: str) -> bool:
        return await self.one("SELECT 1 AS x FROM contacts WHERE domain = ? AND state = ?",
                              (domain, REPLIED)) is not None

    # ── resumes ──

    async def ensure_resume(self, role_id: str) -> dict:
        await self.execute("INSERT OR IGNORE INTO resumes (role_id, state, updated_at) VALUES (?, ?, ?)",
                           (role_id, RESUME_PENDING, now_iso()))
        return await self.get_resume(role_id)

    async def get_resume(self, role_id: str) -> dict | None:
        r = await self.one("SELECT * FROM resumes WHERE role_id = ?", (role_id,))
        if r:
            for k, empty in (("matched_keywords", []), ("missing_keywords", []), ("jd_json", {}), ("report", {})):
                try:
                    r[k] = json.loads(r.get(k) or json.dumps(empty))
                except json.JSONDecodeError:
                    r[k] = empty
        return r

    # ── outbox ──

    async def queue_email(self, *, contact_id: str, step: int, inbox: str, to_email: str, subject: str,
                          body: str, approved: bool, thread_id: str = "", in_reply_to: str = "") -> str | None:
        """Queue one email. A (contact, step) slot that exists but was
        cancelled or rejected is reused; a live one is never duplicated."""
        old = await self.one("SELECT * FROM outbox WHERE contact_id = ? AND step = ?", (contact_id, step))
        status = APPROVED if approved else PENDING_REVIEW
        fields = dict(inbox=inbox, subject=subject, body=body, status=status,
                      approved_by="auto" if approved else "", error="", send_at=now_iso(),
                      thread_id=thread_id, in_reply_to=in_reply_to)
        if old:
            if old["status"] not in (DROPPED, REJECTED, FAILED):
                return None
            await self.update("outbox", old["id"], **fields)
            return old["id"]
        oid = new_id()
        await self.execute(
            "INSERT INTO outbox (id, contact_id, step, inbox, to_email, subject, body, status, approved_by,"
            " send_at, thread_id, in_reply_to, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (oid, contact_id, step, inbox, to_email.lower(), subject, body, status, fields["approved_by"],
             fields["send_at"], thread_id, in_reply_to, now_iso(), now_iso()))
        return oid

    async def outbox_step(self, contact_id: str, step: int) -> dict | None:
        return await self.one("SELECT * FROM outbox WHERE contact_id = ? AND step = ?", (contact_id, step))

    async def outbox(self, *statuses: str, limit: int = 200) -> list[dict]:
        if statuses:
            marks = ",".join("?" for _ in statuses)
            return await self.rows(f"SELECT * FROM outbox WHERE status IN ({marks}) ORDER BY created_at LIMIT ?",
                                   (*statuses, limit))
        return await self.rows("SELECT * FROM outbox ORDER BY created_at DESC LIMIT ?", (limit,))

    async def approve(self, outbox_id: str) -> bool:
        return bool(await self.execute(
            "UPDATE outbox SET status = ?, approved_by = 'you', error = '', updated_at = ? "
            "WHERE id = ? AND status = ?", (APPROVED, now_iso(), outbox_id, PENDING_REVIEW)))

    async def reject(self, outbox_id: str) -> bool:
        return bool(await self.execute(
            "UPDATE outbox SET status = ?, updated_at = ? WHERE id = ? AND status IN (?, ?)",
            (REJECTED, now_iso(), outbox_id, PENDING_REVIEW, APPROVED)))

    async def edit(self, outbox_id: str, subject: str, body: str) -> bool:
        """An edit sends the email back for approval."""
        return bool(await self.execute(
            "UPDATE outbox SET subject = ?, body = ?, status = ?, approved_by = '', error = '', updated_at = ? "
            "WHERE id = ? AND status IN (?, ?)",
            (subject, body, PENDING_REVIEW, now_iso(), outbox_id, PENDING_REVIEW, APPROVED)))

    async def cancel_pending_for(self, contact_id: str, reason: str) -> int:
        return await self.execute(
            "UPDATE outbox SET status = ?, error = ?, updated_at = ? WHERE contact_id = ? AND status IN (?, ?)",
            (DROPPED, reason[:200], now_iso(), contact_id, PENDING_REVIEW, APPROVED))

    async def claim(self, outbox_id: str) -> bool:
        return bool(await self.execute(
            "UPDATE outbox SET status = ?, updated_at = ? WHERE id = ? AND status = ?",
            (SENDING, now_iso(), outbox_id, APPROVED)))

    async def first_emails_today(self, inbox: str, *, sent_only: bool = False) -> int:
        day = datetime.now(timezone.utc).date().isoformat()
        if sent_only:
            r = await self.one("SELECT COUNT(*) AS n FROM outbox WHERE step = 1 AND inbox = ? AND status = ? "
                               "AND substr(sent_at, 1, 10) = ?", (inbox, DONE, day))
        else:
            r = await self.one("SELECT COUNT(*) AS n FROM outbox WHERE step = 1 AND inbox = ? "
                               "AND status IN (?, ?, ?, ?) AND substr(created_at, 1, 10) = ?",
                               (inbox, PENDING_REVIEW, APPROVED, SENDING, DONE, day))
        return int(r["n"]) if r else 0

    # ── reporting ──

    async def counts(self) -> dict:
        out = {}
        for name, table in (("roles", "roles"), ("contacts", "contacts"), ("resumes", "resumes")):
            out[name] = {r["state"]: r["n"] for r in await self.rows(
                f"SELECT state, COUNT(*) AS n FROM {table} GROUP BY state")}
        out["outbox"] = {r["status"]: r["n"] for r in await self.rows(
            "SELECT status, COUNT(*) AS n FROM outbox GROUP BY status")}
        return out

    async def recent_events(self, limit: int = 50) -> list[dict]:
        return await self.rows("SELECT * FROM events ORDER BY ts DESC LIMIT ?", (limit,))
