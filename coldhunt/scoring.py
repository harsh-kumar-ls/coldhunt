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
_LEVEL_WORD = re.compile(r"\b(manager|intern|analyst|associate|apm|owner|specialist|fellow)\b", re.I)
SIGNAL_POINTS = {"funding": 10, "yc": 8, "linkedin": 8, "hiring": 5}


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


def location_ok(location: str, remote: bool, cfg) -> bool:
    if remote or not (location or "").strip():
        return True
    return any(has_phrase(location, p) for p in cfg.locations_ok)


def score(*, title: str, location: str, description: str, remote: bool, employment: str,
          signal: str, cfg, today: date | None = None) -> Fit:
    reasons: list[str] = []
    tm = title_match(title, cfg)
    if tm < 0:
        return Fit(0, False, ["senior title"], "senior title")
    if tm == 0:
        return Fit(0, False, ["title doesn't match a target role"], "title mismatch")
    reasons.append(f"title +{tm}")
    if not location_ok(location, remote, cfg):
        return Fit(0, False, reasons + [f"location '{location}'"], "outside allowed locations and not remote")

    grad = cfg.graduation()
    av = cfg.availability
    if grad and (today or date.today()) < grad:
        if employment == "intern" and av.internships_remote_only and not remote:
            return Fit(0, False, reasons + ["internship not fully remote"], "on-site/hybrid internship before graduation")
        if employment != "intern" and av.fulltime_requires_late_start:
            text = f"{title}\n{description}".lower()
            markers = [*av.late_start_markers, str(grad.year)]
            if not any(m.lower() in text for m in markers):
                return Fit(0, False, reasons + [f"full-time, no sign it takes a {grad.year} start"],
                           "full-time start before graduation")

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
