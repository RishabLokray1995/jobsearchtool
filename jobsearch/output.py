"""Terminal table + CSV/JSON export."""
from __future__ import annotations

import csv
import json
from pathlib import Path

from rich.console import Console
from rich.table import Table

from .models import Job

FIELDS = ["score", "title", "company", "location", "remote", "department", "posted_at", "url", "salary", "reason",
          "source", "id"]


def print_table(jobs: list[Job], console: Console, limit: int = 50) -> None:
    show_score = any(j.score is not None for j in jobs)
    t = Table(show_lines=False, header_style="bold")
    if show_score:
        t.add_column("Score", justify="right")
    t.add_column("Title", max_width=50)
    t.add_column("Location", max_width=30)
    t.add_column("Posted")
    t.add_column("URL", overflow="fold", max_width=70)
    if show_score:
        t.add_column("Why", max_width=40)
    for j in jobs[:limit]:
        row = [j.title, j.location or ("Remote" if j.remote else ""),
               j.posted_at.date().isoformat() if j.posted_at else "", j.url]
        if show_score:
            row = [str(j.score) if j.score is not None else "-"] + row + [j.reason]
        t.add_row(*row)
    console.print(t)
    if len(jobs) > limit:
        console.print(f"[dim]… {len(jobs) - limit} more (use --out to save all)[/dim]")


def write(jobs: list[Job], path: str) -> None:
    p = Path(path).expanduser()
    if p.suffix.lower() == ".json":
        p.write_text(json.dumps([j.model_dump(mode="json") for j in jobs], indent=2))
        return
    with p.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS + ["description"])
        w.writeheader()
        for j in jobs:
            d = j.model_dump(mode="json")
            d["description"] = (d.get("description") or "")[:2000]
            w.writerow({k: d.get(k) for k in FIELDS + ["description"]})
