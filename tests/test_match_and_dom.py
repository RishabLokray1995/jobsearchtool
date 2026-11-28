import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jobsearch.discovery.dom_extract import anchor_to_job, group_anchors, href_shape, jobs_from_jsonld, shape_regex
from jobsearch.llm import extract_json
from jobsearch.match.filters import dedupe, passes
from jobsearch.match.scorer import score_jobs
from jobsearch.models import Criteria, Job
from jobsearch.util import parse_date

FIX = Path(__file__).parent / "fixtures"


def job(**kw):
    return Job(**{"id": "1", "title": "Senior Backend Engineer", "location": "San Jose, CA", **kw})


# ---------------------------------------------------------------- filters
def test_keywords_and_excludes():
    c = Criteria(keywords_any=["backend"], exclude_title=["manager", "intern"])
    assert passes(job(), c)
    assert not passes(job(title="Backend Engineering Manager"), c)
    assert not passes(job(title="Frontend Engineer"), c)
    assert not passes(job(title="Backend Intern"), c)
    assert passes(job(title="Software Engineer", department="Backend Platform"), c)


def test_word_boundaries():
    assert not passes(job(title="Internal Tools Engineer"), Criteria(keywords_any=["intern"]))
    assert passes(job(title="Internal Tools Engineer"), Criteria(exclude_title=["intern"]))


def test_locations_and_aliases():
    c = Criteria(locations=["Bay Area", "Remote - US"])
    assert passes(job(location="Sunnyvale, CA"), c)
    assert passes(job(location="Remote, United States", remote=True), c)
    assert not passes(job(location="Remote, Germany", remote=True), c)
    assert not passes(job(location="Austin, TX"), c)
    assert passes(job(location=""), c)  # unknown location kept for the scorer


def test_remote_mode_and_recency():
    now = datetime(2025, 6, 1, tzinfo=timezone.utc)
    assert not passes(job(remote=None), Criteria(remote="remote"))
    assert passes(job(location="Remote - US"), Criteria(remote="remote"))
    assert not passes(job(remote=True), Criteria(remote="onsite"))
    old = job(posted_at=now - timedelta(days=90))
    assert not passes(old, Criteria(posted_within_days=30), now=now)
    assert passes(job(posted_at=None), Criteria(posted_within_days=30), now=now)


def test_dedupe():
    assert len(dedupe([job(url="u"), job(id="2", url="u"), job(id="3", url="v")])) == 2


# ---------------------------------------------------------------- scorer (stub LLM)
class StubLLM:
    available = True
    fast_model = "stub"

    def json(self, system, user, **kw):
        import json as _j
        jobs = _j.loads(user.split("Jobs:\n", 1)[1])
        return {"scores": [{"id": j["id"], "score": 90 if "Backend" in j["title"] else 20, "reason": "r"} for j in jobs]}


def test_scorer_batches_and_sorts():
    jobs = [job(id=str(i), title="Backend Eng" if i % 2 else "Designer") for i in range(40)]
    out = score_jobs(jobs, Criteria(profile="backend"), StubLLM(), batch_size=7)
    assert all(j.score is not None for j in out)
    assert out[0].score == 90 and out[-1].score == 20


# ---------------------------------------------------------------- DOM / JSON-LD
def test_jsonld():
    html = (FIX / "jsonld_listing.html").read_text()
    blobs = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
    jobs = jobs_from_jsonld(blobs, "https://acme.com/careers", "acme.com")
    assert [j.title for j in jobs] == ["Platform Engineer", "Data Engineer"]
    assert jobs[0].location == "Denver, CO, US" and jobs[1].remote is True
    assert jobs[0].salary.startswith("150000-190000")


def test_href_shape_and_regex():
    shape = href_shape("https://acme.com/careers/jobs/4567/senior-backend-engineer?src=li")
    assert shape == "acme.com/careers/jobs/*/*"
    rx = re.compile(shape_regex(shape))
    assert rx.match("https://acme.com/careers/jobs/99/sre")
    assert not rx.match("https://acme.com/careers/teams")
    shape_q = href_shape("https://acme.com/job?jobId=12&x=1")
    assert re.match(shape_regex(shape_q), "https://acme.com/job?x=2&jobId=13")


def test_group_anchors_picks_job_links():
    anchors = [{"href": f"https://acme.com/jobs/{i}/role-{i}", "text": f"Software Engineer {i}", "card": ""}
               for i in range(8)]
    anchors += [{"href": f"https://acme.com/{p}", "text": p.title(), "card": ""} for p in ("about", "blog", "teams")]
    groups = group_anchors(anchors, "https://acme.com/careers")
    assert groups[0]["count"] == 8 and "jobs" in groups[0]["shape"]


def test_anchor_to_job_cleans_boilerplate():
    j = anchor_to_job({"href": "https://x/jobs/1", "text": "Learn more",
                       "card": "Staff SRE\nPlatform\nAustin, TX, USA\nLearn more"}, "x")
    assert (j.title, j.location) == ("Staff SRE", "Austin, TX, USA")


# ---------------------------------------------------------------- misc
def test_extract_json_variants():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('Sure! {"a": [1, 2]} hope that helps') == {"a": [1, 2]}
    assert extract_json("[1, 2]") == [1, 2]


def test_parse_date_formats():
    assert parse_date("November 20, 2025").day == 20
    assert parse_date("Nov 3rd, 2025").day == 3
    assert parse_date(1700000000000).year == 2023
    assert parse_date("2025-01-02T03:04:05Z").hour == 3
    assert parse_date("garbage") is None


def test_href_shape_wildcards_after_job_segment():
    # TalentBrew-style: /en/job/<city>/<title-slug>/<org>/<id> must group across cities and titles
    a = href_shape("https://www.careers.ford.com/en/job/dearborn/software-engineer/48560/1037")
    b = href_shape("https://www.careers.ford.com/en/job/palo-alto/staff-sre/48560/1099")
    assert a == b == "www.careers.ford.com/en/job/*/*/*/*"


def test_reported_total_from_page_text():
    from jobsearch.discovery.dom_extract import reported_total
    assert reported_total('SEARCH RESULTS.\n553 Results for "software engineer"') == 553
    assert reported_total("Showing 1-20 of 1,204 jobs") == 1204
    assert reported_total("42 open positions found") == 42
    assert reported_total("Join our 18,000 employees worldwide") is None


def test_us_filter_whole_words_and_known_cities():
    c = Criteria(locations=["US", "USA"])
    assert passes(job(location="Austin, TX"), c)  # "us" inside "austin" is not the reason
    assert passes(job(location="San Jose, CA"), c)
    assert passes(job(location="Salt Lake City, UT"), c)
    assert passes(job(location="Tulsa, OK"), c)  # unknown city, recognised state code
    assert passes(job(location="Somewhere Unrecognised"), c)  # can't tell: kept for ranking
    assert not passes(job(location="Toronto, ON, CA"), c)
    assert not passes(job(location="Bengaluru, India"), c)
    assert not passes(job(location="Munich, Germany"), c)
    # a plain wanted city is matched as a whole word, not a substring
    assert not passes(job(location="Austin, TX"), Criteria(locations=["Aust"]))
