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


US_TERMS = {"us", "usa", "u.s.", "united states", "america"}
US_STATE_NAMES = {
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware", "florida",
    "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine", "maryland",
    "massachusetts", "michigan", "minnesota", "mississippi", "missouri", "montana", "nebraska", "nevada",
    "new hampshire", "new jersey", "new mexico", "new york", "north carolina", "north dakota", "ohio",
    "oklahoma", "oregon", "pennsylvania", "rhode island", "south carolina", "south dakota", "tennessee",
    "texas", "utah", "vermont", "virginia", "washington", "west virginia", "wisconsin", "wyoming",
    "district of columbia",
}  # "georgia" omitted on purpose: also a country
US_STATE_ABBRS = set(
    "AL AK AZ AR CA CO CT DE FL HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK "
    "OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split())
US_CITIES = {
    "new york", "los angeles", "chicago", "houston", "phoenix", "philadelphia", "san antonio", "san diego",
    "dallas", "san jose", "austin", "jacksonville", "fort worth", "columbus", "charlotte", "san francisco",
    "indianapolis", "seattle", "denver", "boston", "el paso", "nashville", "detroit", "portland", "memphis",
    "oklahoma city", "las vegas", "louisville", "baltimore", "milwaukee", "albuquerque", "tucson", "fresno",
    "sacramento", "kansas city", "atlanta", "omaha", "raleigh", "miami", "minneapolis", "tampa", "new orleans",
    "cleveland", "pittsburgh", "cincinnati", "salt lake city", "st. louis", "saint louis", "orlando", "irvine",
    "santa clara", "sunnyvale", "mountain view", "palo alto", "cupertino", "redmond", "bellevue", "renton",
    "burbank", "glendale", "plano", "durham", "boulder", "cambridge", "menlo park", "redwood city", "san mateo",
    "santa monica", "culver city", "pasadena", "oakland", "boise", "richmond", "honolulu", "anchorage",
    "madison", "ann arbor", "dearborn", "san bruno", "fremont", "milpitas", "los gatos", "foster city",
    "bothell", "kirkland", "seattle", "chandler", "scottsdale", "tempe", "irving", "frisco", "mclean",
    "reston", "arlington", "brooklyn", "queens", "bronx", "stamford", "hoboken", "jersey city", "princeton",
}
NON_US = {
    "canada", "mexico", "united kingdom", "uk", "england", "scotland", "wales", "ireland", "germany", "france",
    "spain", "italy", "portugal", "netherlands", "belgium", "switzerland", "austria", "sweden", "norway",
    "denmark", "finland", "poland", "czech republic", "czechia", "romania", "hungary", "greece", "turkey",
    "israel", "uae", "united arab emirates", "saudi arabia", "egypt", "south africa", "nigeria", "kenya",
    "india", "china", "japan", "korea", "singapore", "malaysia", "thailand", "vietnam", "indonesia",
    "philippines", "taiwan", "hong kong", "australia", "new zealand", "brazil", "argentina", "chile",
    "colombia", "peru", "costa rica", "emea", "apac", "latam",
    "london", "toronto", "vancouver", "montreal", "ottawa", "calgary", "dublin", "paris", "berlin", "munich",
    "amsterdam", "madrid", "barcelona", "milan", "zurich", "stockholm", "copenhagen", "tel aviv", "bengaluru",
    "bangalore", "hyderabad", "mumbai", "pune", "chennai", "gurgaon", "gurugram", "noida", "delhi", "tokyo",
    "seoul", "shanghai", "beijing", "shenzhen", "sydney", "melbourne", "sao paulo", "mexico city", "warsaw",
    "krakow", "dubai", "manila", "kuala lumpur", "bangkok", "ho chi minh",
}


def us_status(location: str) -> bool | None:
    """True: recognisably US. False: recognisably elsewhere. None: can't tell (callers keep these)."""
    low = location.lower()
    if any(_has(low, t) for t in US_TERMS) or any(_has(low, s) for s in US_STATE_NAMES | US_CITIES):
        return True
    if any(_has(low, n) for n in NON_US):
        return False  # checked before 2-letter codes so "Toronto, ON, CA" is not read as California
    if any(m in US_STATE_ABBRS for m in re.findall(r"(?<![A-Za-z])[A-Z]{2}(?![A-Za-z])", location)):
        return True
    return None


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
        if _has(loc, w):  # whole words only: "us" must not match inside "austin"
            return True
        words = [x for x in re.split(r"[^a-z0-9.]+", w) if x and x != "remote"]
        if "remote" in w and not is_remote(job):
            continue
        if not words:
            return True  # plain "remote" and the job is remote
        rest = " ".join(words)
        if rest in US_TERMS:
            if us_status(job.location) is not False:  # US or unrecognised place: keep for the ranking step
                return True
            continue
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
