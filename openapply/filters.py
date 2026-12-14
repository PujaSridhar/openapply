"""Hard filters: the things that make a job a no, whatever the score.

This is where most auto-apply tools go wrong (location filters ignored, senior
roles sent to new grads, citizenship-only roles sent to visa holders). Every
rule here explains itself, so a skipped job always says why.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .models import Job, norm

US_STATES = (
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH "
    "OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC"
).split()
US_CITIES = ["san francisco", "new york", "nyc", "seattle", "austin", "boston", "los angeles", "chicago",
             "mountain view", "palo alto", "menlo park", "san jose", "sunnyvale", "santa clara", "redwood city",
             "denver", "atlanta", "washington dc", "pittsburgh", "san diego", "bay area", "sf bay area"]

COUNTRY_ALIASES = {
    "united states": ["united states", "usa", "u.s.", "u.s.a.", "us", "united states of america", "america"],
    "india": ["india", "ind"],
    "united kingdom": ["united kingdom", "uk", "u.k.", "england", "great britain"],
    "canada": ["canada"],
    "germany": ["germany", "deutschland"],
    "singapore": ["singapore"],
    "netherlands": ["netherlands"],
    "ireland": ["ireland"],
    "australia": ["australia"],
    "united arab emirates": ["united arab emirates", "uae", "dubai", "abu dhabi"],
}
COUNTRY_CITIES = {
    "united states": US_CITIES,
    "india": ["bengaluru", "bangalore", "hyderabad", "pune", "mumbai", "chennai", "delhi", "new delhi", "gurgaon",
              "gurugram", "noida", "kolkata", "ahmedabad", "kochi", "jaipur", "coimbatore", "mysore", "mysuru",
              "thiruvananthapuram", "trivandrum", "indore", "chandigarh"],
    "united kingdom": ["london", "manchester", "cambridge", "edinburgh"],
    "canada": ["toronto", "vancouver", "montreal", "waterloo"],
    "germany": ["berlin", "munich", "hamburg"],
}

CITIZENSHIP_PATTERNS = [
    r"\bu\.?s\.? citizens?(hip)?\b(?! or (green card|permanent))",
    r"must be a (united states|u\.?s\.?) citizen",
    r"\b(active|current|secret|top secret|ts/sci|ts\s*/\s*sci) (security )?clearance\b",
    r"\bsecurity clearance (is )?required\b",
    r"\bability to obtain (a )?(security )?clearance\b",
    r"\bitar\b",
    r"\bexport control(s|led)? (regulations|laws)\b.{0,80}\b(u\.?s\.? person|citizen)",
    r"\bu\.?s\.? persons?\b",
]
NO_SPONSOR_PATTERNS = [
    r"(unable|not able|cannot|can ?not|will not|won't|do not|does not|don't) (to )?(provide |offer )?(visa )?sponsor",
    r"no (visa )?sponsorship",
    r"sponsorship (is )?not (available|offered|provided)",
    r"without (the need for )?(current or future )?(visa )?sponsorship",
    r"not (eligible|available) for (visa )?sponsorship",
]
SPONSOR_PATTERNS = [
    r"(we|will|can|able to|happy to) (provide |offer )?(visa )?sponsor",
    r"visa sponsorship (is )?(available|provided|offered)",
    r"sponsorship available",
    r"\bh-?1b sponsorship\b(?! (is )?not)",
]
ENTRY_LEVEL_PATTERNS = [r"new grad", r"new graduate", r"recent grad", r"entry[- ]level", r"early[- ]career",
                        r"university grad", r"0\s*[-–to]+\s*[12]\s*(\+\s*)?years?", r"junior", r"graduate (engineer|program)",
                        r"campus hire", r"fresher", r"class of 202\d"]

# Phrases that point to an experienced hire when a posting gives no number of years.
SENIOR_SIGNALS = [r"(demonstrated|proven|strong) track record", r"extensive (hands-on |professional )?experience",
                  r"substantial (personal contributions|experience)", r"deep (expertise|experience)", r"\bseasoned\b",
                  r"mentor(ing)? (junior|other) engineers", r"\b(lead|led|leading) (a |small )?teams?\b",
                  r"technical leadership", r"significant (industry |professional )?experience"]


@dataclass
class LocationVerdict:
    ok: bool
    label: str  # human text: "Bengaluru, India", "Remote (India)"...
    preferred_city: bool = False
    country: str | None = None
    remote: bool = False
    unknown: bool = False
    relocating: bool = False  # in your country but outside your preferred cities


@dataclass
class FilterResult:
    blockers: list[str] = field(default_factory=list)
    concerns: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    location: LocationVerdict | None = None
    years_required: int | None = None
    entry_level: bool = False
    senior_hint: str | None = None  # e.g. "demonstrated track record" when no years are stated
    title_rank: int | None = None  # index into titles_include, lower is more wanted

    @property
    def passed(self) -> bool:
        return not self.blockers


def _has(word: str, text: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", text) is not None


def countries_in(location: str) -> set[str]:
    raw = location or ""
    text = raw.lower()
    found = set()
    for country, aliases in COUNTRY_ALIASES.items():
        for a in aliases:
            if a in ("us", "ind"):
                # short codes only count in capitals ("Remote - US", "Austin, TX, US")
                if re.search(rf"(?<![A-Za-z]){a.upper()}(?![A-Za-z])", raw):
                    found.add(country)
            elif _has(a, text):
                found.add(country)
    for country, cities in COUNTRY_CITIES.items():
        if any(_has(c, text) for c in cities):
            found.add(country)
    if re.search(r",\s*(" + "|".join(US_STATES) + r")\b", raw):
        found.add("united states")
    return found


def _canon_country(name: str) -> str:
    n = name.lower().strip()
    for country, aliases in COUNTRY_ALIASES.items():
        if n == country or n in aliases:
            return country
    return n


def _rank(v: LocationVerdict) -> int:
    """How good a fit a location is: your city > remote > anywhere in the country > a move > unclear."""
    if v.unknown:
        return 0
    if v.preferred_city:
        return 4
    if v.remote:
        return 3
    return 1 if v.relocating else 2


def judge_location(job: Job, wanted: list[dict]) -> LocationVerdict:
    """Does any of the job's locations fit any location the user wants? Picks the best fit."""
    if not wanted:
        return LocationVerdict(True, job.location_text)
    locs = job.locations or (["Remote"] if job.remote else [])
    if not locs:
        return LocationVerdict(True, "Location not stated", unknown=True)
    options: list[LocationVerdict] = []
    for loc in locs:
        low = loc.lower()
        is_remote = "remote" in low or (job.remote and len(locs) == 1)
        found = countries_in(loc)
        for w in wanted:
            country = _canon_country(w["country"])
            # Countries we have no table for still match when the posting names them.
            countries = found or ({country} if _has(country, low) else set())
            if countries and country not in countries:
                continue
            cities = [c.lower() for c in w.get("cities") or []]
            in_city = bool(cities) and any(_has(c, low) for c in cities)
            if in_city:
                options.append(LocationVerdict(True, loc, preferred_city=True, country=country, remote=is_remote))
            elif not countries:
                # "Remote" with no country, or a city we don't know.
                if is_remote and w.get("remote_ok", True):
                    options.append(LocationVerdict(True, f"{loc} (country not stated)", remote=True, unknown=True))
            elif is_remote:
                if w.get("remote_ok", True):
                    options.append(LocationVerdict(True, f"Remote ({w['country']})", country=country, remote=True))
            elif not cities:
                options.append(LocationVerdict(True, loc, country=country))
            elif w.get("relocate", True):
                options.append(LocationVerdict(True, loc, country=country, relocating=True))
    return max(options, key=_rank) if options else LocationVerdict(False, job.location_text)


def years_required(description: str) -> int | None:
    """Smallest 'N years' a posting requires (ignoring nice-to-have sections)."""
    text = (description or "").lower()
    for marker in ("nice to have", "nice-to-have", "bonus points", "preferred qualifications", "good to have"):
        i = text.find(marker)
        if i != -1:
            text = text[:i]
    pattern = re.compile(
        r"(?:at least|minimum of|min\.?|over)?\s*(\d{1,2})\s*(?:\+|plus)?\s*(?:(?:-|–|to)\s*(\d{1,2})\s*)?\+?\s*"
        r"(?:years?|yrs?)(?:'|’)?\s*(?:of\s+)?(?:[a-z/+#.,-]+\s+){0,6}?(?:experience|exp\b|industry|professional|work)"
    )
    mins = []
    for m in pattern.finditer(text):
        low = int(m.group(1))
        if low <= 20:
            mins.append(low)
    return max(mins) if mins else None


def hours_old(posted_at: str, now: datetime | None = None) -> float | None:
    """Hours since a posting went up, or None when the board gives no usable date."""
    if not posted_at:
        return None
    try:
        dt = datetime.fromisoformat(posted_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return max(0.0, (now - dt).total_seconds() / 3600)


def _days_old(posted_at: str, now: datetime | None = None) -> int | None:
    if not posted_at:
        return None
    try:
        dt = datetime.fromisoformat(posted_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return max(0, (now - dt).days)


def apply_filters(job: Job, search: dict, years_experience: float = 0, now: datetime | None = None) -> FilterResult:
    r = FilterResult()
    title = norm(job.title)
    desc = (job.description or "").lower()

    # company
    if any(norm(c) == norm(job.company) for c in search.get("exclude_companies") or []):
        r.blockers.append(f"{job.company} is on your exclude list")

    # title
    includes = [norm(t) for t in search.get("titles_include") or []]
    if includes:
        hits = [i for i, t in enumerate(includes) if t and t in title]
        if hits:
            r.title_rank = min(hits)
        else:
            r.blockers.append("Title isn't one of your target roles")
    for word in search.get("titles_exclude") or []:
        w = norm(word)
        if w and _has(w, title):
            r.blockers.append(f"Title has '{word}', which you excluded")
            break

    # location
    v = judge_location(job, search.get("locations") or [])
    r.location = v
    if not v.ok:
        r.blockers.append(f"Location ({job.location_text}) isn't one you're looking in")
    elif v.unknown:
        r.concerns.append(f"Location is unclear: {v.label}")

    # experience level
    r.entry_level = any(re.search(p, title + " " + desc) for p in ENTRY_LEVEL_PATTERNS)
    yrs = years_required(job.description)
    r.years_required = yrs
    limit = search.get("max_years_required")
    if yrs is not None and limit is not None and yrs > int(limit):
        r.blockers.append(f"Asks for {yrs}+ years of experience (your limit is {limit})")
    elif yrs is not None and yrs > years_experience + 1:
        r.concerns.append(f"Asks for {yrs}+ years of experience")
    elif yrs is None and not r.entry_level:
        hint = next((m.group(0) for p in SENIOR_SIGNALS if (m := re.search(p, desc))), None)
        if hint:
            r.senior_hint = hint
            r.concerns.append(f"Gives no years, but asks for \"{hint}\", so it may want experienced hires")

    # citizenship and clearance
    if search.get("block_citizenship_required", False):
        for p in CITIZENSHIP_PATTERNS:
            m = re.search(p, desc)
            if m:
                r.blockers.append(f"Needs citizenship or a clearance (\"{m.group(0).strip()}\")")
                break

    # visa sponsorship, only where the user said they need it
    needs = {_canon_country(w["country"]) for w in search.get("locations") or [] if w.get("needs_sponsorship")}
    no = next((m for p in NO_SPONSOR_PATTERNS if (m := re.search(p, desc))), None)
    yes = next((m for p in SPONSOR_PATTERNS if (m := re.search(p, desc))), None)
    if needs and v.ok and v.country in needs:
        if no:
            r.blockers.append(f"Says it won't sponsor a visa (\"{no.group(0).strip()}\")")
        elif yes:
            r.reasons.append("Mentions visa sponsorship")
        else:
            r.concerns.append("Doesn't say whether it sponsors visas")
    elif no:
        r.concerns.append(f"Says it won't sponsor a visa (\"{no.group(0).strip()}\")")

    # freshness
    hours = hours_old(job.posted_at, now)
    max_age = search.get("max_age_days")
    if hours is not None and max_age and hours > int(max_age) * 24:
        age = int(hours // 24)
        r.blockers.append(f"Posted {age} day{'s' if age != 1 else ''} ago (older than your "
                          f"{'24-hour' if int(max_age) == 1 else str(max_age) + '-day'} limit)")
    return r
