"""Pull jobs from every configured company board, keep the relevant ones, dedupe, store."""

from __future__ import annotations

import re

from .models import norm
from .sources import REGISTRY
from .sources.http import make_session, pause


def title_prefilter(search: dict):
    includes = [norm(t) for t in search.get("titles_include") or []]
    excludes = [norm(t) for t in search.get("titles_exclude") or []]

    def ok(title: str) -> bool:
        t = norm(title)
        if includes and not any(i and i in t for i in includes):
            return False
        return not any(e and re.search(rf"(?<![a-z0-9]){re.escape(e)}(?![a-z0-9])", t) for e in excludes)

    return ok


def _company_of(source: str, entry) -> str:
    if source == "sites":
        from .sources.sites import label
        return label(entry)
    if isinstance(entry, dict):
        return entry.get("name") or entry.get("token") or entry.get("slug") or entry.get("board") \
            or entry.get("company") or entry.get("tenant") or "?"
    return str(entry)


def find_jobs(db, cfg, only_source: str | None = None, log=print, session=None) -> dict:
    session = session or make_session()
    titles = cfg.all_titles()
    keep = title_prefilter({**cfg.search, "titles_include": titles})
    countries = [w["country"] for w in cfg.search.get("locations") or [] if w.get("country")]
    totals = {"boards": 0, "seen": 0, "kept": 0, "new": 0, "duplicates": 0, "closed": 0, "errors": []}
    for source, entries in cfg.sources.items():
        if only_source and source != only_source:
            continue
        module = REGISTRY.get(source)
        if not module:
            totals["errors"].append(f"unknown source '{source}'")
            continue
        for entry in entries or []:
            label = _company_of(source, entry)
            try:
                if source == "workday":
                    jobs = module.fetch(entry, session, keep, search_terms=titles)
                elif source == "sites":
                    jobs = module.fetch(entry, session, keep, search_terms=titles, countries=countries)
                else:
                    jobs = module.fetch(entry, session, keep)
            except Exception as e:  # one dead board must not stop the run
                totals["errors"].append(f"{source}/{label}: {type(e).__name__}: {str(e)[:120]}")
                totals.setdefault("failed", []).append(label)
                continue
            totals["boards"] += 1
            totals["seen"] += len(jobs)
            relevant = [j for j in jobs if keep(j.title)]
            new, dupes = db.upsert_jobs(relevant)
            if jobs:
                first = relevant[0] if relevant else jobs[0]
                totals["closed"] += db.mark_inactive(first.source, first.company, {j.uid for j in relevant})
            totals["kept"] += len(relevant)
            totals["new"] += new
            totals["duplicates"] += dupes
            if source == "sites" and jobs and len(relevant) == len(jobs):
                # Amazon, Microsoft, Qualcomm...: the site's own search already used your titles,
                # so it only returns matches and there's no count of all its open roles.
                log(f"  {source}/{label}: {len(relevant)} match your titles (searched on the site), {new} new")
            else:
                log(f"  {source}/{label}: {len(jobs)} open, {len(relevant)} match your titles, {new} new")
            pause()
    return totals
