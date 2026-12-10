"""Fit score (0-100) for a posting, and the deal-breaker filters that skip a
role whatever it scores. Every point comes with a reason."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

_LEVEL_GOOD = re.compile(
    r"\b(intern(ship)?|associate product|apm|junior|entry[- ]level|new grad|fresh(er|ers)?|graduate|"
    r"0\s*[-–to]+\s*[12]\s*(\+\s*)?years?|early[- ]career|campus)\b", re.I)
_YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:[-–to]+\s*\d{1,2}\s*)?\+?\s*years?", re.I)
_PRODUCT = re.compile(r"\bproduct\b", re.I)
_LEVEL_WORD = re.compile(r"\b(manager|intern(ship)?|analyst|associate|apm|owner|specialist|fellow)\b", re.I)
SIGNAL_POINTS = {"funding": 10, "yc": 8, "linkedin": 8, "hiring": 5}
PITCH_PREFIX = "pitch:"          # jd_url of an open pitch (no posted role)


def is_pitch(role: dict) -> bool:
    return str(role.get("jd_url") or "").startswith(PITCH_PREFIX)


@dataclass
class Fit:
    score: int
    qualified: bool
    reasons: list[str] = field(default_factory=list)
    skip_reason: str = ""


def has_phrase(text: str, phrase: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(phrase.lower()) + r"(?![a-z0-9])",
                     (text or "").lower()) is not None


def title_match(title: str, cfg) -> int:
    """35 for a target-role phrase, 25 for product + a level word, 0 none, -1 senior."""
    if any(has_phrase(title, w) for w in cfg.exclude_title_words):
        return -1
    if any(has_phrase(title, p) for p in cfg.role_keywords()):
        return 35
    if _PRODUCT.search(title) and _LEVEL_WORD.search(title):
        return 25
    return 0


def min_years(text: str) -> int | None:
    found = [int(m.group(1)) for m in _YEARS.finditer(text or "")
             if re.search(r"experience|exp\b", text[m.end():m.end() + 40], re.I)]
    return min(found) if found else None


_REMOTE_WORDS = re.compile(r"\b(fully remote|remote|work from home|wfh|distributed|telecommute)\b", re.I)
_GLOBAL = re.compile(r"\b(anywhere|worldwide|global(ly)?|international|apac|asia|asia[- ]pacific|"
                     r"any (country|location)|all locations)\b", re.I)
_PLACES = ("united states", "usa", "u.s.", "us", "canada", "united kingdom", "uk", "europe", "eu", "emea",
           "latam", "latin america", "germany", "france", "spain", "netherlands", "poland", "ireland",
           "portugal", "brazil", "mexico", "colombia", "argentina", "philippines", "australia",
           "new zealand", "singapore", "japan", "israel", "nigeria", "kenya", "south africa", "pakistan")
_ELSEWHERE = re.compile(
    r"(?:must|need to|needs to|should|required to)\s+(?:be\s+)?(?:based|located|living|residing|reside)\s+in\s+"
    r"(?:the\s+)?(" + "|".join(re.escape(p) for p in _PLACES) + r")\b"
    r"|authori[sz]ed to work in\s+(?:the\s+)?(" + "|".join(re.escape(p) for p in _PLACES) + r")\b"
    r"|\b(?:us|u\.s\.|uk|eu|canada|latam)[- ]based (?:candidates|applicants) only\b"
    r"|\bremote \((?:us|usa|uk|eu|canada|latam)[^)]*\)", re.I)


def remote_open_here(location: str, description: str, cfg) -> bool:
    """A remote role is open to you: no other country named as its place, none required in the JD."""
    rest = _REMOTE_WORDS.sub(" ", location or "")
    rest = re.sub(r"[\s,;|/()\-–—:]+", " ", rest).strip()
    if rest and not _GLOBAL.search(rest) and not any(has_phrase(rest, p) for p in cfg.locations_ok):
        return False
    m = _ELSEWHERE.search(description or "")
    return not (m and not any(has_phrase(m.group(0), p) for p in cfg.locations_ok))


def location_ok(location: str, remote: bool, cfg, description: str = "") -> bool:
    if remote:
        return remote_open_here(location, description, cfg) if cfg.remote_must_match_location else True
    if not (location or "").strip():
        return True
    return any(has_phrase(location, p) for p in cfg.locations_ok)


def needs_start_ask(title: str, description: str, employment: str, cfg, today: date | None = None) -> bool:
    """A full-time role, before graduation, whose JD shows no sign it takes a post-graduation start."""
    grad, av = cfg.graduation(), cfg.availability
    if not grad or (today or date.today()) >= grad or employment == "intern" or not av.fulltime_requires_late_start:
        return False
    text = f"{title}\n{description}".lower()
    return not any(m.lower() in text for m in [*av.late_start_markers, str(grad.year)])


def score(*, title: str, location: str, description: str, remote: bool, employment: str,
          signal: str, cfg, today: date | None = None) -> Fit:
    reasons: list[str] = []
    tm = title_match(title, cfg)
    if tm < 0:
        return Fit(0, False, ["senior title"], "senior title")
    if tm == 0:
        return Fit(0, False, ["title doesn't match a target role"], "title mismatch")
    reasons.append(f"title +{tm}")
    if not location_ok(location, remote, cfg, description):
        why = "remote, but only for another country" if remote else "outside allowed locations and not remote"
        return Fit(0, False, reasons + [f"location '{location}'"], why)

    grad = cfg.graduation()
    av = cfg.availability
    if av.internships_only and employment != "intern":
        return Fit(0, False, reasons + ["not an internship"], "not an internship")
    if grad and (today or date.today()) < grad:
        if employment == "intern" and av.internships_remote_only and not remote:
            return Fit(0, False, reasons + ["internship not fully remote"], "on-site/hybrid internship before graduation")
        if needs_start_ask(title, description, employment, cfg, today):
            if av.late_start_policy != "ask":
                return Fit(0, False, reasons + [f"full-time, no sign it takes a {grad.year} start"],
                           "full-time start before graduation")
            reasons.append(f"full-time, no sign of a {grad.year} start: the email asks")

    total = tm
    years = min_years(description)
    if _LEVEL_GOOD.search(f"{title}\n{description}") and (years is None or years <= 2):
        total += 15
        reasons.append("entry level +15")
    elif years is not None and years >= 3:
        total -= 10
        reasons.append(f"asks {years}+ years -10")
    else:
        total += 8
        reasons.append("level not stated +8")

    kws = [k for k in cfg.profile_keywords if k.strip()]
    if kws:
        hits = [k for k in kws if has_phrase(description, k)]
        pts = round(30 * min(1.0, len(hits) / max(1, min(10, len(kws)))))
        total += pts
        reasons.append(f"skills {len(hits)}/{len(kws)} +{pts}")
    else:
        total += 15
        reasons.append("no profile_keywords set +15")

    if remote:
        total += 10
        reasons.append("remote +10")
    elif location:
        total += 6
        reasons.append("allowed location +6")
    pts = SIGNAL_POINTS.get(signal, 5)
    total += pts
    reasons.append(f"{signal or 'hiring'} signal +{pts}")

    total = max(0, min(100, total))
    ok = total >= cfg.min_fit_score
    return Fit(total, ok, reasons, "" if ok else f"score {total} < {cfg.min_fit_score}")


def tier_for(value: int, cfg) -> str:
    return "tier1" if value >= cfg.tier1_min_score else "tier2"
