"""SmartRecruiters public Posting API.

Docs: https://developers.smartrecruiters.com/docs/posting-api
GET https://api.smartrecruiters.com/v1/companies/{company}/postings?limit=100&offset=N
GET https://api.smartrecruiters.com/v1/companies/{company}/postings/{id}   (full description)

The list call has no descriptions, so details are fetched only for titles that
pass the user's title prefilter.
"""

from __future__ import annotations

from ..models import Job
from ..text import html_to_text
from .http import get_json, pause

BASE = "https://api.smartrecruiters.com/v1/companies/{company}/postings"


def entry_company(entry) -> tuple[str, str | None]:
    if isinstance(entry, dict):
        return entry["company"], entry.get("name")
    return str(entry), None


def _location(loc: dict) -> tuple[str, bool]:
    loc = loc or {}
    if loc.get("fullLocation"):
        text = loc["fullLocation"]
    else:
        text = ", ".join(x for x in (loc.get("city"), loc.get("region"), (loc.get("country") or "").upper()) if x)
    return text, bool(loc.get("remote"))


def parse_list(payload: dict, company_id: str, company: str | None = None) -> list[Job]:
    jobs = []
    for p in payload.get("content", []):
        loc, remote = _location(p.get("location"))
        jobs.append(Job(
            source="smartrecruiters",
            source_id=str(p["id"]),
            company=company or (p.get("company") or {}).get("name") or company_id,
            title=(p.get("name") or "").strip(),
            url=f"https://jobs.smartrecruiters.com/{company_id}/{p['id']}",
            apply_url=f"https://jobs.smartrecruiters.com/{company_id}/{p['id']}",
            locations=[loc] if loc else [],
            remote=remote,
            department=(p.get("department") or {}).get("label", ""),
            employment_type=(p.get("typeOfEmployment") or {}).get("label", ""),
            posted_at=p.get("releasedDate") or "",
            raw={"company_id": company_id, "experience": (p.get("experienceLevel") or {}).get("label", "")},
        ))
    return jobs


def apply_detail(job: Job, detail: dict) -> Job:
    sections = ((detail.get("jobAd") or {}).get("sections") or {})
    parts = []
    for key in ("jobDescription", "qualifications", "additionalInformation", "companyDescription"):
        sec = sections.get(key) or {}
        if sec.get("text"):
            parts.append(f"{sec.get('title', '')}\n{html_to_text(sec['text'])}".strip())
    job.description = "\n\n".join(parts)
    job.url = detail.get("postingUrl") or job.url
    job.apply_url = detail.get("applyUrl") or job.apply_url
    return job


# Backwards-friendly name used by tests and the registry.
parse = parse_list


def fetch(entry, session, prefilter=None) -> list[Job]:
    company_id, name = entry_company(entry)
    jobs: list[Job] = []
    offset = 0
    while True:
        payload = get_json(session, BASE.format(company=company_id), params={"limit": 100, "offset": offset})
        batch = parse_list(payload, company_id, name)
        jobs.extend(batch)
        offset += 100
        if not batch or offset >= int(payload.get("totalFound") or 0) or offset >= 1000:
            break
        pause()
    for job in jobs:
        if prefilter and not prefilter(job.title):
            continue
        try:
            apply_detail(job, get_json(session, f"{BASE.format(company=company_id)}/{job.source_id}"))
        except Exception:  # a missing description is not fatal
            pass
        pause(0.2)
    return jobs
