import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from openapply.apply import map_label, plan_fill, values_for
from openapply.config import Config
from openapply.db import DB
from openapply.filters import apply_filters, countries_in, years_required
from openapply.match import heuristic_score
from openapply.models import Job
from openapply.report import render_html, gather
from openapply.resume import load_resume
from openapply.skills import extract_skills
from openapply.sources import ashby, greenhouse, lever, smartrecruiters, workday
from openapply.sources.url import detect
from openapply.tailor import build_kit, honesty_check, write_kit
from openapply.tracker import classify, guess_company, process_mails, read_local

FX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 14, tzinfo=timezone.utc)


def load(name):
    return json.loads((FX / name).read_text())


SEARCH = {
    "titles_include": ["machine learning engineer", "ai engineer", "data scientist", "software engineer",
                       "deep learning engineer"],
    "titles_exclude": ["senior", "staff", "principal", "lead", "manager"],
    "locations": [
        {"country": "India", "cities": ["Bengaluru", "Bangalore"], "remote_ok": True, "relocate": True},
        {"country": "United States", "remote_ok": True, "needs_sponsorship": True},
    ],
    "max_years_required": 2,
    "max_age_days": 30,
    "block_citizenship_required": True,
    "min_score": 50,
}


@pytest.fixture
def resume():
    return load_resume(FX / "resume.md")


@pytest.fixture
def gh_jobs():
    return greenhouse.parse(load("greenhouse.json"), "acmeai")


# ---- sources ------------------------------------------------------------------

def test_greenhouse_parse(gh_jobs):
    assert len(gh_jobs) == 3
    j = gh_jobs[0]
    assert j.company == "Acme AI" and j.title == "Machine Learning Engineer, New Grad"
    assert "RAG" in j.description and "<li>" not in j.description
    assert j.locations[0].startswith("Bengaluru")


def test_lever_parse():
    jobs = lever.parse(load("lever.json"), "betaco", "Beta Co")
    assert jobs[0].locations == ["Hyderabad, India", "Pune, India"]
    assert "Airflow" in jobs[0].description and jobs[0].salary.startswith("INR")
    assert jobs[0].posted_at.startswith("2026-12")


def test_ashby_parse_skips_unlisted_and_adds_country():
    jobs = ashby.parse(load("ashby.json"), "gammaco", "Gammaco")
    assert len(jobs) == 1
    assert jobs[0].remote and "United States" in jobs[0].locations[0]


def test_smartrecruiters_list_and_detail():
    jobs = smartrecruiters.parse_list(load("smartrecruiters_list.json"), "DeltaCorp")
    job = smartrecruiters.apply_detail(jobs[0], load("smartrecruiters_detail.json"))
    assert job.company == "Delta Corp" and "PyTorch" in job.description
    assert job.locations == ["Bengaluru, KA, IN"]


def test_workday_list_and_detail():
    entry = {"host": "example.wd5.myworkdayjobs.com", "tenant": "example", "site": "External", "name": "Example"}
    jobs = workday.parse_list(load("workday_list.json"), entry, now=NOW)
    assert jobs[0].posted_at == "2026-12-11"
    job = workday.apply_detail(jobs[0], load("workday_detail.json"))
    assert "CUDA" in job.description and job.locations == ["India, Bengaluru", "India, Pune"]


@pytest.mark.parametrize("url,expected", [
    ("https://job-boards.greenhouse.io/anthropic/jobs/4012345", ("greenhouse", "anthropic", "4012345")),
    ("https://boards.greenhouse.io/stripe", ("greenhouse", "stripe", None)),
    ("https://boards.greenhouse.io/embed/job_app?for=acme&token=55", ("greenhouse", "acme", "55")),
    ("https://jobs.lever.co/plaid/5f2a1c3e-1111-4a2b-9c3d-1234567890ab", ("lever", "plaid", "5f2a1c3e-1111-4a2b-9c3d-1234567890ab")),
    ("https://jobs.ashbyhq.com/openai", ("ashby", "openai", None)),
    ("https://careers.smartrecruiters.com/Visa", ("smartrecruiters", "Visa", None)),
    ("https://example.com/careers", None),
])
def test_detect(url, expected):
    assert detect(url) == expected


def test_detect_workday():
    src, entry, path = detect("https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/job/India/Engineer_JR1")
    assert src == "workday" and entry["site"] == "NVIDIAExternalCareerSite" and path == "/job/India/Engineer_JR1"


# ---- filters and scoring ------------------------------------------------------------------

def test_countries():
    assert countries_in("Remote - US") == {"united states"}
    assert countries_in("Austin, TX") == {"united states"}
    assert countries_in("Bengaluru, Karnataka, India") == {"india"}
    assert countries_in("Discuss with us") == set()  # lowercase 'us' is not the country


def test_years_required():
    assert years_required("You have 3+ years of experience with Python") == 3
    assert years_required("0-2 years of experience") == 0
    assert years_required("Requirements: 2 years experience. Nice to have: 7 years of experience in Go") == 2
    assert years_required("We have been around for 10 years.") is None


def test_filters(gh_jobs):
    good, senior, citizen = gh_jobs
    assert apply_filters(good, SEARCH, 1, NOW).passed
    r = apply_filters(senior, SEARCH, 1, NOW)
    assert not r.passed and any("senior" in b.lower() for b in r.blockers)
    r = apply_filters(citizen, SEARCH, 1, NOW)
    assert any("citizenship" in b for b in r.blockers)


def test_sponsorship_blocks_only_where_needed():
    job = ashby.parse(load("ashby.json"), "gammaco", "Gammaco")[0]
    r = apply_filters(job, SEARCH, 1, NOW)
    assert any("sponsor" in b for b in r.blockers)
    relaxed = dict(SEARCH, locations=[{"country": "United States", "remote_ok": True, "needs_sponsorship": False}])
    assert apply_filters(job, relaxed, 1, NOW).passed


def test_location_not_wanted():
    job = lever.parse(load("lever.json"), "betaco")[1]  # London
    assert any("Location" in b for b in apply_filters(job, SEARCH, 1, NOW).blockers)


def test_score_explains_itself(gh_jobs, resume):
    s = heuristic_score(gh_jobs[0], resume, SEARCH, 1, now=NOW)
    assert s.passed_filters and s.total >= 70
    assert "Python" in s.matched_skills and "RAG" in s.matched_skills
    assert any("new grads" in r for r in s.reasons)
    bad = heuristic_score(gh_jobs[1], resume, SEARCH, 1, now=NOW)
    assert not bad.passed_filters and bad.total <= 30


def test_skill_aliases_avoid_false_hits():
    assert "REST APIs" not in extract_skills("the rest of the team")
    assert "Go" not in extract_skills("we go fast")
    assert "Go" in extract_skills("Experience with Golang")
    assert "C++" in extract_skills("Strong C++ skills")


# ---- tailoring ------------------------------------------------------------------

def test_honesty_check(resume):
    assert honesty_check("Cut manual effort by 40% with LLM workflows", resume) == []
    problems = honesty_check("Cut costs by 75% using Kubernetes", resume)
    assert any("75%" in p for p in problems) and any("Kubernetes" in p for p in problems)


class FakeLLM:
    calls_left = 5

    def __init__(self, payload):
        self.payload = payload

    def json(self, *a, **k):
        return self.payload


def test_kit_rejects_invented_claims(gh_jobs, resume, tmp_path):
    profile = {"name": "Alex Example", "first_name": "Alex", "years_experience": 1,
               "facts": {"work_authorization": {"India": "Yes, Indian citizen"}, "notice_period": "Immediately"}}
    picked_count = 3
    payload = {
        "summary": "AI engineer who builds RAG systems in Python.",
        "bullets": [{"i": 0, "text": "Built a RAG assistant with embeddings and reranking, saving analysts ~30% of search time."},
                    {"i": 1, "text": "Scaled a Kubernetes platform to 10M users."}],
        "why_company": "Acme AI builds LLM agents for new grads to work on.",
        "why_role": "I build RAG systems in Python.", "about_you": "x", "project": "FinBot fine-tune with QLoRA.",
        "cover_letter": "", "outreach_note": "Hi!",
    }
    kit = build_kit(gh_jobs[0], None, resume, profile, SEARCH, FakeLLM(payload))
    assert kit.answers["work_authorization"] == "Yes, Indian citizen"
    assert not any("Kubernetes" in b for b in kit.bullets)  # invented claim fell back to the original
    assert any("original wording" in f for f in kit.flags)
    out = write_kit(kit, tmp_path)
    assert (out / "kit.md").exists() and json.loads((out / "answers.json").read_text())["notice_period"] == "Immediately"


def test_kit_without_model(gh_jobs, resume):
    kit = build_kit(gh_jobs[0], None, resume, {"name": "Alex", "facts": {}}, SEARCH, None)
    assert kit.bullets and kit.method == "template"
    assert any("Still to fill in" in f for f in kit.flags)


# ---- apply helper ------------------------------------------------------------------

def test_label_mapping_is_conservative():
    assert map_label("First Name *") == "first_name"
    assert map_label("Will you now or in the future require visa sponsorship?") == "needs_sponsorship"
    assert map_label("Why do you want to work at Acme?") == "why_company"
    assert map_label("I agree to the privacy policy", "checkbox") is None
    assert map_label("Gender") is None
    assert map_label("Are you a protected veteran?") is None
    assert map_label("I certify that the information above is true") is None
    assert map_label("Date of birth") is None


def test_plan_fill_never_touches_boxes():
    fields = [
        {"ref": "a", "tag": "input", "type": "text", "label": "First Name"},
        {"ref": "b", "tag": "input", "type": "checkbox", "label": "I agree to the terms"},
        {"ref": "c", "tag": "input", "type": "file", "label": "Resume/CV"},
        {"ref": "d", "tag": "textarea", "type": "textarea", "label": "Why this role?"},
        {"ref": "e", "tag": "input", "type": "radio", "label": "Yes"},
        {"ref": "f", "tag": "input", "type": "text", "label": "Salary expectations"},
    ]
    vals = values_for({"first_name": "Alex"}, {"why_role": "Because.", "salary_expectation": "[fill in]"})
    plan = {p["ref"]: p["action"] for p in plan_fill(fields, vals)}
    assert plan == {"a": "type", "b": "leave", "c": "upload_resume", "d": "type", "e": "leave", "f": "leave"}


# ---- tracker + db + report ------------------------------------------------------------------

def test_classify_and_company():
    mails = {m.message_id: m for m in read_local(FX / "emails")}
    assert classify(mails["<confirm-1@greenhouse.io>"]) == "applied"
    assert guess_company(mails["<confirm-1@greenhouse.io>"]) == "Acme AI"
    assert classify(mails["<oa-1@acme.ai>"]) == "oa"
    assert classify(mails["<rej-1@betaco.com>"]) == "rejected"
    assert classify(mails["<alert-1@linkedin.com>"]) is None
    assert guess_company(mails["<tool-1@tsenta.com>"]) == "Raana Semiconductors"
    assert classify(mails["<int-1@gammaco.com>"]) == "interview"


def test_pipeline_end_to_end(tmp_path, gh_jobs, resume):
    db = DB(tmp_path / "t.db")
    jobs = gh_jobs + lever.parse(load("lever.json"), "betaco", "Beta Co") + ashby.parse(load("ashby.json"), "gammaco", "Gammaco")
    new, dupes = db.upsert_jobs(jobs)
    assert new == len(jobs) and dupes == 0
    # The same Acme role cross-posted on another board is a duplicate.
    twin = Job(source="lever", source_id="x", company="Acme AI", title="Machine Learning Engineer, New Grad",
               url="u", locations=["Bengaluru, Karnataka, India"])
    assert db.upsert_jobs([twin]) == (0, 1)
    for j in jobs:
        db.save_score(j.uid, heuristic_score(j, resume, SEARCH, 1, now=NOW), resume.hash)
    db.set_status(gh_jobs[0].uid, "applied")
    beta = [j for j in jobs if j.company == "Beta Co"][0]
    db.set_status(beta.uid, "applied")
    others = [j for j in jobs if j.uid not in (gh_jobs[0].uid, beta.uid)]
    stats = process_mails(db, read_local(FX / "emails"))
    assert db.status(gh_jobs[0].uid) == "oa"  # confirmation then assessment
    assert db.status(beta.uid) == "rejected"
    assert all(db.status(j.uid) == "new" for j in others)  # jobs you only found are never touched
    assert stats["imported"] >= 1  # Raana application found only in email
    again = process_mails(db, read_local(FX / "emails"))
    assert again["already_seen"] == stats["hiring"]
    cfg = Config({"search": SEARCH, "data_dir": str(tmp_path)})
    html = render_html(gather(db, cfg))
    assert "Needs you" in html and "Acme AI" in html


def test_status_only_moves_forward(tmp_path, gh_jobs):
    db = DB(tmp_path / "s.db")
    db.upsert_jobs(gh_jobs[:1])
    uid = gh_jobs[0].uid
    assert db.set_status(uid, "interview")
    assert not db.set_status(uid, "applied")  # an old confirmation can't undo an interview
    assert db.status(uid) == "interview"
    assert db.set_status(uid, "applied", force=True)


def test_confirmation_with_next_steps_is_not_an_interview():
    from openapply.tracker import Mail
    m = Mail("x", "2026-12-01T00:00:00+00:00", "Acme", "jobs@acme.ai", "We received your application",
             "Thanks for applying! Next steps: our team will review your application and get back to you.")
    assert classify(m) == "applied"
