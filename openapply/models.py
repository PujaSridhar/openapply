"""Plain data types shared across OpenApply."""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from typing import Any


def norm(text: str | None) -> str:
    """Lowercase, collapse whitespace, drop punctuation. Used for dedupe keys."""
    text = (text or "").lower()
    text = re.sub(r"[^a-z0-9+#. ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


@dataclass
class Job:
    source: str  # greenhouse | lever | ashby | smartrecruiters | workday | url
    source_id: str  # the posting id inside that source
    company: str
    title: str
    url: str  # public posting page
    apply_url: str = ""
    locations: list[str] = field(default_factory=list)
    remote: bool = False
    description: str = ""  # plain text
    department: str = ""
    employment_type: str = ""
    posted_at: str = ""  # ISO 8601 date or datetime, "" if unknown
    salary: str = ""
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def uid(self) -> str:
        """Stable id for one posting in one source."""
        return f"{self.source}:{self.company.lower()}:{self.source_id}"

    @property
    def dedupe_key(self) -> str:
        """Same company + same title + same first location = same job, even across sources."""
        loc = norm(self.locations[0]) if self.locations else ("remote" if self.remote else "")
        basis = f"{norm(self.company)}|{norm(self.title)}|{loc}"
        return hashlib.sha1(basis.encode()).hexdigest()[:16]

    @property
    def location_text(self) -> str:
        parts = list(self.locations)
        if self.remote and not any("remote" in p.lower() for p in parts):
            parts.append("Remote")
        return "; ".join(parts) or "Unknown"

    def to_row(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("raw", None)
        d["uid"] = self.uid
        d["dedupe_key"] = self.dedupe_key
        return d


@dataclass
class Score:
    total: int  # 0-100
    passed_filters: bool
    reasons: list[str] = field(default_factory=list)  # why it's a fit
    concerns: list[str] = field(default_factory=list)  # why it might not be
    blockers: list[str] = field(default_factory=list)  # hard filter failures
    matched_skills: list[str] = field(default_factory=list)
    missing_skills: list[str] = field(default_factory=list)
    method: str = "heuristic"  # heuristic | llm
    track: str = ""  # which resume track scored it
