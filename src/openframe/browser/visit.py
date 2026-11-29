"""Browser sessions for simulated visitors (the AI usability walkthrough).

A visit opens one page and then takes one action at a time: click, type, scroll, back. After each
action it returns a screenshot of the screen and a numbered list of what can be clicked.

Visitors only *read* websites. Every request goes through the same URL policy as the crawler, and a
gate refuses anything else: only GET and HEAD requests are allowed, so forms are never submitted and
nothing is bought, booked or signed up for; and the visitor may not navigate to another site. Pop-up
dialogs are dismissed, downloads refused, and links that would open new tabs stay in the same tab.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from playwright.async_api import Browser, BrowserContext, Page, Playwright, async_playwright

from openframe.browser.crawler import (
    APPLIED_READY_JS,
    VIEWPORTS,
    BlockedRequest,
    CrawlError,
    CrawlLimits,
    route_handler,
)
from openframe.security.urls import UrlBlocked, UrlPolicy

VISIT_MEASURE_JS = (Path(__file__).parent / "visit_measure.js").read_text(encoding="utf-8")
MAX_ELEMENTS = 40
Device = Literal["desktop", "mobile"]
#: Visitors see a slightly smaller desktop screen than the audit, to keep screenshots small.
VISIT_VIEWPORTS: dict[Device, dict] = {
    "desktop": {**VIEWPORTS["desktop"], "viewport": {"width": 1280, "height": 800}},
    "mobile": VIEWPORTS["mobile"],
}


@dataclass
class PageState:
    url: str
    title: str
    screenshot: bytes = field(repr=False)
    elements: list[dict]
    text: str
    scroll_y: int
    page_height: int
    viewport_height: int
    #: What happened because of the last action, in plain words.
    note: str = ""
    #: Requests refused since the last state (unsafe, off-site, or not read-only).
    blocked: list[str] = field(default_factory=list)


def same_site(a: str, b: str) -> bool:
    ha, hb = (urlsplit(a).hostname or "").lower(), (urlsplit(b).hostname or "").lower()
    strip = lambda h: h.removeprefix("www.")
    return strip(ha) == strip(hb)


class Visit:
    def __init__(
        self,
        context: BrowserContext,
        page: Page,
        start_url: str,
        blocked: list[BlockedRequest],
        ops: list[dict] | None = None,
    ) -> None:
        self.ops = ops
        self.context = context
        self.page = page
        self.start_url = start_url
        self._blocked = blocked
        self._seen_blocked = 0
        self.last_used = time.monotonic()
        self.elements: list[dict] = []

    async def _settle(self) -> None:
        try:
            await self.page.wait_for_load_state("domcontentloaded", timeout=8000)
        except Exception:  # noqa: BLE001, S110 - a slow page is still a page
            pass
        try:
            await self.page.wait_for_load_state("networkidle", timeout=1500)
        except Exception:  # noqa: BLE001, S110
            pass
        try:  # applied changes are part of the site the visitor sees
            await self.page.wait_for_function(APPLIED_READY_JS, timeout=4000)
        except Exception:  # noqa: BLE001, S110
            pass
        if self.ops:  # a comparison's variant side: the change must be in place before the visitor looks
            try:
                await self.page.wait_for_function(
                    "() => !window.openframePreview || window.openframePreview.done === true", timeout=6000
                )
            except Exception:  # noqa: BLE001, S110
                pass

    async def state(self, note: str = "") -> PageState:
        self.last_used = time.monotonic()
        data = await self.page.evaluate(VISIT_MEASURE_JS, MAX_ELEMENTS)
        self.elements = data["elements"]
        shot = await self.page.screenshot(type="png")
        new_blocked = [f"{b.reason}: {b.url}"[:300] for b in self._blocked[self._seen_blocked :]]
        self._seen_blocked = len(self._blocked)
        return PageState(
            url=data["url"],
            title=data["title"],
            screenshot=shot,
            elements=data["elements"],
            text=data["text"],
            scroll_y=data["scroll_y"],
            page_height=data["page_height"],
            viewport_height=data["viewport_height"],
            note=note,
            blocked=new_blocked,
        )

    async def _return_to(self, url: str) -> None:
        try:
            await self.page.go_back(timeout=8000)
        except Exception:  # noqa: BLE001, S110 - fall through to loading the page again
            pass
        if self.page.url != url:
            try:
                await self.page.goto(url, wait_until="domcontentloaded", timeout=15000)
            except Exception:  # noqa: BLE001, S110 - the state that follows shows where the visitor is
                pass
        await self._settle()

    def _element(self, ref: int) -> dict | None:
        return next((e for e in self.elements if e["ref"] == ref), None)

    async def act(self, action: dict) -> PageState:
        """action: {"action": "click" | "type" | "scroll" | "back", "ref": int, "text": str, "direction": "down" | "up"}"""
        kind = action.get("action")
        note = ""
        try:
            if kind in ("click", "type"):
                el = self._element(int(action.get("ref") or 0))
                if el is None:
                    return await self.state(f"there is no element number {action.get('ref')} on this screen")
                target = self.page.locator(el["selector"]).first
                if kind == "click":
                    before = self.page.url
                    await target.scroll_into_view_if_needed(timeout=3000)
                    await target.click(timeout=4000)
                    await self.page.wait_for_timeout(600)
                    await self._settle()
                    label = el["text"] or el["tag"]
                    if self.page.url.startswith("chrome-error://"):
                        # The gate refused the navigation (a form submission or another site). The browser
                        # then shows its own error page; return to where the visitor was instead.
                        await self._return_to(before)
                        note = f'clicked "{label}", but that was not allowed, so the page stayed the same'
                    else:
                        moved = self.page.url != before
                        note = f'clicked "{label}"' + (
                            " and a new page opened" if moved else "; the page stayed the same"
                        )
                else:
                    text = str(action.get("text") or "")[:200]
                    if el["kind"] != "field":
                        return await self.state(f'"{el["text"]}" is not a field you can type into')
                    if el["tag"] == "select":
                        await target.select_option(label=text, timeout=3000)
                        note = f'chose "{text}" in "{el["text"]}"'
                    else:
                        await target.fill(text, timeout=3000)
                        note = f'typed "{text}" into "{el["text"]}"'
            elif kind == "scroll":
                down = action.get("direction", "down") != "up"
                before = await self.page.evaluate("scrollY")
                await self.page.mouse.wheel(0, 600 if down else -600)
                await self.page.wait_for_timeout(400)
                after = await self.page.evaluate("scrollY")
                note = f"scrolled {'down' if down else 'up'}" + (
                    "" if after != before else " but the page did not move (end of the page)"
                )
            elif kind == "back":
                await self.page.go_back(timeout=8000)
                await self._settle()
                note = "went back"
            else:
                note = f"unknown action {kind!r}"
        except Exception as exc:  # noqa: BLE001 - a failed action is part of the visit, not a crash
            note = f"{kind} did not work: {str(exc).splitlines()[0][:160]}"
        return await self.state(note)

    async def close(self) -> None:
        await self.context.close()


class VisitBrowser:
    """One browser shared by all visits in this process; each visit gets its own context."""

    def __init__(
        self, policy: UrlPolicy | None = None, limits: CrawlLimits | None = None, channel: str | None = None
    ) -> None:
        self.policy = policy or UrlPolicy()
        self.limits = limits or CrawlLimits(max_requests=600)
        self.channel = channel
        self._snippet_js: str | None = None
        self._pw: Playwright | None = None
        self._browser: Browser | None = None
        self._lock = asyncio.Lock()

    async def _ensure(self) -> Browser:
        async with self._lock:
            if self._browser is None or not self._browser.is_connected():
                self._pw = await async_playwright().start()
                self._browser = await (
                    self._pw.chromium.launch(channel=self.channel) if self.channel else self._pw.chromium.launch()
                )
            return self._browser

    @property
    def snippet_js(self) -> str:
        if self._snippet_js is None:
            from openframe.settings import Settings

            self._snippet_js = Settings().snippet_path.read_text(encoding="utf-8")
        return self._snippet_js

    async def open(self, url: str, device: Device, ops: list[dict] | None = None) -> tuple[Visit, PageState]:
        """Opens ``url`` for one visitor. With ``ops``, the start page shows that change, applied by the
        snippet's own code exactly as QA previewed it (other pages stay as they are)."""
        try:
            await self.policy.check(url)
        except UrlBlocked as exc:
            raise CrawlError("blocked", exc.reason) from None
        browser = await self._ensure()
        blocked: list[BlockedRequest] = []

        def gate(target: str, method: str, navigation: bool) -> str | None:
            if method.upper() not in ("GET", "HEAD"):
                return f"read-only visit: a {method.upper()} request (a form submission or change) was not sent"
            if navigation and not same_site(target, url):
                return f"left the site: {urlsplit(target).hostname} is a different website"
            return None

        context = await browser.new_context(
            **VISIT_VIEWPORTS[device], device_scale_factor=1, service_workers="block", accept_downloads=False
        )
        await context.add_init_script("window.openframeDisabled = true;")
        if ops:
            path = urlsplit(url).path or "/"
            paths = [path, path + "index.html"] if path.endswith("/") else [path]
            await context.add_init_script(
                f"if ({json.dumps(paths)}.indexOf(location.pathname) !== -1) "
                f"window.openframePreview = {{ops: {json.dumps(ops)}}};"
            )
            await context.add_init_script(self.snippet_js)
        await context.route("**/*", route_handler(self.policy, self.limits, blocked, [0], gate))
        await context.route_web_socket("**", lambda ws: ws.close())
        page = await context.new_page()
        page.on("dialog", lambda d: asyncio.ensure_future(d.dismiss()))
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=self.limits.navigation_timeout_ms)
        except Exception as exc:  # noqa: BLE001
            await context.close()
            raise CrawlError("navigation", str(exc).splitlines()[0][:300]) from None
        visit = Visit(context, page, url, blocked, ops)
        await visit._settle()
        return visit, await visit.state("opened the page")

    async def close(self) -> None:
        if self._browser is not None:
            await self._browser.close()
        if self._pw is not None:
            await self._pw.stop()
        self._browser = self._pw = None


def new_visit_id() -> str:
    return f"vis_{secrets.token_hex(6)}"
