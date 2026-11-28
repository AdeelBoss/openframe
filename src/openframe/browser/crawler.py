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
import struct
import time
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
        count = 0

        async def handle(route: Route) -> None:
            nonlocal count
            request_url = route.request.url
            count += 1
            if count > limits.max_requests:
                blocked.append(BlockedRequest(request_url, "request limit reached"))
                await route.abort("blockedbyclient")
                return
            try:
                await self.policy.check(request_url)
            except UrlBlocked as exc:
                blocked.append(BlockedRequest(request_url, exc.reason))
                await route.abort("blockedbyclient")
                return
            target = request_url
            try:
                for _ in range(MAX_REDIRECTS + 1):
                    response = await route.fetch(url=target, max_redirects=0, timeout=limits.request_timeout_ms)
                    location = response.headers.get("location")
                    if not (300 <= response.status < 400 and location):
                        break
                    target = urljoin(target, location)
                    try:
                        await self.policy.check(target)
                    except UrlBlocked as exc:
                        blocked.append(BlockedRequest(target, f"redirect: {exc.reason}"))
                        await route.abort("blockedbyclient")
                        return
                else:
                    blocked.append(BlockedRequest(request_url, "too many redirects"))
                    await route.abort("blockedbyclient")
                    return
                body = await response.body()
            except Exception:  # noqa: BLE001 - any network failure is just a failed request for the page
                await route.abort("failed")
                return
            if len(body) > limits.max_response_bytes:
                blocked.append(BlockedRequest(request_url, "response too large"))
                await route.abort("blockedbyclient")
                return
            await route.fulfill(response=response, body=body)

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
                response = await page.goto(url, wait_until="load", timeout=limits.navigation_timeout_ms)
            except Exception as exc:  # noqa: BLE001 - surfaced as a typed crawl error
                raise CrawlError("navigation", str(exc).splitlines()[0][:300]) from None
            try:
                await page.wait_for_load_state("networkidle", timeout=3000)
            except Exception:  # noqa: BLE001, S110 - busy pages never go idle; the snapshot is still useful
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
                "requests": count,
                "op_results": op_results,
                "qa": qa,
                "page_errors": page_errors,
            }
        finally:
            await context.close()
