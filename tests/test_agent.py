"""The apply agent, tested on recorded form pages with a fake browser and a fake model.

No real browser or model is used: FakePage replays recorded pages and records every
action, and FakeSession plays the model's HTTP API.
"""

import copy
import json
import os
from pathlib import Path

import pytest

from openapply import agent
from openapply.agent import (AgentModel, advance_button, check_answers, is_forbidden_button, leave_reason,
                             match_option, page_state, run_agent)
from openapply.config import Config, ConfigError
from openapply.dashboard import start_agent
from openapply.db import DB
from openapply.models import Job
from openapply.report import gather, render_html
from openapply.resume import load_resume

FX = Path(__file__).parent / "fixtures"
FORMS = FX / "forms"

VALUES = {"first_name": "Alex", "last_name": "Example", "email": "alex@example.com", "phone": "+91 90000 00000",
          "linkedin": "https://linkedin.com/in/alex", "needs_sponsorship": "No", "work_authorization": "Yes",
          "how_did_you_hear": "Company careers page", "current_location": "Bengaluru, India",
          "why_company": "I want to work on Acme's retrieval products, where my RAG work fits."}


class FakePage:
    def __init__(self, snaps, pause_answers=None):
        self.snaps = copy.deepcopy(snaps)
        self.i = 0
        self.actions = []
        self.pauses = []
        self.pause_answers = list(pause_answers or [])

    def scan(self):
        return copy.deepcopy(self.snaps[self.i])

    def _field(self, ref):
        return next(f for f in self.snaps[self.i]["fields"] if f["ref"] == ref)

    def fill(self, ref, value, label=""):
        self.actions.append(("fill", self._field(ref)["label"], value))
        self._field(ref)["value"] = value
        return True

    def choose(self, ref, value, option_ref=None):
        f = self._field(ref)
        if f["type"] == "radio":
            assert option_ref == next(o["ref"] for o in f["options"] if o["text"] == value)
        self.actions.append(("choose", f["label"], value))
        self._field(ref)["value"] = value
        return True

    def upload(self, ref, path):
        self.actions.append(("upload", self._field(ref)["label"], str(path)))
        return True

    def mark(self, ref, state):
        pass

    def click(self, text):
        assert not is_forbidden_button(text), f"pressed {text}"
        self.actions.append(("click", text))
        if self.i < len(self.snaps) - 1:
            self.i += 1

    def settle(self):
        pass

    def pause(self, message, choices, interrupt=None):
        self.pauses.append(message)
        if interrupt and interrupt():
            return "next"
        answer = self.pause_answers.pop(0) if self.pause_answers else choices[0]
        if answer == "I submitted it" and self.i < len(self.snaps) - 1:
            self.i += 1  # the site's confirmation page
        if "Sign in" in message:  # she signs in herself; the form shows next
            self.i += 1
        return answer


class FakeResponse:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


class FakeSession:
    """Answers model calls from a list of (status, answers) replies, in order."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "body": json})
        status, answers = self.replies.pop(0)
        if status != 200:
            return FakeResponse(status, {"error": {"message": "Resource has been exhausted (e.g. check quota)."}})
        content = __import__("json").dumps({"answers": answers})
        return FakeResponse(200, {"choices": [{"message": {"content": content}}]})


def job(**kw):
    base = dict(source="greenhouse", source_id="1", company="Acme", title="AI Engineer",
                url="https://example.com/1", locations=["Bangalore, India"], description="RAG, Python, LLMs.")
    base.update(kw)
    return Job(**base)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    cfg = Config({"data_dir": str(tmp_path / "data"),
                  "agent": {"providers": ["gemini"], "seconds_between_calls": 0, "daily_limit": {"gemini": 20}}},
                 tmp_path / "config.yaml")
    db = DB(tmp_path / "data" / "x.db")
    resume = load_resume(FX / "resume.md")
    pdf = tmp_path / "resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    return cfg, db, resume, pdf


def run(page, setup, session=None, **kw):
    cfg, db, resume, pdf = setup
    model = AgentModel(cfg, db, session=session or FakeSession([]))
    return run_agent(page, kw.pop("job", job()), values=VALUES, facts={"needs_sponsorship": "No"}, resume=resume,
                     resume_upload=pdf, model=model, db=db, track="Main", years=1, location="Bengaluru",
                     log=lambda *a: None, **kw)


def greenhouse():
    return json.loads((FORMS / "greenhouse_page.json").read_text())


def workday():
    return json.loads((FORMS / "workday_pages.json").read_text())


# ---- the hard limits ----------------------------------------------------------------------------

def test_leave_rules():
    assert leave_reason({"type": "password", "label": "Password"})
    assert leave_reason({"type": "checkbox", "label": "Send me job alerts"})
    assert leave_reason({"type": "text", "label": "Date of birth"})
    assert leave_reason({"type": "select", "label": "Veteran Status", "options": ["Yes", "No"]})
    assert leave_reason({"type": "select", "label": "Which applies to you?",
                         "options": ["Option A", "Decline to self-identify"]})
    assert leave_reason({"type": "text", "label": "Type your full name as your electronic signature"})
    assert leave_reason({"type": "text", "label": "First name"}) is None


def test_never_submit_buttons():
    for text in ("Submit", "Submit Application", "Send application", "Finish", "Confirm and submit", "Apply",
                 "Create Account", "Sign In", "Continue to submit"):
        assert is_forbidden_button(text), text
        assert advance_button([text]) is None, text
    assert advance_button(["Back", "Save and Continue"]) == "Save and Continue"
    assert advance_button(["Next"]) == "Next"


def test_sign_in_page_is_detected():
    pages = workday()
    assert page_state(pages[0]) == "sign_in"
    assert page_state(pages[1]) == "form"
    assert page_state({"fields": [{"type": "email", "label": "Email"}], "text": "Create an account to apply"}) == "sign_in"


def test_match_option():
    assert match_option("No", ["Select...", "Yes", "No"]) == "No"
    assert match_option("Yes, I am authorized", ["Yes", "No"]) == "Yes"
    assert match_option("I do not need sponsorship", ["Yes", "No"]) == "No"
    assert match_option("Shipped to production users", ["None", "Built a prototype", "Shipped to production users"])
    assert match_option("Maybe", ["Yes", "No"]) is None


# ---- one Greenhouse page --------------------------------------------------------------------------

def test_greenhouse_page_fills_and_stops_before_submit(setup):
    session = FakeSession([(200, {"oa-8": "Shipped to production users",
                                  "oa-9": "I built a RAG assistant over internal documents with embeddings and reranking.",
                                  "oa-10": "MS Computer Science"})])
    page = FakePage([greenhouse()], pause_answers=["Not yet"])
    res = run(page, setup, session)
    assert res.outcome == "ready" and res.model_calls == 1
    acts = {a[1]: a[2] for a in page.actions if a[0] != "click"}
    assert acts["First Name *"] == "Alex" and acts["Email *"] == "alex@example.com"
    assert acts["Will you now or in the future require visa sponsorship? *"] == "No"
    assert acts["Which of these best describes your experience with LLM applications? *"] == "Shipped to production users"
    assert acts["Resume/CV *"].endswith("resume.pdf")
    assert "Cover Letter" not in acts
    for never in ("Gender", "Are you Hispanic/Latino?", "Veteran Status", "I agree to the privacy notice *",
                  "Send me job alerts"):
        assert never not in acts
    assert not any(a[0] == "click" for a in page.actions)  # only Submit was on the page; never pressed
    assert "press Submit yourself" in page.pauses[-1]


def test_model_only_sees_what_it_needs(setup):
    session = FakeSession([(200, {})])
    run(FakePage([greenhouse()]), setup, session)
    prompt = session.calls[0]["body"]["messages"][1]["content"]
    for private in ("alex@example.com", "+91 90000", "Alex"):
        assert private not in prompt.split("RESUME:")[0] + prompt.split("FORM (data):")[1]
    form = prompt.split("FORM (data):")[1]
    for asked in ("LLM applications", "retrieval system", "highest degree"):
        assert asked in form
    for not_asked in ("Gender", "Hispanic", "Veteran", "privacy notice", "First Name", "visa sponsorship"):
        assert not_asked not in form


def test_made_up_answers_are_left_for_you(setup):
    session = FakeSession([(200, {"oa-8": "Expert",
                                  "oa-9": "I built a Kubernetes platform serving 5 million users.",
                                  "oa-10": None})])
    page = FakePage([greenhouse()])
    res = run(page, setup, session)
    left = {s["label"]: s["reason"] for s in res.pages[0]["left"]}
    assert "isn't one of the options" in left["Which of these best describes your experience with LLM applications? *"]
    assert "resume doesn't show" in left["Describe a retrieval system you built."]
    assert "couldn't answer" in left["What is your highest degree?"]
    labels = [a[1] for a in page.actions]
    assert "Describe a retrieval system you built." not in labels


def test_model_cannot_fill_forbidden_fields_even_if_it_tries():
    ask = [{"ref": "g", "type": "select", "label": "Gender", "options": ["Female", "Male"]}]
    steps = check_answers({"g": "Female"}, ask, load_resume(FX / "resume.md"))
    assert steps[0].action == "leave"


# ---- Workday, page by page -----------------------------------------------------------------------

def test_workday_pauses_for_sign_in_and_walks_to_review(setup):
    session = FakeSession([(200, {"oa-0": "Yes", "oa-2": "No"})])
    # sign-in; "Have you previously worked for Acme?" (only she knows); the consent box; Submit is hers
    page = FakePage(workday(), pause_answers=["Continue", "Continue", "Continue", "I submitted it"])
    res = run(page, setup, session, job=job(source="workday", company="Acme"))
    assert "Sign in" in page.pauses[0]
    assert not any(a[0] == "fill" and "Password" in a[1] for a in page.actions)
    clicks = [a[1] for a in page.actions if a[0] == "click"]
    assert clicks == ["Save and Continue"] * 4
    acts = {a[1]: a[2] for a in page.actions if a[0] in ("fill", "choose", "upload")}
    assert acts["How Did You Hear About Us? *"] == "Company careers page"
    assert acts["Given Name(s) *"] == "Alex" and acts["Family Name *"] == "Example"
    assert "Country *" not in acts  # already filled on the page
    assert acts["Upload a resume or CV"].endswith("resume.pdf")
    assert acts["Will you now or in the future require sponsorship for employment visa status? *"] == "No"
    assert acts["Are you legally authorized to work in the country where this job is located? *"] == "Yes"
    assert "Have you previously worked for Acme? *" not in acts  # only she knows: never the model's guess
    assert any("required questions" in p for p in page.pauses)
    assert acts["Why do you want to work at Acme?"].startswith("I want to work on Acme")
    assert "Gender" not in acts and "Ethnicity" not in acts
    assert any("required questions on this page are yours" in p for p in page.pauses)  # the consent box
    assert res.outcome == "submitted" and res.model_calls == 0  # every question was known or hers; her "I submitted it" is the confirmation


def test_stops_when_the_form_does_not_move(setup):
    pages = workday()[1:2]  # one page with a Next button that never moves on
    page = FakePage(pages, pause_answers=["Continue", "OK"])
    res = run(page, setup)
    assert res.outcome == "stalled"


# ---- thrifty: saved answers, daily limits, fallback -------------------------------------------------

def test_saved_answers_mean_fewer_questions_next_time(setup):
    cfg, db, *_ = setup
    first = FakeSession([(200, {"oa-8": "Shipped to production users",
                                "oa-9": "I built a RAG assistant over internal documents with embeddings and reranking.",
                                "oa-10": "MS Computer Science"})])
    run(FakePage([greenhouse()]), setup, first)
    assert len(first.calls) == 1 and db.calls_today("gemini") == 1
    # Another company's form with the same questions: the short answers come back without the model.
    second = FakeSession([(200, {"oa-9": "I built a RAG assistant over internal documents with embeddings."})])
    res = run(FakePage([greenhouse()]), setup, second, job=job(company="Globex", source_id="2"))
    form = second.calls[0]["body"]["messages"][1]["content"].split("FORM (data):")[1]
    assert "retrieval system" in form and "LLM applications" not in form and "highest degree" not in form
    filled = {s["label"]: s["source"] for s in res.pages[0]["filled"]}
    assert filled["Which of these best describes your experience with LLM applications? *"] == "saved"
    assert filled["What is your highest degree?"] == "saved"
    # A page whose questions are all answered by settings or saved answers needs no call at all.
    page = greenhouse()
    page["fields"] = [f for f in page["fields"] if f["ref"] != "oa-9"]
    third = FakeSession([])
    res = run(FakePage([page]), setup, third, job=job(company="Initech", source_id="3"))
    assert third.calls == [] and res.model_calls == 0


def test_company_specific_answers_are_not_saved(setup):
    cfg, db, *_ = setup
    session = FakeSession([(200, {"oa-2": "No", "oa-5": "I like RAG."})])
    vals = dict(VALUES)
    vals.pop("why_company")
    model = AgentModel(cfg, db, session=session)
    run_agent(FakePage(workday(), pause_answers=["Continue", "Continue", "Not yet"]), job(source="workday"),
              values=vals, facts={}, resume=setup[2], resume_upload=setup[3], model=model, db=db, track="Main",
              log=lambda *a: None)
    saved_labels = {k[0] for k in db.saved_answers("Main")}
    assert not any("why do you want" in k or "acme" in k for k in saved_labels)


def test_daily_limit_and_fallback(setup, monkeypatch):
    cfg, db, *_ = setup
    monkeypatch.setenv("OPENAI_API_KEY", "k2")
    cfg.data["agent"]["providers"] = ["gemini", "openai"]
    cfg.data["agent"]["daily_limit"] = {"gemini": 1}
    db.count_call("gemini")  # gemini already used its one call today
    session = FakeSession([(200, {"x": "Yes"})])
    model = AgentModel(cfg, db, session=session)
    data, provider = model.ask("s", "u", cache_key="k")
    assert provider == "openai" and "openai.com" in session.calls[0]["url"]
    assert db.calls_by_provider() == {"gemini": 1, "openai": 1}


def test_quota_error_falls_back_then_runs_out(setup, monkeypatch):
    cfg, db, *_ = setup
    cfg.data["agent"]["providers"] = ["gemini", "ollama"]
    session = FakeSession([(429, None), (200, {"x": "No"})])
    model = AgentModel(cfg, db, session=session)
    data, provider = model.ask("s", "u1", cache_key="k")
    assert provider == "ollama" and "localhost:11434" in session.calls[1]["url"]
    session.replies = [(429, None)]
    with pytest.raises(agent.OutOfModel):
        model.ask("s", "u2", cache_key="k")


def test_without_a_model_known_fields_still_fill(setup, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY")
    cfg, db, resume, pdf = setup
    model = AgentModel(cfg, db)
    assert not model.available and "GEMINI_API_KEY" in model.problems[0]
    page = FakePage([greenhouse()])
    res = run_agent(page, job(), values=VALUES, facts={}, resume=resume, resume_upload=pdf, model=model, db=db,
                    track="Main", log=lambda *a: None)
    filled = [s["label"] for s in res.pages[0]["filled"]]
    assert "First Name *" in filled and res.model_calls == 0
    assert any(s["reason"] == "no model set up" for s in res.pages[0]["left"])


def test_cached_reply_is_not_counted(setup):
    cfg, db, *_ = setup
    session = FakeSession([(200, {"x": "Yes"})])
    model = AgentModel(cfg, db, session=session)
    model.ask("s", "same", cache_key="k")
    model.ask("s", "same", cache_key="k")
    assert len(session.calls) == 1 and db.calls_today("gemini") == 1


# ---- config, dashboard -------------------------------------------------------------------------

def test_agent_config_validation(tmp_path):
    with pytest.raises(ConfigError):
        Config({"agent": {"providers": ["bard"]}}, tmp_path / "c.yaml")
    assert Config({}, tmp_path / "c.yaml").agent["providers"] == ["gemini"]


def test_dashboard_apply_button_and_counter(setup):
    cfg, db, *_ = setup
    from openapply.models import Score
    j = job()
    db.upsert_jobs([j])
    db.save_score(j.uid, Score(total=80, passed_filters=True), "h")
    db.count_call("gemini")
    html = render_html(gather(db, cfg), served=True, token="tok", notice="started")
    assert "action='/apply'" in html and "value='tok'" in html and f"value='{j.dedupe_key[:7]}'" in html
    assert "Model calls today: gemini 1/20" in html
    assert "opening that job in its browser window" in html
    static = render_html(gather(db, cfg))
    assert "action='/apply'" not in static and "--agent" in static


def test_start_agent_hands_jobs_to_the_open_browser(setup, tmp_path):
    cfg, db, *_ = setup
    import yaml
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"data_dir": str(tmp_path / "data")}))
    j = job()
    real = DB(Config(yaml.safe_load(path.read_text()), path).db_path)
    real.upsert_jobs([j])
    real.close()
    started = []

    class Proc:
        def poll(self):
            return None

    def popen(cmd, **kw):
        started.append(cmd)
        return Proc()

    agent_state = __import__("openapply.dashboard", fromlist=["_AGENT"])._AGENT
    agent_state["proc"] = None
    assert start_agent(path, "zz<script>", popen=popen) == "nojob"
    assert start_agent(path, j.dedupe_key[:7], popen=popen) == "started"
    assert started[0][-3:] == ["apply", j.uid, "--agent"]
    # the agent's browser is still open from that run: the next job goes to a new tab there
    (tmp_path / "data" / "agent-status.json").write_text(json.dumps({"state": "ready", "open": True,
                                                                      "pid": os.getpid()}))
    assert start_agent(path, j.dedupe_key[:7], popen=popen) == "queued"
    assert len(started) == 2
    agent_state["proc"] = None


# ---- getting to the form ---------------------------------------------------------------------------

def test_form_url_goes_to_the_form_itself():
    from openapply.agent import form_url
    gh = job(source="greenhouse", source_id="123", company="Stripe", url="https://stripe.com/jobs/search?gh_jid=123")
    assert form_url(gh, ["anthropic", "stripe"]) == "https://boards.greenhouse.io/embed/job_app?for=stripe&token=123"
    gh2 = job(source="greenhouse", source_id="9", company="Anthropic",
              url="https://job-boards.greenhouse.io/anthropic/jobs/9")
    assert "for=anthropic&token=9" in form_url(gh2, [])
    scale = job(source="greenhouse", source_id="5", company="Scale AI", url="https://scale.com/careers/5")
    assert "for=scaleai" in form_url(scale, [{"token": "scaleai", "name": "Scale AI"}])
    unknown = job(source="greenhouse", source_id="7", company="Zeta", url="https://zeta.com/careers/7")
    assert form_url(unknown, ["stripe"]) == "https://zeta.com/careers/7"
    ashby = job(source="ashby", url="https://jobs.ashbyhq.com/openai/abc-123")
    assert form_url(ashby) == "https://jobs.ashbyhq.com/openai/abc-123/application"
    lever = job(source="lever", url="https://jobs.lever.co/spotify/xyz")
    assert form_url(lever) == "https://jobs.lever.co/spotify/xyz/apply"
    wd = job(source="workday", url="https://intel.wd1.myworkdayjobs.com/en-US/External/job/X",
             apply_url="https://intel.wd1.myworkdayjobs.com/en-US/External/job/X/apply")
    assert form_url(wd).endswith("/apply")


def test_no_form_on_the_page_is_not_treated_as_done(setup):
    start = {"url": "https://intel.wd1.myworkdayjobs.com/x/apply", "fields": [],
             "buttons": ["Apply Manually", "Autofill with Resume"], "text": "Start Your Application"}
    page = FakePage([start], pause_answers=["Continue", "Stop"])
    res = run(page, setup)
    assert res.outcome == "no_form" and res.pages == []
    assert "can't see an application form" in page.pauses[0]
    assert not any("press Submit yourself" in p for p in page.pauses)


def test_form_that_shows_after_she_presses_continue_gets_filled(setup):
    start = {"url": "u", "fields": [], "buttons": ["Apply Manually"], "text": "Start Your Application"}

    class Later(FakePage):
        def pause(self, message, choices, interrupt=None):
            if "can't see an application form" in message:
                self.pauses.append(message)
                self.i = 1  # she pressed Apply Manually and signed in; the form is showing
                return "Continue"
            return super().pause(message, choices, interrupt)

    page = Later([start, greenhouse()], pause_answers=["Not yet"])
    res = run(page, setup, FakeSession([(200, {})]))
    assert res.outcome == "ready" and any(a[1] == "First Name *" for a in page.actions)


def test_dashboard_says_what_the_last_apply_did(setup):
    cfg, db, *_ = setup
    from openapply.cli import write_agent_status
    write_agent_status(cfg, state="no_form", company="Intel", title="Tools Engineer")
    html = render_html(gather(db, cfg), served=True, token="tok")
    assert "Last Apply: Tools Engineer at Intel. No application form showed" in html
    write_agent_status(cfg, state="error", company="Intel", title="Tools Engineer",
                       message="The agent's browser isn't installed. In Terminal: playwright install chromium")
    assert "playwright install chromium" in render_html(gather(db, cfg), served=True, token="tok")


def test_human_checks_are_never_scanned_and_the_banner_gets_out_of_the_way():
    from openapply.agent import BANNER_JS, CAPTCHA_FRAME, BrowserPage

    class Frame:
        def __init__(self, url):
            self.url = url
            self.evaluated = False

        def evaluate(self, js, arg=None):
            self.evaluated = True
            return {"fields": [{"ref": arg + "0", "type": "text", "label": "Email"}], "buttons": [], "text": ""}

    class Page:
        url = "https://boards.greenhouse.io/embed/job_app?for=x&token=1"

        def __init__(self):
            self.frames = [Frame(self.url), Frame("https://www.google.com/recaptcha/api2/bframe?k=1")]
            self.main_frame = self.frames[0]

    page = Page()
    snap = BrowserPage(page).scan()
    assert len(snap["fields"]) == 1 and not page.frames[1].evaluated
    assert CAPTCHA_FRAME.search("https://challenges.cloudflare.com/turnstile/v0/x")
    assert "top:12px" in BANNER_JS and "Hide" in BANNER_JS and "bottom:" not in BANNER_JS


# ---- one agent browser, many jobs; search-as-you-type boxes --------------------------------------------

def test_location_suggestion_is_picked_by_city():
    from openapply.agent import pick_suggestion, suggestion_query
    opts = ["Bengaluru Rural, Karnataka, India", "Bengaluru, Karnataka, India", "Bangalore Road, Texas, USA"]
    assert suggestion_query("Bengaluru, India") == "Bengaluru"
    assert pick_suggestion(opts, "Bangalore, India") == 1
    assert pick_suggestion(opts, "Bengaluru, Karnataka, India") == 1
    assert pick_suggestion(["Hyderabad, Telangana, India"], "Bengaluru, India") is None
    assert pick_suggestion([], "Bengaluru") is None


def test_optional_preferred_name_is_left_blank_quietly():
    from openapply.agent import plan_known
    fields = [{"ref": "a", "label": "Preferred Name (if applicable)", "type": "text"},
              {"ref": "b", "label": "Preferred name", "type": "text", "required": True}]
    steps, ask = plan_known(fields, {}, {}, None)
    assert [f["ref"] for f in ask] == ["b"] and steps == []


def test_a_new_apply_lets_go_of_the_ready_note(setup):
    page = FakePage([greenhouse()])
    res = run_agent(page, job(), values=VALUES, facts={}, resume=setup[2], resume_upload=None, model=None,
                    db=setup[1], track="default", log=lambda *a: None, wants_next=lambda: True)
    assert res.outcome == "ready" and "press Submit yourself" in page.pauses[-1]


def test_stale_browser_lock_is_cleared_and_a_live_one_is_not(tmp_path):
    from openapply.agent import browser_lock, take_next
    d = tmp_path / "browser"
    d.mkdir()
    assert browser_lock(d) == "free"
    os.symlink("mac-999999", d / "SingletonLock")
    assert browser_lock(d) == "cleared" and not (d / "SingletonLock").is_symlink()
    os.symlink(f"mac-{os.getpid()}", d / "SingletonLock")
    assert browser_lock(d) == "held"
    nxt = tmp_path / "agent-next.json"
    nxt.write_text(json.dumps({"uid": "<script>"}))
    assert take_next(nxt) is None and not nxt.exists()
    nxt.write_text(json.dumps({"uid": "abc123"}))
    assert take_next(nxt) == "abc123"


def test_apply_hands_its_job_to_the_open_agent_browser(setup, capsys):
    from openapply.cli import cmd_apply_agent, write_agent_status
    cfg, db, *_ = setup
    j = job()
    db.upsert_jobs([j])
    write_agent_status(cfg, state="ready", open=True, pid=os.getppid(), company="X", title="Y")
    cmd_apply_agent(cfg, db, j.uid)  # would start a browser if it didn't hand over
    from openapply.agent import take_next
    assert take_next(cfg.data_dir / "agent-next.json") == j.uid  # a real id, with its colons
    assert "new tab" in capsys.readouterr().out


def test_last_apply_line_says_when_the_agent_died():
    from openapply.report import agent_line
    line = agent_line({"state": "running", "pid": 999999, "title": "ML Engineer", "company": "Acme"})
    assert "stopped without finishing" in line and "agent.log" in line
    line = agent_line({"state": "ready", "pid": os.getpid(), "open": True, "title": "T", "company": "C",
                       "filled": 3, "left": 1})
    assert line.endswith("Its browser is still open.")


class TargetClosedError(Exception):
    pass


def test_closed_tab_stops_quietly(setup):
    class Closing(FakePage):
        def pause(self, message, choices, interrupt=None):
            raise TargetClosedError("Page.wait_for_timeout: Target page, context or browser has been closed")
    page = Closing([greenhouse()])
    res = run(page, setup, FakeSession([(200, {})]))
    assert res.outcome == "closed" and res.pages  # what it filled is kept


def test_closed_tab_follows_the_tab_the_site_opened(setup):
    calls = []

    class Closing(FakePage):
        def pause(self, message, choices, interrupt=None):
            if not calls:
                calls.append(1)
                raise TargetClosedError("Target page, context or browser has been closed")
            return "I submitted it"

        def follow(self):
            return True
    res = run(Closing([greenhouse()]), setup, FakeSession([(200, {}), (200, {})]))
    assert res.outcome == "submitted"


def test_workday_start_page_with_only_a_search_box_goes_to_sign_in(setup):
    start = {"url": "https://nvidia.wd5.myworkdayjobs.com/x/apply", "text": "Start Your Application",
             "fields": [{"ref": "oa-0", "type": "text", "label": "Search for jobs", "required": False,
                         "value": "", "options": []}],
             "buttons": ["Sign In", "Search for Jobs"]}
    seen = []
    page = FakePage([start, start], pause_answers=["Stop"])
    res = run(page, setup, signer=lambda p: (seen.append(1), ("her", ""))[1])
    assert seen and res.outcome == "stopped" and not res.pages


def test_mark_finds_a_job_by_words(setup, capsys):
    from openapply.cli import _resolve
    _, db, _, _ = setup
    a = job(company="notion", title="Data Scientist, Growth Marketing", source_id="n1")
    b = job(company="notion", title="Software Engineer", source_id="n2")
    db.upsert_jobs([a, b])
    assert _resolve(db, "notion data scientist") == a.uid
    with pytest.raises(SystemExit):
        _resolve(db, "notion")
    assert a.dedupe_key[:7] in capsys.readouterr().out


def test_more_questions_answer_from_the_profile():
    from openapply.apply import map_label, values_for
    assert map_label("Country*") == "country"
    assert map_label("Company name*") == "current_company"
    assert map_label("Title*") == "current_title"
    assert map_label("When can you start a new role?") == "notice_period"
    assert map_label("Are you at least 18 years of age?*") is None  # a statement about you: yours
    assert map_label("AI Policy for Application*") is None
    vals = values_for({"location": "Bengaluru, Karnataka, India", "current_company": "Acme"}, {})
    assert vals["country"] == "India" and vals["current_company"] == "Acme"


def test_city_list_that_only_knows_the_old_name():
    from openapply.agent import BrowserPage

    class Loc:
        def __init__(self, pg): self.pg = pg
        @property
        def first(self): return self
        def evaluate(self, js): return True
        def fill(self, v): self.pg.typed = v
        def press_sequentially(self, v, delay=0): self.pg.typed = v

    class Pg:
        typed = ""
        def on(self, *a): pass
        def set_default_timeout(self, ms): self.timeout = ms
        def set_default_navigation_timeout(self, ms): pass

    pg = Pg()
    bp = BrowserPage(pg)
    assert pg.timeout == BrowserPage.ACTION_MS
    bp._loc = lambda ref: Loc(pg)
    tried = []

    def pick(ref, value, **kw):
        tried.append(pg.typed)
        return pg.typed == "Bangalore"  # the list matches only the old name
    bp._pick_from_list = pick
    assert bp.fill("f0-1", "Bengaluru, Karnataka, India", label="Location (City)") is True
    assert tried == ["Bengaluru", "Bangalore"]


def test_lever_style_labels_and_marks():
    from openapply.apply import map_label
    assert map_label("Full name ✱") == "name"
    assert map_label("Start date month*") == "start_date_month"  # a work-history date, not when you can start
    assert map_label("Earliest start date") == "notice_period"


def test_box_found_again_after_the_page_redraws():
    from openapply.agent import BrowserPage

    class Loc:
        def __init__(self, n): self.n = n
        def count(self): return self.n

    class Frame:
        def locator(self, sel): return Loc(0 if "data-openapply" in sel else 1)

    class Pg:
        main_frame = Frame()
        def on(self, *a): pass

    bp = BrowserPage(Pg())
    bp.css["f0-3"] = "#first_name"
    assert bp._loc("f0-3").count() == 1


def test_workday_picks_sign_in_with_email_only():
    from openapply.agent import EMAIL_SIGN_IN
    assert EMAIL_SIGN_IN.match("Sign in with email")
    for other in ("Sign in with Google", "Sign in with LinkedIn", "Sign in with Apple", "Sign In"):
        assert not EMAIL_SIGN_IN.match(other)


# ---- filling more of each form (Dec 2026 Fill all run) -------------------------------------------

def _plan(fields, values=VALUES, saved=None, upload=None):
    from openapply.agent import plan_known
    return plan_known(fields, values, saved or {}, upload)


def test_greenhouse_attach_boxes_are_told_apart_by_their_ids(tmp_path):
    pdf = tmp_path / "resume.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    steps, _ = _plan([{"ref": "f0-6", "type": "file", "label": "Attach", "key": "resume"},
                      {"ref": "f0-7", "type": "file", "label": "Attach", "key": "cover_letter"}], upload=pdf)
    by = {s.ref: s for s in steps}
    assert by["f0-6"].action == "upload" and by["f0-6"].value == str(pdf)
    assert by["f0-7"].action == "leave"


def test_options_match_by_their_words_and_by_degree_level():
    heard = ["Career Page", "LinkedIn", "Indeed", "Job Board", "Coinbase Event", "Referral"]
    assert match_option("Company careers page", heard) == "Career Page"
    assert match_option("Something else", heard) is None
    degrees = ["Associate's Degree", "Bachelor's Degree", "Doctor of Philosophy (Ph.D.)",
               "Master of Business Administration (M.B.A.)", "Master's Degree", "Other"]
    assert match_option("Master of Science", degrees) == "Master's Degree"
    assert match_option("M.Tech in Computer Science", degrees) == "Master's Degree"
    assert match_option("MBA", degrees) == "Master of Business Administration (M.B.A.)"
    assert match_option("B.E. in CSE", degrees) == "Bachelor's Degree"
    assert match_option("Master of Science", ["Master of Arts", "Master of Science (M.S.)", "MBA"]) == \
        "Master of Science (M.S.)"


def test_work_authorization_that_isnt_plain_yes_or_no_is_never_guessed():
    q = {"ref": "q", "type": "combobox", "label": "Are you legally authorized to work in the United States?*",
         "required": True, "options": ["Yes", "No"]}
    h1b = {**VALUES, "work_authorization": "I hold an H-1B visa and would need my new employer to file a petition."}
    steps, ask = _plan([q], values=h1b)
    assert not ask and steps[0].action == "leave" and "yours to pick" in steps[0].reason
    steps, ask = _plan([q], values={**VALUES, "work_authorization": "I'm an Indian citizen, so I'm authorized."})
    assert steps[0].action == "choose" and steps[0].value == "Yes"


def test_labels_that_used_to_get_the_wrong_answer():
    from openapply.apply import map_label
    addr = 'What is the address from which you plan on working? If you would need to relocate, please type "relocating".'
    assert map_label(addr) != "willing_to_relocate"
    assert map_label("Are you open to relocation for this role? *") == "willing_to_relocate"
    assert map_label("Country/Region*") == "country"
    assert leave_reason({"type": "combobox", "label": "I consider myself a member of the LGBTQ+ community. (optional)"})


def test_a_city_box_gets_the_city_alone():
    steps, _ = _plan([{"ref": "c", "type": "text", "label": "City"},
                      {"ref": "l", "type": "text", "label": "Current location"}])
    by = {s.ref: s.value for s in steps}
    assert by == {"c": "Bengaluru", "l": "Bengaluru, India"}


def test_custom_answers_match_questions_by_their_words():
    school = "Rutgers, the State University of New Jersey - New Brunswick"
    vals = {**VALUES, "School": school, "Have you ever interviewed at Anthropic before?": "No"}
    steps, ask = _plan([{"ref": "s", "type": "combobox", "label": "School*", "required": True},
                        {"ref": "i", "type": "combobox", "label": "Have you ever interviewed at Anthropic before?*",
                         "options": ["Yes", "No"]},
                        {"ref": "g", "type": "combobox", "label": "Gender", "options": ["Male", "Female"]}],
                       values={**vals, "gender": "x"})
    by = {s.ref: s for s in steps}
    assert by["s"].action == "choose" and by["s"].value == school
    assert by["i"].action == "choose" and by["i"].value == "No"
    assert by["g"].action == "leave" and not ask  # never yours-only questions, whatever custom_answers say


def test_dropdown_suggestions_are_picked_only_when_one_fits():
    from openapply.agent import pick_suggestion
    campuses = ["Rutgers, the State University of New Jersey - Camden",
                "Rutgers, the State University of New Jersey - Newark",
                "Rutgers, the State University of New Jersey - New Brunswick"]
    assert pick_suggestion(campuses, "Rutgers University", unique=True) is None
    assert pick_suggestion(campuses, "Rutgers University New Brunswick", unique=True) == 2
    assert pick_suggestion(["Bengaluru, Karnataka, India", "Bengaluru Rural, India"], "Bengaluru, India") == 0


def test_closed_dropdowns_are_opened_to_read_their_choices_except_yours():
    from openapply.agent import read_choices

    class Pg:
        def __init__(self):
            self.opened = []

        def read_options(self, ref):
            self.opened.append(ref)
            return ["Yes", "No"]

    fields = [{"ref": "a", "type": "combobox",
               "label": "Are you legally authorized to work in the country where this position is located?*"},
              {"ref": "b", "type": "combobox", "label": "Gender"},
              {"ref": "c", "type": "combobox", "label": "Location (City)*"},
              {"ref": "d", "type": "combobox", "label": "Degree*", "options": ["Master's Degree"]},
              {"ref": "e", "type": "combobox", "label": "Discipline", "value": "Computer Science"},
              {"ref": "f", "type": "text", "label": "Why us?"}]
    pg = Pg()
    read_choices(pg, fields)
    assert pg.opened == ["a"] and fields[0]["options"] == ["Yes", "No"]
    read_choices(object(), fields)  # a page that can't open dropdowns is left as it is


def test_read_options_opens_a_real_dropdown_and_picks_nothing():
    sync_api = pytest.importorskip("playwright.sync_api")
    from openapply.agent import BrowserPage
    html = """<label for=q>How did you hear about this job?</label>
      <input id=q role=combobox aria-expanded=false onclick="document.getElementById('lb').hidden=false">
      <div id=lb role=listbox hidden><div role=option>Career Page</div><div role=option>LinkedIn</div></div>
      <script>document.addEventListener('keydown', e => { if (e.key === 'Escape') lb.hidden = true; });</script>"""
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:
            pytest.skip(f"no browser: {e}")
        try:
            pg = browser.new_page()
            pg.set_content(html)
            bp = BrowserPage(pg)
            f = bp.scan()["fields"][0]
            assert bp.read_options(f["ref"]) == ["Career Page", "LinkedIn"]
            assert pg.locator("#lb").is_hidden() and pg.locator("#q").input_value() == ""
        finally:
            browser.close()


def test_only_you_know_questions_never_reach_the_model():
    qs = ["Have you previously been employed by Coinbase in any capacity?*",
          "Have you ever interviewed at Anthropic before?*",
          "Are you a close relative of a government official (i.e., child/step-child, spouse...)*",
          "To your knowledge, were you referred to this position by a senior leader or decision maker?*",
          "Are you open to working in-person in one of our offices 25% of the time?*"]
    fields = [{"ref": f"q{i}", "type": "combobox", "label": q, "required": True, "options": ["Yes", "No"]}
              for i, q in enumerate(qs)]
    steps, ask = _plan(fields)
    assert not ask and all(s.action == "leave" and "only you know" in s.reason for s in steps)
    # the model is overruled too, should one slip through
    got = check_answers({f["ref"]: "No" for f in fields}, fields, load_resume(FX / "resume.md"))
    assert all(s.action == "leave" for s in got)
    # your own answer fills it
    steps, _ = _plan(fields[:1], values={**VALUES, qs[0]: "No"})
    assert steps[0].action == "choose" and steps[0].value == "No"
    # ordinary questions still go to the model
    _, ask = _plan([{"ref": "w", "type": "textarea", "label": "Describe a project you worked on"},
                    {"ref": "a", "type": "combobox", "label": "Are you currently located in the US?*",
                     "options": ["Yes", "No"]}])
    assert [f["ref"] for f in ask] == ["w", "a"]


def test_acknowledgments_are_yours():
    assert leave_reason({"type": "combobox", "label": "I understand that Coinbase may use AI tools to assist "
                                                       "in the application and interview process.*"})


def test_job_dates_come_from_the_resume_and_never_the_model():
    from openapply.agent import resume_dates
    text = ("## Education\n### Master of Science | January 2024 – January 2026\n\n## Work Experience\n"
            "### AI Engineer | December 2026 – Present\nMeetstream.ai\n### Data Scientist | March 2026 – November 2026\n")
    dates = resume_dates(text)
    assert dates == {"start_date_month": "December", "start_date_year": "2026",  # not the degree's dates
                     "current_title": "AI Engineer", "current_company": "Meetstream.ai", "current_job": "yes"}
    months = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
              "November", "December"]
    fields = [{"ref": "sm", "type": "combobox", "label": "Start date month*", "options": months},
              {"ref": "sy", "type": "text", "label": "Start date year*"},
              {"ref": "em", "type": "combobox", "label": "End date month*", "required": True, "options": months},
              {"ref": "ey", "type": "text", "label": "End date year*", "required": True}]
    steps, ask = _plan(fields, values={**VALUES, **dates})
    by = {s.ref: s for s in steps}
    assert not ask
    assert (by["sm"].value, by["sy"].value) == ("December", "2026")
    assert by["em"].action == by["ey"].action == "leave" and "Current role" in by["em"].reason
    assert resume_dates("## Experience\n### Analyst | March 2025 – May 2026") == {
        "start_date_month": "March", "start_date_year": "2025", "end_date_month": "May", "end_date_year": "2026",
        "current_title": "Analyst"}  # no employer line under it: none made up
    assert resume_dates("### Master of Science | January 2024 – January 2026") == {}  # no jobs section: nothing
    got = check_answers({"em": "January"}, fields[2:3], load_resume(FX / "resume.md"))
    assert got[0].action == "leave"


def test_numbers_from_your_facts_pass_with_or_without_commas():
    f = [{"ref": "x", "type": "textarea", "label": "Additional Information"}]
    got = check_answers({"x": "My expected base is $135,000 base a year."}, f, load_resume(FX / "resume.md"),
                        allowed_text='{"salary": "$135,000 base a year"}')
    assert got[0].action == "type"


def test_a_list_already_open_before_typing_isnt_taken_for_suggestions():
    """Workday's City is a plain box; another dropdown's list on the page made it look refused."""
    from openapply.agent import BrowserPage

    class Opts:
        def __init__(self, texts): self.texts = texts
        def all_inner_texts(self): return self.texts

    class Pg:
        def on(self, *a): pass
        def set_default_timeout(self, ms): pass
        def set_default_navigation_timeout(self, ms): pass
        def wait_for_timeout(self, ms): pass

    bp = BrowserPage(Pg())
    bp._visible_options = lambda ref: Opts(["+1 United States", "+91 India"])
    assert bp._pick_from_list("c", "Bengaluru", before=["+1 United States", "+91 India"]) is None


def test_phone_code_extension_and_device_type_never_get_the_phone_number():
    from openapply.apply import map_label, values_for
    assert map_label("Phone Number*") == map_label("Mobile phone") == "phone"
    assert map_label("Country/Region Phone Code*") == "phone_country_code"
    assert map_label("Phone Extension") is None and map_label("Phone Device Type*") is None
    vals = values_for({"phone": "+91 70224 66911", "location": "Bengaluru, India"}, {})
    steps, ask = _plan([{"ref": "n", "type": "tel", "label": "Phone Number*"},
                        {"ref": "x", "type": "text", "label": "Phone Extension"},
                        {"ref": "c", "type": "combobox", "label": "Country/Region Phone Code*",
                         "options": ["India (+91)", "Indonesia (+62)"]},
                        {"ref": "t", "type": "text", "label": "Country/Region Phone Code*"}], values=vals)
    by = {s.ref: s for s in steps}
    assert by["n"].value == "7022466911"  # the code has its own box on this form
    assert "x" not in by and "x" not in [f["ref"] for f in ask]  # an optional extension stays empty
    assert by["c"].action == "choose" and by["c"].value == "India (+91)"
    assert by["t"].action == "leave"


def test_custom_answer_can_name_a_long_question_by_how_it_starts():
    q = {"ref": "g", "type": "combobox", "label": "Are you a close relative of a government official (i.e., child, "
                                                  "step-child, spouse, partner, parent...)*",
         "options": ["Yes, I am a relative of a government official.", "No, I am not a relative of a government official."]}
    steps, _ = _plan([q], values={**VALUES, "Are you a close relative of a government official": "No"})
    assert steps[0].action == "choose" and steps[0].value.startswith("No, I am not")
    steps, _ = _plan([q], values={**VALUES, "Are you": "No"})  # too short to stand for a question
    assert steps[0].action == "leave"


def test_a_fill_reads_work_authorization_from_todays_config_not_the_kit():
    from openapply.agent import todays_answers
    from openapply.apply import values_for
    cfg = Config({
        "profile": {"name": "Alex Example", "email": "alex@example.com", "location": "Bengaluru, India",
                    "facts": {"work_authorization": {"India": "Yes, I'm an Indian citizen.",
                                                     "United States": "Yes. I hold an H-1B visa."},
                              "needs_sponsorship": {"India": "No", "United States": "Yes, an H-1B petition"},
                              "custom_answers": {"School": "Rutgers - New Brunswick"}}},
        "search": {"locations": [{"country": "India", "cities": ["Bengaluru"]},
                                 {"country": "United States", "cities": ["San Francisco"]}]}}, None)
    kit = {"work_authorization": "I hold an H-1B visa.", "needs_sponsorship": "Yes, an H-1B petition",
           "why_company": "Drafted for this job."}  # what the kit saved the day it was made
    us = Job(source="greenhouse", source_id="1", company="Acme", title="Engineer", url="u",
             locations=["San Francisco, CA, United States"])
    got = todays_answers(kit, us, cfg)
    assert got["work_authorization"] == "Yes. I hold an H-1B visa."
    assert got["needs_sponsorship"] == "Yes, an H-1B petition"
    assert got["why_company"] == "Drafted for this job." and got["School"] == "Rutgers - New Brunswick"
    india = Job(source="greenhouse", source_id="2", company="Acme", title="Engineer", url="u",
                locations=["Bengaluru, India"])
    assert todays_answers(kit, india, cfg)["needs_sponsorship"] == "No"
    # a country your config doesn't cover: the kit's old answer isn't used either
    nowhere = Job(source="greenhouse", source_id="3", company="Acme", title="Engineer", url="u",
                  locations=["Tokyo, Japan"])
    vals = values_for({}, todays_answers(kit, nowhere, cfg))
    assert "work_authorization" not in vals and "needs_sponsorship" not in vals
    # and the dropdown now gets its answer
    steps, _ = _plan([{"ref": "w", "type": "combobox", "label": "Are you legally authorized to work in the US?*",
                       "options": ["Yes", "No"]}], values=values_for({}, got))
    assert steps[0].action == "choose" and steps[0].value == "Yes"


# ---- Workday's page 1 (Intel, Dec 2026) -----------------------------------------------------------

def test_phone_number_goes_without_its_code_when_the_code_has_its_own_box():
    from openapply.agent import national_number
    assert national_number("+91 70224 66911") == "7022466911"
    assert national_number("+1 415-555-0100") == "4155550100"
    assert national_number("+917022466911") == "+917022466911"  # no telling where the code ends
    vals = {**VALUES, "phone": "+91 70224 66911"}
    steps, _ = _plan([{"ref": "c", "type": "combobox", "label": "Country/Region Phone Code*", "value": "India (+91)"},
                      {"ref": "n", "type": "text", "label": "Phone Number*"}], values=vals)
    assert {s.ref: s.value for s in steps} == {"n": "7022466911"}
    steps, _ = _plan([{"ref": "n", "type": "tel", "label": "Phone"}], values=vals)  # one box: the whole number
    assert steps[0].value == "+91 70224 66911"


def test_wait_for_fields_waits_until_the_page_stops_drawing():
    from openapply.agent import wait_for_fields

    class Pg:
        frames = []
        def __init__(self): self.t = 0
        def wait_for_timeout(self, ms): self.t += 1

    counts = iter([2, 4, 7, 7, 7, 7, 7])
    import openapply.agent as a
    real = a.count_fields
    a.count_fields = lambda page: next(counts)
    try:
        pg = Pg()
        assert wait_for_fields(pg, 8) is True
        assert pg.t == 4  # 2 -> 4 -> 7 -> 7 -> 7: three checks in a row the same
    finally:
        a.count_fields = real


def test_workday_boxes_scan_as_they_really_are():
    """Workday's search-and-pick box shows its choice beside an empty box, and a question group carries
    its * on the question; both were misread, so page 1 never moved on."""
    sync_api = pytest.importorskip("playwright.sync_api")
    from openapply.agent import BrowserPage
    html = """
    <div data-automation-id="formField-countryPhoneCode"><label for="phoneNumber--countryPhoneCode">Country/Region Phone Code*</label>
      <div data-automation-id="multiSelectContainer"><div id="d1">1 item selected, India (+91)</div>
        <input id="phoneNumber--countryPhoneCode" data-uxi-widget-type="selectinput" aria-describedby="d1" aria-required="true"></div></div>
    <fieldset aria-required="true"><legend>Are you currently or have you previously been employed by Intel?</legend>
      <label><input type="radio" name="prev" value="true">Yes</label><label><input type="radio" name="prev" value="false">No</label></fieldset>"""
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:
            pytest.skip(f"no browser: {e}")
        try:
            pg = browser.new_page()
            pg.set_content(html)
            fields = {f["label"]: f for f in BrowserPage(pg).scan()["fields"]}
            code = fields["Country/Region Phone Code*"]
            assert code["type"] == "combobox" and code["value"] == "India (+91)"
            prev = fields["Are you currently or have you previously been employed by Intel?"]
            assert prev["type"] == "radio" and prev["required"] is True
        finally:
            browser.close()


def test_workday_experience_page_dates_and_resume_box(tmp_path):
    """Intel's page 2: boxes labelled only "Month" / "Year" (the id says which date) and an upload box
    labelled "Upload a file" under a Resume/CV heading. The model had typed "Present" into the end year."""
    pdf = tmp_path / "resume.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    vals = {**VALUES, "start_date_month": "December", "start_date_year": "2026"}
    fields = [{"ref": "sm", "type": "text", "label": "Month", "key": "workExperience-17--startDate-dateSectionMonth-input"},
              {"ref": "sy", "type": "text", "label": "Year", "key": "workExperience-17--startDate-dateSectionYear-input"},
              {"ref": "em", "type": "text", "label": "Month", "required": True,
               "key": "workExperience-17--endDate-dateSectionMonth-input"},
              {"ref": "ey", "type": "text", "label": "Year", "key": "workExperience-17--endDate-dateSectionYear-input"},
              {"ref": "up", "type": "file", "label": "Upload a file (5MB max)*", "required": True,
               "key": "file-upload-input-ref", "section": "Resume/CV"},
              {"ref": "tr", "type": "file", "label": "Upload a file (5MB max)", "key": "file-upload-input-ref",
               "section": "Transcripts"}]
    steps, ask = _plan(fields, values=vals, upload=pdf)
    by = {s.ref: s for s in steps}
    assert not ask  # none of these go to the model
    assert (by["sm"].value, by["sy"].value) == ("12", "2026")
    assert by["em"].action == by["ey"].action == "leave" and "I currently work here" in by["em"].reason
    assert by["up"].action == "upload" and by["tr"].action == "leave"


def test_scan_reads_the_section_an_upload_box_sits_in():
    sync_api = pytest.importorskip("playwright.sync_api")
    from openapply.agent import BrowserPage
    html = """<div role=group><h3>Resume/CV</h3><label for=u>Upload a file (5MB max)*</label>
              <input type=file id=u data-automation-id=file-upload-input-ref></div>"""
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:
            pytest.skip(f"no browser: {e}")
        try:
            pg = browser.new_page()
            pg.set_content(html)
            f = BrowserPage(pg).scan()["fields"][0]
            assert f["type"] == "file" and f["section"] == "Resume/CV"
        finally:
            browser.close()


def test_workday_job_title_and_company_come_from_the_resume_without_the_model():
    from openapply.agent import resume_dates
    text = "## Work Experience\n\n### AI Engineer | December 2026 – Present\nMeetstream.ai | *Bengaluru, India*\n- Built x\n"
    vals = {**VALUES, **resume_dates(text)}
    steps, ask = _plan([{"ref": "t", "type": "text", "label": "Job Title*", "required": True},
                        {"ref": "c", "type": "text", "label": "Company*", "required": True}], values=vals)
    assert not ask
    assert {s.ref: s.value for s in steps} == {"t": "AI Engineer", "c": "Meetstream.ai"}


def test_current_role_box_is_ticked_only_when_the_resume_says_present():
    """The one box the agent ticks: the job's own "I currently work here" box, when the resume's latest
    job runs to Present. Then the end-date boxes are not left as blanks (they go away once it's ticked).
    Terms and consent boxes stay yours, and a box already ticked is never touched."""
    from openapply.agent import resume_dates
    now = resume_dates("## Work Experience\n### AI Engineer | December 2026 – Present\nMeetstream.ai\n")
    past = resume_dates("## Work Experience\n### Analyst | March 2025 – May 2026\nAcme\n")
    assert now["current_job"] == "yes" and "current_job" not in past
    fields = [{"ref": "cw", "type": "checkbox", "label": "I currently work here", "key": "currentlyWorkHere"},
              {"ref": "em", "type": "text", "label": "Month", "required": True,
               "key": "workExperience-17--endDate-dateSectionMonth-input"},
              {"ref": "ey", "type": "text", "label": "Year", "required": True,
               "key": "workExperience-17--endDate-dateSectionYear-input"},
              {"ref": "tc", "type": "checkbox", "label": "I agree to the terms and conditions", "required": True},
              {"ref": "cr", "type": "checkbox", "label": "Current role"}]
    steps, ask = _plan(fields, values={**VALUES, **now})
    by = {s.ref: s for s in steps}
    assert not ask
    assert by["cw"].action == by["cr"].action == "tick" and by["cw"].source == "resume"
    assert "em" not in by and "ey" not in by  # not blanks: the tick hides them
    assert by["tc"].action == "leave" and "yours to tick" in by["tc"].reason

    steps, _ = _plan(fields, values={**VALUES, **past})  # the job ended: nothing ticked, end dates typed
    by = {s.ref: s for s in steps}
    assert by["cw"].action == "leave" and (by["em"].value, by["ey"].value) == ("5", "2026")

    ticked = [{**fields[0], "value": "on"}, fields[1]]
    steps, _ = _plan(ticked, values={**VALUES, **now})
    assert steps == []  # already ticked: left as it is, and the end date isn't asked for

    steps, _ = _plan(fields[1:3], values={**VALUES, **now})  # no Current role box on the page: still hers
    assert all(s.action == "leave" and "I currently work here" in s.reason for s in steps)


def test_browser_ticks_the_current_role_box():
    sync_api = pytest.importorskip("playwright.sync_api")
    from openapply.agent import BrowserPage
    html = """<label><input type=checkbox id=cw data-automation-id=currentlyWorkHere> I currently work here</label>
              <label><input type=checkbox id=tc> I agree to the terms</label>"""
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:
            pytest.skip(f"no browser: {e}")
        try:
            pg = browser.new_page()
            pg.set_content(html)
            page = BrowserPage(pg)
            box = next(f for f in page.scan()["fields"] if "currently" in f["label"])
            assert box["type"] == "checkbox" and not box.get("value")
            assert page.tick(box["ref"])
            assert pg.is_checked("#cw") and not pg.is_checked("#tc")
            assert next(f for f in page.scan()["fields"] if "currently" in f["label"])["value"] == "on"
        finally:
            browser.close()


def test_a_dropdown_whose_question_wasnt_read_is_never_guessed():
    """Intel's page 4: ten dropdowns came through labelled only "Select One Required", and the model
    picked Yes/No for questions it never saw. A dropdown with no readable question is left for you."""
    fields = [{"ref": "a", "type": "combobox", "label": "Select One Required", "required": True, "options": ["Yes", "No"]},
              {"ref": "b", "type": "combobox", "label": "", "options": ["Yes", "No"]},
              {"ref": "c", "type": "select", "label": "Choose an option...", "options": ["Yes", "No"]},
              {"ref": "d", "type": "combobox", "label": "Select One Required", "value": "No"}]
    steps, ask = _plan(fields, values=VALUES)
    assert not ask
    by = {s.ref: s for s in steps}
    assert {"a", "b", "c"} <= set(by) and all("couldn't read its question" in by[r].reason for r in "abc")
    assert "d" not in by  # already answered: left as it is


def test_scan_reads_a_workday_dropdowns_question_from_its_legend():
    sync_api = pytest.importorskip("playwright.sync_api")
    from openapply.agent import BrowserPage
    html = """<fieldset><legend>1)* As of today's date, are you 18 years of age or older?*</legend>
                <div data-automation-id="formField-x"><button aria-haspopup=listbox aria-label="Select One Required"
                 aria-required=true>Select One</button></div></fieldset>
              <label for=w>Where did you hear about us?</label>
              <button id=w aria-haspopup=listbox aria-labelledby=wl>Select One</button><span id=wl>Source</span>"""
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:
            pytest.skip(f"no browser: {e}")
        try:
            pg = browser.new_page()
            pg.set_content(html)
            fields = BrowserPage(pg).scan()["fields"]
            assert fields[0]["label"].startswith("1)* As of today's date, are you 18") and fields[0]["required"]
            assert fields[1]["label"] == "Where did you hear about us?"  # a real label is kept
        finally:
            browser.close()


def test_government_service_and_citizenship_questions_are_yours():
    """Intel's page 4: the model answered DOD, government-employee and export-control questions."""
    yn = ["Yes", "No"]
    fields = [{"ref": "d", "type": "combobox", "options": yn, "label": "7)* Are you a current employee of the US "
               "Department of Defense (DOD) or were you an employee of the US Department of Defense (DOD) in the past?*"},
              {"ref": "g", "type": "combobox", "options": yn, "label": "8)* Are you a current Federal, State or Local "
               "Government employee; including military (other than the DOD)?*"},
              {"ref": "x", "type": "combobox", "options": yn, "label": "9)* Export Control: Are you a U.S. citizen or "
               "national, lawful permanent resident, or have been approved for refugee or asylee status?*"},
              {"ref": "i", "type": "combobox", "options": yn, "label": "5)* Do you own, control, or have an economic "
               "interest in any intellectual property rights (patents, trademarks, or copyrights)?*"}]
    steps, ask = _plan(fields, values=VALUES)
    assert not ask and all("only you know" in s.reason for s in steps) and len(steps) == 4
