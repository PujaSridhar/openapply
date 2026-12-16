"""A resume tailored to one job, as a PDF that application sites can read.

It starts from your own Markdown resume (profile/resume.md) and only rearranges it:
- in each job and project, the bullets that match the posting come first,
- the projects that match best come first,
- in each skills line, the skills the posting asks for come first.

Nothing is invented. In "reword" mode it also swaps in bullet rewordings from the job's kit,
and only ones that passed the honesty check (no number or skill that isn't on your resume).
Every line of the result is either your line or such a rewording.

The PDF is drawn by a headless Chromium in its own process (Playwright can't print to PDF
from the visible agent browser), so it is real text an applicant tracking system can read.
"""

from __future__ import annotations

import html
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .models import Job
from .skills import extract_skills

MODES = ("off", "reorder", "reword")


@dataclass
class Entry:
    heading: str = ""  # a "### Role, Company (dates)" line; "" for lines straight under a section
    lines: list[str] = field(default_factory=list)  # plain lines, in order
    bullets: list[str] = field(default_factory=list)


@dataclass
class Section:
    title: str
    entries: list[Entry] = field(default_factory=list)


@dataclass
class Doc:
    name: str = ""
    header: list[str] = field(default_factory=list)  # contact lines under the name
    sections: list[Section] = field(default_factory=list)


def parse(md: str) -> Doc:
    doc = Doc()
    section: Section | None = None
    entry: Entry | None = None
    for raw in md.replace("\r", "").split("\n"):
        line = raw.rstrip()
        s = line.strip()
        if not s:
            continue
        if s.startswith("# ") and not doc.name and section is None:
            doc.name = s[2:].strip()
        elif s.startswith("## "):
            section = Section(s[3:].strip())
            doc.sections.append(section)
            entry = None
        elif section is None:
            doc.header.append(s)
        elif s.startswith("### "):
            entry = Entry(heading=s[4:].strip())
            section.entries.append(entry)
        else:
            if entry is None:
                entry = Entry()
                section.entries.append(entry)
            if re.match(r"^[-*•]\s+", s):
                entry.bullets.append(re.sub(r"^[-*•]\s+", "", s))
            elif entry.bullets:  # a wrapped bullet line
                entry.bullets[-1] += " " + s
            else:
                entry.lines.append(s)
    return doc


# Section names a resume uses, so text copied out of a PDF (no "## " marks) can be read too.
SECTION_NAMES = re.compile(
    r"^(professional |career |executive )?(summary|profile|objective|about( me)?)"
    r"|^(work |professional |industry |relevant |research |volunteer |leadership )?(experience|employment( history)?)"
    r"|^(technical |core |key )?(skills|competencies|expertise)( (and|&) (tools|technologies|interests))?"
    r"|^(selected |academic |personal |key |side |notable )?projects"
    r"|^(education|academics?)( (and|&) (training|certifications?))?"
    r"|^(licenses (and|&) )?certifications?( (and|&) (awards|licenses|courses))?"
    r"|^(publications|patents|awards( (and|&) (honors|achievements))?|honors( (and|&) awards)?|achievements"
    r"|leadership( (and|&) activities)?|activities|interests|languages|volunteering|open source( contributions)?"
    r"|(relevant )?coursework|extracurriculars?( activities)?|research)$", re.I)
LABEL = re.compile(r"^[^:.]{2,40}:\s")  # "Languages: Python, ..." starts a new skills line
BULLET = re.compile(r"^\s*[-*\u2022\u25cf\u25aa\u25e6\u2023\u2219\u00b7\u2013\u27a2\u2043\uf0b7\uf0a7\uf076]\s*")


def _plain_heading(line: str) -> str | None:
    """'EXPERIENCE', 'Work Experience:' -> the section name; anything else -> None."""
    t = re.sub(r"\s+", " ", line.strip().rstrip(":").strip())
    if 2 < len(t) <= 45 and SECTION_NAMES.match(t):
        return t.title() if t.isupper() else t
    return None


def from_plain(text: str) -> str:
    """Resume text taken out of a PDF -> the Markdown that parse() reads. Only adds marks
    ('# ', '## ', '### ', '- ') and joins lines the PDF wrapped; every word stays yours."""
    lines = [re.sub(r"\s+", " ", l).strip() for l in text.replace("\r", "").split("\n")]
    lines = [l for l in lines if l]
    if not lines:
        return ""
    lengths = sorted(len(l) for l in lines)
    width = lengths[int(0.9 * (len(lengths) - 1))]  # the right margin; a long link can run past it

    def wrapped(prev: str, line: str) -> bool:
        """The line before ran to the margin: this line's first word wouldn't have fit on it."""
        first = line.split(" ", 1)[0]
        return len(prev) + 1 + len(first) > width
    out: list[str] = []
    name_done = section = False
    in_bullets = False  # the current entry has bullets
    prev = ""
    for line in lines:
        if not name_done:
            out.append(f"# {line}")
            name_done, prev = True, line
            continue
        title = _plain_heading(line)
        if title:
            out += ["", f"## {title}"]
            section, in_bullets, prev = True, False, line
            continue
        if not section:
            out.append(line)
            prev = line
            continue
        b = BULLET.match(line)
        body = line[b.end():].strip() if b else line
        if b and body:
            out.append(f"- {body}")
            in_bullets = True
        elif out[-1] and not out[-1].startswith("#") and not LABEL.match(line) and (
                line[:1].islower() or line[:1] in "([{%&+" or prev.endswith((",", "&", "-", "/", "("))
                or (wrapped(prev, line) and not prev.endswith((".", "!", "?")))):
            # the PDF wrapped this line; "non-" + "technical" joins back without a space
            out[-1] += body if prev.endswith("-") and not prev.endswith(" -") else " " + body
        elif in_bullets:
            out += ["", f"### {body}"]  # a new job or project after the last one's bullets
            in_bullets = False
        else:
            out.append(body)
        prev = line
    # a plain line right before a job's first bullet is that job's heading
    fixed: list[str] = []
    for i, l in enumerate(out):
        nxt = out[i + 1] if i + 1 < len(out) else ""
        if l and not l.startswith(("#", "- ")) and nxt.startswith("- ") and (not fixed or fixed[-1].startswith("## ") or fixed[-1] == ""):
            fixed += [f"### {l}"]
        else:
            fixed.append(l)
    return "\n".join(fixed) + "\n"


def read_resume(text: str) -> Doc:
    """Your resume.md as a Doc, whether it has Markdown headings or is plain text from a PDF."""
    doc = parse(text)
    if not doc.sections:
        doc = parse(from_plain(text))
    return doc


def to_markdown(doc: Doc) -> str:
    out = []
    if doc.name:
        out += [f"# {doc.name}"]
    out += doc.header
    for sec in doc.sections:
        out += ["", f"## {sec.title}"]
        for e in sec.entries:
            if e.heading:
                out += [f"### {e.heading}"]
            out += e.lines
            out += [f"- {b}" for b in e.bullets]
            if e.heading:
                out.append("")
    return "\n".join(out).strip() + "\n"


# ---- tailoring -----------------------------------------------------------------------

def _job_terms(job: Job, extra_skills: dict | None):
    text = f"{job.title}\n{job.description}"
    return extract_skills(text, extra_skills), set(re.findall(r"[a-z]{4,}", text.lower()))


def relevance(text: str, job_skills: set[str], job_words: set[str], extra_skills: dict | None = None) -> float:
    skills = extract_skills(text, extra_skills)
    words = set(re.findall(r"[a-z]{4,}", text.lower()))
    return 3 * len(skills & job_skills) + 0.15 * len(words & job_words) + (0.5 if re.search(r"\d", text) else 0)


def _plain(heading: str) -> str:
    """'**FinSight:** LLM work | github/finsight' -> 'FinSight: LLM work' for messages."""
    left = heading.split(" | ")[0]
    return re.sub(r"[*]", "", left.split(" (")[0]).strip()


def _stable_sort(items, key):
    return [x for _, _, x in sorted(((-key(x), i, x) for i, x in enumerate(items)), key=lambda t: (t[0], t[1]))]


def tailor(doc: Doc, job: Job, *, rewordings: dict[str, str] | None = None,
           extra_skills: dict | None = None) -> tuple[Doc, list[str]]:
    """The same resume, rearranged for this job. Returns it and a list of what changed."""
    skills, words = _job_terms(job, extra_skills)
    score = lambda t: relevance(t, skills, words, extra_skills)  # noqa: E731
    changes: list[str] = []
    reworded = 0
    out = Doc(doc.name, list(doc.header), [])
    for sec in doc.sections:
        kind = sec.title.lower()
        entries = []
        for e in sec.entries:
            bullets = list(e.bullets)
            if rewordings:
                new = [rewordings.get(b, b) for b in bullets]
                reworded += sum(1 for a, b in zip(bullets, new) if a != b)
                bullets = new
            # the first bullet says what the role or project was and later ones lean on it
            # ("Used it on..."), so it stays first; the rest go in order of match
            ordered = bullets[:1] + _stable_sort(bullets[1:], score)
            if ordered != bullets and e.heading:
                changes.append(f"put the bullets that match first under {_plain(e.heading)}")
            lines = list(e.lines)
            if "skill" in kind:
                lines = [_skills_line(l, skills, extra_skills) for l in lines]
            entries.append(Entry(e.heading, lines, ordered))
        if "project" in kind and len(entries) > 1:
            ordered = _stable_sort(entries, lambda e: max([score(b) for b in e.bullets] + [score(e.heading)]))
            if ordered != entries:
                changes.append("put the projects that match best first")
            entries = ordered
        if "skill" in kind and any(a.lines != b.lines for a, b in zip(entries, sec.entries)):
            changes.append("put the skills this job asks for first in each skills line")
        out.sections.append(Section(sec.title, entries))
    if reworded:
        changes.append(f"used {reworded} reworded bullet{'s' if reworded != 1 else ''} from the job's kit")
    return out, changes


def _skills_line(line: str, job_skills: set[str], extra_skills: dict | None) -> str:
    """'Languages: Python, SQL, Go' -> the posting's skills first, the rest in your order."""
    m = re.match(r"^(\**[^:]{1,40}:\**\s*)(.+)$", line)
    if not m:
        return line
    items = _split_items(m.group(2))
    if len(items) < 2:
        return line
    hit = [i for i in items if extract_skills(i, extra_skills) & job_skills]
    rest = [i for i in items if i not in hit]
    return m.group(1) + ", ".join(hit + rest)


def _split_items(text: str) -> list[str]:
    """Split on commas that aren't inside brackets: 'AWS (Lambda, S3), GCP' -> 2 items."""
    items, depth, cur = [], 0, ""
    for ch in text:
        depth += ch in "([{"
        depth -= ch in ")]}"
        if ch == "," and depth == 0:
            items.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        items.append(cur.strip())
    return items


def _skill_items(line: str) -> tuple[str, list[str]] | None:
    """'**Languages:** Python, SQL' -> ('**Languages:** ', ['Python', 'SQL']) sorted, to compare orders."""
    m = re.match(r"^(\**[^:]{1,40}:\**\s*)(.+)$", line)
    return (m.group(1).strip(), sorted(_split_items(m.group(2)))) if m else None


def only_your_words(tailored: Doc, original: Doc, rewordings: dict[str, str] | None = None) -> list[str]:
    """Every line of the tailored resume must be yours, a rewording that passed the check, or one of
    your skills lines with its items reordered. Returns lines that break that rule (should be none)."""
    allowed = set((rewordings or {}).values())
    mine = set(original.header)
    skills_items = []
    for sec in original.sections:
        for e in sec.entries:
            mine.add(e.heading)
            mine.update(e.lines)
            mine.update(e.bullets)
            skills_items += [_skill_items(l) for l in e.lines if _skill_items(l)]
    bad = []
    for sec in tailored.sections:
        for e in sec.entries:
            for item in [e.heading] + e.lines + e.bullets:
                if item in mine or item in allowed:
                    continue
                if _skill_items(item) and _skill_items(item) in skills_items:
                    continue
                bad.append(item)
    return bad


# ---- drawing ------------------------------------------------------------------------

CSS = """
%(fonts)s
@page { size: %(size)s; margin: 20pt 35pt 14pt 38pt; }
body { font-family: "CMU Serif", "Latin Modern Roman", "Computer Modern", "Times New Roman", serif;
       font-size: 10pt; line-height: 10.45pt; color: #000; margin: 0; word-spacing: -.6pt;
       font-kerning: normal; font-variant-ligatures: common-ligatures; }
.tilde { font-family: "Times New Roman", Times, serif; }
h1 { text-align: center; font-size: 20.5pt; line-height: 21pt; font-weight: 700; margin: 0; }
.contact { text-align: center; font-size: 8pt; line-height: 9.5pt; margin: 0 0 1pt; }
h2 { font-size: 12pt; line-height: 12.5pt; font-weight: 700; margin: 2.5pt 0 1.5pt; padding: 0 0 .5pt;
     border-bottom: .5pt solid #000; }
.row { display: flex; justify-content: space-between; align-items: baseline; gap: 10pt; margin: 0; }
.row .r { white-space: nowrap; text-align: right; }
.head { margin-top: 1pt; }
.head .l.plain { font-weight: 700; }
p { margin: 0; text-align: justify; }
ul { margin: 0 0 0 -2.4pt; padding-left: 12.3pt; list-style: none; }
li::before { content: "\\2022"; position: absolute; margin-left: -10.5pt; font-size: 8pt; }
li { margin: .5pt 0 0; text-align: justify; padding-left: 1pt; }
"""


def _inline(text: str) -> str:
    t = html.escape(text)
    t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)", r"<em>\1</em>", t)
    return t.replace("~", "<span class='tilde'>~</span>")  # CMU Serif draws ASCII ~ as a raised accent


def _fonts_css() -> str:
    """The CMU Serif files that ship with OpenApply, inlined so the PDF needs no network or installed font."""
    import base64
    folder = Path(__file__).parent / "data" / "fonts"
    css = []
    for weight in (500, 700):
        for style in ("roman", "italic"):
            f = folder / f"cmu-serif-{weight}-{style}.woff2"
            if f.exists():
                data = base64.b64encode(f.read_bytes()).decode()
                css.append(f'@font-face {{ font-family: "CMU Serif"; font-weight: {400 if weight == 500 else 700}; '
                           f'font-style: {"italic" if style == "italic" else "normal"}; '
                           f'src: url(data:font/woff2;base64,{data}) format("woff2"); }}')
    return "\n".join(css)


def _row(text: str, cls: str) -> str:
    """'Data Scientist | March 2026 – Present' -> the left part and, flush right, the part after the last ' | '."""
    left, _, right = text.rpartition(" | ") if " | " in text else (text, "", "")
    plain = "" if "**" in left else " plain"
    return (f"<div class='row {cls}'><span class='l{plain if cls == 'head' else ''}'>{_inline(left)}</span>"
            f"<span class='r'>{_inline(right)}</span></div>")


def to_html(doc: Doc, page_size: str = "Letter") -> str:
    """The resume laid out like a LaTeX one: centred name, ruled section titles, dates flush right."""
    out = ["<!DOCTYPE html><html><head><meta charset='utf-8'>",
           f"<title>{html.escape(doc.name or 'Resume')}</title>",
           f"<style>{CSS % {'size': page_size, 'fonts': _fonts_css()}}</style></head><body>"]
    if doc.name:
        out.append(f"<h1>{html.escape(doc.name)}</h1>")
    out += [f"<p class='contact'>{_inline(l)}</p>" for l in doc.header]
    for sec in doc.sections:
        out.append(f"<h2>{html.escape(sec.title)}</h2>")
        for e in sec.entries:
            lines = list(e.lines)
            if e.heading:
                out.append(_row(e.heading, "head"))
                if lines and " | " in lines[0]:  # the line under a role: company | place
                    out.append(_row(lines.pop(0), "sub"))
            out += [f"<p>{_inline(l)}</p>" for l in lines]
            if e.bullets:
                out.append("<ul>" + "".join(f"<li>{_inline(b)}</li>" for b in e.bullets) + "</ul>")
    out.append("</body></html>")
    return "\n".join(out)


def print_pdf(html_path: Path, pdf_path: Path, max_pages: int = 0, timeout: int = 120) -> None:
    """Draw the HTML into a PDF with headless Chromium, in a separate process. With max_pages, shrink
    the page a little (down to 88%) until it fits in that many pages, as your own PDF does."""
    r = subprocess.run([sys.executable, "-m", "openapply.resume_pdf", str(html_path), str(pdf_path), str(max_pages)],
                       capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0 or not pdf_path.exists():
        last = (r.stderr or r.stdout or "").strip().splitlines()[-1:] or ["unknown error"]
        raise RuntimeError(f"couldn't make the PDF: {last[0][:200]}")


def page_count(pdf: Path) -> int:
    try:
        from pypdf import PdfReader
        return len(PdfReader(str(pdf)).pages)
    except Exception:
        return 0


def page_size_of(pdf: Path) -> str:
    """'A4' or 'Letter' (or '<w>pt <h>pt'), read from your own PDF so the copy matches it."""
    try:
        from pypdf import PdfReader
        box = PdfReader(str(pdf)).pages[0].mediabox
        w, h = round(float(box.width)), round(float(box.height))
    except Exception:
        return "Letter"
    if abs(w - 595) <= 3 and abs(h - 842) <= 3:
        return "A4"
    if abs(w - 612) <= 3 and abs(h - 792) <= 3:
        return "Letter"
    return f"{w}pt {h}pt"


def _print_main(html_path: str, pdf_path: str, max_pages: int = 0) -> None:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        try:
            page = b.new_page()
            page.set_content(Path(html_path).read_text(encoding="utf-8"), wait_until="load")
            page.evaluate("document.fonts.ready.then(() => true)")
            for scale in (1.0, 0.97, 0.94, 0.91, 0.88):
                page.pdf(path=pdf_path, prefer_css_page_size=True, print_background=False, scale=scale)
                if not max_pages or page_count(Path(pdf_path)) in range(1, max_pages + 1):
                    break
        finally:
            b.close()


# ---- the whole step -------------------------------------------------------------------

def file_name(name: str) -> str:
    base = re.sub(r"[^A-Za-z0-9]+", "_", name or "").strip("_") or "Resume"
    return f"{base}_Resume.pdf"


def build(resume_md: Path, job: Job, out_dir: Path, *, mode: str = "reorder", name: str = "",
          extra_skills: dict | None = None, page_size: str = "auto", like: Path | None = None,
          draw=print_pdf) -> tuple[Path, list[str]]:
    """Write the tailored resume (.md, .html, .pdf) into out_dir. Returns the PDF and what changed.
    like: your own PDF of this resume; the copy uses its page size and fits in as many pages."""
    if mode not in MODES or mode == "off":
        raise ValueError(f"tailored resume mode must be reorder or reword, not {mode!r}")
    if resume_md.suffix.lower() not in (".md", ".txt", ".pdf"):
        raise ValueError(f"tailoring needs your resume as a PDF, .md or .txt file, not {resume_md.name}")
    if resume_md.suffix.lower() == ".pdf":
        from .resume import read_text
        text = read_text(resume_md)  # the PDF's own text; from_plain() finds its sections
    else:
        text = resume_md.read_text(encoding="utf-8")
    original = read_resume(text)
    plain = not parse(text).sections
    if not original.sections:
        raise ValueError(f"couldn't find sections like Experience or Projects in {resume_md}. "
                         "Put '## ' before each section name there (for example '## Experience') and try again")
    rewordings = None
    if mode == "reword" and (out_dir.parent / "rewordings.json").exists():
        rewordings = json.loads((out_dir.parent / "rewordings.json").read_text(encoding="utf-8"))
    tailored, changes = tailor(original, job, rewordings=rewordings, extra_skills=extra_skills)
    if plain:
        changes.insert(0, f"read {resume_md.name} as plain text from your PDF and worked out its sections and bullets")
    bad = only_your_words(tailored, original, rewordings)
    if bad:  # can't happen by construction; refuse rather than upload words you didn't write
        raise RuntimeError(f"the tailored resume had {len(bad)} line(s) not from your resume; kept your own PDF")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "resume.md").write_text(to_markdown(tailored), encoding="utf-8")
    html_path = out_dir / "resume.html"
    own = like if like and like.suffix.lower() == ".pdf" and like.exists() else (
        resume_md if resume_md.suffix.lower() == ".pdf" else None)
    if page_size.lower() == "auto":
        page_size = page_size_of(own) if own else "Letter"
    html_path.write_text(to_html(tailored, page_size), encoding="utf-8")
    pdf = out_dir / file_name(name or original.name)
    draw(html_path, pdf, max_pages=page_count(own) if own else 0)
    unreadable = readable_problem(pdf, tailored.name)
    if unreadable:
        pdf.unlink(missing_ok=True)
        raise RuntimeError(unreadable)
    (out_dir / "changes.txt").write_text("\n".join(changes) or "no changes: your resume already leads with "
                                         "what this job asks for", encoding="utf-8")
    return pdf, changes


def readable_problem(pdf: Path, name: str) -> str | None:
    """Application sites read the PDF's text, so check that the text is really there."""
    try:
        from pypdf import PdfReader
    except ImportError:
        return None  # can't check without pypdf; Chromium's PDFs are real text anyway
    try:
        text = " ".join(page.extract_text() or "" for page in PdfReader(str(pdf)).pages)
    except Exception as e:
        return f"the PDF couldn't be read back ({type(e).__name__})"
    want = (name or "").split()[0].lower() if name else ""
    if len(text.strip()) < 200 or (want and want not in text.lower()):
        return "the PDF's text couldn't be read back, so an application site couldn't read it either"
    return None


def tailored_for(kit_dir: Path | None, resume_md: Path, job: Job, cfg, log=print,
                 like: Path | None = None) -> Path | None:
    """The tailored PDF for this job, made if it's missing or older than your resume. None: use your own."""
    mode = str((cfg.agent.get("tailored_resume") if hasattr(cfg, "agent") else None) or "reorder").lower()
    if mode == "off" or not kit_dir:
        return None
    if mode not in MODES:
        log(f"  ! agent.tailored_resume should be off, reorder or reword (it's {mode!r}); using your own resume")
        return None
    out = kit_dir / "resume"
    name = str(cfg.profile.get("name") or "")
    pdf = out / file_name(name)
    try:
        newest = max(resume_md.stat().st_mtime, Path(__file__).stat().st_mtime)  # remade after an update
        if pdf.exists() and pdf.stat().st_mtime >= newest:
            return pdf
        pdf, changes = build(resume_md, job, out, mode=mode, name=name,
                             extra_skills=cfg.search.get("extra_skills"),
                             page_size=str(cfg.agent.get("resume_page_size") or "auto"), like=like)
        log("  made a resume for this job: " + ("; ".join(changes) if changes else "no reordering needed"))
        return pdf
    except Exception as e:
        log(f"  ! couldn't make a resume for this job ({str(e).splitlines()[0][:160]}); using your own")
        return None


if __name__ == "__main__":  # python -m openapply.resume_pdf in.html out.pdf [max_pages]
    _print_main(sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 0)
