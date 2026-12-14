"""Career sites run on Eightfold (for example Microsoft and Qualcomm).

Their search pages load results as JSON from one of two endpoints, depending on
the site's version:

    GET https://{host}/api/apply/v2/jobs?domain={domain}&query=...&location=...&start=0&num=10
    GET https://{host}/api/pcsx/search?domain={domain}&query=...&location=...&start=0

Not an official API, so treat it as best-effort. Small pages, a pause between
requests, and full descriptions only for titles you want (at most 40 a run).
"""

from __future__ import annotations

from datetime import datetime, timezone

from ...models import Job
from ...text import html_to_text
from ..http import get_json, pause

MAX_PAGES = 5
MAX_DETAILS = 40


def _date(value) -> str:
    if isinstance(value, (int, float)) and value > 0:
        if value > 1e12:  # milliseconds
            value /= 1000
        return datetime.fromtimestamp(value, timezone.utc).isoformat()
    return str(value or "")


def _positions(payload: dict) -> list[dict]:
    if isinstance(payload.get("positions"), list):
        return payload["positions"]
    data = payload.get("data")
    if isinstance(data, dict) and isinstance(data.get("positions"), list):
        return data["positions"]
    return []


def parse(payload: dict, site: dict) -> list[Job]:
    host, name = site["host"], site.get("name") or site["domain"]
    jobs = []
    for p in _positions(payload):
        pid = str(p.get("id") or p.get("display_job_id") or "")
        title = (p.get("name") or p.get("posting_name") or "").strip()
        if not pid or not title:
            continue
        locs = [l for l in (p.get("locations") or []) if isinstance(l, str)]
        if not locs and p.get("location"):
            locs = [p["location"]]
        url = p.get("canonicalPositionUrl") or p.get("positionUrl") or f"/careers/job/{pid}"
        if url.startswith("/"):
            url = f"https://{host}{url}"
        text = " ".join(locs).lower()
        jobs.append(Job(
            source="sites",
            source_id=pid,
            company=name,
            title=title,
            url=url,
            apply_url=url,
            locations=locs,
            remote="remote" in text or (p.get("work_location_option") or p.get("workLocationOption") or "") == "remote",
            description=html_to_text(p.get("job_description") or ""),
            department=p.get("department") or "",
            posted_at=_date(p.get("t_create") or p.get("postedTs") or p.get("creationTs")),
            raw={"site": site["domain"], "id": pid},
        ))
    return jobs


def description_of(payload: dict) -> str:
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    return html_to_text(data.get("job_description") or data.get("jobDescription") or "")


def fetch(site: dict, session, prefilter=None, search_terms=None, countries=None) -> list[Job]:
    base = f"https://{site['host']}"
    seen: dict[str, Job] = {}
    style = None
    for term in (search_terms or [""])[:10]:
        for country in (countries or [""])[:5]:
            for page in range(MAX_PAGES):
                params = {"domain": site["domain"], "query": term, "location": country, "start": page * 10}
                if style in (None, "v2"):
                    try:
                        payload = get_json(session, f"{base}/api/apply/v2/jobs", params={**params, "num": 10,
                                                                                          "sort_by": "timestamp"})
                        style = "v2"
                    except Exception:
                        if style == "v2":
                            raise
                        style = "pcsx"
                if style == "pcsx":
                    payload = get_json(session, f"{base}/api/pcsx/search", params=params)
                batch = parse(payload, site)
                for job in batch:
                    seen.setdefault(job.uid, job)
                pause(1.0)
                if len(batch) < 10:
                    break
    wanted = [j for j in seen.values() if not prefilter or prefilter(j.title)]
    for job in wanted[:MAX_DETAILS]:
        if job.description:
            continue
        try:
            if style == "pcsx":
                d = get_json(session, f"{base}/api/pcsx/position_details",
                             params={"position_id": job.source_id, "domain": site["domain"]})
            else:
                d = get_json(session, f"{base}/api/apply/v2/jobs/{job.source_id}", params={"domain": site["domain"]})
            job.description = description_of(d)
        except Exception:
            pass
        pause(0.5)
    return wanted


def count(site: dict, session) -> int:
    """How many open roles the site reports (one small request), for check-sources."""
    base = f"https://{site['host']}"
    try:
        payload = get_json(session, f"{base}/api/apply/v2/jobs", params={"domain": site["domain"], "start": 0, "num": 10})
    except Exception:
        payload = get_json(session, f"{base}/api/pcsx/search", params={"domain": site["domain"], "start": 0})
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    return int(data.get("count") or len(_positions(payload)))
