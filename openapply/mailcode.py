"""Read a job site's sign-in code or verification link from your inbox, the way you would.

Used only by the apply agent, only for the application sites in creds.SIGN_IN_HOSTS, and only
right after the agent itself asked that site for a code. The mailbox is opened read-only and
messages are fetched with BODY.PEEK, so nothing is marked read, moved or deleted.

A mail is used only when all of these hold:
- it arrived after the agent asked for the code (a minute of clock slack) and within 10 minutes;
- it was sent to your own address;
- the sender's address (not its display name) is at the job site's own mail domain, or at the
  company's domain when the page is that company's Workday site (intel.com for intel.wd1...);
- it is the only such mail, and it holds exactly one code or one link to the same site.
Anything else is left to you: the agent stops and shows its note. Codes and links are never logged.
"""
from __future__ import annotations

import email
import imaplib
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from html import unescape

from .creds import SIGN_IN_HOSTS, _matches, host_of, site_for_host

# Where each site's own mail comes from.
SENDER_DOMAINS = {
    "workday": ("myworkday.com", "workday.com", "myworkdayjobs.com"),
    "greenhouse": ("greenhouse.io", "greenhouse-mail.io"),
    "ashby": ("ashbyhq.com",),
    "lever": ("lever.co", "hire.lever.co"),
    "smartrecruiters": ("smartrecruiters.com",),
    "eightfold": ("eightfold.ai",),
    "amazon": ("amazon.jobs", "amazon.com"),
}
CODE_NEAR = re.compile(r"(code|passcode|otp|one[- ]time|verification|verify|pin)\b", re.I)
CODE = re.compile(r"(?<![A-Za-z0-9])([0-9]{4,8}|(?=[A-Z0-9]*[0-9])[A-Z0-9]{6,8})(?![A-Za-z0-9])")
LINK_WORDS = re.compile(r"verify|verification|confirm|activate|sign[- ]?in|log[- ]?in|magic", re.I)
HREF = re.compile(r"""href\s*=\s*["']([^"']+)["']""", re.I)
URL = re.compile(r"https://[^\s<>\"')\]]+")


@dataclass
class Found:
    kind: str          # "code", "link", or "none" (then `why` says what to tell her)
    value: str = ""
    domain: str = ""
    why: str = ""

    def __repr__(self) -> str:  # the code or link never shows up in a log or traceback
        return f"Found(kind={self.kind!r}, domain={self.domain!r}, why={self.why!r})"


def _domain(addr: str) -> str:
    return addr.rpartition("@")[2].lower().strip(">").rstrip(".")


def company_domain_ok(page_host: str, sender_domain: str) -> bool:
    """intel.wd1.myworkdayjobs.com may send from intel.com or mail.intel.com, not intel.evil.com."""
    parts = page_host.split(".")
    if len(parts) < 4 or not page_host.endswith(("myworkdayjobs.com", "myworkdaysite.com")):
        return False
    tenant = parts[0]
    sp = sender_domain.split(".")
    return len(sp) >= 2 and sp[-2] == tenant and sp[-1] in ("com", "net", "org", "io", "ai", "co", "in")


def sender_ok(page_url: str, sender_addr: str, extra_hosts=()) -> bool:
    host = host_of(page_url)
    site = site_for_host(host, extra_hosts)
    if not site:
        return False
    dom = _domain(sender_addr)
    domains = SENDER_DOMAINS.get(site, ()) + SIGN_IN_HOSTS.get(site, ()) + ((site,) if site not in SIGN_IN_HOSTS else ())
    same_company = ".".join(host.split(".")[-2:]) == ".".join(dom.split(".")[-2:])  # careers.microsoft.com
    return any(_matches(dom, d) for d in domains) or company_domain_ok(host, dom) or same_company


def link_ok(page_url: str, link: str, extra_hosts=()) -> bool:
    """Only https links to the same site as the page (its domain or a subdomain of it)."""
    if not link.lower().startswith("https://"):
        return False
    host, page_host = host_of(link), host_of(page_url)
    site = site_for_host(page_host, extra_hosts)
    if not site or site_for_host(host, extra_hosts) != site:
        return False
    if site == "workday":  # one company's Workday site, not another company's
        return host == page_host
    return True


def _parts(msg) -> tuple[str, str]:
    plain, html = [], []
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.get_content_maintype() == "multipart":
            continue
        try:
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        except Exception:
            continue
        if part.get_content_type() == "text/plain":
            plain.append(text)
        elif part.get_content_type() == "text/html":
            html.append(text)
    return "\n".join(plain), "\n".join(html)


def extract(subject: str, plain: str, html: str, page_url: str, extra_hosts=()) -> Found:
    text = plain or re.sub(r"<[^>]+>", " ", unescape(re.sub(r"(?is)<(style|script).*?</\1>", " ", html)))
    codes = set()
    for line in [subject] + text.splitlines():
        if CODE_NEAR.search(line):
            codes.update(m.group(1) for m in CODE.finditer(line))
        elif CODE.fullmatch(line.strip()):  # the code alone on its own line
            codes.add(line.strip())
    links = {unescape(u).rstrip(".,;") for u in HREF.findall(html) + URL.findall(plain)}
    links = {u for u in links if LINK_WORDS.search(u) and link_ok(page_url, u, extra_hosts)}
    if len(codes) == 1 and not links:
        return Found("code", codes.pop())
    if len(links) == 1 and not codes:
        return Found("link", links.pop())
    if codes or links:
        return Found("none", why="the email had more than one code or link, so it's yours to pick")
    return Found("none", why="the email had no code or link I could use")


def pick(mails: list, page_url: str, me: str, asked_at: datetime, extra_hosts=()) -> Found:
    """`mails`: parsed email.message.Message objects. Returns what to use, or why not."""
    me = (me or "").lower()
    lo, hi = asked_at - timedelta(minutes=1), asked_at + timedelta(minutes=10)
    hits, wrong_sender = [], False
    for msg in mails:
        try:
            when = parsedate_to_datetime(msg.get("Date")).astimezone(timezone.utc)
        except Exception:
            continue
        if not (lo <= when <= hi):
            continue
        to = [a.lower() for _, a in getaddresses(msg.get_all("To", []) + msg.get_all("Delivered-To", []))]
        if me and me not in to:
            continue
        sender = parseaddr(msg.get("From") or "")[1]
        subject = str(msg.get("Subject") or "")
        plain, html = _parts(msg)
        if not (CODE_NEAR.search(subject + plain[:2000]) or LINK_WORDS.search(subject)):
            continue
        if not sender_ok(page_url, sender, extra_hosts):
            wrong_sender = True
            continue
        hits.append((when, msg, subject, plain, html, _domain(sender)))
    if len(hits) > 1:
        return Found("none", why="more than one sign-in email came in, so it's yours to pick")
    if not hits:
        return Found("none", why="a sign-in email came from an address that isn't the job site's" if wrong_sender
                     else "no sign-in email from the job site came in")
    _, msg, subject, plain, html, dom = hits[0]
    found = extract(subject, plain, html, page_url, extra_hosts)
    found.domain = dom
    return found


def imap_password(tracker: dict) -> str:
    pw = os.environ.get(tracker.get("password_env") or "OPENAPPLY_IMAP_PASSWORD", "")
    if pw:
        return pw
    try:
        import keyring
        return keyring.get_password("openapply", "mail:password") or ""
    except Exception:
        return ""


def recent_mail(tracker: dict, newest: int = 30) -> list:
    """Today's newest messages in the inbox, read-only (nothing is marked read)."""
    user, pw = tracker.get("username"), imap_password(tracker)
    if not user or not pw:
        return []
    conn = imaplib.IMAP4_SSL(tracker.get("imap_host", "imap.gmail.com"), int(tracker.get("imap_port") or 993))
    out = []
    try:
        conn.login(user, pw)
        if conn.select("INBOX", readonly=True)[0] != "OK":
            return []
        since = (datetime.now() - timedelta(days=1)).strftime("%d-%b-%Y")
        _, data = conn.search(None, "SINCE", since)
        for num in (data[0] or b"").split()[-newest:]:
            _, parts = conn.fetch(num, "(BODY.PEEK[])")
            for part in parts or []:
                if isinstance(part, tuple):
                    out.append(email.message_from_bytes(part[1]))
    finally:
        try:
            conn.logout()
        except Exception:
            pass
    return out


def mail_ready(tracker: dict) -> bool:
    return bool(tracker.get("username")) and bool(imap_password(tracker))


def wait_for_code(tracker: dict, page_url: str, asked_at: datetime, extra_hosts=(), seconds: int = 150,
                  fetch=recent_mail, sleep=time.sleep) -> Found:
    """Look every 10 seconds for up to `seconds` for the site's code or link."""
    found = Found("none", why="no sign-in email from the job site came in")
    deadline = time.monotonic() + seconds
    while True:
        try:
            mails = fetch(tracker)
        except Exception:
            return Found("none", why="I couldn't read your inbox")
        found = pick(mails, page_url, tracker.get("username") or "", asked_at, extra_hosts)
        if found.kind != "none" or "no sign-in email" not in found.why or time.monotonic() >= deadline:
            return found
        sleep(10)
