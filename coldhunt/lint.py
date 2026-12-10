"""The anti-formal, anti-AI linter. The writer rewrites a draft until it
passes; the sender checks it again just before sending, so a hand edit
can't slip "Dear Sir" back in."""

from __future__ import annotations

import re

FORMAL = (
    "dear", "sir/madam", "sir or madam", "to whom it may concern", "respected",
    "hope this finds you", "hope this email finds you", "hope you're doing well",
    "hope you are doing well", "hope you're well", "writing to express my interest",
    "i am writing to", "i'm writing to", "express my interest", "please find attached",
    "please find my", "attached is my", "attached my resume", "best regards", "kind regards",
    "warm regards", "regards,", "yours sincerely", "yours truly", "sincerely", "esteemed",
    "kindly", "do the needful", "humbly", "thank you for your time and consideration",
    "thank you for considering", "looking forward to hearing from you",
    "i would love the opportunity", "i'd love the opportunity", "excited to apply",
    "i am excited", "i'm excited to",
)
AI_FLAVOUR = (
    "thrilled", "passionate", "passion for", "delve", "leverage", "leveraging", "reaching out",
    "reach out", "synergy", "synergies", "dynamic team", "fast-paced", "results-driven",
    "go-getter", "team player", "hardworking", "hard-working", "self-starter", "detail-oriented",
    "proven track record", "game changer", "game-changer", "cutting-edge", "cutting edge",
    "revolutionize", "revolutionise", "seamless", "seamlessly", "robust", "unlock", "unleash",
    "elevate", "empower", "transformative", "in today's", "ever-evolving", "tapestry", "testament to",
    "just bumping", "bumping this", "bump this", "just following up", "following up on my",
    "circling back", "circle back", "touch base", "just checking in", "quick question",
    "i know you're busy", "i know you are busy", "no pressure", "at the end of the day",
    "move the needle", "low-hanging fruit", "not only", "it's not just",
)
_PHRASES = tuple((p, re.compile(r"(?<![\w-])" + re.escape(p).replace("'", "['’]") + r"(?![\w-])", re.I))
                 for p in FORMAL + AI_FLAVOUR)
_URL = re.compile(r"https?://\S+", re.I)
_SENTENCES = re.compile(r"(?<=[.?!])\s+")
_DASH_BETWEEN_WORDS = re.compile(r"\s[-–—]{1,2}\s|[–—]")
_LIST_LINE = re.compile(r"^\s*(?:[-*•]|\d{1,2}[.)])\s+\S", re.M)
_MARKDOWN = re.compile(r"\*\*[^*\n]+\*\*|__[^_\n]+__|^\s*#{1,6}\s", re.M)
_GREETING = re.compile(r"^(hi|hey|hello)?\s*[\w.'-]{1,30},$", re.I)
_OPENS_WITH_ME = re.compile(r"^(i|i'm|i’m|i've|i’ve|my|me)\b", re.I)

ANGLES = ("product_observation", "funding_hiring", "builder_note")


def word_count(text: str) -> int:
    return len(_URL.sub("link", text or "").split())


def limits(step: int, angle: str, wcfg) -> tuple[int, int]:
    if step == 2:
        return 25, 40
    if step >= 3:
        return 15, 30
    if angle == "builder_note":
        return 20, wcfg.builder_note_max_words
    return wcfg.min_words, wcfg.max_words


def _blank_names(text: str, names) -> str:
    for n in names or ():
        if n and len(n) >= 3:
            text = re.sub(re.escape(n), " ", text, flags=re.I)
    return text


def lint(subject: str, body: str, *, step: int, wcfg, angle: str = "", names=(),
         resume_link: str = "", link_domains=("drive.google.com",)) -> list[str]:
    """Problems with one draft (body without the sign-off); [] when it may go out."""
    problems: list[str] = []
    text = _blank_names(f"{subject}\n{body}", names)
    hits = [p for p, rx in _PHRASES if rx.search(text)]
    if hits:
        problems.append("formal, cliché or AI-sounding wording: " + ", ".join(f'"{h}"' for h in hits[:5]))
    if _DASH_BETWEEN_WORDS.search(_URL.sub("", text)):
        problems.append("a dash between words; use a period or a comma")
    if "!" in _URL.sub("", text):
        problems.append("an exclamation mark")
    if _LIST_LINE.search(body) or _MARKDOWN.search(body):
        problems.append("formatting (a list, bold or a heading); write plain sentences")

    lo, hi = limits(step, angle, wcfg)
    n = word_count(body)
    if n > wcfg.hard_max_words:
        problems.append(f"{n} words; never more than {wcfg.hard_max_words}")
    elif n > hi:
        problems.append(f"{n} words; this one must be {hi} or fewer")
    elif n < lo:
        problems.append(f"{n} words; this one needs at least {lo}")

    if step == 1:
        if wcfg.subject_lowercase and subject != subject.lower():
            problems.append("subject must be all lowercase")
        lo_s, hi_s = wcfg.subject_min_words, wcfg.subject_max_words
        if not lo_s <= len(subject.split()) <= hi_s:
            problems.append(f"subject is {len(subject.split())} words; use {lo_s} to {hi_s}")
        if body.count("?") > 1:
            problems.append("more than one question; keep the one that matters")
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    content = [p for p in paragraphs if not _GREETING.match(p)]
    if content and _OPENS_WITH_ME.match(content[0]):
        problems.append('opens with "I"; open with them')
    for p in content:
        if len(_SENTENCES.split(p)) > 3 or word_count(p) > 40:
            problems.append("a paragraph runs past 2 phone lines; keep each to 1-2 short sentences")
            break

    links = [u.rstrip(".,)") for u in _URL.findall(body)]
    if step == 1 and resume_link and resume_link not in body:
        problems.append("the resume link is missing")
    others = [u for u in links if u != resume_link]
    if others:
        problems.append(f"links other than the resume: {others[:2]}")
    if len(links) > 1:
        problems.append("more than one link")
    bad_hosts = [u for u in links if not any(d in u for d in link_domains)]
    if bad_hosts:
        problems.append(f"link to a site outside link_domains: {bad_hosts[:1]}")
    return problems


def with_sign_off(body: str, first_name: str, signature: str = "") -> str:
    body = body.rstrip()
    lines = body.split("\n")
    if lines and lines[-1].strip().lower().rstrip(",") in {first_name.lower(), "thanks", "cheers", "best"}:
        body = "\n".join(lines[:-1]).rstrip()
    sign = signature.strip() or first_name
    return f"{body}\n\n{sign}" if sign else body


def without_sign_off(body: str, first_name: str, signature: str = "") -> str:
    body = (body or "").rstrip()
    sig = signature.strip()
    if sig and body.endswith(sig):
        return body[: -len(sig)].rstrip()
    lines = body.split("\n")
    if first_name and lines and lines[-1].strip() == first_name:
        return "\n".join(lines[:-1]).rstrip()
    return body
