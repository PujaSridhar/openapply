"""Amazon (amazon.jobs). The search page loads its results from

    GET https://www.amazon.jobs/en/search.json?base_query=...&loc_query=...&offset=0&result_limit=100&sort=recent

Not an official API, so treat it as best-effort. One request per search term and country.
"""

from __future__ import annotations

from datetime import datetime

from ...models import Job
from ...text import html_to_text
from ..http import get_json, pause

API = "https://www.amazon.jobs/en/search.json"
BASE = "https://www.amazon.jobs"


def _date(text: str) -> str:
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime((text or "").strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def parse(payload: dict) -> list[Job]:
    jobs = []
    for j in payload.get("jobs") or []:
        jid = str(j.get("id_icims") or j.get("id") or "")
        if not jid or not j.get("title"):
            continue
        loc = j.get("normalized_location") or j.get("location") or ""
        parts = [j.get("description"), "Basic qualifications", j.get("basic_qualifications"),
                 "Preferred qualifications", j.get("preferred_qualifications")]
        path = j.get("job_path") or f"/en/jobs/{jid}"
        jobs.append(Job(
            source="sites",
            source_id=jid,
            company=j.get("company_name") or "Amazon",
            title=j["title"].strip(),
            url=BASE + path if path.startswith("/") else path,
            apply_url=j.get("url_next_step") or (BASE + path if path.startswith("/") else path),
            locations=[loc] if loc else [],
            remote="remote" in loc.lower() or "virtual" in loc.lower(),
            description="\n".join(html_to_text(p) for p in parts if p),
            department=j.get("job_category") or "",
            posted_at=_date(j.get("posted_date") or ""),
            raw={"site": "amazon"},
        ))
    return jobs


def fetch(session, prefilter=None, search_terms=None, countries=None) -> list[Job]:
    seen: dict[str, Job] = {}
    for term in (search_terms or [""])[:10]:
        for country in (countries or [""])[:5]:
            params = {"base_query": term, "loc_query": country, "offset": 0, "result_limit": 100, "sort": "recent"}
            for job in parse(get_json(session, API, params=params)):
                if not prefilter or prefilter(job.title):
                    seen.setdefault(job.uid, job)
            pause(1.0)
    return list(seen.values())
