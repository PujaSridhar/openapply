"""The dashboard's Setup page: everything a new user needs, without editing config.yaml.

- Upload a resume (PDF or Markdown). It's saved in profile/, its text is read, and the
  name, email, phone and links found in it fill the blank "About you" boxes for you to check.
- "About you" and the facts that forms ask for (work authorization, notice period...).
- Keys and passwords: the model's API key, your job-site login and your Gmail app password
  go straight into the computer's password store (Keychain on a Mac). They are never written
  to config.yaml, never shown back on the page and never logged.
"""
from __future__ import annotations

import html
import os
import re
from email.parser import BytesParser
from email.policy import default as email_policy
from pathlib import Path
from typing import Any

import yaml

from .config import LLM_PRESETS, Config, api_key

FILL = "[fill in]"
SERVICE = "openapply"
MAX_RESUME = 10 * 1024 * 1024
PROFILE_KEYS = [("name", "Full name", ""), ("email", "Email", ""), ("phone", "Phone", "with country code"),
                ("location", "Where you live", "City, Country"), ("linkedin", "LinkedIn", "full link"),
                ("github", "GitHub", "full link, optional"), ("website", "Website", "optional"),
                ("current_company", "Current company", "optional"), ("current_title", "Current job title", "optional")]
FACT_KEYS = [("work_authorization", "Work authorization", "as you'd answer it on a form"),
             ("needs_sponsorship", "Do you need visa sponsorship?", "Yes / No"),
             ("notice_period", "Notice period", "e.g. Immediately, 30 days"),
             ("salary_expectation", "Salary expectation", "leave blank to answer per job"),
             ("willing_to_relocate", "Willing to relocate?", "Yes / No"),
             ("how_did_you_hear", "How did you hear about us?", "e.g. Company careers page")]
SITES = ["default", "workday", "greenhouse", "ashby", "lever", "smartrecruiters", "eightfold", "amazon"]

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"(\+?\d[\d ().-]{8,}\d)")
LINK = re.compile(r"(https?://)?(www\.)?(linkedin\.com/in/[\w%-]+|github\.com/[\w-]+)/?", re.I)


def _e(x) -> str:
    return html.escape(str(x if x is not None else ""))


# ---- reading a resume -------------------------------------------------------------------------

def guess_profile(text: str) -> dict[str, str]:
    """Contact details a resume's own text states. Only what's written there, nothing inferred."""
    out: dict[str, str] = {}
    lines = [l.strip(" |•\t") for l in (text or "").splitlines() if l.strip(" |•\t")]
    for l in lines[:3]:
        clean = re.sub(r"^#+\s*", "", l)
        if (2 <= len(clean.split()) <= 4 and not re.search(r"[@\d/:]", clean)
                and all(w[:1].isupper() for w in clean.split())):
            out["name"] = clean
            break
    head = "\n".join(lines[:15])
    if m := EMAIL.search(head):
        out["email"] = m.group(0)
    if m := PHONE.search(head):
        digits = re.sub(r"\D", "", m.group(1))
        if 10 <= len(digits) <= 15:
            out["phone"] = re.sub(r"\s+", " ", m.group(1)).strip()
    for m in LINK.finditer(text or ""):
        path = m.group(3)
        key = "linkedin" if path.lower().startswith("linkedin") else "github"
        out.setdefault(key, "https://www." + path if key == "linkedin" else "https://" + path)
    return out


def years_from_text(text: str) -> str:
    m = re.search(r"(\d{1,2})\+?\s+years? of (professional |industry |work )?experience", text or "", re.I)
    return m.group(1) if m else ""


def parse_upload(content_type: str, body: bytes) -> dict[str, tuple[str, bytes] | str]:
    """multipart/form-data -> {name: text} or {name: (filename, bytes)} for files."""
    msg = BytesParser(policy=email_policy).parsebytes(
        b"Content-Type: " + content_type.encode("latin-1") + b"\r\nMIME-Version: 1.0\r\n\r\n" + body)
    out: dict = {}
    if not msg.is_multipart():
        return out
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        filename = part.get_filename()
        data = part.get_payload(decode=True) or b""
        out[name] = (filename or "", data) if filename is not None else data.decode("utf-8", "replace")
    return out


def save_resume(config_path: Path, filename: str, data: bytes) -> tuple[list[str], dict[str, str]]:
    """Keep the uploaded resume in profile/ and fill blank profile fields from it.

    Returns (notes for the page, what was filled in)."""
    from .resume import read_text
    name = (filename or "").lower()
    if not data:
        return ["Pick a resume file first."], {}
    if len(data) > MAX_RESUME:
        return ["That file is over 10 MB. Export a smaller PDF and try again."], {}
    is_pdf = data[:5] == b"%PDF-"
    if not is_pdf and not name.endswith((".md", ".txt")):
        return ["Upload your resume as a PDF (or a .md / .txt file)."], {}
    folder = config_path.parent / "profile"
    folder.mkdir(parents=True, exist_ok=True)
    if is_pdf:
        pdf = folder / "resume.pdf"
        pdf.write_bytes(data)
        try:
            text = read_text(pdf)
        except Exception as e:
            return [f"Saved the PDF, but couldn't read its text ({type(e).__name__}). Try exporting it again "
                    "from Word or Google Docs."], {}
        if len(text.strip()) < 200:
            return ["Saved the PDF, but it has almost no text in it (it may be a scanned picture). Export it "
                    "from Word or Google Docs as a text PDF so jobs can be matched against it."], {}
        (folder / "resume.md").write_text(text, encoding="utf-8")
    else:
        text = data.decode("utf-8", "replace")
        (folder / "resume.md").write_text(text, encoding="utf-8")
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    prof = dict(raw.get("profile") or {})
    prof["resume_file"] = "profile/resume.md"
    if is_pdf:
        prof["resume_upload"] = "profile/resume.pdf"
    filled: dict[str, str] = {}
    example = {"Your Name", "you@example.com", "+1 555 010 0000", "City, Country",
               "https://www.linkedin.com/in/your-handle", "https://github.com/your-handle"}
    for k, v in guess_profile(text).items():
        if not prof.get(k) or str(prof.get(k)) in example:
            prof[k] = v
            filled[k] = v
    yrs = years_from_text(text)
    if yrs and not prof.get("years_experience"):
        prof["years_experience"] = int(yrs)
        filled["years_experience"] = yrs
    write_section(config_path, "profile", prof)
    notes = ["Saved your resume" + (" (PDF for forms, its text for matching)." if is_pdf else ".")]
    if filled:
        notes.append("Filled in from it: " + ", ".join(filled) + ". Check them below and press Save.")
    return notes, filled


# ---- writing config.yaml ----------------------------------------------------------------------

def write_section(config_path: Path, key: str, value: Any) -> None:
    """Replace one top-level section of config.yaml, keeping the rest of the file as it is."""
    from .dashboard import save_config
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    raw[key] = value
    save_config(config_path, raw, keys=(key,))


def save_about(config_path: Path, form: dict[str, list[str]]) -> list[str]:
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    prof = dict(raw.get("profile") or {})

    def one(name: str) -> str:
        return (form.get(name) or [""])[0].strip()
    for k, _, _ in PROFILE_KEYS:
        prof[k] = one(k)
    yrs = one("years_experience")
    if yrs:
        try:
            prof["years_experience"] = max(0.0, float(yrs))
            if prof["years_experience"] == int(prof["years_experience"]):
                prof["years_experience"] = int(prof["years_experience"])
        except ValueError:
            return ["Years of experience should be a number, like 3 or 2.5."]
    facts = dict(prof.get("facts") or {})
    for k, _, _ in FACT_KEYS:
        v = one(k)
        if isinstance(facts.get(k), dict) and not v:
            continue  # a per-country answer set in config.yaml: left as it is
        facts[k] = v or FILL
    prof["facts"] = facts
    if not prof.get("name") or not EMAIL.fullmatch(prof.get("email") or ""):
        return ["Add your name and a working email address, then press Save."]
    Config({**raw, "profile": prof}, config_path)  # validates
    write_section(config_path, "profile", prof)
    return ["Saved."]


# ---- keys and passwords -------------------------------------------------------------------------

KEYRING = None  # tests put a stand-in here


def _keyring(kr=None):
    if kr is not None:
        return kr
    if KEYRING is not None:
        return KEYRING
    import keyring
    return keyring


def save_model_key(config_path: Path, provider: str, key: str, kr=None) -> list[str]:
    provider = (provider or "").lower()
    if provider not in LLM_PRESETS or not LLM_PRESETS[provider][2]:
        return ["Pick a model provider."]
    key = (key or "").strip()
    if not re.fullmatch(r"[\w.-]{16,200}", key):
        return ["That doesn't look like an API key. Copy it again from the provider's page."]
    _keyring(kr).set_password(SERVICE, f"key:{LLM_PRESETS[provider][2]}", key)
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    agent = dict(raw.get("agent") or {})
    providers = [str(p).lower() for p in agent.get("providers") or []]
    if provider not in providers:
        agent["providers"] = [provider] + providers
        write_section(config_path, "agent", agent)
    return [f"Saved your {provider} key in your computer's password store."]


def delete_model_key(provider: str, kr=None) -> list[str]:
    env = LLM_PRESETS.get((provider or "").lower(), ("", "", ""))[2]
    if env:
        try:
            _keyring(kr).delete_password(SERVICE, f"key:{env}")
        except Exception:
            pass
    return [f"Removed the saved {provider} key."]


def save_login(site: str, email: str, password: str, kr=None) -> list[str]:
    from . import creds
    site = (site or "default").strip().lower()
    if site not in SITES:
        return ["Pick a site from the list."]
    if not EMAIL.fullmatch((email or "").strip()) or not password:
        return ["Enter the email and the password you use on job sites."]
    creds.save(site, email.strip(), password, _keyring(kr))
    return [f"Saved your {site if site != 'default' else 'job-site'} login."]


def save_mail(config_path: Path, address: str, app_password: str, kr=None) -> list[str]:
    address = (address or "").strip()
    app_password = re.sub(r"\s+", "", app_password or "")
    if not EMAIL.fullmatch(address):
        return ["Enter your Gmail address."]
    if not re.fullmatch(r"[a-zA-Z]{16}", app_password):
        return ["A Gmail app password is 16 letters (Google shows it in groups of four). Make one at "
                "myaccount.google.com/apppasswords."]
    _keyring(kr).set_password(SERVICE, "mail:password", app_password)
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    tracker = dict(raw.get("tracker") or {})
    tracker["username"] = address
    tracker.setdefault("imap_host", "imap.gmail.com")
    write_section(config_path, "tracker", tracker)
    return ["Saved. Replies to your applications and sign-in codes can now be read from your inbox (read-only)."]


def secrets_status(raw: dict, kr=None) -> dict:
    """What's saved, never the values."""
    from . import creds
    out = {"keys": {}, "logins": [], "mail": False, "store": True}
    try:
        k = _keyring(kr)
        for p in ("gemini", "groq", "openai", "openrouter"):
            env = LLM_PRESETS[p][2]
            out["keys"][p] = bool(os.environ.get(env) or k.get_password(SERVICE, f"key:{env}"))
        out["logins"] = creds.listing(k)
        out["mail"] = bool(k.get_password(SERVICE, "mail:password"))
    except Exception:
        out["store"] = False
        out["keys"] = {p: bool(api_key(LLM_PRESETS[p][2])) for p in ("gemini", "groq", "openai", "openrouter")}
    return out


# ---- the page ---------------------------------------------------------------------------------------

def render_setup(raw: dict, token: str, status: dict, notes: list[str] | None = None) -> str:
    prof = raw.get("profile") or {}
    facts = prof.get("facts") or {}
    tok = f"<input type='hidden' name='token' value='{_e(token)}'>"
    out = ["<h1>Setup</h1><div class='muted'>Everything OpenApply needs, in one place. Your details stay in "
           "config.yaml on this computer; keys and passwords go into its password store and are never shown "
           "here again.</div>"]
    for n in notes or []:
        out.append(f"<div class='msg'>{_e(n)}</div>")

    out.append("<form method='post' action='/setup/resume' enctype='multipart/form-data'><section>"
               "<h2>1. Your resume</h2><div class='hint'>A PDF works best: it's what gets attached to forms, "
               "and its text is used for matching. Current: "
               f"{_e(prof.get('resume_upload') or prof.get('resume_file') or 'none yet')}</div>"
               f"{tok}<label for='resume'>Resume file</label>"
               "<input type='file' id='resume' name='resume' accept='.pdf,.md,.txt'>"
               "<button type='submit'>Upload</button></section></form>")

    def box(name, label, hint, value):
        v = "" if value in (None, FILL) or isinstance(value, dict) else value
        extra = " <span class='hint'>(set per country in config.yaml)</span>" if isinstance(value, dict) else ""
        return (f"<label for='{name}'>{_e(label)} <span class='hint'>{_e(hint)}</span>{extra}</label>"
                f"<input type='text' id='{name}' name='{name}' value='{_e(v)}'>")
    rows = [box(k, l, h, prof.get(k)) for k, l, h in PROFILE_KEYS]
    rows.append(box("years_experience", "Years of experience", "a number", prof.get("years_experience") or ""))
    rows += [box(k, l, h, facts.get(k)) for k, l, h in FACT_KEYS]
    out.append(f"<form method='post' action='/setup/about'><section><h2>2. About you</h2><div class='hint'>"
               "Copied into application forms word for word, never made up. Leave a fact blank to answer it "
               f"yourself on each form.</div>{tok}{''.join(rows)}<button type='submit'>Save</button>"
               "</section></form>")

    if not status.get("store", True):
        out.append("<section><h2>3. Keys and passwords</h2><div class='msg bad'>This computer's password store "
                   "isn't available. Install the agent's extras: <code>pip install -e \".[apply]\"</code>"
                   "</div></section>")
    else:
        keys = status.get("keys") or {}
        opts = "".join(f"<option value='{p}'>{p.title()}</option>" for p in ("gemini", "groq", "openai", "openrouter"))
        saved = ", ".join(p.title() for p, ok in keys.items() if ok) or "none yet"
        out.append("<form method='post' action='/setup/key' autocomplete='off'><section><h2>3. Model key</h2>"
                   "<div class='hint'>Used by the apply agent for open questions. Gemini's free key: "
                   "aistudio.google.com, Get API key. Saved: " + _e(saved) + f"</div>{tok}"
                   f"<label for='provider'>Provider</label><select id='provider' name='provider'>{opts}</select>"
                   "<label for='key'>API key</label><input type='password' id='key' name='key' "
                   "autocomplete='new-password'><button type='submit'>Save key</button></section></form>")
        logins = status.get("logins") or []
        have = ", ".join(f"{s} ({m})" for s, m in logins) or "none yet"
        site_opts = "".join(f"<option value='{s}'>{'Any job site' if s == 'default' else s.title()}</option>"
                            for s in SITES)
        out.append("<form method='post' action='/setup/login' autocomplete='off'><section><h2>4. Job-site sign-in "
                   "<span class='hint'>optional</span></h2><div class='hint'>Lets the agent sign in on Workday, "
                   "Greenhouse and other application sites by itself. It's typed only into those sites' own "
                   f"sign-in pages. Saved: {_e(have)}</div>{tok}"
                   f"<label for='site'>For</label><select id='site' name='site'>{site_opts}</select>"
                   "<label for='login_email'>Email</label><input type='text' id='login_email' name='email' "
                   "autocomplete='off'><label for='login_pw'>Password</label><input type='password' "
                   "id='login_pw' name='password' autocomplete='new-password'>"
                   "<button type='submit'>Save sign-in</button></section></form>")
        tracker = raw.get("tracker") or {}
        out.append("<form method='post' action='/setup/mail' autocomplete='off'><section><h2>5. Gmail "
                   "<span class='hint'>optional</span></h2><div class='hint'>Read-only: tracks replies to your "
                   "applications and reads job sites' sign-in codes. Needs a Gmail app password (16 letters) from "
                   "myaccount.google.com/apppasswords, not your normal password. Saved: "
                   f"{'yes' if status.get('mail') else 'no'}</div>{tok}"
                   "<label for='mail_addr'>Gmail address</label><input type='text' id='mail_addr' name='address' "
                   f"value='{_e(tracker.get('username') or '')}'><label for='mail_pw'>App password</label>"
                   "<input type='password' id='mail_pw' name='app_password' autocomplete='new-password'>"
                   "<button type='submit'>Save Gmail</button></section></form>")
    out.append("<section><h2>6. What to look for</h2><div class='hint'>Roles, places, companies and resume "
               "tracks are on the <a href='/settings'>Filters</a> page. Then press Find jobs on the "
               "<a href='/'>Dashboard</a>.</div></section>")
    return "".join(out)
