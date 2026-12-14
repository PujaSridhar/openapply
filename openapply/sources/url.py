"""Recognise ATS links, so a user can paste a careers page or a job link.

detect(url)      -> ("greenhouse", "anthropic", "4012345") etc., or None
fetch_one(url)   -> the single Job behind a job link
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

from ..models import Job
from . import ashby, greenhouse, lever, smartrecruiters, workday
from .http import get_json

_PATTERNS = [
    # Greenhouse: boards.greenhouse.io/acme/jobs/123, job-boards.greenhouse.io/acme/jobs/123,
    # boards.greenhouse.io/embed/job_app?for=acme&token=123
    ("greenhouse", re.compile(r"^(?:job-)?boards(?:\.eu)?\.greenhouse\.io$"), re.compile(r"^/(?!embed)([^/]+)(?:/jobs/(\d+))?")),
    ("lever", re.compile(r"^jobs(?:\.eu)?\.lever\.co$"), re.compile(r"^/([^/]+)(?:/([0-9a-f-]{36}))?")),
    ("ashby", re.compile(r"^jobs\.ashbyhq\.com$"), re.compile(r"^/([^/]+)(?:/([0-9a-f-]{36}))?")),
    ("smartrecruiters", re.compile(r"^(?:jobs|careers)\.smartrecruiters\.com$"), re.compile(r"^/([^/]+)(?:/(\d+))?")),
]


def detect(url: str):
    """Return (source, slug, job_id or None) for a recognised ATS URL, else None."""
    u = urlparse(url.strip())
    host = (u.hostname or "").lower()
    if host.endswith("greenhouse.io") and u.path.startswith("/embed/job_app"):
        q = parse_qs(u.query)
        if q.get("for"):
            return "greenhouse", q["for"][0], (q.get("token") or [None])[0]
    m = re.match(r"^([a-z0-9-]+)\.wd\d+\.myworkdayjobs\.com$", host)
    if m:
        parts = [p for p in u.path.split("/") if p]
        if parts and re.match(r"^[a-z]{2}-[A-Z]{2}$", parts[0]):
            parts = parts[1:]
        if parts:
            site = parts[0]
            path = "/" + "/".join(parts[1:]) if len(parts) > 1 else None
            return "workday", {"host": host, "tenant": m.group(1), "site": site}, path
    for source, host_re, path_re in _PATTERNS:
        if host_re.match(host):
            pm = path_re.match(u.path)
            if pm:
                return source, pm.group(1), pm.group(2) if pm.lastindex and pm.lastindex >= 2 else None
    return None


def fetch_one(url: str, session) -> Job:
    found = detect(url)
    if not found:
        raise ValueError(f"Not a supported job link: {url}")
    source, slug, job_id = found
    if not job_id:
        raise ValueError("That looks like a whole job board. Add it with `openapply add-company` instead.")
    if source == "greenhouse":
        data = get_json(session, f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job_id}")
        return greenhouse.parse({"jobs": [data]}, slug)[0]
    if source == "lever":
        data = get_json(session, f"https://api.lever.co/v0/postings/{slug}/{job_id}")
        return lever.parse([data], slug)[0]
    if source == "ashby":
        for job in ashby.fetch(slug, session):
            if job.source_id == job_id:
                return job
        raise ValueError("That Ashby job is no longer listed.")
    if source == "smartrecruiters":
        base = smartrecruiters.BASE.format(company=slug)
        detail = get_json(session, f"{base}/{job_id}")
        job = smartrecruiters.parse_list({"content": [detail]}, slug)[0]
        return smartrecruiters.apply_detail(job, detail)
    if source == "workday":
        entry = slug
        detail = get_json(session, f"https://{entry['host']}/wday/cxs/{entry['tenant']}/{entry['site']}{job_id}")
        info = detail.get("jobPostingInfo") or {}
        job = Job(source="workday", source_id=info.get("jobReqId") or job_id, company=entry["tenant"],
                  title=info.get("title", ""), url=url, apply_url=url.rstrip("/") + "/apply",
                  raw={"path": job_id})
        return workday.apply_detail(job, detail)
    raise ValueError(f"Unsupported source {source}")
