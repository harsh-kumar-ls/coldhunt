"""Pure functions: linter, scoring, ATS check, sources, people, email patterns, reply classes."""

from datetime import date

from coldhunt import emailfind, lint, people, replies, scoring
from coldhunt.config import Config, Writer
from coldhunt.google import Incoming
from coldhunt.llm import extract_json
from coldhunt.resume import ats
from coldhunt.sources.boards import board_from_posting_url, board_on_page, classify
from coldhunt.sources.news import company_from_headline, parse_feed

LINK = "https://drive.google.com/file/d/abc123/view"
GOOD = ("hey priya,\n\nsaw acme is hiring an apm to own onboarding. that's the part of b2b saas i like most.\n\n"
        "at my internship i cut template authoring from 2 days to 15 minutes with an llm pipeline, and shipped "
        "a query layer filter to production.\n\nopen to a 15 min chat this week?\n\n" f"resume: {LINK}")


def test_lint_good_and_bad():
    assert lint.lint("apm role at acme", GOOD, step=1, wcfg=Writer(), resume_link=LINK) == []
    bad = GOOD.replace("hey priya,", "Dear Sir/Madam,") + " I'm passionate about this!"
    problems = lint.lint("Application For APM At Acme Labs", bad, step=1, wcfg=Writer(), resume_link=LINK)
    joined = " | ".join(problems)
    for needle in ("formal", "exclamation", "lowercase", "2 to 4"):
        assert needle in joined


def test_lint_links_and_dashes():
    assert any("resume link is missing" in p for p in
               lint.lint("apm role at acme", GOOD.replace(LINK, "attached"), step=1, wcfg=Writer(), resume_link=LINK))
    assert any("links other than" in p for p in
               lint.lint("apm role at acme", GOOD + " https://github.com/x", step=1, wcfg=Writer(), resume_link=LINK))
    assert any("dash" in p for p in
               lint.lint("apm role at acme", GOOD.replace("most.", "most — really."), step=1, wcfg=Writer(), resume_link=LINK))


def test_followup_lengths_and_sign_off():
    fu1 = ("priya, one more thing. your onboarding asks for company size before anything else, which usually "
           "costs signups. happy to share how we handled that at work.")
    assert lint.lint("apm role at acme", fu1, step=2, wcfg=Writer()) == []
    assert lint.lint("x", "just bumping this.", step=2, wcfg=Writer())
    signed = lint.with_sign_off("hey there\n\nbody", "Sam")
    assert signed.endswith("\n\nSam") and lint.without_sign_off(signed, "Sam") == "hey there\n\nbody"


def cfg(**kw):
    base = dict(target_roles=["Associate Product Manager", "Product Manager Intern", "APM"],
                profile_keywords=["SQL", "PRD", "user research", "AI"],
                availability={"graduation": "2027-05-31"})
    base.update(kw)
    return Config(**base)


SEMESTER = date(2026, 12, 1)


def test_scoring_rules():
    ok = scoring.score(title="Product Manager Intern", location="Remote, India",
                       description="Write PRD, user research, SQL, AI. 0-1 years.", remote=True,
                       employment="intern", signal="funding", cfg=cfg(), today=SEMESTER)
    assert ok.qualified and ok.score >= 80
    hybrid = scoring.score(title="Product Manager Intern", location="Bengaluru (Hybrid)", description="",
                           remote=False, employment="intern", signal="hiring", cfg=cfg(), today=SEMESTER)
    assert "internship" in hybrid.skip_reason
    assert scoring.score(title="Senior Product Manager", location="", description="", remote=True,
                         employment="fulltime", signal="", cfg=cfg(), today=SEMESTER).skip_reason == "senior title"
    ft = dict(title="Associate Product Manager", location="Remote", remote=True, employment="fulltime",
              signal="hiring", cfg=cfg(), today=SEMESTER)
    assert not scoring.score(description="Join now.", **ft).qualified
    assert scoring.score(description="For the 2027 batch. SQL, PRD, AI, user research.", **ft).qualified
    assert "outside" in scoring.score(title="APM", location="London, UK", description="", remote=False,
                                      employment="intern", signal="", cfg=cfg(), today=SEMESTER).skip_reason


RESUME = ("ALEX DOE +91 98765 43210 alex@example.com\nProduct Management Intern. Wrote PRDs and data models, "
          "ran user research, built an LLM pipeline, SQL and MongoDB, Jira, Figma. Owned the roadmap and "
          "prioritization. " + "Projects and positions of responsibility. " * 10)
JD = {"must_have_skills": ["product requirements document", "user research", "SQL", "prioritization"],
      "tools": ["Jira", "Figma", "Amplitude"], "preferred_skills": ["large language models"],
      "core_responsibilities": ["Write PRDs for new features", "Run user research with customers"]}


def test_ats():
    r = ats.score_text(RESUME, JD, pages=1)
    assert r.passed and r.missing == ["Amplitude"] and "large language models" in r.matched
    assert not ats.score_text(RESUME + " CGPA: 8.9/10", JD, pages=1).passed
    assert not ats.score_text(RESUME, JD, pages=2).passed
    assert ats.legit_missing(["Amplitude", "Kubernetes"], "Tools: Amplitude") == ["Amplitude"]


def test_sources():
    assert company_from_headline("Acme raises $5 Mn in seed round") == "Acme"
    assert company_from_headline("Univest to raise $10 Mn in Series A") == "Univest"
    assert company_from_headline("Indian Startups Raised $147 Mn This Week") is None
    xml = ("<rss><channel><item><title>Acme raises $5 Mn seed round</title><link>https://n.example/a</link>"
           "<pubDate>Mon, 23 Nov 2026 10:00:00 +0000</pubDate></item></channel></rss>")
    assert [x.company for x in parse_feed(xml, "t", 36500)] == ["Acme"]
    assert board_from_posting_url("https://boards.greenhouse.io/acme/jobs/123") == ("greenhouse", "acme")
    assert board_on_page('<a href="https://jobs.lever.co/acme">Careers</a>') == ("lever", "acme")
    assert classify("Product Intern", "Remote - India", "") == (True, "intern")
    assert classify("Product Intern", "Remote / Hybrid, Bengaluru", "")[0] is False


def test_people_and_email_patterns():
    html = ('<script type="application/ld+json">{"@type":"Person","name":"Priya Sharma","jobTitle":"Co-founder & CEO"}'
            '</script><div>Arjun Rao</div><div>Head of Talent</div><p>Ravi Kumar, Product Lead</p>'
            '<p>Founded by Meera Iyer and Kabir Shah in 2022.</p>')
    found = {f"{p['first_name']} {p['last_name']}": p["title"] for p in people.find_people([html])}
    assert found["Priya Sharma"].startswith("Co-founder")
    assert found["Arjun Rao"] == "Head of Talent" and found["Ravi Kumar"] == "Product Lead"
    assert "Meera Iyer" in found and "Kabir Shah" in found
    assert emailfind.build("{f}{last}", "Priya", "Sharma", "acme.io") == "psharma@acme.io"
    assert emailfind.pattern_of("priya.sharma@acme.io", "Priya", "Sharma") == "{first}.{last}"


def _msg(sender="Priya <p@acme.io>", subject="Re: apm role", text="sure, let's talk", headers=None):
    return Incoming(sender=sender, subject=subject, text=text, headers=headers or {}, internal_ms=1)


def test_reply_classes():
    assert replies.classify(_msg()) == "human"
    assert replies.classify(_msg(text="Not interested, thanks.")) == "optout"
    assert replies.classify(_msg(subject="Out of office: back on Monday", headers={"auto-submitted": "auto-replied"},
                                 text="I am out of office until Monday.")) == "ooo"
    assert replies.classify(_msg(sender="Mail Delivery Subsystem <mailer-daemon@googlemail.com>",
                                 subject="Delivery Status Notification (Failure)")) == "bounce"


def test_extract_json():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json("Here you go: [1, 2]") == [1, 2]
    assert extract_json("nope") is None
