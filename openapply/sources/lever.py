"""Lever public Postings API.

Docs: https://github.com/lever/postings-api
GET https://api.lever.co/v0/postings/{company}?mode=json   (EU accounts: api.eu.lever.co)
"""

from __future__ import annotations

from datetime import datetime, timezone

from ..models import Job
from ..text import html_to_text
from .http import get_json


def entry_slug(entry) -> tuple[str, str, bool]:
    if isinstance(entry, dict):
        return entry["slug"], entry.get("name") or entry["slug"], bool(entry.get("eu"))
    return str(entry), str(entry), False


def _salary(sr: dict | None) -> str:
    if not sr or not sr.get("min"):
        return ""
    cur = sr.get("currency", "")
    interval = (sr.get("interval") or "").replace("-", " ")
    return f"{cur} {sr['min']:,}–{sr.get('max', sr['min']):,} {interval}".strip()


def parse(payload: list, slug: str, company: str | None = None) -> list[Job]:
    jobs = []
    for p in payload or []:
        cats = p.get("categories") or {}
        locs = list(cats.get("allLocations") or ([cats["location"]] if cats.get("location") else []))
        parts = [p.get("descriptionPlain") or html_to_text(p.get("description"))]
        for block in p.get("lists") or []:
            parts.append(f"{block.get('text', '')}\n{html_to_text(block.get('content'))}")
        parts.append(p.get("additionalPlain") or html_to_text(p.get("additional")))
        created = p.get("createdAt")
        posted = datetime.fromtimestamp(created / 1000, tz=timezone.utc).isoformat() if created else ""
        workplace = (p.get("workplaceType") or "").lower()
        jobs.append(Job(
            source="lever",
            source_id=p["id"],
            company=company or slug,
            title=(p.get("text") or "").strip(),
            url=p.get("hostedUrl") or f"https://jobs.lever.co/{slug}/{p['id']}",
            apply_url=p.get("applyUrl") or "",
            locations=locs,
            remote=workplace == "remote" or any("remote" in l.lower() for l in locs),
            description="\n\n".join(x for x in parts if x).strip(),
            department=cats.get("team") or cats.get("department") or "",
            employment_type=cats.get("commitment") or "",
            posted_at=posted,
            salary=_salary(p.get("salaryRange")),
            raw={"slug": slug},
        ))
    return jobs


def fetch(entry, session, prefilter=None) -> list[Job]:
    slug, name, eu = entry_slug(entry)
    host = "api.eu.lever.co" if eu else "api.lever.co"
    payload = get_json(session, f"https://{host}/v0/postings/{slug}?mode=json")
    return parse(payload, slug, name if isinstance(entry, dict) else None)
