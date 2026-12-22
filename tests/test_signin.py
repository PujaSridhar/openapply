"""Saved sign-ins (Keychain) and sign-in codes from the inbox."""
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime
from types import SimpleNamespace

import pytest

from openapply import creds, mailcode
from openapply.agent import SCAN_JS, SignIn, run_agent
from openapply.config import Config, ConfigError

PW = "Hunter2-very-secret"


class FakeKeyring:
    def __init__(self):
        self.d = {}

    def get_password(self, service, key):
        return self.d.get((service, key))

    def set_password(self, service, key, value):
        self.d[(service, key)] = value

    def delete_password(self, service, key):
        if (service, key) not in self.d:
            raise KeyError(key)
        del self.d[(service, key)]


@pytest.fixture
def kr():
    k = FakeKeyring()
    creds.save("default", "alex@example.com", PW, k)
    creds.save("workday", "alex.wd@example.com", "wd-pass", k)
    creds.save("intel.wd1.myworkdayjobs.com", "alex.intel@example.com", "intel-pass", k)
    return k


def test_login_is_picked_by_host_then_site_then_default(kr):
    intel = creds.login_for("https://intel.wd1.myworkdayjobs.com/en-US/External/login", kr=kr)
    assert intel.password == "intel-pass"
    assert creds.login_for("https://nvidia.wd5.myworkdayjobs.com/x", kr=kr).password == "wd-pass"
    url = ("https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/job/US-CA-Santa-Clara/"
           "Machine-Learning-Engineer--AI-Safety_JR2021784-1/apply/applyManually")
    only_default = FakeKeyring()
    creds.save("default", "a@b.com", PW, only_default)
    assert creds.login_for(url, kr=only_default).password == PW
    assert creds.login_for("https://my.greenhouse.io/users/sign_in", kr=kr).password == PW
    assert creds.login_for("https://careers.example.com/login", extra_hosts=["careers.example.com"],
                           kr=kr).password == PW


@pytest.mark.parametrize("url", ["https://evil.com/login", "https://myworkdayjobs.com.evil.com/login",
                                 "https://evilmyworkdayjobs.com/login", "http://bank.example/login",
                                 "https://accounts.google.com/signin", "not a url"])
def test_no_login_outside_application_sites(kr, url):
    assert creds.login_for(url, kr=kr) is None


def test_password_never_shows(kr, capsys):
    login = creds.login_for("https://x.greenhouse.io/", kr=kr)
    assert PW not in repr(login) and PW not in str(login)
    assert creds.redact(f"Timeout typing {PW} into box", login) == "Timeout typing *** into box"
    assert creds.listing(kr)[0] == ("default", "al***@example.com")
    assert all(PW not in e for _, e in creds.listing(kr))


def test_creds_command_saves_only_matching_passwords(capsys):
    from openapply.cli import cmd_creds
    k = FakeKeyring()
    answers = iter([PW, "typo"])
    cmd_creds(SimpleNamespace(action="set", site="default"), kr=k, ask=lambda _: "a@b.com",
              secret=lambda _: next(answers))
    assert creds.listing(k) == [] and "didn't match" in capsys.readouterr().out
    cmd_creds(SimpleNamespace(action="set", site="workday"), kr=k, ask=lambda _: "a@b.com", secret=lambda _: PW)
    cmd_creds(SimpleNamespace(action="show", site="default"), kr=k)
    out = capsys.readouterr().out
    assert "workday: a***@b.com (password saved)" in out and PW not in out
    cmd_creds(SimpleNamespace(action="delete", site="workday"), kr=k)
    assert creds.listing(k) == []
    with pytest.raises(ConfigError):
        creds.check_site("../etc")


def test_scans_never_read_a_password_box():
    assert "type === 'password') ? ''" in SCAN_JS


def test_extra_hosts_are_checked():
    with pytest.raises(ConfigError):
        Config({"agent": {"sign_in": {"extra_hosts": ["https://x.com/login"]}}}, None)
    Config({"agent": {"sign_in": {"extra_hosts": ["careers.example.com"]}}}, None)


# ---- the agent's sign-in step ----------------------------------------------------------------------

class Untouchable:
    """A page the agent must not type into."""
    def __init__(self, url, boom=None):
        self.url = url
        self.boom = boom

    @property
    def main_frame(self):
        if self.boom:
            raise RuntimeError(self.boom)
        raise AssertionError("touched a page it shouldn't")


def cfg_with(**sign):
    return Config({"agent": {"sign_in": sign}, "tracker": {"username": "alex@example.com"}}, None)


def test_sign_in_leaves_other_sites_alone(kr):
    s = SignIn(cfg_with(), log=lambda *a: None, lookup=lambda u, e: creds.login_for(u, e, kr=kr))
    assert s(SimpleNamespace(page=Untouchable("https://phish.example/myworkdayjobs.com/login"))) == ("her", "")
    off = SignIn(cfg_with(use_saved_login=False), lookup=lambda u, e: creds.login_for(u, e, kr=kr))
    assert off(SimpleNamespace(page=Untouchable("https://intel.wd1.myworkdayjobs.com/login"))) == ("her", "")


def test_sign_in_errors_are_logged_without_the_password(kr):
    logs = []
    s = SignIn(cfg_with(), log=logs.append, lookup=lambda u, e: creds.login_for(u, e, kr=kr))
    out = s(SimpleNamespace(page=Untouchable("https://intel.wd1.myworkdayjobs.com/login", boom=f"bad {'intel-pass'}")))
    assert out[0] == "her" and logs and "intel-pass" not in " ".join(logs) and "***" in logs[-1]


def test_agent_keeps_going_after_a_saved_sign_in(tmp_path):
    from openapply.db import DB
    from tests.test_agent import FakePage, VALUES, greenhouse, job
    db = DB(tmp_path / "x.db")
    sign_page = {"url": "https://x.myworkdayjobs.com/login", "text": "Sign In",
                 "fields": [{"ref": "e", "label": "Email", "type": "email"},
                            {"ref": "p", "label": "Password", "type": "password"}], "buttons": ["Sign In"]}
    page = FakePage([sign_page, greenhouse()], pause_answers=["Not yet"])

    def signer(p):
        p.i = 1  # signed in; the form shows
        return "done", ""
    res = run_agent(page, job(), values=VALUES, facts={}, resume=None, resume_upload=None, model=None, db=db,
                    track="default", log=lambda *a: None, signer=signer)
    assert res.pages and not any("Sign in" in m for m in page.pauses)

    page = FakePage([sign_page, greenhouse()], pause_answers=["Stop"])
    res = run_agent(page, job(), values=VALUES, facts={}, resume=None, resume_upload=None, model=None, db=db,
                    track="default", log=lambda *a: None,
                    signer=lambda p: ("her", "Your saved password didn't work on x.myworkdayjobs.com."))
    assert res.outcome == "stopped" and page.pauses[0].startswith("Your saved password didn't work")


# ---- codes and links from the inbox ------------------------------------------------------------------

ASKED = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
PAGE = "https://intel.wd1.myworkdayjobs.com/en-US/External/verify"


def mail(sender, body, *, to="alex@example.com", minutes=1, subject="Your verification code", html=None):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender, to, subject
    m["Date"] = format_datetime(ASKED + timedelta(minutes=minutes))
    m.set_content(body)
    if html:
        m.add_alternative(html, subtype="html")
    return m


def pick(*mails, page=PAGE):
    return mailcode.pick(list(mails), page, "alex@example.com", ASKED)


def test_code_from_the_sites_own_sender():
    f = pick(mail("Intel Careers <intel@myworkday.com>", "Your verification code is 482913.\nThanks"))
    assert f.kind == "code" and f.value == "482913" and f.domain == "myworkday.com"
    assert "482913" not in repr(f)
    assert pick(mail("Intel <talent@intel.com>", "Code:\n\n739104\n")).value == "739104"


@pytest.mark.parametrize("m,why", [
    (mail("Workday <workday@evil.com>", "Your verification code is 482913"), "isn't the job site's"),
    (mail("x <intel@intel.evil.com>", "Your verification code is 482913"), "isn't the job site's"),
    (mail("intel@myworkday.com", "Your verification code is 482913", minutes=-30), "no sign-in email"),
    (mail("intel@myworkday.com", "Your verification code is 482913", minutes=45), "no sign-in email"),
    (mail("intel@myworkday.com", "Your verification code is 482913", to="someone@else.com"), "no sign-in email"),
])
def test_wrong_or_stale_mail_is_not_used(m, why):
    f = pick(m)
    assert f.kind == "none" and why in f.why


def test_two_mails_or_two_codes_go_to_her():
    a = mail("intel@myworkday.com", "Your verification code is 482913")
    b = mail("intel@myworkday.com", "Your verification code is 555123", minutes=2)
    assert "more than one" in pick(a, b).why
    assert "more than one" in pick(mail("intel@myworkday.com", "Code 482913 or code 555123")).why


def test_links_only_to_the_same_site():
    good = "https://intel.wd1.myworkdayjobs.com/en-US/External/activate/abc"
    f = pick(mail("intel@myworkday.com", "Verify your account", subject="Verify your email",
                  html=f'<a href="{good}">Verify</a>'))
    assert f.kind == "link" and f.value == good
    for bad in ("https://nvidia.wd5.myworkdayjobs.com/activate/abc", "https://evil.com/verify?u=intel.wd1",
                "http://intel.wd1.myworkdayjobs.com/activate/abc"):
        f = pick(mail("intel@myworkday.com", "Verify your account", subject="Verify your email",
                      html=f'<a href="{bad}">Verify</a>'))
        assert f.kind == "none"


def test_greenhouse_code_and_waiting():
    page = "https://my.greenhouse.io/users/sign_in"
    m = mail("Greenhouse <no-reply@us.greenhouse-mail.io>", "Your security code: AB12CD34")
    assert mailcode.pick([m], page, "alex@example.com", ASKED).value == "AB12CD34"
    calls = []

    def fetch(_):
        calls.append(1)
        return [] if len(calls) < 3 else [m]
    f = mailcode.wait_for_code({"username": "alex@example.com"}, page, ASKED, fetch=fetch, sleep=lambda s: None)
    assert f.kind == "code" and len(calls) == 3
    f = mailcode.wait_for_code({"username": "alex@example.com"}, page, ASKED, seconds=0,
                               fetch=lambda _: [], sleep=lambda s: None)
    assert f.kind == "none"


WORKDAY_WAYS_IN = """<!doctype html><body>
<div aria-hidden="true"><button data-automation-id="utilityButtonSignIn" onclick="hit('header')">Sign In</button></div>
<div role="dialog" aria-modal="true" id="box">
  <div id="ways">
    <button data-automation-id="AppleSignInButton" type="button" onclick="hit('apple')">Sign in with Apple</button>
    <button data-automation-id="GoogleSignInButton" type="button" onclick="hit('google')">Sign in with Google</button>
    <button data-automation-id="LinkedInSignInButton" type="button" onclick="hit('linkedin')">Sign in with LinkedIn</button>
    <button data-automation-id="SignInWithEmailButton" onclick="hit('email'); showForm()">Sign in with email</button>
  </div>
  <div id="form" hidden>
    <input type="email" data-automation-id="email"><input type="password" data-automation-id="password">
    <div style="position:relative; width:120px; height:40px">
      <button data-automation-id="signInSubmitButton" type="submit" aria-hidden="true" tabindex="-2"
              style="position:absolute; inset:0">Sign In</button>
      <div data-automation-id="click_filter" role="button" aria-label="Submit" tabindex="0"
           style="position:absolute; inset:0" onclick="hit('sign in'); signedIn()"></div>
    </div>
  </div>
</div>
<script>
  window.pressed = [];
  function hit(n) { window.pressed.push(n); }
  function showForm() { document.getElementById('ways').hidden = true; document.getElementById('form').hidden = false; }
  function signedIn() { document.getElementById('box').remove(); document.body.append('My Information'); }
</script></body>"""


def test_workday_sign_in_presses_only_email_way_and_its_own_sign_in_button(kr):
    """Workday's real layout (Dec 2026): the header's Sign In and the box's own Sign In are hidden from
    screen readers, and a see-through layer named "Submit" covers the box's button. Sign-in must press
    "Sign in with email" and then that button, and never Apple, Google, LinkedIn or the header."""
    sync_api = pytest.importorskip("playwright.sync_api")
    url = "https://intel.wd1.myworkdayjobs.com/en-US/External/login"
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:
            pytest.skip(f"no browser: {e}")
        try:
            pg = browser.new_page()
            pg.route("**/*", lambda r: r.fulfill(body=WORKDAY_WAYS_IN, content_type="text/html"))
            pg.goto(url)
            lines = []
            s = SignIn(cfg_with(), log=lines.append, lookup=lambda u, e: creds.login_for(u, e, kr=kr))
            assert s(SimpleNamespace(page=pg)) == ("done", ""), lines
            assert pg.evaluate("window.pressed") == ["email", "sign in"]
            assert "  clicked Workday's Sign In button" in lines
            assert not any("pressed Enter" in line for line in lines)
            assert all("intel-pass" not in line for line in lines)
        finally:
            browser.close()


AMAZON_ID = "atozpublic.idprism-auth.amazon.com"


def test_amazon_password_step_is_allowed_on_exactly_one_amazon_host(kr):
    assert creds.site_for_host(AMAZON_ID) == "amazon"
    assert creds.site_for_host("passport.amazon.jobs") == "amazon"
    for other in ("amazon.com", "www.amazon.com", "idprism-auth.amazon.com", "evil." + AMAZON_ID,
                  AMAZON_ID + ".evil.com", "atozpublic.idprism-auth.amazon.co", "sellercentral.amazon.com"):
        assert creds.site_for_host(other) is None, other
    assert creds.login_for(f"https://{AMAZON_ID}/", kr=kr).password == PW  # her default login


def test_a_sign_in_may_move_only_along_a_listed_hand_off():
    assert creds.same_sign_in("passport.amazon.jobs", AMAZON_ID)
    assert creds.same_sign_in("intel.wd1.myworkdayjobs.com", "intel.wd1.myworkdayjobs.com")
    assert not creds.same_sign_in(AMAZON_ID, "passport.amazon.jobs")  # one way only
    assert not creds.same_sign_in("passport.amazon.jobs", "www.amazon.com")
    assert not creds.same_sign_in("boards.greenhouse.io", AMAZON_ID)
    assert not creds.same_sign_in("passport.amazon.jobs", "")


def test_amazon_sign_in_types_the_password_after_the_hand_off_and_nowhere_else(kr):
    """A real browser: the email on passport.amazon.jobs, the password on Amazon's identity host; a page
    that moves anywhere else gets neither the password nor the email again."""
    sync_api = pytest.importorskip("playwright.sync_api")
    email_page = """<form onsubmit="event.preventDefault(); location.href='%s'">
      <input type=email name=email><button type=submit>Continue</button></form>"""
    pw_page = """<input type=email name=email><input type=password id=pw><button onclick="document.body.innerHTML='Welcome'">Sign in</button>
      <script>window.got = () => [document.querySelector('[name=email]') && document.querySelector('[name=email]').value,
                                   document.getElementById('pw') && document.getElementById('pw').value]</script>"""
    for target, ok in ((f"https://{AMAZON_ID}/", True), ("https://www.amazon.com/ap/signin", False)):
        with sync_api.sync_playwright() as p:
            try:
                browser = p.chromium.launch()
            except Exception as e:
                pytest.skip(f"no browser: {e}")
            try:
                pg = browser.new_page()
                typed = {}

                def serve(route, request=None, *, to=target):  # Playwright passes the request second
                    body = email_page % to if "passport.amazon.jobs" in route.request.url else pw_page
                    route.fulfill(body=body, content_type="text/html")
                pg.route("**/*", serve)
                pg.goto("https://passport.amazon.jobs/")
                lines = []
                s = SignIn(cfg_with(), log=lines.append, lookup=lambda u, e: creds.login_for(u, e, kr=kr))
                result = s(SimpleNamespace(page=pg))
                if ok:
                    assert result == ("done", ""), lines
                    assert any("allowed hand-off" in line for line in lines)
                else:
                    email, password = pg.evaluate("window.got()")
                    assert result[0] == "her" and password == "" and email == ""
                    assert any("moved to another site" in line for line in lines)
                assert all(PW not in line for line in lines)
            finally:
                browser.close()


def test_a_site_that_refuses_the_saved_password_gets_one_try_per_run(kr):
    """Amazon refused the saved login on all 5 queued jobs: 5 tries, enough to lock an account. Now the
    first refusal is remembered for the rest of the run, by the host the sign-in starts on."""
    sync_api = pytest.importorskip("playwright.sync_api")
    page = """<input type=email name=email><input type=password id=pw>
      <button onclick="window.tries = (window.tries || 0) + 1; localStorage.tries = (+localStorage.tries || 0) + 1;
                       document.getElementById('msg').innerText = 'Incorrect password'">Sign in</button><p id=msg></p>"""
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:
            pytest.skip(f"no browser: {e}")
        try:
            ctx = browser.new_context()
            ctx.route("**/*", lambda route, request=None: route.fulfill(body=page, content_type="text/html"))
            rejected, lines = set(), []
            results = []
            for job in range(3):  # three queued jobs on the same site, one run
                pg = ctx.new_page()
                pg.goto("https://passport.amazon.jobs/")
                s = SignIn(cfg_with(), log=lines.append, lookup=lambda u, e: creds.login_for(u, e, kr=kr),
                           rejected=rejected)
                results.append(s(SimpleNamespace(page=pg)))
                tries = int(pg.evaluate("+localStorage.tries || 0"))
            assert tries == 1  # one press of Sign In with the password, for all three jobs
            assert rejected == {"passport.amazon.jobs"}
            assert results[0] == ("her", "Your saved password didn't work on passport.amazon.jobs.")
            assert all(r[0] == "her" and "earlier in this run" in r[1] for r in results[1:])
            assert all(PW not in line for line in lines)
            # another site still gets its own try
            pg = ctx.new_page()
            pg.goto("https://intel.wd1.myworkdayjobs.com/login")
            SignIn(cfg_with(), log=lines.append, lookup=lambda u, e: creds.login_for(u, e, kr=kr),
                   rejected=rejected)(SimpleNamespace(page=pg))
            assert int(pg.evaluate("+localStorage.tries || 0")) == 1
        finally:
            browser.close()
