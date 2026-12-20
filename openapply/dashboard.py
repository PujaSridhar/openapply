"""A small local web app: the dashboard plus a Filters page anyone can use with clicks.

`openapply dashboard` starts it on http://127.0.0.1:8765. It only listens on your own
machine, and every save needs a token that only this page knows, so other websites
can't change your settings. Saving rewrites just the `search`, `sources` and `tracks`
sections of your config.yaml and keeps the old file as config.yaml.bak.
"""

from __future__ import annotations

import html
import json
import os
import re
import secrets
import shutil
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import yaml

from .config import LLM_PRESETS, Config, ConfigError, api_key
from .filters import COUNTRY_ALIASES
from .report import CSS, gather, render_html
from .sources.sites import LABELS as SITE_LABELS
from .sources.sites import NOT_SUPPORTED as SITES_NOT_SUPPORTED
from .sources.sites import SITES
from .sources.url import detect

BOARD_SOURCES = ("greenhouse", "lever", "ashby", "smartrecruiters")

# A neutral starter list of large tech companies with public boards. Nothing here is
# tailored to anyone; `openapply check-sources` tells you which still work.
STARTER_BOARDS: dict[str, list] = {
    "greenhouse": ["stripe", "airbnb", "databricks", "figma", "discord", "cloudflare", "gitlab", "coinbase",
                   "dropbox", "reddit", "robinhood", "instacart"],
    "lever": ["spotify", "palantir"],
    "ashby": ["notion", "ramp", "linear", "openai"],
    "smartrecruiters": ["Visa", "ServiceNow"],
    "workday": [],
}

EXTRA_CSS = """
form section{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin:12px 0}
form h2{margin:0 0 4px}label{display:block;font-weight:500;margin:12px 0 4px}.hint{font-size:13px;color:var(--muted);font-weight:400}
textarea,input[type=text],input[type=number],input[type=password],select{width:100%;font:inherit;padding:7px 9px;border:1px solid var(--line);border-radius:7px;background:var(--bg);color:var(--fg)}
textarea{min-height:84px}input[type=number]{max-width:140px}.check{display:flex;gap:8px;align-items:center;font-weight:400;margin:8px 0}
.check input{width:auto}.row{display:grid;grid-template-columns:1.1fr 1.6fr .7fr .7fr 1fr;gap:8px;align-items:end;margin:8px 0}
.row label{margin:0;font-size:13px}.row.trk{grid-template-columns:.8fr 1.4fr 1.2fr 2fr}
.sites{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:0 12px}.cols{display:grid;grid-template-columns:1fr 1fr;gap:12px}
button{font:inherit;font-weight:600;padding:9px 18px;border-radius:8px;border:0;background:var(--accent);color:#fff;cursor:pointer}
nav{display:flex;gap:14px;margin-bottom:18px}nav a{color:var(--accent);text-decoration:none}nav a.on{font-weight:600;color:var(--fg)}
.msg{border-left:3px solid var(--good);padding:8px 12px;background:var(--card);margin:12px 0}.msg.bad{border-color:var(--bad)}
@media (max-width:700px){.row,.cols{grid-template-columns:1fr}}
"""


def _e(x) -> str:
    return html.escape("" if x is None else str(x), quote=True)


def _lines(items) -> str:
    return "\n".join(str(i) for i in items or [])


def split_list(text: str) -> list[str]:
    """One item per line (commas also split). Trims, drops blanks and repeats."""
    out, seen = [], set()
    for part in re.split(r"[\n,]", text or ""):
        item = part.strip()
        if item and item.lower() not in seen:
            seen.add(item.lower())
            out.append(item)
    return out


def _int_or_none(text: str, lo: int | None = None, hi: int | None = None) -> int | None:
    text = (text or "").strip()
    if not text:
        return None
    try:
        n = int(float(text))
    except ValueError:
        raise ConfigError(f"'{text}' isn't a number")
    if lo is not None:
        n = max(lo, n)
    if hi is not None:
        n = min(hi, n)
    return n


def _workday_url(entry: dict) -> str:
    return f"https://{entry.get('host', '')}/{entry.get('site', '')}"


# ---- reading the form ---------------------------------------------------------------------

def parse_form(form: dict[str, list[str]], raw: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Turn the submitted Filters form into new `search` and `sources` sections.

    `raw` is the config as written in the file. Keys the form doesn't show (like
    extra_skills) are kept. Returns (new_raw_config, notes for the user).
    """
    def one(name: str, default: str = "") -> str:
        return (form.get(name) or [default])[0]

    notes: list[str] = []
    search = dict(raw.get("search") or {})
    search["titles_include"] = split_list(one("titles_include"))
    search["titles_exclude"] = split_list(one("titles_exclude"))
    search["exclude_companies"] = split_list(one("exclude_companies"))
    search["must_have_skills"] = split_list(one("must_have_skills"))
    search["max_years_required"] = _int_or_none(one("max_years_required"), 0, 50)
    age = one("max_age_days")
    search["max_age_days"] = _int_or_none(one("max_age_custom") if age == "custom" else age, 1, 3650)
    search["min_score"] = _int_or_none(one("min_score"), 0, 100) or 0
    search["block_citizenship_required"] = one("block_citizenship_required") == "on"

    locations = []
    indexes = sorted({int(m.group(1)) for k in form if (m := re.match(r"loc_country_(\d+)$", k))})
    for i in indexes:
        country = one(f"loc_country_{i}").strip()
        if not country:
            continue
        sponsor = one(f"loc_sponsor_{i}", "unset")
        locations.append({
            "country": country,
            "cities": split_list(one(f"loc_cities_{i}")),
            "remote_ok": one(f"loc_remote_{i}") == "on",
            "relocate": one(f"loc_relocate_{i}") == "on",
            "needs_sponsorship": {"yes": True, "no": False}.get(sponsor),
        })
    search["locations"] = locations

    old_sources = raw.get("sources") or {}
    sources: dict[str, list] = {name: split_list(one(f"src_{name}")) for name in BOARD_SOURCES}
    names = {(w.get("host"), w.get("site")): w.get("name") for w in old_sources.get("workday") or []
             if isinstance(w, dict)}
    workday = []
    for line in split_list(one("src_workday").replace(",", "\n")):
        found = detect(line if "://" in line else "https://" + line)
        if not found or found[0] != "workday":
            notes.append(f"Skipped '{line}': not a Workday careers link")
            continue
        entry = dict(found[1])
        entry["name"] = names.get((entry["host"], entry["site"])) or entry["tenant"].capitalize()
        workday.append(entry)
    sources["workday"] = workday
    custom_sites = [e for e in old_sources.get("sites") or [] if isinstance(e, dict)]
    picked = [name for name in SITES if one(f"site_{name}") == "on"] + custom_sites
    if picked or "sites" in old_sources:
        sources["sites"] = picked

    for link in split_list(one("add_links")):
        found = detect(link if "://" in link else "https://" + link)
        if not found:
            notes.append(f"Couldn't tell which job board '{link}' uses. Supported: Greenhouse, Lever, "
                         "Ashby, SmartRecruiters, Workday.")
            continue
        source, slug, _ = found
        if source == "workday":
            entry = dict(slug, name=slug["tenant"].capitalize())
            if not any((w["host"], w["site"]) == (entry["host"], entry["site"]) for w in sources["workday"]):
                sources["workday"].append(entry)
        elif slug.lower() not in {s.lower() for s in sources[source]}:
            sources[source].append(slug)
        notes.append(f"Added {source}: {slug['tenant'] if isinstance(slug, dict) else slug}")

    if one("add_starter") == "on":
        for name, entries in STARTER_BOARDS.items():
            have = {str(s).lower() for s in sources[name]}
            sources[name] += [s for s in entries if str(s).lower() not in have]
        notes.append("Added the starter list of companies")

    new = dict(raw)
    new["search"] = search
    new["sources"] = sources
    tracks, track_notes = _parse_tracks(form, raw)
    notes += track_notes
    if tracks is not None:
        new["tracks"] = tracks
    return new, notes


def _parse_tracks(form, raw) -> tuple[list | None, list[str]]:
    """Resume rows -> the tracks list, or None to leave the file without one."""
    def one(name):
        return (form.get(name) or [""])[0].strip()

    profile = raw.get("profile") or {}
    old = {str(t.get("name")): t for t in raw.get("tracks") or [] if isinstance(t, dict)}
    tracks, notes, seen = [], [], set()
    indexes = sorted({int(m.group(1)) for k in form if (m := re.match(r"trk_name_(\d+)$", k))})
    for i in indexes:
        name, file, upload = one(f"trk_name_{i}"), one(f"trk_file_{i}"), one(f"trk_upload_{i}")
        titles = split_list(one(f"trk_titles_{i}"))
        if not (name or file or upload or titles):
            continue
        if not name:
            raise ConfigError("Every resume needs a short name, like 'ML' or 'Backend'")
        if name.lower() in seen:
            raise ConfigError(f"Two resumes are called '{name}'")
        seen.add(name.lower())
        if not file:
            raise ConfigError(f"Resume '{name}' needs a file, like profile/{re.sub(r'[^a-z0-9]+', '_', name.lower())}.pdf")
        t = dict(old.get(name) or {})
        t.update({"name": name, "resume_file": file})
        if upload:
            t["resume_upload"] = upload
        else:
            t.pop("resume_upload", None)
        if titles:
            t["titles"] = titles
        else:
            t.pop("titles", None)
        tracks.append(t)
    # One row that just repeats the main resume, in a file that had no tracks: leave the file as it was.
    if "tracks" not in raw and len(tracks) == 1 and set(tracks[0]) <= {"name", "resume_file", "resume_upload"} \
            and tracks[0]["resume_file"] == profile.get("resume_file", "profile/resume.md") \
            and tracks[0].get("resume_upload") in (None, profile.get("resume_upload")):
        return None, notes
    if not tracks and "tracks" not in raw:
        return None, notes
    return tracks, notes


# ---- writing the file -----------------------------------------------------------------------

def _section_span(text: str, key: str) -> tuple[int, int] | None:
    """Start and end of a top-level `key:` block in a YAML file."""
    m = re.search(rf"^{re.escape(key)}:", text, re.M)
    if not m:
        return None
    nxt = re.compile(r"^\S", re.M).search(text, m.end())
    return m.start(), (nxt.start() if nxt else len(text))


def save_config(path: Path, new: dict[str, Any], keys=("search", "sources", "tracks")) -> Path:
    """Write the new search/sources sections, keeping the rest of the file and its comments.

    Validates first, so a bad form never leaves a broken config. Returns the backup path.
    """
    Config(new, path)  # raises ConfigError if anything is off
    text = path.read_text(encoding="utf-8")
    backup = path.with_name(path.name + ".bak")
    shutil.copyfile(path, backup)
    for key in keys:
        if key not in new:
            continue
        dumped = yaml.safe_dump({key: new[key]}, sort_keys=False, allow_unicode=True, width=1000)
        span = _section_span(text, key)
        if span:
            text = text[:span[0]] + dumped + "\n" + text[span[1]:]
        else:
            text = text.rstrip("\n") + "\n\n" + dumped
    if yaml.safe_load(text) != new:  # a layout we couldn't edit in place: write it plainly
        text = "# OpenApply config (rewritten by the Filters page; old file in config.yaml.bak)\n" + \
               yaml.safe_dump(new, sort_keys=False, allow_unicode=True, width=1000)
    path.write_text(text, encoding="utf-8")
    return backup


# ---- pages -----------------------------------------------------------------------------------

def _page(title: str, body: str, active: str) -> str:
    nav = "".join(f"<a href='{href}' class='{'on' if key == active else ''}'>{label}</a>"
                  for key, href, label in (("dash", "/", "Dashboard"), ("filters", "/settings", "Filters"),
                                                ("setup", "/setup", "Setup")))
    return (f"<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' "
            f"content='width=device-width,initial-scale=1'><title>{_e(title)}</title>"
            f"<style>{CSS}{EXTRA_CSS}</style></head><body><main><nav>{nav}</nav>{body}</main></body></html>")


def render_settings(raw: dict[str, Any], token: str, notes: list[str] | None = None,
                    error: str = "", saved: bool = False) -> str:
    s = {**Config({}).search, **(raw.get("search") or {})}
    src = raw.get("sources") or {}
    out = ["<h1>Filters</h1><div class='muted'>What OpenApply looks for. Saved to your own config.yaml, "
           "which never goes into the repo.</div>"]
    if saved:
        out.append("<div class='msg'>Saved. The new filters apply on your next <code>openapply run</code>; "
                   "jobs already found are scored again then.</div>")
    for n in notes or []:
        out.append(f"<div class='msg'>{_e(n)}</div>")
    if error:
        out.append(f"<div class='msg bad'>Not saved: {_e(error)}</div>")

    def area(name, label, hint, value):
        return (f"<label for='{name}'>{label} <span class='hint'>{hint}</span></label>"
                f"<textarea id='{name}' name='{name}'>{_e(value)}</textarea>")

    def num(name, label, hint, value):
        return (f"<label for='{name}'>{label} <span class='hint'>{hint}</span></label>"
                f"<input type='number' id='{name}' name='{name}' value='{_e(value)}'>")

    def check(name, label, on):
        return (f"<label class='check'><input type='checkbox' name='{name}' {'checked' if on else ''}>"
                f"{label}</label>")

    out.append(f"<form method='post' action='/settings'><input type='hidden' name='token' value='{_e(token)}'>")
    out.append("<section><h2>Roles</h2>")
    out.append(area("titles_include", "Job titles to look for",
                    "One per line, most wanted first. A job is kept if its title contains one. Empty keeps all.",
                    _lines(s.get("titles_include"))))
    out.append(area("titles_exclude", "Words that rule a title out", "For example senior, staff, manager.",
                    _lines(s.get("titles_exclude"))))
    out.append("</section><section><h2>Places</h2><div class='hint'>A job fits if any of its locations matches "
               "any row. Leave every row empty to accept anywhere.</div>")
    rows = list(s.get("locations") or []) + [{}, {}]
    for i, loc in enumerate(rows):
        sponsor = {True: "yes", False: "no"}.get(loc.get("needs_sponsorship"), "unset")
        opts = "".join(f"<option value='{v}' {'selected' if v == sponsor else ''}>{t}</option>"
                       for v, t in (("unset", "Not set"), ("no", "No"), ("yes", "Yes")))
        fresh = not loc
        out.append(
            f"<div class='row'><div><label>Country</label><input type='text' list='countries' "
            f"name='loc_country_{i}' value='{_e(loc.get('country'))}'></div>"
            f"<div><label>Preferred cities <span class='hint'>(empty = any)</span></label><input type='text' "
            f"name='loc_cities_{i}' value='{_e(', '.join(loc.get('cities') or []))}'></div>"
            f"<div>{check(f'loc_remote_{i}', 'Remote', loc.get('remote_ok', True) if not fresh else True)}</div>"
            f"<div>{check(f'loc_relocate_{i}', 'Other cities', loc.get('relocate', True) if not fresh else True)}</div>"
            f"<div><label>Need a visa here?</label><select name='loc_sponsor_{i}'>{opts}</select></div></div>")
    countries = "".join(f"<option value='{_e(c.title())}'>" for c in COUNTRY_ALIASES)
    out.append(f"<datalist id='countries'>{countries}</datalist><div class='hint'>Need a visa = Yes makes "
               "\"we don't sponsor visas\" a hard no for that country. Save to get more empty rows.</div></section>")

    out.append("<section><h2>Limits</h2><div class='cols'><div>")
    out.append(num("max_years_required", "Most years of experience a role can ask for", "(empty = no limit)",
                   s.get("max_years_required")))
    age = s.get("max_age_days")
    picks = [("1", "Past 24 hours"), ("3", "Past 3 days"), ("7", "Past week"), ("14", "Past 2 weeks"),
             ("30", "Past month"), ("60", "Past 2 months"), ("", "Any time")]
    current = "" if age in (None, "") else str(age)
    known = current in {v for v, _ in picks}
    opts = "".join(f"<option value='{v}' {'selected' if v == current else ''}>{t}</option>" for v, t in picks)
    opts += f"<option value='custom' {'selected' if not known else ''}>Other (days)</option>"
    out.append("<label for='max_age_days'>Only postings from <span class='hint'>Uses the date each board gives. "
               "Boards with no date are kept.</span></label>"
               f"<select id='max_age_days' name='max_age_days'>{opts}</select>"
               f"<input type='number' name='max_age_custom' placeholder='days' value='{_e('' if known else current)}' "
               "style='margin-top:6px'>")
    out.append("</div><div>")
    out.append(num("min_score", "Lowest match score to show", "(0 to 100)", s.get("min_score")))
    out.append(check("block_citizenship_required", "Skip roles that need citizenship or a security clearance",
                     s.get("block_citizenship_required")))
    out.append("</div></div></section><section><h2>Companies and skills</h2><div class='cols'><div>")
    out.append(area("exclude_companies", "Companies to skip", "One per line.", _lines(s.get("exclude_companies"))))
    out.append("</div><div>")
    out.append(area("must_have_skills", "Must-have skills", "Jobs that mention none of them score lower.",
                    _lines(s.get("must_have_skills"))))
    out.append("</div></div></section>")

    out.append(_tracks_section(raw))
    out.append("<section><h2>Job boards to watch</h2>")
    out.append(area("add_links", "Add companies by careers-page link",
                    "Paste links, one per line, like https://jobs.lever.co/company. OpenApply works out the board.",
                    ""))
    out.append(check("add_starter", "Also add a starter list of well-known tech companies", False))
    out.append("<div class='cols'>")
    for name in BOARD_SOURCES:
        out.append("<div>" + area(f"src_{name}", name.capitalize() if name != "smartrecruiters" else "SmartRecruiters",
                                  "Board names, one per line.", _lines(src.get(name))) + "</div>")
    out.append("<div>" + area("src_workday", "Workday", "Careers links, one per line.",
                              _lines(_workday_url(w) for w in src.get("workday") or [] if isinstance(w, dict)))
               + "</div></div><div class='hint'>Run <code>openapply check-sources</code> to test them. "
               "A board that keeps failing has probably moved; delete its line here.</div></section>")
    chosen = {str(x).lower() for x in src.get("sites") or [] if not isinstance(x, dict)}
    out.append("<section><h2>Company career sites</h2><div class='hint'>Big companies that run their own "
               "careers site. OpenApply reads each one gently, the way its search page does, with no sign-in. "
               "Applying still happens on the company's site, in your own account.</div><div class='sites'>")
    for name in SITES:
        out.append(check(f"site_{name}", _e(SITE_LABELS.get(name, name)), name in chosen))
    out.append("</div><div class='hint'>Not available: " + "; ".join(
        f"{_e(n.capitalize())} ({_e(why)})" for n, why in SITES_NOT_SUPPORTED.items()) + ".</div></section>")
    out.append("<button type='submit'>Save filters</button></form>")
    return _page("OpenApply filters", "".join(out), "filters")


def _tracks_section(raw: dict[str, Any]) -> str:
    profile = raw.get("profile") or {}
    tracks = [t for t in raw.get("tracks") or [] if isinstance(t, dict)]
    if not tracks:  # show the main resume as the first row
        tracks = [{"name": "Main", "resume_file": profile.get("resume_file", "profile/resume.md"),
                   "resume_upload": profile.get("resume_upload", "")}]
    rows = tracks + [{}, {}]
    out = ["<section><h2>Resumes</h2><div class='hint'>Have different resumes for different roles? Add one row "
           "each. A job is scored with every resume whose roles fit its title, and the best one is used for the "
           "kit and the upload. Put the files in your profile folder. Leave roles empty to use the job titles above."
           "</div>"]
    for i, t in enumerate(rows):
        out.append(
            f"<div class='row trk'><div><label>Name</label><input type='text' name='trk_name_{i}' "
            f"value='{_e(t.get('name'))}' placeholder='e.g. Backend'></div>"
            f"<div><label>Resume for matching <span class='hint'>(.md or .pdf)</span></label><input type='text' "
            f"name='trk_file_{i}' value='{_e(t.get('resume_file'))}' placeholder='profile/backend.pdf'></div>"
            f"<div><label>PDF to upload <span class='hint'>(if different)</span></label><input type='text' "
            f"name='trk_upload_{i}' value='{_e(t.get('resume_upload'))}'></div>"
            f"<div><label>Roles <span class='hint'>(comma-separated)</span></label><input type='text' "
            f"name='trk_titles_{i}' value='{_e(', '.join(t.get('titles') or []))}' "
            f"placeholder='software engineer, backend engineer'></div></div>")
    out.append("<div class='hint'>Save to get more empty rows. To stop using a resume, clear its row.</div></section>")
    return "".join(out)


# ---- server -----------------------------------------------------------------------------------

_AGENT = {"proc": None}


def start_agent(config_path: Path, ref: str, popen=None) -> str:
    """Start `openapply apply <ref> --agent` in the background, one at a time. Returns a notice code."""
    import importlib.util
    import subprocess
    import sys
    from .db import DB
    if not re.fullmatch(r"[0-9a-f]{4,40}", ref or ""):
        return "nojob"
    if popen is None and importlib.util.find_spec("playwright") is None:
        return "noplaywright"
    cfg = Config(yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}, Path(config_path))
    db = DB(cfg.db_path)
    try:
        uid = db.find_uid(ref)
    finally:
        db.close()
    if not uid:
        return "nojob"
    providers = [str(p).lower() for p in cfg.agent.get("providers") or []]
    has_model = any(p == "ollama" or api_key(LLM_PRESETS[p][2]) for p in providers if p in LLM_PRESETS)
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    log = open(cfg.data_dir / "agent.log", "a", encoding="utf-8")
    # -u: lines reach agent.log as they happen. New session: Ctrl+C on the dashboard doesn't kill the agent.
    _AGENT["proc"] = (popen or subprocess.Popen)(
        [sys.executable, "-u", "-m", "openapply.cli", "--config", str(config_path), "apply", uid, "--agent"],
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
        env={**os.environ, "PYTHONUNBUFFERED": "1"})
    if not has_model:
        return "nokey"
    try:  # the agent's browser is still open from an earlier Apply: the job goes to a new tab there
        st = json.loads((cfg.data_dir / "agent-status.json").read_text(encoding="utf-8"))
        from .agent import pid_alive
        if st.get("open") and pid_alive(st.get("pid")):
            return "queued"
    except (OSError, ValueError, AttributeError):
        pass
    return "started"


def mark_applied(config_path: Path, ref: str) -> str:
    """She pressed Mark applied on the dashboard, after submitting the form herself."""
    from .db import DB
    if not re.fullmatch(r"[0-9a-f]{4,40}", ref or ""):
        return "nojob"
    cfg = Config(yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}, Path(config_path))
    db = DB(cfg.db_path)
    try:
        uid = db.find_uid(ref)
        if not uid:
            return "nojob"
        db.set_status(uid, "applied", note="you marked it applied on the dashboard")
    finally:
        db.close()
    return "marked"


SETUP_POSTS = ("/setup/resume", "/setup/about", "/setup/key", "/setup/login", "/setup/mail")


def setup_post(config_path: Path, path: str, form: dict, parts: dict, kr=None) -> list[str]:
    """Handle one Setup form. Passwords and keys go to the password store and are never echoed."""
    from . import setup_page as sp

    def one(name):
        return (form.get(name) or [""])[0]
    try:
        if path == "/setup/resume":
            f = parts.get("resume")
            if not isinstance(f, tuple):
                return ["Pick a resume file first."]
            return sp.save_resume(config_path, f[0], f[1])[0]
        if path == "/setup/about":
            return sp.save_about(config_path, form)
        if path == "/setup/key":
            return sp.save_model_key(config_path, one("provider"), one("key"), kr)
        if path == "/setup/login":
            return sp.save_login(one("site"), one("email"), one("password"), kr)
        if path == "/setup/mail":
            return sp.save_mail(config_path, one("address"), one("app_password"), kr)
    except ConfigError as e:
        return [f"Not saved: {e}"]
    except ImportError:
        return ['Saving keys and passwords needs the agent extras: pip install -e ".[apply]"']
    except Exception as e:  # never echo what was typed
        return [f"Not saved: {type(e).__name__}. Try again, or use the Terminal command in the README."]
    return []


def needs_setup(raw: dict) -> bool:
    prof = raw.get("profile") or {}
    return not prof.get("name") or prof.get("name") == "Your Name" or prof.get("email") == "you@example.com"


RUN_PID = "run.pid"


def run_busy(cfg) -> bool:
    from .agent import pid_alive
    try:
        return pid_alive(int((cfg.data_dir / RUN_PID).read_text().strip()))
    except (OSError, ValueError):
        return False


def start_run(config_path: Path, popen=None) -> str:
    """`openapply run` in the background, one at a time, output in data/run.log."""
    import subprocess
    import sys
    cfg = Config(yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}, Path(config_path))
    if run_busy(cfg):
        return "finding_already"
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    log = open(cfg.data_dir / "run.log", "a", encoding="utf-8")
    proc = (popen or subprocess.Popen)(
        [sys.executable, "-u", "-m", "openapply.cli", "--config", str(config_path), "run"],
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
        cwd=str(Path(config_path).parent), env={**os.environ, "PYTHONUNBUFFERED": "1"})
    (cfg.data_dir / RUN_PID).write_text(str(getattr(proc, "pid", 0)))
    return "finding"


def _background(config_path: Path, args: list[str], log_name: str, popen=None):
    import subprocess
    import sys
    cfg = Config(yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}, Path(config_path))
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    log = open(cfg.data_dir / log_name, "a", encoding="utf-8")
    return cfg, (popen or subprocess.Popen)(
        [sys.executable, "-u", "-m", "openapply.cli", "--config", str(config_path), *args],
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
        cwd=str(Path(config_path).parent), env={**os.environ, "PYTHONUNBUFFERED": "1"})


def start_autopilot(config_path: Path, popen=None) -> str:
    """`openapply autopilot --no-fill` in the background (Run autopilot now)."""
    cfg = Config(yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}, Path(config_path))
    if run_busy(cfg):
        return "finding_already"
    cfg, proc = _background(config_path, ["autopilot", "--no-fill", "--quiet"], "autopilot.log", popen)
    (cfg.data_dir / RUN_PID).write_text(str(getattr(proc, "pid", 0)))
    return "autopilot"


def start_queue_fill(config_path: Path, popen=None) -> str:
    """Fill all: `openapply queue fill` in the background; each job gets its own tab."""
    import importlib.util
    from .db import DB
    if popen is None and importlib.util.find_spec("playwright") is None:
        return "noplaywright"
    cfg = Config(yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}, Path(config_path))
    db = DB(cfg.db_path)
    try:
        waiting = [r for r in db.queue_rows() if r["state"] in ("waiting", "failed")]
    finally:
        db.close()
    if not waiting:
        return "queue_empty"
    open_already = False
    try:
        st = json.loads((cfg.data_dir / "agent-status.json").read_text(encoding="utf-8"))
        from .agent import pid_alive
        open_already = bool(st.get("open") and pid_alive(st.get("pid")))
    except (OSError, ValueError, AttributeError):
        pass
    _, proc = _background(config_path, ["queue", "fill"], "agent.log", popen)
    _AGENT["proc"] = proc
    return "filling_queued" if open_already else "filling"


def skip_job(config_path: Path, ref: str) -> str:
    from .db import DB
    if not re.fullmatch(r"[0-9a-f]{4,40}", ref or ""):
        return "nojob"
    cfg = Config(yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}, Path(config_path))
    db = DB(cfg.db_path)
    try:
        uid = db.find_uid(ref)
        if not uid:
            return "nojob"
        if db.status(uid) in ("new", "shortlisted", "kit_ready"):
            db.set_status(uid, "skipped", note="skipped from the autopilot queue", force=True)
    finally:
        db.close()
    return "skipped"


def make_handler(config_path: Path, token: str):
    config_path = Path(config_path)

    class Handler(BaseHTTPRequestHandler):
        server_version = "OpenApply"

        def log_message(self, *args):  # keep the terminal quiet
            pass

        def _send(self, code: int, body: str, ctype: str = "text/html; charset=utf-8", headers=None):
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; "
                             "form-action 'self'; frame-ancestors 'none'")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _local_host(self) -> bool:
            host = (self.headers.get("Host") or "").split(":")[0]
            return host in ("127.0.0.1", "localhost")

        def _raw(self) -> dict:
            return yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}

        def do_GET(self):
            if not self._local_host():
                return self._send(403, "Forbidden", "text/plain")
            url = urlparse(self.path)
            if url.path == "/settings":
                q = parse_qs(url.query)
                return self._send(200, render_settings(self._raw(), token, saved=bool(q.get("saved"))))
            if url.path == "/setup":
                return self._send(200, self._setup_page())
            if url.path == "/":
                from .db import DB
                cfg = Config(self._raw(), config_path)
                db = DB(cfg.db_path)
                age = _int_or_none((parse_qs(url.query).get("age") or [""])[0], 1, 365) \
                    if (parse_qs(url.query).get("age") or [""])[0].isdigit() else None
                notice = (parse_qs(url.query).get("agent") or [""])[0]
                try:
                    data = gather(db, cfg, age_days=age)
                    data["finding"] = run_busy(cfg)
                    data["needs_setup"] = needs_setup(self._raw())
                    body = render_html(data, served=True, token=token, notice=notice)
                finally:
                    db.close()
                return self._send(200, body)
            return self._send(404, "Not found", "text/plain")

        def _setup_page(self, notes=None) -> str:
            from .setup_page import render_setup, secrets_status
            raw = self._raw()
            return _page("Setup", render_setup(raw, token, secrets_status(raw), notes), "setup")

        def do_POST(self):
            path = urlparse(self.path).path
            if not self._local_host() or path not in ("/settings", "/apply", "/mark", "/run", "/autopilot",
                                                    "/queue/fill", "/queue/skip", *SETUP_POSTS):
                return self._send(403, "Forbidden", "text/plain")
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).hostname not in ("127.0.0.1", "localhost"):
                return self._send(403, "Forbidden", "text/plain")
            length = int(self.headers.get("Content-Length") or 0)
            ctype = self.headers.get("Content-Type") or ""
            if length > (11 * 1024 * 1024 if path == "/setup/resume" else 200_000):
                return self._send(413, "Too large", "text/plain")
            body = self.rfile.read(length)
            if ctype.startswith("multipart/form-data"):
                from .setup_page import parse_upload
                parts = parse_upload(ctype, body)
                form = {k: [v] for k, v in parts.items() if isinstance(v, str)}
            else:
                parts = {}
                form = parse_qs(body.decode("utf-8"), keep_blank_values=True)
            if not secrets.compare_digest((form.get("token") or [""])[0], token):
                return self._send(403, "This page is out of date. Reload it and try again.", "text/plain")
            if path in SETUP_POSTS:
                return self._send(200, self._setup_page(setup_post(config_path, path, form, parts)))
            if path == "/run":
                code = start_run(config_path)
                return self._send(303, "", headers={"Location": f"/?agent={code}"})
            if path == "/autopilot":
                return self._send(303, "", headers={"Location": f"/?agent={start_autopilot(config_path)}"})
            if path == "/queue/fill":
                return self._send(303, "", headers={"Location": f"/?agent={start_queue_fill(config_path)}"})
            if path == "/queue/skip":
                code = skip_job(config_path, (form.get("job") or [""])[0])
                return self._send(303, "", headers={"Location": f"/?agent={code}"})
            if path == "/mark":
                code = mark_applied(config_path, (form.get("job") or [""])[0])
                return self._send(303, "", headers={"Location": f"/?agent={code}"})
            if path == "/apply":
                code = start_agent(config_path, (form.get("job") or [""])[0])
                return self._send(303, "", headers={"Location": f"/?agent={code}"})
            raw = self._raw()
            try:
                new, notes = parse_form(form, raw)
                save_config(config_path, new)
                for t in new.get("tracks") or []:
                    f = Path(t["resume_file"])
                    if not (f if f.is_absolute() else config_path.parent / f).exists():
                        notes.append(f"Saved, but {t['resume_file']} isn't in your folder yet. "
                                     "Add it before your next run.")
            except ConfigError as e:
                return self._send(400, render_settings(raw, token, error=str(e)))
            if notes:
                return self._send(200, render_settings(new, token, notes=notes, saved=True))
            return self._send(303, "", headers={"Location": "/settings?saved=1"})

    return Handler


def serve(config_path: Path, port: int = 8765, open_browser: bool = True, page: str = "/") -> ThreadingHTTPServer:
    token = secrets.token_urlsafe(24)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(config_path, token))
    url = f"http://127.0.0.1:{httpd.server_address[1]}{page}"
    print(f"OpenApply dashboard: {url}  (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    return httpd
