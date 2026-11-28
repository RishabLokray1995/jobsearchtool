"""Small helpers: dotted-path access, HTML stripping, date parsing, polite HTTP client."""
from __future__ import annotations

import html
import re
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode

import httpx

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)


def get_path(obj: Any, path: str, default: Any = None) -> Any:
    """Resolve a dotted path like "data.jobs.0.title" against nested dicts/lists."""
    if not path:
        return obj
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict):
            if part not in cur:
                return default
            cur = cur[part]
        elif isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return default
        else:
            return default
    return cur


def set_path(obj: Any, path: str, value: Any) -> None:
    """Set a dotted path ("requests.0.params") inside nested dicts/lists, creating dicts as needed."""
    parts = path.split(".")
    cur = obj
    for part in parts[:-1]:
        if isinstance(cur, list):
            cur = cur[int(part)]
        else:
            cur = cur.setdefault(part, {})
    if isinstance(cur, list):
        cur[int(parts[-1])] = value
    else:
        cur[parts[-1]] = value


# A param can live inside a URL-encoded string field of a JSON body, e.g. Algolia's
# {"requests": [{"params": "hitsPerPage=25&page=0"}]}. Such params are addressed as
# "<dotted path to the string>::<key>", e.g. "requests.0.params::page".
ENC_SEP = "::"
_QS_RE = re.compile(r"^[\w.%\[\]-]+=[^\s&]*(&[\w.%\[\]-]+=[^\s&]*)*$")


def looks_like_query_string(value: Any) -> bool:
    return isinstance(value, str) and "=" in value and "://" not in value and bool(_QS_RE.match(value))


def assign_param(body: Any, name: str, value: Any) -> None:
    """set_path that also understands "path::key" params inside encoded strings."""
    if ENC_SEP not in name:
        set_path(body, name, value)
        return
    path, key = name.split(ENC_SEP, 1)
    pairs = parse_qsl(get_path(body, path) or "", keep_blank_values=True)
    if any(k == key for k, _ in pairs):
        pairs = [(k, str(value) if k == key else v) for k, v in pairs]
    else:
        pairs.append((key, str(value)))
    set_path(body, path, urlencode(pairs))


_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def strip_html(text: str | None, limit: int | None = None) -> str:
    if not text:
        return ""
    out = _WS_RE.sub(" ", html.unescape(_TAG_RE.sub(" ", html.unescape(str(text))))).strip()
    return out[:limit] if limit else out


def parse_date(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        ts = value / 1000 if value > 1e11 else value  # ms vs s epoch
        return datetime.fromtimestamp(ts, tz=timezone.utc)
    s = str(value).strip()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    s = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", s)  # "Nov 3rd, 2025"
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y",
                "%b %d %Y", "%B %d %Y", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def text_or_join(value: Any) -> str:
    """Normalise a location-ish field that may be a str, dict, or list."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for k in ("name", "label", "city", "location", "text", "value"):
            if isinstance(value.get(k), str):
                return value[k]
        return ", ".join(str(v) for v in value.values() if isinstance(v, str))
    if isinstance(value, list):
        return " | ".join(filter(None, (text_or_join(v) for v in value)))
    return str(value)


class PoliteClient:
    """httpx client with a delay between requests to the same host. On 429/503 it honours
    Retry-After (or backs off exponentially), retries, and permanently slows that host down."""

    RETRY_STATUSES = (429, 503)

    def __init__(self, delay: float = 0.6, timeout: float = 30.0, retries: int = 4):
        self.delay = delay
        self.retries = retries
        self._last: dict[str, float] = {}
        self._slow: dict[str, float] = {}  # per-host extra delay learned from rate limiting
        self.client = httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/plain, */*"},
        )

    def _wait(self, url: str) -> None:
        host = httpx.URL(url).host
        last = self._last.get(host)
        if last is not None:
            gap = time.monotonic() - last
            need = max(self.delay, self._slow.get(host, 0.0))
            if gap < need:
                time.sleep(need - gap)
        self._last[host] = time.monotonic()

    @staticmethod
    def _retry_after(r: httpx.Response, attempt: int) -> float:
        try:
            return min(float(r.headers["Retry-After"]), 60.0)
        except (KeyError, ValueError):
            return min(2.0 * 2 ** attempt, 30.0)

    def request(self, method: str, url: str, **kw) -> httpx.Response:
        host = httpx.URL(url).host
        for attempt in range(self.retries + 1):
            self._wait(url)
            r = self.client.request(method, url, **kw)
            if r.status_code not in self.RETRY_STATUSES or attempt == self.retries:
                return r
            self._slow[host] = max(self._slow.get(host, self.delay), self.delay) * 2
            if self.delay:  # delay=0 is the test-suite setting: don't sleep
                time.sleep(self._retry_after(r, attempt))
        return r

    def get(self, url: str, **kw) -> httpx.Response:
        return self.request("GET", url, **kw)

    def post(self, url: str, **kw) -> httpx.Response:
        return self.request("POST", url, **kw)

    def close(self) -> None:
        self.client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
