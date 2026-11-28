"""Unit tests for browser helpers that need no live browser."""
from jobsearch.browser import is_tracker_url


def test_is_tracker_url():
    assert is_tracker_url("https://px.ads.linkedin.com/collect?v=2")
    assert is_tracker_url("https://www.reddit.com/r/all/top/")
    assert is_tracker_url("https://google-analytics.com/g/collect")
    assert is_tracker_url("https://tag.simpli.fi/sifitag.js")
    assert not is_tracker_url("https://www.disneycareers.com/en/search-jobs/software/391/1")
    assert not is_tracker_url("https://boards.greenhouse.io/cloudflare/jobs/8401112")
    assert not is_tracker_url("https://jobs.lever.co/palantir/abc-123")
