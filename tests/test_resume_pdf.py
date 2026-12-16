import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import openapply.resume_pdf as rp
from openapply.models import Job

RESUME = """# Alex Example
Pune, India | alex@example.com

## Skills
Languages: Python, Java, SQL, Go
Cloud & MLOps: AWS (Lambda, S3), Docker, Kubernetes

## Experience
### Engineer, Acme (2023 - 2025)
- Built a Java billing service handling 2M invoices a month
- Wrote the team's onboarding guide
- Shipped a PyTorch ranking model on Kubernetes that lifted clicks 12%

## Projects
### Recipe app
- Made a React recipe app with friends
### RAG search
- Built a RAG search over 40k documents with PyTorch embeddings and a vector database
"""

JOB = Job(source="x", source_id="1", company="Beta", title="ML Engineer",
          url="https://example.com/j/1", description="PyTorch, Kubernetes, RAG and vector databases.")


def doc():
    return rp.parse(RESUME)


def test_parse_and_back_keeps_every_line():
    d = doc()
    assert d.name == "Alex Example" and d.header == ["Pune, India | alex@example.com"]
    assert [s.title for s in d.sections] == ["Skills", "Experience", "Projects"]
    md = rp.to_markdown(d)
    for line in RESUME.splitlines():
        if line.strip():
            assert line.strip() in md


def test_tailor_only_reorders_your_own_lines():
    d = doc()
    t, changes = rp.tailor(d, JOB)
    exp = t.sections[1].entries[0].bullets
    assert exp[0].startswith("Built a Java")  # the first bullet stays first: later ones may lean on it
    assert exp[1].startswith("Shipped a PyTorch")  # then the matching bullet
    assert [e.heading for e in t.sections[2].entries] == ["RAG search", "Recipe app"]
    assert t.sections[0].entries[0].lines[1].startswith("Cloud & MLOps: Kubernetes")
    assert "AWS (Lambda, S3)" in t.sections[0].entries[0].lines[1]  # brackets kept whole
    assert rp.only_your_words(t, d) == []
    assert any("projects" in c for c in changes)


def test_reword_mode_uses_only_checked_rewordings():
    d = doc()
    mine = "Built a Java billing service handling 2M invoices a month"
    t, changes = rp.tailor(d, JOB, rewordings={mine: "Built a Java service billing 2M invoices a month"})
    assert "Built a Java service billing 2M invoices a month" in t.sections[1].entries[0].bullets
    assert rp.only_your_words(t, d, {mine: "Built a Java service billing 2M invoices a month"}) == []
    assert rp.only_your_words(t, d) != []  # without the checked list, that line isn't yours
    assert any("reworded" in c for c in changes)


def write_resume(tmp_path):
    p = tmp_path / "resume.md"
    p.write_text(RESUME, encoding="utf-8")
    return p


def fake_draw(html_path, pdf, max_pages=0):
    assert "<h1>Alex Example</h1>" in Path(html_path).read_text()
    pdf.write_bytes(b"%PDF-1.4 fake")


def test_build_writes_the_files(tmp_path, monkeypatch):
    monkeypatch.setattr(rp, "readable_problem", lambda pdf, name: None)
    pdf, changes = rp.build(write_resume(tmp_path), JOB, tmp_path / "kit" / "resume", draw=fake_draw)
    assert pdf.name == "Alex_Example_Resume.pdf" and pdf.exists()
    assert (pdf.parent / "resume.md").read_text().count("\n- ") == RESUME.count("\n- ")
    assert (pdf.parent / "changes.txt").exists()


def test_build_refuses_a_pdf_resume_and_unreadable_output(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        rp.build(tmp_path / "resume.docx", JOB, tmp_path / "out", draw=fake_draw)
    monkeypatch.setattr(rp, "readable_problem", lambda pdf, name: "the PDF's text couldn't be read back")
    with pytest.raises(RuntimeError):
        rp.build(write_resume(tmp_path), JOB, tmp_path / "out", draw=fake_draw)
    assert not (tmp_path / "out" / "Alex_Example_Resume.pdf").exists()


def cfg(mode="reorder"):
    return SimpleNamespace(agent={"tailored_resume": mode}, profile={"name": "Alex Example"}, search={})


def test_tailored_for_makes_it_once_and_falls_back_quietly(tmp_path, monkeypatch):
    monkeypatch.setattr(rp, "readable_problem", lambda pdf, name: None)
    monkeypatch.setattr(rp, "print_pdf", fake_draw)
    calls = []
    real_build = rp.build

    def counting(*a, **kw):
        calls.append(1)
        return real_build(*a, **kw, draw=fake_draw)
    monkeypatch.setattr(rp, "build", counting)
    resume, kit, logs = write_resume(tmp_path), tmp_path / "kit", []
    kit.mkdir()
    assert rp.tailored_for(kit, resume, JOB, cfg("off")) is None
    pdf = rp.tailored_for(kit, resume, JOB, cfg(), log=logs.append)
    assert pdf and pdf.exists() and "made a resume for this job" in logs[0]
    assert rp.tailored_for(kit, resume, JOB, cfg(), log=logs.append) == pdf and len(calls) == 1  # reused

    def broken(*a, **kw):
        raise RuntimeError("couldn't make the PDF: no browser")
    monkeypatch.setattr(rp, "build", broken)
    (kit / "resume" / pdf.name).unlink()
    assert rp.tailored_for(kit, resume, JOB, cfg(), log=logs.append) is None
    assert "using your own" in logs[-1]


def test_kit_keeps_its_checked_rewordings(tmp_path):
    from openapply.tailor import Kit, write_kit
    kit = Kit(job=JOB, score=None, rewordings={"mine": "checked"})
    out = write_kit(kit, tmp_path)
    assert json.loads((out / "rewordings.json").read_text()) == {"mine": "checked"}


# The same resume as text copied out of a PDF: no "#" marks, wrapped lines, "•" bullets.
PLAIN = """Alex Example
Pune, India | alex@example.com | https://github.com/alex-example-with-a-very-long-handle-here
SKILLS
Languages: Python, Java, SQL, Go
Cloud & MLOps: AWS (Lambda, S3), Docker, Kubernetes
EXPERIENCE
Engineer, Acme (2023 - 2025)
• Built a Java billing service handling 2M invoices a month for the finance team and its
auditors.
• Shipped a PyTorch ranking model on Kubernetes that lifted clicks 12% across the non-
technical storefront.
PROJECTS
Recipe app
• Made a React recipe app with friends.
RAG search
• Built a RAG search over 40k documents with PyTorch embeddings and a vector database for
(internal) teams.
"""


def test_plain_text_resume_from_a_pdf_is_read_into_sections():
    d = rp.read_resume(PLAIN)
    assert d.name == "Alex Example" and len(d.header) == 1
    assert [s.title for s in d.sections] == ["Skills", "Experience", "Projects"]
    skills, exp, proj = d.sections
    assert skills.entries[0].lines[1] == "Cloud & MLOps: AWS (Lambda, S3), Docker, Kubernetes"
    assert exp.entries[0].heading == "Engineer, Acme (2023 - 2025)"
    assert exp.entries[0].bullets[0].endswith("for the finance team and its auditors.")
    assert "non-technical storefront" in exp.entries[0].bullets[1]
    assert [e.heading for e in proj.entries] == ["Recipe app", "RAG search"]
    assert proj.entries[1].bullets[0].endswith("for (internal) teams.")
    mine = [d.name] + d.header + [x for s in d.sections for e in s.entries for x in [e.heading] + e.lines + e.bullets]
    plain = PLAIN.replace("-\n", "-").replace("\u2022", "").split()
    assert sorted(" ".join(mine + [s.title.upper() for s in d.sections]).split()) == sorted(plain)  # nothing added or lost


def test_build_works_from_a_plain_text_resume(tmp_path, monkeypatch):
    monkeypatch.setattr(rp, "readable_problem", lambda pdf, name: None)
    (tmp_path / "resume.md").write_text(PLAIN)
    pdf, changes = rp.build(tmp_path / "resume.md", JOB, tmp_path / "out", draw=fake_draw)
    assert pdf.exists() and "plain text" in changes[0]
    (tmp_path / "bare.md").write_text("Just a name\nand a line\n")
    with pytest.raises(ValueError, match="## Experience"):
        rp.build(tmp_path / "bare.md", JOB, tmp_path / "out2", draw=fake_draw)


LATEX_STYLE = """# Alex Example
Pune, India | alex@example.com

## Technical Skills
**Languages:** Python, Java, SQL, Go

## Work Experience

### Engineer | 2023 – 2025
Acme | *Pune, India*
- Built a Java billing service handling 2M invoices a month
- Used it to cut month-end close from ~5 days to 2
- Shipped a PyTorch ranking model on Kubernetes that lifted clicks 12%

## Projects

### **RAG search:** a search tool | github/rag
- Built a RAG search over 40k documents with PyTorch embeddings
"""


def test_latex_style_rows_bold_labels_and_layout():
    d = rp.parse(LATEX_STYLE)
    t, changes = rp.tailor(d, JOB)
    assert t.sections[0].entries[0].lines[0] == "**Languages:** Python, Go, Java, SQL" or \
        t.sections[0].entries[0].lines[0].startswith("**Languages:** ")
    assert rp.only_your_words(t, d) == []
    assert t.sections[1].entries[0].bullets[0].startswith("Built a Java")  # first bullet stays first
    page = rp.to_html(t, "A4")
    assert "size: A4" in page and "font-family: \"CMU Serif\"" in page and "data:font/woff2;base64," in page
    assert "<span class='l plain'>Engineer</span><span class='r'>2023 – 2025</span>" in page
    assert "<span class='l'>Acme</span><span class='r'><em>Pune, India</em></span>" in page
    assert "<strong>RAG search:</strong> a search tool</span><span class='r'>github/rag</span>" in page
    assert "<span class='tilde'>~</span>5 days" in page
    assert any("under Engineer" in c for c in changes)


def test_copy_matches_your_own_pdf_size_and_page_count(tmp_path, monkeypatch):
    from pypdf import PdfWriter
    own = tmp_path / "mine.pdf"
    w = PdfWriter()
    w.add_blank_page(width=595.3, height=841.9)
    w.write(str(own))
    assert rp.page_size_of(own) == "A4" and rp.page_count(own) == 1
    monkeypatch.setattr(rp, "readable_problem", lambda pdf, name: None)
    seen = {}

    def draw(html_path, pdf, max_pages=0):
        seen["page"], seen["max"] = Path(html_path).read_text(), max_pages
        pdf.write_bytes(b"%PDF-1.4 fake")

    (tmp_path / "r.md").write_text(LATEX_STYLE)
    rp.build(tmp_path / "r.md", JOB, tmp_path / "out", like=own, draw=draw)
    assert "size: A4" in seen["page"] and seen["max"] == 1
