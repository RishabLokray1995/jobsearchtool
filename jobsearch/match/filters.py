"""Cheap, deterministic hard filters applied before any LLM scoring.

Missing data never excludes a job (e.g. unknown posting date passes a recency filter),
except for remote="remote", which requires positive evidence of remote work.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from ..models import Criteria, Job

ALIASES = {
    "us": ["us", "usa", "u.s.", "united states", "america"],
    "usa": ["us", "usa", "u.s.", "united states"],
    "uk": ["uk", "united kingdom", "england", "london"],
    "sf": ["sf", "san francisco"],
    "bay area": ["bay area", "san francisco", "san jose", "palo alto", "mountain view", "sunnyvale",
                 "santa clara", "menlo park", "oakland", "redwood city", "cupertino", "san mateo"],
    "nyc": ["nyc", "new york"],
}


def _has(text: str, term: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(term.lower())}(?![a-z0-9])", text) is not None


def is_remote(job: Job) -> bool:
    return bool(job.remote) or "remote" in job.location.lower()


def location_ok(job: Job, wanted: list[str]) -> bool:
    if not wanted:
        return True
    loc = job.location.lower()
    if not loc and job.remote is None:
        return True  # unknown location: let the scorer decide
    for w in wanted:
        w = w.lower().strip()
        if w in loc:
            return True
        words = [x for x in re.split(r"[^a-z0-9.]+", w) if x and x != "remote"]
        if "remote" in w and not is_remote(job):
            continue
        if not words:
            return True  # plain "remote" and the job is remote
        rest = " ".join(words)
        if any(_has(loc, alias) for alias in ALIASES.get(rest, [rest])):
            return True
    return False


def passes(job: Job, c: Criteria, now: datetime | None = None) -> bool:
    title = job.title.lower()
    head = f"{title} {job.department.lower()}"
    if c.exclude_title and any(_has(title, k) for k in c.exclude_title):
        return False
    if c.keywords_any and not any(_has(head, k) for k in c.keywords_any):
        return False
    if c.keywords_all:
        blob = f"{head} {job.description.lower()}"
        if not all(_has(blob, k) for k in c.keywords_all):
            return False
    if not location_ok(job, c.locations):
        return False
    if c.remote == "remote" and not is_remote(job):
        return False
    if c.remote == "onsite" and job.remote is True:
        return False
    if c.remote == "hybrid" and job.remote is True and "hybrid" not in job.location.lower():
        return False
    if c.posted_within_days and job.posted_at:
        now = now or datetime.now(timezone.utc)
        posted = job.posted_at if job.posted_at.tzinfo else job.posted_at.replace(tzinfo=timezone.utc)
        if posted < now - timedelta(days=c.posted_within_days):
            return False
    return True


def apply_filters(jobs: list[Job], c: Criteria) -> list[Job]:
    return [j for j in jobs if passes(j, c)]


def dedupe(jobs: list[Job]) -> list[Job]:
    seen, out = set(), []
    for j in jobs:
        k = j.dedupe_key()
        if k not in seen:
            seen.add(k)
            out.append(j)
    return out
