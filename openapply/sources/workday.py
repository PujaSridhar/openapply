"""Workday career sites (experimental).

Many large employers (common in India: Nvidia, Intel, Walmart Global Tech, etc.)
run Workday career sites, which load their listings from a JSON endpoint:

    POST https://{host}/wday/cxs/{tenant}/{site}/jobs
         {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": "machine learning"}
    GET  https://{host}/wday/cxs/{tenant}/{site}{externalPath}   (full posting)

Config entry: {host: nvidia.wd5.myworkdayjobs.com, tenant: nvidia, site: NVIDIAExternalCareerSite, name: NVIDIA}
Easiest way to fill it in: open the company's careers page, the URL looks like
https://{host}/en-US/{site}/..., and the tenant is usually the first part of the host.
This endpoint is not an official public API, so treat it as best-effort.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from ..models import Job
from ..text import html_to_text
from .http import get_json, pause, post_json


def _posted(text: str, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    t = (text or "").lower()
    if "today" in t:
        days = 0
    elif "yesterday" in t:
        days = 1
    else:
        m = re.search(r"(\d+)\+?\s+days?", t)
        if not m:
            return ""
        days = int(m.group(1))
    return (now - timedelta(days=days)).date().isoformat()


def parse_list(payload: dict, entry: dict, now: datetime | None = None) -> list[Job]:
    host, site = entry["host"], entry["site"]
    jobs = []
    for p in payload.get("jobPostings", []):
        path = p.get("externalPath") or ""
        if not path:
            continue
        loc = p.get("locationsText") or ""
        jobs.append(Job(
            source="workday",
            source_id=path.rsplit("_", 1)[-1] if "_" in path else path,
            company=entry.get("name") or entry["tenant"],
            title=(p.get("title") or "").strip(),
            url=f"https://{host}/en-US/{site}{path}",
            apply_url=f"https://{host}/en-US/{site}{path}/apply",
            locations=[loc] if loc else [],
            remote="remote" in loc.lower(),
            posted_at=_posted(p.get("postedOn", ""), now),
            raw={"path": path},
        ))
    return jobs


def apply_detail(job: Job, detail: dict) -> Job:
    info = detail.get("jobPostingInfo") or {}
    job.description = html_to_text(info.get("jobDescription"))
    locs = [info["location"]] if info.get("location") else []
    locs += [l for l in info.get("additionalLocations") or [] if l not in locs]
    if locs:
        job.locations = locs
    job.employment_type = info.get("timeType") or job.employment_type
    if info.get("externalUrl"):
        job.url = info["externalUrl"]
    if (info.get("remoteType") or "").lower() == "remote":
        job.remote = True
    return job


parse = parse_list


def fetch(entry, session, prefilter=None, search_terms: list[str] | None = None) -> list[Job]:
    if not isinstance(entry, dict) or not {"host", "tenant", "site"} <= set(entry):
        raise ValueError("workday entries need host, tenant and site")
    url = f"https://{entry['host']}/wday/cxs/{entry['tenant']}/{entry['site']}/jobs"
    seen: dict[str, Job] = {}
    for term in (search_terms or [""])[:10]:
        offset = 0
        while offset < 200:
            payload = post_json(session, url, {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": term})
            batch = parse_list(payload, entry)
            for job in batch:
                seen.setdefault(job.uid, job)
            offset += 20
            if len(batch) < 20:
                break
            pause()
    for job in seen.values():
        if prefilter and not prefilter(job.title):
            continue
        try:
            apply_detail(job, get_json(session, f"https://{entry['host']}/wday/cxs/{entry['tenant']}/{entry['site']}{job.raw['path']}"))
        except Exception:
            pass
        pause(0.2)
    return list(seen.values())
