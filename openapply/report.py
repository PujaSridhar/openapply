"""Build the dashboard: one static HTML file you open in a browser (data/report.html)."""

from __future__ import annotations

import html
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .autopilot import STATE_TEXT
from .autopilot import settings as autopilot_settings
from .db import STATUSES
from .filters import hours_old


def _e(x) -> str:
    return html.escape(str(x or ""))


def short_id(uid: str, dedupe_key: str) -> str:
    return dedupe_key[:7]


AGE_PICKS = ((None, "Any time"), (1, "Past 24 hours"), (3, "Past 3 days"), (7, "Past week"),
             (14, "Past 2 weeks"), (30, "Past month"))


def age_label(posted_at: str, now: datetime | None = None) -> str:
    h = hours_old(posted_at, now)
    if h is None:
        return ""
    if h < 24:
        return "posted today" if h >= 1 else "posted in the last hour"
    d = int(h // 24)
    return f"posted {d} day{'s' if d != 1 else ''} ago"


def gather(db, cfg, limit: int = 60, age_days: int | None = None) -> dict:
    min_score = int(cfg.search.get("min_score") or 50)
    follow_days = int(cfg.tracker.get("follow_up_after_days") or 10)
    now = datetime.now(timezone.utc)

    rows = db.conn.execute(
        """SELECT j.*, s.total, s.reasons, s.concerns, s.method, s.track, a.status FROM jobs j
           JOIN scores s ON s.uid=j.uid JOIN applications a ON a.uid=j.uid
           WHERE j.active=1 AND s.passed=1 AND s.total>=? AND a.status IN ('new','shortlisted','kit_ready')
           ORDER BY s.total DESC, j.posted_at DESC""", (min_score,)).fetchall()
    undated = 0
    if age_days:
        kept = []
        for r in rows:
            h = hours_old(r["posted_at"] or "", now)
            if h is None:
                undated += 1
            elif h <= age_days * 24:
                kept.append(r)
        rows = kept
    queue = db.queue_rows()
    queued = {r["uid"] for r in queue}
    rows = [r for r in rows if r["uid"] not in queued]  # shown once, in the queue
    matches = rows[:limit]

    since = (now - timedelta(days=14)).isoformat()
    needs = db.conn.execute(
        """SELECT e.*, j.company, j.title FROM events e LEFT JOIN jobs j ON j.uid=e.uid
           WHERE e.kind IN ('oa','interview','offer') AND e.at>=? ORDER BY e.at DESC""", (since,)).fetchall()

    unsure = db.conn.execute(
        """SELECT * FROM events WHERE uid IS NULL AND detail LIKE 'unsure:%' AND at>=? ORDER BY at DESC LIMIT 20""",
        (since,)).fetchall()
    mail_kinds = ("applied", "oa", "interview", "rejected", "offer")
    last_mail = {}
    for e in db.conn.execute(f"""SELECT uid, kind, at FROM events WHERE uid IS NOT NULL AND sender != ''
                                 AND kind IN ({','.join('?' * len(mail_kinds))}) ORDER BY at""", mail_kinds):
        last_mail[e["uid"]] = (e["kind"], e["at"])
    pipeline = Counter(r["status"] for r in db.conn.execute("SELECT status FROM applications").fetchall())
    apps = db.applications(["applied", "oa", "interview", "offer", "rejected"])

    follow = []
    for a in db.applications(["applied"]):
        last = db.conn.execute("SELECT max(at) AS m FROM events WHERE uid=?", (a["uid"],)).fetchone()["m"]
        ref = last or a["applied_at"] or a["updated_at"]
        try:
            age = (now - datetime.fromisoformat(ref.replace("Z", "+00:00"))).days
        except Exception:
            continue
        if age >= follow_days:
            follow.append((a, age))

    applied_total = sum(pipeline.get(s, 0) for s in ("applied", "oa", "interview", "offer", "rejected"))
    responded = sum(pipeline.get(s, 0) for s in ("oa", "interview", "offer"))
    blockers = Counter()
    for r in db.conn.execute("SELECT blockers FROM scores WHERE passed=0").fetchall():
        for b in json.loads(r["blockers"] or "[]"):
            key = b.split("(")[0].split('"')[0].strip()
            key = "Posted too long ago" if key.startswith("Posted") else key
            key = "Asks for more experience than your limit" if key.startswith("Asks for") else key
            blockers[key] += 1
    return {"matches": matches, "needs": needs, "pipeline": pipeline, "apps": apps, "follow": follow,
            "applied_total": applied_total, "responded": responded, "blockers": blockers.most_common(8),
            "min_score": min_score, "generated": now, "age_days": age_days, "undated": undated,
            "show_track": len(cfg.tracks()) > 1, "calls": db.calls_by_provider(), "agent": agent_status(cfg),
            "providers": [str(x).lower() for x in cfg.agent.get("providers") or []],
            "limits": {k.lower(): v for k, v in (cfg.agent.get("daily_limit") or {}).items()},
            "queue": queue, "per_day": autopilot_settings(cfg)["per_day"], "unsure": unsure,
            "last_mail": last_mail}


AGENT_NOTICES = {
    "started": "The apply agent is opening that job in its browser window. It fills the form and stops before "
               "Submit. Reload this page to see how it went.",
    "queued": "The agent's browser is already open, so this job opens there in a new tab as soon as the current "
              "application is ready for you. Reload this page to see how it went.",
    "noplaywright": 'The apply agent needs Playwright. In your terminal: pip install -e ".[apply]" then '
                    "playwright install chromium, then restart the dashboard.",
    "nokey": "No model key found, so the agent only fills what your settings answer. Save a key on the Setup "
             "page for the rest.",
    "finding": "Finding and scoring new jobs. This takes a few minutes; this page reloads by itself.",
    "finding_already": "A search is already running. This page reloads by itself when it's done.",
    "nojob": "That job wasn't found. Reload the page and try again.",
    "marked": "Marked as applied. The tracker will pick up replies.",
    "filling": "Filling your queue: each job opens in its own tab of the agent's browser and stops before "
               "Submit. A job that needs you (a sign-in, a required question) is left in its tab and the next one "
               "starts. This page updates as it goes.",
    "filling_queued": "The agent's browser is already open, so your queue goes there, each job in a new tab.",
    "queue_empty": "Nothing in your queue is waiting to be filled.",
    "skipped": "Skipped. That job won't come back to your queue.",
    "autopilot": "The autopilot is finding new jobs and getting your queue ready. This takes a few minutes; "
                 "this page reloads by itself.",
}


MAIL_LABEL = {"applied": "Confirmed", "oa": "Assessment", "interview": "Interview", "rejected": "Rejected",
              "offer": "Offer"}
STATUS_LABEL = {"oa": "assessment"}

QUEUE_NOTICES = ("filling", "filling_queued", "queue_empty", "skipped", "autopilot")


def agent_status(cfg) -> dict | None:
    try:
        return json.loads((cfg.data_dir / "agent-status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def agent_line(st: dict | None) -> str:
    """One plain sentence on what the last Apply did."""
    if not st:
        return ""
    job = f"{st.get('title', '')} at {st.get('company', '')}"
    filled, left = st.get("filled", 0), st.get("left", 0)
    msg = st.get("message") or ""
    from .agent import pid_alive
    alive = pid_alive(st["pid"]) if st.get("pid") else None
    if st.get("state") == "running" and alive is False:
        return f"Last Apply: {job} stopped without finishing. Details are in data/agent.log."
    still_open = " Its browser is still open." if st.get("open") and alive and st.get("state") != "running" else ""
    return {
        "running": f"Last Apply: working on {job}. Its browser window is open.",
        "submitted": f"Last Apply: {job}, marked as applied after you submitted it.",
        "ready": f"Last Apply: {job}. Filled {filled}, left {left} for you; not submitted yet.",
        "no_form": f"Last Apply: {job}. No application form showed (often a sign-in or create-account page "
                   "comes first), so nothing was filled.",
        "stalled": f"Last Apply: {job}. Filled {filled}, then the form didn't move on; the rest is yours.",
        "too_many_pages": f"Last Apply: {job}. Filled {filled} over many pages; the rest is yours.",
        "stopped": f"Last Apply: {job}. You stopped it.",
        "needs_you": f"Last Apply: {job}. Filled {filled}, then left it in its tab for you so the next job in "
                     "your queue could start.",
        "closed": f"Last Apply: {job}. Its tab closed before you pressed \"I submitted it\". If you did submit "
                  "it, press Mark applied next to it.",
        "error": f"Last Apply: {job} didn't start: {msg}",
    }.get(st.get("state"), "") + (f" ({msg})" if msg and st.get("state") not in ("error",) else "") + still_open


def queue_section(data: dict, served: bool, token: str) -> list[str]:
    rows = data.get("queue") or []
    waiting = sum(1 for r in rows if r["state"] in ("waiting", "failed"))
    out = [f"<h2>Your queue <span class='muted'>({len(rows)} of up to {data.get('per_day', 10)})</span></h2>"]
    hidden = lambda name, val: f"<input type='hidden' name='{name}' value='{_e(val)}'>"
    if served and token:
        if waiting:
            out.append(f"<form method='post' action='/queue/fill' class='apply'>{hidden('token', token)}"
                       f"<button type='submit'>Fill all {waiting}</button><span class='muted'> each opens in its own "
                       "tab and stops before Submit; you review and press Submit</span></form>")
        busy = " (running now)" if data.get("finding") else ""
        out.append(f"<form method='post' action='/autopilot' class='apply'>{hidden('token', token)}"
                   f"<button type='submit' class='secondary'>Run autopilot now</button><span class='muted'> finds new "
                   f"jobs and tops the queue up with your best matches{busy}</span></form>")
    if not rows:
        out.append("<p class='muted'>Nothing queued. The autopilot adds your best new matches here each morning "
                   "once it's scheduled (<code>openapply schedule</code>)" +
                   (", or press Run autopilot now." if served and token else ". Run <code>openapply autopilot</code> "
                    "to try it now.") + "</p>")
        return out
    show_track = data.get("show_track")
    out.append("<table><tr><th>Id</th><th>Score</th><th>Job</th>" + ("<th>Resume</th>" if show_track else "")
               + "<th>Where it stands</th><th></th></tr>")
    for r in rows:
        ref = (r["dedupe_key"] or "")[:7]
        state = STATE_TEXT.get(r["state"], r["state"])
        detail = r["detail"] if r["state"] not in ("waiting",) and r["detail"] else ""
        buttons = ""
        if served and token:
            if r["state"] in ("ready", "needs_you", "no_form"):
                buttons += (f"<form method='post' action='/mark' class='apply'>{hidden('token', token)}"
                            f"{hidden('job', ref)}<button type='submit' class='secondary'>Mark applied</button></form>")
            if r["state"] in ("waiting", "failed", "no_form", "needs_you"):
                buttons += (f"<form method='post' action='/apply' class='apply'>{hidden('token', token)}"
                            f"{hidden('job', ref)}<button type='submit' class='secondary'>"
                            f"{'Apply' if r['state'] in ('waiting', 'failed') else 'Fill again'}</button></form>")
            buttons += (f"<form method='post' action='/queue/skip' class='apply'>{hidden('token', token)}"
                        f"{hidden('job', ref)}<button type='submit' class='secondary'>Skip</button></form>")
        out.append(f"<tr><td><code>{_e(ref)}</code></td><td>{_e(r['score'] or '')}</td>"
                   f"<td><a href='{_e(r['url'])}' target='_blank' rel='noopener'>{_e(r['title'])}</a>"
                   f"<div class='muted'>{_e(r['company'])}</div></td>"
                   + (f"<td>{_e(r['track'] or '')}</td>" if show_track else "")
                   + f"<td>{_e(state)}" + (f"<div class='muted' style='font-size:13px'>{_e(detail)}</div>" if detail else "")
                   + f"</td><td>{buttons}</td></tr>")
    out.append("</table>")
    if not (served and token):
        out.append("<p class='muted'>Fill them with <code>openapply queue fill</code>, or press Fill all after "
                   "<code>openapply dashboard</code>.</p>")
    return out


def calls_line(data: dict) -> str:
    bits = []
    for name in data.get("providers") or []:
        used = (data.get("calls") or {}).get(name, 0)
        limit = (data.get("limits") or {}).get(name)
        bits.append(f"{name} {used}/{limit}" if limit else f"{name} {used}")
    return "Model calls today: " + ", ".join(bits) if bits else ""


CSS = """
:root{--bg:#fafaf8;--fg:#1d1d1b;--muted:#6b6b66;--card:#fff;--line:#e6e4de;--good:#2e7d4f;--warn:#b26a00;--bad:#b3261e;--accent:#3355cc}
@media (prefers-color-scheme:dark){:root{--bg:#161615;--fg:#ecebe7;--muted:#a3a19a;--card:#1f1f1d;--line:#34332f;--accent:#8aa2ff}}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,sans-serif;background:var(--bg);color:var(--fg)}
main{max-width:1000px;margin:0 auto;padding:28px 20px 60px}h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:32px 0 10px}
.muted{color:var(--muted)}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px}.stat b{display:block;font-size:22px}
.job{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin:10px 0}
.job h3{margin:0;font-size:15px}.job h3 a{color:var(--fg);text-decoration:none}.job h3 a:hover{text-decoration:underline}
.score{float:right;font-weight:600;font-variant-numeric:tabular-nums}.hi{color:var(--good)}.mid{color:var(--warn)}
ul{margin:6px 0 0;padding-left:18px}li.c{color:var(--warn)}code{font:12px ui-monospace,Menlo,monospace;background:var(--line);padding:1px 5px;border-radius:4px}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden}
td,th{padding:8px 10px;border-bottom:1px solid var(--line);text-align:left;font-size:14px}th{color:var(--muted);font-weight:500}
.tag{font-size:12px;padding:1px 7px;border-radius:9px;border:1px solid var(--line)}.tag.interview,.tag.oa,.tag.offer{border-color:var(--good);color:var(--good)}.tag.rejected{color:var(--muted)}
"""


NAV_CSS = ("nav{display:flex;gap:14px;margin-bottom:18px;flex-wrap:wrap}nav a{color:var(--accent);text-decoration:none}"
           "nav a.on{font-weight:600;color:var(--fg)}nav.ages{font-size:14px;margin:0 0 10px}"
           "form.apply{margin-top:8px;font-size:13px}form.apply button{font:inherit;font-weight:600;border:0;"
           "border-radius:7px;padding:5px 14px;background:var(--accent);color:#fff;cursor:pointer}"
           "form.apply button.secondary{background:var(--line);color:var(--fg)}"
           ".notice{background:var(--card);border:1px solid var(--accent);border-radius:8px;padding:8px 12px}"
           "td form.apply{display:inline-block;margin:2px 4px 2px 0}")


def render_html(data: dict, served: bool = False, token: str = "", notice: str = "") -> str:
    p = data["pipeline"]
    rate = f"{round(100 * data['responded'] / data['applied_total'])}%" if data["applied_total"] else "–"
    out = ["<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
           + ("<meta http-equiv='refresh' content='20'>" if served and (
               (data.get("agent") or {}).get("state") == "running" or data.get("finding")
               or any(r["state"] == "filling" for r in data.get("queue") or [])) else "") +
           f"<title>OpenApply</title><style>{CSS}{NAV_CSS}</style></head><body><main>",
           ("<nav><a href='/' class='on'>Dashboard</a><a href='/settings'>Filters</a><a href='/setup'>Setup</a></nav>"
            if served else ""),
           f"<h1>Your job search</h1><div class='muted'>Updated {data['generated'].strftime('%d %b %Y, %H:%M UTC')}</div>",
           "<div class='grid' style='margin-top:16px'>"]
    if served and data.get("needs_setup"):
        out.insert(-1, "<p class='notice'>Start on the <a href='/setup'>Setup</a> page: add your resume and details, "
                       "then pick what to look for on Filters.</p>")
    if served and token:
        busy = " (running now)" if data.get("finding") else ""
        out.insert(-1, f"<form method='post' action='/run' class='apply'><input type='hidden' name='token' "
                       f"value='{_e(token)}'><button type='submit'>Find jobs</button><span class='muted'> fetches "
                       f"new postings, scores them and checks your inbox{busy}</span></form>")
    for label, val in (("In your queue", len(data.get("queue") or [])), ("New matches", len(data["matches"])), ("Applied", data["applied_total"]),
                       ("Assessments", p.get("oa", 0)), ("Interviews", p.get("interview", 0)),
                       ("Response rate", rate)):
        out.append(f"<div class='stat'><span class='muted'>{label}</span><b>{_e(val)}</b></div>")
    out.append("</div>")

    if served and notice in AGENT_NOTICES and notice in QUEUE_NOTICES:
        out.append(f"<p class='notice' style='margin-top:16px'>{_e(AGENT_NOTICES[notice])}</p>")
    out += queue_section(data, served, token)

    out.append("<h2>Needs you</h2>")
    if data["needs"] or data["follow"]:
        out.append("<table><tr><th>When</th><th>What</th><th>Company</th><th>Email subject</th></tr>")
        for e in data["needs"]:
            what = {"oa": "Assessment", "interview": "Interview", "offer": "Offer"}.get(e["kind"], e["kind"])
            out.append(f"<tr><td>{_e(e['at'][:10])}</td><td><span class='tag {e['kind']}'>{what}</span></td>"
                       f"<td>{_e(e['company'] or '?')}</td><td>{_e(e['subject'])}</td></tr>")
        for a, age in data["follow"][:15]:
            out.append(f"<tr><td>{age} days</td><td><span class='tag'>Follow up?</span></td><td>{_e(a['company'])}</td>"
                       f"<td>{_e(a['title'])}: no reply since you applied</td></tr>")
        out.append("</table>")
    else:
        out.append("<p class='muted'>Nothing waiting on you.</p>")

    out.append(f"<h2>Best new matches <span class='muted'>(score {data['min_score']}+)</span></h2>")
    if served and notice in AGENT_NOTICES and notice not in QUEUE_NOTICES:
        out.append(f"<p class='notice'>{_e(AGENT_NOTICES[notice])}</p>")
    if served and token and agent_line(data.get("agent")):
        out.append(f"<p class='notice'>{_e(agent_line(data.get('agent')))}</p>")
    if served and token and calls_line(data):
        out.append(f"<p class='muted' style='font-size:13px'>{_e(calls_line(data))}</p>")
    if served:
        picks = []
        for days, label in AGE_PICKS:
            href = "/" if days is None else f"/?age={days}"
            on = (data.get("age_days") or None) == days
            picks.append(f"<a href='{href}' class='{'on' if on else ''}'>{label}</a>")
        out.append("<nav class='ages'>" + "".join(picks) + "</nav>")
        if data.get("undated"):
            n = data["undated"]
            out.append(f"<p class='muted'>{n} match{'es' if n != 1 else ''} hidden because the board gives no "
                       "posting date. Choose Any time to see them.</p>")
    if not data["matches"]:
        out.append("<p class='muted'>No new matches. Run <code>openapply run</code> or widen your search on the Filters page.</p>")
    for r in data["matches"]:
        total = r["total"]
        cls = "hi" if total >= 75 else "mid"
        reasons = json.loads(r["reasons"] or "[]")
        concerns = json.loads(r["concerns"] or "[]")
        locs = ", ".join(json.loads(r["locations"] or "[]")) or ("Remote" if r["remote"] else "")
        out.append(f"<div class='job'><span class='score {cls}'>{total}</span>"
                   f"<h3><a href='{_e(r['url'])}' target='_blank' rel='noopener'>{_e(r['title'])}</a></h3>"
                   f"<div class='muted'>{_e(r['company'])} · {_e(locs)}"
                   f"{' · ' + _e(r['salary']) if r['salary'] else ''}"
                   f"{' · ' + _e(age_label(r['posted_at'] or '')) if age_label(r['posted_at'] or '') else ''}"
                   f"{' · resume: ' + _e(r['track']) if data.get('show_track') and r['track'] else ''}"
                   f" · <code>{_e(r['dedupe_key'][:7])}</code>"
                   f"{' · ' + _e(r['status']) if r['status'] != 'new' else ''}</div><ul>")
        out += [f"<li>{_e(x)}</li>" for x in reasons[:4]]
        out += [f"<li class='c'>{_e(x)}</li>" for x in concerns[:3]]
        ref = _e(r['dedupe_key'][:7])
        if served and token:
            out.append(f"</ul><form method='post' action='/apply' class='apply'><input type='hidden' name='token' "
                       f"value='{_e(token)}'><input type='hidden' name='job' value='{ref}'>"
                       f"<button type='submit'>Apply</button><span class='muted'> fills the form, you press Submit"
                       f"</span></form>")
            # matches are only jobs not applied to yet
            out.append(f"<form method='post' action='/mark' class='apply'><input type='hidden' name='token' "
                       f"value='{_e(token)}'><input type='hidden' name='job' value='{ref}'>"
                       f"<button type='submit' class='secondary'>Mark applied</button><span class='muted'> once "
                       f"you've pressed Submit</span></form>")
            out.append("</div>")
        else:
            out.append(f"</ul><div class='muted' style='margin-top:6px;font-size:13px'>Next: <code>openapply kit {ref}</code>"
                       f" then <code>openapply apply {ref} --agent</code></div></div>")

    out.append("<h2>Applications</h2>")
    if data["apps"]:
        out.append("<table><tr><th>Id</th><th>Company</th><th>Role</th><th>Status</th><th>Last mail</th>"
                   "<th>Updated</th></tr>")
        for a in data["apps"][:100]:
            lm = (data.get("last_mail") or {}).get(a["uid"])
            mail = f"{MAIL_LABEL.get(lm[0], lm[0])}, {lm[1][:10]}" if lm else ""
            out.append(f"<tr><td><code>{_e((a['dedupe_key'] or '')[:7])}</code></td><td>{_e(a['company'])}</td><td>{_e(a['title'])}</td>"
                       f"<td><span class='tag {a['status']}'>{_e(STATUS_LABEL.get(a['status'], a['status']))}</span></td>"
                       f"<td class='muted'>{_e(mail)}</td><td>{_e((a['updated_at'] or '')[:10])}</td></tr>")
        out.append("</table>")
    if data.get("unsure"):
        out.append("<h3 style='font-size:15px;margin:18px 0 6px'>Hiring mail I couldn't place</h3>"
                   "<p class='muted' style='margin:0 0 6px;font-size:13px'>Nothing was marked for these. If one is "
                   "yours, set its status with <code>openapply mark &lt;id&gt; &lt;status&gt;</code>.</p>"
                   "<table><tr><th>When</th><th>What</th><th>Email subject</th><th>Why</th></tr>")
        for e in data["unsure"]:
            out.append(f"<tr><td>{_e(e['at'][:10])}</td><td>{_e(MAIL_LABEL.get(e['kind'], e['kind']))}</td>"
                       f"<td>{_e(e['subject'])}</td><td class='muted'>{_e((e['detail'] or '')[len('unsure: '):])}</td></tr>")
        out.append("</table>")
    else:
        out.append("<p class='muted'>None yet.</p>")

    if data["blockers"]:
        out.append("<h2>Why jobs were filtered out</h2><table>")
        out += [f"<tr><td>{_e(k)}</td><td style='text-align:right'>{v}</td></tr>" for k, v in data["blockers"]]
        out.append("</table>")
    if not served:
        out.append("<p class='muted' style='margin-top:30px'>To change your filters with clicks, run "
                   "<code>openapply dashboard</code>.</p>")
    out.append("<p class='muted'>Made by OpenApply. Everything here stays on your machine.</p>")
    out.append("</main></body></html>")
    return "\n".join(out)


def write_report(db, cfg) -> Path:
    path = cfg.data_dir / "report.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_html(gather(db, cfg)), encoding="utf-8")
    return path
