"""Adapters for ATSes with simple, single-request (or simply paginated) public JSON APIs."""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from ..models import Job
from ..util import parse_date, strip_html, text_or_join
from .base import Adapter

_RESERVED = {"embed", "v1", "api", "jobs", "job", "careers", "job_board", "j", "o", ""}


def _first_segment(url: str) -> str:
    parts = [p for p in urlparse(url).path.split("/") if p]
    return parts[0] if parts else ""


# --------------------------------------------------------------------------- Greenhouse
class Greenhouse(Adapter):
    name = "greenhouse"
    _HOSTS = ("boards.greenhouse.io", "job-boards.greenhouse.io", "boards.eu.greenhouse.io",
              "job-boards.eu.greenhouse.io", "boards-api.greenhouse.io")

    def match(self, url: str) -> dict | None:
        u = urlparse(url)
        if not u.hostname or not u.hostname.endswith("greenhouse.io"):
            return None
        q = parse_qs(u.query)
        if "for" in q:  # embed: boards.greenhouse.io/embed/job_board?for=acme
            return {"token": q["for"][0]}
        m = re.search(r"/v1/boards/([^/?#]+)", u.path)
        if m:
            return {"token": m.group(1)}
        if u.hostname in self._HOSTS:
            seg = _first_segment(url)
            if seg and seg not in _RESERVED:
                return {"token": seg}
        return None

    def fetch_all(self, params, client, search_text=""):
        token = params["token"]
        r = client.get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs", params={"content": "true"})
        r.raise_for_status()
        jobs = []
        for j in r.json().get("jobs", []):
            loc = text_or_join(j.get("location"))
            jobs.append(Job(
                id=str(j["id"]),
                title=j.get("title", ""),
                company=j.get("company_name") or token,
                location=loc,
                remote=("remote" in loc.lower()) or None,
                department=", ".join(d.get("name", "") for d in j.get("departments") or []),
                url=j.get("absolute_url", ""),
                posted_at=parse_date(j.get("first_published") or j.get("updated_at")),
                description=strip_html(j.get("content"), 6000),
                source=self.name,
            ))
        return jobs


# --------------------------------------------------------------------------- Lever
class Lever(Adapter):
    name = "lever"

    def match(self, url):
        u = urlparse(url)
        host = u.hostname or ""
        if host in ("jobs.lever.co", "jobs.eu.lever.co"):
            seg = _first_segment(url)
            return {"company": seg, "eu": ".eu." in host} if seg else None
        if host in ("api.lever.co", "api.eu.lever.co"):
            m = re.search(r"/v0/postings/([^/?#]+)", u.path)
            return {"company": m.group(1), "eu": ".eu." in host} if m else None
        return None

    def fetch_all(self, params, client, search_text=""):
        host = "api.eu.lever.co" if params.get("eu") else "api.lever.co"
        company = params["company"]
        jobs, skip, limit = [], 0, 250
        while True:
            r = client.get(f"https://{host}/v0/postings/{company}",
                           params={"mode": "json", "skip": skip, "limit": limit})
            r.raise_for_status()
            batch = r.json()
            for j in batch:
                cat = j.get("categories") or {}
                wt = (j.get("workplaceType") or "").lower()
                sal = j.get("salaryRange") or {}
                jobs.append(Job(
                    id=j["id"],
                    title=j.get("text", ""),
                    company=company,
                    location=" | ".join(cat.get("allLocations") or []) or cat.get("location", ""),
                    remote=True if wt == "remote" else (False if wt in ("onsite", "on-site") else None),
                    department=" / ".join(filter(None, [cat.get("department"), cat.get("team")])),
                    url=j.get("hostedUrl", ""),
                    posted_at=parse_date(j.get("createdAt")),
                    description=(j.get("descriptionPlain") or "")[:6000],
                    salary=f"{sal.get('min')}-{sal.get('max')} {sal.get('currency', '')}".strip() if sal else "",
                    source=self.name,
                ))
            if len(batch) < limit:
                break
            skip += limit
        return jobs


# --------------------------------------------------------------------------- Ashby
class Ashby(Adapter):
    name = "ashby"

    def match(self, url):
        u = urlparse(url)
        if u.hostname == "jobs.ashbyhq.com":
            seg = _first_segment(url)
            return {"org": seg} if seg else None
        if u.hostname == "api.ashbyhq.com":
            m = re.search(r"/job-board/([^/?#]+)", u.path)
            return {"org": m.group(1)} if m else None
        return None

    def fetch_all(self, params, client, search_text=""):
        org = params["org"]
        r = client.get(f"https://api.ashbyhq.com/posting-api/job-board/{org}",
                       params={"includeCompensation": "true"})
        r.raise_for_status()
        jobs = []
        for j in r.json().get("jobs", []):
            if j.get("isListed") is False:
                continue
            locs = [j.get("location", "")] + [text_or_join(s.get("location") if isinstance(s, dict) else s)
                                               for s in j.get("secondaryLocations") or []]
            comp = j.get("compensation") or {}
            wt = (j.get("workplaceType") or "").lower()
            jobs.append(Job(
                id=j["id"],
                title=j.get("title", ""),
                company=org,
                location=" | ".join(filter(None, locs)),
                remote=True if j.get("isRemote") or wt == "remote" else (False if wt == "onsite" else None),
                department=" / ".join(filter(None, [j.get("department"), j.get("team")])),
                url=j.get("jobUrl", ""),
                posted_at=parse_date(j.get("publishedAt")),
                description=(j.get("descriptionPlain") or strip_html(j.get("descriptionHtml")))[:6000],
                salary=comp.get("compensationTierSummary") or comp.get("scrapeableCompensationSalarySummary") or "",
                source=self.name,
            ))
        return jobs


# --------------------------------------------------------------------------- SmartRecruiters
class SmartRecruiters(Adapter):
    name = "smartrecruiters"

    def match(self, url):
        u = urlparse(url)
        host = u.hostname or ""
        if host in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com"):
            seg = _first_segment(url)
            return {"company": seg} if seg and seg.lower() not in ("oneclick-ui", "sr-jobs") else None
        if host == "api.smartrecruiters.com":
            m = re.search(r"/companies/([^/?#]+)", u.path)
            return {"company": m.group(1)} if m else None
        return None

    def fetch_all(self, params, client, search_text=""):
        company = params["company"]
        jobs, offset, limit = [], 0, 100
        while True:
            q = {"limit": limit, "offset": offset}
            if search_text:
                q["q"] = search_text
            r = client.get(f"https://api.smartrecruiters.com/v1/companies/{company}/postings", params=q)
            r.raise_for_status()
            data = r.json()
            content = data.get("content", [])
            for j in content:
                loc = j.get("location") or {}
                jobs.append(Job(
                    id=str(j["id"]),
                    title=j.get("name", ""),
                    company=(j.get("company") or {}).get("name", company),
                    location=loc.get("fullLocation") or ", ".join(
                        filter(None, [loc.get("city"), loc.get("region"), loc.get("country")])),
                    remote=loc.get("remote"),
                    department=(j.get("department") or {}).get("label", ""),
                    url=f"https://jobs.smartrecruiters.com/{company}/{j['id']}",
                    posted_at=parse_date(j.get("releasedDate")),
                    source=self.name,
                ))
            offset += len(content)
            if not content or offset >= data.get("totalFound", 0):
                break
        return jobs

    def fetch_details(self, jobs, params, client):
        company = params["company"]
        for job in jobs:
            if job.description:
                continue
            try:
                r = client.get(f"https://api.smartrecruiters.com/v1/companies/{company}/postings/{job.id}")
                sections = (r.json().get("jobAd") or {}).get("sections") or {}
                job.description = strip_html(" ".join(
                    (s or {}).get("text", "") for s in sections.values()), 6000)
            except Exception:
                continue


# --------------------------------------------------------------------------- Workable
class Workable(Adapter):
    name = "workable"

    def match(self, url):
        u = urlparse(url)
        host = u.hostname or ""
        if host == "apply.workable.com":
            seg = _first_segment(url)
            if seg == "api":
                m = re.search(r"/accounts/([^/?#]+)", u.path)
                return {"account": m.group(1)} if m else None
            return {"account": seg} if seg and seg not in _RESERVED else None
        m = re.match(r"^([a-z0-9-]+)\.workable\.com$", host)
        if m and m.group(1) not in ("www", "apply", "jobs", "help", "resources"):
            return {"account": m.group(1)}
        return None

    def fetch_all(self, params, client, search_text=""):
        acct = params["account"]
        jobs, token = [], None
        url = f"https://apply.workable.com/api/v3/accounts/{acct}/jobs"
        for _ in range(200):
            body: dict[str, Any] = {"query": search_text, "location": [], "department": [],
                                    "worktype": [], "remote": []}
            if token:
                body["token"] = token
            r = client.post(url, json=body)
            r.raise_for_status()
            data = r.json()
            for j in data.get("results", []):
                loc = j.get("location") or {}
                wp = (j.get("workplace") or "").lower()
                jobs.append(Job(
                    id=str(j.get("shortcode") or j.get("id")),
                    title=j.get("title", ""),
                    company=acct,
                    location=", ".join(filter(None, [loc.get("city"), loc.get("region"), loc.get("country")])),
                    remote=True if j.get("remote") or wp == "remote" else (False if wp == "on_site" else None),
                    department=", ".join(j.get("department") or []) if isinstance(j.get("department"), list)
                    else str(j.get("department") or ""),
                    url=f"https://apply.workable.com/{acct}/j/{j.get('shortcode')}/",
                    posted_at=parse_date(j.get("published")),
                    source=self.name,
                ))
            token = data.get("nextPage")
            if not token or not data.get("results"):
                break
        return jobs


# --------------------------------------------------------------------------- Recruitee
class Recruitee(Adapter):
    name = "recruitee"

    def match(self, url):
        m = re.match(r"^([a-z0-9-]+)\.recruitee\.com$", urlparse(url).hostname or "")
        return {"company": m.group(1)} if m and m.group(1) not in ("www", "app", "api") else None

    def fetch_all(self, params, client, search_text=""):
        c = params["company"]
        r = client.get(f"https://{c}.recruitee.com/api/offers/")
        r.raise_for_status()
        jobs = []
        for j in r.json().get("offers", []):
            jobs.append(Job(
                id=str(j["id"]),
                title=j.get("title", ""),
                company=j.get("company_name") or c,
                location=j.get("location") or ", ".join(filter(None, [j.get("city"), j.get("country")])),
                remote=j.get("remote"),
                department=j.get("department") or "",
                url=j.get("careers_url", ""),
                posted_at=parse_date(j.get("published_at") or j.get("created_at")),
                description=strip_html((j.get("description") or "") + " " + (j.get("requirements") or ""), 6000),
                source=self.name,
            ))
        return jobs


# --------------------------------------------------------------------------- BambooHR
class BambooHR(Adapter):
    name = "bamboohr"

    def match(self, url):
        m = re.match(r"^([a-z0-9-]+)\.bamboohr\.com$", urlparse(url).hostname or "")
        return {"company": m.group(1)} if m and m.group(1) not in ("www", "api", "app") else None

    def fetch_all(self, params, client, search_text=""):
        c = params["company"]
        r = client.get(f"https://{c}.bamboohr.com/careers/list")
        r.raise_for_status()
        jobs = []
        for j in r.json().get("result", []):
            loc = j.get("location") or {}
            loc_s = ", ".join(filter(None, [loc.get("city"), loc.get("state")])) if isinstance(loc, dict) else str(loc)
            remote = j.get("isRemote")
            jobs.append(Job(
                id=str(j["id"]),
                title=j.get("jobOpeningName", ""),
                company=c,
                location=loc_s or ("Remote" if remote else ""),
                remote=bool(remote) if remote is not None else None,
                department=j.get("departmentLabel") or "",
                url=f"https://{c}.bamboohr.com/careers/{j['id']}",
                source=self.name,
            ))
        return jobs

    def fetch_details(self, jobs, params, client):
        c = params["company"]
        for job in jobs:
            if job.description:
                continue
            try:
                r = client.get(f"https://{c}.bamboohr.com/careers/{job.id}/detail")
                op = (r.json().get("result") or {}).get("jobOpening") or {}
                job.description = strip_html(op.get("description"), 6000)
                job.posted_at = job.posted_at or parse_date(op.get("datePosted"))
            except Exception:
                continue
