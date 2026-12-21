"""Your job-site sign-in, kept in your computer's own password store (Keychain on a Mac).

`openapply creds set` asks for an email and password in the terminal and hands them to the
system keyring. The password is never written to config.yaml, the database, the logs, the
dashboard or the repo, and it is never sent to a model. The agent only types it into the
password box of an application site's own sign-in page (see SIGN_IN_HOSTS).

Use a different password for each job site if you can: `openapply creds set --site workday`
(or a full host such as intel.wd1.myworkdayjobs.com) saves one just for that site.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from urllib.parse import urlparse

from .config import ConfigError

SERVICE = "openapply"
INDEX = "_sites"

# Application sites the agent may sign in to. A page's real host must be one of these or end
# with "." + one of these; what the page says about itself doesn't count.
SIGN_IN_HOSTS = {
    "workday": ("myworkdayjobs.com", "myworkdaysite.com", "workday.com"),
    "greenhouse": ("greenhouse.io",),
    "ashby": ("ashbyhq.com",),
    "lever": ("lever.co",),
    "smartrecruiters": ("smartrecruiters.com",),
    "eightfold": ("eightfold.ai", "careers.microsoft.com", "careers.qualcomm.com"),
    "amazon": ("amazon.jobs",),
}
# Hosts allowed by their exact name only, never their subdomains or the domain around them. Amazon's job
# sign-in hands the password step to its own identity service (amazon.com is Amazon Technologies, Inc.'s);
# all of amazon.com is not allowed, only this host. Added with her yes on 2026-12-21.
EXACT_SIGN_IN_HOSTS = {
    "amazon": ("atozpublic.idprism-auth.amazon.com",),
}
# A sign-in that starts on the first host may go on to the second for its password step.
SIGN_IN_HANDOFFS = {
    ("passport.amazon.jobs", "atozpublic.idprism-auth.amazon.com"),
}
SITE_NAME = re.compile(r"^(default|[a-z0-9-]+|[a-z0-9.-]+\.[a-z]{2,})$")


@dataclass(frozen=True)
class Login:
    email: str
    password: str

    def __repr__(self) -> str:  # never shows the password, even in a traceback
        return f"Login(email={self.email!r}, password='***')"

    __str__ = __repr__


def _keyring():
    try:
        import keyring
    except ImportError as e:
        raise ConfigError('Saved sign-ins need the keyring package: pip install -e ".[apply]"') from e
    return keyring


def host_of(url: str) -> str:
    return (urlparse(url or "").hostname or "").lower().rstrip(".")


def _matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def site_for_host(host: str, extra_hosts=()) -> str | None:
    """Which application site a host belongs to, or None if the agent may not sign in there."""
    host = (host or "").lower()
    for name, hosts in EXACT_SIGN_IN_HOSTS.items():
        if host in hosts:
            return name
    for name, domains in SIGN_IN_HOSTS.items():
        if any(_matches(host, d) for d in domains):
            return name
    for d in extra_hosts or ():
        d = str(d).lower().strip().lstrip(".")
        if d and "." in d and _matches(host, d):
            return d
    return None


def same_sign_in(start: str, now: str) -> bool:
    """May a sign-in that started on `start` carry on (type the email or password) on `now`? Only on the
    same host, or on a hand-off listed in SIGN_IN_HANDOFFS."""
    start, now = (start or "").lower(), (now or "").lower()
    return bool(now) and (now == start or (start, now) in SIGN_IN_HANDOFFS)


def check_site(site: str) -> str:
    site = (site or "default").strip().lower()
    if not SITE_NAME.match(site):
        raise ConfigError(f"'{site}' isn't a site name. Use default, an ATS name such as workday, or a host.")
    return site


def _sites(kr) -> list[str]:
    try:
        return json.loads(kr.get_password(SERVICE, INDEX) or "[]")
    except ValueError:
        return []


def save(site: str, email: str, password: str, kr=None) -> None:
    kr = kr or _keyring()
    site = check_site(site)
    if not email or not password:
        raise ConfigError("Both an email and a password are needed.")
    kr.set_password(SERVICE, f"{site}:email", email)
    kr.set_password(SERVICE, f"{site}:password", password)
    names = _sites(kr)
    if site not in names:
        kr.set_password(SERVICE, INDEX, json.dumps(sorted(names + [site])))


def delete(site: str, kr=None) -> bool:
    kr = kr or _keyring()
    site = check_site(site)
    found = False
    for key in (f"{site}:email", f"{site}:password"):
        try:
            kr.delete_password(SERVICE, key)
            found = True
        except Exception:
            pass
    kr.set_password(SERVICE, INDEX, json.dumps([s for s in _sites(kr) if s != site]))
    return found


def listing(kr=None) -> list[tuple[str, str]]:
    """(site, masked email) for each saved sign-in. Passwords are never shown."""
    kr = kr or _keyring()
    out = []
    for site in _sites(kr):
        email = kr.get_password(SERVICE, f"{site}:email") or ""
        if email:
            user, _, domain = email.partition("@")
            out.append((site, (user[:2] + "***@" + domain) if domain else user[:2] + "***"))
    return out


def login_for(url: str, extra_hosts=(), kr=None) -> Login | None:
    """The saved sign-in for this page: its exact host, then its site (workday...), then default.
    None when the page isn't an application site the agent may sign in to, or nothing is saved."""
    host = host_of(url)
    site = site_for_host(host, extra_hosts)
    if not site:
        return None
    try:
        kr = kr or _keyring()
    except ConfigError:
        return None
    for key in (host, site, "default"):
        try:
            email = kr.get_password(SERVICE, f"{key}:email")
            password = kr.get_password(SERVICE, f"{key}:password")
        except Exception:
            return None
        if email and password:
            return Login(email, password)
    return None


def redact(text: str, login: Login | None) -> str:
    if login and login.password:
        text = (text or "").replace(login.password, "***")
    return text
