"""Read a resume and pull out what the matcher and the drafter need.

Best input: a Markdown file (profile/resume.md) where each achievement is a
"- " bullet under "## Experience" / "## Projects" headings. PDF and plain
text also work; bullets are then recovered heuristically.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from .skills import extract_skills

SECTION_WORDS = {
    "experience": "experience", "work experience": "experience", "employment": "experience",
    "professional experience": "experience", "projects": "projects", "selected projects": "projects",
    "skills": "skills", "technical skills": "skills", "education": "education",
    "certifications": "certifications", "publications": "publications", "open source": "projects",
    "summary": "summary", "awards": "awards",
}


@dataclass
class Bullet:
    section: str  # experience | projects | other
    heading: str  # the role or project the bullet belongs to
    text: str


@dataclass
class Resume:
    text: str
    bullets: list[Bullet] = field(default_factory=list)
    skills: set[str] = field(default_factory=set)
    path: str = ""

    @property
    def hash(self) -> str:
        return hashlib.sha1(self.text.encode()).hexdigest()[:12]


def read_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError as e:  # pragma: no cover
            raise RuntimeError("Reading a PDF resume needs pypdf: pip install 'openapply[pdf]'. "
                               "Or save your resume as profile/resume.md.") from e
        reader = PdfReader(str(path))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    return path.read_text(encoding="utf-8")


def _section_of(line: str) -> str | None:
    clean = re.sub(r"^#+\s*", "", line).strip().strip(":").lower()
    return SECTION_WORDS.get(clean)


def parse_bullets(text: str) -> list[Bullet]:
    lines = [l.rstrip() for l in text.replace("\r", "").split("\n")]
    is_md = any(l.lstrip().startswith(("- ", "* ", "• ")) for l in lines)
    bullets: list[Bullet] = []
    section, heading = "other", ""
    buf: list[str] = []

    def flush():
        if buf:
            t = re.sub(r"\s+", " ", " ".join(buf)).strip(" -•*")
            if len(t) > 25:
                bullets.append(Bullet(section, heading, t))
            buf.clear()

    for raw in lines:
        line = raw.strip()
        if not line:
            flush()
            continue
        sec = _section_of(line)
        if sec:
            flush()
            section, heading = sec, ""
            continue
        if section not in ("experience", "projects"):
            continue
        if is_md:
            if line.startswith("#"):
                flush()
                heading = line.lstrip("# ").strip()
            elif line.startswith(("- ", "* ", "• ")):
                flush()
                buf.append(line[2:])
            elif buf:
                buf.append(line)  # wrapped bullet
            else:
                flush()
                heading = line
            continue
        # Plain text / PDF: a bullet starts with a capitalised past-tense verb; others are headings or wraps.
        starts_bullet = bool(re.match(r"^[•\-*]?\s*[A-Z][a-z]+(ed|t|ilt|ped|led|ned)\b", line))
        looks_heading = bool(re.search(r"(19|20)\d\d|Remote|Intern|Engineer|Scientist|Developer|Analyst", line)) \
            and not starts_bullet and len(line) < 110
        if looks_heading and not buf:
            heading = line
        elif looks_heading and buf and not line[0].islower():
            flush()
            heading = line
        elif starts_bullet:
            flush()
            buf.append(line)
        elif buf:
            buf.append(line)
        else:
            heading = line
    flush()
    return bullets


def load_resume(path: str | Path, extra_skills: dict | None = None) -> Resume:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Resume not found at {p}. Set profile.resume_file in config.yaml.")
    text = read_text(p)
    return Resume(text=text, bullets=parse_bullets(text), skills=extract_skills(text, extra_skills), path=str(p))
