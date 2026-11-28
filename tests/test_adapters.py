import json

import httpx
import respx

from jobsearch.adapters.enterprise import Eightfold, OracleRC, Workday, parse_workday_posted
from jobsearch.adapters.simple import Ashby, Greenhouse, Lever
from jobsearch.util import PoliteClient


def client():
    return PoliteClient(delay=0)


@respx.mock
def test_greenhouse():
    respx.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs").respond(json={"jobs": [{
        "id": 1, "title": "Backend Engineer", "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
        "location": {"name": "Remote - US"}, "updated_at": "2025-01-02T00:00:00-05:00",
        "content": "&lt;p&gt;Build &amp;amp; ship&lt;/p&gt;", "departments": [{"name": "Eng"}]}]})
    [j] = Greenhouse().fetch_all({"token": "acme"}, client())
    assert (j.id, j.title, j.location, j.remote, j.department) == ("1", "Backend Engineer", "Remote - US", True, "Eng")
    assert j.description == "Build & ship"
    assert j.posted_at.year == 2025


@respx.mock
def test_lever_paginates():
    page1 = [{"id": f"id{i}", "text": f"Job {i}", "hostedUrl": f"https://jobs.lever.co/acme/id{i}",
              "categories": {"location": "NYC", "team": "Platform"}, "workplaceType": "onsite",
              "createdAt": 1700000000000} for i in range(250)]
    page2 = [{"id": "last", "text": "Last", "categories": {}, "workplaceType": "remote"}]
    route = respx.get("https://api.lever.co/v0/postings/acme")
    route.side_effect = [httpx.Response(200, json=page1), httpx.Response(200, json=page2)]
    jobs = Lever().fetch_all({"company": "acme", "eu": False}, client())
    assert len(jobs) == 251
    assert jobs[0].remote is False and jobs[-1].remote is True
    assert route.calls[1].request.url.params["skip"] == "250"


@respx.mock
def test_ashby_skips_unlisted():
    respx.get("https://api.ashbyhq.com/posting-api/job-board/acme").respond(json={"jobs": [
        {"id": "a", "title": "SWE", "location": "SF", "isRemote": False, "jobUrl": "u",
         "secondaryLocations": [{"location": "NYC"}], "compensation": {"compensationTierSummary": "$200K"}},
        {"id": "b", "title": "Hidden", "isListed": False},
    ]})
    [j] = Ashby().fetch_all({"org": "acme"}, client())
    assert j.location == "SF | NYC" and j.salary == "$200K"


@respx.mock
def test_workday_pagination_and_total_only_on_first_page():
    def page(offset, n, total):
        return {"total": total, "jobPostings": [
            {"title": f"T{offset + i}", "externalPath": f"/job/X/T_{offset + i}", "locationsText": "Remote",
             "postedOn": "Posted 3 Days Ago", "bulletFields": [f"R{offset + i}"]} for i in range(n)]}
    route = respx.post("https://acme.wd1.myworkdayjobs.com/wday/cxs/acme/Ext/jobs")
    route.side_effect = [httpx.Response(200, json=page(0, 20, 45)), httpx.Response(200, json=page(20, 20, 0)),
                         httpx.Response(200, json=page(40, 5, 0))]
    p = {"host": "acme.wd1.myworkdayjobs.com", "tenant": "acme", "site": "Ext"}
    jobs = Workday().fetch_all(p, client(), search_text="backend")
    assert len(jobs) == 45 and route.call_count == 3
    assert json.loads(route.calls[0].request.content)["searchText"] == "backend"
    assert jobs[0].url == "https://acme.wd1.myworkdayjobs.com/Ext/job/X/T_0"
    assert jobs[0].remote is True and jobs[0].posted_at is not None


def test_parse_workday_posted():
    assert parse_workday_posted("Posted 30+ Days Ago") is not None
    assert parse_workday_posted("Posted Today") is not None
    assert parse_workday_posted("whenever") is None


@respx.mock
def test_eightfold_advances_by_items_received():
    route = respx.get("https://careers.acme.com/api/apply/v2/jobs")
    route.side_effect = [
        httpx.Response(200, json={"count": 15, "positions": [{"id": i, "name": f"J{i}"} for i in range(10)]}),
        httpx.Response(200, json={"count": 15, "positions": [{"id": i, "name": f"J{i}"} for i in range(10, 15)]}),
    ]
    jobs = Eightfold().fetch_all({"host": "careers.acme.com", "domain": "acme.com"}, client())
    assert len(jobs) == 15
    assert route.calls[1].request.url.params["start"] == "10"


@respx.mock
def test_oracle():
    respx.get(url__startswith="https://h.oraclecloud.com/hcmRestApi/").respond(json={"items": [{
        "TotalJobsCount": 1, "requisitionList": [{"Id": "9", "Title": "SRE", "PrimaryLocation": "Austin, TX",
                                                  "WorkplaceType": "Hybrid", "PostedDate": "2025-03-01"}]}]})
    [j] = OracleRC().fetch_all({"host": "h.oraclecloud.com", "site": "CX_1"}, client())
    assert j.url.endswith("/sites/CX_1/job/9") and j.location == "Austin, TX"


@respx.mock
def test_polite_client_retries_rate_limit():
    route = respx.get("https://x.test/a")
    route.side_effect = [httpx.Response(429, headers={"Retry-After": "0"}), httpx.Response(200, json={"ok": 1})]
    c = PoliteClient(delay=0)
    assert c.get("https://x.test/a").json() == {"ok": 1} and route.call_count == 2


@respx.mock
def test_workday_rate_limited_midway_reports_total_for_incomplete_warning():
    def page(offset, total):
        return {"total": total, "jobPostings": [
            {"title": f"T{offset + i}", "externalPath": f"/job/X/T_{offset + i}", "locationsText": "Remote",
             "bulletFields": [f"R{offset + i}"]} for i in range(20)]}
    route = respx.post("https://acme.wd1.myworkdayjobs.com/wday/cxs/acme/Ext/jobs")
    route.side_effect = [httpx.Response(200, json=page(0, 60))] + [httpx.Response(429)] * 5
    p = {"host": "acme.wd1.myworkdayjobs.com", "tenant": "acme", "site": "Ext"}
    w = Workday()
    jobs = w.fetch_all(p, PoliteClient(delay=0, retries=2), )
    assert len(jobs) == 20 and w.last_total == 60
