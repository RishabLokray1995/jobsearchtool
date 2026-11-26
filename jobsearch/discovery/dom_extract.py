"""Tier 3: extract jobs from the rendered page when there is no usable JSON API.

Order of attempts:
  a) schema.org JobPosting JSON-LD embedded in the page (no LLM).
  b) Link-pattern extraction: group every <a> by URL "shape"
     (/jobs/123/foo -> /jobs/*/*). Job listings are the large group of
     similarly-shaped links. The LLM (if available) just picks the right group
     and the pagination control; extraction itself is deterministic and the
     pattern is cached as a recipe, so later runs need no LLM.
  c) Last resort: LLM reads the visible page text and lists the jobs.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from urllib.parse import urlparse

from ..browser import BrowserSession
from ..llm import LLM
from ..models import Job, Recipe
from ..util import parse_date, strip_html, text_or_join

JOBISH = re.compile(r"job|career|position|opening|requisition|vacanc|posting|role|opportunit|req", re.I)
DETAIL_SEG = re.compile(r"^(jobs?|positions?|postings?|openings?|requisitions?|vacanc(y|ies)|job-?details?|jobdetail)$", re.I)
NAV_TEXT = re.compile(r"^(home|about|blog|login|sign in|apply|privacy|terms|cookie|contact|benefits|teams?|"
                      r"locations?|students?|life at|culture|faq|news|press|events|search|menu|next|previous|\d+)$", re.I)


_COUNT_RES = [
    re.compile(r"\bof\s+([\d,]+)\s+(?:results|jobs|positions|openings|roles)\b", re.I),   # "1-20 of 553 jobs"
    re.compile(r"\b([\d,]+)\s+(?:open\s+)?(?:results|jobs|positions|openings|roles|opportunities)\s+(?:found|for|match)", re.I),
    re.compile(r"^\s*([\d,]+)\s+(?:results|jobs|positions|openings|roles)\b", re.I | re.M),  # "553 Results ..."
]


def reported_total(text: str) -> int | None:
    """The listing page's own count ("553 Results for ...", "1-20 of 553 jobs"), if it shows one."""
    for rx in _COUNT_RES:
        m = rx.search(text)
        if m:
            n = int(m.group(1).replace(",", ""))
            if 0 < n < 200000:
                return n
    return None


# ---------------------------------------------------------------------------- (a) JSON-LD
def _jsonld_objects(data):
    if isinstance(data, list):
        for d in data:
            yield from _jsonld_objects(d)
    elif isinstance(data, dict):
        yield data
        for key in ("@graph", "itemListElement", "item"):
            if key in data:
                yield from _jsonld_objects(data[key])


def _ld_location(jl) -> str:
    out = []
    for loc in jl if isinstance(jl, list) else [jl]:
        if not isinstance(loc, dict):
            continue
        addr = loc.get("address") or {}
        if isinstance(addr, dict):
            out.append(", ".join(filter(None, [text_or_join(addr.get(k)) for k in
                                                ("addressLocality", "addressRegion", "addressCountry")])))
        else:
            out.append(text_or_join(addr))
    return " | ".join(filter(None, out))


def jobs_from_jsonld(blobs: list[str], page_url: str, domain: str) -> list[Job]:
    jobs = []
    for text in blobs:
        try:
            data = json.loads(text)
        except ValueError:
            continue
        for obj in _jsonld_objects(data):
            t = obj.get("@type")
            if not (t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t)):
                continue
            ident = obj.get("identifier")
            ident = ident.get("value") if isinstance(ident, dict) else ident
            url = obj.get("url") or page_url
            loc = _ld_location(obj.get("jobLocation"))
            remote = "TELECOMMUTE" in str(obj.get("jobLocationType", "")).upper()
            sal = obj.get("baseSalary") or {}
            sal_v = sal.get("value") if isinstance(sal, dict) else None
            jobs.append(Job(
                id=str(ident or hashlib.md5(f"{obj.get('title')}|{url}".encode()).hexdigest()[:12]),
                title=strip_html(obj.get("title")),
                company=text_or_join((obj.get("hiringOrganization") or {}).get("name")) or domain,
                location=loc or ("Remote" if remote else ""),
                remote=remote or None,
                url=url,
                posted_at=parse_date(obj.get("datePosted")),
                description=strip_html(obj.get("description"), 6000),
                salary=(f"{sal_v.get('minValue', '')}-{sal_v.get('maxValue', '')} {sal.get('currency', '')}"
                        if isinstance(sal_v, dict) else ""),
                source="json-ld",
            ))
    return jobs


def page_jsonld(session: BrowserSession) -> list[str]:
    return session.page.evaluate(
        "() => Array.from(document.querySelectorAll('script[type=\"application/ld+json\"]')).map(s => s.textContent)")


# ---------------------------------------------------------------------------- (b) link patterns
def href_shape(href: str) -> str:
    u = urlparse(href)
    segs = [s for s in u.path.split("/") if s]
    shaped, after_job = [], False
    for i, s in enumerate(segs):
        if after_job or re.search(r"\d", s) or (i == len(segs) - 1 and len(segs) > 1 and "-" in s):
            shaped.append("*")  # /job/dearborn/software-engineer/48560/123 -> /job/*/*/*/*
        else:
            shaped.append(s.lower())
            after_job = bool(DETAIL_SEG.match(s)) and i < len(segs) - 1
    qkeys = sorted(k for k in re.findall(r"([\w-]+)=", u.query) if JOBISH.search(k) or k.lower() in ("id", "jid", "gh_jid"))
    return f"{u.hostname}/{'/'.join(shaped)}" + (f"?{'&'.join(qkeys)}" if qkeys else "")


def shape_regex(shape: str) -> str:
    host_path, _, q = shape.partition("?")
    host, _, path = host_path.partition("/")
    parts = [r"[^/?#]+" if s == "*" else re.escape(s) for s in path.split("/") if s]
    base = rf"https?://{re.escape(host)}/" + "/".join(parts) + r"/?"
    if not q:
        return rf"^{base}(?:[?#].*)?$"
    # require each job-ish query key to be present, in any order
    look = "".join(rf"(?=.*[?&]{re.escape(k)}=)" for k in q.split("&"))
    return rf"^{look}{base}\?.*$"


def group_anchors(anchors: list[dict], page_url: str) -> list[dict]:
    groups: dict[str, dict[str, dict]] = defaultdict(dict)
    for a in anchors:
        text = a["text"].split("\n")[0].strip()
        if len(text) < 3 or NAV_TEXT.match(text) or a["href"].split("#")[0] == page_url.split("#")[0]:
            continue
        groups[href_shape(a["href"])].setdefault(a["href"].split("#")[0], a)
    out = []
    for shape, by_href in groups.items():
        n = len(by_href)
        if n < 2:
            continue
        texts = [a["text"].split("\n")[0] for a in by_href.values()]
        avg = sum(map(len, texts)) / n
        score = min(n, 50) / 5 + (4 if JOBISH.search(shape) else 0) + (1 if 12 <= avg <= 120 else -2)
        score += 1 if len(set(texts)) == n else 0  # job titles are mostly distinct
        out.append({"shape": shape, "regex": shape_regex(shape), "count": n, "score": score,
                    "anchors": list(by_href.values())})
    out.sort(key=lambda g: -g["score"])
    return out


BOILERPLATE = re.compile(r"^(learn more about|read more about|more about|view job:?|view details for|"
                         r"apply (now )?(for|to)|details for|job details:?|open)\s+", re.I)
GENERIC = re.compile(r"^(learn more|read more|view( job| details)?|details|apply( now)?|more info|see job|open)$", re.I)
STRONG_LOC = re.compile(r"remote|hybrid|(?-i:,\s*[A-Z]{2}\b)|\b(usa|united states|india|united kingdom|uk|germany|"
                        r"canada|ireland|singapore|japan|china|france|netherlands|australia|israel|brazil|mexico)\b", re.I)
WEAK_LOC = re.compile(r"\b[A-Z][a-z]+,\s*[A-Z]")


def anchor_to_job(a: dict, domain: str) -> Job:
    card_lines = [l.strip() for l in a.get("card", "").split("\n") if l.strip()]
    title = BOILERPLATE.sub("", a["text"].split("\n")[0].strip())
    if GENERIC.match(title) and card_lines:
        title = BOILERPLATE.sub("", card_lines[0])
    lines = [l for l in card_lines if l != title and BOILERPLATE.sub("", l) != title and not GENERIC.match(l)]
    short = [l for l in lines if len(l) < 80 and l.count(",") <= 4 and not l.endswith(".")]
    loc = next((l for l in short if STRONG_LOC.search(l)), "") or next((l for l in short if WEAK_LOC.search(l)), "")
    return Job(id=a["href"], title=title, company=domain, location=loc,
               remote=True if "remote" in loc.lower() else None, url=a["href"],
               description=" | ".join(lines)[:1000], source="dom")


DOM_SYSTEM = """You help scrape a company careers page. Given groups of similar links found on the page,
pick the group whose links are individual job postings (not categories, locations, teams or nav).
Also pick, from the listed controls, the one that loads the next page / more jobs (or empty).
Return JSON: {"group": <index or -1>, "next": "<exact control text or empty>"}"""


def choose_group(groups: list[dict], controls: list[str], llm: LLM | None, page_url: str) -> tuple[dict | None, str]:
    top = groups[:6]
    if not top:
        return None, ""
    heuristic_next = next((c for c in controls if re.search(r"next|more", c, re.I)), "")
    if llm and llm.available:
        desc = "\n".join(
            f"[{i}] shape={g['shape']} count={g['count']} examples=" +
            json.dumps([(a['text'].split(chr(10))[0][:80], a['href'][:120]) for a in g['anchors'][:4]])
            for i, g in enumerate(top))
        try:
            ans = llm.json(DOM_SYSTEM, f"Page: {page_url}\nLink groups:\n{desc}\nControls: {controls}", max_tokens=300)
            idx = ans.get("group", -1)
            nxt = ans.get("next") or ""
            return (top[idx] if isinstance(idx, int) and 0 <= idx < len(top) else None), (nxt if nxt in controls else "")
        except Exception:
            pass
    g = top[0]
    return (g if g["score"] >= 5 and g["count"] >= 3 else None), heuristic_next


def extract_by_pattern(session: BrowserSession, link_regex: str, next_text: str, domain: str,
                       max_pages: int = 100, log=lambda *_: None) -> list[Job]:
    rx = re.compile(link_regex)
    jobs: dict[str, Job] = {}

    def harvest() -> int:
        before = len(jobs)
        for a in session.collect_anchors():
            href = a["href"].split("#")[0]
            if rx.match(href) and href not in jobs and len(a["text"].strip()) >= 3:
                jobs[href] = anchor_to_job({**a, "href": href}, domain)
        return len(jobs) - before

    session.scroll_to_bottom(2)
    harvest()
    reloaded = False
    page = 0
    while page < max_pages:
        if not next_text:
            break
        clicked = session.click_text(next_text)
        # AJAX pagination can lag behind "network idle": poll for new job links before giving up.
        new = 0
        for _ in range(8 if clicked else 1):
            new = harvest()
            if new:
                break
            session.page.wait_for_timeout(1000)
        if clicked and not new:
            session.scroll_to_bottom(1)  # infinite-scroll style "load more"
            new = harvest()
        if not new:
            if page == 0 and not reloaded:
                # SPA state after an in-page search can break pagination; a fresh load of the
                # current URL usually restores it.
                reloaded = True
                log("  'next' had no effect; reloading the results URL and retrying")
                session.goto(session.page.url)
                session.scroll_to_bottom(2)
                harvest()
                continue
            break
        page += 1
        log(f"  page {page + 1}: {len(jobs)} jobs so far")
    return list(jobs.values())


# ---------------------------------------------------------------------------- (c) LLM reads the page
TEXT_SYSTEM = """Extract job postings from this careers page text. Return JSON:
{"jobs": [{"title": "...", "location": "...", "department": "..."}]}. Only real job postings; [] if none."""


def extract_by_llm_text(session: BrowserSession, llm: LLM, domain: str) -> list[Job]:
    text = session.visible_text(15000)
    ans = llm.json(TEXT_SYSTEM, f"URL: {session.page.url}\n\n{text}", max_tokens=4000)
    out = []
    for j in (ans or {}).get("jobs", []) if isinstance(ans, dict) else []:
        if j.get("title"):
            out.append(Job(id=hashlib.md5(f"{j['title']}|{j.get('location')}".encode()).hexdigest()[:12],
                           title=j["title"], location=j.get("location") or "", department=j.get("department") or "",
                           company=domain, url=session.page.url, source="llm-text"))
    return out


def dom_tier(session: BrowserSession, llm: LLM | None, domain: str, log=lambda *_: None) -> tuple[list[Job], Recipe | None]:
    page_url = session.page.url
    ld = jobs_from_jsonld(page_jsonld(session), page_url, domain)
    if len(ld) >= 2:
        log(f"found {len(ld)} jobs in JSON-LD")
        return ld, None

    groups = group_anchors(session.collect_anchors(), page_url)
    group, next_text = choose_group(groups, session.next_controls(), llm, page_url)
    if group:
        log(f"job links look like {group['shape']} ({group['count']} on first page); next control: {next_text!r}")
        jobs = extract_by_pattern(session, group["regex"], next_text, domain, log=log)
        if jobs:
            return jobs, Recipe(domain=domain, kind="dom", page_url=page_url,
                                link_pattern=group["regex"], next_text=next_text)

    if llm and llm.available:
        log("falling back to LLM reading the page text")
        return extract_by_llm_text(session, llm, domain), None
    return [], None
