"""Apply helper: open the application form, pre-fill what it safely can, hand over.

What it does:
- opens the job's application page in a real, visible browser
- fills text fields it can map with confidence (name, email, phone, links,
  location, your saved answers) and attaches your resume
- outlines what it filled in green and the required fields it left for you in orange

What it never does, by design:
- tick or untick any checkbox or radio button (consent, terms, attestations, EEO)
- answer demographic / EEO / disability / veteran questions
- type anything into fields about signatures, declarations, dates of birth or IDs
- create an account or sign in for you
- press Submit. You review, edit and submit yourself.

Needs: pip install "openapply[apply]" && playwright install chromium
"""

from __future__ import annotations

import json
import re
from pathlib import Path

FILL = "[fill in]"

# Labels we refuse to touch, whatever they look like.
NEVER = re.compile(
    r"gender|\bsex\b|pronoun|\brace\b|ethnic|hispanic|latin|veteran|disabilit|sexual orientation|transgender|lgbt|queer|"
    r"agree|consent|terms|privacy|acknowledg|\bi understand\b|certif|attest|declar|signature|sign here|e-?sign|"
    r"date of birth|birth ?date|\bdob\b|\bage\b|at least 1[89]|over (the age of )?1[89]|of legal age|"
    r"arbitration|ai policy|social security|\bssn\b|aadhaar|\bpan\b|passport|national id|"
    r"password|captcha|criminal|convict",
    re.I,
)

# label pattern -> key in profile/answers. Order matters: first match wins.
LABEL_RULES: list[tuple[str, str]] = [
    (r"\bfirst\s*name|given name|preferred first", "first_name"),
    (r"\blast\s*name|surname|family name", "last_name"),
    (r"^\s*(full\s*)?name\s*\*?\s*$|^your name|legal name", "name"),
    (r"e-?mail", "email"),
    (r"(phone|dial(l?ing)?|country) (country )?code|country/region phone code", "phone_country_code"),
    (r"^(?!.*(extension|\bext\b|device|\btype\b)).*(phone|mobile|contact number)", "phone"),
    (r"linkedin", "linkedin"),
    (r"github", "github"),
    (r"portfolio|personal (web)?site|^website|other website|blog", "website"),
    (r"cover letter", "cover_letter"),
    (r"why .*(company|us\b|join|work (here|at)|interested in (us|working))", "why_company"),
    (r"why .*(role|position|job|team)|interest(ed)? in (this|the) (role|position)", "why_role"),
    (r"sponsor", "needs_sponsorship"),
    (r"authori[sz]ed to work|work authori[sz]ation|legally (allowed|eligible|permitted)|right to work", "work_authorization"),
    (r"^\s*start date month|^\s*start month", "start_date_month"),  # a job on your resume, not when you can start
    (r"^\s*start date year|^\s*start year", "start_date_year"),
    (r"^\s*end date month|^\s*end month", "end_date_month"),
    (r"^\s*end date year|^\s*end year", "end_date_year"),
    (r"notice period|start date(?!\s*(month|year))|available to start|earliest .*start|when can you start", "notice_period"),
    (r"salary|compensation|\bctc\b|pay expectation|expected pay", "salary_expectation"),
    (r"^(?!.*\baddress\b).*relocat", "willing_to_relocate"),
    # Working from an office: filled only from your own facts.office_work, never guessed.
    (r"\b(in-?person|on-?site|onsite|hybrid|return to (the )?office|in (the|our|an|one of our) offices?|"
     r"from (the|our|an) office|days? (a|per) week (in|at|from))\b", "office_work"),  # not "the address... if you'd relocate"
    (r"hear about|how did you find|referr?al source|source of application", "how_did_you_hear"),
    (r"years of (relevant |professional )?experience|how many years", "years_experience"),
    (r"tell us about yourself|about you|introduce yourself|summary", "about_you"),
    (r"project", "project"),
    (r"current location|where are you (based|located)|^location|^city", "current_location"),
    (r"^\s*country( of residence|\s*/\s*region| or region)?\s*\*?\s*$|which country do you (live|reside)|country you (live|reside)", "country"),
    (r"current (company|employer)|^\s*(company|employer)( name)?\s*\*?\s*$|most recent (company|employer)", "current_company"),
    (r"current (job )?(title|role|position)|^\s*(job )?title\s*\*?\s*$|most recent (job )?title", "current_title"),
]


def map_label(label: str, field_type: str = "text") -> str | None:
    """Which saved value belongs in a field with this label? None = leave it for the person."""
    text = re.sub(r"\s+", " ", re.sub(r"[*✱]|\(required\)", " ", label or "")).strip()
    if not text or NEVER.search(text):
        return None
    if field_type in ("checkbox", "radio", "hidden", "submit", "button", "password", "date"):
        return None
    for pattern, key in LABEL_RULES:
        if re.search(pattern, text, re.I):
            return key
    return None


def values_for(profile: dict, answers: dict) -> dict[str, str]:
    vals = {k: str(v) for k, v in answers.items() if v and FILL not in str(v)}
    for key in ("first_name", "last_name", "name", "email", "phone", "linkedin", "github", "website",
                "current_company", "current_title"):
        if profile.get(key):
            vals[key] = str(profile[key])
    if profile.get("location") and "current_location" not in vals:
        vals["current_location"] = profile["location"]
    if profile.get("location") and "country" not in vals and "," in str(profile["location"]):
        vals["country"] = str(profile["location"]).rsplit(",", 1)[1].strip()  # "Bengaluru, India" -> "India"
    if vals.get("country"):
        vals.setdefault("phone_country_code", vals["country"])  # a picker's "India (+91)"
    return vals


def plan_fill(fields: list[dict], values: dict[str, str]) -> list[dict]:
    """Decide, for each scraped field, what to do. Pure function so it's testable without a browser."""
    plan = []
    for f in fields:
        ftype = (f.get("type") or "text").lower()
        label = f.get("label") or ""
        if ftype == "file":
            if re.search(r"resume|cv\b|curriculum", label, re.I) and not re.search(r"cover", label, re.I):
                plan.append({**f, "action": "upload_resume"})
            else:
                plan.append({**f, "action": "leave"})
            continue
        key = map_label(label, ftype)
        if key and key in values and not f.get("value"):
            if f.get("tag") == "select":
                plan.append({**f, "action": "select", "key": key, "value": values[key]})
            else:
                plan.append({**f, "action": "type", "key": key, "value": values[key]})
        else:
            plan.append({**f, "action": "leave"})
    return plan


_SCRAPE_JS = r"""
() => {
  const out = [];
  const els = document.querySelectorAll('input, textarea, select');
  let n = 0;
  for (const el of els) {
    const type = (el.getAttribute('type') || (el.tagName === 'TEXTAREA' ? 'textarea' : el.tagName.toLowerCase())).toLowerCase();
    if (['hidden','submit','button','image','reset'].includes(type)) continue;
    const style = window.getComputedStyle(el);
    if (type !== 'file' && (style.display === 'none' || style.visibility === 'hidden')) continue;
    let label = '';
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) label = l.innerText; }
    if (!label) { const l = el.closest('label'); if (l) label = l.innerText; }
    if (!label) label = el.getAttribute('aria-label') || '';
    if (!label) { const by = el.getAttribute('aria-labelledby'); if (by) { const l = document.getElementById(by.split(' ')[0]); if (l) label = l.innerText; } }
    if (!label) { const wrap = el.closest('.field, .application-question, .form-group, [class*="field"], [class*="question"]');
                  if (wrap) { const l = wrap.querySelector('label, .application-label, legend, .text'); if (l) label = l.innerText; } }
    if (!label) label = el.getAttribute('placeholder') || el.getAttribute('name') || '';
    const id = 'oa-' + (n++);
    el.setAttribute('data-openapply', id);
    out.push({ref: id, tag: el.tagName.toLowerCase(), type, label: label.trim().slice(0, 300),
              required: el.required || /\*/.test(label), value: (type === 'file') ? '' : (el.value || '')});
  }
  return out;
}
"""


def run_apply(apply_url: str, profile: dict, answers: dict, resume_path: Path | None, browser_dir: Path,
              log=print) -> list[dict]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:  # pragma: no cover
        raise RuntimeError('The apply helper needs Playwright: pip install "openapply[apply]" '
                           "&& playwright install chromium") from e
    values = values_for(profile, answers)
    browser_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(browser_dir), headless=False, viewport=None)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(apply_url, wait_until="domcontentloaded")
        page.wait_for_timeout(2500)
        # Lever and some Ashby pages show the form behind an "Apply" button; open it if present.
        for text in ("Apply for this job", "Apply now", "Apply"):
            btn = page.get_by_role("link", name=text)
            if btn.count() == 0:
                btn = page.get_by_role("button", name=text)
            if btn.count() > 0 and page.locator("form input").count() < 3:
                btn.first.click()
                page.wait_for_timeout(2000)
                break
        fields = page.evaluate(_SCRAPE_JS)
        plan = plan_fill(fields, values)
        for step in plan:
            loc = page.locator(f'[data-openapply="{step["ref"]}"]')
            try:
                if step["action"] == "type":
                    loc.fill(step["value"])
                    loc.evaluate("e => e.style.outline = '2px solid #2e9d5b'")
                elif step["action"] == "select":
                    options = loc.evaluate("e => Array.from(e.options).map(o => o.text)")
                    want = step["value"].strip().lower()
                    match = next((o for o in options if o.strip().lower() == want), None) or \
                        next((o for o in options if want.startswith(o.strip().lower()) and o.strip()), None)
                    if match:
                        loc.select_option(label=match)
                        loc.evaluate("e => e.style.outline = '2px solid #2e9d5b'")
                    else:
                        step["action"] = "leave"
                elif step["action"] == "upload_resume" and resume_path and resume_path.suffix.lower() in (".pdf", ".docx", ".doc"):
                    loc.set_input_files(str(resume_path))
                else:
                    step["action"] = "leave"
                if step["action"] == "leave" and step.get("required"):
                    loc.evaluate("e => e.style.outline = '2px solid #e8912d'")
            except Exception as e:  # a stubborn widget is left for the person
                step["action"] = "leave"
                step["error"] = str(e)[:100]
        filled = [s for s in plan if s["action"] != "leave"]
        left = [s for s in plan if s["action"] == "leave" and s.get("required")]
        log(f"\nFilled {len(filled)} fields (outlined green). {len(left)} required fields are yours (outlined orange):")
        for s in left:
            log(f"  - {s['label'][:90] or s['type']}")
        log("\nReview everything in the browser, fix what you want, tick any boxes that are yours to tick,"
            "\nand press Submit yourself. Close the browser window when you're done.")
        try:
            page.wait_for_event("close", timeout=0)
        except Exception:
            pass
        try:
            ctx.close()
        except Exception:
            pass
    return plan


def load_answers(kit_dir: Path | None) -> dict:
    if kit_dir and (kit_dir / "answers.json").exists():
        return json.loads((kit_dir / "answers.json").read_text(encoding="utf-8"))
    return {}
