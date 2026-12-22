import json

import openapply.agent as agent
from openapply.models import Job
from openapply.selftest import TEST_VALUES, family, pick_jobs, report, try_one, verdict
from test_agent import FakePage, greenhouse, setup, workday  # noqa: F401  (setup is a fixture)


class Tab:
    closed = False

    def is_closed(self):
        return self.closed

    def close(self):
        self.closed = True


class Browser:
    def __init__(self):
        self.tabs = []

    def new_tab(self):
        self.tabs.append(Tab())
        return self.tabs[-1]


def test_family():
    assert family("https://nvidia.wd5.myworkdayjobs.com/x/apply") == "workday"
    assert family("https://jobs.ashbyhq.com/notion/1/application") == "ashby"
    assert family("https://boards.greenhouse.io/acme/jobs/1") == "greenhouse"
    assert family("https://evil-greenhouse.io.example.com/") == "other"


def test_selftest_fills_with_test_details_and_never_presses(setup, monkeypatch):
    cfg, db, _, _ = setup
    pages = []
    monkeypatch.setattr(agent, "open_form", lambda pg, url, log=None: True)
    monkeypatch.setattr(agent, "BrowserPage", lambda pg: pages.append(FakePage([greenhouse()])) or pages[-1])
    browser = Browser()
    job = Job(source="greenhouse", source_id="1", company="Acme", title="AI Engineer",
              url="https://boards.greenhouse.io/acme/jobs/1")
    row = try_one(browser, cfg, db, job)
    page = pages[0]
    assert row["form"] and row["filled"] > 0 and not row["error"]
    assert not [a for a in page.actions if a[0] in ("click", "upload")]  # nothing pressed, nothing uploaded
    typed = {a[2] for a in page.actions if a[0] == "fill"}
    assert TEST_VALUES["email"] in typed and "alex@example.com" not in typed
    assert browser.tabs[0].closed
    assert verdict(row) in ("OK", "PARTLY") and "Acme" in report([row])


def test_selftest_reports_a_sign_in_page_and_errors(setup, monkeypatch):
    cfg, db, _, _ = setup
    monkeypatch.setattr(agent, "open_form", lambda pg, url, log=None: False)
    monkeypatch.setattr(agent, "BrowserPage", lambda pg: FakePage(workday()))
    job = Job(source="workday", source_id="1", company="Acme", title="ML", url="https://acme.wd1.myworkdayjobs.com/x")
    row = try_one(Browser(), cfg, db, job)
    assert row["sign_in"] and verdict(row) == "SIGN-IN"

    def boom(pg, url, log=None):
        raise TimeoutError("Timeout 45000ms exceeded")
    monkeypatch.setattr(agent, "open_form", boom)
    row = try_one(Browser(), cfg, db, job)
    assert verdict(row) == "ERROR" and "Timeout" in row["error"]
    json.dumps(row)


def test_pick_jobs_spreads_over_sites(setup):
    _, db, _, _ = setup
    jobs = [Job(source="greenhouse", source_id=str(i), company=f"C{i}", title="AI Engineer",
                url=f"https://boards.greenhouse.io/c{i}/jobs/{i}") for i in range(5)]
    jobs.append(Job(source="workday", source_id="w", company="N", title="ML",
                    url="https://n.wd5.myworkdayjobs.com/x/job/1"))
    db.upsert_jobs(jobs)
    picked = pick_jobs(db, per_site=2)
    assert sum(1 for j in picked if j.source == "greenhouse") == 2 and any(j.source == "workday" for j in picked)
    assert [j.source for j in pick_jobs(db, per_site=2, only=["workday"])] == ["workday"]


def test_a_crash_is_one_line_plus_a_log(tmp_path, monkeypatch):
    import pytest
    from openapply import cli
    monkeypatch.chdir(tmp_path)

    def boom(args):
        raise RuntimeError("Target page, context or browser has been closed")
    parser = cli.build_parser()
    args = parser.parse_args(["--config", str(tmp_path / "none.yaml"), "list"])
    args.fn = boom
    monkeypatch.setattr(cli, "build_parser", lambda: type("P", (), {"parse_args": lambda self, a: args})())
    with pytest.raises(SystemExit) as e:
        cli.main([])
    assert "Something went wrong" in str(e.value) and "errors.log" in str(e.value)
    assert "RuntimeError" in (tmp_path / "data" / "errors.log").read_text()


def test_left_list_drops_repeats_and_groups_tick_boxes():
    from openapply.selftest import sort_left
    left = [
        {"label": "AI Policy for Application*", "reason": "personal, legal or consent question, yours to answer", "required": True, "ftype": "select"},
        {"label": "AI Policy for Application*", "reason": "personal, legal or consent question, yours to answer", "required": True, "ftype": "text"},
        {"label": "Why do you want to work here?*", "reason": "no model set up", "required": True, "ftype": "textarea"},
        {"label": "Why do you want to work here?*", "reason": "no model set up", "required": True, "ftype": "text"},
        {"label": "English", "reason": "boxes are yours to tick", "required": True, "ftype": "checkbox"},
        {"label": "Spanish", "reason": "boxes are yours to tick", "required": True, "ftype": "checkbox"},
        {"label": "Middle name", "reason": "no model set up", "required": False, "ftype": "text"},
    ]
    gaps, yours = sort_left(left)
    assert gaps == ["Why do you want to work here?* (no model set up)"]
    assert len(yours) == 2 and yours[1].startswith("2 required tick boxes: English; Spanish")


def test_only_left_for_you_counts_as_ok():
    from openapply.selftest import verdict
    row = {"error": "", "sign_in": False, "form": True, "filled": 5, "left_required": [], "left_yours": ["x"]}
    assert verdict(row) == "OK"


def test_sign_in_check_stops_right_after_signing_in(setup, monkeypatch):
    cfg, db, _, _ = setup
    monkeypatch.setattr(agent, "open_form", lambda pg, url, log=None: False)
    fake = FakePage(workday())
    monkeypatch.setattr(agent, "BrowserPage", lambda pg: fake)
    seen = []

    class FakeSignIn:
        def __init__(self, cfg, log=print, **kw):  # rejected=: the run's one-try-per-site memory
            self.log = log

        def __call__(self, bp):
            seen.append(bp)
            self.log("  signed in to acme.wd1.myworkdayjobs.com")
            return "done", ""
    monkeypatch.setattr(agent, "SignIn", FakeSignIn)
    job = Job(source="workday", source_id="1", company="Acme", title="ML", url="https://acme.wd1.myworkdayjobs.com/x")
    row = try_one(Browser(), cfg, db, job, sign_in=True)
    assert seen == [fake]  # the real page, not the dry-run wrapper
    assert verdict(row) == "SIGNED IN" and row["filled"] == 0
    assert "signed in to acme" in report([row])
