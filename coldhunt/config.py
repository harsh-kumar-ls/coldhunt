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
    fulltime_requires_late_start: bool = True
    late_start_markers: list[str] = Field(default_factory=lambda: [
        "graduating", "new grad", "fresh graduate", "freshers", "campus", "batch of",
        "final year", "final-year", "university graduate"])


class Sources(BaseModel):
    ats_boards: bool = True
    yc_sites: bool = True
    techcrunch_rss: bool = True
    inc42_rss: bool = True
    entrackr_rss: bool = True
    linkedin_posts: bool = True
    rss_lookback_days: int = 45
    search_region: str = "India"


class Contacts(BaseModel):
    max_per_company: int = Field(default=2, ge=1, le=2)
    send_to_risky: bool = False          # catch-all domains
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


def load_keys() -> Keys:
    from dotenv import load_dotenv
    load_dotenv(paths.home() / ".env")
    g = lambda k: os.getenv(k, "").strip()  # noqa: E731
    return Keys(serper=g("SERPER_API_KEY"), hunter=g("HUNTER_API_KEY"), reoon=g("REOON_API_KEY"),
                zerobounce=g("ZEROBOUNCE_API_KEY"), apollo=g("APOLLO_API_KEY"),
                google_client_id=g("GOOGLE_CLIENT_ID"), google_client_secret=g("GOOGLE_CLIENT_SECRET"),
                anthropic=g("ANTHROPIC_API_KEY"))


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
