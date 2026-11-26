"""Tier 2: find the job-listing API in captured network traffic and turn it into a Recipe.

1. Rank every captured JSON response by how much it looks like a job list
   (a list of >=2 objects with title-ish / location-ish / id-ish keys).
2. Build a heuristic Recipe for the best candidates (field map + pagination
   guessed from well-known parameter names). This works with no LLM at all.
3. If an LLM is available, show it compact summaries of the top candidates and
   let it confirm/override the endpoint, field mapping and pagination scheme.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlparse, urlunparse

from ..browser import Captured
from ..llm import LLM
from ..models import Recipe
from ..util import ENC_SEP, get_path, looks_like_query_string, parse_date

TITLE_KEYS = ["title", "jobtitle", "job_title", "postingtitle", "positiontitle", "requisitiontitle",
              "externaltitle", "displayname", "name", "text", "position", "role"]
LOC_KEYS = ["location", "locations", "locationstext", "joblocation", "primarylocation", "locationname",
            "city", "office", "offices", "fulllocation", "address", "worklocation", "country"]
ID_KEYS = ["id", "jobid", "job_id", "reqid", "requisitionid", "jobreqid", "requisition_id", "shortcode",
           "slug", "uuid", "jobcode", "postingid", "key", "externalpath", "ref", "code"]
URL_KEYS = ["absolute_url", "url", "joburl", "job_url", "hostedurl", "canonicalpositionurl", "canonical_url",
            "canonicalurl", "detailurl", "detail_url", "externalurl", "permalink", "postingurl", "job_path",
            "jobpath", "detail_path", "link", "href", "externalpath", "path", "applyurl", "apply_url"]
DATE_KEYS = ["posteddate", "posted_date", "posted_at", "postedat", "publishedat", "published_at", "dateposted",
             "date_posted", "publishdate", "publish_date", "postingpublishtime",
             "createdat", "created_at", "postingdate", "releaseddate", "updated_at", "updatedat", "postedon",
             "startdate", "t_create", "published", "date"]
DEPT_KEYS = ["department", "departments", "team", "category", "jobfamily", "function", "businessunit", "division"]
DESC_KEYS = ["description", "descriptionplain", "jobdescription", "content", "summary", "shortdescription",
             "shortdescriptionstr", "descriptionteaser", "body"]
REMOTE_KEYS = ["remote", "isremote", "remotetype", "workplacetype", "workplace", "work_location_option",
               "locationtype", "worktype"]
TOTAL_KEYS = {"total", "totalcount", "total_count", "count", "totalhits", "totalresults", "totaljobs",
              "totalfound", "numfound", "totalelements", "totalrecords", "totaljobscount", "nbhits", "hits"}
OFFSET_PARAMS = ["offset", "start", "from", "skip", "startindex", "startrow", "first"]
PAGE_PARAMS = ["page", "pagenumber", "page_number", "pageindex", "pagenum", "pg", "currentpage", "p"]
SIZE_PARAMS = ["limit", "size", "num", "pagesize", "page_size", "per_page", "perpage", "rows", "count",
               "results_per_page", "hitsperpage", "max", "take", "n", "maxresults", "resultsperpage",
               "result_limit", "resultlimit", "pagelimit", "page_limit", "hits_per_page", "numresults"]
CURSOR_KEYS = ["nextpage", "next_page", "nextcursor", "next_cursor", "cursor", "nextpagetoken",
               "next_page_token", "nexttoken", "continuation", "continuationtoken", "endcursor", "after"]
URL_HINTS = ("job", "career", "position", "requisition", "search", "opening", "vacanc", "posting", "role")


@dataclass
class Candidate:
    cap: Captured
    jobs_path: str
    items: list[dict]
    total: int | None
    total_path: str
    score: float


# ---------------------------------------------------------------------------- ranking
def _iter_lists(obj: Any, path: str = "", depth: int = 0):
    if depth > 6:
        return
    if isinstance(obj, list):
        dicts = [x for x in obj if isinstance(x, dict)]
        if len(dicts) >= 1 and len(dicts) >= len(obj) * 0.8:
            yield path, dicts
        for i, x in enumerate(obj[:3]):  # look inside the first few items (e.g. items[0].requisitionList)
            yield from _iter_lists(x, f"{path}.{i}" if path else str(i), depth + 1)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _iter_lists(v, f"{path}.{k}" if path else k, depth + 1)


def _keys(items: list[dict]) -> dict[str, str]:
    """lowercased key -> original key, across the first few items."""
    out: dict[str, str] = {}
    for it in items[:5]:
        for k in it:
            out.setdefault(k.lower(), k)
    return out


FUZZY = {  # substring -> value check, used when no exact key name matches
    "url": (("url", "link", "path", "href"), lambda v: isinstance(v, str) and (v.startswith(("http", "/")))),
    "date": (("date", "posted", "publish", "created"), lambda v: v not in (None, "") and parse_date(v) is not None),
}


def _pick(keys: dict[str, str], prefs: list[str], items: list[dict] | None = None, fuzzy: str = "") -> str:
    def filled(k):
        return items is None or any(it.get(k) not in (None, "", [], {}) for it in items[:5])
    for p in prefs:
        if p in keys and filled(keys[p]):
            return keys[p]
    if fuzzy and items:
        subs, ok = FUZZY[fuzzy]
        for low, k in keys.items():
            if any(x in low for x in subs) and ok(items[0].get(k)):
                return k
    return ""


def _find_total(body: Any, jobs_path: str) -> tuple[int | None, str]:
    """Search the response (top level, the list's parent, and one level down) for a total count."""
    scopes = [("", body)]
    parent = jobs_path.rsplit(".", 1)[0] if "." in jobs_path else ""
    if parent:
        scopes.append((parent, get_path(body, parent)))
    if isinstance(body, dict):
        scopes += [(k, v) for k, v in body.items() if isinstance(v, dict)]
    for prefix, scope in scopes:
        if not isinstance(scope, dict):
            continue
        for k, v in scope.items():
            if k.lower() in TOTAL_KEYS:
                if isinstance(v, dict) and isinstance(v.get("value"), int):  # elasticsearch {"value": n}
                    return v["value"], f"{prefix}.{k}.value".lstrip(".")
                if isinstance(v, int) and not isinstance(v, bool):
                    return v, f"{prefix}.{k}".lstrip(".")
    return None, ""


def rank_candidates(captured: list[Captured], top: int = 5) -> list[Candidate]:
    cands: list[Candidate] = []
    for cap in captured:
        for path, items in _iter_lists(cap.body):
            keys = _keys(items)
            title = _pick(keys, TITLE_KEYS, items)
            if not title or not all(isinstance(it.get(title), str) for it in items[:5] if title in it):
                continue
            score = 3.0
            score += 2 if _pick(keys, LOC_KEYS) else 0
            score += 1 if _pick(keys, ID_KEYS) else 0
            score += 1 if _pick(keys, URL_KEYS) else 0
            score += 1 if _pick(keys, DATE_KEYS) else 0
            score += 1 if _pick(keys, DEPT_KEYS) else 0
            score += 2 if len(items) >= 3 else -2
            score += 1 if len(items) >= 10 else 0
            hinted = any(h in (path + cap.url).lower() for h in URL_HINTS)
            if title.lower() in ("name", "text"):
                # generic keys: facets, tags, widgets look like this too — demand more evidence
                if not _pick(keys, LOC_KEYS) and not hinted:
                    continue
                score -= 1
            if hinted:
                score += 1
            total, total_path = _find_total(cap.body, path)
            if total and total >= len(items):
                score += 1
            if cap.inline:
                score -= 0.5  # prefer replayable requests
            cands.append(Candidate(cap, path, items, total, total_path, score))
    cands.sort(key=lambda c: (-c.score, -len(c.items)))
    # one candidate per endpoint (URL without query) + path
    seen, out = set(), []
    for c in cands:
        key = (urlparse(c.cap.url)._replace(query="").geturl(), c.cap.method, c.jobs_path)
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out[:top]


# ---------------------------------------------------------------------------- heuristic recipe
def _flatten(d: Any, prefix: str = "", depth: int = 0) -> dict[str, Any]:
    """Flatten a JSON body to dotted paths. Lists are entered (first 3 items) and URL-encoded
    string fields are expanded to "path::key" entries, so paging params hidden in e.g.
    Algolia's {"requests": [{"params": "page=0&hitsPerPage=25"}]} are visible."""
    out: dict[str, Any] = {}
    if depth > 4:
        return out
    entries = (d.items() if isinstance(d, dict)
               else ((str(i), v) for i, v in enumerate(d[:3])) if isinstance(d, list) else ())
    for k, v in entries:
        p = f"{prefix}.{k}" if prefix else k
        if isinstance(v, (dict, list)):
            out.update(_flatten(v, p, depth + 1))
        elif looks_like_query_string(v):
            for qk, qv in parse_qsl(v, keep_blank_values=True):
                out[f"{p}{ENC_SEP}{qk}"] = qv
        else:
            out[p] = v
    return out


def _leaf(name: str) -> str:
    """Bare param name: "requests.0.params::page" -> "page", "variables.offset" -> "offset"."""
    return name.split(ENC_SEP)[-1].split(".")[-1].lower()


def heuristic_recipe(c: Candidate, domain: str) -> Recipe:
    keys = _keys(c.items)
    fm = {
        "id": _pick(keys, ID_KEYS, c.items), "title": _pick(keys, TITLE_KEYS, c.items),
        "location": _pick(keys, LOC_KEYS, c.items), "url": _pick(keys, URL_KEYS, c.items, fuzzy="url"),
        "posted_at": _pick(keys, DATE_KEYS, c.items, fuzzy="date"), "department": _pick(keys, DEPT_KEYS, c.items),
        "description": _pick(keys, DESC_KEYS, c.items), "remote": _pick(keys, REMOTE_KEYS, c.items),
    }
    u = urlparse(c.cap.url)
    query: dict[str, Any] = {}
    for k, v in parse_qsl(u.query, keep_blank_values=True):
        query[k] = [*query[k], v] if isinstance(query.get(k), list) else ([query[k], v] if k in query else v)
    body = c.cap.json_body if c.cap.method == "POST" else None
    r = Recipe(domain=domain, kind="api", url=urlunparse(u._replace(query="")),
               method="POST" if c.cap.method == "POST" else "GET",
               headers=dict(c.cap.req_headers), params=query, body=body if isinstance(body, dict) else None,
               jobs_path=c.jobs_path, total_path=c.total_path,
               field_map={k: v for k, v in fm.items() if v}, page_size=max(len(c.items), 1))

    # Pagination: look for well-known parameter names in the query string or (nested) JSON body.
    sources = [("query", {k.lower(): (k, v) for k, v in query.items() if not isinstance(v, list)})]
    if r.body:
        sources.append(("body", {_leaf(k): (k, v) for k, v in _flatten(r.body).items()}))
    for where, params in sources:
        size = next((params[p] for p in SIZE_PARAMS if p in params), None)
        off = next((params[p] for p in OFFSET_PARAMS if p in params), None)
        page = next((params[p] for p in PAGE_PARAMS if p in params), None)
        if off:
            r.pagination, r.page_param, r.page_in = "offset", off[0], where
        elif page:
            r.pagination, r.page_param, r.page_in = "page", page[0], where
            try:
                r.page_start = int(page[1])
            except (TypeError, ValueError):
                r.page_start = 1
        if size:
            r.page_size_param = size[0]
            try:
                r.page_size = int(size[1]) or r.page_size
            except (TypeError, ValueError):
                pass
        if r.pagination != "none":
            break
    if r.pagination == "none" and isinstance(c.cap.body, dict):
        flat = _flatten(c.cap.body)
        cur = next((k for k in flat if _leaf(k) in CURSOR_KEYS and flat[k]), None)
        if cur:
            r.pagination, r.cursor_path = "cursor", cur
            r.page_param = cur.split(".")[-1]
            r.page_in = "body" if r.method == "POST" else "query"
    if c.cap.inline:
        r.pagination = "none"
    return r


# ---------------------------------------------------------------------------- LLM refinement
def _summarize(c: Candidate, i: int) -> str:
    sample = json.dumps(c.items[:2], default=str)[:2500]
    return (f"### Candidate {i}\nmethod: {c.cap.method}{' (inline JSON embedded in page, not a request)' if c.cap.inline else ''}\n"
            f"url: {c.cap.url[:600]}\nrequest_body: {(c.cap.post_data or '')[:1500]}\n"
            f"jobs_path: {c.jobs_path!r} (list of {len(c.items)} items)\n"
            f"total: {c.total} at {c.total_path!r}\n"
            f"top_level_keys: {list(c.cap.body.keys())[:30] if isinstance(c.cap.body, dict) else type(c.cap.body).__name__}\n"
            f"sample_items: {sample}\n")


SYSTEM = """You reverse-engineer company career-portal APIs.
You get JSON responses captured while a careers page loaded. Pick the one that lists job postings
(not filters/facets/locations/navigation) and describe how to page through ALL jobs.
Return JSON:
{"candidate": <int index, or -1 if none is a job list>,
 "jobs_path": "<dotted path to the list in the response>",
 "total_path": "<dotted path to total count or empty>",
 "field_map": {"id": "...", "title": "...", "location": "...", "url": "...", "posted_at": "...",
               "department": "...", "description": "...", "remote": "..."},   // dotted paths inside ONE item; omit unknown
 "url_template": "<if items lack a full URL: template like https://host/jobs/{id} using item keys, else empty>",
 "pagination": "offset" | "page" | "cursor" | "none",
 "page_param": "<param name; dotted path if inside a JSON body e.g. variables.offset>",
 "page_in": "query" | "body",
 "page_size": <int>, "page_size_param": "<name or empty>", "page_start": <0 or 1 for page-number paging>,
 "cursor_path": "<dotted path to next cursor in the response, for cursor paging>"}
If the request has no paging params but total > items, propose the most likely param to add."""


def llm_refine(cands: list[Candidate], llm: LLM, domain: str, page_url: str) -> Recipe | None:
    user = f"Careers page: {page_url}\n\n" + "\n".join(_summarize(c, i) for i, c in enumerate(cands))
    ans = llm.json(SYSTEM, user, smart=True, max_tokens=1500)
    if not isinstance(ans, dict):
        return None
    idx = ans.get("candidate", -1)
    if not isinstance(idx, int) or not 0 <= idx < len(cands):
        return None
    base = heuristic_recipe(cands[idx], domain)
    upd = {k: ans[k] for k in ("jobs_path", "total_path", "url_template", "pagination", "page_param", "page_in",
                               "page_size", "page_size_param", "page_start", "cursor_path")
           if ans.get(k) not in (None, "")}
    fm = {k: v for k, v in (ans.get("field_map") or {}).items() if isinstance(v, str) and v}
    if fm:
        upd["field_map"] = {**base.field_map, **fm}
    try:
        return Recipe.model_validate({**base.model_dump(), **upd})
    except Exception:
        return base
