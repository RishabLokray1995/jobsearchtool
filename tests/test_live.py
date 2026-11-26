"""Live smoke tests against real career sites. Run with:  pytest -m live -s"""
import pytest

from jobsearch.llm import LLM
from jobsearch.models import Criteria
from jobsearch.pipeline import Options, fetch_jobs

pytestmark = pytest.mark.live


@pytest.fixture(autouse=True)
def tmp_cache(tmp_path, monkeypatch):
    monkeypatch.setattr("jobsearch.recipes.CACHE", tmp_path / "recipes.json")


def fetch(url):
    return fetch_jobs(url, Criteria(), Options(log=print), LLM())


@pytest.mark.parametrize("url,tier", [
    ("https://job-boards.greenhouse.io/anthropic", "ats"),          # tier 1, direct
    ("https://jobs.lever.co/palantir", "ats"),
    ("https://www.figma.com/careers/", "ats"),                       # tier 1 via vanity page
    ("https://www.amazon.jobs/en/search?base_query=backend", "api"),  # tier 2, discovered API
    ("https://www.google.com/about/careers/applications/jobs/results?q=backend", "dom"),  # tier 3
])
def test_portal(url, tier):
    got = fetch(url)
    assert got.tier == tier
    assert len(got.jobs) >= 5
    assert all(j.title for j in got.jobs)
    assert sum(1 for j in got.jobs if j.url.startswith("http")) >= len(got.jobs) * 0.9
