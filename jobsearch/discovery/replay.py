"""Execute a Recipe: page through a discovered job API and map items to Jobs."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any, Callable
from urllib.parse import urljoin

from ..models import Job, Recipe
from ..util import PoliteClient, assign_param, get_path, parse_date, strip_html, text_or_join

# (method, url, query_params, headers, json_body) -> (status, parsed_json_or_None)
Fetcher = Callable[[str, str, dict, dict, Any], tuple[int, Any]]
SENSITIVE = re.compile(r"^(authorization|cookie|x-csrf-token|x-xsrf-token|csrf-token)$", re.I)


def httpx_fetcher(client: PoliteClient) -> Fetcher:
    def fetch(method, url, params, headers, body):
        r = client.request(method, url, params=params or None, headers=headers,
                           json=body if method == "POST" and body is not None else None)
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, None
    return fetch


def browser_fetcher(session) -> Fetcher:
    def fetch(method, url, params, headers, body):
        from urllib.parse import urlencode
        full = f"{url}?{urlencode(params, doseq=True)}" if params else url
        status, text = session.fetch(method, full, headers, json.dumps(body) if body is not None else None)
        try:
            return status, json.loads(text)
        except ValueError:
            return status, None
    return fetch


def _build(recipe: Recipe, page_idx: int, cursor: Any, offset: int) -> tuple[dict, Any]:
    params = dict(recipe.params)
    body = copy.deepcopy(recipe.body)
    value: Any = None
    if recipe.pagination == "offset":
        value = offset  # advance by items actually received: servers often clamp page size
    elif recipe.pagination == "page":
        value = recipe.page_start + page_idx
    elif recipe.pagination == "cursor" and page_idx > 0:
        value = cursor
    for name, val in ((recipe.page_param, value), (recipe.page_size_param, recipe.page_size)):
        if not name or val is None:
            continue
        if recipe.page_in == "body" and body is not None:
            assign_param(body, name, val)
        else:
            params[name] = val
    return params, body


def map_item(item: dict, recipe: Recipe, base_url: str) -> Job | None:
    fm = recipe.field_map
    title = text_or_join(get_path(item, fm.get("title", "title")))
    if not title:
        return None
    url = get_path(item, fm["url"]) if fm.get("url") else None
    if not url and recipe.url_template:
        try:
            url = re.sub(r"\{([^}]+)\}", lambda m: str(get_path(item, m.group(1), "")), recipe.url_template)
        except Exception:
            url = ""
    url = urljoin(base_url, str(url)) if url else ""
    raw_id = get_path(item, fm["id"]) if fm.get("id") else None
    location = text_or_join(get_path(item, fm["location"])) if fm.get("location") else ""
    remote_raw = get_path(item, fm["remote"]) if fm.get("remote") else None
    if isinstance(remote_raw, bool):
        remote = remote_raw
    elif remote_raw:
        s = text_or_join(remote_raw).lower()
        remote = True if "remote" in s else (False if ("site" in s or "office" in s) else None)
    else:
        remote = True if "remote" in location.lower() else None
    return Job(
        id=str(raw_id) if raw_id not in (None, "") else hashlib.md5(f"{title}|{location}|{url}".encode()).hexdigest()[:12],
        title=title.strip(),
        company=recipe.domain,
        location=location,
        remote=remote,
        department=text_or_join(get_path(item, fm["department"])) if fm.get("department") else "",
        url=url,
        posted_at=parse_date(get_path(item, fm["posted_at"])) if fm.get("posted_at") else None,
        description=strip_html(text_or_join(get_path(item, fm["description"])), 6000) if fm.get("description") else "",
        source="api-discovery",
    )


def replay(recipe: Recipe, fetch: Fetcher, max_pages: int = 300, log=lambda *_: None,
           stats: dict | None = None) -> list[Job]:
    """Page through the API. If `stats` is given, it receives {"total": <count the API reported>}."""
    stats = stats if stats is not None else {}
    jobs: list[Job] = []
    seen: set[str] = set()
    cursor, total, offset = None, None, 0
    headers = {k: v for k, v in recipe.headers.items() if k.lower() != "content-length"}
    base_url = recipe.page_url or recipe.url
    for page_idx in range(max_pages):
        params, body = _build(recipe, page_idx, cursor, offset)
        status, data = fetch(recipe.method, recipe.url, params, headers, body)
        if status >= 400 or data is None:
            if page_idx == 0:
                raise RuntimeError(f"replay failed: HTTP {status}")
            log(f"stopped paging at page {page_idx + 1}: HTTP {status}")
            break
        items = get_path(data, recipe.jobs_path) or []
        if not isinstance(items, list):
            items = []
        if total is None and recipe.total_path:
            t = get_path(data, recipe.total_path)
            total = t if isinstance(t, int) else None
            stats["total"] = total
        offset += len(items)
        new = 0
        for it in items:
            if not isinstance(it, dict):
                continue
            job = map_item(it, recipe, base_url)
            if job and job.id not in seen:
                seen.add(job.id)
                jobs.append(job)
                new += 1
        if recipe.pagination == "none" or not items or new == 0:
            break
        if total is not None and len(jobs) >= total:
            break
        if recipe.pagination == "cursor":
            cursor = get_path(data, recipe.cursor_path)
            if not cursor:
                break
        elif len(items) < recipe.page_size and total is None:
            break  # short page => last page
    return jobs


def bump_page_size(recipe: Recipe, fetch: Fetcher, target: int = 100) -> None:
    """If the API exposes a page-size param, try a bigger page to cut the number of requests."""
    if not recipe.page_size_param or recipe.page_size >= target or recipe.pagination == "none":
        return
    trial = recipe.model_copy(update={"page_size": target})
    params, body = _build(trial, 0, None, 0)
    try:
        status, data = fetch(trial.method, trial.url, params, recipe.headers, body)
    except Exception:
        return
    items = get_path(data, recipe.jobs_path) if status < 400 and data is not None else None
    if isinstance(items, list) and len(items) > recipe.page_size:
        recipe.page_size = target
