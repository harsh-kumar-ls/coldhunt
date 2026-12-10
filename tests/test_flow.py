"""The pipeline end to end on a temporary database, with a fake model and a
fake Gmail: writer → approval → sender → replies → follow-ups → pivot."""

from datetime import datetime, timedelta, timezone

import pytest

from coldhunt import google, replies, sender
from coldhunt.agents import followup, resume, writer
from coldhunt.config import Config, Keys
from coldhunt.context import Ctx
from coldhunt.db import (CONTACT_VERIFIED, EXHAUSTED, FU1_QUEUED, FU1_SENT, FU2_QUEUED, FU2_SENT, JD_QUALIFIED,
                         OOO_PAUSED, QUEUED, RESUME_READY, SENT, Store)

REAL_IN_WINDOW = sender.in_window
LINK = "https://drive.google.com/file/d/abc123/view"
EMAIL1 = {"subject": "apm role at acme",
          "body": ("hey priya,\n\nsaw acme is hiring an apm to own onboarding. that's the part of b2b saas i like "
                   "most.\n\nat my internship i cut template authoring from 2 days to 15 minutes with an llm pipeline, "
                   f"and shipped a query layer filter to production.\n\nopen to a 15 min chat this week?\n\nresume: {LINK}")}
FU1 = {"body": ("priya, one more thing. your onboarding asks for company size before anything else, which usually "
                "costs signups. happy to share how we handled that at work.")}
FU2 = {"body": "priya, if this sits with someone else on the team, happy to be pointed there instead."}


class FakeLLM:
    def __init__(self, replies_):
        self.replies, self.prompts = list(replies_), []

    async def json(self, prompt, **kw):
        self.prompts.append(prompt)
        return self.replies.pop(0) if self.replies else None


class FakeGmail:
    def __init__(self):
        self.sent, self.inbox = [], {}

    async def send(self, account, **kw):
        self.sent.append(kw)
        n = len(self.sent)
        return google.Sent(gmail_id=f"g{n}", thread_id=kw.get("thread_id") or f"t{n}", message_id=f"<m{n}@x>")

    async def thread_replies(self, account, thread_id):
        return self.inbox.get(thread_id, [])


def ago(days):
    return (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)).isoformat(timespec="seconds")


@pytest.fixture
async def ctx(tmp_path, monkeypatch):
    cfg = Config(identity={"name": "Alex Doe", "first_name": "Alex"},
                 inboxes=[{"address": "me@example.com", "tier": "tier1"}], target_roles=["APM"])
    store = await Store(tmp_path / "t.db").init()
    gmail = FakeGmail()
    monkeypatch.setattr(google, "send", gmail.send)
    monkeypatch.setattr(google, "thread_replies", gmail.thread_replies)
    monkeypatch.setattr(google, "is_connected", lambda a: True)
    monkeypatch.setattr(sender, "in_window", lambda cfg, now=None: True)
    for mod in (writer, followup):
        monkeypatch.setattr(mod, "load_examples", lambda name: ["hey sam,\n\nshort example " * 3])
    async def no_blurb(d):
        return ""
    monkeypatch.setattr(writer, "product_blurb", no_blurb)
    monkeypatch.setattr(followup, "product_blurb", no_blurb)
    monkeypatch.setattr("coldhunt.resume.ats.extract", lambda p: (1, "resume text"))
    c = Ctx(cfg=cfg, keys=Keys(), store=store, llm=FakeLLM([]), verbose=False)
    c.gmail = gmail
    return c


async def seed(ctx, two=True):
    s = ctx.store
    role = await s.add_role(company="Acme", domain="acme.example", title="APM", jd_url="https://x/1",
                            jd_text="Own onboarding.", fit_score=90, tier="tier1", signal="hiring", state=JD_QUALIFIED)
    ids = []
    for prio, (first, title) in enumerate([("Priya", "Founder"), ("Ravi", "Recruiter")][: 2 if two else 1], 1):
        ids.append(await s.add_contact(role_id=role, domain="acme.example", priority=prio, unlocked=int(prio == 1),
                                       first_name=first, last_name="K", title=title, email=f"{first}@acme.example",
                                       email_status="verified", tier="tier1"))
    await s.ensure_resume(role)
    await s.transition("resume", role, RESUME_READY, agent="t", drive_link=LINK, pdf_path="/tmp/x.pdf")
    for cid in ids:
        await s.transition("contact", cid, RESUME_READY, agent="t")
    return role, ids


async def write_approve_send(ctx):
    await writer.run(ctx)
    for item in await ctx.store.outbox("pending_review"):
        await ctx.store.approve(item["id"])
    await sender.drain(ctx)


async def test_strict_state_machine(ctx):
    _, (p1, _) = await seed(ctx)
    assert not await ctx.store.transition("contact", p1, SENT, agent="t")
    assert await ctx.store.transition("contact", p1, QUEUED, agent="t")
    assert not await ctx.store.transition("contact", p1, QUEUED, agent="t")


async def test_write_approve_send_one_per_company(ctx):
    ctx.llm = FakeLLM([EMAIL1])
    _, (p1, p2) = await seed(ctx)
    await writer.run(ctx)
    assert (await ctx.store.get_contact(p2))["state"] == RESUME_READY        # P2 locked
    assert ctx.gmail.sent == []                                             # waits for approval
    await write_approve_send(ctx)
    c = await ctx.store.get_contact(p1)
    assert c["state"] == SENT and c["thread_id"] == "t1" and c["last_message_id"] == "<m1@x>"
    assert ctx.gmail.sent[0]["body"].endswith("\n\nAlex") and LINK in ctx.gmail.sent[0]["body"]


async def test_formal_draft_is_rewritten(ctx):
    ctx.llm = FakeLLM([{"subject": "Application", "body": "Dear Sir/Madam, I am writing to express my interest."}, EMAIL1])
    await seed(ctx)
    await writer.run(ctx)
    assert len(ctx.llm.prompts) == 2 and "BROKE THESE RULES" in ctx.llm.prompts[1]


async def test_no_examples_no_outreach(ctx, monkeypatch):
    monkeypatch.setattr(writer, "load_examples", lambda n: [])
    ctx.llm = FakeLLM([EMAIL1])
    await seed(ctx)
    await writer.run(ctx)
    assert await ctx.store.outbox() == []


async def test_hand_edit_with_formal_words_goes_back_to_review(ctx):
    ctx.llm = FakeLLM([EMAIL1])
    await seed(ctx)
    await writer.run(ctx)
    item = (await ctx.store.outbox("pending_review"))[0]
    await ctx.store.edit(item["id"], item["subject"], "Dear Sir, please find attached my resume. " + LINK + "\n\nAlex")
    await ctx.store.approve(item["id"])
    await sender.drain(ctx)
    row = await ctx.store.outbox_step(item["contact_id"], 1)
    assert row["status"] == "pending_review" and "formal" in row["error"] and ctx.gmail.sent == []


async def test_followups_thread_then_pivot(ctx):
    ctx.llm = FakeLLM([EMAIL1, FU1, FU2])
    _, (p1, p2) = await seed(ctx)
    await write_approve_send(ctx)
    await ctx.store.execute("UPDATE contacts SET first_sent_at = ? WHERE id = ?", (ago(4), p1))
    await followup.run(ctx)
    assert (await ctx.store.get_contact(p1))["state"] == FU1_QUEUED
    fu = await ctx.store.outbox_step(p1, 2)
    assert fu["status"] == "pending_review" and fu["thread_id"] == "t1" and fu["in_reply_to"] == "<m1@x>"
    await ctx.store.approve(fu["id"])
    await sender.drain(ctx)
    assert (await ctx.store.get_contact(p1))["state"] == FU1_SENT
    assert ctx.gmail.sent[1]["thread_id"] == "t1"
    await ctx.store.execute("UPDATE contacts SET first_sent_at = ? WHERE id = ?", (ago(8), p1))
    await followup.run(ctx)
    assert (await ctx.store.get_contact(p1))["state"] == FU2_QUEUED
    await ctx.store.approve((await ctx.store.outbox_step(p1, 3))["id"])
    await sender.drain(ctx)
    assert (await ctx.store.get_contact(p1))["state"] == FU2_SENT
    await ctx.store.execute("UPDATE contacts SET first_sent_at = ? WHERE id = ?", (ago(11), p1))
    await followup.run(ctx)
    assert (await ctx.store.get_contact(p1))["state"] == EXHAUSTED
    assert (await ctx.store.get_contact(p2))["unlocked"] == 1


async def test_ooo_pauses_and_resumes(ctx):
    ctx.llm = FakeLLM([EMAIL1, FU1])
    _, (p1, _) = await seed(ctx)
    await write_approve_send(ctx)
    ctx.gmail.inbox["t1"] = [google.Incoming(sender="Priya <priya@acme.example>", subject="Out of office",
                                             text="I am out of office until Monday.",
                                             headers={"auto-submitted": "auto-replied"}, internal_ms=5)]
    await replies.sync(ctx)
    c = await ctx.store.get_contact(p1)
    assert c["state"] == OOO_PAUSED
    await replies.sync(ctx)                                     # same message: no change
    await ctx.store.execute("UPDATE contacts SET next_action_at = ? WHERE id = ?", (ago(1), p1))
    await followup.run(ctx)
    assert (await ctx.store.get_contact(p1))["state"] == FU1_QUEUED


async def test_reply_stops_the_company(ctx):
    ctx.llm = FakeLLM([EMAIL1])
    role, (p1, p2) = await seed(ctx)
    await write_approve_send(ctx)
    ctx.gmail.inbox["t1"] = [google.Incoming(sender="Priya <priya@acme.example>", subject="Re: apm role at acme",
                                             text="Sure, free Thursday?", headers={}, internal_ms=9)]
    await replies.sync(ctx)
    assert (await ctx.store.get_contact(p1))["state"] == "REPLIED"
    assert (await ctx.store.get_contact(p2))["state"] == "CANCELLED"
    assert (await ctx.store.get_role(role))["state"] == "CLOSED"


async def test_bounce_suppresses_and_unlocks_backup(ctx):
    ctx.llm = FakeLLM([EMAIL1])
    _, (p1, p2) = await seed(ctx)
    await write_approve_send(ctx)
    ctx.gmail.inbox["t1"] = [google.Incoming(sender="Mail Delivery Subsystem <mailer-daemon@googlemail.com>",
                                             subject="Delivery Status Notification (Failure)", text="",
                                             headers={}, internal_ms=3)]
    await replies.sync(ctx)
    assert (await ctx.store.get_contact(p1))["state"] == "CANCELLED"
    assert await ctx.store.suppressed("priya@acme.example")
    assert (await ctx.store.get_contact(p2))["unlocked"] == 1


async def test_resume_retries_only_with_honest_keywords(ctx, monkeypatch, tmp_path):
    from coldhunt.resume import adapter, ats
    pdf = tmp_path / "cv.pdf"
    pdf.write_bytes(b"%PDF")
    calls = []

    async def fake_tailor(settings, **kw):
        calls.append(kw["feedback"])
        return adapter.Tailored(True, pdf_path=str(pdf))
    monkeypatch.setattr(adapter, "tailor", fake_tailor)
    monkeypatch.setattr(adapter, "profile_corpus", lambda s: "Tools: Jira, Amplitude")
    monkeypatch.setattr(ats, "check_pdf", lambda *a, **k: ats.AtsReport(
        score=70, passed=False, pages=1, matched=["SQL"], missing=["Amplitude", "Kubernetes"]))
    ctx.llm = FakeLLM([{"must_have_skills": ["SQL"], "tools": ["Amplitude", "Kubernetes"],
                        "preferred_skills": [], "core_responsibilities": []}])
    role = await ctx.store.add_role(company="Beta", domain="beta.example", title="APM", jd_url="https://x/2",
                                    jd_text="SQL", state=JD_QUALIFIED)
    cid = await ctx.store.add_contact(role_id=role, domain="beta.example", first_name="A", last_name="B",
                                      email="a@beta.example", state=CONTACT_VERIFIED)
    await resume.run(ctx)
    assert len(calls) == 3 and calls[1] == ["Missing keywords your profile supports: Amplitude"]
    assert (await ctx.store.get_contact(cid))["state"] == "NEEDS_REVIEW"


async def test_dashboard_auth(ctx):
    from fastapi.testclient import TestClient
    from coldhunt.dashboard import build_app
    app = build_app(ctx.store, "t0ken-for-tests-only-0123456789")
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        assert c.get("/").status_code == 200
        assert c.get("/api/summary").status_code == 401
        assert c.get("/api/summary", headers={"Authorization": "Bearer t0ken-for-tests-only-0123456789"}).status_code == 200
    with TestClient(app, base_url="http://evil.example") as c:
        assert c.get("/").status_code == 400


class FakeTelegram:
    def __init__(self):
        self.calls, self.updates = [], []

    async def __call__(self, token, method, timeout=30, **params):
        self.calls.append((method, params))
        if method == "getUpdates":
            out, self.updates = self.updates, []
            return out
        return {"message_id": len(self.calls)}

    def sent(self):
        return [p for m, p in self.calls if m == "sendMessage"]


def tap(n, chat, data):
    return {"update_id": n, "callback_query": {"id": f"cb{n}", "data": data,
                                                "message": {"message_id": 1, "chat": {"id": chat}}}}


async def test_telegram_drafts_and_buttons(ctx, monkeypatch):
    from coldhunt import telegram
    from coldhunt.config import Keys
    tg = FakeTelegram()
    monkeypatch.setattr(telegram, "call", tg)
    ctx.keys = Keys(telegram="t0ken")
    await ctx.store.set_setting(telegram.CHAT_KEY, "42")
    ctx.llm = FakeLLM([EMAIL1])
    _, (p1, _) = await seed(ctx)
    await writer.run(ctx)
    assert await telegram.notify_drafts(ctx) == 1
    assert await telegram.notify_drafts(ctx) == 0                  # each draft once
    msg = tg.sent()[0]
    assert msg["chat_id"] == "42" and "Acme" in msg["text"] and "apm role at acme" in msg["text"]
    assert "open to a 15 min chat" in msg["text"] and msg["text"].rstrip().endswith("Alex")   # the whole email
    item = (await ctx.store.outbox("pending_review"))[0]
    tg.updates = [tap(1, 999, f"ok:{item['id']}")]                 # a stranger's tap does nothing
    assert await telegram.handle_updates(ctx) == 0
    assert (await ctx.store.outbox("pending_review"))
    tg.updates = [tap(2, 42, f"ok:{item['id']}")]
    assert await telegram.handle_updates(ctx) == 1
    assert (await ctx.store.outbox("approved"))[0]["id"] == item["id"]
    reply = tg.sent()[-1]
    assert reply["text"].startswith("✅ Approved. Acme: priya@acme.example") and reply["reply_parameters"]["message_id"] == 1
    assert await ctx.store.get_setting(telegram.OFFSET_KEY) == "3"
    from coldhunt.db import now_iso
    since = now_iso()
    await sender.drain(ctx)
    assert await telegram.report_sent(ctx, since) == 1
    assert tg.sent()[-1]["text"].startswith("🚀 Sent") and "open to a 15 min chat" in tg.sent()[-1]["text"]


async def test_telegram_skip_cancels_contact(ctx, monkeypatch):
    from coldhunt import telegram
    from coldhunt.config import Keys
    tg = FakeTelegram()
    monkeypatch.setattr(telegram, "call", tg)
    ctx.keys = Keys(telegram="t0ken")
    await ctx.store.set_setting(telegram.CHAT_KEY, "42")
    ctx.llm = FakeLLM([EMAIL1])
    _, (p1, _) = await seed(ctx)
    await writer.run(ctx)
    item = (await ctx.store.outbox("pending_review"))[0]
    tg.updates = [tap(1, 42, f"no:{item['id']}")]
    await telegram.handle_updates(ctx)
    assert (await ctx.store.get_contact(p1))["state"] == "CANCELLED"


async def test_telegram_window_reminders(ctx, monkeypatch):
    from zoneinfo import ZoneInfo
    from coldhunt import telegram
    from coldhunt.config import Keys
    monkeypatch.setattr(sender, "in_window", REAL_IN_WINDOW)
    tg = FakeTelegram()
    monkeypatch.setattr(telegram, "call", tg)
    ctx.keys = Keys(telegram="t0ken")
    ctx.cfg.sending.window.days = ["tue", "wed", "thu"]
    ctx.cfg.sending.window.start, ctx.cfg.sending.window.end = "09:00", "11:00"
    await ctx.store.set_setting(telegram.CHAT_KEY, "42")
    ctx.llm = FakeLLM([EMAIL1])
    await seed(ctx)
    await writer.run(ctx)
    await ctx.store.approve((await ctx.store.outbox("pending_review"))[0]["id"])
    ist = ZoneInfo("Asia/Kolkata")
    thu_evening = datetime(2026, 12, 10, 17, 37, tzinfo=ist)
    start, end = telegram.next_window(ctx.cfg, thu_evening)
    assert (start.strftime("%a %H:%M"), end.strftime("%H:%M")) == ("Tue 09:00", "11:00")
    await telegram.remind(ctx, thu_evening)
    await telegram.remind(ctx, thu_evening)                         # told once
    assert len(tg.sent()) == 1 and "Tuesday 15 Dec" in tg.sent()[0]["text"]
    await telegram.remind(ctx, datetime(2026, 12, 14, 22, 0, tzinfo=ist))   # 11h before: reminder
    assert len(tg.sent()) == 2 and tg.sent()[1]["text"].startswith("⏰")
    await telegram.remind(ctx, datetime(2026, 12, 15, 9, 30, tzinfo=ist))   # in the window: quiet
    assert len(tg.sent()) == 2
