"""ATS fingerprinting.

Vanity career pages (company.com/careers) usually embed, link to, or call a
known ATS. We collect every URL we can see — the input, redirects, iframe/script
srcs, links, raw URLs in the HTML, and (when a browser was used) XHR request
URLs — and run each through the adapter matchers.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Iterable
from urllib.parse import urljoin

from .adapters import Adapter, match_url

_ATTR_URL_RE = re.compile(r"""(?:src|href|action|data-src)\s*=\s*["']([^"']+)["']""", re.I)
_ABS_URL_RE = re.compile(r"""https?://[^\s"'<>\\)]+""")
# Greenhouse JS embed: Grnhse.Settings / "boardToken": "acme" / job_board/js?for=acme
_GH_TOKEN_RE = re.compile(r"""(?:boardToken|board_token)["']?\s*[:=]\s*["']([\w-]+)["']""")


def urls_from_html(html: str, base_url: str) -> list[str]:
    out: list[str] = []
    for m in _ATTR_URL_RE.finditer(html):
        val = m.group(1).strip()
        if val.startswith(("javascript:", "mailto:", "#", "data:")):
            continue
        out.append(urljoin(base_url, val))
    out.extend(m.group(0).rstrip(".,;") for m in _ABS_URL_RE.finditer(html.replace("\\/", "/")))
    out.extend(f"https://boards.greenhouse.io/{t}" for t in _GH_TOKEN_RE.findall(html))
    return out


def detect(urls: Iterable[str]) -> list[tuple[Adapter, dict]]:
    """Return distinct (adapter, params) boards, most-referenced first."""
    counts: Counter[str] = Counter()
    found: dict[str, tuple[Adapter, dict]] = {}
    order: dict[str, int] = {}
    for i, url in enumerate(urls):
        hit = match_url(url)
        if not hit:
            continue
        adapter, params = hit
        key = adapter.key(params)
        counts[key] += 1
        found.setdefault(key, hit)
        order.setdefault(key, i)
    # Most-referenced first; ties broken by first appearance (the input URL comes first).
    keys = sorted(found, key=lambda k: (-counts[k], order[k]))
    return [found[k] for k in keys]
