import re
import threading
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

import pytest
import yaml

from openapply.cli import main
from openapply.config import Config, load_config
from openapply.dashboard import make_handler, parse_form, render_settings, save_config, split_list
from openapply.filters import apply_filters
from openapply.match import settings_key
from openapply.models import Job

EXAMPLE = Path(__file__).parents[1] / "openapply" / "data" / "config.example.yaml"


def test_init_gives_a_blank_config(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    main(["init"])
    cfg = load_config(tmp_path / "config.yaml")
    s = cfg.search
    assert s["titles_include"] == [] and s["titles_exclude"] == [] and s["locations"] == []
    assert s["max_years_required"] is None and s["block_citizenship_required"] is False
    assert all(not v for v in cfg.sources.values())
    text = (tmp_path / "config.yaml").read_text().lower()
    for personal in ("bengaluru", "bangalore", "india", "machine learning", "ai engineer"):
        assert personal not in text
    assert "openapply dashboard" in capsys.readouterr().out


def test_split_list():
    assert split_list("Data Analyst\n data analyst, QA Engineer\n\n") == ["Data Analyst", "QA Engineer"]


def form_for(**fields):
    return {k: [v] for k, v in fields.items()}


RAW = {
    "profile": {"name": "Sam Example"},
    "search": {"titles_include": ["old"], "extra_skills": {"Temporal": ["temporal.io"]}},
    "sources": {"workday": [{"host": "acme.wd5.myworkdayjobs.com", "tenant": "acme", "site": "Careers",
                             "name": "ACME Corp"}]},
}


def test_parse_form_builds_filters():
    form = form_for(
        titles_include="Data Analyst\nBusiness Analyst", titles_exclude="senior, manager",
        loc_country_0="Canada", loc_cities_0="Toronto, Waterloo", loc_remote_0="on", loc_sponsor_0="yes",
        loc_country_1="", loc_cities_1="ignored",
        max_years_required="3", max_age_days="", min_score="140", block_citizenship_required="on",
        exclude_companies="Initech", must_have_skills="SQL",
        src_greenhouse="stripe\nfigma", src_lever="", src_ashby="", src_smartrecruiters="",
        src_workday="https://acme.wd5.myworkdayjobs.com/Careers",
        add_links="https://jobs.lever.co/plaid\nhttps://example.com/jobs",
    )
    new, notes = parse_form(form, RAW)
    s = new["search"]
    assert s["titles_include"] == ["Data Analyst", "Business Analyst"]
    assert s["titles_exclude"] == ["senior", "manager"]
    assert s["locations"] == [{"country": "Canada", "cities": ["Toronto", "Waterloo"], "remote_ok": True,
                               "relocate": False, "needs_sponsorship": True}]
    assert s["max_years_required"] == 3 and s["max_age_days"] is None and s["min_score"] == 100
    assert s["block_citizenship_required"] is True
    assert s["extra_skills"] == {"Temporal": ["temporal.io"]}  # kept though the form doesn't show it
    src = new["sources"]
    assert src["greenhouse"] == ["stripe", "figma"] and src["lever"] == ["plaid"]
    assert src["workday"][0]["name"] == "ACME Corp"  # existing name kept
    assert any("example.com" in n for n in notes)
    assert new["profile"] == RAW["profile"]
    Config(new)  # valid


def test_unset_sponsorship_stays_unset():
    new, _ = parse_form(form_for(loc_country_0="India", loc_sponsor_0="unset"), {})
    assert new["search"]["locations"][0]["needs_sponsorship"] is None


def test_starter_list_is_opt_in():
    new, _ = parse_form(form_for(), {})
    assert not any(new["sources"].values())
    new, _ = parse_form(form_for(add_starter="on"), {})
    assert len(new["sources"]["greenhouse"]) > 5


def test_save_keeps_the_rest_of_the_file(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text())
    raw = yaml.safe_load(path.read_text())
    new, _ = parse_form(form_for(titles_include="QA Engineer", loc_country_0="Germany", loc_remote_0="on",
                                 min_score="60", max_age_days="21"), raw)
    backup = save_config(path, new)
    assert backup.read_text() == EXAMPLE.read_text()
    text = path.read_text()
    assert "create an app password" in text  # comments in other sections survive
    assert yaml.safe_load(text) == new
    cfg = load_config(path)
    assert cfg.search["titles_include"] == ["QA Engineer"] and cfg.search["min_score"] == 60


def test_bad_values_are_not_saved(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text())
    with pytest.raises(Exception):
        parse_form(form_for(min_score="lots"), {})
    assert path.read_text() == EXAMPLE.read_text()


def test_settings_page_shows_current_values():
    page = render_settings(RAW, "tok")
    assert "name='token' value='tok'" in page
    assert "acme.wd5.myworkdayjobs.com/Careers" in page and ">old</textarea>" in page


def test_filter_change_means_rescore():
    a = settings_key("r" * 40, {"titles_include": ["a"]}, 0)
    assert a == settings_key("r" * 40, {"titles_include": ["a"]}, 0)
    assert a != settings_key("r" * 40, {"titles_include": ["b"]}, 0)


def test_country_without_a_table_matches_by_name():
    job = Job(source="lever", source_id="1", company="X", title="Data Analyst", url="u",
              locations=["Paris, France"])
    r = apply_filters(job, {"locations": [{"country": "France", "remote_ok": False, "relocate": True}]})
    assert r.location.ok
    r = apply_filters(job, {"locations": [{"country": "Spain", "remote_ok": False, "relocate": True}]})
    assert not r.location.ok


@pytest.fixture
def server(tmp_path):
    from http.server import ThreadingHTTPServer
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text().replace("data_dir: data", f"data_dir: {tmp_path / 'data'}"))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(path, "secret-token"))
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", path
    httpd.shutdown()
    httpd.server_close()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def post(url, data, headers=None):
    req = urllib.request.Request(url, data=urlencode(data).encode(), headers=headers or {}, method="POST")
    opener = urllib.request.build_opener(NoRedirect, urllib.request.ProxyHandler({}))
    try:
        return opener.open(req, timeout=5).status
    except urllib.error.HTTPError as e:
        return e.code


def get(url, headers=None):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        r = opener.open(urllib.request.Request(url, headers=headers or {}), timeout=5)
        return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, ""


def test_server_pages_and_saving(server):
    base, path = server
    code, page = get(base + "/settings")
    assert code == 200 and "Save filters" in page
    token = re.search(r"name='token' value='([^']+)'", page).group(1)
    code, page = get(base + "/")
    assert code == 200 and "Your job search" in page and "href='/settings'" in page

    data = {"token": token, "titles_include": "Product Designer", "min_score": "50"}
    assert post(base + "/settings", {**data, "token": "wrong"}) == 403
    assert post(base + "/settings", data, {"Origin": "https://evil.example"}) == 403
    assert "Product Designer" not in path.read_text()
    assert post(base + "/settings", data) == 303
    assert load_config(path).search["titles_include"] == ["Product Designer"]


def test_server_refuses_other_host_names(server):
    base, _ = server
    code, _ = get(base + "/settings", {"Host": "attacker.example"})
    assert code == 403


def submitted_form(page: str) -> dict:
    """What a browser would send for the page as rendered, untouched."""
    from html.parser import HTMLParser

    class P(HTMLParser):
        def __init__(self):
            super().__init__()
            self.form, self.area, self.select = {}, None, None

        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if tag == "input" and a.get("name"):
                if a.get("type") == "checkbox":
                    if "checked" in a:
                        self.form[a["name"]] = ["on"]
                else:
                    self.form[a["name"]] = [a.get("value") or ""]
            elif tag == "textarea":
                self.area = a["name"]
                self.form[self.area] = [""]
            elif tag == "select":
                self.select = a["name"]
            elif tag == "option" and self.select and "selected" in a:
                self.form[self.select] = [a["value"]]

        def handle_endtag(self, tag):
            if tag == "textarea":
                self.area = None
            if tag == "select":
                self.select = None

        def handle_data(self, data):
            if self.area:
                self.form[self.area][0] += data

    p = P()
    p.feed(page)
    return p.form


def test_saving_an_untouched_page_changes_nothing():
    raw = {"search": {"titles_include": ["Data Analyst"], "titles_exclude": ["senior"],
                      "locations": [{"country": "India", "cities": ["Pune"], "remote_ok": False, "relocate": True,
                                     "needs_sponsorship": False},
                                    {"country": "United States", "cities": [], "remote_ok": True,
                                     "relocate": True, "needs_sponsorship": None}],
                      "max_years_required": 2, "max_age_days": 30, "block_citizenship_required": True,
                      "exclude_companies": ["Initech"], "must_have_skills": ["SQL"], "min_score": 55,
                      "extra_skills": {}},
           "sources": RAW["sources"] | {"greenhouse": ["stripe"], "lever": ["plaid"], "ashby": [],
                                        "smartrecruiters": ["Visa"]}}
    new, notes = parse_form(submitted_form(render_settings(raw, "t")), raw)
    assert notes == []
    assert new["search"] == raw["search"]
    assert new["sources"] == raw["sources"]
