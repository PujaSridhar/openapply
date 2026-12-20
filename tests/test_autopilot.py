"""The daily autopilot: queue, handoff to the agent's browser, moving on, dashboard, schedule."""

import json
from pathlib import Path

import pytest
import yaml

from openapply import autopilot as ap
from openapply.agent import push_next, queue_waiting, run_agent, take_next
from openapply.config import Config
from openapply.db import DB
from openapply.models import Job, Score
from openapply.report import gather, render_html


def job(n, **kw):
    base = dict(source="greenhouse", source_id=str(n), company=f"Co{n}", title=f"AI Engineer {n}",
                url=f"https://example.com/{n}", locations=["Bangalore, India"], description="Python, LLMs.")
    base.update(kw)
    return Job(**base)


@pytest.fixture
def world(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"data_dir": str(tmp_path / "data"), "search": {"min_score": 55},
                                    "autopilot": {"per_day": 3}}))
    cfg = Config(yaml.safe_load(path.read_text()), path)
    db = DB(cfg.db_path)
    jobs = [job(i) for i in range(6)]
    db.upsert_jobs(jobs)
    for i, j in enumerate(jobs):
        db.save_score(j.uid, Score(total=90 - i * 5, passed_filters=True, reasons=["r"]), "h")
    return cfg, db, jobs, path


def fake_prepare(db, cfg, uid, log=print):
    return f"/tmp/{uid}.pdf"


def test_handoff_file_keeps_order_and_real_ids(tmp_path):
    nxt = tmp_path / "agent-next.json"
    push_next(nxt, ["greenhouse:a:1", "ashby:b:2"], queue=True)
    assert queue_waiting(nxt)
    push_next(nxt, ["lever:c:3"], front=True)  # a job she pressed Apply on goes first
    push_next(nxt, ["ashby:b:2"])  # no doubles
    assert [take_next(nxt), take_next(nxt), take_next(nxt)] == ["lever:c:3", "greenhouse:a:1", "ashby:b:2"]
    assert take_next(nxt) is None and not nxt.exists() and not queue_waiting(nxt)
    nxt.write_text(json.dumps({"uids": ["<script>", "ok:1"]}))
    assert take_next(nxt) == "ok:1"
    push_next(nxt, ["one:1"])  # a single Apply is not a queue: it waits for the form before the next
    assert not queue_waiting(nxt)


def test_top_up_queues_the_best_new_matches(world):
    cfg, db, jobs, _ = world
    db.set_status(jobs[0].uid, "applied")
    db.set_status(jobs[1].uid, "skipped", force=True)
    db.add_event(jobs[2].uid, "agent", detail="ready: filled 4")  # already tried with Apply
    added, failed = ap.top_up(db, cfg, log=lambda *a: None, prepare_fn=fake_prepare)
    assert added == [jobs[3].uid, jobs[4].uid, jobs[5].uid] and not failed
    assert [r["resume"] for r in db.queue_rows()][0] == f"/tmp/{jobs[3].uid}.pdf"
    # the next morning: the queue is full, so nothing is added
    assert ap.top_up(db, cfg, log=lambda *a: None, prepare_fn=fake_prepare) == ([], [])
    # she applies to one and skips one: two places free up
    db.set_status(jobs[3].uid, "applied")
    db.set_status(jobs[4].uid, "skipped", force=True)
    states = {r["uid"]: r["state"] for r in db.queue_rows(open_only=False)}
    assert states[jobs[3].uid] == "applied" and states[jobs[4].uid] == "skipped"
    assert len(db.queue_rows()) == 1
    assert "1 in the queue, 1 ready to fill" in ap.summary(db, [])


def test_a_job_that_cant_be_prepared_is_queued_with_why(world):
    cfg, db, jobs, _ = world

    def broken(db, cfg, uid, log=print):
        if uid == jobs[1].uid:
            raise RuntimeError("resume file missing")
        return ""
    added, failed = ap.top_up(db, cfg, log=lambda *a: None, prepare_fn=broken)
    assert failed == [jobs[1].uid] and len(added) == 2
    row = next(r for r in db.queue_rows() if r["uid"] == jobs[1].uid)
    assert row["state"] == "failed" and "resume file missing" in row["detail"]


def test_prepare_writes_the_kit_without_model_calls(world, monkeypatch):
    cfg, db, jobs, _ = world
    fx = Path(__file__).parent / "fixtures" / "resume.md"
    cfg.data["profile"]["resume_file"] = str(fx)
    cfg.data["agent"]["tailored_resume"] = "off"
    upload = ap.prepare(db, cfg, jobs[0].uid, log=lambda *a: None)
    kit = Path(db.application(jobs[0].uid)["kit_dir"])
    assert (kit / "kit.md").exists() and db.calls_by_provider() == {}
    assert isinstance(upload, str)


@pytest.fixture
def agent_setup(tmp_path, monkeypatch):
    from openapply.resume import load_resume
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    cfg = Config({"data_dir": str(tmp_path / "data"),
                  "agent": {"providers": ["gemini"], "seconds_between_calls": 0}}, tmp_path / "config.yaml")
    db = DB(tmp_path / "data" / "x.db")
    resume = load_resume(Path(__file__).parent / "fixtures" / "resume.md")
    pdf = tmp_path / "resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    return cfg, db, resume, pdf


def drive(page, agent_setup, **kw):
    from openapply.agent import AgentModel
    cfg, db, resume, pdf = agent_setup
    return run_agent(page, job(1), values={"email": "a@example.com"}, facts={}, resume=resume, resume_upload=pdf,
                     model=AgentModel(cfg, db, session=object()), db=db, track="Main", years=1,
                     location="Bengaluru", log=lambda *a: None, **kw)


SIGN_IN = {"url": "https://x.myworkdayjobs.com/apply", "text": "Sign In", "buttons": ["Sign In"],
           "fields": [{"ref": "oa-0", "type": "email", "label": "Email Address", "required": True, "value": "",
                       "options": []},
                      {"ref": "oa-1", "type": "password", "label": "Password", "required": True, "value": "",
                       "options": []}]}


class NotingPage:
    """A sign-in page that never changes; records notes and pauses."""

    def __init__(self):
        self.notes, self.pauses = [], []

    def scan(self):
        return json.loads(json.dumps(SIGN_IN))

    def pause(self, message, choices, interrupt=None):
        self.pauses.append(message)
        return "next" if interrupt and interrupt() else "Stop"

    def note(self, message):
        self.notes.append(message)

    def settle(self):
        pass


def test_queue_mode_leaves_her_sign_in_in_its_tab(agent_setup):
    page = NotingPage()
    res = drive(page, agent_setup, move_on=lambda: True, signer=lambda p: ("her", "a new account is needed"))
    assert res.outcome == "needs_you" and page.notes and "next job in your queue" in page.notes[0]
    # without a queue waiting, it waits for her as before
    page = NotingPage()
    res = drive(page, agent_setup, move_on=lambda: False, signer=lambda p: ("her", ""))
    assert res.outcome == "stopped" and not page.notes


def test_dashboard_shows_the_queue_once(world):
    cfg, db, jobs, _ = world
    ap.top_up(db, cfg, log=lambda *a: None, prepare_fn=fake_prepare)
    db.queue_set(jobs[1].uid, "needs_you", "filled 6, left 2; the sign-in is yours")
    data = gather(db, cfg)
    assert {r["uid"] for r in data["matches"]}.isdisjoint({r["uid"] for r in data["queue"]})
    html = render_html(data, served=True, token="tok", notice="filling")
    assert "Your queue" in html and "action='/queue/fill'" in html and "Fill all 2" in html
    assert "action='/queue/skip'" in html and "Part-filled" in html and "the sign-in is yours" in html
    assert "each job opens in its own tab" in html.lower()
    static = render_html(data)
    assert "openapply queue fill" in static and "action='/queue/fill'" not in static


def test_fill_all_and_skip_from_the_dashboard(world):
    from openapply import dashboard
    cfg, db, jobs, path = world
    started = []

    class Proc:
        pid = 0

    def popen(cmd, **kw):
        started.append(cmd)
        return Proc()

    assert dashboard.start_queue_fill(path, popen=popen) == "queue_empty"
    ap.top_up(db, cfg, log=lambda *a: None, prepare_fn=fake_prepare)
    assert dashboard.start_queue_fill(path, popen=popen) == "filling"
    assert started[-1][-2:] == ["queue", "fill"]
    assert dashboard.skip_job(path, jobs[0].dedupe_key[:7]) == "skipped"
    assert db.status(jobs[0].uid) == "skipped" and jobs[0].uid not in {r["uid"] for r in db.queue_rows()}
    assert dashboard.skip_job(path, "<x>") == "nojob"
    assert dashboard.start_autopilot(path, popen=popen) == "autopilot"
    assert started[-1][-3:] == ["autopilot", "--no-fill", "--quiet"]
    dashboard._AGENT["proc"] = None


def test_queue_fill_hands_the_rest_to_the_agent(world, monkeypatch, capsys):
    from openapply import cli
    cfg, db, jobs, path = world
    ap.top_up(db, cfg, log=lambda *a: None, prepare_fn=fake_prepare)
    seen = {}
    monkeypatch.setattr(cli, "cmd_apply_agent", lambda c, d, uid, rest=None: seen.update(uid=uid, rest=rest))
    cli.main(["--config", str(path), "queue", "fill"])
    assert seen == {"uid": jobs[0].uid, "rest": [jobs[1].uid, jobs[2].uid]}
    cli.main(["--config", str(path), "queue"])
    assert "Ready to fill" in capsys.readouterr().out


def test_agent_records_each_queued_job(world, monkeypatch):
    """The real loop: three queued jobs, one filled, one left for her, one that breaks."""
    from openapply import agent, cli
    cfg, db, jobs, path = world
    ap.top_up(db, cfg, log=lambda *a: None, prepare_fn=fake_prepare)
    uids = [r["uid"] for r in db.queue_rows()]

    class Browser:
        def __init__(self, cfg, log=print):
            self.next_path = cfg.data_dir / agent.NEXT_JOB
            self.ctx = type("C", (), {"pages": [1]})()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def wants_next(self):
            return bool(agent._read_next(self.next_path).get("uids"))

        def queue_waiting(self):
            return agent.queue_waiting(self.next_path)

        def wait_for_next(self):
            return agent.take_next(self.next_path)

    outcomes = {uids[0]: "ready", uids[1]: "needs_you"}

    def fake_apply(cfg, db, uid, browser):
        if uid not in outcomes:
            raise RuntimeError("page broke")
        return agent.Result(outcome=outcomes[uid], pages=[{"filled": [1, 2], "left": [3]}], notes=["n"])

    monkeypatch.setattr(agent, "AgentBrowser", Browser)
    monkeypatch.setattr(cli, "_apply_agent", fake_apply)
    cli.cmd_apply_agent(cfg, db, uids[0], rest=uids[1:])
    states = {r["uid"]: r["state"] for r in db.queue_rows()}
    assert states == {uids[0]: "ready", uids[1]: "needs_you", uids[2]: "failed"}


def test_schedule_writes_the_mac_job_and_installs_nothing(world, monkeypatch, capsys):
    from openapply import cli
    cfg, db, jobs, path = world
    monkeypatch.setattr(Path, "home", lambda: path.parent / "home")
    cli.main(["--config", str(path), "schedule", "--at", "07:45", "--mac"])
    out = capsys.readouterr().out
    plist = (cfg.data_dir / "com.openapply.autopilot.plist").read_text()
    assert "<integer>7</integer>" in plist and "<integer>45</integer>" in plist
    assert "<string>autopilot</string>" in plist and str(path.resolve()) in plist
    assert "launchctl load" in out and not (path.parent / "home").exists()
    with pytest.raises(SystemExit):
        cli.main(["--config", str(path), "schedule", "--at", "25:00", "--mac"])


def test_plist_escapes_paths():
    text = ap.launchd_plist("/a&b/python", Path("/x<y>/config.yaml"), 8, 30)
    assert "&amp;" in text and "&lt;y&gt;" in text and "<y>" not in text


def test_settings_defaults_and_limits(world):
    cfg, *_ = world
    s = ap.settings(cfg)
    assert s["per_day"] == 3 and s["min_score"] == 55 and s["fill"] == "dashboard"
    cfg.data["autopilot"].update(per_day="lots", fill="MORNING")
    s = ap.settings(cfg)
    assert s["per_day"] == 10 and s["fill"] == "morning"


def test_notify_only_on_a_mac(monkeypatch):
    calls = []
    monkeypatch.setattr(ap.sys, "platform", "darwin")
    assert ap.notify('3 "new" jobs', run=lambda cmd, **kw: calls.append(cmd))
    assert calls[0][:2] == ["osascript", "-e"] and '"new"' not in calls[0][2]
    monkeypatch.setattr(ap.sys, "platform", "linux")
    assert not ap.notify("x", run=lambda *a, **k: calls.append(a))


def test_site_search_counts_say_what_they_are(world, monkeypatch):
    from openapply import finder

    class Site:
        @staticmethod
        def fetch(entry, session, keep, search_terms=None, countries=None):
            return [job(10 + i, source="sites", company="Amazon") for i in range(3)]  # already searched

    monkeypatch.setitem(finder.REGISTRY, "sites", Site)
    cfg, db, *_ = world
    cfg.data["sources"] = {"sites": ["amazon"]}
    lines = []
    monkeypatch.setattr(finder, "pause", lambda *a: None)
    finder.find_jobs(db, cfg, log=lines.append, session=object())
    assert any("3 match your titles (searched on the site)" in x for x in lines)
    assert not any("3 open" in x for x in lines)


def test_one_company_cant_fill_the_queue(world):
    cfg, db, jobs, _ = world
    cfg.data["autopilot"].update(per_day=4, per_company=2)
    amazon = [job(20 + i, source="sites", company=name, url=f"https://www.amazon.jobs/en/jobs/{i}")
              for i, name in enumerate(["Amazon.com Services LLC", "ADCI - Karnataka", "Amazon Dev Center", "AWS"])]
    db.upsert_jobs(amazon)
    for j in amazon:
        db.save_score(j.uid, Score(total=99, passed_filters=True), "h")
    added, _ = ap.top_up(db, cfg, log=lambda *a: None, prepare_fn=fake_prepare)
    assert sum(1 for u in added if u.startswith("sites:")) == 2 and len(added) == 4
    assert ap.company_key("sites", "ADCI - Karnataka", "https://www.amazon.jobs/x") == "amazon.jobs"
    assert ap.company_key("greenhouse", "Stripe", "https://stripe.com/jobs/1") == "stripe"


def test_dashboard_says_when_its_already_running(world, monkeypatch):
    from openapply import cli, dashboard

    def busy(*a, **k):
        raise OSError(48, "Address already in use")
    monkeypatch.setattr(dashboard, "serve", busy)
    cfg, db, jobs, path = world
    with pytest.raises(SystemExit) as e:
        cli.main(["--config", str(path), "dashboard", "--no-open"])
    assert "already running" in str(e.value) and "lsof -ti tcp:8765" in str(e.value)


def test_handoff_keeps_ids_with_spaces(tmp_path):
    """Amazon's own site makes ids with spaces; Fill all used to drop them, so those jobs never opened."""
    nxt = tmp_path / "agent-next.json"
    ids = ["sites:adci - karnataka:10632946", "sites:amazon.com services llc:10627520", "greenhouse:discord:1"]
    push_next(nxt, ids, queue=True)
    assert [take_next(nxt) for _ in ids] == ids
