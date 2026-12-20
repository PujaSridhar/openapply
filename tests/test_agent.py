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
    page = FakePage(workday(), pause_answers=["Continue", "Continue", "I submitted it"])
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
    assert acts["Have you previously worked for Acme? *"] == "No"
    assert acts["Why do you want to work at Acme?"].startswith("I want to work on Acme")
    assert "Gender" not in acts and "Ethnicity" not in acts
    assert any("required questions on this page are yours" in p for p in page.pauses)  # the consent box
    assert res.outcome == "submitted" and res.model_calls == 1  # her "I submitted it" is the confirmation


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

    def pick(ref, value):
        tried.append(pg.typed)
        return pg.typed == "Bangalore"  # the list matches only the old name
    bp._pick_from_list = pick
    assert bp.fill("f0-1", "Bengaluru, Karnataka, India", label="Location (City)") is True
    assert tried == ["Bengaluru", "Bangalore"]


def test_lever_style_labels_and_marks():
    from openapply.apply import map_label
    assert map_label("Full name ✱") == "name"
    assert map_label("Start date month*") is None  # a work-history date, not when you can start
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
