"""CLI: jobsearch <careers-url> [more urls...] [-c criteria.yaml] [-o results.csv|.json]"""
from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path
from typing import List, Optional

import typer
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


app = typer.Typer(add_completion=False, help="Find matching jobs on any company's career portal.")
err = Console(stderr=True, soft_wrap=True)  # never break paths/URLs across lines
out = Console()


@app.command()
def main(
    urls: List[str] = typer.Argument(..., help="Career portal URL(s)"),
    criteria: Optional[str] = typer.Option(
        None, "-c", "--criteria", help="Criteria YAML. Default: ./criteria.yaml, then <project>/criteria.yaml"),
    all_jobs_flag: bool = typer.Option(False, "--all", help="Ignore any criteria file and list every job"),
    out_path: Optional[str] = typer.Option(
        None, "-o", "--out", help="Results file (.csv or .json). Default: <project>/resources/<domain>_<time>.csv"),
    no_llm: bool = typer.Option(False, "--no-llm", help="Heuristics only: no API-discovery LLM, no scoring"),
    headful: bool = typer.Option(False, "--headful", help="Show the browser window"),
    refresh: bool = typer.Option(False, "--refresh", help="Ignore cached site recipes and rediscover"),
    limit: int = typer.Option(50, "--limit", help="Rows to print"),
    quiet: bool = typer.Option(False, "-q", "--quiet", help="Hide progress log"),
):
    crit_path = None if all_jobs_flag else find_criteria(criteria)
    if crit_path and not crit_path.is_file():
        err.print(f"[red]criteria file not found: {crit_path}[/red]")
        raise typer.Exit(2)
    crit = Criteria.load(crit_path) if crit_path else Criteria()
    err.print(f"criteria: {crit_path}" if crit_path else "criteria: none (listing all jobs)")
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
