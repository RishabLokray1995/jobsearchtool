"""Orchestration: cached recipe -> known ATS -> API discovery -> DOM extraction -> filter -> score."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import urlparse

from . import recipes
from .adapters import Adapter, get_adapter, match_url
from .browser import BrowserSession
from .detect import detect, urls_from_html
from .discovery.api_discovery import heuristic_recipe, llm_refine, rank_candidates
from .discovery.dom_extract import dom_tier, extract_by_pattern, reported_total
from .discovery.replay import browser_fetcher, bump_page_size, httpx_fetcher, replay
from .llm import LLM
from .match.filters import apply_filters, dedupe
from .match.scorer import score_jobs
from .models import Criteria, Job, Recipe
from .util import PoliteClient

Log = Callable[[str], None]
STRONG_CANDIDATE = 9.0  # api_discovery score above which we stop exploring the page
MIN_HEURISTIC = 8.0  # without LLM confirmation, only replay candidates at least this job-like


@dataclass
class Fetched:
    jobs: list[Job]
    tier: str
    detail: str = ""
    adapter: Adapter | None = None
    adapter_params: dict = field(default_factory=dict)
    expected_total: int | None = None  # how many jobs the site says it has, when known
    blocked_status: int | None = None  # HTTP status when the site refused automated access (401/403/429)


BLOCK_STATUSES = (401, 403, 429)


@dataclass
class Options:
    use_llm: bool = True
    headless: bool = True
    refresh: bool = False
    log: Log = print


def _domain(url: str) -> str:
    return (urlparse(url).hostname or url).removeprefix("www.")


# ---------------------------------------------------------------------------- tiers
def _via_adapter(adapter: Adapter, params: dict, client: PoliteClient, c: Criteria, domain: str, log: Log) -> Fetched:
    log(f"[tier 1] {adapter.name} board {params} — calling its public API")
    jobs = adapter.fetch_all(params, client, search_text=c.search_text)
    recipes.put(Recipe(domain=domain, kind="ats", adapter=adapter.name, adapter_params=params))
    return Fetched(jobs, "ats", adapter.name, adapter, params, expected_total=adapter.last_total)


def _try_api(session: BrowserSession, llm: LLM | None, client: PoliteClient, c: Criteria, domain: str,
             log: Log) -> Fetched | None:
    cands = rank_candidates(session.captured)
    if not cands:
        return None
    log(f"[tier 2] {len(cands)} candidate job APIs in captured traffic; best: "
        f"{cands[0].cap.method} {cands[0].cap.url[:100]} (score {cands[0].score:.0f}, {len(cands[0].items)} items)")
    attempts: list[Recipe] = []
    if llm and llm.available:
        try:
            r = llm_refine(cands, llm, domain, session.page.url)
            if r:
                attempts.append(r)
            else:
                log("  LLM says none of the captured responses is a job list")
        except Exception as e:
            log(f"  LLM refinement failed ({e}); using heuristics")
    attempts += [heuristic_recipe(c, domain) for c in cands[:3] if c.score >= MIN_HEURISTIC]
    best: tuple[Recipe, list[Job], int | None] | None = None
    for r in attempts:
        r.page_url = session.page.url
        # Plain HTTP first (fast, no browser needed next time); in-page fetch keeps cookies/CSRF if that's blocked.
        for transport, fetcher in (("httpx", httpx_fetcher(client)), ("browser", browser_fetcher(session))):
            stats: dict = {}
            try:
                bump_page_size(r, fetcher)
                jobs = replay(r, fetcher, log=log, stats=stats)
            except Exception as e:
                log(f"  replay via {transport} failed: {e}")
                continue
            if not jobs:
                continue
            r.needs_browser = transport == "browser"
            total = stats.get("total")
            log(f"  replayed {r.method} {r.url[:90]} via {transport}: {len(jobs)} jobs"
                + (f" of {total} reported" if total else "")
                + f" (pagination={r.pagination}{', ' + r.page_param if r.page_param else ''})")
            if best is None or len(jobs) > len(best[1]):
                best = (r, jobs, total)
            break
        if best and not _incomplete(len(best[1]), best[2]):
            break  # complete result; no need to try weaker candidates
    if not best:
        return None
    r, jobs, total = best
    if ats := _ats_behind(jobs, client, c, domain, log):
        return ats
    recipes.put(r)
    return Fetched(jobs, "api", r.url, expected_total=total)


def _incomplete(got: int, expected: int | None) -> bool:
    return bool(expected) and got < expected * 0.95


def _ats_behind(jobs: list[Job], client: PoliteClient, c: Criteria, domain: str, log: Log) -> Fetched | None:
    """If a discovered API's job URLs point at a known ATS board (e.g. a site search index fed by
    Greenhouse), use that ATS's own API instead: it is complete and includes descriptions."""
    hits = detect([j.url for j in jobs if j.url])
    if not hits:
        return None
    adapter, params = hits[0]
    try:
        ats_jobs = adapter.fetch_all(params, client, search_text=c.search_text)
    except Exception as e:
        log(f"  job links point to {adapter.name} {params}, but its API failed ({e}); keeping discovered API")
        return None
    if len(ats_jobs) < len(jobs) * 0.9:
        log(f"  job links point to {adapter.name} {params}, but it lists fewer jobs "
            f"({len(ats_jobs)} vs {len(jobs)}); keeping discovered API")
        return None
    log(f"  job links point to a {adapter.name} board {params}: using its API instead ({len(ats_jobs)} jobs)")
    recipes.put(Recipe(domain=domain, kind="ats", adapter=adapter.name, adapter_params=params))
    return Fetched(ats_jobs, "ats", adapter.name, adapter, params)


def _run_recipe(r: Recipe, client: PoliteClient, c: Criteria, opts: Options) -> Fetched | None:
    log = opts.log
    if r.kind == "ats":
        a = get_adapter(r.adapter)
        if not a:
            return None
        log(f"[cache] {r.domain} is a {a.name} board")
        return Fetched(a.fetch_all(r.adapter_params, client, search_text=c.search_text), "ats", a.name, a,
                       r.adapter_params, expected_total=a.last_total)
    if r.kind == "api" and not r.needs_browser:
        log(f"[cache] replaying known API {r.url[:90]}")
        stats: dict = {}
        try:
            jobs = replay(r, httpx_fetcher(client), log=log, stats=stats)
            if jobs:
                return Fetched(jobs, "api", r.url, expected_total=stats.get("total"))
        except Exception as e:
            log(f"  direct replay failed ({e}); retrying inside a browser")
    with BrowserSession(headless=opts.headless) as s:
        s.goto(r.page_url or f"https://{r.domain}")
        if r.kind == "api":
            stats = {}
            jobs = replay(r, browser_fetcher(s), log=log, stats=stats)
            return Fetched(jobs, "api", r.url, expected_total=stats.get("total")) if jobs else None
        log(f"[cache] extracting links matching {r.link_pattern}")
        expected = reported_total(s.visible_text(20000))
        jobs = extract_by_pattern(s, r.link_pattern, r.next_text, r.domain, log=log)
        return Fetched(jobs, "dom", r.link_pattern, expected_total=expected) if jobs else None


def fetch_jobs(url: str, c: Criteria, opts: Options, llm: LLM | None) -> Fetched:
    log = opts.log
    domain = _domain(url)
    with PoliteClient() as client:
        # 0. cached recipe
        if not opts.refresh and (r := recipes.get(domain)):
            try:
                got = _run_recipe(r, client, c, opts)
                if got and got.jobs:
                    return got
                log("cached recipe returned nothing; rediscovering")
            except Exception as e:
                log(f"cached recipe failed ({e}); rediscovering")

        # 1a. the URL itself is a known ATS
        if hit := match_url(url):
            return _via_adapter(*hit, client, c, domain, log)

        # 1b. static HTML embeds/links a known ATS (cheap: no browser)
        try:
            resp = client.get(url, headers={"Accept": "text/html,*/*"})
            hits = detect([str(resp.url)] + urls_from_html(resp.text, str(resp.url)))
            if hits:
                return _via_adapter(*hits[0], client, c, domain, log)
        except Exception as e:
            log(f"static fetch failed ({e}); using a browser")

        # 2/3. render the page in a browser, capture traffic, explore
        log("[browser] rendering page and capturing network traffic")
        with BrowserSession(headless=opts.headless) as s:
            s.goto(url)

            def ats_in_page() -> Fetched | None:
                hits = detect(s.signal_urls() + urls_from_html(s.html(), s.page.url))
                return _via_adapter(*hits[0], client, c, domain, log) if hits else None

            def strong_api() -> bool:
                cands = rank_candidates(s.captured, top=1)
                return bool(cands) and cands[0].score >= STRONG_CANDIDATE

            if got := ats_in_page():
                return got
            # Explore until a job list shows up: follow "view open roles", run a search, scroll.
            for step, action in (("follow jobs link", s.click_jobs_link),
                                 ("submit search", lambda: s.try_search(c.search_text)),
                                 ("scroll", lambda: (s.scroll_to_bottom(), True)[1])):
                if strong_api():
                    break
                if action():
                    log(f"  explored: {step} -> {s.page.url[:100]}")
                    if got := ats_in_page():
                        return got

            if got := _try_api(s, llm, client, c, domain, log):
                return got

            log("[tier 3] no replayable API; extracting from the page DOM")
            expected = reported_total(s.visible_text(20000))
            jobs, recipe = dom_tier(s, llm, domain, log=log)
            if recipe:
                recipes.put(recipe)
            blocked = s.doc_status if s.doc_status in BLOCK_STATUSES else None
            return Fetched(jobs, "dom", s.page.url, expected_total=expected, blocked_status=blocked)


# ---------------------------------------------------------------------------- full run
def run(url: str, c: Criteria, opts: Options, llm: LLM | None, filter_jobs: bool = True) -> tuple[list[Job], Fetched]:
    fetched = fetch_jobs(url, c, opts, llm)
    jobs = dedupe(fetched.jobs)
    opts.log(f"fetched {len(jobs)} jobs via {fetched.tier} ({fetched.detail})"
             + (f"; site reports {fetched.expected_total}" if fetched.expected_total else ""))
    if _incomplete(len(jobs), fetched.expected_total):
        opts.log(f"WARNING INCOMPLETE: fetched {len(jobs)} of {fetched.expected_total} jobs the site reports. "
                 f"Results are partial. Rerun with --refresh, or investigate and fix the tool (see README).")
    if not jobs and fetched.blocked_status:
        opts.log(f"WARNING BLOCKED: the site answered HTTP {fetched.blocked_status} to automated access, so "
                 f"0 jobs does not mean 0 openings. The block is not bypassed. Try the company's job board "
                 f"directly (e.g. its Workday, Greenhouse, Lever or iCIMS page) and rerun with that URL.")
    elif not jobs:
        opts.log("WARNING NO JOBS: nothing was extracted. That usually means extraction failed, not that the "
                 "company has no openings. Rerun with the site's job-search page URL, use --refresh, or "
                 "investigate and fix the tool (see README).")
    if not filter_jobs:
        return jobs, fetched
    jobs = apply_filters(jobs, c)
    opts.log(f"{len(jobs)} pass hard filters")
    if not jobs or not (llm and llm.available and c.profile):
        return jobs, fetched

    if fetched.adapter:
        need = [j for j in jobs if not j.description][:200]
        if need:
            opts.log(f"fetching descriptions for {len(need)} jobs")
            with PoliteClient() as client:
                fetched.adapter.fetch_details(need, fetched.adapter_params, client)
    opts.log(f"LLM-scoring {len(jobs)} jobs with {llm.fast_model}")
    jobs = score_jobs(jobs, c, llm, log=opts.log)
    return [j for j in jobs if j.score is None or j.score >= c.min_score], fetched
