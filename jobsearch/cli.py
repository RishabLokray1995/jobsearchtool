"""CLI: jobsearch <careers-url> [more urls...] [-c criteria.yaml] [-o results.csv|.json]"""
from __future__ import annotations

import os
import re
import typing
from datetime import datetime
from pathlib import Path
from typing import List, Optional

import typer
import yaml
from pydantic import ValidationError
from rich.console import Console

from .llm import LLM
from .models import Criteria, Job
from .output import print_table, write
from .pipeline import Options, _domain, run

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = Path(os.environ.get("JOBSEARCH_RESULTS_DIR", PROJECT_ROOT / "resources"))
CRITERIA_NAME = "criteria.yaml"


def find_criteria(explicit: str | None) -> Path | None:
    """-c wins; otherwise ./criteria.yaml, then criteria.yaml at the project root."""
    if explicit:
        return Path(explicit).expanduser()
    for candidate in (Path.cwd() / CRITERIA_NAME, PROJECT_ROOT / CRITERIA_NAME):
        if candidate.is_file():
            return candidate
    return None


def default_output_path(urls: list[str], now: datetime | None = None) -> Path:
    """resources/<domain>_<timestamp>.csv (or jobs_<timestamp>.csv for several URLs)."""
    stamp = (now or datetime.now()).strftime("%Y-%m-%d_%H%M%S")
    name = _domain(urls[0]) if len(urls) == 1 else "jobs"
    return RESULTS_DIR / f"{re.sub(r'[^A-Za-z0-9._-]', '_', name)}_{stamp}.csv"


def _one_line(e: Exception) -> str:
    return " ".join(str(e).split())


def _parse_spec(spec: str) -> tuple[str, str]:
    key, sep, value = spec.partition("=")
    key = key.strip()
    if not sep or not key:
        raise ValueError(f"malformed override {spec!r}: expected KEY=VALUE")
    if key not in Criteria.model_fields:
        raise ValueError(f"unknown criteria field {key!r}; valid fields: {', '.join(Criteria.model_fields)}")
    return key, value


def _is_list_field(key: str) -> bool:
    return typing.get_origin(Criteria.model_fields[key].annotation) is list


def _split_list(value: str) -> list[str]:
    return [v.strip() for v in value.split(",") if v.strip()]


def build_criteria_from_root(dest: Path, set_specs: list[str] | None = None,
                             add_specs: list[str] | None = None) -> list[str]:
    """Write `dest` as a copy of the project-root criteria.yaml with overrides applied.
    Returns the applied overrides (e.g. ["posted_within_days=30", "keywords_any+=software"])."""
    root = PROJECT_ROOT / CRITERIA_NAME
    if not root.is_file():
        raise FileNotFoundError(f"no root criteria file at {root}; copy criteria.example.yaml to "
                                f"{CRITERIA_NAME} first")
    data = yaml.safe_load(root.read_text()) or {}
    applied: list[str] = []
    for spec in set_specs or []:
        key, value = _parse_spec(spec)
        if _is_list_field(key):
            data[key] = _split_list(value)
        elif Criteria.model_fields[key].annotation is str:
            data[key] = value
        else:
            data[key] = yaml.safe_load(value)
        applied.append(f"{key}={value}")
    for spec in add_specs or []:
        key, value = _parse_spec(spec)
        if not _is_list_field(key):
            raise ValueError(f"--add needs a list field; {key!r} is not one (use --set)")
        current = list(data.get(key) or [])
        for item in _split_list(value):
            if item not in current:
                current.append(item)
        data[key] = current
        applied.append(f"{key}+={value}")
    body = yaml.safe_dump(data, sort_keys=False)
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(body)
    try:
        Criteria.load(tmp)  # validate before touching dest
    finally:
        tmp.unlink(missing_ok=True)
    header = (f"# Copy of {root} - built by `jobsearch --from-root`.\n"
              f"# Do not hand-edit this file: rebuild it from the root file instead.\n"
              f"# Overrides applied: {', '.join(applied) if applied else 'none'}\n")
    dest.write_text(header + body)
    return applied


app = typer.Typer(add_completion=False, help="Find matching jobs on any company's career portal.")
err = Console(stderr=True, soft_wrap=True)  # never break paths/URLs across lines
out = Console()


@app.command()
def main(
    urls: List[str] = typer.Argument(..., help="Career portal URL(s)"),
    criteria: Optional[str] = typer.Option(
        None, "-c", "--criteria", help="Criteria YAML. Default: ./criteria.yaml, then <project>/criteria.yaml"),
    from_root: bool = typer.Option(
        False, "--from-root", help="Build the -c file as a copy of the project-root criteria.yaml first"),
    set_specs: Optional[List[str]] = typer.Option(
        None, "--set", help="With --from-root: replace a field in the copy, KEY=VALUE (repeatable)"),
    add_specs: Optional[List[str]] = typer.Option(
        None, "--add", help="With --from-root: append to a list field in the copy, KEY=VALUE (repeatable)"),
    all_jobs_flag: bool = typer.Option(False, "--all", help="Ignore any criteria file and list every job"),
    out_path: Optional[str] = typer.Option(
        None, "-o", "--out", help="Results file (.csv or .json). Default: <project>/resources/<domain>_<time>.csv"),
    no_llm: bool = typer.Option(False, "--no-llm", help="Heuristics only: no API-discovery LLM, no scoring"),
    headful: bool = typer.Option(False, "--headful", help="Show the browser window"),
    refresh: bool = typer.Option(False, "--refresh", help="Ignore cached site recipes and rediscover"),
    limit: int = typer.Option(50, "--limit", help="Rows to print"),
    quiet: bool = typer.Option(False, "-q", "--quiet", help="Hide progress log"),
):
    def fail(msg: str) -> typer.Exit:
        err.print(f"[red]{msg}[/red]")
        return typer.Exit(2)

    if (set_specs or add_specs) and not from_root:
        raise fail("--set/--add require --from-root")
    provenance = ""
    if from_root:
        if not criteria:
            raise fail("--from-root requires -c FILE (where to write the copy)")
        if all_jobs_flag:
            raise fail("--from-root cannot be combined with --all")
        try:
            applied = build_criteria_from_root(Path(criteria).expanduser(), set_specs, add_specs)
        except (FileNotFoundError, ValueError, ValidationError) as e:
            raise fail(f"--from-root: {_one_line(e)}")
        provenance = (f" (built from {PROJECT_ROOT / CRITERIA_NAME}; overrides: "
                      f"{', '.join(applied) if applied else 'none'})")
    crit_path = None if all_jobs_flag else find_criteria(criteria)
    if crit_path and not crit_path.is_file():
        raise fail(f"criteria file not found: {crit_path}")
    try:
        crit = Criteria.load(crit_path) if crit_path else Criteria()
    except (ValidationError, yaml.YAMLError, TypeError) as e:
        raise fail(f"invalid criteria file {crit_path}: {_one_line(e)}")
    err.print(f"criteria: {crit_path}{provenance}" if crit_path else "criteria: none (listing all jobs)")
    llm = None
    if not no_llm:
        llm = LLM()
        if not llm.available:
            err.print(f"[yellow]LLM disabled: {llm.disabled_reason}. Continuing with heuristics only "
                      f"(set the provider's API key or JOBSEARCH_SMART_MODEL / JOBSEARCH_FAST_MODEL).[/yellow]")
    def log(m: str) -> None:
        # markup=False: messages contain "[tier 1]"-style text that Rich would swallow as tags
        if m.startswith("WARNING"):
            err.print(m, style="bold yellow", markup=False)  # always shown, even with -q
        elif not quiet:
            err.print(m, style="dim", markup=False)

    opts = Options(use_llm=not no_llm, headless=not headful, refresh=refresh, log=log)

    all_jobs: list[Job] = []
    for url in urls:
        err.rule(f"[bold]{_domain(url)}")
        try:
            jobs, _ = run(url, crit, opts, llm, filter_jobs=crit_path is not None)
        except Exception as e:
            err.print(f"[red]{url}: {type(e).__name__}: {e}[/red]")
            continue
        all_jobs += jobs

    if all_jobs and any(j.score is not None for j in all_jobs):
        all_jobs.sort(key=lambda j: -(j.score if j.score is not None else -1))
    print_table(all_jobs, out, limit)
    err.print(f"[bold]{len(all_jobs)} matching jobs[/bold]" + (f" — LLM calls: {llm.calls}" if llm else ""))
    dest = Path(out_path).expanduser() if out_path else default_output_path(urls)
    dest.parent.mkdir(parents=True, exist_ok=True)
    write(all_jobs, str(dest))
    err.print(f"saved to {dest}")


if __name__ == "__main__":
    app()
