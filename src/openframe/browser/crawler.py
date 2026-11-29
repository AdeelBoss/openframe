"""The Scout's browser: opens a page on desktop and mobile, takes screenshots, and measures it.

Every request the page makes goes through ``UrlPolicy``. Requests are not sent by the browser itself:
the crawler fetches each one with redirects turned off, follows redirects itself, and checks every
hop before fetching it. (Playwright's interception alone sees only the first URL of a redirect chain,
and the browser does not follow redirects that the crawler hands it.) The start URL's redirect chain
is resolved the same way before the page is opened, so the page's address is its real one. Service workers are blocked, so they
can't bypass the check; WebSockets are refused. Time, request-count and response-size limits apply.
"""

from __future__ import annotations

import asyncio
import json
import os
import struct
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import urljoin

from playwright.async_api import Browser, BrowserContext, Route, async_playwright

from openframe.security.urls import UrlBlocked, UrlPolicy

MEASURE_JS = (Path(__file__).parent / "measure.js").read_text(encoding="utf-8")
QA_MEASURE_JS = (Path(__file__).parent / "qa_measure.js").read_text(encoding="utf-8")

Viewport = Literal["desktop", "mobile"]
VIEWPORTS: dict[Viewport, dict] = {
    "desktop": {"viewport": {"width": 1440, "height": 900}, "is_mobile": False, "has_touch": False},
    "mobile": {
        "viewport": {"width": 390, "height": 844},
        "is_mobile": True,
        "has_touch": True,
        "user_agent": (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
            "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
        ),
    },
}


MAX_REDIRECTS = 10


# Playwright's request client (used for redirect checks and for every request the page makes) runs on
# Node.js, which refuses responses whose headers exceed 16 KB by default. Big sites send more than that
# (YouTube's cookies alone do), so the limit is raised for the Node process Playwright starts.
_HEADER_LIMIT = "--max-http-header-size=262144"
if _HEADER_LIMIT not in os.environ.get("NODE_OPTIONS", ""):
    os.environ["NODE_OPTIONS"] = f"{os.environ.get('NODE_OPTIONS', '')} {_HEADER_LIMIT}".strip()


@dataclass(frozen=True)
class CrawlLimits:
    total_seconds: float = 60.0
    navigation_timeout_ms: int = 20_000
    request_timeout_ms: int = 15_000
    max_requests: int = 300
    max_response_bytes: int = 15 * 1024 * 1024
    #: Screenshots cover at most this many screen heights from the top of the page.
    max_screens: int = 3
    max_elements: int = 60


@dataclass
class ScreenshotData:
    id: str
    viewport: Viewport
    width: int
    height: int
    png: bytes = field(repr=False)


@dataclass
class BlockedRequest:
    url: str
    reason: str


@dataclass
class CrawlResult:
    url: str
    final_url: str
    status: int
    html: str
    text: str
    #: Desktop metrics as-is; mobile metrics prefixed with "mobile_".
    metrics: dict[str, float]
    elements: dict[str, list[dict]]
    screenshots: list[ScreenshotData]
    blocked: list[BlockedRequest]
    request_count: int
    duration_ms: int


@dataclass
class ViewportPreview:
    viewport: Viewport
    before: ScreenshotData
    after: ScreenshotData
    #: Per op: {index, ok, changed | reason}, from the snippet's own preview mode.
    op_results: list[dict]
    before_qa: dict
    after_qa: dict
    #: JavaScript errors on the changed page that the original page did not have.
    new_errors: list[str]


#: True once the page's OpenFrame snippet has put the site's applied changes in place (or there is no
#: snippet on the page). Pages are measured as visitors see them, applied changes included.
APPLIED_READY_JS = (
    "() => !document.querySelector('script[data-site][src*=\"of.js\"]') || window.openframeApplied === true"
)


@dataclass
class PreviewResult:
    url: str
    final_url: str
    viewports: list[ViewportPreview]
    blocked: list[BlockedRequest]
    duration_ms: int


class CrawlError(Exception):
    def __init__(self, kind: Literal["blocked", "timeout", "navigation"], detail: str) -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail


def png_size(png: bytes) -> tuple[int, int]:
    width, height = struct.unpack(">II", png[16:24])
    return width, height


#: Decides about one URL before it is fetched: None to allow it, or the reason to refuse it.
Gate = Callable[[str, str, bool], str | None]  # (url, method, is_navigation)


def route_handler(
    policy: UrlPolicy,
    limits: CrawlLimits,
    blocked: list[BlockedRequest],
    count: list[int],
    gate: Gate | None = None,
) -> Callable[[Route], Awaitable[None]]:
    """Fetches every request the page makes on its behalf: the URL policy and the optional gate run
    before the request and before every redirect hop; responses are size-limited. Shared by the
    crawler and by simulated visitors (whose gate allows only reading, on the same site)."""

    async def refuse(route: Route, url: str, reason: str) -> None:
        blocked.append(BlockedRequest(url, reason))
        await route.abort("blockedbyclient")

    async def handle(route: Route) -> None:
        request = route.request
        request_url = request.url
        count[0] += 1
        if count[0] > limits.max_requests:
            await refuse(route, request_url, "request limit reached")
            return
        if gate is not None:
            reason = gate(request_url, request.method, request.is_navigation_request())
            if reason:
                await refuse(route, request_url, reason)
                return
        try:
            await policy.check(request_url)
        except UrlBlocked as exc:
            await refuse(route, request_url, exc.reason)
            return
        target = request_url
        try:
            for _ in range(MAX_REDIRECTS + 1):
                response = await route.fetch(url=target, max_redirects=0, timeout=limits.request_timeout_ms)
                location = response.headers.get("location")
                if not (300 <= response.status < 400 and location):
                    break
                target = urljoin(target, location)
                reason = gate(target, "GET", request.is_navigation_request()) if gate is not None else None
                if reason:
                    await refuse(route, target, f"redirect: {reason}")
                    return
                try:
                    await policy.check(target)
                except UrlBlocked as exc:
                    await refuse(route, target, f"redirect: {exc.reason}")
                    return
            else:
                await refuse(route, request_url, "too many redirects")
                return
            body = await response.body()
        except Exception:  # noqa: BLE001 - any network failure is just a failed request for the page
            await route.abort("failed")
            return
        if len(body) > limits.max_response_bytes:
            await refuse(route, request_url, "response too large")
            return
        await route.fulfill(response=response, body=body)

    return handle


class Crawler:
    def __init__(
        self,
        policy: UrlPolicy | None = None,
        limits: CrawlLimits | None = None,
        channel: str | None = None,
        snippet_js: str | None = None,
    ) -> None:
        self.policy = policy or UrlPolicy()
        self.limits = limits or CrawlLimits()
        self.channel = channel
        self._snippet_js = snippet_js

    @property
    def snippet_js(self) -> str:
        if self._snippet_js is None:
            from openframe.settings import Settings

            self._snippet_js = Settings().snippet_path.read_text(encoding="utf-8")
        return self._snippet_js

    async def preview(self, url: str, ops: list[dict]) -> PreviewResult:
        """Opens the page as it is and with the variant applied by the snippet's own code, on desktop
        and mobile, and measures both. Requests go through the same URL policy as a crawl."""
        try:
            await self.policy.check(url)
        except UrlBlocked as exc:
            raise CrawlError("blocked", exc.reason) from None
        started = time.monotonic()
        selectors = [op["selector"] for op in ops if op.get("op") != "createElement" and op.get("selector")]

        async def run(browser: Browser) -> list[tuple[dict, dict, Viewport]]:
            out: list[tuple[dict, dict, Viewport]] = []
            viewports: tuple[Viewport, ...] = ("desktop", "mobile")
            for viewport in viewports:
                before = await self._capture(browser, url, viewport, qa_selectors=selectors)
                after = await self._capture(browser, url, viewport, qa_selectors=selectors, preview_ops=ops)
                out.append((before, after, viewport))
            return out

        async with async_playwright() as p:
            browser = await p.chromium.launch(channel=self.channel) if self.channel else await p.chromium.launch()
            try:
                captures = await asyncio.wait_for(run(browser), timeout=self.limits.total_seconds * 2)
            except TimeoutError:
                raise CrawlError("timeout", "preview took too long") from None
            finally:
                await browser.close()
        views, blocked = [], []
        for before, after, viewport in captures:
            known = set(before["page_errors"])
            views.append(
                ViewportPreview(
                    viewport=viewport,
                    before=before["screenshot"],
                    after=after["screenshot"],
                    op_results=after["op_results"],
                    before_qa=before["qa"],
                    after_qa=after["qa"],
                    new_errors=[e for e in after["page_errors"] if e not in known],
                )
            )
            blocked += before["blocked"] + after["blocked"]
        return PreviewResult(url, captures[0][1]["final_url"], views, blocked, int((time.monotonic() - started) * 1000))

    async def crawl(self, url: str) -> CrawlResult:
        try:
            await self.policy.check(url)
        except UrlBlocked as exc:
            raise CrawlError("blocked", exc.reason) from None
        started = time.monotonic()
        async with async_playwright() as p:
            browser = await p.chromium.launch(channel=self.channel) if self.channel else await p.chromium.launch()
            try:
                captures = await asyncio.wait_for(self._capture_all(browser, url), timeout=self.limits.total_seconds)
            except TimeoutError:
                raise CrawlError("timeout", f"crawl took longer than {self.limits.total_seconds:g} s") from None
            finally:
                await browser.close()
        desktop, mobile = captures
        metrics = dict(desktop["metrics"])
        metrics.update({f"mobile_{k}": v for k, v in mobile["metrics"].items()})
        return CrawlResult(
            url=url,
            final_url=desktop["final_url"],
            status=desktop["status"],
            html=desktop["html"],
            text=desktop["text"],
            metrics=metrics,
            elements={"desktop": desktop["elements"], "mobile": mobile["elements"]},
            screenshots=[desktop["screenshot"], mobile["screenshot"]],
            blocked=desktop["blocked"] + mobile["blocked"],
            request_count=desktop["requests"] + mobile["requests"],
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    async def _capture_all(self, browser: Browser, url: str) -> tuple[dict, dict]:
        return await self._capture(browser, url, "desktop"), await self._capture(browser, url, "mobile")

    async def _resolve_redirects(self, context: BrowserContext, url: str) -> str:
        """Follows the start URL's redirects with a check before every hop; returns the final URL."""
        for _ in range(MAX_REDIRECTS + 1):
            try:
                response = await context.request.get(url, max_redirects=0, timeout=self.limits.request_timeout_ms)
            except Exception as exc:  # noqa: BLE001 - surfaced as a typed crawl error
                raise CrawlError("navigation", str(exc).splitlines()[0][:300]) from None
            location = response.headers.get("location")
            await response.dispose()
            if not (300 <= response.status < 400 and location):
                return url
            url = urljoin(url, location)
            try:
                await self.policy.check(url)
            except UrlBlocked as exc:
                raise CrawlError("blocked", f"redirect to {url}: {exc.reason}") from None
        raise CrawlError("navigation", "too many redirects")

    async def _capture(
        self,
        browser: Browser,
        url: str,
        viewport: Viewport,
        *,
        qa_selectors: list[str] | None = None,
        preview_ops: list[dict] | None = None,
    ) -> dict:
        limits = self.limits
        blocked: list[BlockedRequest] = []
        count = [0]
        handle = route_handler(self.policy, limits, blocked, count)

        context = await browser.new_context(
            **VIEWPORTS[viewport], device_scale_factor=1, service_workers="block", accept_downloads=False
        )
        try:
            # Audits must see the original page, and the crawler must never count as a visitor.
            await context.add_init_script("window.openframeDisabled = true;")
            if preview_ops is not None:
                # The variant is applied by the snippet's own code, exactly as real visitors get it.
                await context.add_init_script(f"window.openframePreview = {{ops: {json.dumps(preview_ops)}}};")
                await context.add_init_script(self.snippet_js)
            await context.route("**/*", handle)
            await context.route_web_socket("**", lambda ws: ws.close())
            url = await self._resolve_redirects(context, url)
            page = await context.new_page()
            page_errors: list[str] = []
            page.on("pageerror", lambda exc: page_errors.append(str(exc)[:300]))
            try:
                # The document itself must arrive in time; slow images, ads and trackers only get a few
                # more seconds (large sites such as github.com may never fire "load" within the limit).
                response = await page.goto(url, wait_until="domcontentloaded", timeout=limits.navigation_timeout_ms)
            except Exception as exc:  # noqa: BLE001 - surfaced as a typed crawl error
                raise CrawlError("navigation", str(exc).splitlines()[0][:300]) from None
            try:
                await page.wait_for_load_state("load", timeout=8000)
            except Exception:  # noqa: BLE001, S110 - the page is usable without every resource
                pass
            try:
                await page.wait_for_load_state("networkidle", timeout=3000)
            except Exception:  # noqa: BLE001, S110 - busy pages never go idle; the snapshot is still useful
                pass
            try:
                await page.wait_for_function(APPLIED_READY_JS, timeout=4000)
            except Exception:  # noqa: BLE001, S110 - the snippet is fail-open; so is the measurement
                pass
            op_results: list[dict] = []
            if preview_ops is not None:
                try:
                    await page.wait_for_function(
                        "() => window.openframePreview && window.openframePreview.done", timeout=5000
                    )
                    op_results = await page.evaluate("() => window.openframePreview.results")
                except Exception:  # noqa: BLE001 - reported as unapplied ops
                    op_results = [
                        {"index": i, "ok": False, "reason": "the preview did not run"} for i in range(len(preview_ops))
                    ]
            device_width = VIEWPORTS[viewport]["viewport"]["width"]
            qa = (
                await page.evaluate(QA_MEASURE_JS, {"selectors": qa_selectors, "width": device_width})
                if qa_selectors is not None
                else {}
            )
            data = await page.evaluate(MEASURE_JS, limits.max_elements)
            vw, vh = VIEWPORTS[viewport]["viewport"]["width"], VIEWPORTS[viewport]["viewport"]["height"]
            height = max(1, min(int(data["metrics"]["page_height"]), vh * limits.max_screens))
            png = await page.screenshot(
                full_page=True, clip={"x": 0, "y": 0, "width": vw, "height": height}, type="png"
            )
            width, real_height = png_size(png)
            return {
                "final_url": page.url,
                "status": response.status if response else 0,
                "html": await page.content(),
                "text": data["text"],
                "metrics": data["metrics"],
                "elements": data["elements"],
                "screenshot": ScreenshotData(viewport, viewport, width, real_height, png),
                "blocked": blocked,
                "requests": count[0],
                "op_results": op_results,
                "qa": qa,
                "page_errors": page_errors,
            }
        finally:
            await context.close()
