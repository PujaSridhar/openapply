"""Command line: `openapply <command>`. Run `openapply --help` for the list."""

from __future__ import annotations

import argparse
import os
import shutil
import re
import sys
import webbrowser
from importlib import resources
from pathlib import Path
from urllib.parse import urlparse

from . import __version__
from .config import ConfigError, load_config
from .autopilot import OUTCOME_STATE
from .db import DB, STATUSES


def _ctx(args):
    cfg = load_config(args.config)
    db = DB(cfg.db_path)
    return cfg, db


def _llm(cfg, db, enabled: bool = True):
    if not enabled:
        return None
    settings = cfg.llm_settings()
    if not settings:
        return None
    from .llm import LLM
    return LLM(settings, db)


def _resume(cfg, track_name: str | None = None):
    from .resume import load_resume
    return load_resume(cfg.track(track_name)["resume_file"], cfg.search.get("extra_skills"))


def _tracks(cfg, warn=print) -> list:
    """(track, Resume) for every resume track whose file can be read."""
    from .resume import load_resume
    out = []
    for t in cfg.tracks():
        try:
            out.append((t, load_resume(t["resume_file"], cfg.search.get("extra_skills"))))
        except Exception as e:
            warn(f"  ! resume track '{t['name']}' skipped: {e}")
    if not out:
        raise ConfigError("No resume could be read. Check the resume files on the Filters page.")
    return out


def _resolve(db, ref: str) -> str:
    """A short id, a full uid, or words from the company and title ("notion data scientist")."""
    uid = db.find_uid(ref)
    if uid:
        return uid
    words = [w for w in re.split(r"\W+", ref.lower()) if w]
    if words and not re.fullmatch(r"[0-9a-f]{4,64}", ref):
        q = "SELECT uid, dedupe_key, company, title FROM jobs WHERE " + " AND ".join(
            ["lower(company || ' ' || title) LIKE ?"] * len(words))
        rows = db.conn.execute(q + " ORDER BY active DESC, last_seen DESC", [f"%{w}%" for w in words]).fetchall()
        if len(rows) == 1:
            return rows[0]["uid"]
        if rows:
            print(f"More than one job matches '{ref}'. Use its id (the first column):")
            for r in rows[:15]:
                print(f"  {r['dedupe_key'][:7]}  {r['company'][:22]:<22} {r['title'][:60]}")
            sys.exit(1)
    sys.exit(f"No job matches '{ref}'. Use the short id from `openapply list` (or a few words of the company "
             "and title in quotes).")


# ---- commands ---------------------------------------------------------------------------

def cmd_init(args):
    target = Path(args.config or "config.yaml")
    if target.exists() and not args.force:
        sys.exit(f"{target} already exists (use --force to overwrite).")
    example = resources.files("openapply").joinpath("data/config.example.yaml")
    target.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    Path("profile").mkdir(exist_ok=True)
    print(f"Wrote {target}. It starts empty, so nothing is assumed about you. Next:\n"
          "  1. Put your resume at profile/resume.md (best) or profile/resume.pdf\n"
          "  2. Fill in the profile section of config.yaml (name, contact, facts for forms)\n"
          "  3. openapply dashboard   (set roles, places, limits and companies on the Filters page)\n"
          "  4. openapply doctor      (checks everything)\n"
          "  5. openapply run         (find, score, track, report)")


def cmd_doctor(args):
    cfg, db = _ctx(args)
    ok = True
    print(f"Config: {cfg.path}")
    from .resume import load_resume
    for t in cfg.tracks():
        try:
            r = load_resume(t["resume_file"], cfg.search.get("extra_skills"))
            print(f"Resume '{t['name']}': {t['resume_file'].name}: {len(r.skills)} skills, {len(r.bullets)} bullets")
            print(f"  roles: {', '.join(t['titles']) or '(any)'}")
            print(f"  skills: {', '.join(sorted(r.skills))}")
            if len(r.bullets) < 3:
                print("  ! few bullets found. A .md resume with '- ' bullets under ## Experience / ## Projects works best.")
            if not t["resume_upload"] or not t["resume_upload"].exists():
                print(f"  ! no PDF to upload for this resume ({t['resume_upload'] or 'not set'})")
        except Exception as e:
            ok = False
            print(f"Resume '{t['name']}': ! {e}")
    n_boards = sum(len(v or []) for v in cfg.sources.values())
    print(f"Sources: {n_boards} company boards configured")
    if not n_boards:
        ok = False
        print("  ! no company boards yet. Add some on the Filters page (openapply dashboard).")
    if not cfg.all_titles():
        print("  ! no job titles set, so every title is kept. Set them on the Filters page.")
    if not cfg.search.get("locations"):
        print("  ! no places set, so jobs anywhere are kept")
    try:
        s = cfg.llm_settings()
        print(f"Model: {s['provider']} / {s['model']}" if s else "Model: none (free heuristic mode)")
    except ConfigError as e:
        ok = False
        print(f"Model: ! {e}")
    from importlib.util import find_spec
    from .config import LLM_PRESETS, api_key
    parts = []
    for name in cfg.agent.get("providers") or []:
        env = LLM_PRESETS.get(str(name).lower(), ("", "", ""))[2]
        parts.append(f"{name} ({'key set' if not env or api_key(env) else '! no key: save it on the Setup page'})")
    print(f"Apply agent: {', '.join(parts)}"
          + ("" if find_spec("playwright") else ' ! Playwright not installed: pip install -e ".[apply]" && playwright install chromium'))
    try:
        from . import creds
        saved = [site for site, _ in creds.listing()]
        print("Saved sign-ins: " + (", ".join(saved) if saved else "none (openapply creds set)"))
    except Exception:
        print('Saved sign-ins: unavailable (pip install -e ".[apply]" for keyring)')
    t = cfg.tracker
    if t.get("username"):
        from .mailcode import imap_password
        has_pw = bool(imap_password(t))
        print(f"Inbox: {t['username']} via {t['imap_host']} ({'app password set' if has_pw else '! no app password: openapply creds mail'})")
    else:
        print("Inbox: not configured (tracking from email is off)")
    def blanks(d, prefix=""):
        for k, v in (d or {}).items():
            if isinstance(v, dict):
                yield from blanks(v, f"{prefix}{k}.")
            elif v in (None, "", "[fill in]"):
                yield f"{prefix}{k}"
    missing = list(blanks(cfg.profile.get("facts")))
    if missing:
        print(f"Facts still blank: {', '.join(missing)} (answers that need them will say [fill in])")
    for w in cfg.search.get("locations") or []:
        if w.get("needs_sponsorship") is None:
            print(f"  ! search.locations {w['country']}: set needs_sponsorship to true or false")
    print("All good." if ok else "Fix the items marked ! above.")


def cmd_find(args):
    from .finder import find_jobs
    cfg, db = _ctx(args)
    print("Looking for jobs…")
    t = find_jobs(db, cfg, only_source=args.source)
    print(f"Checked {t['boards']} boards: {t['seen']} open roles, {t['kept']} match your titles, "
          f"{t['new']} new, {t['duplicates']} duplicates skipped, {t['closed']} closed since last time.")
    if t["errors"]:
        print(f"Couldn't read {len(t['errors'])}: {', '.join(t.get('failed') or [])}. They may have moved or "
              "closed; remove them on the Filters page, or run `openapply check-sources` for details.")


def cmd_score(args):
    from .match import score_all
    cfg, db = _ctx(args)
    resumes = _tracks(cfg)
    llm = _llm(cfg, db, not args.no_llm)
    stats = score_all(db, cfg, resumes, llm, rescore=args.rescore)
    print(f"Scored {stats['scored']} jobs ({stats['llm']} with the model); {stats['passed']} pass your filters "
          f"and score {cfg.search.get('min_score')}+. {stats['skipped_unchanged']} unchanged.")


def cmd_list(args):
    import json
    cfg, db = _ctx(args)
    q = """SELECT j.uid, j.dedupe_key, j.company, j.title, j.locations, j.remote, s.total, s.passed, s.reasons,
                  s.concerns, s.blockers, a.status FROM jobs j JOIN scores s ON s.uid=j.uid
           JOIN applications a ON a.uid=j.uid WHERE j.active=1"""
    params = []
    if not args.all:
        q += " AND s.passed=1 AND s.total>=?"
        params.append(args.min if args.min is not None else int(cfg.search.get("min_score") or 50))
    if args.status:
        q += " AND a.status=?"
        params.append(args.status)
    elif not args.all:
        q += " AND a.status IN ('new','shortlisted','kit_ready')"
    rows = db.conn.execute(q + " ORDER BY s.total DESC LIMIT ?", params + [args.limit]).fetchall()
    if not rows:
        print("Nothing to show. Try `openapply run`, or `openapply list --all` to see filtered-out jobs.")
        return
    for r in rows:
        locs = ", ".join(json.loads(r["locations"] or "[]"))[:40] or ("Remote" if r["remote"] else "?")
        print(f"{r['dedupe_key'][:7]}  {r['total']:>3}  {r['company'][:22]:<22} {r['title'][:46]:<46} {locs}"
              f"{'  [' + r['status'] + ']' if r['status'] != 'new' else ''}")
        if args.why:
            for x in json.loads(r["reasons"])[:3]:
                print(f"           + {x}")
            for x in json.loads(r["blockers"])[:2] + json.loads(r["concerns"])[:2]:
                print(f"           - {x}")


def cmd_show(args):
    cfg, db = _ctx(args)
    uid = _resolve(db, args.id)
    job, score = db.get_job(uid), db.score_for(uid)
    print(f"{job.title} at {job.company}\n{job.location_text}\n{job.url}\nStatus: {db.status(uid)}")
    if job.salary:
        print(f"Pay: {job.salary}")
    if score:
        print(f"\nScore {score.total}/100 ({score.method})")
        for x in score.reasons:
            print(f"  + {x}")
        for x in score.concerns:
            print(f"  - {x}")
        for x in score.blockers:
            print(f"  x {x}")
    if args.full:
        print("\n" + job.description)


def cmd_kit(args):
    from .tailor import build_kit, write_kit
    cfg, db = _ctx(args)
    uid = _resolve(db, args.id)
    job, score = db.get_job(uid), db.score_for(uid)
    track = cfg.track(score.track if score else None)
    resume = _resume(cfg, track["name"])
    if len(cfg.tracks()) > 1:
        print(f"Using your '{track['name']}' resume ({track['resume_file'].name})")
    kit = build_kit(job, score, resume, cfg.profile, cfg.search, _llm(cfg, db, not args.no_llm),
                    cfg.search.get("extra_skills"))
    out = write_kit(kit, cfg.data_dir / "kits")
    db.set_kit_dir(uid, str(out))
    db.set_status(uid, "kit_ready")
    print(f"Application kit for {job.title} at {job.company}: {out / 'kit.md'}")
    for f in kit.flags:
        print(f"  ! {f}")


AGENT_STATUS = "agent-status.json"


def write_agent_status(cfg, **info) -> None:
    """What the last Apply did, for the dashboard to show."""
    import json
    from datetime import datetime, timezone
    info["at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        (cfg.data_dir / AGENT_STATUS).write_text(json.dumps(info), encoding="utf-8")
    except OSError:
        pass


def read_agent_status(cfg) -> dict:
    import json
    try:
        return json.loads((cfg.data_dir / AGENT_STATUS).read_text(encoding="utf-8")) or {}
    except (OSError, ValueError):
        return {}


def cmd_apply_agent(cfg, db, uid, rest: list[str] | None = None):
    """Fill one job (and, from the queue, the `rest` after it), each in its own tab; stops before Submit."""
    from .agent import NEXT_JOB, AgentBrowser, pid_alive, push_next
    job = db.get_job(uid)
    rest = [u for u in (rest or []) if u != uid]
    held = read_agent_status(cfg)
    next_path = cfg.data_dir / NEXT_JOB
    if held.get("open") and held.get("pid") != os.getpid() and pid_alive(held.get("pid")):
        # The agent's browser is already open from an earlier Apply: hand it the job(s) for new tabs.
        push_next(next_path, [uid] + rest, queue=bool(rest), front=not rest)
        if rest:
            print(f"Handed {1 + len(rest)} jobs to the agent browser that's already open; each opens in a new tab.")
        else:
            print(f"Apply agent: {job.title} at {job.company}. Handed to the agent browser that's already open; "
                  "it opens in a new tab as soon as the current application is ready for you.")
        return
    try:
        next_path.unlink()  # a request nobody picked up
    except OSError:
        pass
    if rest:
        push_next(next_path, rest, queue=True)
    pid = os.getpid()
    who = {"company": job.company, "title": job.title}
    done = {}
    write_agent_status(cfg, state="running", pid=pid, open=True, **who)
    try:
        with AgentBrowser(cfg, log=print) as browser:
            while uid:
                job = db.get_job(uid)
                if job is None:  # a stale request
                    uid = browser.wait_for_next()
                    continue
                who = {"company": job.company, "title": job.title}
                write_agent_status(cfg, state="running", pid=pid, open=True, **who)
                queued = db.in_queue(uid)
                if queued:
                    db.queue_set(uid, "filling")
                try:
                    result = _apply_agent(cfg, db, uid, browser)
                except Exception as e:  # one job going wrong shouldn't close the browser on the others
                    from .agent import Result, page_closed
                    if page_closed(e) and browser.ctx.pages:
                        print("The job's tab closed, so I stopped that one.")
                        result = Result(outcome="closed")
                    elif queued:  # keep the other filled tabs open for her
                        print(f"! {job.company}: {type(e).__name__}: {str(e).splitlines()[0][:160] if str(e) else ''}. "
                              "Left it; the rest of your queue carries on.")
                        db.queue_set(uid, "failed", f"{type(e).__name__}: {str(e).splitlines()[0][:160] if str(e) else ''}")
                        uid = browser.wait_for_next()
                        continue
                    else:
                        raise
                filled = sum(len(p["filled"]) for p in result.pages)
                left = sum(len(p["left"]) for p in result.pages)
                if queued and result.outcome != "submitted":
                    db.queue_set(uid, OUTCOME_STATE.get(result.outcome, "needs_you"),
                                 f"filled {filled}, left {left}" + (f"; {result.notes[-1][:120]}" if result.notes else ""))
                done = dict(state=result.outcome, filled=filled, left=left, calls=result.model_calls,
                            message="; ".join(result.notes)[:300], **who)
                write_agent_status(cfg, pid=pid, open=True, **done)
                if not browser.wants_next():
                    print("The browser stays open for you. Close its tabs (or quit it) when you're done; "
                          "pressing Apply on another job opens that one in a new tab here.")
                uid = browser.wait_for_next()
                if uid:
                    print()
        write_agent_status(cfg, open=False, **(done or {"state": "closed", **who}))
        print("Agent browser closed.")
    except KeyboardInterrupt:
        write_agent_status(cfg, state="stopped", **who)
        print("\nStopped.")
    except Exception as e:  # say why on the dashboard, not only in a traceback
        from .agent import page_closed
        if page_closed(e):  # the browser was quit mid-way: not a crash
            write_agent_status(cfg, state="closed", open=False, **who)
            print("The agent's browser closed, so it stopped.")
            return
        write_agent_status(cfg, state="error", message=str(e)[:300], **who)
        raise


def _apply_agent(cfg, db, uid, browser):
    from .agent import fill_job, write_log
    from .apply import load_answers
    from .tailor import build_kit, write_kit
    job, score = db.get_job(uid), db.score_for(uid)
    track = cfg.track(score.track if score else None)
    resume = _resume(cfg, track["name"])
    app = db.application(uid)
    kit_dir = Path(app["kit_dir"]) if app and app["kit_dir"] else None
    if not kit_dir or not kit_dir.exists():
        # The facts-only kit costs no model calls; run `openapply kit` first for drafted answers.
        kit = build_kit(job, score, resume, cfg.profile, cfg.search, None, cfg.search.get("extra_skills"))
        kit_dir = write_kit(kit, cfg.data_dir / "kits")
        db.set_kit_dir(uid, str(kit_dir))
    if len(cfg.tracks()) > 1:
        print(f"Using your '{track['name']}' resume")
    print(f"Apply agent: {job.title} at {job.company}. It fills the form and stops before Submit.")
    from .resume_pdf import tailored_for
    tailored = tailored_for(kit_dir, Path(track["resume_file"]), job, cfg, like=track.get("resume_upload"))
    if tailored:
        track = {**track, "resume_upload": tailored}
    result = fill_job(browser, cfg, db, job, track=track, resume=resume, answers=load_answers(kit_dir))
    log_path = write_log(result, kit_dir)
    filled = sum(len(p["filled"]) for p in result.pages)
    left = sum(len(p["left"]) for p in result.pages)
    print(f"Done: {len(result.pages)} page(s), filled {filled}, left {left} for you, "
          f"{result.model_calls} model call(s). Log: {log_path}")
    db.add_event(uid, "agent", detail=f"{result.outcome}: filled {filled}, left {left}, calls {result.model_calls}")
    if result.outcome == "submitted":
        db.set_status(uid, "applied", note="you submitted it after the apply agent filled it")
        print("Marked as applied. The tracker will pick up replies.")
    elif result.outcome == "ready":
        print("Not marked as applied. Run `openapply mark <id> applied` once you submit it.")
    elif result.outcome == "closed":
        print("Its tab closed before you said you'd submitted it, so it isn't marked as applied. If you did "
              "submit it, press Mark applied on the dashboard or run `openapply mark <id> applied`.")
    elif result.outcome == "no_form":
        print("No application form showed, so nothing was filled.")
    return result


def cmd_apply(args):
    from .apply import load_answers, run_apply
    cfg, db = _ctx(args)
    uid = _resolve(db, args.id)
    if args.agent:
        return cmd_apply_agent(cfg, db, uid)
    job = db.get_job(uid)
    app = db.application(uid)
    kit_dir = Path(app["kit_dir"]) if app and app["kit_dir"] else None
    if not kit_dir:
        print("No kit yet, so only your profile details will be pre-filled. Run `openapply kit` first for answers.")
    url = job.apply_url or job.url
    if job.source == "lever" and not url.rstrip("/").endswith("apply"):
        url = url.rstrip("/") + "/apply"
    score = db.score_for(uid)
    track = cfg.track(score.track if score else None)
    resume_file = track["resume_upload"] or track["resume_file"]
    if len(cfg.tracks()) > 1:
        print(f"Using your '{track['name']}' resume: {resume_file.name}")
    print(f"Opening {url}")
    run_apply(url, cfg.profile, load_answers(kit_dir), resume_file if resume_file.exists() else None,
              cfg.data_dir / "browser")
    answer = input("\nDid you submit the application? [y/N] ").strip().lower()
    if answer.startswith("y"):
        db.set_status(uid, "applied", note="submitted via apply helper")
        print("Marked as applied. The tracker will pick up replies.")
    else:
        print("Left as not applied.")


def cmd_creds(args, kr=None, ask=input, secret=None):
    """Keychain only: the password is typed into the terminal, never into config.yaml or a chat."""
    import getpass
    from . import creds
    secret = secret or getpass.getpass
    if args.action == "show":
        rows = creds.listing(kr)
        if not rows:
            print("No saved sign-ins. Add one with: openapply creds set")
        for site, email in rows:
            print(f"{site}: {email} (password saved)")
        import importlib
        kr_mod = kr or importlib.import_module("keyring")
        print("Inbox app password: " + ("saved" if kr_mod.get_password(creds.SERVICE, "mail:password") else "not saved"))
        return
    if args.action == "delete":
        site = creds.check_site(args.site)
        print(f"Deleted the {site} sign-in." if creds.delete(site, kr) else f"No {site} sign-in was saved.")
        return
    if args.action == "mail":
        import importlib
        kr_mod = kr or importlib.import_module("keyring")
        pw = secret("Gmail app password (16 letters, not your Google password): ").replace(" ", "")
        if not pw:
            print("Nothing saved.")
            return
        kr_mod.set_password(creds.SERVICE, "mail:password", pw)
        print("Saved in Keychain. Set tracker.username in config.yaml to that Gmail address.")
        return
    site = creds.check_site(args.site)
    email = ask(f"Email for {site} sign-ins: ").strip()
    pw = secret("Password (not shown): ")
    if pw != secret("Same password again: "):
        print("The two passwords didn't match. Nothing saved.")
        return
    creds.save(site, email, pw, kr)
    print(f"Saved the {site} sign-in in Keychain. The agent uses it only on application sites' own sign-in pages.")


def cmd_mark(args):
    cfg, db = _ctx(args)
    uid = _resolve(db, args.id)
    db.set_status(uid, args.status, note=args.note or "set by hand", force=True)
    job = db.get_job(uid)
    print(f"{job.company} / {job.title}: {args.status}")


def cmd_tailor(args):
    from .resume_pdf import MODES, build, file_name
    from .tailor import build_kit, write_kit
    cfg, db = _ctx(args)
    uid = _resolve(db, args.id)
    job, score = db.get_job(uid), db.score_for(uid)
    track = cfg.track(score.track if score else None)
    app = db.application(uid)
    kit_dir = Path(app["kit_dir"]) if app and app["kit_dir"] else None
    if not kit_dir or not kit_dir.exists():
        resume = _resume(cfg, track["name"])
        kit_dir = write_kit(build_kit(job, score, resume, cfg.profile, cfg.search, None,
                                      cfg.search.get("extra_skills")), cfg.data_dir / "kits")
        db.set_kit_dir(uid, str(kit_dir))
    mode = args.mode or str(cfg.agent.get("tailored_resume") or "reorder")
    if mode not in MODES or mode == "off":
        mode = "reorder"
    try:
        pdf, changes = build(Path(track["resume_file"]), job, kit_dir / "resume", mode=mode,
                             name=str(cfg.profile.get("name") or ""), extra_skills=cfg.search.get("extra_skills"),
                             page_size=str(cfg.agent.get("resume_page_size") or "auto"),
                             like=track.get("resume_upload"))
    except (ValueError, RuntimeError) as e:
        sys.exit(f"Couldn't make the resume: {e}")
    print(f"Resume for {job.title} at {job.company}: {pdf}")
    for c in changes or ["no changes: your resume already leads with what this job asks for"]:
        print(f"  - {c}")
    print(f"Its text is in {pdf.parent / 'resume.md'}. The apply agent uploads {file_name(str(cfg.profile.get('name') or ''))} "
          "for this job unless agent.tailored_resume is off.")


def cmd_selftest(args):
    from .agent import AgentBrowser
    from .models import Job
    from .selftest import pick_jobs, report, save_report, try_one
    cfg, db = _ctx(args)
    held = read_agent_status(cfg)
    from .agent import pid_alive
    if held.get("open") and pid_alive(held.get("pid")):
        sys.exit("The agent's browser is open from an Apply. Close its window (Cmd+Q) and run the selftest again.")
    if args.url:
        jobs = [Job(source="url", source_id=u, company=(urlparse(u).hostname or "site"), title="(link)", url=u)
                for u in args.url]
    else:
        jobs = pick_jobs(db, per_site=args.per_site, only=args.site)
    if not jobs:
        sys.exit("No jobs to test. Run `openapply run` first, or pass --url with an application link.")
    if args.sign_in:
        print(f"Testing sign-in on {len(jobs)} site(s) with your saved login. It stops as soon as it's signed in "
              "and fills nothing. Don't press anything in its window.")
    else:
        print(f"Testing {len(jobs)} live form(s). It fills page 1 with made-up details and never submits, signs in "
              "or uploads. Each tab closes when it's done. Don't press anything in its window.")
    rows = []
    with AgentBrowser(cfg, log=lambda *a: None) as browser:
        for i, job in enumerate(jobs, 1):
            print(f"  {i}/{len(jobs)} {job.company}: {job.title[:50]}", flush=True)
            rows.append(try_one(browser, cfg, db, job, use_model=args.model, sign_in=args.sign_in))
    path = save_report(rows, cfg.data_dir)
    print()
    print(report(rows))
    print(f"\nSaved to {path}")


def cmd_add_url(args):
    from .match import best_score
    from .sources.http import make_session
    from .sources.url import fetch_one
    cfg, db = _ctx(args)
    job = fetch_one(args.url, make_session())
    db.upsert_jobs([job])
    score, _, resume = best_score(job, _tracks(cfg), cfg.search, float(cfg.profile.get("years_experience") or 0),
                                  cfg.search.get("extra_skills"))
    db.save_score(job.uid, score, "manual")
    print(f"Added {job.title} at {job.company} ({job.dedupe_key[:7]}), score {score.total}")
    for x in score.reasons + score.concerns + score.blockers:
        print(f"  {x}")


def cmd_add_company(args):
    from .sources.url import detect
    found = detect(args.url)
    if not found:
        sys.exit("I don't recognise that careers page. Supported: Greenhouse, Lever, Ashby, SmartRecruiters, Workday.")
    source, slug, _ = found
    if source == "workday":
        print(f"Add this under sources.workday in config.yaml:\n  - {{host: {slug['host']}, tenant: {slug['tenant']}, "
              f"site: {slug['site']}, name: {slug['tenant'].capitalize()}}}")
    else:
        print(f"Add this under sources.{source} in config.yaml:\n  - {slug}")


def cmd_check_sources(args):
    from .sources import REGISTRY
    from .sources.http import make_session
    cfg, _ = _ctx(args)
    session = make_session()
    for source, entries in cfg.sources.items():
        for entry in entries or []:
            try:
                if source == "workday":
                    n = len(REGISTRY[source].fetch(entry, session, lambda t: False, search_terms=[""]))
                elif source == "sites":
                    n = REGISTRY[source].check(entry, session)
                else:
                    n = len(REGISTRY[source].fetch(entry, session, lambda t: False))
                name = entry if not isinstance(entry, dict) else entry.get('name', entry)
                print(f"  ok   {source}/{name}: {n} open roles")
            except Exception as e:
                print(f"  FAIL {source}/{entry}: {type(e).__name__} {str(e)[:100]}")


def cmd_track(args):
    from .tracker import process_mails, read_imap, read_local
    cfg, db = _ctx(args)
    if getattr(args, "start_over", False):
        return _track_start_over(cfg, db, args.yes)
    if args.source_path:
        mails = read_local(Path(args.source_path))
    else:
        mails = read_imap(cfg.tracker)
    dry = getattr(args, "dry_run", False)
    s = process_mails(db, mails, import_unknown=not args.no_import, dry_run=dry)
    print(f"Read {s['read']} emails: {s['hiring']} about hiring, {s['matched']} matched to applications "
          f"({s['imported']} added from email), {s['unsure']} unsure, {s['unmatched']} not matched, "
          f"{s['already_seen']} already seen.")
    if s["changes"]:
        print("Would mark:" if dry else "Marked:")
        for c in s["changes"]:
            print(f"  {c['job'][:70]}: {c['kind']} (mail of {c['date']})" + ("  [new, from email]" if c["new"] else ""))
    if s["unsure_mail"]:
        print("Not marked, because I couldn't tell which application they're about (on the dashboard too):")
        for u in s["unsure_mail"]:
            print(f"  {u['date']}  {u['subject'][:70]}: {u['why']}")
    from .tracker import is_platform
    junk = [r for r in db.conn.execute("SELECT company FROM jobs WHERE source='email'") if is_platform(r["company"])]
    if junk:
        print(f"Earlier inbox runs added {len(junk)} application(s) under a sending service's name (like "
              f"{junk[0]['company']}). To undo earlier runs first, run: openapply track --start-over")
    if dry:
        print("Nothing was changed. Run `openapply track` to mark them.")


def _track_start_over(cfg, db, yes: bool):
    import shutil as _sh
    from datetime import datetime
    from .tracker import start_over
    r = start_over(db, apply=False)
    if not (r["added"] or r["reset"] or r["mails"]):
        print("Nothing to start over: no mail has been read into OpenApply yet.")
        return
    print(f"{'Removing' if yes else 'Would remove'} {len(r['added'])} application(s) that earlier inbox runs "
          "added from mail:")
    for a in r["added"]:
        print(f"  {a['company'][:30]}: {a['title'][:50]} ({a['status']})")
    if r["reset"]:
        print(f"{'Setting' if yes else 'Would set'} {len(r['reset'])} job(s) back to not applied, because only a "
              "mail said otherwise (jobs you applied to with the agent or marked yourself keep theirs):")
        for a in r["reset"]:
            print(f"  {a['company'][:30]}: {a['title'][:50]} (was {a['status']})")
    print(f"{'Forgetting' if yes else 'Would forget'} {r['mails']} mail(s) already read, so the next "
          "`openapply track` reads them again with the new matching.")
    if not yes:
        print("Nothing was changed. To do it: openapply track --start-over --yes "
              "(a copy of your database is saved first)")
        return
    db.conn.commit()
    backup = cfg.db_path.with_name(f"openapply-{datetime.now().strftime('%Y%m%d-%H%M%S')}.db.bak")
    _sh.copyfile(cfg.db_path, backup)
    start_over(db, apply=True)
    print(f"Done. Your old database is saved as {backup.name}. Next: openapply track --dry-run")


def cmd_report(args):
    from .report import write_report
    cfg, db = _ctx(args)
    path = write_report(db, cfg)
    print(f"Dashboard: {path}")
    if args.open:
        webbrowser.open(path.as_uri())


def cmd_dashboard(args):
    from .dashboard import needs_setup, serve
    target = Path(args.config or os.environ.get("OPENAPPLY_CONFIG") or "config.yaml")
    if not target.exists():  # first run: start from the blank example and open the Setup page
        example = resources.files("openapply").joinpath("data/config.example.yaml")
        target.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
        (target.parent / "profile").mkdir(exist_ok=True)
        print(f"Created {target} for your settings (it stays on this computer).")
    cfg, _ = _ctx(args)  # checks the config loads before starting
    page = "/settings" if args.filters else "/"
    import yaml
    if needs_setup(yaml.safe_load(cfg.path.read_text(encoding="utf-8")) or {}) and not args.filters:
        page = "/setup"
    try:
        httpd = serve(cfg.path, port=args.port, open_browser=not args.no_open, page=page)
    except OSError as e:
        if e.errno not in (48, 98):  # address already in use (Mac, Linux)
            raise
        sys.exit(f"The dashboard is already running at http://127.0.0.1:{args.port} (maybe in another Terminal "
                 "window, from before you updated). To start the new version, stop the old one first:\n"
                 f"  lsof -ti tcp:{args.port} | xargs kill\nthen run `openapply dashboard` again. Or use another "
                 f"port: openapply dashboard --port {args.port + 1}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()


def cmd_autopilot(args):
    """The morning run: find + score + inbox, then top up the queue and get each new job ready."""
    from . import autopilot as ap
    from datetime import datetime
    cfg, db = _ctx(args)
    s = ap.settings(cfg)
    pid_file = cfg.data_dir / "run.pid"
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    pid_file.write_text(str(os.getpid()))
    try:
        print(f"--- autopilot {datetime.now().strftime('%Y-%m-%d %H:%M')}")
        if not args.no_find:
            cmd_find(argparse.Namespace(config=args.config, source=None))
            cmd_score(argparse.Namespace(config=args.config, no_llm=args.no_llm, rescore=False))
            if cfg.tracker.get("username"):
                print("Checking your inbox for replies (read-only)…")
                try:
                    cmd_track(argparse.Namespace(config=args.config, source_path=None, no_import=False))
                except Exception as e:
                    print(f"Inbox check skipped: {e}")
        print(f"Getting up to {s['per_day']} jobs ready (score {s['min_score']}+):")
        added, failed = ap.top_up(db, cfg)
        line = ap.summary(db, added)
        print(line)
        if failed:
            print(f"{len(failed)} couldn't be got ready; they're in the queue with the reason.")
        cmd_report(argparse.Namespace(config=args.config, open=False))
        if s["notify"] and added and not args.quiet:
            ap.notify(f"{len(added)} new job{'s' if len(added) != 1 else ''} ready. Open the dashboard and press "
                      "Fill all.")
    finally:
        try:
            pid_file.unlink()
        except OSError:
            pass
    if s["fill"] == "morning" and not args.no_fill:
        _fill_queue(cfg, db)


def _fill_queue(cfg, db) -> bool:
    rows = [r for r in db.queue_rows() if r["state"] in ("waiting", "failed")]
    if not rows:
        print("Nothing in your queue is waiting to be filled.")
        return False
    uids = [r["uid"] for r in rows]
    print(f"Filling {len(uids)} job{'s' if len(uids) != 1 else ''} from your queue, each in its own tab. "
          "Every one stops before Submit.")
    cmd_apply_agent(cfg, db, uids[0], rest=uids[1:])
    return True


def cmd_queue(args):
    from .autopilot import STATE_TEXT
    cfg, db = _ctx(args)
    if args.action == "fill":
        _fill_queue(cfg, db)
        return
    if args.action == "skip":
        if not args.id:
            sys.exit("Which job? openapply queue skip <id>")
        uid = _resolve(db, args.id)
        if db.status(uid) in ("new", "shortlisted", "kit_ready"):
            db.set_status(uid, "skipped", note="skipped from the autopilot queue", force=True)
        job = db.get_job(uid)
        print(f"Skipped {job.title} at {job.company}. It won't come back to your queue.")
        return
    rows = db.queue_rows(open_only=not args.all)
    if not rows:
        print("Your queue is empty. Run `openapply autopilot` to add your best new matches.")
        return
    for r in rows:
        print(f"{r['dedupe_key'][:7]}  {r['score'] or 0:>3}  {r['company'][:20]:<20} {r['title'][:44]:<44} "
              f"{STATE_TEXT.get(r['state'], r['state'])}")
        if r["detail"] and r["state"] not in ("waiting", "applied", "skipped"):
            print(f"           {r['detail'][:110]}")


def cmd_schedule(args):
    """Write the daily job for your Mac (launchd) and print the two commands that turn it on. Nothing is
    installed until you run them."""
    from . import autopilot as ap
    cfg, _ = _ctx(args)
    plist_name = f"{ap.LABEL}.plist"
    agents = Path.home() / "Library" / "LaunchAgents"
    if args.off:
        if sys.platform == "darwin":
            print("To turn the morning autopilot off, run these two lines:\n"
                  f"  launchctl unload ~/Library/LaunchAgents/{plist_name}\n"
                  f"  rm ~/Library/LaunchAgents/{plist_name}")
        else:
            print("Remove the openapply autopilot line with `crontab -e`.")
        return
    at = args.at or str(ap.settings(cfg)["at"])
    try:
        hour, minute = ap.parse_time(at)
    except ValueError as e:
        sys.exit(str(e))
    python = sys.executable
    if sys.platform != "darwin" and not args.mac:
        print("Add this line with `crontab -e` to run the autopilot each day:\n  "
              + ap.cron_line(python, cfg.path, hour, minute, cfg.data_dir / "autopilot.log"))
        return
    out = cfg.data_dir / plist_name
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    out.write_text(ap.launchd_plist(python, cfg.path, hour, minute, cfg.data_dir.resolve() / "autopilot.log"),
                   encoding="utf-8")
    loaded = (agents / plist_name).exists()
    print(f"Wrote {out}: runs the autopilot at {hour:02d}:{minute:02d} each day (or when your Mac wakes, if it "
          "was asleep then).\nTo turn it on, run these lines:")
    if loaded:
        print(f"  launchctl unload ~/Library/LaunchAgents/{plist_name}")
    print(f"  mkdir -p ~/Library/LaunchAgents && cp '{out}' ~/Library/LaunchAgents/\n"
          f"  launchctl load ~/Library/LaunchAgents/{plist_name}")
    print("Its output goes to data/autopilot.log. Try it once now with: openapply autopilot")


def cmd_run(args):
    cfg, db = _ctx(args)
    cmd_find(argparse.Namespace(config=args.config, source=None))
    cmd_score(argparse.Namespace(config=args.config, no_llm=args.no_llm, rescore=False))
    if cfg.tracker.get("username"):
        try:
            cmd_track(argparse.Namespace(config=args.config, source_path=None, no_import=False))
        except Exception as e:
            print(f"Inbox check skipped: {e}")
    cmd_report(argparse.Namespace(config=args.config, open=args.open))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="openapply", description="Free, self-hosted job search agent.")
    p.add_argument("--config", "-c", help="path to config.yaml (default: ./config.yaml or $OPENAPPLY_CONFIG)")
    p.add_argument("--version", action="version", version=f"openapply {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create config.yaml from the example")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_init)
    sub.add_parser("doctor", help="check config, resume, model and inbox settings").set_defaults(fn=cmd_doctor)
    s = sub.add_parser("find", help="fetch new jobs from your company boards")
    s.add_argument("--source", choices=["greenhouse", "lever", "ashby", "smartrecruiters", "workday", "sites"])
    s.set_defaults(fn=cmd_find)
    s = sub.add_parser("score", help="score jobs against your resume")
    s.add_argument("--no-llm", action="store_true", help="heuristic only, no model calls")
    s.add_argument("--rescore", action="store_true", help="score everything again")
    s.set_defaults(fn=cmd_score)
    s = sub.add_parser("list", help="show your best matches")
    s.add_argument("--all", action="store_true", help="include filtered-out jobs")
    s.add_argument("--min", type=int, help="minimum score")
    s.add_argument("--status", choices=STATUSES)
    s.add_argument("--limit", type=int, default=30)
    s.add_argument("--why", action="store_true", help="show reasons under each job")
    s.set_defaults(fn=cmd_list)
    s = sub.add_parser("show", help="details and reasons for one job")
    s.add_argument("id")
    s.add_argument("--full", action="store_true", help="print the whole posting")
    s.set_defaults(fn=cmd_show)
    s = sub.add_parser("kit", help="write tailored bullets and answers for one job")
    s.add_argument("id")
    s.add_argument("--no-llm", action="store_true")
    s.set_defaults(fn=cmd_kit)
    s = sub.add_parser("apply", help="open the form and pre-fill it; you review and submit")
    s.add_argument("id")
    s.add_argument("--agent", action="store_true",
                   help="let the AI agent fill the whole form, page by page (stops before Submit)")
    s.set_defaults(fn=cmd_apply)
    s = sub.add_parser("creds", help="save your job-site login (and inbox app password) in Keychain")
    s.add_argument("action", choices=["set", "show", "delete", "mail"])
    s.add_argument("--site", default="default",
                   help="default, an application site (workday, greenhouse...) or a host; one login each")
    s.set_defaults(fn=cmd_creds)
    s = sub.add_parser("mark", help="set an application's status by hand")
    s.add_argument("id", help='the short id from the dashboard or `openapply list`, or words like "notion data scientist"')
    s.add_argument("status", choices=STATUSES)
    s.add_argument("--note")
    s.set_defaults(fn=cmd_mark)
    s = sub.add_parser("tailor", help="make a resume PDF for one job: your resume, reordered for it")
    s.add_argument("id", help="job id from `openapply list`, or words from the company and title")
    s.add_argument("--mode", choices=["reorder", "reword"],
                   help="reorder (default) keeps your wording; reword also uses the kit's checked rewordings")
    s.set_defaults(fn=cmd_tailor)

    s = sub.add_parser("selftest", help="try the apply agent on live forms (never submits) and write a report")
    s.add_argument("--per-site", type=int, default=2, help="forms per application site (default 2)")
    s.add_argument("--site", action="append", choices=["workday", "greenhouse", "ashby", "lever", "smartrecruiters",
                                                       "eightfold", "amazon", "other"],
                   help="only this application site (repeatable)")
    s.add_argument("--url", action="append", help="test this application link (repeatable)")
    s.add_argument("--model", action="store_true", help="also ask your model about open questions (uses quota)")
    s.add_argument("--sign-in", action="store_true",
                   help="sign in with your saved login where asked, then stop (fills nothing in your account)")
    s.set_defaults(fn=cmd_selftest)
    s = sub.add_parser("add-url", help="add one job from its link")
    s.add_argument("url")
    s.set_defaults(fn=cmd_add_url)
    s = sub.add_parser("add-company", help="turn a careers page link into a config line")
    s.add_argument("url")
    s.set_defaults(fn=cmd_add_company)
    sub.add_parser("check-sources", help="test every configured board").set_defaults(fn=cmd_check_sources)
    s = sub.add_parser("track", help="read your inbox (read-only) and update statuses")
    s.add_argument("--from", dest="source_path", help="read .eml files / an .mbox instead of IMAP")
    s.add_argument("--no-import", action="store_true", help="don't add applications found only in email")
    s.add_argument("--dry-run", action="store_true", help="show what it would mark, change nothing")
    s.add_argument("--start-over", action="store_true",
                   help="undo earlier inbox runs (shows what it would do; add --yes to do it)")
    s.add_argument("--yes", action="store_true", help="with --start-over: do it")
    s.set_defaults(fn=cmd_track)
    s = sub.add_parser("report", help="write the HTML dashboard")
    s.add_argument("--open", action="store_true")
    s.set_defaults(fn=cmd_report)
    s = sub.add_parser("dashboard", help="open the dashboard and Filters page in your browser")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-open", action="store_true", help="don't open a browser")
    s.add_argument("--filters", action="store_true", help="open straight to the Filters page")
    s.set_defaults(fn=cmd_dashboard)
    s = sub.add_parser("autopilot", help="the daily run: find new jobs, queue your best matches, get each ready")
    s.add_argument("--no-find", action="store_true", help="skip finding and scoring; only top up the queue")
    s.add_argument("--no-llm", action="store_true", help="score without model calls")
    s.add_argument("--no-fill", action="store_true", help="don't fill forms now, even with autopilot.fill: morning")
    s.add_argument("--quiet", action="store_true", help="no Mac notification")
    s.set_defaults(fn=cmd_autopilot)
    s = sub.add_parser("queue", help="your autopilot queue: list it, fill it, or skip a job")
    s.add_argument("action", nargs="?", choices=["list", "fill", "skip"], default="list")
    s.add_argument("id", nargs="?", help="for skip: the job's id or words from its company and title")
    s.add_argument("--all", action="store_true", help="include jobs you applied to, skipped, or that closed")
    s.set_defaults(fn=cmd_queue)
    s = sub.add_parser("schedule", help="set up the autopilot to run each morning on your Mac")
    s.add_argument("--at", help="time of day, like 08:30 (default: autopilot.at, 08:30)")
    s.add_argument("--off", action="store_true", help="show how to turn it off")
    s.add_argument("--mac", action="store_true", help=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_schedule)
    s = sub.add_parser("run", help="find + score + track + report")
    s.add_argument("--no-llm", action="store_true")
    s.add_argument("--open", action="store_true")
    s.set_defaults(fn=cmd_run)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        args.fn(args)
    except ConfigError as e:
        sys.exit(f"Config problem: {e}")
    except FileNotFoundError as e:
        sys.exit(str(e))
    except KeyboardInterrupt:
        sys.exit("\nStopped.")
    except Exception as e:  # one plain line for you, the full details in a file for a fix
        sys.exit(f"Something went wrong: {type(e).__name__}: {str(e).splitlines()[0][:200] if str(e) else ''}\n"
                 f"Details are in {_save_traceback(args)}. Send that file's last lines to get it fixed.")


def _save_traceback(args) -> str:
    import traceback
    try:
        data = load_config(args.config).data_dir
    except Exception:
        data = Path("data")
    path = data / "errors.log"
    try:
        data.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"\n--- openapply {' '.join(sys.argv[1:2])}\n{traceback.format_exc()}")
    except OSError:
        return "your Terminal (it couldn't be saved)"
    return str(path)


if __name__ == "__main__":
    main()
