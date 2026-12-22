"""`openapply selftest`: try the apply agent on a handful of live forms, and never submit.

It opens real application forms from your job list (a few per application site), fills
the first page with made-up test details, and writes a short report: whether the form
showed, how many fields it filled and left, whether a sign-in came first, and any error.
It never presses Next, Submit, Sign In or anything else, never uploads a file, never
signs in and never asks a model unless you add --model, and it closes each tab after.

The report holds the sites' own question labels and counts, nothing of yours, so it can
be shared to get a site fixed.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

# Made-up details: a test fill shows what the agent would do without putting you on any site.
TEST_VALUES = {
    "first_name": "Test", "last_name": "Applicant", "name": "Test Applicant",
    "email": "test.applicant@example.com", "phone": "5550100100",
    "linkedin": "https://www.linkedin.com/in/example", "github": "https://github.com/example",
    "website": "https://example.com", "current_location": "Bengaluru, Karnataka, India", "country": "India",
    "current_company": "Example Corp", "current_title": "Software Engineer",
    # made-up answers to the usual questions, so the test shows whether each kind of box takes one
    "notice_period": "2 weeks", "work_authorization": "Yes", "needs_sponsorship": "No",
    "willing_to_relocate": "Yes", "how_did_you_hear": "Company careers page",
}
# Left for you by design (legal, consent, identity questions, tick boxes): never counted as a failure.
YOURS = re.compile(r"yours to|self-identification", re.I)

FAMILIES = [  # (name, test on the form url's host)
    ("workday", re.compile(r"myworkday(jobs|site)\.com$")),
    ("greenhouse", re.compile(r"greenhouse\.io$")),
    ("ashby", re.compile(r"ashbyhq\.com$")),
    ("lever", re.compile(r"lever\.co$")),
    ("smartrecruiters", re.compile(r"smartrecruiters\.com$")),
    ("eightfold", re.compile(r"eightfold\.ai$|careers\.microsoft\.com$|careers\.qualcomm\.com$")),
    ("amazon", re.compile(r"amazon\.jobs$")),
]


def family(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    for name, rx in FAMILIES:
        if rx.search(host):
            return name
    return "other"


class Stop(Exception):
    """The test went as far as it goes (it never presses buttons)."""


class DryPage:
    """A BrowserPage that fills but never presses, uploads or waits for you."""

    def __init__(self, page):
        self.page = page
        self.signin = False
        self.upload_fields = 0
        self.stopped_at = ""

    def __getattr__(self, name):
        return getattr(self.page, name)

    def upload(self, ref, path):
        self.upload_fields += 1
        return True  # counted as "would upload your resume", not sent

    def click(self, text):
        self.stopped_at = f"would press '{text}' to go to the next page"
        raise Stop(self.stopped_at)

    def pause(self, message, choices, interrupt=None):
        if "Sign in or create" in message:
            self.signin = True
            self.stopped_at = "a sign-in or create-account page"
        elif message.startswith("I can't see an application form"):
            self.stopped_at = "a page with no application form on it"
        elif message.startswith("Ready for you"):
            self.stopped_at = "the end of the form (Submit is yours)"
        elif message.startswith("Some required questions"):
            self.stopped_at = "required questions left on page 1"
        else:
            self.stopped_at = message[:80]
        raise Stop(self.stopped_at)


def pick_jobs(db, per_site: int = 2, only: list[str] | None = None) -> list:
    """A few active jobs for each application site in your list, best matches first."""
    from .agent import form_url
    rows = db.conn.execute(
        """SELECT j.uid FROM jobs j LEFT JOIN scores s ON s.uid=j.uid WHERE j.active=1
           ORDER BY COALESCE(s.passed,0) DESC, COALESCE(s.total,0) DESC, j.last_seen DESC""").fetchall()
    picked: dict[str, list] = {}
    companies: set = set()
    for r in rows:
        job = db.get_job(r["uid"])
        fam = family(form_url(job))
        if only and fam not in only:
            continue
        bucket = picked.setdefault(fam, [])
        if len(bucket) >= per_site or (fam, job.company.lower()) in companies:
            continue  # spread over companies: each one's site can behave differently
        companies.add((fam, job.company.lower()))
        bucket.append(job)
    return [j for fam in sorted(picked) for j in picked[fam]]


def try_one(browser, cfg, db, job, *, use_model: bool = False, sign_in: bool = False, log=print) -> dict:
    """Fill page 1 of one live form with test details. With sign_in, it instead signs in with your saved
    login where the site asks for one, and stops right there (nothing is filled into your account)."""
    from .agent import AgentModel, BrowserPage, Result, SignIn, form_url, open_form, page_closed, run_agent
    from .resume import Resume
    url = form_url(job, cfg.sources.get("greenhouse"))
    row = {"company": job.company, "title": job.title, "site": family(url),
           "host": urlparse(url).hostname or "", "form": False, "sign_in": False, "filled": 0, "left": 0,
           "left_required": [], "left_yours": [], "model_calls": 0, "error": "", "seconds": 0}
    t0 = time.time()
    pg = None
    try:
        pg = browser.new_tab()
        row["form"] = bool(open_form(pg, url, log=lambda *a: None))
        page = DryPage(BrowserPage(pg))
        model = AgentModel(cfg, db) if use_model else None
        res = Result()
        signer = None
        if sign_in:
            lines: list[str] = []
            row["sign_in_log"] = lines
            real = SignIn(cfg, log=lines.append, rejected=getattr(browser, "rejected", None))  # one try per site per run

            def sign_and_stop(dry):
                outcome, why = real(dry.page)  # the real page: signing in presses the site's own buttons
                row["signed_in"] = outcome == "done"
                if why:
                    lines.append("  " + why)
                dry.stopped_at = "after signing in" if outcome == "done" else "at sign-in"
                raise Stop()  # never fill test details into your real account
            signer = sign_and_stop
        try:
            run_agent(page, job, values=dict(TEST_VALUES), facts={}, resume=Resume(text=""),
                      resume_upload=_test_resume(cfg.data_dir), model=model, db=db, track="selftest",
                      max_pages=1, log=lambda *a: None, result=res, signer=signer)
        except Stop:
            pass
        row["sign_in"] = page.signin
        row["box_errors"] = list(getattr(page, "errors", []) or [])
        row["stopped_at"] = page.stopped_at
        for p in res.pages:
            row["filled"] += len(p["filled"])
            row["left"] += len(p["left"])
            lr, ly = sort_left(p["left"])
            row["left_required"] += lr
            row["left_yours"] += ly
        row["model_calls"] = res.model_calls
        if not row["form"] and not row["sign_in"]:
            row["note"] = "no form found on the page"
    except Exception as e:
        if pg is not None and page_closed(e):
            row["error"] = "the tab closed"
        else:
            row["error"] = f"{type(e).__name__}: {str(e).splitlines()[0][:200]}" if str(e) else type(e).__name__
    finally:
        row["seconds"] = round(time.time() - t0, 1)
        try:
            if pg is not None and not pg.is_closed():
                pg.close()  # nothing filled here is ever sent
        except Exception:
            pass
    return row


def _test_resume(data_dir: Path) -> Path:
    """A stand-in file so resume boxes count as answered. The self-test never uploads anything."""
    path = Path(data_dir) / "selftest-resume.pdf"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"%PDF-1.4\n% OpenApply self-test stand-in, never uploaded\n")
    return path


def sort_left(left: list[dict]) -> tuple[list[str], list[str]]:
    """Required fields left empty: (ones the tool should have answered, ones that are yours by design).
    The same question is listed once, and tick boxes are grouped into one line."""
    gaps, yours, boxes, seen = [], [], [], set()
    for s in left:
        if not s.get("required"):
            continue
        label = re.sub(r"\s+", " ", s.get("label") or "").strip()
        key = (label.lower().rstrip(" *"), s.get("reason"))
        if key in seen:
            continue
        seen.add(key)
        if s.get("ftype") == "checkbox":
            boxes.append(label[:40])
            continue
        (yours if YOURS.search(s.get("reason") or "") else gaps).append(f"{label[:70]} ({s.get('reason')})")
    if boxes:
        more = "…" if len(boxes) > 6 else ""
        yours.append(f"{len(boxes)} required tick box{'es' if len(boxes) > 1 else ''}: {'; '.join(boxes[:6])}{more}")
    return gaps, yours


def verdict(row: dict) -> str:
    if row["error"]:
        return "ERROR"
    if "signed_in" in row:
        return "SIGNED IN" if row["signed_in"] else "SIGN-IN FAILED"
    if row["sign_in"]:
        return "SIGN-IN"
    if not row["form"] and not row["filled"]:
        return "NO FORM"
    if row["filled"] == 0:
        return "EMPTY"
    return "OK" if not row["left_required"] else "PARTLY"


def report(rows: list[dict]) -> str:
    when = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    counts: dict[str, int] = {}
    for r in rows:
        counts[verdict(r)] = counts.get(verdict(r), 0) + 1
    out = [f"OpenApply selftest, {when}. {len(rows)} form(s); nothing was submitted.",
           "Summary: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())), ""]
    for r in rows:
        out.append(f"[{verdict(r)}] {r['site']} · {r['company']} · {r['title'][:60]} · {r['host']}")
        out.append(f"    form {'yes' if r['form'] else 'no'}, filled {r['filled']}, left {r['left']}, "
                   f"sign-in first {'yes' if r['sign_in'] else 'no'}, model calls {r['model_calls']}, "
                   f"{r['seconds']}s")
        for q in r["left_required"][:10]:
            out.append(f"    left (required): {q}")
        for q in r.get("left_yours", [])[:6]:
            out.append(f"    yours by design: {q}")
        if r.get("stopped_at"):
            out.append(f"    stopped at: {r['stopped_at']}")
        for line in r.get("sign_in_log", [])[:12]:
            out.append(f"    sign-in:{line}")
        for e in r.get("box_errors", [])[:3]:
            out.append(f"    why a box refused: {e}")
        if r.get("note"):
            out.append(f"    {r['note']}")
        if r["error"]:
            out.append(f"    error: {r['error']}")
    out += ["", "Send this file to get the failing sites fixed. It has the sites' questions and counts only."]
    return "\n".join(out)


def save_report(rows: list[dict], data_dir: Path) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    path = data_dir / f"selftest-{stamp}.txt"
    path.write_text(report(rows), encoding="utf-8")
    (data_dir / f"selftest-{stamp}.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    return path
