"""SQLite storage: jobs, scores, applications and the events that move them.

One local file (data/openapply.db). Nothing leaves your machine.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .models import Job, Score

STATUSES = [
    "new",          # found, not looked at
    "shortlisted",  # you want to apply
    "kit_ready",    # tailored drafts written
    "applied",      # you pressed Submit
    "oa",           # online assessment received
    "interview",    # interview requested or scheduled
    "offer",
    "rejected",
    "skipped",      # you decided not to apply
    "withdrawn",
]
# How far along each status is; the tracker never moves an application backwards.
STATUS_RANK = {s: i for i, s in enumerate(STATUSES)}
STATUS_RANK.update({"rejected": 50, "offer": 60, "skipped": -1, "withdrawn": 55})

# The autopilot queue: waiting = prepared, not filled yet; filling; ready = filled, Submit is hers;
# needs_you = left part-way (her sign-in, a required question); no_form; failed.
# Applied, skipped and closed come from the job itself.
QUEUE_OPEN = ("waiting", "filling", "ready", "needs_you", "no_form", "failed")
APPLIED_LIKE = ("applied", "oa", "interview", "offer", "rejected", "withdrawn")

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    uid TEXT PRIMARY KEY,
    dedupe_key TEXT NOT NULL,
    source TEXT, source_id TEXT, company TEXT, title TEXT,
    url TEXT, apply_url TEXT, locations TEXT, remote INTEGER,
    description TEXT, department TEXT, employment_type TEXT,
    posted_at TEXT, salary TEXT,
    first_seen TEXT, last_seen TEXT, active INTEGER DEFAULT 1
);
CREATE INDEX IF NOT EXISTS jobs_dedupe ON jobs(dedupe_key);
CREATE INDEX IF NOT EXISTS jobs_company ON jobs(company);

CREATE TABLE IF NOT EXISTS scores (
    uid TEXT PRIMARY KEY REFERENCES jobs(uid),
    total INTEGER, passed INTEGER,
    reasons TEXT, concerns TEXT, blockers TEXT,
    matched TEXT, missing TEXT, method TEXT,
    resume_hash TEXT, scored_at TEXT, track TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS applications (
    uid TEXT PRIMARY KEY REFERENCES jobs(uid),
    status TEXT NOT NULL DEFAULT 'new',
    applied_at TEXT, updated_at TEXT,
    kit_dir TEXT, notes TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT,
    kind TEXT NOT NULL,
    at TEXT NOT NULL,
    subject TEXT DEFAULT '', sender TEXT DEFAULT '',
    message_id TEXT UNIQUE,
    detail TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS model_calls (
    day TEXT, provider TEXT, n INTEGER DEFAULT 0,
    PRIMARY KEY (day, provider)
);

CREATE TABLE IF NOT EXISTS answers (
    track TEXT, label TEXT, options TEXT, value TEXT, updated TEXT,
    PRIMARY KEY (track, label, options)
);

CREATE TABLE IF NOT EXISTS queue (
    uid TEXT PRIMARY KEY REFERENCES jobs(uid),
    added TEXT, updated TEXT,
    state TEXT DEFAULT 'waiting',
    detail TEXT DEFAULT '',
    resume TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS llm_cache (
    key TEXT PRIMARY KEY,
    response TEXT,
    created TEXT
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class DB:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(scores)").fetchall()}
        if "track" not in cols:  # databases made before resume tracks
            self.conn.execute("ALTER TABLE scores ADD COLUMN track TEXT DEFAULT ''")
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ---- jobs ------------------------------------------------------------------
    def upsert_jobs(self, jobs: Iterable[Job]) -> tuple[int, int]:
        """Insert new jobs and refresh known ones. Returns (new, duplicates_skipped).

        A posting whose dedupe key (company + title + first location) is already
        stored under another uid is treated as the same job and skipped, so a role
        cross-posted on two boards shows up once.
        """
        now = now_iso()
        new = dupes = 0
        cur = self.conn.cursor()
        for job in jobs:
            row = job.to_row()
            existing = cur.execute("SELECT uid FROM jobs WHERE uid = ?", (job.uid,)).fetchone()
            if existing:
                cur.execute(
                    """UPDATE jobs SET title=?, url=?, apply_url=?, locations=?, remote=?, description=?,
                       department=?, employment_type=?, posted_at=?, salary=?, last_seen=?, active=1
                       WHERE uid=?""",
                    (row["title"], row["url"], row["apply_url"], json.dumps(row["locations"]), int(row["remote"]),
                     row["description"], row["department"], row["employment_type"], row["posted_at"],
                     row["salary"], now, job.uid),
                )
                continue
            twin = cur.execute("SELECT uid FROM jobs WHERE dedupe_key = ?", (job.dedupe_key,)).fetchone()
            if twin:
                dupes += 1
                cur.execute("UPDATE jobs SET last_seen=?, active=1 WHERE uid=?", (now, twin["uid"]))
                continue
            cur.execute(
                """INSERT INTO jobs (uid, dedupe_key, source, source_id, company, title, url, apply_url,
                   locations, remote, description, department, employment_type, posted_at, salary,
                   first_seen, last_seen, active) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)""",
                (job.uid, job.dedupe_key, row["source"], row["source_id"], row["company"], row["title"],
                 row["url"], row["apply_url"], json.dumps(row["locations"]), int(row["remote"]),
                 row["description"], row["department"], row["employment_type"], row["posted_at"],
                 row["salary"], now, now),
            )
            cur.execute("INSERT OR IGNORE INTO applications (uid, status, updated_at) VALUES (?, 'new', ?)",
                        (job.uid, now))
            new += 1
        self.conn.commit()
        return new, dupes

    def mark_inactive(self, source: str, company: str, live_uids: set[str]) -> int:
        """Jobs a board no longer lists are marked closed (kept for your history)."""
        rows = self.conn.execute("SELECT uid FROM jobs WHERE source=? AND lower(company)=lower(?) AND active=1",
                                 (source, company)).fetchall()
        gone = [r["uid"] for r in rows if r["uid"] not in live_uids]
        self.conn.executemany("UPDATE jobs SET active=0 WHERE uid=?", [(u,) for u in gone])
        self.conn.commit()
        return len(gone)

    def get_job(self, uid: str) -> Job | None:
        row = self.conn.execute("SELECT * FROM jobs WHERE uid=?", (uid,)).fetchone()
        return row_to_job(row) if row else None

    def find_uid(self, ref: str) -> str | None:
        """Accept a full uid or a unique prefix / short id as shown by `openapply list`."""
        row = self.conn.execute("SELECT uid FROM jobs WHERE uid=?", (ref,)).fetchone()
        if row:
            return row["uid"]
        rows = self.conn.execute("SELECT uid FROM jobs WHERE dedupe_key LIKE ? OR uid LIKE ?",
                                 (f"{ref}%", f"%{ref}%")).fetchall()
        return rows[0]["uid"] if len(rows) == 1 else None

    def jobs(self, active_only: bool = True) -> list[Job]:
        q = "SELECT * FROM jobs" + (" WHERE active=1" if active_only else "")
        return [row_to_job(r) for r in self.conn.execute(q).fetchall()]

    # ---- scores ------------------------------------------------------------------
    def save_score(self, uid: str, score: Score, resume_hash: str) -> None:
        self.conn.execute(
            """INSERT OR REPLACE INTO scores (uid, total, passed, reasons, concerns, blockers, matched, missing,
               method, resume_hash, scored_at, track) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (uid, score.total, int(score.passed_filters), json.dumps(score.reasons), json.dumps(score.concerns),
             json.dumps(score.blockers), json.dumps(score.matched_skills), json.dumps(score.missing_skills),
             score.method, resume_hash, now_iso(), score.track),
        )
        self.conn.commit()

    def score_for(self, uid: str) -> Score | None:
        r = self.conn.execute("SELECT * FROM scores WHERE uid=?", (uid,)).fetchone()
        if not r:
            return None
        return Score(total=r["total"], passed_filters=bool(r["passed"]), reasons=json.loads(r["reasons"]),
                     concerns=json.loads(r["concerns"]), blockers=json.loads(r["blockers"]),
                     matched_skills=json.loads(r["matched"]), missing_skills=json.loads(r["missing"]),
                     method=r["method"], track=r["track"] or "")

    def scored_hash(self, uid: str) -> str | None:
        r = self.conn.execute("SELECT resume_hash, method FROM scores WHERE uid=?", (uid,)).fetchone()
        return f"{r['resume_hash']}:{r['method']}" if r else None

    # ---- applications -------------------------------------------------------------
    def status(self, uid: str) -> str:
        r = self.conn.execute("SELECT status FROM applications WHERE uid=?", (uid,)).fetchone()
        return r["status"] if r else "new"

    def set_status(self, uid: str, status: str, note: str = "", force: bool = False, at: str | None = None) -> bool:
        """Move an application to a status. Without force it only moves forward."""
        if status not in STATUSES:
            raise ValueError(f"Unknown status {status}. Use one of: {', '.join(STATUSES)}")
        current = self.status(uid)
        if not force and STATUS_RANK[status] <= STATUS_RANK.get(current, 0) and status != current:
            return False
        at = at or now_iso()
        self.conn.execute("INSERT OR IGNORE INTO applications (uid, status, updated_at) VALUES (?, 'new', ?)", (uid, at))
        self.conn.execute("UPDATE applications SET status=?, updated_at=? WHERE uid=?", (status, at, uid))
        if status == "applied":
            self.conn.execute("UPDATE applications SET applied_at=COALESCE(applied_at, ?) WHERE uid=?", (at, uid))
        if note:
            self.conn.execute("UPDATE applications SET notes = trim(notes || char(10) || ?) WHERE uid=?",
                              (f"[{at[:10]}] {note}", uid))
        self.add_event(uid, f"status:{status}", at=at, detail=note)
        self.conn.commit()
        return True

    def set_kit_dir(self, uid: str, path: str) -> None:
        self.conn.execute("UPDATE applications SET kit_dir=? WHERE uid=?", (path, uid))
        self.conn.commit()

    def application(self, uid: str):
        return self.conn.execute("SELECT * FROM applications WHERE uid=?", (uid,)).fetchone()

    def applications(self, statuses: list[str] | None = None):
        q = """SELECT a.*, j.company, j.title, j.url, j.locations, j.dedupe_key, s.total AS score
               FROM applications a JOIN jobs j ON j.uid = a.uid LEFT JOIN scores s ON s.uid = a.uid"""
        params: list = []
        if statuses:
            q += f" WHERE a.status IN ({','.join('?' * len(statuses))})"
            params = statuses
        return self.conn.execute(q + " ORDER BY a.updated_at DESC", params).fetchall()

    # ---- events ------------------------------------------------------------------
    def add_event(self, uid: str | None, kind: str, at: str | None = None, subject: str = "", sender: str = "",
                  message_id: str | None = None, detail: str = "") -> bool:
        try:
            self.conn.execute(
                "INSERT INTO events (uid, kind, at, subject, sender, message_id, detail) VALUES (?,?,?,?,?,?,?)",
                (uid, kind, at or now_iso(), subject, sender, message_id, detail),
            )
        except sqlite3.IntegrityError:  # this email was already processed
            return False
        self.conn.commit()
        return True

    def seen_message(self, message_id: str) -> bool:
        return self.conn.execute("SELECT 1 FROM events WHERE message_id=?", (message_id,)).fetchone() is not None

    def events(self, uid: str | None = None, kinds: list[str] | None = None, limit: int = 200):
        q, params = "SELECT * FROM events WHERE 1=1", []
        if uid:
            q += " AND uid=?"
            params.append(uid)
        if kinds:
            q += f" AND kind IN ({','.join('?' * len(kinds))})"
            params += kinds
        return self.conn.execute(q + " ORDER BY at DESC LIMIT ?", params + [limit]).fetchall()

    # ---- llm cache ------------------------------------------------------------------
    def cache_get(self, key: str) -> str | None:
        r = self.conn.execute("SELECT response FROM llm_cache WHERE key=?", (key,)).fetchone()
        return r["response"] if r else None

    def cache_put(self, key: str, response: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO llm_cache (key, response, created) VALUES (?,?,?)",
                          (key, response, now_iso()))
        self.conn.commit()

    # ---- the apply agent ---------------------------------------------------------------
    @staticmethod
    def today() -> str:
        return datetime.now().strftime("%Y-%m-%d")  # your local day, the way daily quotas feel

    def calls_today(self, provider: str) -> int:
        r = self.conn.execute("SELECT n FROM model_calls WHERE day=? AND provider=?",
                              (self.today(), provider)).fetchone()
        return int(r["n"]) if r else 0

    def calls_by_provider(self) -> dict[str, int]:
        rows = self.conn.execute("SELECT provider, n FROM model_calls WHERE day=?", (self.today(),)).fetchall()
        return {r["provider"]: int(r["n"]) for r in rows}

    def count_call(self, provider: str) -> None:
        self.conn.execute("INSERT INTO model_calls (day, provider, n) VALUES (?,?,1) "
                          "ON CONFLICT(day, provider) DO UPDATE SET n = n + 1", (self.today(), provider))
        self.conn.commit()

    def saved_answers(self, track: str) -> dict[tuple, str]:
        rows = self.conn.execute("SELECT label, options, value FROM answers WHERE track=?", (track,)).fetchall()
        return {(r["label"], r["options"]): r["value"] for r in rows}

    def save_answer(self, track: str, label: str, options: str, value: str) -> None:
        if not label:
            return
        self.conn.execute("INSERT OR REPLACE INTO answers (track, label, options, value, updated) VALUES (?,?,?,?,?)",
                          (track, label, options, value, now_iso()))
        self.conn.commit()

    # ---- the autopilot queue --------------------------------------------------------------
    def queue_add(self, uid: str, resume: str = "", detail: str = "") -> bool:
        now = now_iso()
        cur = self.conn.execute("INSERT OR IGNORE INTO queue (uid, added, updated, state, detail, resume) "
                                "VALUES (?,?,?,?,?,?)", (uid, now, now, "waiting", detail, resume))
        self.conn.commit()
        return cur.rowcount == 1

    def queue_set(self, uid: str, state: str, detail: str | None = None) -> None:
        if state not in QUEUE_OPEN:
            raise ValueError(f"Unknown queue state {state}")
        if detail is None:
            self.conn.execute("UPDATE queue SET state=?, updated=? WHERE uid=?", (state, now_iso(), uid))
        else:
            self.conn.execute("UPDATE queue SET state=?, detail=?, updated=? WHERE uid=?",
                              (state, detail, now_iso(), uid))
        self.conn.commit()

    def in_queue(self, uid: str) -> bool:
        return self.conn.execute("SELECT 1 FROM queue WHERE uid=?", (uid,)).fetchone() is not None

    def queue_rows(self, open_only: bool = True) -> list[dict]:
        """The queue with each job's real state: a job you applied to, skipped or that closed drops out."""
        rows = self.conn.execute(
            """SELECT q.*, j.company, j.title, j.url, j.dedupe_key, j.active, s.total AS score, s.track,
                      a.status FROM queue q JOIN jobs j ON j.uid=q.uid LEFT JOIN scores s ON s.uid=q.uid
                      LEFT JOIN applications a ON a.uid=q.uid ORDER BY q.added, s.total DESC""").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            if d["status"] in APPLIED_LIKE:
                d["state"] = "applied"
            elif d["status"] == "skipped":
                d["state"] = "skipped"
            elif not d["active"]:
                d["state"] = "closed"
            if not open_only or d["state"] in QUEUE_OPEN:
                out.append(d)
        return out


def row_to_job(row) -> Job:
    return Job(
        source=row["source"], source_id=row["source_id"], company=row["company"], title=row["title"],
        url=row["url"], apply_url=row["apply_url"] or "", locations=json.loads(row["locations"] or "[]"),
        remote=bool(row["remote"]), description=row["description"] or "", department=row["department"] or "",
        employment_type=row["employment_type"] or "", posted_at=row["posted_at"] or "", salary=row["salary"] or "",
    )
