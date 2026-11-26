"""Core data models shared across the pipeline."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field


class Job(BaseModel):
    id: str
    title: str
    company: str = ""
    location: str = ""
    remote: bool | None = None
    department: str = ""
    url: str = ""
    posted_at: datetime | None = None
    description: str = ""
    salary: str = ""
    source: str = ""  # which adapter / tier produced this job
    # Filled in by the scorer
    score: int | None = None
    reason: str = ""

    def dedupe_key(self) -> str:
        return self.url or f"{self.company}|{self.title}|{self.location}".lower()


class Criteria(BaseModel):
    keywords_any: list[str] = Field(default_factory=list)
    keywords_all: list[str] = Field(default_factory=list)
    exclude_title: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    remote: Literal["remote", "hybrid", "onsite", "any"] = "any"
    posted_within_days: int | None = None
    profile: str = ""
    resume_path: str | None = None
    min_score: int = 60
    search_text: str = ""  # optional text typed into the portal's own search box

    @classmethod
    def load(cls, path: str | Path) -> "Criteria":
        data = yaml.safe_load(Path(path).expanduser().read_text()) or {}
        c = cls(**data)
        if c.resume_path and not c.profile:
            p = Path(c.resume_path).expanduser()
            if p.suffix.lower() in {".txt", ".md"}:
                c.profile = p.read_text()[:8000]
        return c


class Recipe(BaseModel):
    """How to get all jobs for a site, learned once and cached per domain.

    kind="ats": use a known adapter (`adapter`, `adapter_params`).
    kind="api": replay a discovered JSON API. `jobs_path` / `total_path` are
        dotted paths into the response (e.g. "data.jobs"); `field_map` maps Job
        fields to dotted paths inside each item.
    kind="dom": open `page_url`, collect anchors whose href matches
        `link_pattern`, paginate by clicking the control labelled `next_text`.
    """

    domain: str
    kind: Literal["ats", "api", "dom"] = "api"
    adapter: str = ""
    adapter_params: dict[str, Any] = Field(default_factory=dict)
    page_url: str = ""
    link_pattern: str = ""
    next_text: str = ""
    url: str = ""
    method: Literal["GET", "POST"] = "GET"
    headers: dict[str, str] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)  # query params for GET
    body: dict[str, Any] | None = None  # JSON body for POST
    pagination: Literal["offset", "page", "cursor", "none"] = "none"
    page_param: str = ""  # name of offset/page/cursor param
    page_in: Literal["query", "body"] = "query"
    page_size: int = 20
    page_size_param: str = ""
    page_start: int = 0  # first page index (0 or 1) for "page" pagination
    cursor_path: str = ""  # where the next cursor lives in the response
    jobs_path: str = ""
    total_path: str = ""
    field_map: dict[str, str] = Field(default_factory=dict)
    url_template: str = ""  # e.g. "https://x.com/jobs/{id}" when items lack a url
    needs_browser: bool = False  # replay must happen inside the browser context


class FetchResult(BaseModel):
    jobs: list[Job]
    tier: str
    detail: str = ""
