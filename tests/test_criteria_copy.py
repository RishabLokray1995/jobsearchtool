import pytest
import yaml
from typer.testing import CliRunner

from jobsearch import cli
from jobsearch.models import Criteria

ROOT_YAML = """keywords_any: [engineer, backend]
exclude_title: [manager]
locations: [Seattle, USA]
posted_within_days: 60
profile: |
  Backend engineer.
custom_key: kept
"""


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    (tmp_path / "criteria.yaml").write_text(ROOT_YAML)
    return tmp_path


def test_copy_without_overrides_matches_root(root):
    dest = root / "resources" / "c.yaml"
    assert cli.build_criteria_from_root(dest, [], []) == []
    assert Criteria.load(dest) == Criteria.load(root / "criteria.yaml")
    text = dest.read_text()
    assert text.startswith("# Copy of ") and "Overrides applied: none" in text
    assert yaml.safe_load(text)["custom_key"] == "kept"


def test_set_replaces_scalar_and_list_root_untouched(root):
    dest = root / "c.yaml"
    applied = cli.build_criteria_from_root(dest, ["posted_within_days=30", "locations=Remote - US,USA"], [])
    c = Criteria.load(dest)
    assert c.posted_within_days == 30
    assert c.locations == ["Remote - US", "USA"]
    assert applied == ["posted_within_days=30", "locations=Remote - US,USA"]
    assert (root / "criteria.yaml").read_text() == ROOT_YAML


def test_add_appends_without_duplicates(root):
    dest = root / "c.yaml"
    applied = cli.build_criteria_from_root(dest, [], ["keywords_any=software,engineer"])
    assert Criteria.load(dest).keywords_any == ["engineer", "backend", "software"]
    assert applied == ["keywords_any+=software,engineer"]


def test_rebuild_overwrites_previous_copy(root):
    dest = root / "c.yaml"
    dest.write_text("keywords_any: [software]\n")
    cli.build_criteria_from_root(dest, [], [])
    assert Criteria.load(dest).locations == ["Seattle", "USA"]


def test_rejections(root):
    dest = root / "c.yaml"
    with pytest.raises(ValueError, match="unknown criteria field"):
        cli.build_criteria_from_root(dest, ["nope=1"], [])
    with pytest.raises(ValueError, match="list field"):
        cli.build_criteria_from_root(dest, [], ["posted_within_days=5"])
    with pytest.raises(ValueError, match="KEY=VALUE"):
        cli.build_criteria_from_root(dest, ["posted_within_days"], [])
    assert not dest.exists()


def test_missing_root_errors_clearly(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    with pytest.raises(FileNotFoundError, match="criteria.example.yaml"):
        cli.build_criteria_from_root(tmp_path / "c.yaml", [], [])


def run_cli(*args):
    return CliRunner().invoke(cli.app, ["https://example.com/careers", *args])


def test_cli_guards_exit_2(root, tmp_path):
    c = str(tmp_path / "c.yaml")
    assert run_cli("--set", "posted_within_days=30").exit_code == 2
    assert run_cli("--add", "keywords_any=x").exit_code == 2
    assert run_cli("--from-root").exit_code == 2
    assert run_cli("--from-root", "-c", c, "--all").exit_code == 2
    assert run_cli("--from-root", "-c", c, "--set", "remote=banana").exit_code == 2
    assert run_cli("--from-root", "-c", c, "--set", "bogus=1").exit_code == 2


def test_cli_from_root_without_root_file(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    assert run_cli("--from-root", "-c", str(tmp_path / "c.yaml")).exit_code == 2
