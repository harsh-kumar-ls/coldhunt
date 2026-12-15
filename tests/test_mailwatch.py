"""Mail watch: classify inbox mail, alert on Telegram once, digest once a day."""

import base64
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from coldhunt import google, mailwatch, telegram
from coldhunt.config import Config, Keys
from coldhunt.context import Ctx
from coldhunt.db import Store

TZ = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 15, 10, 0, tzinfo=TZ)
INVITE_HTML = ("<html><head><style>p{color:red}</style></head><body><p>Hi Alex,</p>"
               "<p>We're pleased to inform you that you've been shortlisted for the next round of the "
               "AI Product internship at Acme</p><p>Date &amp; Time: Tuesday, 15th December, 8:30 PM</p>"
               "<p>Meeting Lobby Link: meet.google.com/abc-defg-hij</p>"
               "<p>Questions? <a href='https://evil.example/login'>https://evil.example/login</a></p></body></html>")


def mail(subject, text, sender="Acme <jobs@acme.example>", calendar=False, mid="m1"):
    return mailwatch.Mail(id=mid, inbox="me@example.com", sender=sender, subject=subject, text=text,
                          received_ms=1_765_000_000_000, calendar=calendar)


class FakeLLM:
    def __init__(self, reply):
        self.reply, self.prompts = reply, []

    async def json(self, prompt, **kw):
        self.prompts.append(prompt)
        return self.reply


def b64(s):
    return base64.urlsafe_b64encode(s.encode()).decode()


def test_html_body_and_calendar():
    payload = {"mimeType": "multipart/mixed", "parts": [
        {"mimeType": "text/html", "body": {"data": b64(INVITE_HTML)}},
        {"mimeType": "text/calendar", "filename": "invite.ics", "body": {"attachmentId": "x"}}]}
    text, calendar = mailwatch.body_text(payload)
    assert "8:30 PM" in text and "color:red" not in text and "<p>" not in text and calendar


def test_rules():
    m = mail("Reminder - Shortlisted - AI Product Internship", mailwatch.html_to_text(INVITE_HTML))
    assert mailwatch.rule_kind(m) == "interview"
    assert mailwatch.rule_kind(mail("Invitation: Intro call @ Tue 3pm", "Join with Google Meet")) == "meeting"
    assert mailwatch.rule_kind(mail("Your HackerRank assessment", "Complete it by Friday")) == "assessment"
    assert mailwatch.rule_kind(mail("Offer letter - Product Intern", "We are pleased to offer you")) == "offer"
    assert mailwatch.rule_kind(mail("10 new jobs for you", "Product intern interview tips. Job alert")) == ""
    assert mailwatch.rule_kind(mail("Thanks for applying", "We received your application.")) == ""


def test_only_safe_links():
    links = mailwatch.safe_links(mailwatch.html_to_text(INVITE_HTML))
    assert links == ["meet.google.com/abc-defg-hij"]


async def test_classify_with_model_and_fallback(tmp_path):
    cfg = Config()
    reply = {"kind": "interview", "company": "Acme", "role": "AI Product Intern",
             "when": "Tuesday, 15th December, 8:30 PM", "when_iso": "2026-12-15T20:30",
             "action": "Join the lobby link at 8:30 PM", "summary": "Shortlisted for the next round"}
    llm = FakeLLM(reply)
    ctx = Ctx(cfg=cfg, keys=Keys(), store=None, llm=llm, verbose=False)
    m = mail("Shortlisted - AI Product Internship", mailwatch.html_to_text(INVITE_HTML))
    f = await mailwatch.classify(ctx, m, NOW)
    assert f.kind == "interview" and f.when_iso == "2026-12-15T20:30" and f.links == ["meet.google.com/abc-defg-hij"]
    assert "<scraped" in llm.prompts[0]  # the email reaches the model fenced as data
    text = mailwatch.message(m, f, NOW, {"role": "AI Product Internship", "status": "applied", "date": "2026-12-14"})
    assert "Interview: Acme" in text and "(in 10 h)" in text and "evil.example" not in text and "Tracked" in text
    llm.reply = {"kind": "none"}
    assert await mailwatch.classify(ctx, m, NOW) is None  # the model can veto a rule hit
    cfg.mailwatch.use_llm = False
    f = await mailwatch.classify(ctx, m, NOW)
    assert f.kind == "interview" and "8:30 PM" in f.when


def test_tracker_match(tmp_path):
    p = tmp_path / "t.csv"
    p.write_text("date,company,role,status\n2026-12-14,Acme Labs,AI Product Internship,applied\n"
                 "2026-12-14,Other,PM Intern,applied\n")
    m = mail("Shortlisted", "You are shortlisted at Acme")
    row = mailwatch.tracked(str(p), m, mailwatch.Finding(kind="interview", company="Acme"))
    assert row["company"] == "Acme Labs"
    assert mailwatch.tracked(str(p), mail("Hi", "nothing", sender="Zeta <hr@zeta.example>"), mailwatch.Finding(kind="meeting", company="Zeta")) is None


def test_digest():
    events = [{"kind": "interview", "company": "Acme", "when_iso": "2026-12-15T20:30", "links": ["meet.google.com/x"]},
              {"kind": "assessment", "company": "Beta", "when_iso": "", "action": "Finish the test", "seen": NOW.timestamp()},
              {"kind": "meeting", "company": "Old", "when_iso": "2026-11-01T10:00"}]
    text = mailwatch.digest(events, NOW)
    assert "Acme" in text and "Beta" in text and "Old" not in text
    assert mailwatch.digest([], NOW) == ""


@pytest.fixture
async def ctx(tmp_path, monkeypatch):
    cfg = Config(inboxes=[{"address": "me@example.com", "tier": "tier1"}])
    cfg.mailwatch.use_llm = False
    cfg.mailwatch.digest_hour = -1
    store = await Store(tmp_path / "t.db").init()
    sent = []

    async def fake_send(c, text, **kw):
        sent.append(text)
    monkeypatch.setattr(telegram, "send", fake_send)
    monkeypatch.setattr(google, "is_connected", lambda a: True)
    inbox = [mail("Shortlisted - AI Product Internship", mailwatch.html_to_text(INVITE_HTML), mid="a"),
             mail("Weekly digest: jobs for you", "job alert", mid="b")]

    async def fake_new_mail(account, after):
        return inbox
    monkeypatch.setattr(mailwatch, "new_mail", fake_new_mail)
    c = Ctx(cfg=cfg, keys=Keys(), store=store, llm=FakeLLM(None), verbose=False)
    c.sent = sent
    return c


async def test_run_alerts_once(ctx):
    class Args:
        command = "mailwatch"
        days = None
    await mailwatch.run(ctx, Args())
    assert len(ctx.sent) == 1 and "Interview" in ctx.sent[0]
    await mailwatch.run(ctx, Args())
    assert len(ctx.sent) == 1  # the same email never alerts twice
    ev = await mailwatch.events(ctx.store)
    assert ev and json.dumps(ev[0])
    # inside the daemon it waits for every_minutes
    ctx.cfg.mailwatch.digest_hour = 0
    await mailwatch.run(ctx, None)
    assert len(ctx.sent) == 1


async def test_telegram_down_retries(ctx, monkeypatch):
    class Args:
        command = "mailwatch"
        days = None
    monkeypatch.setattr(telegram, "enabled", lambda c: True)

    async def down(c, text, **kw):
        return None
    monkeypatch.setattr(telegram, "send", down)
    await mailwatch.run(ctx, Args())
    assert not await ctx.store.get_setting("mailwatch:done:a")  # not lost: retried next run
    assert await ctx.store.get_setting("mailwatch:done:b")       # the job alert is settled

    async def up(c, text, **kw):
        ctx.sent.append(text)
        return {"message_id": 1}
    monkeypatch.setattr(telegram, "send", up)
    await mailwatch.run(ctx, Args())
    assert len(ctx.sent) == 1 and await ctx.store.get_setting("mailwatch:done:a")
