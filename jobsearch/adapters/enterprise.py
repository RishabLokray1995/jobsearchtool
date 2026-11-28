"""Adapters for enterprise ATSes with paginated JSON APIs: Workday, Eightfold, Oracle Recruiting Cloud."""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from urllib.parse import parse_qs, quote, unquote, urlparse

from ..models import Job
from ..util import parse_date, strip_html, text_or_join
from .base import Adapter

_LOCALE_RE = re.compile(r"^[a-z]{2}(-[A-Za-z]{2})?$")


# --------------------------------------------------------------------------- Workday
def parse_workday_posted(text: str | None) -> datetime | None:
    """Workday gives relative dates: 'Posted Today', 'Posted Yesterday', 'Posted 5 Days Ago', 'Posted 30+ Days Ago'."""
    if not text:
        return None
    t = text.lower()
    now = datetime.now().astimezone()  # local time, so "Posted Today" shows today's date
    if "today" in t:
        return now
    if "yesterday" in t:
        return now - timedelta(days=1)
    m = re.search(r"(\d+)\+?\s*day", t)
    return now - timedelta(days=int(m.group(1))) if m else None


class Workday(Adapter):
    name = "workday"
    PAGE = 20  # Workday rejects limit > 20

    def match(self, url):
        u = urlparse(url)
        host = u.hostname or ""
        parts = [p for p in u.path.split("/") if p]
        if host.endswith(".myworkdayjobs.com"):
            tenant = host.split(".")[0]
            if parts[:2] == ["wday", "cxs"] and len(parts) >= 4:
                return {"host": host, "tenant": parts[2], "site": parts[3]}
            parts = [p for p in parts if not _LOCALE_RE.match(p)]
            if parts and parts[0] not in ("wday", "job"):
                return {"host": host, "tenant": tenant, "site": parts[0]}
            return None
        if host.endswith(".myworkdaysite.com"):
            # wd3.myworkdaysite.com/[en-US/]recruiting/{tenant}/{site}
            parts = [p for p in parts if not _LOCALE_RE.match(p)]
            if parts[:2] == ["wday", "cxs"] and len(parts) >= 4:
                return {"host": host, "tenant": parts[2], "site": parts[3]}
            if len(parts) >= 3 and parts[0] == "recruiting":
                return {"host": host, "tenant": parts[1], "site": parts[2]}
        return None

    def _api(self, p):
        return f"https://{p['host']}/wday/cxs/{p['tenant']}/{p['site']}"

    def _public(self, p):
        if p["host"].endswith(".myworkdaysite.com"):
            return f"https://{p['host']}/recruiting/{p['tenant']}/{p['site']}"
        return f"https://{p['host']}/{p['site']}"

    def fetch_all(self, params, client, search_text=""):
        api = self._api(params)
        jobs, offset, total = [], 0, None
        self.last_total = None
        while True:
            body = {"appliedFacets": {}, "limit": self.PAGE, "offset": offset, "searchText": search_text}
            r = client.post(f"{api}/jobs", json=body, headers={"Content-Type": "application/json"})
            if r.status_code >= 400 and jobs:
                break  # still failing after retries; last_total lets the pipeline flag the run as incomplete
            r.raise_for_status()
            data = r.json()
            if total is None or data.get("total"):
                total = data.get("total") or total  # only reliable on the first page
            self.last_total = total
            posts = data.get("jobPostings") or []
            for j in posts:
                path = j.get("externalPath", "")
                req_id = (j.get("bulletFields") or [path.rsplit("_", 1)[-1]])[0]
                loc = j.get("locationsText", "")
                jobs.append(Job(
                    id=str(req_id or path),
                    title=j.get("title", ""),
                    company=params["tenant"],
                    location=loc,
                    remote=("remote" in (loc + " " + str(j.get("remoteType", ""))).lower()) or None,
                    url=self._public(params) + path,
                    posted_at=parse_workday_posted(j.get("postedOn")),
                    source=self.name,
                ))
            offset += self.PAGE
            if not posts or (total and offset >= total) or offset >= 10000:
                break
        return jobs

    def fetch_details(self, jobs, params, client):
        api = self._api(params)
        base = self._public(params)
        for job in jobs:
            if job.description or not job.url.startswith(base):
                continue
            path = job.url[len(base):]
            try:
                r = client.get(f"{api}{path}")
                info = r.json().get("jobPostingInfo") or {}
                job.description = strip_html(info.get("jobDescription"), 6000)
                job.posted_at = parse_date(info.get("startDate")) or job.posted_at
                rt = str(info.get("remoteType") or "").lower()
                if rt:
                    job.remote = True if "remote" in rt else job.remote
            except Exception:
                continue


# --------------------------------------------------------------------------- Eightfold
class Eightfold(Adapter):
    name = "eightfold"

    def match(self, url):
        u = urlparse(url)
        host = u.hostname or ""
        q = parse_qs(u.query)
        domain = q.get("domain", [None])[0]
        if "/api/apply/v2/jobs" in u.path and domain:
            return {"host": host, "domain": domain}
        if host.endswith(".eightfold.ai") and u.path.startswith("/careers"):
            return {"host": host, "domain": domain or host.split(".")[0] + ".com"}
        return None

    def fetch_all(self, params, client, search_text=""):
        api = f"https://{params['host']}/api/apply/v2/jobs"
        jobs, start, num, total = [], 0, 50, None
        for _ in range(500):
            q = {"domain": params["domain"], "start": start, "num": num, "sort_by": "relevance"}
            if search_text:
                q["query"] = search_text
            r = client.get(api, params=q)
            r.raise_for_status()
            data = r.json()
            total = data.get("count", total)
            positions = data.get("positions") or []
            for j in positions:
                wlo = str(j.get("work_location_option") or "").lower()
                jobs.append(Job(
                    id=str(j["id"]),
                    title=j.get("name", ""),
                    company=params["domain"],
                    location=" | ".join(j.get("locations") or []) or j.get("location", ""),
                    remote=True if wlo == "remote" else (False if wlo == "onsite" else None),
                    department=j.get("department") or "",
                    url=j.get("canonicalPositionUrl") or f"https://{params['host']}/careers/job/{j['id']}",
                    posted_at=parse_date(j.get("t_create")),
                    description=strip_html(j.get("job_description"), 6000),
                    source=self.name,
                ))
            start += len(positions)  # server may clamp `num`, so advance by what we got
            if not positions or (total is not None and start >= total):
                break
        return jobs

    def fetch_details(self, jobs, params, client):
        for job in jobs:
            if job.description:
                continue
            try:
                r = client.get(f"https://{params['host']}/api/apply/v2/jobs/{job.id}",
                               params={"domain": params["domain"]})
                job.description = strip_html(r.json().get("job_description"), 6000)
            except Exception:
                continue


# --------------------------------------------------------------------------- Oracle Recruiting Cloud
class OracleRC(Adapter):
    name = "oracle"
    PAGE = 25

    def match(self, url):
        u = urlparse(url)
        host = u.hostname or ""
        m = re.search(r"/hcmUI/CandidateExperience/(?:[a-z]{2}(?:-[A-Za-z]{2})?/)?sites/([^/?#]+)", u.path)
        if m:
            return {"host": host, "site": m.group(1)}
        if "recruitingCEJobRequisitions" in u.path:
            m = re.search(r"siteNumber=([^,;&]+)", unquote(u.query))
            if m:
                return {"host": host, "site": m.group(1)}
        return None

    def fetch_all(self, params, client, search_text=""):
        host, site = params["host"], params["site"]
        jobs, offset, total = [], 0, None
        while True:
            finder = (f"findReqs;siteNumber={site},facetsList=LOCATIONS,limit={self.PAGE},"
                      f"offset={offset},sortBy=POSTING_DATES_DESC")
            if search_text:
                finder += f",keyword={quote(search_text)}"
            url = (f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
                   f"?onlyData=true&expand=requisitionList.secondaryLocations&finder={finder}")
            r = client.get(url)
            r.raise_for_status()
            items = r.json().get("items") or [{}]
            block = items[0]
            total = block.get("TotalJobsCount", total)
            reqs = block.get("requisitionList") or []
            for j in reqs:
                wt = str(j.get("WorkplaceType") or "").lower()
                locs = [j.get("PrimaryLocation", "")] + [text_or_join(s.get("Name")) for s in j.get("secondaryLocations") or []]
                jobs.append(Job(
                    id=str(j["Id"]),
                    title=j.get("Title", ""),
                    company=site,
                    location=" | ".join(filter(None, locs)),
                    remote=True if "remote" in wt else (False if "on-site" in wt or "onsite" in wt else None),
                    department=j.get("JobFamily") or j.get("Organization") or "",
                    url=f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{j['Id']}",
                    posted_at=parse_date(j.get("PostedDate")),
                    description=strip_html(j.get("ShortDescriptionStr"), 6000),
                    source=self.name,
                ))
            offset += self.PAGE
            if not reqs or (total is not None and offset >= total):
                break
        return jobs

    def fetch_details(self, jobs, params, client):
        host, site = params["host"], params["site"]
        for job in jobs:
            if len(job.description) > 400:
                continue
            try:
                url = (f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails"
                       f"?expand=all&onlyData=true&finder=ById;Id=%22{job.id}%22,siteNumber={site}")
                item = (client.get(url).json().get("items") or [{}])[0]
                job.description = strip_html(
                    " ".join(filter(None, [item.get("ExternalDescriptionStr"),
                                           item.get("ExternalQualificationsStr"),
                                           item.get("ExternalResponsibilitiesStr")])), 6000) or job.description
            except Exception:
                continue
