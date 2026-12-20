"""The daily autopilot: each morning, queue your best new matches and get each one ready.

`openapply autopilot` finds and scores new jobs, then adds your best new matches to a queue (up to
`autopilot.per_day` waiting at a time). For each one it writes the facts-only kit and the tailored
resume PDF, which cost no model calls. Filling the forms happens when you press Fill all on the
dashboard (or `openapply queue fill`): each job opens in its own tab of the agent's browser and
stops before Submit. Submit, human checks, terms boxes and new accounts stay yours.

Why filling waits for you by default: a form filled at 8 AM while you're away can time out or drop
its answers before you get to it, and a sign-in or a human check would sit there waiting. Set
`autopilot.fill: morning` to fill right after the morning run anyway.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape

DEFAULTS = {
    "per_day": 10,       # most jobs waiting in the queue at once; the morning run tops it up to this
    "per_company": 2,    # most jobs from one company in the queue at once (0 = no limit)
    "min_score": None,   # blank = your search.min_score
    "fill": "dashboard",  # dashboard = you press Fill all; morning = fill right after the morning run
    "notify": True,      # a Mac notification when new jobs are queued
    "at": "08:30",       # the time `openapply schedule` sets up
}

STATE_TEXT = {
    "waiting": "Ready to fill",
    "filling": "Filling now",
    "ready": "Filled: review it and press Submit",
    "needs_you": "Part-filled: a step there is yours",
    "no_form": "No form showed: open it yourself",
    "failed": "Couldn't get it ready",
    "applied": "Applied",
    "skipped": "Skipped",
    "closed": "Closed by the company",
}

OUTCOME_STATE = {"ready": "ready", "needs_you": "needs_you", "no_form": "no_form", "stopped": "needs_you",
                 "stalled": "needs_you", "too_many_pages": "needs_you", "closed": "needs_you"}


def settings(cfg) -> dict:
    s = {**DEFAULTS, **(cfg.data.get("autopilot") or {})}
    try:
        s["per_day"] = max(0, min(50, int(s["per_day"])))
    except (TypeError, ValueError):
        s["per_day"] = DEFAULTS["per_day"]
    try:
        s["per_company"] = max(0, int(s["per_company"]))
    except (TypeError, ValueError):
        s["per_company"] = DEFAULTS["per_company"]
    if s.get("min_score") in (None, ""):
        s["min_score"] = int(cfg.search.get("min_score") or 50)
    s["fill"] = "morning" if str(s.get("fill")).lower() == "morning" else "dashboard"
    return s


def company_key(source: str, company: str, url: str) -> str:
    """One company, however its postings name it: Amazon's own site lists jobs under several legal names
    (Amazon.com Services LLC, ADCI - Karnataka...), so a company site counts by its web address."""
    if source == "sites":
        from urllib.parse import urlparse
        host = (urlparse(url or "").hostname or "").lower()
        if host:
            parts = host.split(".")
            return ".".join(parts[-2:]) if len(parts) >= 2 else host
    return (company or "").strip().lower()


def pick(db, cfg, room: int, min_score: int, per_company: int = 0) -> list[str]:
    """Your best matches not yet queued, applied to, skipped, or already tried with Apply; at most
    `per_company` from one company in the queue at once, so one big employer doesn't fill it."""
    if room <= 0:
        return []
    rows = db.conn.execute(
        """SELECT j.uid, j.source, j.company, j.url FROM jobs j JOIN scores s ON s.uid=j.uid
           JOIN applications a ON a.uid=j.uid
           WHERE j.active=1 AND s.passed=1 AND s.total>=? AND a.status IN ('new','shortlisted','kit_ready')
             AND j.uid NOT IN (SELECT uid FROM queue)
             AND j.uid NOT IN (SELECT uid FROM events WHERE kind='agent' AND uid IS NOT NULL)
           ORDER BY s.total DESC, j.posted_at DESC, j.first_seen DESC""", (min_score,)).fetchall()
    counts: dict[str, int] = {}
    if per_company:
        for q in db.queue_rows():
            j = db.get_job(q["uid"])
            if j:
                k = company_key(j.source, j.company, j.url)
                counts[k] = counts.get(k, 0) + 1
    out = []
    for r in rows:
        k = company_key(r["source"], r["company"], r["url"])
        if per_company and counts.get(k, 0) >= per_company:
            continue
        counts[k] = counts.get(k, 0) + 1
        out.append(r["uid"])
        if len(out) >= room:
            break
    return out


def prepare(db, cfg, uid: str, log=print) -> str:
    """The kit (your facts, no model calls) and the tailored resume PDF. Returns the resume to upload."""
    from .resume import load_resume
    from .resume_pdf import tailored_for
    from .tailor import build_kit, write_kit
    job, score = db.get_job(uid), db.score_for(uid)
    track = cfg.track(score.track if score else None)
    resume = load_resume(track["resume_file"], cfg.search.get("extra_skills"))
    app = db.application(uid)
    kit_dir = Path(app["kit_dir"]) if app and app["kit_dir"] else None
    if not kit_dir or not kit_dir.exists():
        kit = build_kit(job, score, resume, cfg.profile, cfg.search, None, cfg.search.get("extra_skills"))
        kit_dir = write_kit(kit, cfg.data_dir / "kits")
        db.set_kit_dir(uid, str(kit_dir))
    pdf = tailored_for(kit_dir, Path(track["resume_file"]), job, cfg, log=log, like=track.get("resume_upload"))
    upload = pdf or track.get("resume_upload") or ""
    return str(upload)


def top_up(db, cfg, log=print, prepare_fn=prepare) -> tuple[list[str], list[str]]:
    """Add new matches until the queue holds `per_day` open jobs. Returns (added, couldn't prepare)."""
    s = settings(cfg)
    waiting = len(db.queue_rows())
    added, failed = [], []
    for uid in pick(db, cfg, s["per_day"] - waiting, s["min_score"], s["per_company"]):
        job = db.get_job(uid)
        try:
            resume = prepare_fn(db, cfg, uid, log=lambda *a: None)
        except Exception as e:  # one job going wrong shouldn't stop the morning run
            db.queue_add(uid)
            db.queue_set(uid, "failed", f"{type(e).__name__}: {str(e).splitlines()[0][:160] if str(e) else ''}")
            failed.append(uid)
            log(f"  ! {job.company}: {job.title}: couldn't get it ready ({type(e).__name__})")
            continue
        db.queue_add(uid, resume=resume)
        added.append(uid)
        log(f"  + {job.company}: {job.title}")
    return added, failed


def summary(db, added: list[str]) -> str:
    rows = db.queue_rows()
    waiting = sum(1 for r in rows if r["state"] == "waiting")
    open_ = len(rows)
    if not open_:
        return "Your queue is empty: no new matches passed your filters today."
    head = f"Added {len(added)} new job{'s' if len(added) != 1 else ''} to your queue" if added else \
        "No new matches today"
    return (f"{head}. {open_} in the queue, {waiting} ready to fill. Open the dashboard and press Fill all "
            "to fill them; each stops before Submit.")


def notify(text: str, run=subprocess.run) -> bool:
    """A Mac notification. Nothing leaves your computer."""
    if sys.platform != "darwin":
        return False
    safe = text.replace("\\", "").replace('"', "'")[:220]
    try:
        run(["osascript", "-e", f'display notification "{safe}" with title "OpenApply"'],
            check=False, capture_output=True, timeout=10)
        return True
    except Exception:
        return False


def parse_time(text: str) -> tuple[int, int]:
    try:
        h, m = str(text).strip().split(":")
        h, m = int(h), int(m)
        if 0 <= h < 24 and 0 <= m < 60:
            return h, m
    except (ValueError, AttributeError):
        pass
    raise ValueError(f"Use a time like 08:30, not '{text}'")


LABEL = "com.openapply.autopilot"


def launchd_plist(python: str, config: Path, hour: int, minute: int, log: Path | None = None) -> str:
    """A launchd job for your Mac: runs `openapply autopilot` once a day. If the Mac was asleep at that
    time, it runs when the Mac wakes."""
    config = Path(config).resolve()
    work = config.parent
    log = Path(log) if log else work / "data" / "autopilot.log"
    path = f"{Path(python).parent}:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    args = "".join(f"<string>{escape(a)}</string>" for a in
                   (python, "-m", "openapply.cli", "--config", str(config), "autopilot"))
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!-- OpenApply autopilot: finds new matches and gets them ready at {hour:02d}:{minute:02d} each day.
     Made by `openapply schedule`. Turn it off with `openapply schedule --off`. -->
<plist version="1.0">
<dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key>
  <array>{args}</array>
  <key>WorkingDirectory</key><string>{escape(str(work))}</string>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>{escape(path)}</string><key>PYTHONUNBUFFERED</key><string>1</string></dict>
  <key>StartCalendarInterval</key>
  <dict><key>Hour</key><integer>{hour}</integer><key>Minute</key><integer>{minute}</integer></dict>
  <key>StandardOutPath</key><string>{escape(str(log))}</string>
  <key>StandardErrorPath</key><string>{escape(str(log))}</string>
</dict>
</plist>
"""


def cron_line(python: str, config: Path, hour: int, minute: int, log: Path | None = None) -> str:
    config = Path(config).resolve()
    log = Path(log) if log else config.parent / "data" / "autopilot.log"
    return (f"{minute} {hour} * * * cd '{config.parent}' && '{python}' -m openapply.cli --config '{config}' "
            f"autopilot >> '{log}' 2>&1")
