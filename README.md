# coldhunt

Five agents for a startup job hunt. coldhunt finds startups that just raised or
are hiring for your role, finds the founder or hiring manager and a verified
email, tailors a one-page resume per role and checks it against an ATS score,
then writes a short, human cold email in your own voice and follows up, all
from your own Gmail and all behind your approval.

```
discover ─▶ score JD ─▶ find people ─▶ verify email ─▶ tailor resume ─▶ ATS gate ─▶ write ─▶ you approve ─▶ send
                                                                                                    │
                       stop on reply · pause on out-of-office · follow up day 3 & 7 · pivot to HR day 10
```

## The agents

| # | Command | What it does |
|---|---|---|
| 1 | `coldhunt scrape` | Finds roles on Greenhouse, Lever, Ashby and Workable (Google via Serper), YC-backed startups' own sites, TechCrunch / Inc42 / Entrackr funding news, and Google results for LinkedIn hiring posts. Reads the full JD and scores it 0-100. Deal-breakers skip a role outright: senior titles, locations you didn't allow, on-site internships before you graduate, full-time roles that don't take your batch. |
| 2 | `coldhunt contacts` | Priority 1: founder or hiring manager. Priority 2: HR or recruiter (locked until priority 1 goes quiet). People come from the company's own team pages, Hunter and optionally Apollo; emails are verified with Reoon, ZeroBounce or Hunter. Unverified addresses are never used. |
| 3 | `coldhunt resume` | Parses the JD, runs **your** resume tool to write a one-page resume from **your** profile files, then checks the PDF: one page, readable text layer, email and phone as text, no GPA, and an ATS score. Below the bar it retries, feeding back only keywords your profile already supports; real gaps stay gaps. The PDF goes into a Drive folder. |
| 4 | `coldhunt write` | A 50-90 word first email that copies the voice of your own example emails, rotating three angles (a product observation, the funding/hiring moment, a short builder note) with 1-2 proof points from the tailored resume. A linter rejects formal or AI-sounding drafts ("Dear", "please find attached", "passionate", "leverage"...) and has them rewritten. |
| 5 | `coldhunt followup` | Day 3: a 25-40 word follow-up with something new. Day 7: a 15-30 word close-the-loop. Same Gmail thread, same inbox. Day 10 with no reply: the HR contact gets a fresh first email. |

Plus `coldhunt replies` (reads the threads: a reply stops the whole company,
an out-of-office pauses and resumes, a bounce or opt-out is suppressed),
`coldhunt send`, and `coldhunt run` / `coldhunt daemon` for everything in order.
Every command takes `--dry-run`.

## Guardrails

- **You approve every first email** (`sending.require_approval: true`), in the
  terminal (`coldhunt outbox list|show|approve|edit|reject`) or the local
  dashboard (`coldhunt dashboard`). Follow-ups: tier 1 waits for approval,
  tier 2 can auto-send.
- **Checked again right before sending:** send window in your timezone,
  suppressions, the contact still waiting for exactly this email, nobody at
  the company has replied, one live thread per company, the resume passed the
  ATS gate and its link is in the email, the linter (so a hand edit can't add
  "Dear Sir" back), inbox connected and under its daily cap (tier 1 hard cap: 20).
- **Honesty:** the resume is written only from your profile files, the writer
  may only cite the tailored resume, and the model is told to invent nothing.
- **Untrusted text** (JDs, web pages, search results, replies) reaches the
  model fenced and labelled as data.
- **Privacy:** settings, keys, prompts with your emails, the database and
  tokens all live in your home folder and are gitignored. Google access uses
  `gmail.send`, `gmail.readonly` and `drive.file` (only files coldhunt creates).
- **Polite scraping:** public job-board APIs and RSS feeds; LinkedIn and
  Y Combinator's own sites are never fetched.

## Setup

```bash
git clone https://github.com/harsh-kumar-ls/coldhunt.git && cd coldhunt
python3 -m venv .venv && .venv/bin/pip install -e .   # add [api] for the Anthropic API
mkdir ~/coldhunt-home && cd ~/coldhunt-home && ~/path/to/coldhunt/.venv/bin/coldhunt init
```

1. **Google:** create an OAuth client (Desktop app) in Google Cloud, enable the
   Gmail API and Google Drive API, put the ID and secret in `.env`.
2. **Keys in `.env`:** `SERPER_API_KEY` (discovery), `REOON_API_KEY` or
   `ZEROBOUNCE_API_KEY` (verification), optionally `HUNTER_API_KEY`,
   `APOLLO_API_KEY`, `ANTHROPIC_API_KEY`.
3. **Model:** by default coldhunt uses your Claude Code login (`claude -p`, no
   tools). With `ANTHROPIC_API_KEY` set it calls the Anthropic API instead
   (`claude-opus-5-5`, with server-side fallback on a declined request).
4. **`coldhunt.yaml`:** who you are, your inboxes and tiers, target roles,
   keywords, locations, graduation date, resume workspace.
5. **Your voice:** paste 3-5 of your own cold emails into
   `prompts/email_examples.md`. Nothing is written until you do.
6. **Your resume tool:** copy `examples/tailor-cv.md` into your resume
   project's `.claude/commands/` and point `resume.workspace` at that project.
   Or use any tool with `resume.adapter: command`.
7. **Connect inboxes:** `coldhunt connect you@example.com --drive` (the one
   holding the resume folder), then each tier 2 inbox without `--drive`.
8. `coldhunt run --dry-run --scrape`, then `coldhunt run`, then
   `coldhunt daemon --every 30` to keep it going.

## State machine

Roles: `DISCOVERED → JD_QUALIFIED | SKIPPED → CONTACTS_FOUND | NO_CONTACTS → CLOSED`.
Contacts: `CONTACT_VERIFIED → RESUME_READY | NEEDS_REVIEW → QUEUED → SENT →
FU1_QUEUED → FU1_SENT → FU2_QUEUED → FU2_SENT → EXHAUSTED`, with `REPLIED`,
`OOO_PAUSED` and `CANCELLED` reachable after sending. A row only moves along
an allowed edge, atomically, and every move is logged (`coldhunt status`,
dashboard).

## Tests

```bash
.venv/bin/pip install -e ".[dev]" && .venv/bin/python -m pytest -q
```

## License

MIT. See LICENSE.
