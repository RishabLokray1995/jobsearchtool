"""LLM relevance scoring of jobs that survived the hard filters."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

from ..llm import LLM
from ..models import Criteria, Job

SYSTEM = """You are a recruiter matching job postings to a candidate.
Score each job 0-100 for how well it fits the candidate profile and preferences
(role/skills fit, seniority fit, location/remote fit). Be strict: 80+ = strong fit, 60-79 = plausible,
<60 = poor. Give a short reason (max 15 words).
Return JSON: {"scores": [{"id": "<job id>", "score": <int>, "reason": "..."}]}"""


def _prefs(c: Criteria) -> str:
    parts = []
    if c.keywords_any:
        parts.append(f"role keywords: {', '.join(c.keywords_any)}")
    if c.exclude_title:
        parts.append(f"does NOT want: {', '.join(c.exclude_title)}")
    if c.locations:
        parts.append(f"locations: {', '.join(c.locations)}")
    if c.remote != "any":
        parts.append(f"work mode: {c.remote}")
    return "; ".join(parts)


def _score_batch(llm: LLM, c: Criteria, batch: list[Job]) -> dict[str, tuple[int, str]]:
    payload = [{"id": j.id, "title": j.title, "location": j.location, "department": j.department,
                "remote": j.remote, "description": j.description[:900]} for j in batch]
    user = (f"Candidate profile:\n{c.profile or '(none given)'}\n\nPreferences: {_prefs(c)}\n\n"
            f"Jobs:\n{json.dumps(payload, default=str)}")
    ans = llm.json(SYSTEM, user, smart=False, max_tokens=200 + 60 * len(batch))
    out = {}
    for s in (ans.get("scores", []) if isinstance(ans, dict) else ans if isinstance(ans, list) else []):
        try:
            out[str(s["id"])] = (max(0, min(100, int(s["score"]))), str(s.get("reason", ""))[:200])
        except (KeyError, TypeError, ValueError):
            continue
    return out


def score_jobs(jobs: list[Job], c: Criteria, llm: LLM, batch_size: int = 15, workers: int = 4,
               log=lambda *_: None) -> list[Job]:
    batches = [jobs[i:i + batch_size] for i in range(0, len(jobs), batch_size)]

    def run(batch):
        try:
            return _score_batch(llm, c, batch)
        except Exception as e:  # one bad batch shouldn't sink the run
            log(f"scoring batch failed: {e}")
            return {}

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for result in ex.map(run, batches):
            for j in jobs:
                if j.id in result:
                    j.score, j.reason = result[j.id]
    return sorted(jobs, key=lambda j: -(j.score if j.score is not None else -1))
