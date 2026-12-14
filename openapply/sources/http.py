"""One shared HTTP session: polite, retrying, identifiable as a tool (never as a person)."""

from __future__ import annotations

import time

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

USER_AGENT = "openapply/0.1 (+open-source job search tool)"


def make_session() -> requests.Session:
    s = requests.Session()
    retry = Retry(total=3, backoff_factor=1.0, status_forcelist=(429, 500, 502, 503, 504),
                  allowed_methods=("GET", "POST"))
    s.mount("https://", HTTPAdapter(max_retries=retry))
    s.mount("http://", HTTPAdapter(max_retries=retry))
    s.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
    return s


def get_json(session: requests.Session, url: str, **kw):
    r = session.get(url, timeout=kw.pop("timeout", 30), **kw)
    r.raise_for_status()
    return r.json()


def post_json(session: requests.Session, url: str, body: dict, **kw):
    r = session.post(url, json=body, timeout=kw.pop("timeout", 30), **kw)
    r.raise_for_status()
    return r.json()


def pause(seconds: float = 0.4) -> None:
    """Be gentle with free public APIs."""
    time.sleep(seconds)
