import respx

from jobsearch import pipeline
from jobsearch.models import Criteria, Job
from jobsearch.pipeline import Fetched, Options, _ats_behind, _incomplete
from jobsearch.util import PoliteClient


def test_incomplete_threshold():
    assert _incomplete(25, 459)
    assert not _incomplete(455, 459)  # small dedupe differences are fine
    assert not _incomplete(25, None)


def test_run_warns_when_partial(monkeypatch):
    jobs = [Job(id=str(i), title="t", url=f"u{i}") for i in range(25)]
    monkeypatch.setattr(pipeline, "fetch_jobs", lambda *a: Fetched(jobs, "api", "x", expected_total=459))
    logs = []
    pipeline.run("https://x.com", Criteria(), Options(log=logs.append), None, filter_jobs=False)
    assert any(m.startswith("WARNING INCOMPLETE: fetched 25 of 459") for m in logs)


@respx.mock
def test_switches_to_ats_when_job_links_point_to_one(monkeypatch, tmp_path):
    monkeypatch.setattr("jobsearch.recipes.CACHE", tmp_path / "r.json")
    discovered = [Job(id=str(i), title="t", url=f"https://job-boards.greenhouse.io/axon/jobs/{i}") for i in range(3)]
    respx.get("https://boards-api.greenhouse.io/v1/boards/axon/jobs").respond(
        json={"jobs": [{"id": i, "title": "t", "absolute_url": "u", "content": "desc"} for i in range(3)]})
    got = _ats_behind(discovered, PoliteClient(delay=0), Criteria(), "axon.com", lambda m: None)
    assert got.tier == "ats" and got.adapter.name == "greenhouse" and got.jobs[0].description == "desc"
    assert _ats_behind([Job(id="1", title="t", url="https://x.com/j/1")], PoliteClient(delay=0),
                       Criteria(), "x.com", lambda m: None) is None


def test_blocked_site_warns(monkeypatch):
    from jobsearch import pipeline
    from jobsearch.models import Criteria
    logs = []
    monkeypatch.setattr(pipeline, "fetch_jobs",
                        lambda *a, **k: pipeline.Fetched([], "dom", "x", blocked_status=403))
    pipeline.run("https://x.com", Criteria(), pipeline.Options(log=logs.append), None)
    assert any(m.startswith("WARNING BLOCKED") for m in logs)


def test_zero_jobs_warns_even_when_not_blocked(monkeypatch):
    from jobsearch import pipeline
    from jobsearch.models import Criteria
    logs = []
    monkeypatch.setattr(pipeline, "fetch_jobs", lambda *a, **k: pipeline.Fetched([], "dom", "x"))
    pipeline.run("https://x.com", Criteria(), pipeline.Options(log=logs.append), None)
    assert any(m.startswith("WARNING NO JOBS") for m in logs)
