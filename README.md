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
openapply apply 3f9a2c1 --agent  # fills the whole form, page by page; you press Submit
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
   SmartRecruiters and Workday (experimental) using their public JSON endpoints,
   plus some big companies' own career sites (Amazon, Microsoft, Qualcomm,
   Adobe, Salesforce, Intel, NVIDIA). Keeps only titles you want, dedupes
   cross-posted roles, marks closed ones.
2. **Score** – compares each posting with your resume (or, if you keep several
   resumes for different roles, with each one whose roles fit the title, keeping
   the best): skills weighted by how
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
7. **Autopilot** – each morning: find, score, and queue your best new matches with
   a resume made for each. Press Fill all and each opens filled in its own tab,
   stopped before Submit (see "The daily autopilot" below).

## Quick start (Mac or Linux)

Paste this into Terminal once:

```bash
curl -fsSL https://raw.githubusercontent.com/PujaSridhar/openapply/main/install.sh | bash
```

(Prefer to read it first? Download `install.sh`, look it over, then run `bash install.sh`.)

It puts OpenApply in `~/openapply` with its own Python environment and browser, adds an
**OpenApply** launcher to your Desktop, and opens the dashboard's **Setup** page. There you:

1. **Upload your resume** (PDF). Its text is used for matching, the PDF is attached to forms, and
   the name, email, phone and links in it fill your details for you to check.
2. **Fill in About you**: contact details and the facts forms ask (work authorization, notice
   period, salary). They're copied word for word, never made up.
3. **Save a model key** (optional, Gemini's is free), a **job-site sign-in** and a **Gmail app
   password** (both optional). These go into your computer's password store (Keychain on a Mac),
   never into a file, and are never shown again.
4. Open **Filters** to pick roles, places and companies, then press **Find jobs** on the dashboard.

After that it's double-click OpenApply, press Find jobs, press Apply. Run the install command again
any time to update; your settings, resume and job list stay.

## Setup by hand (about 10 minutes)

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
2. **About you.** Fill in the dashboard's **Setup** page, or open `config.yaml` and fill in the `profile` section: your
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
   - **Limits:** most years of experience a role can ask for, how recent a
     posting must be (past 24 hours, 3 days, week, 2 weeks, month or any
     time), whether to skip roles needing citizenship or a clearance, and the
     lowest match score to show.
   - **Resumes:** one row per resume if you keep different ones for different
     roles (say ML in one, backend in another): a short name, the file, the
     PDF to upload if different, and the roles it's for. See below.
   - **Companies and skills:** paste careers-page links (OpenApply works out
     the job board), tick the optional starter list, list companies to skip
     and your must-have skills.
   - **Company career sites:** tick big companies that run their own careers
     site.

   Saving rewrites only the `search`, `sources` and `tracks` parts of `config.yaml` and
   keeps the old file as `config.yaml.bak`. The page only runs on your own
   computer (`127.0.0.1`), and you can edit `config.yaml` by hand instead.
4. **Check.** `openapply doctor` shows how your resume was read, which skills
   it found, and anything missing. `openapply check-sources` tests each
   company board; remove any that fail.
5. **Run.** `openapply run`, then `openapply dashboard` to see your matches.
   Change a filter later and the next run scores everything again.

### More than one resume

Put each resume in `profile/` (a `.md` with `- ` bullets reads best, a PDF
works) and add a row for it on the Filters page, or in `config.yaml`:

```yaml
tracks:
  - name: ML
    resume_file: profile/ml.pdf
    titles: [machine learning engineer, ai engineer, genai engineer]
  - name: SDE
    resume_file: profile/sde.pdf
    titles: [software engineer, backend engineer, frontend engineer, data engineer]
```

Every job is scored with each resume whose roles appear in its title, and the
best score wins. The dashboard shows which resume a match used, and `kit` and
`apply` use that resume and its PDF. A resume with no roles of its own uses the
job titles from the Roles section. With no rows, your one `profile.resume_file`
is used for everything.

### Posting age

The Filters page sets how recent a posting must be. On the dashboard, the links
above the matches (Past 24 hours, Past 3 days, Past week...) narrow what you
see without changing your settings. Ages come from each board's own date:
Lever, Ashby, SmartRecruiters, Amazon and Eightfold sites give the posting
date; Greenhouse gives the first-published date and falls back to the last
update; Workday only says "Posted 3 days ago", so its dates are to the day.
Postings with no date are kept by the setting and hidden by the dashboard links.

### Company career sites

Tick them on the Filters page, or list them in `config.yaml`:

```yaml
sources:
  sites: [amazon, microsoft, qualcomm, adobe, salesforce, intel, nvidia]
```

Each one is read the way its own search page reads it: a few small requests
per run, a pause between them, a plain `openapply` user agent and no sign-in.
Searches use your job titles and countries, so keep the titles list short.
Google, Apple and Meta aren't included: their pages need scripts or
per-visit tokens, and OpenApply doesn't work around that. To apply, the helper
opens the company's form; you sign in to your own account there and submit.

These endpoints aren't official APIs and can change. `openapply
check-sources` tells you which ones answer from your network.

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
`tracker.username`, and save the app password with `openapply creds mail`
(or `export OPENAPPLY_IMAP_PASSWORD="..."`). Other
providers: set `tracker.imap_host`. To try it without connecting anything:
`openapply track --from path/to/mails/` reads `.eml` files or a Google Takeout
`.mbox`.

### Optional: the apply agent

The apply agent fills a whole application form for you, page by page, and
stops before Submit. Press **Apply** on any match in the dashboard, or run
`openapply apply <id> --agent`.

```bash
pip install -e ".[pdf,apply]" && playwright install chromium
export GEMINI_API_KEY=your-key     # free key: https://aistudio.google.com/apikey
openapply dashboard                # start it from the same terminal
```

What happens:

1. A browser window opens on the job's application form, not just the
   posting (it presses Apply or Apply Manually if it has to, and looks inside
   embedded forms too). It uses its own profile in `data/browser`, so a site
   you sign in to stays signed in. Workday sites ask you to sign in or create
   an account first: the agent waits while you do that yourself, then carries
   on when you press Continue on its banner.
2. On each page it fills what your settings already answer (name, contact
   details, links, work authorization, sponsorship, notice period, salary,
   relocation, how you heard), uploads the resume chosen for that job, and
   reuses answers you gave to the same question before.
3. Whatever is left goes to the model in **one call for the whole page**. The
   model sees your facts, that job's resume and the questions. It doesn't see
   your name, email or phone. A choice must match one of the options, and a
   written answer that mentions a number or skill your resume doesn't show is
   left for you.
4. It presses Next / Continue / Save and Continue and repeats, Workday
   included. On the last page a banner asks you to read everything and press
   Submit yourself. Press **I submitted it** on the banner and the job is
   marked applied.

The agent's browser window stays open after a form is ready, so you can
finish it. Press **Apply** on another job and that one opens in a new tab of
the same window. Close all its tabs (or quit it with Cmd+Q) when you're done.
Search-as-you-type boxes, such as a location, get a few letters typed and the
matching suggestion picked.

The dashboard says what the last Apply did (for example how many answers it
filled, or that no form showed), and `data/agent.log` has the details.
Fields it filled get a green outline, and required ones it left get an orange
one. A log of what it filled and what it left, with the reason, is saved as
`agent-log.json` in the job's kit folder.

If the site shows an "I'm not a robot" check, that's yours to solve too. The
agent's note sits in the top corner, has a **Hide** button, and hides itself
while a puzzle is open, so it never covers the puzzle or its Verify button.

**What it never does, whatever the model says:** press Submit (or Apply,
Send, Finish, Confirm); solve human checks (captchas); type a password
anywhere but an application site's own sign-in page, and only the one you
saved (see below); press Create Account; tick or untick a checkbox (terms, consent,
declarations, job alerts); answer gender, race, ethnicity, disability,
veteran, age, criminal-history, signature or ID questions. Those fields are
never sent to the model.

**How many model calls an application takes.** A page needs one call only
if something on it isn't answered by your settings or a saved answer.

- Greenhouse, Lever, Ashby (one page): 0 or 1 call.
- Workday (4 to 6 pages): usually 1 to 3 calls, fewer once your answers to the
  standard questions are saved.

**Free quota.** Google sets each model's free daily allowance per project, and
it changes; see **Rate limit** in Google AI Studio for yours. The default
model, `gemini-3.1-flash-lite`, has had the larger free allowance; the Flash
models have had about 20 requests a day. Set `agent.daily_limit` to your
number and the agent stops using Gemini for the day once it's reached. If
Gemini says the quota is used up, it moves on to the next provider in the
list:

```yaml
agent:
  providers: [gemini, ollama]   # or [gemini, openai]
  models: {gemini: gemini-3.1-flash-lite}
  daily_limit: {gemini: 200}
```

- `ollama` runs a model on your own computer for free (https://ollama.com,
  then `ollama pull llama3.1:8b`). No key.
- `openai` needs `export OPENAI_API_KEY=...` and is paid per use; it defaults
  to `gpt-4.1-mini`.

The dashboard shows how many calls each provider has used today. With no
model available, the agent still fills everything your settings answer and
leaves the rest for you.

Keys are read only from environment variables, never from `config.yaml`.

The older helper, `openapply apply <id>` without `--agent`, fills only the
fields your settings answer and uses no model.

### A resume made for each job

When the apply agent fills a form, it uploads a copy of your resume arranged for that job: in each role and project the first bullet stays put and the rest follow in order of match, the best-matching projects come first, and in each skills line the skills the posting names come first. It never adds a word: every line is yours (a check refuses the PDF otherwise), and the PDF is real text that application sites can read.

The copy is laid out like a LaTeX resume: CMU Serif (shipped with OpenApply, so nothing to install), a centred name, ruled section titles, and dates and places flush right. It uses the same page size as your own PDF (`resume_upload`) and shrinks a little if needed so it fits in as many pages.

It works from your resume file. Markdown gives the best result:

```markdown
# Your Name
City | email | linkedin.com/in/you

## Work Experience

### Data Scientist | March 2026 – November 2026
Example Inc. | *Remote*
- What you did, with a number.

## Projects

### **Project:** what it is | github/project
- What it does.

## Technical Skills
**Languages:** Python, SQL, Go
```

`A | B` puts B flush right, `**bold**` and `*italic*` work. Plain text copied out of a PDF (what the Setup page saves) works too, so check the first PDF by eye. If it finds no sections, it says so and uploads your own PDF.

```bash
openapply tailor "openai applied ai"     # make it for one job and see what changed
```

The PDF and its text land in the job's kit folder (`data/kits/<job>/resume/`). Set `agent.tailored_resume` to `reword` to also use the kit's model rewordings (only ones that pass the honesty check: no number or skill that isn't on your resume), or `off` to always upload your own PDF. `agent.resume_page_size` is `auto` (your PDF's size), `A4` or `Letter`.

With several resumes, give each a track in `config.yaml` (its Markdown file, your PDF of it, and the job titles it's for); each job is matched and tailored with the resume whose titles fit it.

### Optional: let the agent sign in for you

Workday and some other sites make you sign in to apply. Save your login once
and the agent signs in by itself:

```bash
openapply creds set                  # asks for the email and password in the terminal
openapply creds set --site workday   # a separate login just for Workday sites
openapply creds show                 # lists what's saved (passwords are never shown)
openapply creds delete --site workday
```

The login goes into your computer's own password store (Keychain on a Mac;
the first time, macOS asks whether Python may use it: choose **Always
Allow**). It is never written to `config.yaml`, the database, the logs or the
dashboard, and never sent to a model. Type it only into `openapply creds set`,
never into a chat or a file.

How it's used:

- Only on the sign-in page of an application site: Workday
  (`myworkdayjobs.com`), Greenhouse, Ashby, Lever, SmartRecruiters, Eightfold,
  Amazon Jobs, plus any hosts you add to `agent.sign_in.extra_hosts`. The
  agent checks the page's real address, not what the page says, and types
  only into the top page, never into an embedded frame or pop-up.
- It picks the login saved for that exact host, then for that site
  (`--site workday`), then the default one.
- It tries the password once per site per application. If it doesn't work,
  or the site wants a human check or a code from your phone or an
  authenticator app, it stops and shows its note so you can finish.
- It signs in to accounts you already have. With
  `agent.sign_in.create_accounts: true` it fills a site's create-account form
  with your saved email and password, and leaves the terms box and the
  **Create Account** button for you. Workday's create-account form has a
  required terms box, so a new Workday account always needs that one click
  from you.

**Codes and links from your email.** If a site emails a sign-in code or a
verify link right after the agent signs in, the agent can read it from your
inbox and carry on. It uses the inbox settings above (`tracker.username`),
with a Gmail app password saved by `openapply creds mail` (in Keychain). To
make one: turn on 2-Step Verification for your Google account, open
https://myaccount.google.com/apppasswords, create one named OpenApply, and
paste the 16 letters into `openapply creds mail`. Safeguards:

- Inbox opened read-only: nothing is marked read, moved or deleted.
- Only mail sent to your address, arriving after the agent asked for the code
  and within 10 minutes.
- The sender's address (not its display name) must be the job site's own
  mail domain, or the company's own domain for its Workday site.
- Only when exactly one such email came in, holding exactly one code or one
  link, and a link must go to the same site. Anything else, it stops and you
  enter it.
- The code or link is never logged; the log says only which domain it came
  from. It only works for the application sites above, never banks or
  payment sites.

Turn either part off with `agent.sign_in.use_saved_login: false` or
`codes_from_email: false`.

**A note on passwords.** Many people reuse one password across job sites. If
one of those sites leaks it, every account with that password is at risk,
including any non-job account that shares it. A separate password per site
is safer, and `--site` lets you save one for each.

### Test it on live forms

```bash
openapply selftest
```

This opens a few real application forms from your job list (two per application site: Greenhouse, Ashby, Lever, Workday and so on), fills the first page with made-up details (Test Applicant, test.applicant@example.com), and closes each tab. It never presses Next, Submit or Sign In, never uploads a file, never signs in and never asks a model (add `--model` if you want that too). The report lands in `data/selftest-<date>.txt`: for each site, whether the form showed, how many fields were filled and left, whether a sign-in came first, and any error. It holds the sites' question labels and counts, nothing of yours, so you can share it in an issue to get a site fixed.

To check that your saved login works on a site that asks you to sign in first (Workday, for example), run `openapply selftest --site workday --sign-in`. It signs in with the login you saved with `openapply creds set`, stops the moment it's signed in, and fills nothing into your account. The report shows each sign-in step, never the password.

If anything crashes, OpenApply prints one line and keeps the details in `data/errors.log`.

### The daily autopilot

Each morning the autopilot finds new jobs, scores them, and adds your best new matches to a queue,
up to `autopilot.per_day` (10) waiting at a time and `autopilot.per_company` (2) from any one company. For each one it writes the kit and the resume made
for that job. That costs no model calls. You open the dashboard, press **Fill all**, and each job opens
in its own tab of the agent's browser, filled and stopped before Submit. You read each one and press
Submit yourself.

```bash
openapply autopilot          # try it once now: finds jobs and fills up your queue
openapply queue              # what's in the queue and where each job stands
openapply queue fill         # the same as Fill all on the dashboard
openapply queue skip <id>    # drop a job; it won't come back
openapply schedule --at 08:30   # writes the Mac's daily job and prints the two lines that turn it on
```

`openapply schedule` installs nothing by itself: it writes `data/com.openapply.autopilot.plist` and
prints the `cp` and `launchctl load` lines for you to run. If your Mac is asleep at that time, the run
happens when it wakes. Its output goes to `data/autopilot.log`, and a Mac notification says how many
jobs are ready. `openapply schedule --off` shows how to turn it off.

When a job needs you part-way (your own sign-in, a required question, a form that didn't show), it
stays in its tab with a note, and the next job starts, so one stuck form doesn't hold up the rest. The
queue marks it "Part-filled". Fill again on the dashboard reopens it. Mark applied (or the tracker,
from your inbox) takes a job out of the queue once you've submitted it.

Filling waits for your Fill all press by default: a form filled at 8 AM while you're away can time
out before you get to it, and a sign-in or a human check would sit waiting. Set `autopilot.fill:
morning` to fill straight after the morning run anyway.

### Run it on a schedule

- **The autopilot on a Mac:** `openapply schedule` (above).
- **Mac or Linux, finding only:** `examples/run-daily.sh` with cron, or the launchd file
  `examples/com.openapply.daily.plist`.
- **GitHub Actions** (use a private repo): `examples/github-actions/openapply.yml`.

## Commands

| Command | What it does |
|---|---|
| `init` | create `config.yaml` from the example |
| `doctor` | check config, resume parsing, model and inbox settings |
| `find` | fetch jobs from your boards (`--source lever` for one ATS, `--source sites` for company sites) |
| `score` | score jobs (`--no-llm`, `--rescore`) |
| `list` | best matches (`--why`, `--all`, `--min 70`, `--status applied`) |
| `show <id>` | one job with its reasons (`--full` for the posting) |
| `kit <id>` | write tailored drafts to `data/kits/...` |
| `apply <id>` | pre-fill the form; you submit (`--agent` fills every page with a model) |
| `creds set\|show\|delete\|mail` | save your job-site login and inbox app password in Keychain (`--site workday`) |
| `mark <id> <status>` | set a status by hand (`applied`, `skipped`, `interview`...); `<id>` can also be words, like `"notion data scientist"` |
| `tailor <job>` | make a resume PDF for one job: your resume with what the job asks for first (`--mode reword`) |
| `selftest` | try the apply agent on a few live forms per site, never submitting, and write a report (`--site workday`, `--url <link>`, `--per-site 3`) |
| `add-url <url>` | add and score one job from its link |
| `add-company <url>` | turn a careers page link into a config line |
| `check-sources` | test every configured board |
| `track` | update statuses from your inbox (`--from` for local files) |
| `dashboard` | open the dashboard and Filters page in your browser (`--filters`, `--port`) |
| `report` | write the dashboard as a static file (`--open`) |
| `run` | find + score + track + report |
| `autopilot` | the daily run: find + score + track, then queue your best new matches and make each one's resume (`--no-find`) |
| `queue [fill\|skip <id>]` | list the autopilot queue, fill all of it (each job in its own tab, stops before Submit), or skip a job |
| `schedule` | write the Mac's daily autopilot job and print the lines that turn it on (`--at 08:30`, `--off`) |

## Privacy

- `config.yaml`, `profile/` and `data/` are in `.gitignore`. Never commit them.
- Job boards see a generic `openapply` user agent, never your details.
- Your resume goes to a model only if you configure one, and only for jobs that
  already pass your filters.
- The apply agent sends the model that job's resume, your answers from
  `config.yaml` (work authorization, salary and so on) and the form's
  questions. Your name, email and phone are typed into the form, never sent
  to the model.
- Saved sign-ins and the inbox app password live in your system keyring
  (Keychain on a Mac). They are typed only into application sites' own
  sign-in pages and never logged, shown or sent to a model.

## Limits

- It finds jobs only on the boards you list. LinkedIn and Indeed aren't
  scraped (their terms forbid it).
- Workday and company-site support use the endpoints career sites load
  themselves; they aren't official APIs and may break.
- The apply agent was built and tested on recorded forms, not yet in a live
  browser. Workday's repeatable sections (each job and school under My
  Experience) and unusual custom widgets may be left to you.

## Contributing

Issues and pull requests are welcome: new sources (Workable, Recruitee,
Personio, Hacker News "Who is hiring"), more company sites, better email
rules, more skills.

**Adding a company site.** See `openapply/sources/sites/__init__.py`. If the
company runs Workday or Eightfold, it's one line in `WORKDAY_SITES` or
`EIGHTFOLD_SITES`. Otherwise add a module with `parse(payload)` and
`fetch(session, prefilter, search_terms, countries)`, save a sample response in
`tests/fixtures/`, and test `parse()` on it. Read only what the company's own
search page loads, without signing in; if a site blocks tools or needs tokens,
add it to `NOT_SUPPORTED` with the reason instead.
Run `pytest` before sending a change; tests use fixtures and need no network.

MIT licensed.
