"""Read your inbox (read-only) and keep every application's status current.

- Connects with IMAP using an app password, opens folders read-only and fetches
  with BODY.PEEK, so it never marks mail as read, moves, labels or deletes anything.
- Classifies hiring mail: application received, online assessment, interview
  request, rejection, offer.
- Matches each mail to one of your applications by company and role, and only
  to jobs you applied to or let the agent fill. When it can't tell which one (two
  roles at the same company, a role it doesn't know), it marks nothing and lists
  the mail for you on the dashboard.
- Applications you made elsewhere (another tool, LinkedIn, a referral) are added
  from their mail when you have no application at that company, so your whole
  pipeline lives in one place.
"""

from __future__ import annotations

import email
import hashlib
import imaplib
import mailbox
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path

from .models import Job, norm
from .text import html_to_text


@dataclass
class Mail:
    message_id: str
    date: str  # ISO
    sender_name: str
    sender_addr: str
    subject: str
    body: str


# ---- classification ------------------------------------------------------------------

RULES: list[tuple[str, list[str]]] = [
    ("offer", [r"pleased to (extend|offer)", r"offer letter", r"extend (you )?an offer", r"job offer"]),
    ("rejected", [
        r"unfortunately", r"not (be )?moving forward", r"move forward with other candidates",
        r"decided (not to|to not) (proceed|move forward)", r"pursue other candidates", r"not been selected",
        r"were not selected", r"position has been filled", r"regret to inform", r"will not be progressing",
        r"no longer under consideration", r"other applicants whose", r"closer match",
    ]),
    ("oa", [
        r"hackerrank", r"codesignal", r"codility", r"hackerearth", r"testgorilla", r"mettl", r"imocha", r"karat",
        r"coderpad", r"online assessment", r"coding (assessment|challenge|test)", r"technical assessment",
        r"take[- ]home", r"assessment (link|invitation|invite)", r"complete (the|this|an|your) assessment",
    ]),
    ("interview", [
        r"schedule (a|an|your|the)?\s*(call|interview|chat|conversation|meeting|time)", r"interview (invitation|invite|request)",
        r"invite you to (an? )?(interview|call|chat)", r"calendly\.com", r"goodtime\.io", r"(phone|recruiter|technical) screen",
        r"(move|moving|advance|progress) (you )?(forward |ahead )?to the next (round|stage)", r"invite you to the next",
        r"your availability", r"availability for (a|an) ", r"would like to (speak|talk|chat|meet) with you",
        r"interview (is )?(scheduled|confirmed)", r"interview (is )?tomorrow",
    ]),
    ("applied", [
        r"thank(s| you) for (applying|your application)", r"application (has been )?(received|submitted)",
        r"(we|we've|we have) received your application", r"thank(s| you) for (your )?interest in",
        r"successfully submitted", r"your application (to|for|at) ", r"application confirmation",
    ]),
]
NOT_HIRING = re.compile(r"job alert|jobs for you|recommended jobs|new jobs matching|newsletter|webinar|unsubscribe from job alerts",
                        re.I)


def classify(mail: Mail) -> str | None:
    subject = mail.subject or ""
    text = f"{subject}\n{mail.body[:5000]}".lower()
    if NOT_HIRING.search(subject):
        return None
    for kind, patterns in RULES:
        if any(re.search(p, text) for p in patterns):
            # "thanks for applying ... unfortunately" is a rejection; RULES order already handles that.
            # Guard: a confirmation mail that merely says "we'll review and schedule an interview if..."
            if kind == "interview" and re.search(r"if (your|you).{0,60}(match|selected|qualif)", text) and \
                    any(re.search(p, text) for p in RULES[-1][1]):
                return "applied"
            return kind
    return None


# ---- company detection ------------------------------------------------------------------

# Services that send hiring mail for many employers (applicant tracking systems, mail senders, job
# boards). Their names are never taken as the employer: that's how many Workday employers would
# collapse into one "Workday" application.
PLATFORMS = (
    "greenhouse", "lever", "ashbyhq", "ashby", "myworkday", "myworkdayjobs", "myworkdaysite", "workday",
    "smartrecruiters", "workablemail", "workable", "icims", "jobvite", "successfactors", "sapsf", "taleo",
    "oraclecloud", "bamboohr", "recruitee", "breezy", "jazzhr", "applytojob", "hirebridge", "ultipro",
    "ukg", "paylocity", "paycom", "adp", "dayforce", "ceridian", "brassring", "kenexa", "avature",
    "eightfold", "phenom", "cornerstoneondemand", "csod", "teamtailor", "personio", "rippling", "gusto",
    "zohorecruit", "freshteam", "manatal", "pinpointhq", "comeet", "gem", "hire", "applicantemails",
    "applicantstack", "applicantpro", "ccsend", "constantcontact", "sendgrid", "mailchimp", "mailgun",
    "sparkpost", "amazonses", "hubspot", "mandrill", "linkedin", "indeed", "glassdoor", "ziprecruiter",
    "wellfound", "dice", "monster", "naukri", "instahyre", "hirist", "cutshort", "tsenta", "simplify",
    "hackerrank", "codesignal", "codility", "hackerearth", "testgorilla", "mettl", "karat", "calendly",
    "goodtime", "gmail", "googlemail", "outlook", "hotmail", "yahoo", "icloud", "protonmail",
)
NOT_A_COMPANY = re.compile(
    r"^(no[ -]?reply|do[ -]?not[ -]?reply|donotreply|noreply|notifications?|mailer|mailer daemon|portal|inbox|"
    r"candidate|candidates|applicant|applicants|applicantemails|recruiting|recruitment|recruiter|careers?|jobs?|"
    r"talent|talent acquisition|hiring|hiring team|hr|human resources|people|people team|team|support|info|"
    r"admin|system|automated|updates?|alerts?|your|our|us|the|this role|this position|you|me)$|"
    r"(recruitee|workday|greenhouse|lever|ashby|icims|smartrecruiters|applicant ?emails?|-inbox)\b", re.I)


def is_platform(name: str) -> bool:
    n = norm(name or "")
    if not n or len(n) < 2 or NOT_A_COMPANY.search(n) or NOT_A_COMPANY.search(name or ""):
        return True
    squashed = n.replace(" ", "")
    return any(squashed == p or squashed.startswith(p) and len(squashed) - len(p) <= 6 for p in PLATFORMS)


_C = r"(?P<c>[A-Z0-9][\w&.'\- ]{0,40}?)"  # a company name: starts with a capital or digit
_END = r"(?=\s*(?:[!.,|:\-–—]|$|\bfor\b|\bis\b|\bhas\b|\bwas\b|\babout\b|\band\b))"
SUBJECT_COMPANY = [
    re.compile(rf"(?i:application to) {_C} (?i:(?:was |has been )?successfully submitted)"),
    re.compile(rf"(?i:(?:thank you|thanks) for (?:applying|your application|your interest)(?: in [^|]*?)? (?:to|at|with|in)) {_C}{_END}"),
    re.compile(rf"(?i:your (?:job )?application (?:to|at|with)) {_C}{_END}"),
    re.compile(rf"(?i:application (?:to|at|with)) {_C}{_END}"),
    re.compile(rf"(?i:update from) {_C} (?i:about)"),
    re.compile(rf"(?i:(?:interview|assessment) (?:with|at|from)) {_C}{_END}"),
    re.compile(rf"(?i:your) {_C} (?i:interview)"),
    re.compile(rf"(?i:interest in) [^|]{{3,80}}? (?i:at) {_C}{_END}"),
    re.compile(rf"(?i:application for) [^|]{{3,80}}? (?i:at) {_C}{_END}"),
    re.compile(rf"(?i:reference number)\s*[-–:]\s*{_C}{_END}"),
    re.compile(rf"^{_C}\s*[|:\-–]\s*(?i:application|your application|thank)"),
]
BODY_COMPANY = [
    re.compile(rf"(?i:thank you for (?:applying|your application|your interest)(?: (?:in|for) [^.\n]{{3,80}}?)? (?:to|at|with|in)) {_C}{_END}"),
    re.compile(rf"(?i:your (?:interest in|application (?:to|with|at))) {_C}{_END}"),
    re.compile(rf"(?i:on behalf of) {_C}{_END}"),
    re.compile(rf"(?i:(?:position|role|opening|job) (?:at|with)) {_C}{_END}"),
]
NAME_NOISE = re.compile(r"\b(recruiting|recruitment|careers?|talent( acquisition)?|hiring( team)?|jobs?|team|hr|"
                        r"people|no-?reply|notifications?|via greenhouse|via lever|via ashby|via workday|at|the)\b", re.I)
ROLE_WORD = re.compile(r"\b(engineer|engineering|scientist|analyst|developer|manager|intern|internship|designer|"
                       r"specialist|associate|consultant|architect|researcher|lead|administrator|programmer|"
                       r"technician|sre|devops|mlops|director|officer|coordinator|representative|fellow|"
                       r"apprentice|trainee|graduate|scientist|head|staff|principal|member of technical staff)\b", re.I)
_R = r"(?P<r>[A-Z][\w/&,()+.'\- ]{2,80}?)"
ROLE_PATTERNS = [
    re.compile(rf"(?i:(?:for|to) the (?:role|position) of) {_R}(?=[.!,\n]| at | with |$)"),
    re.compile(rf"(?i:(?:for|to|in|about) the) {_R} (?i:role|position|opening|job)\b"),
    re.compile(rf"(?i:(?:role|position|job title)\s*:)\s*{_R}(?=\n|$| at | -)"),
    re.compile(rf"(?i:application for) {_R} (?i:at) "),
    re.compile(rf"(?i:interest in) {_R} (?i:at) "),
    re.compile(rf"^{_R}\s*\|\s*(?i:your application)"),
]


def _clean_company(c: str) -> str | None:
    c = re.sub(r"\s+", " ", c or "").strip(" .-|:")
    if not c or is_platform(c) or ROLE_WORD.search(c) and len(c.split()) > 2:
        return None
    return c


def guess_company(mail: Mail) -> str | None:
    """The employer, from the subject, then the body, then the sender. Never a sending service
    (Workday, Greenhouse, a mail service) or a no-reply address: those send for many employers."""
    subject = re.sub(r"\s+", " ", mail.subject or "")
    for rx in SUBJECT_COMPANY:
        m = rx.search(subject)
        if m and _clean_company(m.group("c")):
            return _clean_company(m.group("c"))
    body = re.sub(r"[ \t]+", " ", mail.body[:3000] or "")
    for rx in BODY_COMPANY:
        m = rx.search(body)
        if m and _clean_company(m.group("c")):
            return _clean_company(m.group("c"))
    domain = (mail.sender_addr.split("@")[-1] if "@" in mail.sender_addr else "").lower()
    parts = [p for p in domain.split(".") if p]
    core = parts[-2] if len(parts) >= 2 else (parts[0] if parts else "")
    if core and len(core) > 1 and not any(is_platform(p) for p in parts[:-1]) and not is_platform(core) \
            and not any(w in domain for w in ("mail.", "email.", "e.", "notifications.", "bounce")):
        return core.capitalize()
    name = re.sub(r"\s+", " ", NAME_NOISE.sub(" ", mail.sender_name or "")).strip(" -|@")
    if name and not re.search(r"@", name):
        return _clean_company(name)
    return None


def guess_role(mail: Mail) -> str | None:
    """A role only from clear wording that names a job ("for the Data Engineer role"); else None."""
    subject = re.sub(r"\s+", " ", mail.subject or "")
    for text in (subject, mail.body[:2000] or ""):
        for rx in ROLE_PATTERNS:
            m = rx.search(text)
            if m:
                role = m.group("r").strip(" .-,")
                if ROLE_WORD.search(role) and not re.match(r"(?i)(applying|thank|your|our|this|the|a|an)\b", role):
                    return role
    return None


ROLE_UNKNOWN = "(role not named in the mail)"
PLACEHOLDER_TITLES = (ROLE_UNKNOWN, "(role from email)", "(from email)")
TITLE_STOP = {"the", "and", "of", "for", "a", "an", "to", "in", "at", "with", "on"}
LEGAL = re.compile(r"\b(inc|llc|ltd|limited|corp|corporation|co|company|pvt|private|plc|gmbh|services|technologies|"
                   r"technology|labs|group|holdings|com)\b")


def _words(text: str) -> list[str]:
    return [w for w in norm(text).split() if w and w not in TITLE_STOP]


def _core_title(title: str) -> str:
    """"Data Scientist II, Risk and Compliance (RCS)" -> "Data Scientist II": what a mail usually repeats."""
    return re.split(r"\s[-–|]\s|,|\(|/ ", title or "")[0]


def _found(words: list[str], hay: str) -> float:
    if not words:
        return 0.0
    return sum(1 for w in words if re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", hay)) / len(words)


def company_names(company: str, source: str = "", url: str = "") -> set[str]:
    """Ways a mail may name the company: "Amazon.com Services LLC" -> amazon com services llc, amazon."""
    names = set()
    full = norm(company or "")
    if len(full) >= 3:
        names.add(full)
    core = re.sub(r"\s+", " ", LEGAL.sub(" ", full)).strip()
    if len(core) >= 3:
        names.add(core)
    if source == "sites" and url:  # company career sites list jobs under many legal names; the web address is one
        from urllib.parse import urlparse
        host = (urlparse(url).hostname or "").split(".")
        if len(host) >= 2 and len(host[-2]) >= 3:
            names.add(host[-2])
    return names


def tracked_applications(db):
    """Applications a hiring mail may be about: ones you sent, and ones the agent filled for you
    (a confirmation mail for those means you pressed Submit). Jobs you only found are never touched."""
    return db.conn.execute(
        """SELECT a.uid, a.status, a.updated_at, j.company, j.title, j.source, j.url FROM applications a
           JOIN jobs j ON j.uid=a.uid
           WHERE a.status IN ('applied','oa','interview','offer','rejected')
              OR (a.status NOT IN ('skipped','withdrawn')
                  AND a.uid IN (SELECT uid FROM events WHERE kind='agent' AND uid IS NOT NULL))""").fetchall()


def match_application(db, mail: Mail, company: str | None, explain: bool = False):
    """The one application this mail is about, or None. With explain=True: (uid, why), where why is
    "" (matched), "none" (no application at that company) or a sentence saying why it's unsure."""
    hay = norm(f"{mail.sender_name} {mail.sender_addr} {mail.subject} {mail.body[:3000]}")
    sender = norm(mail.sender_addr).replace(" ", "")
    guessed = norm(company or "")
    cands = []
    for r in tracked_applications(db):
        names = company_names(r["company"], r["source"], r["url"] or "")
        if any(guessed == n or re.search(rf"(?<![a-z0-9]){re.escape(n)}(?![a-z0-9])", hay)
               or (len(n.replace(" ", "")) > 3 and n.replace(" ", "") in sender) for n in names):
            cands.append(r)

    def out(uid, why):
        return (uid, why) if explain else uid

    if not cands:
        return out(None, "none")
    scored = []
    for r in cands:
        core_words = _words(_core_title(r["title"]))
        extra = [w for w in _words(r["title"]) if w not in core_words]
        # (how much of the title's main part the mail names, how much of the rest, whether there is a rest)
        scored.append((_found(core_words, hay), _found(extra, hay), bool(extra), r))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    best_core, best_extra, has_extra, best = scored[0]
    rivals = [x for x in scored[1:] if x[0] >= best_core - 0.001]
    # Two roles whose main part the mail names equally ("Data Scientist II" and "Data Scientist II, Selection")
    # count as one only when the mail also names the rest of one of them.
    told_apart = has_extra and best_extra >= 0.6 and all(x[1] < 0.3 for x in rivals)
    if best_core >= 0.6 and (not rivals or told_apart):
        return out(best["uid"], "")
    role = guess_role(mail)
    if len(cands) == 1 and best["source"] == "email" and best["title"] in PLACEHOLDER_TITLES:
        return out(best["uid"], "")  # added from an earlier mail that didn't name the role: same company, same one
    if len(cands) == 1:
        # Your only application at this company; a mail that names no other role is about it.
        if not role or _found(_words(_core_title(best["title"])), norm(role)) >= 0.5:
            return out(best["uid"], "")
        return out(None, f"it names the role \"{role[:60]}\", which isn't your {best['company']} application "
                         f"({best['title'][:60]})")
    company_name = best["company"]
    return out(None, f"you have {len(cands)} applications at {company_name} and the mail doesn't say which role")


# ---- reading mail ------------------------------------------------------------------

def _decode(value) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return str(value)


def _body(msg) -> str:
    plain, html = [], []
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.get_content_maintype() == "multipart" or part.get("Content-Disposition", "").startswith("attachment"):
            continue
        try:
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        except Exception:
            continue
        (plain if part.get_content_type() == "text/plain" else html if part.get_content_type() == "text/html" else []).append(text)
    return "\n".join(plain) if plain else html_to_text("\n".join(html))


def parse_message(raw: bytes | email.message.Message) -> Mail:
    msg = raw if isinstance(raw, email.message.Message) else email.message_from_bytes(raw)
    name, addr = parseaddr(_decode(msg.get("From")))
    try:
        date = parsedate_to_datetime(msg.get("Date")).astimezone(timezone.utc).isoformat()
    except Exception:
        date = datetime.now(timezone.utc).isoformat()
    subject = re.sub(r"\s+", " ", _decode(msg.get("Subject"))).strip()  # a folded header can keep its line break
    mid = (msg.get("Message-ID") or "").strip() or hashlib.sha1(f"{addr}{date}{subject}".encode()).hexdigest()
    return Mail(message_id=mid, date=date, sender_name=name, sender_addr=addr.lower(), subject=subject, body=_body(msg))


def read_imap(cfg_tracker: dict, log=print) -> list[Mail]:
    from .mailcode import imap_password
    password = imap_password(cfg_tracker)  # the environment variable, else Keychain (openapply creds mail)
    user = cfg_tracker.get("username")
    if not user or not password:
        raise RuntimeError("Set tracker.username in config.yaml and save the app password with "
                           f"`openapply creds mail` (or the {cfg_tracker.get('password_env')} environment variable).")
    since = (datetime.now() - timedelta(days=int(cfg_tracker.get("lookback_days") or 30))).strftime("%d-%b-%Y")
    mails: list[Mail] = []
    conn = imaplib.IMAP4_SSL(cfg_tracker.get("imap_host", "imap.gmail.com"), int(cfg_tracker.get("imap_port") or 993),
                            timeout=60)  # a stalled connection gives up instead of hanging the morning run
    try:
        conn.login(user, password)
        for folder in cfg_tracker.get("folders") or ["INBOX"]:
            quoted = f'"{folder}"' if " " in folder else folder
            typ, _ = conn.select(quoted, readonly=True)  # read-only: nothing in the mailbox changes
            if typ != "OK":
                log(f"  ! could not open folder {folder}")
                continue
            typ, data = conn.search(None, "SINCE", since)
            ids = (data[0] or b"").split()[-800:]
            for num in ids:
                typ, parts = conn.fetch(num, "(BODY.PEEK[])")  # PEEK: does not mark as read
                for part in parts or []:
                    if isinstance(part, tuple):
                        mails.append(parse_message(part[1]))
    finally:
        try:
            conn.logout()
        except Exception:
            pass
    return mails


def read_local(path: Path) -> list[Mail]:
    """Read .eml files from a folder, or an .mbox file (e.g. from Google Takeout)."""
    mails = []
    if path.is_dir():
        for f in sorted(path.glob("*.eml")):
            mails.append(parse_message(f.read_bytes()))
    elif path.suffix == ".mbox":
        for msg in mailbox.mbox(str(path)):
            mails.append(parse_message(msg))
    else:
        mails.append(parse_message(path.read_bytes()))
    return mails


KIND_TO_STATUS = {"applied": "applied", "oa": "oa", "interview": "interview", "rejected": "rejected", "offer": "offer"}


LABEL = {"applied": "confirmed", "oa": "assessment", "interview": "interview", "rejected": "rejected", "offer": "offer"}


def process_mails(db, mails: list[Mail], import_unknown: bool = True, log=print, dry_run: bool = False) -> dict:
    """Read hiring mail and move applications forward. Never changes your inbox. With dry_run, only
    says what it would mark."""
    stats = {"read": len(mails), "hiring": 0, "matched": 0, "imported": 0, "unmatched": 0, "unsure": 0,
             "already_seen": 0, "changes": [], "unsure_mail": []}
    for mail in sorted(mails, key=lambda m: m.date):
        if db.seen_message(mail.message_id):
            stats["already_seen"] += 1
            continue
        kind = classify(mail)
        if not kind:
            continue
        stats["hiring"] += 1
        company = guess_company(mail)
        uid, why = match_application(db, mail, company, explain=True)
        imported = False
        if not uid and why == "none" and import_unknown and company and not is_platform(company):
            role = guess_role(mail) or ROLE_UNKNOWN
            job = Job(source="email", source_id=hashlib.sha1(f"{norm(company)}|{norm(role)}".encode()).hexdigest()[:12],
                      company=company, title=role, url="", description="")
            if not dry_run and not db.get_job(job.uid):
                db.upsert_jobs([job])
            stats["imported"] += 1
            imported = True
            uid = job.uid
        if uid:
            stats["matched"] += 1
            job = db.get_job(uid)
            role = guess_role(mail)
            if job and job.source == "email" and job.title in PLACEHOLDER_TITLES and role and not dry_run:
                db.conn.execute("UPDATE jobs SET title=? WHERE uid=?", (role, uid))  # a later mail named it
                db.conn.commit()
                job = db.get_job(uid)
            name = f"{job.company}: {job.title}" if job else f"{company}: {guess_role(mail) or '(from email)'}"
            stats["changes"].append({"job": name, "kind": LABEL[kind], "date": mail.date[:10], "new": imported})
            if not dry_run:
                db.add_event(uid, kind, at=mail.date, subject=mail.subject, sender=mail.sender_addr,
                             message_id=mail.message_id)
                db.set_status(uid, KIND_TO_STATUS[kind], at=mail.date)
        else:
            unsure = why not in ("none", "")
            stats["unsure" if unsure else "unmatched"] += 1
            if unsure:
                stats["unsure_mail"].append({"subject": mail.subject, "kind": LABEL[kind], "date": mail.date[:10],
                                             "why": why})
            if not dry_run:
                db.add_event(None, kind, at=mail.date, subject=mail.subject, sender=mail.sender_addr,
                             message_id=mail.message_id, detail=f"unsure: {why}" if unsure else "")
    return stats


# ---- starting the inbox over --------------------------------------------------------------------

MAIL_KINDS = ("applied", "oa", "interview", "rejected", "offer")


def start_over(db, apply: bool = False) -> dict:
    """Undo what earlier inbox runs did, so the next `openapply track` reads the same mail again with
    today's matching. Removes applications that were added from mail, sets jobs whose status came only
    from mail back to not applied, and forgets which mails were read. Jobs you applied to with the agent
    or marked yourself keep their status. With apply=False it only reports."""
    marks = ",".join("?" * len(MAIL_KINDS))
    added = db.conn.execute("""SELECT j.uid, j.company, j.title, a.status FROM jobs j
                               LEFT JOIN applications a ON a.uid=j.uid WHERE j.source='email'
                               ORDER BY j.company""").fetchall()
    reset = []
    rows = db.conn.execute(f"""SELECT DISTINCT e.uid, j.company, j.title, a.status FROM events e
                               JOIN jobs j ON j.uid=e.uid JOIN applications a ON a.uid=e.uid
                               WHERE j.source!='email' AND e.sender!='' AND e.kind IN ({marks})""",
                           MAIL_KINDS).fetchall()
    for r in rows:
        ev = db.conn.execute("SELECT kind, at, sender FROM events WHERE uid=?", (r["uid"],)).fetchall()
        if any(e["kind"] == "agent" for e in ev):
            continue  # the agent filled it: its status is your Submit, not only a mail's say-so
        mail_times = {e["at"] for e in ev if e["kind"] in MAIL_KINDS and e["sender"]}
        status_times = [e["at"] for e in ev if e["kind"].startswith("status:")]
        if status_times and all(t in mail_times for t in status_times) and r["status"] != "new":
            reset.append(r)
    mails = db.conn.execute(f"SELECT COUNT(*) AS n FROM events WHERE sender!='' AND kind IN ({marks})",
                            MAIL_KINDS).fetchone()["n"]
    if apply:
        uids = [r["uid"] for r in added]
        for u in uids:
            for table in ("events", "queue", "scores", "applications", "jobs"):
                db.conn.execute(f"DELETE FROM {table} WHERE uid=?", (u,))
        for r in reset:
            db.conn.execute("UPDATE applications SET status='new', applied_at=NULL WHERE uid=?", (r["uid"],))
            db.conn.execute("DELETE FROM events WHERE uid=? AND kind LIKE 'status:%'", (r["uid"],))
        db.conn.execute(f"DELETE FROM events WHERE sender!='' AND kind IN ({marks})", MAIL_KINDS)
        db.conn.commit()
    return {"added": [dict(r) for r in added], "reset": [dict(r) for r in reset], "mails": mails}
