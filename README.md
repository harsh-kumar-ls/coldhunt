# coldhunt

Five agents for a startup job hunt. coldhunt finds startups that just raised or
are hiring for your role (or, when nothing is posted, startups worth pitching),
finds the founder or hiring manager and a verified email, tailors a one-page
resume per role and checks it against an ATS score, then writes a short, human
cold email in your own voice and follows up, all from your own Gmail and all
behind your approval, which you can give from Telegram.

```
discover ─▶ score JD / pitch ─▶ find people ─▶ verify email ─▶ tailor resume ─▶ ATS gate ─▶ write ─▶ you approve ─▶ send
                                                                                                    (terminal, dashboard or Telegram)
                         stop on reply · pause on out-of-office · follow-ups on the days you set · pivot
```

## The agents

| # | Command | What it does |
|---|---|---|
| 1 | `coldhunt scrape` | Finds roles on Greenhouse, Lever, Ashby and Workable (Google via Serper), companies' own careers pages, a watchlist of boards and sites you name, YC-backed startups' own sites, funding news (TechCrunch, Inc42, Entrackr, Indian Startup News, and Google News results through Serper) and Google results for LinkedIn hiring posts. Reads the full JD and scores it 0-100. Deal-breakers skip a role outright: senior titles, locations you didn't allow, remote roles open only in another country, on-site internships before you graduate, full-time roles when you only want internships. **Open pitches** (`pitch.enabled`): a funded startup with nothing posted is scored on whether an intern could do real product work there, and the good ones get a pitch email. A company is looked up once; later runs spend no searches on it. |
| 2 | `coldhunt contacts` | Priority 1: founder or hiring manager. Priority 2: HR or recruiter (locked until priority 1 goes quiet). People come from the company's own team pages, Hunter and optionally Apollo; emails are verified with Reoon, ZeroBounce or Hunter. Unverified addresses are never used. |
| 3 | `coldhunt resume` | Parses the JD, runs **your** resume tool to write a one-page resume from **your** profile files, then checks the PDF: one page, readable text layer, email and phone as text, no GPA, and an ATS score. Below the bar it retries, feeding back only keywords your profile already supports; real gaps stay gaps. The PDF goes into a Drive folder. |
| 4 | `coldhunt write` | A short first email (length, subject length and case configurable) that copies the voice of your own example emails and the rules in `prompts/writer.md`, rotating angles (a product observation, the funding/hiring moment, a builder note) with proof from the tailored resume, and your text signature. When nothing true and specific fits, the model may answer "skip" and the contact is dropped. A linter rejects formal or AI-sounding drafts ("Dear", "please find attached", "passionate", "leverage"...) and long paragraphs, and has them rewritten. The resume link in email 1 is optional (`writer.resume_link_in_first_email`). |
| 5 | `coldhunt followup` | Follow-up 1 and 2 on the days you set (`followup.fu1_day`, `fu2_day`), each shorter than the last. Same Gmail thread, same inbox. With no reply by `pivot_day`, the priority 2 contact gets a fresh first email. |

Plus `coldhunt replies` (reads the threads: a reply stops the whole company,
an out-of-office pauses and resumes, a bounce or opt-out is suppressed),
`coldhunt send`, and `coldhunt run` / `coldhunt daemon` for everything in order.
`coldhunt contacts --retry` and `coldhunt resume --retry` take another pass at
the stuck ones. Every command takes `--dry-run`.

## Telegram

Approve from your phone instead of the terminal. Make a bot with @BotFather,
put `TELEGRAM_BOT_TOKEN` in `.env`, run `coldhunt telegram link` and send the
bot `/start`; that chat is the only one coldhunt listens to.

- Every draft arrives **in full, exactly as it will be sent**, with
  **Approve / Redraft / Skip company** buttons. The bot replies to each tap with
  what happened and when the email goes out.
- Approved emails can be pulled back before the window; every email that goes
  out is posted in full, so you don't need Gmail open to see what went where.
- When approved emails wait for a window, it tells you **when the machine must
  be awake**, and reminds you again before the window if coldhunt is running.
- `/status`, `/drafts`, `/approved` in the chat; `coldhunt telegram test|drafts|approved`.

`coldhunt daemon` answers taps within seconds between runs, and sends at once
if you approve inside an open send window.

## Mail watch

Interview invites, scheduled calls, assessments and offers land in email, often
from an inbox you never send from. `coldhunt mailwatch` reads every inbox under
`mailwatch.inboxes` (read-only) and posts each one to Telegram: what it is, the
company and role, when (and how long until), the meeting or test link, and what
you have to do. Each day at `digest_hour` it also lists what's coming up that week.

- The daemon runs it every `every_minutes` (30 by default), so a same-day
  invite isn't caught too late.
- Gmail search narrows the mail to hiring words. The model sorts it into
  interview, meeting, assessment, offer or none, so job alerts, newsletters and
  "we received your application" emails stay quiet. Without a model it uses the
  rules alone.
- Email is untrusted. It reaches the model fenced as data and with no tools.
  Only links to known meeting and test sites (Meet, Zoom, Teams, Calendly,
  HackerRank...) are shown, so a phishing link never becomes a tap.
- Set `tracker_csv` to your job tracker and each alert says which of your
  applications it is about.
- To watch an inbox you never send from, connect it read-only:
  `coldhunt connect you@gmail.com --read-only`.
- Try `coldhunt mailwatch --dry-run --days 3` first; it shows what would alert
  and sends nothing.

## Guardrails

- **You approve every first email** (`sending.require_approval: true`), in the
  terminal (`coldhunt outbox list|show|approve|edit|reject`), the local
  dashboard (`coldhunt dashboard`) or Telegram. Follow-ups: tier 1 waits for
  approval, tier 2 can auto-send.
- **Checked again right before sending:** send window in your timezone,
  suppressions, the contact still waiting for exactly this email, nobody at
  the company has replied, one live thread per company, the resume passed the
  ATS gate (and its link is in the email, if you want one there), the linter (so a hand edit can't add
  "Dear Sir" back), inbox connected and under its daily cap (tier 1 hard cap: 20).
- **Honesty:** the resume is written only from your profile files, the writer
  may only cite the tailored resume, and the model is told to invent nothing.
- **Untrusted text** (JDs, web pages, search results, replies) reaches the
  model fenced and labelled as data.
- **Privacy:** settings, keys, prompts with your emails, the database and
  tokens all live in your home folder and are gitignored. Google access uses
  `gmail.send`, `gmail.readonly` and `drive.file` (only files coldhunt creates).
- **Polite scraping:** public job-board APIs, RSS feeds and careers pages, each
  checked against the site's robots.txt first; LinkedIn and Y Combinator's own
  sites are never fetched. Job aggregators are never treated as companies.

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
   `APOLLO_API_KEY`, `ANTHROPIC_API_KEY`, `TELEGRAM_BOT_TOKEN`.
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

**Keep the machine awake for the send window.** Nothing sends while the laptop
sleeps or after a restart until the daemon is started again. On macOS run it as
`caffeinate -i coldhunt daemon --every 30`, plugged in with the lid open.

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
