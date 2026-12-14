# OpenApply

A free, open-source job search agent you run yourself. It watches company career
pages, scores every role against your resume and tells you why, drafts honest
tailored answers, pre-fills application forms for you to review and submit, and
keeps your pipeline up to date from your inbox.

No subscription, no application credits, and your data stays on your machine.

```
openapply dashboard    # set your filters with clicks, then see your matches
openapply run          # find new jobs, score them, read replies, rebuild the dashboard
openapply list --why   # your best matches, with reasons and concerns
openapply kit 3f9a2c1  # tailored bullets + answers for one job
openapply apply 3f9a2c1  # opens the form, pre-fills it; you check it and press Submit
```

## Why another one

Paid auto-apply tools have a few common complaints: matches that don't fit,
location and seniority filters that get ignored, resumes stuffed with keywords,
no way to edit before submitting, and broad access to your Gmail. OpenApply is
built around the opposite choices:

| | OpenApply |
|---|---|
| **Cost** | Free. Public job board APIs, SQLite, and an optional model on a free tier (Groq, Gemini, OpenRouter) or local (Ollama). |
| **Match quality** | Hard filters that always hold (title, seniority and years asked, location, citizenship or clearance, visa sponsorship where you need it, posting age), and every score lists its reasons and concerns. |
| **Honest tailoring** | Drafts may reword and reorder your resume, never add to it. Each draft is checked for numbers and skills that aren't on your resume; a failing bullet falls back to your wording and the kit tells you. |
| **You stay in control** | Everything is a plain file you can edit before using it. The apply helper never ticks a box, never answers demographic questions, never creates accounts and never presses Submit. |
| **Inbox access** | Read-only IMAP with an app password. It never marks mail read, moves, labels or deletes anything. |
| **Your whole pipeline** | Applications you made elsewhere (another tool, LinkedIn, referrals) are picked up from their confirmation emails. |

## How it works

1. **Find** – pulls open roles from company boards on Greenhouse, Lever, Ashby,
   SmartRecruiters and Workday (experimental) using their public JSON endpoints.
   Keeps only titles you want, dedupes cross-posted roles, marks closed ones.
2. **Score** – compares each posting with your resume: skills weighted by how
   central they are to the posting (requirements count more than nice-to-haves),
   title, level, location and freshness. With a model configured, promising jobs
   also get a model review, blended 50/50 with the heuristic score.
3. **Kit** – for a job you pick: the resume bullets to lead with, a summary line,
   answers to common questions (why this company, why this role, a project,
   work authorization, notice period, salary, relocation), an optional cover
   letter, and a short note to a hiring manager that you can choose to send.
   Facts like work authorization are copied from your config, never generated.
4. **Apply** – opens the application page in a visible browser, fills the text
   fields it can map with confidence, attaches your resume, outlines what it
   filled (green) and the required fields left for you (orange). You review,
   fix, tick your own boxes and submit.
5. **Track** – reads hiring mail and moves applications forward: received,
   online assessment, interview, rejection, offer. Statuses only move forward,
   so an old confirmation can't undo an interview.
6. **Dashboard** – `data/report.html`: what needs you (assessments, interviews,
   follow-ups due), best new matches, all applications, response rate, and why
   jobs were filtered out.

## Setup (about 10 minutes)

Needs Python 3.10+.

```bash
git clone <this repo> openapply && cd openapply
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[pdf]"            # add ,apply for the form helper
openapply init                     # writes config.yaml (gitignored)
```

Your config starts empty: no job titles, places or companies are assumed, so
it fits whoever you are. Then:

1. **Resume.** Save it as `profile/resume.md` with each achievement as a `- `
   bullet under `## Experience` and `## Projects` headings (best results), or
   drop in `profile/resume.pdf`. Put the PDF you want attached to forms at
   the path in `profile.resume_upload`.
2. **About you.** Open `config.yaml` and fill in the `profile` section: your
   name and contact details, and the `facts` OpenApply copies word for word
   into form answers (work authorization, notice period, salary). Anything you
   leave as `[fill in]` stays blank in drafts for you to answer yourself.
3. **Filters.** Run `openapply dashboard` and open the **Filters** page. With
   clicks you set:
   - **Roles:** job titles to look for, and words that rule a title out
     (like senior or manager).
   - **Places:** countries, preferred cities, remote, other cities, and for
     each country whether you'd need a visa there. If you say yes, postings
     that say they don't sponsor are dropped for that country.
   - **Limits:** most years of experience a role can ask for, how old a
     posting can be, whether to skip roles needing citizenship or a
     clearance, and the lowest match score to show.
   - **Companies and skills:** paste careers-page links (OpenApply works out
     the job board), tick the optional starter list, list companies to skip
     and your must-have skills.

   Saving rewrites only the `search` and `sources` parts of `config.yaml` and
   keeps the old file as `config.yaml.bak`. The page only runs on your own
   computer (`127.0.0.1`), and you can edit `config.yaml` by hand instead.
4. **Check.** `openapply doctor` shows how your resume was read, which skills
   it found, and anything missing. `openapply check-sources` tests each
   company board; remove any that fail.
5. **Run.** `openapply run`, then `openapply dashboard` to see your matches.
   Change a filter later and the next run scores everything again.

### Optional: a model (free options)

```yaml
llm:
  provider: groq        # or gemini, openrouter, ollama, openai, custom
```

and export the key (`GROQ_API_KEY`, `GEMINI_API_KEY`, ...). Ollama needs no
key: `ollama pull llama3.1:8b`. Every response is cached and each run is capped
at `llm.max_calls_per_run` calls. Without a model, everything still works with
template drafts.

### Optional: inbox tracking

Gmail: turn on 2-Step Verification, create an app password at
https://myaccount.google.com/apppasswords, put your address in
`tracker.username`, and `export OPENAPPLY_IMAP_PASSWORD="..."`. Other
providers: set `tracker.imap_host`. To try it without connecting anything:
`openapply track --from path/to/mails/` reads `.eml` files or a Google Takeout
`.mbox`.

### Optional: the apply helper

```bash
pip install -e ".[apply]" && playwright install chromium
openapply kit <id> && openapply apply <id>
```

The browser profile is kept in `data/browser`, so sites remember you if you
sign in yourself.

### Run it on a schedule

- **Mac or Linux:** `examples/run-daily.sh` with cron, or the launchd file
  `examples/com.openapply.daily.plist`.
- **GitHub Actions** (use a private repo): `examples/github-actions/openapply.yml`.

## Commands

| Command | What it does |
|---|---|
| `init` | create `config.yaml` from the example |
| `doctor` | check config, resume parsing, model and inbox settings |
| `find` | fetch jobs from your boards (`--source lever` for one ATS) |
| `score` | score jobs (`--no-llm`, `--rescore`) |
| `list` | best matches (`--why`, `--all`, `--min 70`, `--status applied`) |
| `show <id>` | one job with its reasons (`--full` for the posting) |
| `kit <id>` | write tailored drafts to `data/kits/...` |
| `apply <id>` | pre-fill the form; you submit |
| `mark <id> <status>` | set a status by hand (`applied`, `skipped`, `interview`...) |
| `add-url <url>` | add and score one job from its link |
| `add-company <url>` | turn a careers page link into a config line |
| `check-sources` | test every configured board |
| `track` | update statuses from your inbox (`--from` for local files) |
| `dashboard` | open the dashboard and Filters page in your browser (`--filters`, `--port`) |
| `report` | write the dashboard as a static file (`--open`) |
| `run` | find + score + track + report |

## Privacy

- `config.yaml`, `profile/` and `data/` are in `.gitignore`. Never commit them.
- Job boards see a generic `openapply` user agent, never your details.
- Your resume goes to a model only if you configure one, and only for jobs that
  already pass your filters.

## Limits

- It finds jobs only on the boards you list. LinkedIn and Indeed aren't
  scraped (their terms forbid it).
- Workday support uses the endpoint career sites load themselves; it isn't an
  official API and may break.
- Form pre-fill handles standard text fields and file uploads. Custom
  dropdowns and multi-page portals (Workday applications) are left to you.

## Contributing

Issues and pull requests are welcome: new sources (Workable, Recruitee,
Personio, Hacker News "Who is hiring"), better email rules, more skills.
Run `pytest` before sending a change; tests use fixtures and need no network.

MIT licensed.
