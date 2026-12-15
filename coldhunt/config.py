"""Settings: ``coldhunt.yaml`` in the home folder, keys from ``.env``.

Every field has a default except who you are and what you're looking for,
so a fresh ``coldhunt init`` file is short. See coldhunt.example.yaml.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import date
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator

from coldhunt import paths


class ConfigError(Exception):
    pass


DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class Identity(BaseModel):
    name: str = ""                       # full name, used in the writer prompt
    first_name: str = ""                 # the sign-off under every email
    headline: str = ""                   # one line about you for the model (no contact details)
    timezone: str = "Asia/Kolkata"


class LLM(BaseModel):
    # auto: the Anthropic API when ANTHROPIC_API_KEY is set, else your `claude` CLI login.
    backend: Literal["auto", "claude_cli", "api"] = "auto"
    model: str = "claude-opus-5-5"
    effort: Literal["low", "medium", "high"] = "medium"
    timeout_seconds: int = 180


class SendWindow(BaseModel):
    start: str = "09:30"
    end: str = "18:30"
    weekdays_only: bool = True
    # Only these days, e.g. ["tue", "wed", "thu"]. Empty: every day (or Mon-Fri with weekdays_only).
    days: list[str] = Field(default_factory=list)

    @field_validator("days")
    @classmethod
    def _days(cls, v: list[str]) -> list[str]:
        out = [d.strip().lower()[:3] for d in v]
        bad = [d for d in out if d not in DAYS]
        if bad:
            raise ValueError(f"unknown day(s) {bad}; use mon, tue, wed, thu, fri, sat, sun")
        return out


class Sending(BaseModel):
    # Every first email waits in the outbox for your approval.
    require_approval: bool = True
    window: SendWindow = SendWindow()
    # Links allowed in an email (the resume link's host). Anything else is held.
    link_domains: list[str] = Field(default_factory=lambda: ["drive.google.com"])
    opt_out_line: str = ""               # optional line under first emails
    max_per_run: int = 10                # emails sent per pipeline run, across inboxes


class Inbox(BaseModel):
    address: str
    tier: Literal["tier1", "tier2"] = "tier2"
    daily_cap: int = Field(default=15, ge=1, le=50)

    @field_validator("address")
    @classmethod
    def _lower(cls, v: str) -> str:
        return v.strip().lower()


class Availability(BaseModel):
    graduation: str = ""                 # YYYY-MM-DD; before it, the two rules below apply
    internships_remote_only: bool = True
    internships_only: bool = False       # skip every role that isn't an internship
    fulltime_requires_late_start: bool = True
    # A full-time role whose JD shows no sign it takes your start date: "skip" it, or "ask":
    # email anyway and make the ask whether a start after graduation works for the team.
    late_start_policy: Literal["skip", "ask"] = "skip"
    late_start_markers: list[str] = Field(default_factory=lambda: [
        "graduating", "new grad", "fresh graduate", "freshers", "campus", "batch of",
        "final year", "final-year", "university graduate"])


class Sources(BaseModel):
    ats_boards: bool = True
    yc_sites: bool = True
    techcrunch_rss: bool = True
    inc42_rss: bool = True
    entrackr_rss: bool = True
    indianstartupnews_rss: bool = True
    linkedin_posts: bool = True
    # Google News (through Serper) for recent rounds; each query x page is one search. "{region}" is filled in.
    news_search: bool = True
    # Aimed at software companies: generic "startup raises" finds mostly hardware, food and D2C brands.
    news_queries: list[str] = Field(default_factory=lambda: [
        "AI startup raises seed {region}", 'SaaS startup raises "Series A" OR seed {region}',
        'fintech OR consumer app startup raises seed OR "pre-Series A" {region}'])
    news_pages: int = Field(default=2, ge=1, le=3)
    rss_lookback_days: int = 45
    search_region: str = "India"
    # Job-board searches: one query for all target roles in these places (e.g. your cities), plus one
    # for remote roles in search_region. Empty: the older one-query-per-role search.
    search_locations: list[str] = Field(default_factory=list)
    search_country: str = ""             # Google country code for results, e.g. "in"
    search_pages: int = Field(default=1, ge=1, le=3)   # result pages per board query (10 results each)
    # Companies checked every run, no search needed: a website ("cred.club") or a board ("lever:cred").
    watchlist: list[str] = Field(default_factory=list)
    # Read product roles from a company's own careers page when it has no Greenhouse/Lever/Ashby/Workable board.
    careers_pages: bool = True


class Contacts(BaseModel):
    max_per_company: int = Field(default=2, ge=1, le=2)
    send_to_risky: bool = False          # catch-all domains
    # Catch-all domain, but the address was found (Hunter, the company's site), not guessed: allow it.
    send_to_risky_if_found: bool = False
    use_hunter: bool = True
    use_apollo: bool = False
    hunter_monthly_searches: int = 25
    priority1_titles: list[str] = Field(default_factory=lambda: [
        "founder", "co-founder", "cofounder", "ceo", "cto", "cpo", "chief product",
        "head of product", "vp product", "vp of product", "director of product",
        "product lead", "group product manager", "hiring manager"])
    priority2_titles: list[str] = Field(default_factory=lambda: [
        "recruiter", "talent", "hr", "human resources", "people operations",
        "people partner", "people & culture"])


class Resume(BaseModel):
    adapter: Literal["claude_code", "command"] = "claude_code"
    workspace: str = ""                  # folder of your resume tool (has cv/)
    claude_slash_command: str = "/tailor-cv"
    command: list[str] = Field(default_factory=list)   # adapter "command": argv with {request} {out}
    ats_min_score: int = Field(default=80, ge=0, le=100)
    max_retries: int = Field(default=2, ge=0, le=5)
    timeout_minutes: int = Field(default=15, ge=1, le=60)
    max_per_run: int = 3
    master_profile_files: list[str] = Field(default_factory=list)   # relative to workspace
    forbid_patterns: list[str] = Field(default_factory=lambda: [r"\bc\.?g\.?p\.?a\b", r"\bgpa\b"])


class Drive(BaseModel):
    enabled: bool = True
    folder_name: str = "coldhunt resumes"
    share_anyone_with_link: bool = True


class Writer(BaseModel):
    examples_file: str = "email_examples.md"
    min_words: int = 50
    max_words: int = 90
    hard_max_words: int = 100
    builder_note_max_words: int = 60
    max_lint_retries: int = Field(default=2, ge=0, le=5)
    require_examples: bool = True
    # Subject rules for the first email.
    subject_min_words: int = Field(default=2, ge=1, le=15)
    subject_max_words: int = Field(default=4, ge=1, le=15)
    subject_lowercase: bool = True
    # false: email 1 carries no resume link (send it when they ask). The ATS gate still runs.
    resume_link_in_first_email: bool = True
    # false: never fall back to a short builder note; a role with no specific hook gets no email.
    allow_builder_note: bool = True
    # Text under every email instead of just your first name (plain text, may span lines).
    signature: str = ""


class Pitch(BaseModel):
    # Cold-pitch funded / YC / hiring-post startups that posted no role for you.
    enabled: bool = False
    title: str = "Product Intern"        # what you pitch for; the role is "<title> (open pitch)"
    min_fit: int = Field(default=60, ge=0, le=100)
    max_per_run: int = Field(default=5, ge=0, le=50)
    # The "JD" of a pitch is a guess, and email 1 carries no resume: score the CV against it only
    # this hard (0: just the hard checks, one page, readable, contact details, no forbidden text).
    ats_min_score: int = Field(default=0, ge=0, le=100)


class Telegram(BaseModel):
    # Drafts come to your Telegram with Approve / Redraft / Skip buttons, plus a message saying
    # when the Mac must be awake for a send window. Token: TELEGRAM_BOT_TOKEN in .env.
    enabled: bool = True
    chat_id: str = ""                  # set by `coldhunt telegram link`; leave empty
    remind_hours_before: int = Field(default=12, ge=1, le=72)
    poll_seconds: int = Field(default=25, ge=5, le=50)


class MailWatch(BaseModel):
    # Reads your inboxes (read-only) and sends interview invites, meetings, assessments and offers
    # to Telegram as they arrive, plus a short daily digest of what is coming up.
    enabled: bool = True
    inboxes: list[str] = Field(default_factory=list)  # empty: every inbox under `inboxes`
    every_minutes: int = Field(default=30, ge=5, le=1440)
    first_run_days: int = Field(default=3, ge=1, le=30)  # how far back the very first check looks
    digest_hour: int = Field(default=9, ge=-1, le=23)    # local hour for the daily digest; -1 turns it off
    use_llm: bool = True                                # false: rules only
    tracker_csv: str = ""                               # optional job tracker CSV (company, role, status, date)


class Followup(BaseModel):
    fu1_day: int = 3
    fu2_day: int = 7
    pivot_day: int = 10
    ooo_pause_days: int = 7
    auto_send_tier1: bool = False
    auto_send_tier2: bool = True


class Config(BaseModel):
    identity: Identity = Identity()
    llm: LLM = LLM()
    sending: Sending = Sending()
    inboxes: list[Inbox] = Field(default_factory=list)
    target_roles: list[str] = Field(default_factory=list)
    # One line the writer may use about your timing, e.g. "remote internship now, full-time from May 2027".
    availability_note: str = ""
    exclude_title_words: list[str] = Field(default_factory=lambda: [
        "senior", "sr", "lead", "principal", "staff", "director", "head", "vp", "chief",
        "manager ii", "manager iii"])
    profile_keywords: list[str] = Field(default_factory=list)
    locations_ok: list[str] = Field(default_factory=lambda: [
        "india", "remote", "bengaluru", "bangalore", "delhi", "new delhi", "ncr", "gurugram",
        "gurgaon", "noida", "mumbai", "hyderabad", "pune", "anywhere"])
    # true: a remote role must also be open where you are. Its location (minus the word "remote") must
    # be empty, global or in locations_ok, and the JD mustn't restrict it to another country.
    remote_must_match_location: bool = False
    min_fit_score: int = Field(default=60, ge=0, le=100)
    tier1_min_score: int = Field(default=85, ge=0, le=100)
    llm_scoring: bool = True
    max_searches_per_run: int = Field(default=12, ge=0, le=200)
    max_companies_per_run: int = Field(default=15, ge=1, le=200)
    scrape_every_hours: int = 6
    availability: Availability = Availability()
    sources: Sources = Sources()
    contacts: Contacts = Contacts()
    resume: Resume = Resume()
    drive: Drive = Drive()
    writer: Writer = Writer()
    followup: Followup = Followup()
    pitch: Pitch = Pitch()
    telegram: Telegram = Telegram()
    mailwatch: MailWatch = MailWatch()

    def role_keywords(self) -> list[str]:
        out: list[str] = []
        for role in self.target_roles:
            role = re.sub(r"\(.*?\)", "", role).strip().lower()
            if role and role not in out:
                out.append(role)
        return out

    def inbox(self, address: str) -> Inbox | None:
        address = (address or "").lower()
        return next((i for i in self.inboxes if i.address == address), None)

    def graduation(self) -> date | None:
        try:
            return date.fromisoformat(self.availability.graduation) if self.availability.graduation else None
        except ValueError:
            return None


@dataclass(frozen=True)
class Keys:
    serper: str = ""
    hunter: str = ""
    reoon: str = ""
    zerobounce: str = ""
    apollo: str = ""
    google_client_id: str = ""
    google_client_secret: str = ""
    anthropic: str = ""
    telegram: str = ""


def load_keys() -> Keys:
    from dotenv import load_dotenv
    load_dotenv(paths.home() / ".env")
    g = lambda k: os.getenv(k, "").strip()  # noqa: E731
    return Keys(serper=g("SERPER_API_KEY"), hunter=g("HUNTER_API_KEY"), reoon=g("REOON_API_KEY"),
                zerobounce=g("ZEROBOUNCE_API_KEY"), apollo=g("APOLLO_API_KEY"),
                google_client_id=g("GOOGLE_CLIENT_ID"), google_client_secret=g("GOOGLE_CLIENT_SECRET"),
                anthropic=g("ANTHROPIC_API_KEY"), telegram=g("TELEGRAM_BOT_TOKEN"))


def load_config(path=None) -> Config:
    path = path or paths.config_file()
    if not path.exists():
        raise ConfigError(f"No {path.name} in {path.parent}. Run `coldhunt init` there first.")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"{path.name} isn't valid YAML: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name} must be a mapping of settings")
    return Config(**data)
