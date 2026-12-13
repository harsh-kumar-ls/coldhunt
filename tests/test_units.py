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


def test_playbook_options():
    w = Writer(subject_min_words=3, subject_max_words=7, subject_lowercase=False, min_words=20, max_words=125,
               hard_max_words=125, resume_link_in_first_email=False)
    body = ("Priya, I cut a 2-day release bottleneck to 15 minutes.\n\nAt Acme (PM intern), template "
            "authoring held up every release, so I built an LLM pipeline with an audit pass.\n\n"
            "I'm Alex, final-year at State University, joining full-time from May 2027. Just reply with a number:\n"
            "1: Open to a 15-min chat\n2: Wrong person, here's who\n3: Not now")
    assert lint.lint("2 days → 15 min. Acme next?", body, step=1, wcfg=w) == []
    assert any("use 3 to 7" in p for p in lint.lint("apm", body, step=1, wcfg=w))
    sig = "Alex Doe\nB.Tech, State University '27"
    signed = lint.with_sign_off(body, "Alex", sig)
    assert signed.endswith(sig) and lint.without_sign_off(signed, "Alex", sig) == body


def test_send_days():
    from datetime import datetime
    from coldhunt import sender
    c = Config(sending={"window": {"start": "09:00", "end": "11:00", "days": ["Tue", "wed", "thu"]}})
    assert sender.in_window(c, datetime(2026, 12, 15, 10, 0))       # Tuesday
    assert not sender.in_window(c, datetime(2026, 12, 14, 10, 0))   # Monday
    assert not sender.in_window(c, datetime(2026, 12, 16, 11, 30))  # Wednesday, too late


def test_remote_must_be_open_here():
    c = cfg(remote_must_match_location=True)
    assert scoring.location_ok("Remote, India", True, c)
    assert scoring.location_ok("Remote", True, c, "Work from anywhere.")
    assert scoring.location_ok("Anywhere", True, c)
    assert not scoring.location_ok("Colombia", True, c)
    assert not scoring.location_ok("Remote (US)", True, c)
    assert not scoring.location_ok("Remote", True, c, "You must be based in the United States.")
    assert scoring.location_ok("Colombia", True, cfg())          # off by default


def test_company_names_and_queries():
    from coldhunt.agents.scraper import board_queries, company_from_result_title
    assert company_from_result_title("Job Application for Product Intern at Acme") == "Acme"
    assert company_from_result_title("Product Manager @ Razorpay") == "Razorpay"
    assert company_from_result_title("Acme - Product Manager Intern") == "Acme"
    assert company_from_result_title("Summer 2027 Internship - Product Intern") == ""
    assert company_from_result_title("Job Application for X at Technical Product Management Intern (ADX)") == ""
    qs = board_queries(cfg(sources={"search_locations": ["India", "Pune"], "search_pages": 2}))
    assert len(qs) == 4 and '"Pune"' in qs[0][0] and "APM" not in qs[0][0].replace("apm", "")
    assert len(board_queries(cfg())) == 6


def test_careers_page_listings():
    from coldhunt.sources import careers
    html = """<nav><a href="/product">Our Product</a><a href="/careers">Careers</a></nav>
      <a href="/careers/apm-1"><h3>Associate Product Manager</h3><span>Bengaluru · Full-time</span></a>
      <a href="https://acme.keka.com/careers/jobdetails/9">Product Intern | Remote</a>
      <a href="https://evil.example.com/x">Product Manager Intern</a>
      <a href="/careers/sde">Software Engineer</a>"""
    got = careers.listings(html, "https://acme.in/careers", "acme.in")
    assert [(t, u) for t, u, _ in got] == [("Associate Product Manager", "https://acme.in/careers/apm-1"),
                                          ("Product Intern", "https://acme.keka.com/careers/jobdetails/9")]
    assert careers.place_of("Product Intern | Remote", "Office in Pune") == "Remote, Pune"
    heads = careers.listings("<h2>Open roles</h2><h3>Product Analyst Intern</h3><p>Work from home</p>",
                             "https://acme.in/jobs", "acme.in")
    assert heads[0][0] == "Product Analyst Intern" and heads[0][1].startswith("https://acme.in/jobs#")


def test_robots():
    import asyncio
    from urllib.robotparser import RobotFileParser
    from coldhunt import net
    rp = RobotFileParser()
    rp.parse(["User-agent: *", "Disallow: /careers/private"])
    net._ROBOTS["https://acme.in"] = rp
    assert asyncio.run(net.allowed("https://acme.in/careers"))
    assert not asyncio.run(net.allowed("https://acme.in/careers/private/1"))


def test_careers_link_and_aggregators():
    from coldhunt.sources import careers, resolve
    html = ('<a href="/hiring-software">x</a><a href="/discover/genres/career">x</a>'
            '<a href="/company/careers/">x</a><a href="https://jobs.acme.in/jobs?team=product">x</a>')
    assert [m.group(1) for m in careers.CAREERS_LINK.finditer(html)] == [
        "/company/careers/", "https://jobs.acme.in/jobs?team=product"]
    assert resolve.blocked("weekday.works") and not resolve.blocked("cred.club")


def test_late_start_ask():
    from coldhunt.agents.writer import start_line
    kw = dict(title="Associate Product Manager", location="Bengaluru", remote=False, employment="fulltime",
              signal="hiring", description="Own PRDs and user research with SQL. 0-2 years of experience.")
    assert scoring.score(**kw, cfg=cfg(), today=SEMESTER).skip_reason == "full-time start before graduation"
    asking = cfg(availability={"graduation": "2027-05-31", "late_start_policy": "ask"})
    fit = scoring.score(**kw, cfg=asking, today=SEMESTER)
    assert not fit.skip_reason.startswith("full-time") and any("email asks" in r for r in fit.reasons)
    role = {"title": kw["title"], "jd_text": kw["description"], "employment": "fulltime"}
    assert "May 2027" in start_line(role, asking) and start_line(role, cfg()) == ""
    assert start_line({**role, "jd_text": "Open to the 2027 batch."}, asking) == ""


def test_people_headings_and_deciders():
    from coldhunt.agents.contacts import priority_of
    html = "<div>Founder's Office</div><div>Aena Asif Founder's Associate</div><div>Manu Chopra</div><div>CEO</div>"
    got = {(p["first_name"], p["last_name"], p["title"]) for p in people.find_people([html])}
    assert ("Founder's", "Office", "Aena Asif Founder's Associate") not in got
    assert ("Aena", "Asif", "Founder's Associate") in got and ("Manu", "Chopra", "CEO") in got
    c = cfg()
    assert priority_of("Founder's Associate", c) is None and priority_of("Co-Founder", c)[0] == 1


def test_found_vs_guessed():
    assert emailfind.Found("a@x.in", "risky", emailfind.FOUND_KNOWN).found_not_guessed()
    assert not emailfind.Found("a@x.in", "risky", "catch-all domain").found_not_guessed()


def test_internships_only():
    c = cfg(availability={"graduation": "2027-05-31", "internships_only": True, "late_start_policy": "ask"})
    base = dict(location="Remote, India", remote=True, signal="hiring", cfg=c, today=SEMESTER,
                description="PRD, user research, SQL, AI. 0-1 years.")
    assert scoring.score(title="Associate Product Manager", employment="fulltime", **base).skip_reason == "not an internship"
    assert scoring.score(title="Product Manager Intern", employment="intern", **base).qualified
    onsite = {**base, "remote": False, "location": "Bengaluru"}
    assert "internship" in scoring.score(title="Product Intern", employment="intern", **onsite).skip_reason


def test_internship_titles():
    c = cfg(target_roles=["Product Intern"])
    assert scoring.title_match("Product Management Internship", c) == 25
    assert scoring.title_match("Product Intern", c) == 35


def test_open_pitch():
    from coldhunt.agents import pitch
    from coldhunt.agents.writer import facts, pitch_line
    role = {"company": "Acme", "domain": "acme.in", "title": "Product Intern (open pitch)", "location": "Remote",
            "remote": 1, "signal": "funding", "signal_detail": "Acme raises $5M seed", "jd_url": "pitch:acme.in"}
    assert pitch.is_pitch(role) and "NOT posted" in pitch_line(role)
    text = facts(role, {"first_name": "Priya", "last_name": "Rao", "title": "CEO"}, {"jd_json": {}}, "", "",
                 pitch_line(role))
    assert "Pitching for: a remote Product Intern (nothing posted)" in text and "Role:" not in text
    assert pitch_line({**role, "jd_url": "https://jobs.lever.co/acme/1"}) == ""
    jd = pitch.pitch_jd("Acme", "Product Intern", "a payroll app for SMBs", ["onboarding research"])
    assert jd.startswith("No internship is posted") and "our guess" in jd


def test_collect_boards_fills_pitch_leads(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from coldhunt.agents import scraper
    from coldhunt.sources import news
    from coldhunt.sources.serper import SerperBudget

    async def fake_leads(*a, **k):
        return [news.FundingLead("Acme", "Acme raises $5M", "https://inc42.com/x", "2026-12-01", "inc42_rss"),
                news.FundingLead("Oldco", "Oldco raises $9M", "https://inc42.com/y", "2026-11-20", "inc42_rss"),
                news.FundingLead("ACME", "ACME bags $5M", "https://entrackr.com/z", "2026-12-01", "entrackr_rss")]

    class Store:                 # Oldco was handled on an earlier run
        def __init__(self):
            self.settings = {}

        async def one(self, sql, args):
            return {"x": 1} if args == ("oldco",) or args[0] in self.settings else None

        async def set_setting(self, key, value):
            self.settings[key] = value

    async def fake_domain(*a, **k):
        return "acme.in"

    async def no_jobs(*a, **k):
        return None
    monkeypatch.setattr(news, "funding_leads", fake_leads)
    monkeypatch.setattr(scraper.resolve, "resolve_domain", fake_domain)
    monkeypatch.setattr(scraper.resolve, "find_jobs", no_jobs)
    c = cfg(sources={"ats_boards": False, "yc_sites": False, "linkedin_posts": False})
    ctx = SimpleNamespace(cfg=c, keys=SimpleNamespace(serper=""), say=lambda *_: None, store=Store(),
                          dry_run=False)
    out: list = []
    asyncio.run(scraper.collect_boards(ctx, SerperBudget(5), out))   # Oldco skipped, ACME a duplicate
    assert out == [("Acme", "acme.in", "funding", "Acme raises $5M (2026-12-01) https://inc42.com/x")]
    out.clear()
    asyncio.run(scraper.collect_boards(ctx, SerperBudget(5), out))   # Acme now remembered
    assert out == []


def test_company_from_site_title():
    from coldhunt.agents.scraper import company_from_site_title
    from coldhunt.sources import resolve
    assert company_from_site_title("Associate Product Manager - NextLeap", "nextleap.app") == "NextLeap"
    assert company_from_site_title("Peakflo careers: 11 open roles, 100% remote", "peakflo.co") == "Peakflo"
    assert company_from_site_title("Oolka | Your money agent", "oolka.in") == "Oolka"
    assert resolve.blocked("google.com") and resolve.blocked("docs.google.com")


def test_unwrap_claude_json():
    from coldhunt.resume.adapter import unwrap_json_output
    raw = ('{"type":"result","result":"done\\nCOLDHUNT_RESULT {\\"status\\": \\"ok\\"}",'
           '"permission_denials":[{"tool_name":"Edit","tool_input":{"file_path":"/x/cv/main_ch_a.tex"}}]}')
    text, denied = unwrap_json_output(raw)
    assert text.endswith('{"status": "ok"}') and denied == ["Edit(/x/cv/main_ch_a.tex)"]
    assert unwrap_json_output("plain text") == ("plain text", [])


def test_headline_names_from_more_outlets():
    assert company_from_headline("IIT Delhi-incubated GroKalp raises Rs 5 Cr in seed round") == "GroKalp"
    assert company_from_headline("Mumbai brothers-founded AgentPhone raises $2 Mn") == "AgentPhone"
    assert company_from_headline("[Update] InCred raises Rs 1,200 Cr from anchor investors ahead of IPO") is None
    assert company_from_headline("Humyn Labs raises $3 Mn in Series A led by Accel - Inc42") == "Humyn Labs"


def test_news_search_results_become_leads():
    from coldhunt.sources.news import leads_from_news
    out = leads_from_news([{"title": "Vegapay raises $5 Mn Series A", "link": "https://x/1", "date": "2 days ago"},
                           {"title": "Indian startups raised $200 Mn this week", "link": "https://x/2"}], "news_search")
    assert [(l.company, l.published) for l in out] == [("Vegapay", "2 days ago")]
