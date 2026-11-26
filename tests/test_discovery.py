import json

from jobsearch.browser import Captured
from jobsearch.discovery.api_discovery import heuristic_recipe, llm_refine, rank_candidates
from jobsearch.discovery.replay import bump_page_size, map_item, replay
from jobsearch.models import Recipe

JOBS = [{"jobId": f"J{i}", "jobTitle": f"Engineer {i}", "city": "Austin", "postedDate": "2025-05-01",
         "detailUrl": f"/jobs/J{i}"} for i in range(10)]


def cap(url, body, method="GET", post=None):
    return Captured(url, method, 200, {"content-type": "application/json"}, post, body)


def test_rank_prefers_job_list_over_facets():
    facets = cap("https://x.com/api/facets", {"facets": [{"name": "Austin", "count": 3}, {"name": "NYC", "count": 2}]})
    config = cap("https://x.com/api/config", {"locale": "en", "features": {"a": True}})
    jobs = cap("https://x.com/api/search?offset=0&limit=10&q=",
               {"data": {"results": JOBS, "totalCount": 57}})
    [best, *_] = rank_candidates([facets, config, jobs])
    assert best.cap.url.startswith("https://x.com/api/search")
    assert best.jobs_path == "data.results" and best.total == 57 and best.total_path == "data.totalCount"


def test_heuristic_recipe_query_pagination_and_fields():
    c = rank_candidates([cap("https://x.com/api/search?start=0&rows=10&f=a&f=b", {"hits": JOBS, "total": 57})])[0]
    r = heuristic_recipe(c, "x.com")
    assert (r.pagination, r.page_param, r.page_size_param, r.page_size) == ("offset", "start", "rows", 10)
    assert r.params["f"] == ["a", "b"]  # repeated keys preserved
    assert r.field_map["title"] == "jobTitle" and r.field_map["id"] == "jobId"
    assert r.field_map["url"] == "detailUrl" and r.field_map["posted_at"] == "postedDate"


def test_heuristic_recipe_graphql_body():
    body = {"query": "query Jobs(...)", "variables": {"pagination": {"page": 1, "pageSize": 10}}}
    c = rank_candidates([cap("https://x.com/graphql", {"data": {"jobs": {"items": JOBS}}}, "POST", json.dumps(body))])[0]
    r = heuristic_recipe(c, "x.com")
    assert (r.pagination, r.page_in, r.page_param, r.page_start) == ("page", "body", "variables.pagination.page", 1)
    assert r.page_size_param == "variables.pagination.pageSize"


def fake_api(total=57, max_page=10):
    """Fake offset API that clamps page size to `max_page`."""
    calls = []

    def fetch(method, url, params, headers, body):
        calls.append(params)
        start, rows = int(params.get("start", 0)), min(int(params.get("rows", 10)), max_page)
        items = [{"jobId": f"J{i}", "jobTitle": f"Engineer {i}", "detailUrl": f"/jobs/J{i}"}
                 for i in range(start, min(start + rows, total))]
        return 200, {"hits": items, "total": total}
    return fetch, calls


def recipe(**kw):
    base = dict(domain="x.com", url="https://x.com/api/search", page_url="https://x.com/careers", jobs_path="hits",
                total_path="total", pagination="offset", page_param="start", page_size_param="rows", page_size=10,
                field_map={"id": "jobId", "title": "jobTitle", "url": "detailUrl"})
    return Recipe(**{**base, **kw})


def test_replay_offset_all_pages():
    fetch, calls = fake_api()
    jobs = replay(recipe(), fetch)
    assert len(jobs) == 57 and len({j.id for j in jobs}) == 57
    assert jobs[0].url == "https://x.com/jobs/J0"


def test_replay_offset_when_server_clamps_page_size():
    fetch, _ = fake_api(max_page=7)
    jobs = replay(recipe(page_size=25), fetch)  # asks for 25, server returns 7 at a time
    assert len(jobs) == 57


def test_bump_page_size():
    fetch, calls = fake_api(max_page=100)
    r = recipe()
    bump_page_size(r, fetch)
    assert r.page_size == 100
    assert len(replay(r, fetch)) == 57


def test_replay_page_and_cursor():
    def page_api(method, url, params, headers, body):
        p = body["page"]
        return 200, {"rows": [{"id": f"{p}-{i}", "title": "t"} for i in range(5)] if p <= 3 else []}
    r = Recipe(domain="x", url="u", method="POST", body={"page": 1}, page_in="body", pagination="page",
               page_param="page", page_start=1, page_size=5, jobs_path="rows", field_map={"id": "id", "title": "title"})
    assert len(replay(r, page_api)) == 15

    def cursor_api(method, url, params, headers, body):
        n = int(params.get("after") or 0)
        nxt = n + 1 if n < 2 else None
        return 200, {"items": [{"id": f"{n}-{i}", "title": "t"} for i in range(4)], "meta": {"next": nxt}}
    r = Recipe(domain="x", url="u", pagination="cursor", page_param="after", cursor_path="meta.next",
               jobs_path="items", field_map={"id": "id", "title": "title"})
    assert len(replay(r, cursor_api)) == 12


def test_map_item_url_template_and_nested_fields():
    r = Recipe(domain="x", url="https://x.com/api", url_template="https://x.com/careers/{req.id}",
               field_map={"title": "t", "location": "loc", "id": "req.id", "remote": "mode"})
    j = map_item({"t": "SRE", "loc": [{"name": "Austin"}, {"name": "Remote"}], "req": {"id": 7}, "mode": "REMOTE"}, r, "")
    assert (j.url, j.location, j.remote, j.id) == ("https://x.com/careers/7", "Austin | Remote", True, "7")


class StubLLM:
    available = True

    def __init__(self, answer):
        self.answer = answer

    def json(self, *a, **k):
        return self.answer


def test_llm_refine_overrides_heuristics():
    c = rank_candidates([cap("https://x.com/api/search?p=0", {"hits": JOBS, "total": 57})])
    r = llm_refine(c, StubLLM({"candidate": 0, "pagination": "page", "page_param": "p", "page_start": 0,
                               "url_template": "https://x.com/j/{jobId}", "field_map": {"location": "city"}}),
                   "x.com", "https://x.com/careers")
    assert (r.pagination, r.page_param, r.url_template) == ("page", "p", "https://x.com/j/{jobId}")
    assert r.field_map["title"] == "jobTitle" and r.field_map["location"] == "city"
    assert llm_refine(c, StubLLM({"candidate": -1}), "x.com", "u") is None


def test_rank_rejects_generic_name_lists_from_widgets():
    # e.g. a feedback widget's tag list: {"id", "name", ...} but no location and no job-ish URL
    tags = cap("https://sidebar.widget.com/sidebar/resources?apikey=x",
               {"project": {"tags": [{"id": i, "name": f"tag{i}", "active": True} for i in range(13)]}})
    assert rank_candidates([tags]) == []
    jobs = cap("https://x.com/api/openings", {"items": [{"id": i, "name": f"SRE {i}"} for i in range(5)]})
    assert rank_candidates([tags, jobs])[0].cap is jobs  # same shape is fine when the URL is job-ish


# ---------------------------------------------------------------- params hidden in encoded strings (Algolia)
def algolia_capture():
    body = {"requests": [{"indexName": "jobs-index",
                          "params": "facets=%5B%22dept%22%5D&hitsPerPage=25&page=0&query="}]}
    hits = [{"id": i, "title": f"Engineer {i}", "location": "Remote", "absolute_url": f"https://x.com/j/{i}"}
            for i in range(25)]
    return cap("https://app-dsn.algolia.net/1/indexes/*/queries", {"results": [{"hits": hits, "nbHits": 459}]},
               "POST", json.dumps(body))


def test_heuristic_finds_paging_inside_encoded_body_string():
    r = heuristic_recipe(rank_candidates([algolia_capture()])[0], "x.com")
    assert (r.pagination, r.page_in, r.page_param, r.page_start) == ("page", "body", "requests.0.params::page", 0)
    assert (r.page_size_param, r.page_size) == ("requests.0.params::hitsPerPage", 25)
    assert r.total_path == "results.0.nbHits"


def test_replay_algolia_style_pages_through_everything():
    r = heuristic_recipe(rank_candidates([algolia_capture()])[0], "x.com")
    from urllib.parse import parse_qs

    def api(method, url, params, headers, body):
        q = parse_qs(body["requests"][0]["params"], keep_blank_values=True)
        assert q["facets"] == ['["dept"]'] and q["query"] == [""]  # other encoded params survive
        page, size = int(q["page"][0]), int(q["hitsPerPage"][0])
        ids = range(page * size, min((page + 1) * size, 459))
        return 200, {"results": [{"hits": [{"id": i, "title": f"E{i}"} for i in ids], "nbHits": 459}]}

    bump_page_size(r, api)
    stats = {}
    jobs = replay(r, api, stats=stats)
    assert len(jobs) == 459 and stats["total"] == 459 and r.page_size == 100


def test_replay_reports_total_even_without_pagination():
    r = Recipe(domain="x", url="u", jobs_path="hits", total_path="total", field_map={"id": "id", "title": "t"})
    stats = {}
    jobs = replay(r, lambda *a: (200, {"hits": [{"id": 1, "t": "a"}], "total": 459}), stats=stats)
    assert len(jobs) == 1 and stats["total"] == 459  # pipeline turns this into an INCOMPLETE warning
