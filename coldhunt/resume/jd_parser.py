"""The JD as structured JSON for the ATS gate.

A model call does the reading; a plain keyword pass is the fallback when the
model is unavailable, so the ATS gate always has something to check against.
"""

from __future__ import annotations

import re

FIELDS = ("must_have_skills", "preferred_skills", "tools", "core_responsibilities")

# Common tools and skills a PM posting names, for the no-model fallback.
KNOWN_TOOLS = (
    "sql", "python", "excel", "google sheets", "jira", "confluence", "figma", "miro", "notion",
    "amplitude", "mixpanel", "google analytics", "tableau", "looker", "power bi", "metabase",
    "postman", "git", "github", "slack", "asana", "linear", "clickup", "mongodb", "postgresql",
    "rest apis", "apis", "a/b testing", "aws", "gcp", "docker", "llm", "llms", "rag", "langchain",
    "langgraph", "openai", "claude", "chatgpt", "hotjar", "segment", "bigquery", "snowflake",
)
KNOWN_SKILLS = (
    "product management", "prd", "prds", "product requirements", "user research", "roadmap",
    "roadmaps", "prioritization", "stakeholder management", "data analysis", "analytics",
    "metrics", "okrs", "kpis", "experimentation", "wireframes", "wireframing", "user stories",
    "go-to-market", "gtm", "agile", "scrum", "b2b saas", "saas", "customer discovery",
    "competitive analysis", "market research", "communication", "problem solving",
    "requirements gathering", "data modelling", "data modeling", "machine learning", "ai",
    "generative ai", "product sense", "product analytics", "sprint planning", "documentation",
)


def _norm_list(value) -> list[str]:
    out: list[str] = []
    for item in value if isinstance(value, list) else []:
        if isinstance(item, str):
            s = re.sub(r"\s+", " ", item).strip(" .;:-•*")
            if s and len(s) <= 120 and s.lower() not in (o.lower() for o in out):
                out.append(s)
    return out[:25]


def normalize(data) -> dict:
    data = data if isinstance(data, dict) else {}
    return {k: _norm_list(data.get(k)) for k in FIELDS}


def fallback_parse(jd_text: str) -> dict:
    text = (jd_text or "").lower()

    def present(term: str) -> bool:
        return re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", text) is not None

    tools = [t for t in KNOWN_TOOLS if present(t)]
    skills = [s for s in KNOWN_SKILLS if present(s)]
    preferred_block = re.search(r"(nice to have|good to have|preferred|bonus|plus)(.{0,1500})", text, re.S)
    preferred = [s for s in skills if preferred_block and s in preferred_block.group(2)]
    must = [s for s in skills if s not in preferred]
    resp = []
    for line in (jd_text or "").splitlines():
        line = line.strip(" -•*\t")
        if 25 <= len(line) <= 200 and re.match(r"^(own|drive|work|define|build|write|partner|"
                                               r"collaborate|analy[sz]e|lead|manage|conduct|"
                                               r"translate|support|track|run|ship|create)\b", line, re.I):
            resp.append(line)
    return {"must_have_skills": must[:15], "preferred_skills": preferred[:10],
            "tools": tools[:15], "core_responsibilities": resp[:10]}


async def parse_jd(ctx, title: str, company: str, jd_text: str) -> dict:
    from coldhunt.untrusted import fence
    data = None
    if not ctx.dry_run:
        data = await ctx.llm.json(
            "Read this job description and pull out what an ATS would screen for. Use the posting's own "
            "short terms (\"SQL\", \"PRDs\", \"A/B testing\"), 1-4 words each, except "
            "core_responsibilities, which are short phrases.\n\n"
            + fence(f"{title} at {company}\n\n{jd_text[:9000]}", "job description")
            + '\n\nJSON: {"must_have_skills": [], "preferred_skills": [], "tools": [], '
              '"core_responsibilities": []}')
    parsed = normalize(data)
    if not any(parsed.values()):
        parsed = fallback_parse(jd_text)
        parsed["_source"] = "keywords"
    else:
        parsed["_source"] = "model"
    return parsed
