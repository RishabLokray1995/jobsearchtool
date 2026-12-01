"""Playwright session: page loading, passive network capture, exploration and DOM helpers."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlparse

from playwright.sync_api import Error as PWError
from playwright.sync_api import Page, sync_playwright

from .util import USER_AGENT

BLOCKED_HOST_PARTS = (
    "google-analytics", "googletagmanager", "doubleclick", "googlesyndication", "gstatic", "recaptcha",
    "segment.", "datadoghq", "browser-intake", "hotjar", "onetrust", "cookielaw", "trustarc", "cookiebot",
    "facebook", "fbcdn", "linkedin.com", "licdn", "newrelic", "nr-data", "sentry", "optimizely", "amplitude",
    "mixpanel", "intercom", "drift", "qualtrics", "bing.com", "clarity.ms", "demdex", "adobedtm", "omtrdc",
    "tiktok", "twitter", "reddit.com", "simpli.fi", "pendo", "fullstory", "launchdarkly", "statsig", "split.io", "heap", "cloudflareinsights",
    "hubspot", "hs-analytics", "marketo", "6sc.co", "bizible", "zdassets", "zendesk", "youtube", "vimeo",
    "fonts.", "typekit", "cdn-cgi", "osano", "usercentrics", "evidon", "branch.io", "appsflyer", "braze",
    "bugherd", "usersnap", "userway", "accessibe", "livechat", "olark", "wistia", "algolia-insights",
)
KEEP_HEADERS = re.compile(r"^(content-type|accept|accept-language|x-csrf-token|x-xsrf-token|csrf-token|"
                          r"x-requested-with|authorization|x-api-key|x-[a-z0-9-]+)$", re.I)
DROP_HEADERS = re.compile(r"^(x-datadog|x-b3|x-amzn-trace|x-client-data|x-browser)", re.I)
MAX_BODY = 5_000_000

JOB_LINK_TEXT = re.compile(
    r"(view|see|browse|search|explore|find|all)\W{0,3}(\w+\W+){0,3}(jobs|roles|positions|openings|opportunities|careers)"
    r"|open (roles|positions|jobs)|job (openings|search|board)|current (openings|vacancies)|join (us|our team)",
    re.I)
NEXT_TEXT = re.compile(r"^\s*(go to )?(next( page)?|load more( jobs| results)?|show more( jobs| results)?|"
                       r"more (jobs|results|positions)|view more( jobs)?|see more( jobs)?|[›»>]|→)\s*$", re.I)


def is_tracker_url(url: str) -> bool:
    """True for tracking/analytics hosts. BrowserSession aborts these requests so a careers page
    cannot stall a run behind tracker-permission prompts."""
    host = urlparse(url).hostname or ""
    return any(part in host for part in BLOCKED_HOST_PARTS)


def is_jobs_link(text: str, href: str) -> bool:
    """A 'View open roles'-style link worth following. In-page tabs/anchors (href='#...') and
    'recently viewed / saved jobs' widgets match the wording but lead nowhere."""
    text = text.strip()
    if not text or len(text) > 60 or not JOB_LINK_TEXT.search(text):
        return False
    if href.startswith("#") or re.search(r"recent|saved|viewed|favou?rite|alert", text, re.I):
        return False
    return True


@dataclass
class Captured:
    url: str
    method: str
    status: int
    req_headers: dict[str, str]
    post_data: str | None
    body: Any
    inline: bool = False  # came from an inline <script> on the page, not a replayable request

    @property
    def json_body(self) -> Any:
        if self.post_data:
            try:
                return json.loads(self.post_data)
            except (ValueError, TypeError):
                return None
        return None


@dataclass
class BrowserSession:
    headless: bool = True
    captured: list[Captured] = field(default_factory=list)
    request_urls: list[str] = field(default_factory=list)
    doc_status: int | None = None  # HTTP status of the last page navigation

    def __enter__(self) -> "BrowserSession":
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=self.headless)
        self._ctx = self._browser.new_context(user_agent=USER_AGENT, viewport={"width": 1366, "height": 900},
                                              locale="en-US")
        self.page: Page = self._ctx.new_page()
        # Abort tracker requests at request time (document loads exempt): capture-time filtering
        # alone still lets them out, which triggers permission prompts on gated runtimes.
        self.page.route("**/*", lambda route: route.abort()
                        if route.request.resource_type != "document" and is_tracker_url(route.request.url)
                        else route.continue_())
        self.page.on("response", self._on_response)
        self.page.on("request", lambda req: self.request_urls.append(req.url))
        return self

    def __exit__(self, *exc) -> None:
        try:
            self._browser.close()
        finally:
            self._pw.stop()

    # ------------------------------------------------------------------ capture
    def _on_response(self, response) -> None:
        try:
            req = response.request
            if req.resource_type not in ("xhr", "fetch", "document", "other"):
                return
            host = urlparse(response.url).hostname or ""
            if any(b in host for b in BLOCKED_HOST_PARTS):
                return
            ctype = response.headers.get("content-type", "")
            if "json" not in ctype and "graphql" not in response.url:
                return
            if response.status >= 400:
                return
            if int(response.headers.get("content-length", "0") or 0) > MAX_BODY:
                return
            body = response.json()
            headers = {k: v for k, v in req.headers.items()
                       if KEEP_HEADERS.match(k) and not DROP_HEADERS.match(k)}
            self.captured.append(Captured(response.url, req.method, response.status, headers, req.post_data, body))
        except Exception:
            return  # body unavailable (redirect, navigation) or not JSON

    def capture_inline_json(self) -> None:
        """Treat embedded JSON (Next.js __NEXT_DATA__, application/json scripts) as pseudo-responses."""
        try:
            blobs = self.page.evaluate("""() => Array.from(document.querySelectorAll(
                'script[type="application/json"], script#__NEXT_DATA__, script#__NUXT_DATA__'))
                .map(s => s.textContent).filter(t => t && t.length > 50 && t.length < 5000000)""")
        except PWError:
            return
        for text in blobs:
            try:
                self.captured.append(Captured(self.page.url, "INLINE", 200, {}, None, json.loads(text), inline=True))
            except ValueError:
                continue

    # ------------------------------------------------------------------ navigation
    def goto(self, url: str, settle_ms: int = 2500) -> None:
        try:
            resp = self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
            self.doc_status = resp.status if resp else None
        except PWError:
            pass
        self.settle(settle_ms)
        self.capture_inline_json()

    def settle(self, extra_ms: int = 1500) -> None:
        try:
            self.page.wait_for_load_state("networkidle", timeout=15000)
        except PWError:
            pass
        self.page.wait_for_timeout(extra_ms)

    def scroll_to_bottom(self, rounds: int = 4) -> None:
        for _ in range(rounds):
            self.page.mouse.wheel(0, 4000)
            self.page.wait_for_timeout(600)
        self.settle(500)

    def signal_urls(self) -> list[str]:
        """Every URL visible from the page: final URL, frames, links, srcs, and requests made."""
        urls = [self.page.url] + [f.url for f in self.page.frames]
        try:
            urls += self.page.evaluate("""() => Array.from(document.querySelectorAll('a[href],iframe[src],script[src],form[action]'))
                .map(e => e.href || e.src || e.action).filter(Boolean)""")
        except PWError:
            pass
        return urls + self.request_urls

    def html(self) -> str:
        try:
            return self.page.content()
        except PWError:
            return ""

    def try_search(self, text: str) -> bool:
        """Type into a job search box and submit, to trigger the listing API."""
        sel = ("input[type='search'], input[placeholder*='search' i], input[aria-label*='search' i], "
               "input[name*='search' i], input[name*='keyword' i], input[placeholder*='keyword' i], "
               "input[placeholder*='job' i]")
        loc = self.page.locator(sel)
        for i in range(min(loc.count(), 3)):
            el = loc.nth(i)
            try:
                if not el.is_visible():
                    continue
                el.fill(text)
                el.press("Enter")
                self.settle(2000)
                return True
            except PWError:
                continue
        return False

    def click_jobs_link(self) -> bool:
        """On a marketing careers page, follow the 'View open roles'-style link/button."""
        loc = self.page.locator("a, button, [role='button']")
        n = min(loc.count(), 400)
        for i in range(n):
            el = loc.nth(i)
            try:
                text = (el.inner_text(timeout=500) or "").strip()
                href = el.get_attribute("href") or ""
                if not is_jobs_link(text, href):
                    continue
                visible = el.is_visible()
                real_href = bool(href) and not href.lower().startswith(("javascript", "mailto", "tel"))
                if not visible and not real_href:
                    continue
                if real_href and (not visible or (href.startswith("http")
                                                  and urlparse(href).hostname != urlparse(self.page.url).hostname)):
                    # hidden (e.g. inside an inactive tab panel) or cross-site: navigate instead of clicking
                    self.goto(urljoin(self.page.url, href))
                else:
                    el.click(timeout=5000)
                    self.settle(2500)
                    self.capture_inline_json()
                return True
            except PWError:
                continue
        return False

    # ------------------------------------------------------------------ in-browser fetch (cookies/CSRF preserved)
    def fetch(self, method: str, url: str, headers: dict[str, str], body: str | None) -> tuple[int, str]:
        res = self.page.evaluate(
            """async ([method, url, headers, body]) => {
                const r = await fetch(url, {method, headers, body: body ?? undefined, credentials: 'include'});
                return [r.status, await r.text()];
            }""",
            [method, url, headers, body],
        )
        return int(res[0]), res[1]

    # ------------------------------------------------------------------ DOM extraction helpers
    def collect_anchors(self) -> list[dict]:
        """All visible links with their text and the text of their surrounding 'card'."""
        return self.page.evaluate("""() => {
            const out = [];
            for (const a of document.querySelectorAll('a[href]')) {
                const href = a.href;
                if (!href || href.startsWith('javascript') || href.startsWith('mailto')) continue;
                const text = (a.innerText || a.getAttribute('aria-label') || '').trim();
                if (!text) continue;
                // climb to a container that holds a bit more context (location, team...) but only this link
                let card = a, el = a;
                for (let i = 0; i < 5 && el.parentElement; i++) {
                    el = el.parentElement;
                    if (el.querySelectorAll('a[href]').length > 2) break;
                    card = el;
                }
                out.push({href, text: text.slice(0, 200), card: (card.innerText || '').trim().slice(0, 500)});
            }
            return out;
        }""")

    def next_controls(self) -> list[str]:
        """Accessible names (aria-label or text) of visible pagination / load-more controls."""
        names = self.page.evaluate("""() => Array.from(document.querySelectorAll('a, button, [role="button"]'))
            .filter(e => e.offsetParent !== null)
            .flatMap(e => [e.getAttribute('aria-label'), (e.innerText || '').trim()])
            .filter(t => t && t.length < 30)""")
        return list(dict.fromkeys(n.strip() for n in names if NEXT_TEXT.match(n)))

    def click_text(self, text: str) -> bool:
        exact = re.compile(rf"^\s*{re.escape(text)}\s*$", re.I)
        candidates = [
            self.page.get_by_role("button", name=exact),
            self.page.get_by_role("link", name=exact),
            self.page.locator("a, button, [role='button']").filter(has_text=exact),
        ]
        for loc in candidates:
            for i in range(min(loc.count(), 3)):
                el = loc.nth(i)
                try:
                    if el.is_visible() and el.is_enabled() and el.get_attribute("aria-disabled") != "true":
                        el.click(timeout=5000)
                        self.settle(1500)
                        return True
                except PWError:
                    continue
        return False

    def visible_text(self, limit: int = 6000) -> str:
        try:
            return self.page.inner_text("body")[:limit]
        except PWError:
            return ""
