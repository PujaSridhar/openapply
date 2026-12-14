"""Greenhouse public Job Board API.

Docs: https://developers.greenhouse.io/job-board.html
GET https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true
"""

from __future__ import annotations

from ..models import Job
from ..text import html_to_text
from .http import get_json

API = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true"


def entry_token(entry) -> tuple[str, str]:
    """A config entry is either 'token' or {token: ..., name: ...}."""
    if isinstance(entry, dict):
        token = entry["token"]
        return token, entry.get("name") or token
    return str(entry), str(entry)


def parse(payload: dict, token: str, company: str | None = None) -> list[Job]:
    jobs = []
    for j in payload.get("jobs", []):
        locs = []
        if (j.get("location") or {}).get("name"):
            locs.append(j["location"]["name"])
        for office in j.get("offices") or []:
            name = office.get("name") or office.get("location")
            if name and not any(name.lower() in l.lower() for l in locs):
                locs.append(name)
        loc_text = " ".join(locs).lower()
        jobs.append(Job(
            source="greenhouse",
            source_id=str(j["id"]),
            company=j.get("company_name") or company or token,
            title=(j.get("title") or "").strip(),
            url=j.get("absolute_url") or f"https://job-boards.greenhouse.io/{token}/jobs/{j['id']}",
            apply_url=j.get("absolute_url") or "",
            locations=locs,
            remote="remote" in loc_text,
            description=html_to_text(j.get("content")),
            department=", ".join(d.get("name", "") for d in j.get("departments") or [] if d.get("name")),
            posted_at=j.get("first_published") or j.get("updated_at") or "",
            raw={"board": token},
        ))
    return jobs


def fetch(entry, session, prefilter=None) -> list[Job]:
    token, name = entry_token(entry)
    payload = get_json(session, API.format(token=token))
    return parse(payload, token, name if isinstance(entry, dict) else None)
