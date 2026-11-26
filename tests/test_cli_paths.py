from datetime import datetime

from jobsearch import cli


def test_explicit_criteria_wins(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "criteria.yaml").write_text("keywords_any: [a]")
    assert cli.find_criteria("other.yaml").name == "other.yaml"


def test_criteria_cwd_then_project_root(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    cwd = tmp_path / "elsewhere"
    cwd.mkdir()
    monkeypatch.setattr(cli, "PROJECT_ROOT", root)
    monkeypatch.chdir(cwd)
    assert cli.find_criteria(None) is None
    (root / "criteria.yaml").write_text("")
    assert cli.find_criteria(None) == root / "criteria.yaml"
    (cwd / "criteria.yaml").write_text("")
    assert cli.find_criteria(None) == cwd / "criteria.yaml"


def test_default_output_path(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "RESULTS_DIR", tmp_path / "resources")
    now = datetime(2026, 11, 25, 18, 31, 5)
    one = cli.default_output_path(["https://www.careers.ford.com/en/search-jobs"], now)
    assert one == tmp_path / "resources" / "careers.ford.com_2026-11-25_183105.csv"
    many = cli.default_output_path(["https://a.com", "https://b.com"], now)
    assert many.name == "jobs_2026-11-25_183105.csv"
