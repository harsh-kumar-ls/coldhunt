"""The ATS gate for a tailored resume.

Reads the compiled PDF's text layer (what an ATS parser sees), then:
- hard checks: exactly one page, text extracts cleanly, email and phone are
  literal text, and no CGPA/GPA/grade anywhere (the candidate's strict rule);
- a 0-100 score: 75% deterministic keyword match (must-have skills, tools,
  preferred skills, weighted) and 25% contextual alignment (how many core
  responsibilities the bullets speak to).

A failed hard check makes the score 0, whatever the keywords say.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

# Equivalent spellings an ATS commonly folds together. Each group counts as
# one keyword; any spelling in the resume matches.
SYNONYMS = (
    ("prd", "prds", "product requirements document", "product requirement documents", "product specs", "specs"),
    ("a/b testing", "ab testing", "a/b tests", "experimentation", "experiments"),
    ("llm", "llms", "large language model", "large language models"),
    ("ai", "artificial intelligence", "generative ai", "genai"),
    ("ml", "machine learning"),
    ("api", "apis", "rest api", "rest apis"),
    ("js", "javascript"),
    ("okr", "okrs", "kpi", "kpis", "metrics"),
    ("roadmap", "roadmaps", "roadmapping"),
    ("data modelling", "data modeling", "data models"),
    ("user research", "customer research", "user interviews", "discovery"),
    ("prioritization", "prioritisation", "prioritizing"),
    ("go-to-market", "gtm", "go to market"),
    ("stakeholder management", "stakeholders"),
    ("google sheets", "sheets"),
    ("excel", "microsoft excel", "ms excel"),
    ("b2b saas", "saas", "b2b"),
    ("sql", "mysql", "postgresql", "postgres"),
    ("analytics", "data analysis", "product analytics", "analysis"),
)
_GRADE = re.compile(
    r"\b(c\.?\s?g\.?\s?p\.?\s?a|s\.?\s?g\.?\s?p\.?\s?a|\bgpa\b|grade point)\b"
    r"|\bpercentage\s*[:=-]?\s*\d"
    r"|\b\d{1,2}\.\d{1,2}\s*/\s*10\b|\b\d{1,2}(\.\d+)?\s*%\s*(marks|aggregate)", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(\+?\d[\d\s-]{8,}\d)")


@dataclass
class AtsReport:
    score: int
    passed: bool
    pages: int
    hard_failures: list[str] = field(default_factory=list)
    matched: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    missing_must: list[str] = field(default_factory=list)
    keyword_score: float = 0.0
    context_score: float = 0.0
    text_chars: int = 0

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in ("score", "passed", "pages", "hard_failures", "matched",
                                              "missing", "missing_must", "keyword_score",
                                              "context_score", "text_chars")}


def normalize_text(text: str) -> str:
    import unicodedata
    text = unicodedata.normalize("NFKC", text or "")
    text = text.replace("–", "-").replace("—", "-").replace("­", "")
    return re.sub(r"\s+", " ", text).lower()


def _variants(term: str) -> tuple[str, ...]:
    t = term.lower().strip()
    for group in SYNONYMS:
        if t in group:
            return group
    return (t,)


def has_term(text_norm: str, term: str) -> bool:
    for v in _variants(term):
        if re.search(r"(?<![a-z0-9])" + re.escape(v) + r"(?![a-z0-9])", text_norm):
            return True
    return False


def extract(pdf_path: str | Path) -> tuple[int, str]:
    """(page_count, text) via pypdf, falling back to pdftotext."""
    pdf_path = str(pdf_path)
    pages, text = 0, ""
    try:
        from pypdf import PdfReader
        reader = PdfReader(pdf_path)
        pages = len(reader.pages)
        text = "\n".join((p.extract_text() or "") for p in reader.pages)
    except Exception:
        pass
    if not text.strip():
        import shutil
        import subprocess
        if shutil.which("pdftotext"):
            try:
                text = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", pdf_path, "-"],
                                      capture_output=True, text=True, timeout=60).stdout
            except (subprocess.SubprocessError, OSError):
                text = ""
    return pages, text


def _stopless(phrase: str) -> list[str]:
    stop = {"the", "and", "to", "of", "a", "an", "in", "for", "with", "on", "our", "your", "we",
            "you", "will", "be", "is", "are", "as", "by", "from", "that", "this", "it", "at", "or",
            "across", "into", "their", "all", "new", "work", "working"}
    return [w for w in re.findall(r"[a-z][a-z0-9+/-]{2,}", phrase.lower()) if w not in stop]


def context_alignment(text_norm: str, responsibilities: list[str]) -> float:
    """Share of core responsibilities whose key words mostly appear in the resume."""
    if not responsibilities:
        return 1.0
    hits = 0
    for r in responsibilities:
        words = _stopless(r)
        if not words:
            continue
        found = sum(1 for w in words if re.search(r"(?<![a-z0-9])" + re.escape(w[:6]), text_norm))
        if found / len(words) >= 0.5:
            hits += 1
    return hits / max(1, len(responsibilities))


def score_text(text: str, parsed_jd: dict, *, pages: int, min_score: int = 80,
               forbid: list[str] = ()) -> AtsReport:
    hard: list[str] = []
    if pages != 1:
        hard.append(f"{pages} pages (must be exactly 1)")
    if len(text.strip()) < 400:
        hard.append("text layer nearly empty (not ATS-parseable)")
    if "(cid:" in text or "�" in text:
        hard.append("text layer has unmapped glyphs (cid/replacement characters)")
    if not _EMAIL.search(text):
        hard.append("no email address in the text layer")
    if not _PHONE.search(text):
        hard.append("no phone number in the text layer")
    grade = _GRADE.search(text)
    if grade:
        hard.append(f"grade/CGPA on the resume ('{grade.group(0).strip()}'): never allowed")
    for pattern in forbid:
        m = re.search(pattern, text, re.I)
        if m and not grade:
            hard.append(f"forbidden text on the resume ('{m.group(0)}')")

    norm = normalize_text(text)
    weights = (("must_have_skills", 0.6), ("tools", 0.25), ("preferred_skills", 0.15))
    total_w, got, matched, missing, missing_must = 0.0, 0.0, [], [], []
    for key, w in weights:
        terms = parsed_jd.get(key) or []
        if not terms:
            continue
        total_w += w
        hits = [t for t in terms if has_term(norm, t)]
        got += w * len(hits) / len(terms)
        matched += [t for t in hits if t not in matched]
        miss = [t for t in terms if t not in hits and t not in missing]
        missing += miss
        if key == "must_have_skills":
            missing_must += miss
    keyword = got / total_w if total_w else 1.0
    context = context_alignment(norm, parsed_jd.get("core_responsibilities") or [])
    score = round(100 * (0.75 * keyword + 0.25 * context))
    if hard:
        score = 0
    return AtsReport(score=score, passed=not hard and score >= min_score, pages=pages,
                     hard_failures=hard, matched=matched, missing=missing, missing_must=missing_must,
                     keyword_score=round(keyword, 3), context_score=round(context, 3),
                     text_chars=len(text))


def check_pdf(pdf_path: str | Path, parsed_jd: dict, *, min_score: int = 80, forbid: list[str] = ()) -> AtsReport:
    pages, text = extract(pdf_path)
    return score_text(text, parsed_jd, pages=pages, min_score=min_score, forbid=forbid)


def legit_missing(missing: list[str], profile_corpus: str) -> list[str]:
    """The missing keywords the candidate's own profile files already support:
    the only ones fed back for a rewrite. Everything else is a real gap and
    stays out of the resume."""
    norm = normalize_text(profile_corpus)
    return [k for k in missing if has_term(norm, k)]
