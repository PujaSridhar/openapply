"""Read your inbox (read-only) and keep every application's status current.

- Connects with IMAP using an app password, opens folders read-only and fetches
  with BODY.PEEK, so it never marks mail as read, moves, labels or deletes anything.
- Classifies hiring mail: application received, online assessment, interview
  request, rejection, offer.
- Matches each mail to an application by company; applications you made
  elsewhere (another tool, LinkedIn, a referral) are added from their
  confirmation mail, so your whole pipeline lives in one place.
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

ATS_DOMAINS = ("greenhouse.io", "lever.co", "ashbyhq.com", "myworkday.com", "myworkdayjobs.com", "workday.com",
               "smartrecruiters.com", "workablemail.com", "workable.com", "icims.com", "jobvite.com",
               "successfactors", "taleo.net", "bamboohr.com", "recruitee.com", "breezy.hr", "gmail.com",
               "googlemail.com", "outlook.com", "hotmail.com", "yahoo.com", "linkedin.com", "indeed.com",
               "wellfound.com", "tsenta.com", "hackerrank.com", "codesignal.com", "calendly.com", "goodtime.io",
               "notifications", "mail.", "email.")
NAME_NOISE = re.compile(r"\b(recruiting|recruitment|careers?|talent( acquisition)?|hiring( team)?|jobs?|team|hr|"
                        r"people|no-?reply|notifications?|via greenhouse|via lever|via ashby|at|the)\b", re.I)
SUBJECT_COMPANY = [
    re.compile(r"application to (?P<c>[^,:|!\n]+?) (?:was |has been )?successfully submitted", re.I),
    re.compile(r"(?:thank you|thanks) for (?:applying|your application|your interest) (?:to|at|with|in) (?P<c>[A-Z][\w&.\- ]{1,40}?)(?:[!.,|:\-]|$| for| -)", re.I),
    re.compile(r"your application (?:to|at|with) (?P<c>[A-Z][\w&.\- ]{1,40}?)(?:[!.,|:\-]|$| for)", re.I),
    re.compile(r"^(?P<c>[A-Z][\w&.\- ]{1,40}?)\s*[|:\-–]\s*(?:application|your application|thank)", re.I),
    re.compile(r"(?:interview|assessment) (?:with|at|from) (?P<c>[A-Z][\w&.\- ]{1,40}?)(?:[!.,|:\-]|$| is| for)", re.I),
    re.compile(r"your (?P<c>[A-Z][\w&.\- ]{1,40}?) interview", re.I),
]
ROLE_PATTERNS = [
    re.compile(r"(?:for|position of|role of|the) (?:the )?(?P<r>[A-Z][\w/&,()+\- ]{3,70}?) (?:role|position|opening)", re.I),
    re.compile(r"application (?:for|to) (?:the )?(?P<r>[A-Z][\w/&,()+\- ]{3,70}?) (?:at|with) ", re.I),
]


def guess_company(mail: Mail) -> str | None:
    for rx in SUBJECT_COMPANY:
        m = rx.search(mail.subject or "")
        if m:
            c = m.group("c").strip(" .-")
            if c and norm(c) not in ("your", "our", "us", "the", "this role"):
                return c
    domain = (mail.sender_addr.split("@")[-1] if "@" in mail.sender_addr else "").lower()
    if domain and not any(a in domain for a in ATS_DOMAINS):
        core = domain.split(".")
        core = core[-2] if len(core) >= 2 else core[0]
        if core and len(core) > 1:
            return core.capitalize()
    name = NAME_NOISE.sub(" ", mail.sender_name or "")
    name = re.sub(r"\s+", " ", name).strip(" -|@")
    if name and len(name) > 1 and not re.search(r"@", name):
        return name
    return None


def guess_role(mail: Mail) -> str | None:
    for rx in ROLE_PATTERNS:
        m = rx.search(f"{mail.subject}\n{mail.body[:1500]}")
        if m:
            return m.group("r").strip()
    return None


def match_application(db, mail: Mail, company: str | None) -> str | None:
    """Find the application this mail is about."""
    rows = db.conn.execute(
        """SELECT a.uid, a.status, a.updated_at, j.company, j.title FROM applications a JOIN jobs j ON j.uid=a.uid
           WHERE a.status NOT IN ('skipped')""").fetchall()
    hay = norm(f"{mail.sender_name} {mail.sender_addr} {mail.subject} {mail.body[:2000]}")
    cands = []
    for r in rows:
        c = norm(r["company"])
        if len(c) < 3:  # too short to find safely in free text
            continue
        compact = c.replace(" ", "")
        if (company and norm(company) == c) or re.search(rf"(?<![a-z0-9]){re.escape(c)}(?![a-z0-9])", hay) \
                or (len(compact) > 3 and compact in norm(mail.sender_addr).replace(" ", "")):
            cands.append(r)
    if not cands:
        return None
    # Prefer applications you've actually sent, then the one whose title appears in the mail.
    def rank(r):
        title_hit = sum(1 for w in norm(r["title"]).split() if len(w) > 3 and w in hay)
        sent = r["status"] in ("applied", "oa", "interview")
        return (sent, title_hit, r["updated_at"] or "")
    return max(cands, key=rank)["uid"]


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
    subject = _decode(msg.get("Subject"))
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


def process_mails(db, mails: list[Mail], import_unknown: bool = True, log=print) -> dict:
    stats = {"read": len(mails), "hiring": 0, "matched": 0, "imported": 0, "unmatched": 0, "already_seen": 0}
    for mail in sorted(mails, key=lambda m: m.date):
        if db.seen_message(mail.message_id):
            stats["already_seen"] += 1
            continue
        kind = classify(mail)
        if not kind:
            continue
        stats["hiring"] += 1
        company = guess_company(mail)
        uid = match_application(db, mail, company)
        if not uid and import_unknown and kind in ("applied", "oa", "interview", "rejected", "offer") and company:
            role = guess_role(mail) or "(role from email)"
            job = Job(source="email", source_id=hashlib.sha1(f"{norm(company)}|{norm(role)}".encode()).hexdigest()[:12],
                      company=company, title=role, url="", description="")
            existing = db.get_job(job.uid)
            if not existing:
                db.upsert_jobs([job])
                stats["imported"] += 1
            uid = job.uid
        if uid:
            stats["matched"] += 1
            db.add_event(uid, kind, at=mail.date, subject=mail.subject, sender=mail.sender_addr,
                         message_id=mail.message_id)
            db.set_status(uid, KIND_TO_STATUS[kind], at=mail.date)
        else:
            stats["unmatched"] += 1
            db.add_event(None, kind, at=mail.date, subject=mail.subject, sender=mail.sender_addr,
                         message_id=mail.message_id)
    return stats
