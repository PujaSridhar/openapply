"""Job sources. Each module turns one public applicant-tracking-system (ATS) API into Job objects.

Every module exposes:
    parse(payload, ...) -> list[Job]        pure function, tested offline on fixtures
    fetch(entry, session, prefilter) -> list[Job]

`prefilter(title) -> bool` lets a source skip expensive per-job detail calls
for titles the user would never want.
"""

from . import ashby, greenhouse, lever, smartrecruiters, workday

REGISTRY = {
    "greenhouse": greenhouse,
    "lever": lever,
    "ashby": ashby,
    "smartrecruiters": smartrecruiters,
    "workday": workday,
}
