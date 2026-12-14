# Plan: a free job agent that does more than the paid ones

Written 14 Dec 2026.

## What paid auto-apply agents do today

Taking Tsenta (YC S26) as the reference, from its own docs and two reviews
(Scoutify and LoopCV, both competitors, so read with that in mind):

- Watches about 50,000 company career pages (Workday, Greenhouse, Lever, Ashby and others).
- Rewrites the resume per job (Off / Honest / Aggressive), fills the form and submits it.
- Keeps a receipt of each application; matches recruiter emails to applications.
- Creates portal accounts and enters email one-time codes for you.
- Web, mobile, Chrome extension, iMessage/WhatsApp and an MCP connector.
- Price: 25 free applications, then $19 / $39 / $99 a month; fully automatic applying only on $99.

Complaints in the reviews: irrelevant matches ("only about 1% matched"),
location filters not respected, keyword-stuffed resumes, a review step with no
way to edit, a Gmail account blocked after granting access, lost credits,
charges after cancelling, and no interview prep or outreach.

## What "better" means here

1. **Free to run**: public ATS APIs, SQLite, optional free-tier or local model.
2. **Matches you can trust**: hard filters that always hold, with the reason
   written next to every job, kept and dropped.
3. **Honest drafts**: reword, never invent; checked automatically.
4. **You edit and you submit**: plain files, a visible browser, your press.
5. **Safe inbox access**: read-only, app password, nothing in the mailbox changes.
6. **One pipeline**: includes applications made anywhere, with follow-up reminders.
7. **Open source**: anyone can set it up with a config file and their resume.

## Architecture

```
config.yaml + profile/resume.md
        │
  find ─┼─ sources/ (greenhouse, lever, ashby, smartrecruiters, workday, url)
        │      └─ title prefilter, dedupe, closed-job tracking
        ▼
   SQLite (jobs, scores, applications, events, llm_cache)
        │
 score ─┼─ filters.py (hard rules) + match.py (weighted skills, level, location, freshness)
        │      └─ optional model review via any OpenAI-compatible API, cached, call-capped
 kit ───┼─ tailor.py (bullet ranking, fact answers, drafts, honesty check)
 apply ─┼─ apply.py (Playwright pre-fill; never boxes, never submit)
 track ─┼─ tracker.py (read-only IMAP or local .eml/.mbox → classify → match → status)
        ▼
 report → data/report.html
```

## v1 (built)

- Five sources plus single-link import, dedupe, closed-job marking.
- Hard filters: titles, seniority words, years asked, location by country and
  city with remote handling, citizenship and clearance, visa sponsorship per
  country, posting age, company exclude list.
- Explainable scoring; optional model review.
- Application kits with honesty check; fact-based answers.
- Apply helper (pre-fill, never submit).
- Inbox tracker with import of outside applications.
- HTML dashboard with a Filters page anyone can use with clicks, CLI, scheduling examples, tests on fixtures.
- A blank starting config, so the tool assumes nothing about who is using it.

## Next

- More sources: Workable, Recruitee, Personio, Hacker News "Who is hiring", YC Work at a Startup (if an API allows it).
- Interview prep pack per interview: company notes, likely questions from the posting, your matching stories.
- Outreach finder: suggest who to write to at a company (from public team pages), drafts only.
- Learning loop: response rate by score band, source and title, fed back into scoring.
- Resume PDF per job (LaTeX or HTML template) from the tailored bullets.
- Small local web UI over the same database.

## After the first live run (Dec 2026)

- Location now picks the best fit among a posting's places (preferred city > remote > country > other city).
- Postings that give no years but ask for a "proven track record" and the like get a concern and fewer level points.
- Failed boards print one summary line; the starter list dropped a board that had moved.
- Scores carry a scoring version, so rule changes rescore saved jobs.
- Posting-age quick picks on the Filters page and dashboard (past 24 hours to a month).
- Resume tracks: several resumes, each with its roles; the best-fitting one scores, drafts and uploads.
- Company career sites under `sources.sites` (Amazon, Eightfold: Microsoft, Qualcomm; Workday: Adobe, Salesforce, Intel, NVIDIA). Built on saved samples; untested against live sites until a user runs them.

- Apply agent (`openapply apply <id> --agent`, or Apply on the dashboard): fills every page of a form with one batched model call per page at most, reuses saved answers, counts calls per day, falls back from Gemini to Ollama or OpenAI, and never presses Submit, signs in, types passwords, ticks boxes or answers EEO questions.
