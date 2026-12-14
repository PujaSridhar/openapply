"""Ashby public Job Postings API.

Docs: https://developers.ashbyhq.com/docs/public-job-posting-api
GET https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true
"""

from __future__ import annotations

from ..models import Job
from ..text import html_to_text
from .http import get_json

API = "https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true"


def entry_board(entry) -> tuple[str, str]:
    if isinstance(entry, dict):
        return entry["board"], entry.get("name") or entry["board"]
    return str(entry), str(entry)


def parse(payload: dict, board: str, company: str | None = None) -> list[Job]:
    jobs = []
    for j in payload.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j["location"]] if j.get("location") else []
        for sec in j.get("secondaryLocations") or []:
            name = sec.get("location") if isinstance(sec, dict) else sec
            if name and name not in locs:
                locs.append(name)
        country = (((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry") or "")
        if country and not (locs and country.lower() in locs[0].lower()):
            # The postal country describes the primary location only.
            locs = ([f"{locs[0]}, {country}"] + locs[1:]) if locs else [country]
        comp = (j.get("compensation") or {}).get("compensationTierSummary") or ""
        jobs.append(Job(
            source="ashby",
            source_id=j["id"],
            company=company or board,
            title=(j.get("title") or "").strip(),
            url=j.get("jobUrl") or f"https://jobs.ashbyhq.com/{board}/{j['id']}",
            apply_url=j.get("applyUrl") or "",
            locations=locs,
            remote=bool(j.get("isRemote")) or (j.get("workplaceType") or "").lower() == "remote",
            description=j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml")),
            department=j.get("department") or j.get("team") or "",
            employment_type=j.get("employmentType") or "",
            posted_at=j.get("publishedAt") or "",
            salary=comp,
            raw={"board": board},
        ))
    return jobs


def fetch(entry, session, prefilter=None) -> list[Job]:
    board, name = entry_board(entry)
    payload = get_json(session, API.format(board=board))
    return parse(payload, board, name if isinstance(entry, dict) else None)
