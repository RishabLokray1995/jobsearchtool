import pytest

from jobsearch.adapters import match_url
from jobsearch.detect import detect, urls_from_html


@pytest.mark.parametrize("url,name,params", [
    ("https://boards.greenhouse.io/figma", "greenhouse", {"token": "figma"}),
    ("https://job-boards.greenhouse.io/anthropic/jobs/123", "greenhouse", {"token": "anthropic"}),
    ("https://boards.greenhouse.io/embed/job_board?for=acme&b=x", "greenhouse", {"token": "acme"}),
    ("https://boards-api.greenhouse.io/v1/boards/acme/jobs", "greenhouse", {"token": "acme"}),
    ("https://jobs.lever.co/palantir/abc-123", "lever", {"company": "palantir", "eu": False}),
    ("https://jobs.eu.lever.co/acme", "lever", {"company": "acme", "eu": True}),
    ("https://jobs.ashbyhq.com/openai/xyz", "ashby", {"org": "openai"}),
    ("https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/job/x_JR1", "workday",
     {"host": "nvidia.wd5.myworkdayjobs.com", "tenant": "nvidia", "site": "NVIDIAExternalCareerSite"}),
    ("https://ebay.wd5.myworkdayjobs.com/wday/cxs/ebay/apply/jobs", "workday",
     {"host": "ebay.wd5.myworkdayjobs.com", "tenant": "ebay", "site": "apply"}),
    ("https://wd3.myworkdaysite.com/en-US/recruiting/acme/External", "workday",
     {"host": "wd3.myworkdaysite.com", "tenant": "acme", "site": "External"}),
    ("https://jobs.smartrecruiters.com/BoschGroup/7440001", "smartrecruiters", {"company": "BoschGroup"}),
    ("https://apply.workable.com/acme/j/ABC123/", "workable", {"account": "acme"}),
    ("https://acme.recruitee.com/o/backend", "recruitee", {"company": "acme"}),
    ("https://acme.bamboohr.com/careers/12", "bamboohr", {"company": "acme"}),
    ("https://careers.acme.com/api/apply/v2/jobs?domain=acme.com&start=0", "eightfold",
     {"host": "careers.acme.com", "domain": "acme.com"}),
    ("https://eeho.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/requisitions", "oracle",
     {"host": "eeho.fa.us2.oraclecloud.com", "site": "CX_1"}),
])
def test_match_url(url, name, params):
    adapter, got = match_url(url)
    assert adapter.name == name
    assert got == params


@pytest.mark.parametrize("url", [
    "https://www.greenhouse.io/careers", "https://www.lever.co/", "https://example.com/jobs",
    "https://www.workable.com/pricing", "https://jobs.ashbyhq.com/",
])
def test_no_false_positives(url):
    assert match_url(url) is None


def test_urls_from_html_finds_embeds():
    html = """
    <iframe src="https://boards.greenhouse.io/embed/job_board?for=acme"></iframe>
    <script>Grnhse.Settings = {"boardToken": "acme2"}</script>
    <a href="/about">About</a>
    <script>var u = "https:\\/\\/jobs.lever.co\\/acme3";</script>
    """
    urls = urls_from_html(html, "https://acme.com/careers")
    assert "https://acme.com/about" in urls
    tokens = {p.get("token") or p.get("company") for _, p in detect(urls)}
    assert {"acme", "acme2", "acme3"} <= tokens


def test_detect_prefers_most_referenced_board():
    urls = ["https://jobs.lever.co/other"] + ["https://boards.greenhouse.io/main/jobs/%d" % i for i in range(3)]
    adapter, params = detect(urls)[0]
    assert (adapter.name, params) == ("greenhouse", {"token": "main"})
