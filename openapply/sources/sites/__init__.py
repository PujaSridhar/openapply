"""Big companies' own career sites.

Some large employers don't use a shared job board. Their careers page loads its
listings from the company's own JSON endpoint, and an adapter here reads that
endpoint the same way the page does: no sign-in, a low request rate and an honest
user agent. If a site blocks the tool or only works with scripts or a token, it
is listed in NOT_SUPPORTED instead, and nobody should try to get round that.

Config:
    sources:
      sites: [amazon, microsoft, qualcomm, adobe]          # names from SITES below
      # or a site on a known platform that isn't listed yet:
      #  - {type: eightfold, host: careers.example.com, domain: example.com, name: Example}

Adding a company (contributors):
  * If it runs Workday, add it to WORKDAY_SITES (host, tenant, site from its careers URL).
  * If it runs Eightfold (URLs like /careers?domain=...), add it to EIGHTFOLD_SITES.
  * Otherwise write a module like amazon.py with parse(payload) -> list[Job] and
    fetch(session, prefilter, search_terms, countries) -> list[Job], test parse() on a
    saved sample in tests/fixtures/, and register it in SITES.
"""

from __future__ import annotations

from .. import workday
from . import amazon, eightfold

# name -> (platform, settings). Hosts come from each company's public careers page.
WORKDAY_SITES = {
    "adobe": {"host": "adobe.wd5.myworkdayjobs.com", "tenant": "adobe", "site": "external_experienced", "name": "Adobe"},
    "salesforce": {"host": "salesforce.wd12.myworkdayjobs.com", "tenant": "salesforce",
                   "site": "External_Career_Site", "name": "Salesforce"},
    "intel": {"host": "intel.wd1.myworkdayjobs.com", "tenant": "intel", "site": "External", "name": "Intel"},
    "nvidia": {"host": "nvidia.wd5.myworkdayjobs.com", "tenant": "nvidia", "site": "NVIDIAExternalCareerSite",
               "name": "NVIDIA"},
}
EIGHTFOLD_SITES = {
    "microsoft": {"host": "apply.careers.microsoft.com", "domain": "microsoft.com", "name": "Microsoft"},
    "qualcomm": {"host": "careers.qualcomm.com", "domain": "qualcomm.com", "name": "Qualcomm"},
}
OWN_SITES = {"amazon": amazon}

SITES = sorted([*WORKDAY_SITES, *EIGHTFOLD_SITES, *OWN_SITES])

# Sites we deliberately don't read, and why. Open these in your own browser.
NOT_SUPPORTED = {
    "google": "Google's careers page builds its list with scripts and has no public data feed",
    "apple": "Apple's job search needs a per-visit token from the page",
    "meta": "Meta's careers page loads jobs through a private API that needs page tokens",
}

LABELS = {**{k: v["name"] for k, v in WORKDAY_SITES.items()}, **{k: v["name"] for k, v in EIGHTFOLD_SITES.items()},
          "amazon": "Amazon"}


def resolve(entry) -> tuple[str, dict | None]:
    """A config entry -> (platform, settings). Raises ValueError for unknown or unsupported names."""
    if isinstance(entry, dict):
        kind = entry.get("type")
        if kind == "eightfold" and {"host", "domain"} <= set(entry):
            return "eightfold", entry
        if kind == "workday" and {"host", "tenant", "site"} <= set(entry):
            return "workday", entry
        raise ValueError("custom site entries need type: eightfold (host, domain) or type: workday (host, tenant, site)")
    name = str(entry).strip().lower()
    if name in WORKDAY_SITES:
        return "workday", WORKDAY_SITES[name]
    if name in EIGHTFOLD_SITES:
        return "eightfold", EIGHTFOLD_SITES[name]
    if name in OWN_SITES:
        return name, None
    if name in NOT_SUPPORTED:
        raise ValueError(f"{name} isn't supported: {NOT_SUPPORTED[name]}")
    raise ValueError(f"no adapter for '{name}'. Known sites: {', '.join(SITES)}")


def label(entry) -> str:
    if isinstance(entry, dict):
        return entry.get("name") or entry.get("host") or "?"
    return LABELS.get(str(entry).lower(), str(entry))


def fetch(entry, session, prefilter=None, search_terms: list[str] | None = None,
          countries: list[str] | None = None) -> list:
    kind, settings = resolve(entry)
    if kind == "workday":
        return workday.fetch(settings, session, prefilter, search_terms=search_terms)
    if kind == "eightfold":
        return eightfold.fetch(settings, session, prefilter, search_terms, countries)
    return OWN_SITES[kind].fetch(session, prefilter, search_terms, countries)


def check(entry, session) -> int:
    """A light test that a site answers, for `openapply check-sources`."""
    kind, settings = resolve(entry)
    if kind == "workday":
        return len(workday.fetch(settings, session, lambda t: False, search_terms=[""]))
    if kind == "eightfold":
        return eightfold.count(settings, session)
    return len(OWN_SITES[kind].fetch(session, None, [""], [""]))
