"""Location best fit, seniority hint, posting age, resume tracks and company career sites."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from openapply.config import Config, ConfigError
from openapply.dashboard import parse_form, render_settings, save_config
from openapply.db import DB
from openapply.filters import apply_filters, hours_old, judge_location
from openapply.match import best_score, score_all, settings_key, tracks_for
from openapply.models import Job
from openapply.report import gather, render_html
from openapply.resume import load_resume
from openapply.sources import sites
from openapply.sources.sites import amazon, eightfold

from test_dashboard import submitted_form

FX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 14, 12, tzinfo=timezone.utc)
INDIA = [{"country": "India", "cities": ["Bengaluru", "Bangalore"], "remote_ok": True, "relocate": True}]


def job(**kw):
    base = dict(source="greenhouse", source_id="1", company="Acme", title="Machine Learning Engineer",
                url="https://example.com/1", locations=["Bangalore, India"], description="Python, PyTorch.")
    base.update(kw)
    return Job(**base)


# ---- location -----------------------------------------------------------------------------

def test_best_location_wins_over_first_listed():
    j = job(locations=["Delhi, India", "Mumbai, India", "Bangalore - Remote"])
    v = judge_location(j, INDIA)
    assert v.ok and v.preferred_city and not v.relocating


def test_country_without_cities_is_not_relocating():
    j = job(locations=["Seattle, WA, United States"])
    v = judge_location(j, [{"country": "United States", "remote_ok": True}])
    assert v.ok and not v.relocating


def test_other_city_is_relocating():
    v = judge_location(job(locations=["Delhi, India"]), INDIA)
    assert v.ok and v.relocating


# ---- seniority ----------------------------------------------------------------------------

def test_senior_hint_when_no_years_given():
    j = job(description="You have a demonstrated track record of shipping LLM products in enterprise environments.")
    f = apply_filters(j, {"locations": INDIA}, 1, NOW)
    assert f.senior_hint and any("experienced hires" in c for c in f.concerns)
    plain = apply_filters(job(description="Python and PyTorch."), {"locations": INDIA}, 1, NOW)
    assert plain.senior_hint is None


# ---- posting age --------------------------------------------------------------------------

def test_24_hour_limit_uses_hours():
    fresh = job(posted_at=(NOW - timedelta(hours=20)).isoformat())
    old = job(posted_at=(NOW - timedelta(hours=30)).isoformat())
    assert apply_filters(fresh, {"max_age_days": 1}, 0, NOW).passed
    blocked = apply_filters(old, {"max_age_days": 1}, 0, NOW)
    assert not blocked.passed and "24-hour" in blocked.blockers[0]
    assert hours_old("") is None and hours_old("not a date") is None


def test_settings_page_age_picks():
    page = render_settings({"search": {"max_age_days": 3}}, "t")
    assert "Past 24 hours" in page and "<option value='3' selected>" in page
    form = submitted_form(page)
    form["max_age_days"] = ["1"]
    new, _ = parse_form(form, {"search": {"max_age_days": 3}})
    assert new["search"]["max_age_days"] == 1
    form["max_age_days"], form["max_age_custom"] = ["custom"], ["10"]
    assert parse_form(form, {})[0]["search"]["max_age_days"] == 10
    form["max_age_days"] = [""]
    assert parse_form(form, {})[0]["search"]["max_age_days"] is None


def _db_with(tmp_path, jobs, scores_track="Main"):
    db = DB(tmp_path / "t.db")
    db.upsert_jobs(jobs)
    from openapply.models import Score
    for j in jobs:
        db.save_score(j.uid, Score(total=80, passed_filters=True, reasons=["r"], track=scores_track), "k")
    return db


def test_dashboard_age_filter(tmp_path):
    now = datetime.now(timezone.utc)
    jobs = [job(source_id="a", title="Fresh ML Engineer", posted_at=(now - timedelta(hours=5)).isoformat()),
            job(source_id="b", title="Old ML Engineer", posted_at=(now - timedelta(days=9)).isoformat()),
            job(source_id="c", title="Undated ML Engineer", posted_at="")]
    db = _db_with(tmp_path, jobs)
    cfg = Config({"search": {"min_score": 50}})
    titles = lambda d: {r["title"] for r in d["matches"]}
    assert titles(gather(db, cfg)) == {"Fresh ML Engineer", "Old ML Engineer", "Undated ML Engineer"}
    day = gather(db, cfg, age_days=1)
    assert titles(day) == {"Fresh ML Engineer"} and day["undated"] == 1
    assert titles(gather(db, cfg, age_days=14)) == {"Fresh ML Engineer", "Old ML Engineer"}
    page = render_html(day, served=True)
    assert "Past 24 hours" in page and "no posting date" in page and "posted today" in page
    assert "/?age=" not in render_html(day)  # the static file has no links that need the server


# ---- resume tracks ------------------------------------------------------------------------

def test_no_tracks_means_one_main_track(tmp_path):
    cfg = Config({"profile": {"resume_file": "profile/resume.md", "resume_upload": "profile/cv.pdf"},
                  "search": {"titles_include": ["ml engineer"]}}, tmp_path / "config.yaml")
    [t] = cfg.tracks()
    assert t["name"] == "Main" and t["titles"] == ["ml engineer"]
    assert t["resume_upload"] == tmp_path / "profile/cv.pdf"


def test_tracks_config(tmp_path):
    cfg = Config({"search": {"titles_include": ["engineer"]},
                  "tracks": [{"name": "ML", "resume_file": "profile/ml.pdf", "titles": ["machine learning"]},
                             {"name": "Backend", "resume_file": "profile/backend.md", "resume_upload": "profile/b.pdf"}]},
                 tmp_path / "config.yaml")
    ml, be = cfg.tracks()
    assert ml["resume_upload"] == tmp_path / "profile/ml.pdf"  # a PDF resume is also the upload
    assert be["titles"] == ["engineer"]  # no roles of its own: uses the main list
    assert cfg.all_titles() == ["engineer", "machine learning"]
    assert cfg.track("nope")["name"] == "ML"
    with pytest.raises(ConfigError):
        Config({"tracks": [{"name": "A"}, {"name": "a"}]})


def test_each_job_scored_with_the_resume_for_its_role():
    ml = load_resume(FX / "resume.md")
    be = load_resume(FX / "resume_backend.md")
    tracks = [({"name": "ML", "titles": ["machine learning", "ai engineer"]}, ml),
              ({"name": "Backend", "titles": ["backend", "software engineer"]}, be)]
    backend_job = job(title="Backend Engineer", description="Go, PostgreSQL, Redis, Kafka, Kubernetes on AWS.")
    ml_job = job(title="Machine Learning Engineer", description="Python, PyTorch, LLMs, RAG.")
    assert [t["name"] for t, _ in tracks_for(backend_job, tracks)] == ["Backend"]
    score, track, resume = best_score(backend_job, tracks, {"locations": INDIA}, 1)
    assert track["name"] == "Backend" and score.track == "Backend" and "Kafka" in score.matched_skills
    score, track, _ = best_score(ml_job, tracks, {"locations": INDIA}, 1)
    assert track["name"] == "ML"
    # a title that fits no track is scored with the first and fails the title check
    score, track, _ = best_score(job(title="Product Designer"), tracks, {"locations": INDIA}, 1)
    assert track["name"] == "ML" and not score.passed_filters


def test_score_all_saves_track_and_old_dbs_upgrade(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)  # a database from before tracks
    con.execute("CREATE TABLE scores (uid TEXT PRIMARY KEY, total INTEGER, passed INTEGER, reasons TEXT, "
                "concerns TEXT, blockers TEXT, matched TEXT, missing TEXT, method TEXT, resume_hash TEXT, scored_at TEXT)")
    con.commit()
    con.close()
    db = DB(path)
    db.upsert_jobs([job(title="Backend Engineer", description="Go and Kafka")])
    cfg = Config({"search": {"min_score": 0}})
    tracks = [({"name": "ML", "titles": ["machine learning"]}, load_resume(FX / "resume.md")),
              ({"name": "Backend", "titles": ["backend"]}, load_resume(FX / "resume_backend.md"))]
    score_all(db, cfg, tracks, log=lambda *_: None)
    uid = db.jobs()[0].uid
    assert db.score_for(uid).track == "Backend"
    again = score_all(db, cfg, tracks, log=lambda *_: None)
    assert again["skipped_unchanged"] == 1


def test_scoring_version_is_part_of_the_key(monkeypatch):
    import openapply.match as m
    a = settings_key("r" * 20, {}, 0)
    monkeypatch.setattr(m, "SCORING_VERSION", m.SCORING_VERSION + 1)
    assert settings_key("r" * 20, {}, 0) != a


def test_filters_page_resume_rows(tmp_path):
    raw = {"profile": {"resume_file": "profile/resume.md"}, "search": {}, "sources": {}}
    page = render_settings(raw, "t")
    assert "Resumes" in page and "value='Main'" in page
    form = submitted_form(page)
    new, _ = parse_form(form, raw)
    assert "tracks" not in new  # untouched: the file stays without a tracks block
    form["trk_name_1"], form["trk_file_1"], form["trk_titles_1"] = ["Backend"], ["profile/backend.pdf"], ["backend, sde"]
    new, _ = parse_form(form, raw)
    assert new["tracks"] == [{"name": "Main", "resume_file": "profile/resume.md"},
                             {"name": "Backend", "resume_file": "profile/backend.pdf", "titles": ["backend", "sde"]}]
    form["trk_file_1"] = [""]
    with pytest.raises(ConfigError):
        parse_form(form, raw)
    # saving writes the block and keeps the rest of the file
    path = tmp_path / "config.yaml"
    path.write_text("# mine\nprofile:\n  resume_file: profile/resume.md\nsearch: {}\nsources: {}\n")
    form["trk_file_1"] = ["profile/backend.pdf"]
    save_config(path, parse_form(form, yaml.safe_load(path.read_text()))[0])
    text = path.read_text()
    assert text.startswith("# mine") and yaml.safe_load(text)["tracks"][1]["name"] == "Backend"


# ---- company career sites -----------------------------------------------------------------

def test_amazon_parse():
    [j] = amazon.parse(json.loads((FX / "amazon.json").read_text()))
    assert j.source == "sites" and j.source_id == "2901234" and j.title == "Applied Scientist I, Alexa AI"
    assert j.url == "https://www.amazon.jobs/en/jobs/2901234/applied-scientist-i-alexa-ai"
    assert j.posted_at == "2026-12-10" and "PyTorch" in j.description and "<b>" not in j.description
    assert j.locations == ["Bengaluru, Karnataka, IND"]


def test_eightfold_parse_both_shapes():
    site = {"host": "careers.qualcomm.com", "domain": "qualcomm.com", "name": "Qualcomm"}
    a, b = eightfold.parse(json.loads((FX / "eightfold_v2.json").read_text()), site)
    assert a.company == "Qualcomm" and a.locations[0].startswith("Bangalore") and a.posted_at.startswith("2025-12-13")
    assert b.remote and b.url == "https://careers.qualcomm.com/careers/job/446700002"
    assert b.posted_at == a.posted_at  # milliseconds handled
    ms = {"host": "apply.careers.microsoft.com", "domain": "microsoft.com", "name": "Microsoft"}
    [c] = eightfold.parse(json.loads((FX / "eightfold_pcsx.json").read_text()), ms)
    assert c.title == "Software Engineer II" and c.url == "https://apply.careers.microsoft.com/careers/job/1970000123"


def test_site_names_resolve():
    assert sites.resolve("Adobe")[0] == "workday"
    assert sites.resolve("microsoft")[0] == "eightfold"
    assert sites.resolve("amazon") == ("amazon", None)
    with pytest.raises(ValueError, match="isn't supported"):
        sites.resolve("google")
    with pytest.raises(ValueError, match="no adapter"):
        sites.resolve("somewhere")
    assert sites.resolve({"type": "eightfold", "host": "h", "domain": "d"})[0] == "eightfold"


def test_filters_page_sites():
    page = render_settings({}, "t")
    assert "Company career sites" in page and "Qualcomm" in page and "Google" in page
    form = submitted_form(page)
    form["site_amazon"] = ["on"]
    custom = {"type": "eightfold", "host": "h", "domain": "d", "name": "X"}
    new, _ = parse_form(form, {"sources": {"sites": ["qualcomm", custom]}})
    assert new["sources"]["sites"] == ["amazon", custom]
    Config(new)  # still valid


def test_fetch_with_fake_session():
    class Resp:
        def __init__(self, data):
            self.data = data
        def raise_for_status(self):
            pass
        def json(self):
            return self.data

    class Session:
        calls = []
        def get(self, url, params=None, timeout=None):
            self.calls.append((url, params))
            return Resp(json.loads((FX / "amazon.json").read_text()))

    import openapply.sources.sites.amazon as am
    am.pause = lambda *_: None
    s = Session()
    jobs = sites.fetch("amazon", s, lambda t: "scientist" in t.lower(), ["applied scientist"], ["India"])
    assert len(jobs) == 1 and s.calls[0][1]["loc_query"] == "India"
