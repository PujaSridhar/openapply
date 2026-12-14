import threading
import urllib.error
import urllib.request
from importlib import resources
from pathlib import Path

import pytest
import yaml

from openapply import dashboard
from openapply import setup_page as sp
from test_signin import FakeKeyring

FX = Path(__file__).parent / "fixtures"
SECRET = "Sup3r-Secret-Job-Pass!"


@pytest.fixture
def cfg_path(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text(resources.files("openapply").joinpath("data/config.example.yaml").read_text(encoding="utf-8"))
    return p


def test_guess_profile_only_takes_what_the_resume_says():
    text = ("Priya Raman\nBengaluru, India | priya.r@example.com | +91 98765 43210\n"
            "linkedin.com/in/priya-raman | github.com/priyar\n\nEXPERIENCE\n4 years of experience in ML")
    g = sp.guess_profile(text)
    assert g == {"name": "Priya Raman", "email": "priya.r@example.com", "phone": "+91 98765 43210",
                 "linkedin": "https://www.linkedin.com/in/priya-raman", "github": "https://github.com/priyar"}
    assert sp.years_from_text(text) == "4"
    assert sp.guess_profile("EXPERIENCE\nStuff") == {}


def test_resume_upload_fills_blank_profile_fields(cfg_path):
    text = "Priya Raman\npriya.r@example.com\n" + (FX / "resume.md").read_text()
    notes, filled = sp.save_resume(cfg_path, "resume.md", text.encode())
    raw = yaml.safe_load(cfg_path.read_text())
    assert raw["profile"]["name"] == "Priya Raman" and filled["email"] == "priya.r@example.com"
    assert raw["profile"]["resume_file"] == "profile/resume.md"
    assert (cfg_path.parent / "profile" / "resume.md").exists()
    assert "search" in raw and "sources" in raw  # the rest of the file is kept
    # a field she already set is never overwritten
    sp.save_resume(cfg_path, "resume.md", ("Someone Else\nother@example.com\n" + text).encode())
    assert yaml.safe_load(cfg_path.read_text())["profile"]["name"] == "Priya Raman"


def test_resume_upload_rejects_other_files(cfg_path):
    assert "PDF" in sp.save_resume(cfg_path, "photo.png", b"\x89PNG....")[0][0]
    assert "first" in sp.save_resume(cfg_path, "x.pdf", b"")[0][0]


def test_about_form_saves_profile_and_facts(cfg_path):
    form = {"name": ["Priya Raman"], "email": ["priya.r@example.com"], "years_experience": ["2.5"],
            "needs_sponsorship": ["No"], "notice_period": [""]}
    assert sp.save_about(cfg_path, form) == ["Saved."]
    prof = yaml.safe_load(cfg_path.read_text())["profile"]
    assert prof["years_experience"] == 2.5 and prof["facts"]["needs_sponsorship"] == "No"
    assert prof["facts"]["notice_period"] == "[fill in]"
    assert "email" in sp.save_about(cfg_path, {"name": ["X"], "email": ["nope"]})[0]


def test_secrets_go_to_the_keyring_only(cfg_path):
    kr = FakeKeyring()
    key = "AIzaSyD-test-key-0123456789abcdef"
    assert "Saved" in sp.save_model_key(cfg_path, "gemini", key, kr)[0]
    assert kr.get_password("openapply", "key:GEMINI_API_KEY") == key
    assert "Saved" in sp.save_login("workday", "me@example.com", SECRET, kr)[0]
    assert "Saved" in sp.save_mail(cfg_path, "me@gmail.com", "abcd efgh ijkl mnop", kr)[0]
    assert kr.get_password("openapply", "mail:password") == "abcdefghijklmnop"
    text = cfg_path.read_text()
    assert key not in text and SECRET not in text and "abcdefghijklmnop" not in text
    assert yaml.safe_load(text)["tracker"]["username"] == "me@gmail.com"
    page = sp.render_setup(yaml.safe_load(text), "tok", sp.secrets_status(yaml.safe_load(text), kr))
    assert key not in page and SECRET not in page and "abcdefghijklmnop" not in page
    assert "Gemini" in page and "workday" in page
    assert "doesn't look like" in sp.save_model_key(cfg_path, "gemini", "short", kr)[0]
    assert "16 letters" in sp.save_mail(cfg_path, "me@gmail.com", "my-normal-password", kr)[0]


def test_api_key_reads_the_saved_key(monkeypatch):
    import sys
    import types
    from openapply.config import api_key
    kr = FakeKeyring()
    kr.set_password("openapply", "key:GEMINI_API_KEY", "saved-key")
    monkeypatch.setitem(sys.modules, "keyring", types.SimpleNamespace(get_password=kr.get_password))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAPPLY_NO_KEYRING")
    assert api_key("GEMINI_API_KEY") == "saved-key"
    monkeypatch.setenv("GEMINI_API_KEY", "env-key")
    assert api_key("GEMINI_API_KEY") == "env-key"


def test_multipart_round_trip():
    body = (b"--XX\r\nContent-Disposition: form-data; name=\"token\"\r\n\r\ntok\r\n"
            b"--XX\r\nContent-Disposition: form-data; name=\"resume\"; filename=\"cv.pdf\"\r\n"
            b"Content-Type: application/pdf\r\n\r\n%PDF-1.4 data\r\n--XX--\r\n")
    parts = sp.parse_upload("multipart/form-data; boundary=XX", body)
    assert parts["token"] == "tok" and parts["resume"] == ("cv.pdf", b"%PDF-1.4 data")


def test_setup_over_http_needs_the_token_and_never_echoes(cfg_path, monkeypatch):
    kr = FakeKeyring()
    monkeypatch.setattr(sp, "KEYRING", kr)
    httpd = dashboard.serve(cfg_path, port=0, open_browser=False)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        page = urllib.request.urlopen(base + "/setup").read().decode()
        token = page.split("name='token' value='")[1].split("'")[0]
        data = f"token={token}&site=workday&email=me%40example.com&password={SECRET}".encode()
        out = urllib.request.urlopen(urllib.request.Request(base + "/setup/login", data=data)).read().decode()
        assert "Saved your workday login" in out and SECRET not in out
        assert kr.get_password("openapply", "workday:password") == SECRET
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(urllib.request.Request(base + "/setup/login", data=b"token=wrong&password=x"))
        boundary = "BOUND"
        resume = ("Priya Raman\npriya.r@example.com\n" + (FX / "resume.md").read_text()).encode()
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"token\"\r\n\r\n{token}\r\n"
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"resume\"; filename=\"cv.md\"\r\n"
                f"Content-Type: text/markdown\r\n\r\n").encode() + resume + f"\r\n--{boundary}--\r\n".encode()
        req = urllib.request.Request(base + "/setup/resume", data=body,
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        out = urllib.request.urlopen(req).read().decode()
        assert "Saved your resume" in out and "Priya Raman" in out
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_find_jobs_button_runs_once(cfg_path):
    calls = []

    class P:
        pid = 999999

    def popen(cmd, **kw):
        calls.append(cmd)
        return P()
    assert dashboard.start_run(cfg_path, popen=popen) == "finding"
    assert calls[0][-1] == "run"
    assert dashboard.needs_setup(yaml.safe_load(cfg_path.read_text()))


def test_first_dashboard_run_creates_config(tmp_path, monkeypatch):
    from openapply import cli
    monkeypatch.chdir(tmp_path)
    seen = {}

    class H:
        def serve_forever(self):
            pass

        def server_close(self):
            pass
    monkeypatch.setattr(dashboard, "serve", lambda path, port, open_browser, page: seen.update(page=page) or H())
    cli.main(["dashboard", "--no-open"])
    assert (tmp_path / "config.yaml").exists() and seen["page"] == "/setup"
