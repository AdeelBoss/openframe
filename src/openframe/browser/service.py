"""The browser container's API. It crawls one URL per request and returns the snapshot as JSON.

The container runs this and nothing else: no database access, no secrets except its own token, and a
network separate from Postgres and Redis. Run locally with:

    uv run uvicorn openframe.browser.service:create_browser_app --factory --port 4100
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import secrets
import time
import urllib.error
import urllib.request
from typing import Annotated, Literal

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from openframe.browser.crawler import (
    BlockedRequest,
    Crawler,
    CrawlError,
    CrawlResult,
    PreviewResult,
    ScreenshotData,
    ViewportPreview,
)
from openframe.browser.visit import PageState, Visit, VisitBrowser, new_visit_id
from openframe.security.urls import UrlPolicy
from openframe.settings import require_secret

#: Only one crawl at a time per container keeps memory predictable.
_SLOTS = asyncio.Semaphore(int(os.environ.get("OPENFRAME_BROWSER_CONCURRENCY", "1")))


class CrawlIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: Annotated[str, Field(min_length=1, max_length=2000)]


class PreviewIn(CrawlIn):
    ops: Annotated[list[dict], Field(min_length=1, max_length=30)]


def _shot(s: ScreenshotData) -> dict:
    return {
        "id": s.id,
        "viewport": s.viewport,
        "width": s.width,
        "height": s.height,
        "png": base64.b64encode(s.png).decode(),
    }


def _unshot(d: dict) -> ScreenshotData:
    return ScreenshotData(d["id"], d["viewport"], d["width"], d["height"], base64.b64decode(d["png"]))


def preview_to_json(r: PreviewResult) -> dict:
    return {
        "url": r.url,
        "final_url": r.final_url,
        "viewports": [
            {
                "viewport": v.viewport,
                "before": _shot(v.before),
                "after": _shot(v.after),
                "op_results": v.op_results,
                "before_qa": v.before_qa,
                "after_qa": v.after_qa,
                "new_errors": v.new_errors,
            }
            for v in r.viewports
        ],
        "blocked": [{"url": b.url, "reason": b.reason} for b in r.blocked],
        "duration_ms": r.duration_ms,
    }


def preview_from_json(d: dict) -> PreviewResult:
    return PreviewResult(
        url=d["url"],
        final_url=d["final_url"],
        viewports=[
            ViewportPreview(
                v["viewport"],
                _unshot(v["before"]),
                _unshot(v["after"]),
                v["op_results"],
                v["before_qa"],
                v["after_qa"],
                v["new_errors"],
            )
            for v in d["viewports"]
        ],
        blocked=[BlockedRequest(b["url"], b["reason"]) for b in d["blocked"]],
        duration_ms=d["duration_ms"],
    )


def result_to_json(r: CrawlResult) -> dict:
    return {
        "url": r.url,
        "final_url": r.final_url,
        "status": r.status,
        "html": r.html,
        "text": r.text,
        "metrics": r.metrics,
        "elements": r.elements,
        "screenshots": [
            {
                "id": s.id,
                "viewport": s.viewport,
                "width": s.width,
                "height": s.height,
                "png": base64.b64encode(s.png).decode(),
            }
            for s in r.screenshots
        ],
        "blocked": [{"url": b.url, "reason": b.reason} for b in r.blocked],
        "request_count": r.request_count,
        "duration_ms": r.duration_ms,
    }


def result_from_json(d: dict) -> CrawlResult:
    return CrawlResult(
        url=d["url"],
        final_url=d["final_url"],
        status=d["status"],
        html=d["html"],
        text=d["text"],
        metrics=d["metrics"],
        elements=d["elements"],
        screenshots=[
            ScreenshotData(s["id"], s["viewport"], s["width"], s["height"], base64.b64decode(s["png"]))
            for s in d["screenshots"]
        ],
        blocked=[BlockedRequest(b["url"], b["reason"]) for b in d["blocked"]],
        request_count=d["request_count"],
        duration_ms=d["duration_ms"],
    )


def create_browser_app(crawler: Crawler | None = None, token: str | None = None) -> FastAPI:
    token = require_secret(
        "OPENFRAME_BROWSER_TOKEN", token or os.environ.get("OPENFRAME_BROWSER_TOKEN", "dev-browser-token")
    )
    crawler = crawler or Crawler(UrlPolicy(), channel=os.environ.get("OPENFRAME_BROWSER_CHANNEL") or None)
    app = FastAPI(title="OpenFrame browser", version="0.2.0")

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    @app.post("/crawl")
    async def crawl(body: CrawlIn, authorization: Annotated[str | None, Header()] = None) -> JSONResponse:
        if not authorization or not secrets.compare_digest(authorization, f"Bearer {token}"):
            raise HTTPException(401, "missing or wrong token")
        async with _SLOTS:
            try:
                result = await crawler.crawl(body.url)
            except CrawlError as exc:
                return JSONResponse({"kind": exc.kind, "detail": exc.detail}, status_code=422)
        return JSONResponse(result_to_json(result))

    @app.post("/preview")
    async def preview(body: PreviewIn, authorization: Annotated[str | None, Header()] = None) -> JSONResponse:
        if not authorization or not secrets.compare_digest(authorization, f"Bearer {token}"):
            raise HTTPException(401, "missing or wrong token")
        async with _SLOTS:
            try:
                result = await crawler.preview(body.url, body.ops)
            except CrawlError as exc:
                return JSONResponse({"kind": exc.kind, "detail": exc.detail}, status_code=422)
        return JSONResponse(preview_to_json(result))

    add_visit_routes(app, VisitBrowser(crawler.policy, channel=crawler.channel), token)
    return app


class HttpCrawler:
    """Crawls through the browser container. Same interface as ``Crawler``."""

    def __init__(self, base_url: str | None = None, token: str | None = None, timeout: float = 90.0) -> None:
        self.base_url = (base_url or os.environ.get("OPENFRAME_BROWSER_URL", "http://browser:4100")).rstrip("/")
        self.token = token or os.environ.get("OPENFRAME_BROWSER_TOKEN", "dev-browser-token")
        self.timeout = timeout

    def _post(self, url: str, path: str = "/crawl", extra: dict | None = None) -> dict:
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps({"url": url, **(extra or {})}).encode(),
            method="POST",
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as res:
                return json.loads(res.read())
        except urllib.error.HTTPError as err:
            if err.code == 422:
                body = json.loads(err.read())
                raise CrawlError(body["kind"], body["detail"]) from None
            raise CrawlError("navigation", f"browser service returned {err.code}") from None
        except (urllib.error.URLError, TimeoutError) as err:
            raise CrawlError("timeout", f"browser service unreachable: {err}") from None

    async def crawl(self, url: str) -> CrawlResult:
        return result_from_json(await asyncio.to_thread(self._post, url))

    async def preview(self, url: str, ops: list[dict]) -> PreviewResult:
        return preview_from_json(await asyncio.to_thread(self._post, url, "/preview", {"ops": ops}))


# ---- simulated visitors: stateful visits ----------------------------------------------------------

MAX_VISITS = 8  # a before/after comparison runs 2 x 3 visitors at once
VISIT_IDLE_SECONDS = 180


def state_to_json(st: PageState) -> dict:
    return {
        "url": st.url,
        "title": st.title,
        "screenshot": base64.b64encode(st.screenshot).decode(),
        "elements": st.elements,
        "text": st.text,
        "scroll_y": st.scroll_y,
        "page_height": st.page_height,
        "viewport_height": st.viewport_height,
        "note": st.note,
        "blocked": st.blocked,
    }


def state_from_json(d: dict) -> PageState:
    return PageState(
        url=d["url"],
        title=d["title"],
        screenshot=base64.b64decode(d["screenshot"]),
        elements=d["elements"],
        text=d["text"],
        scroll_y=d["scroll_y"],
        page_height=d["page_height"],
        viewport_height=d["viewport_height"],
        note=d.get("note", ""),
        blocked=d.get("blocked", []),
    )


class VisitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: Annotated[str, Field(min_length=1, max_length=2000)]
    device: Literal["desktop", "mobile"]
    #: A change to show on the start page (a before/after comparison).
    ops: Annotated[list[dict], Field(max_length=30)] = []


class ActIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["click", "type", "scroll", "back"]
    ref: int = 0
    text: Annotated[str, Field(max_length=200)] = ""
    direction: Literal["down", "up"] = "down"


def add_visit_routes(app: FastAPI, visits_browser: VisitBrowser, token: str) -> None:
    visits: dict[str, Visit] = {}

    def check(authorization: str | None) -> None:
        if not authorization or not secrets.compare_digest(authorization, f"Bearer {token}"):
            raise HTTPException(401, "missing or wrong token")

    async def expire() -> None:
        now = time.monotonic()
        for vid, v in list(visits.items()):
            if now - v.last_used > VISIT_IDLE_SECONDS:
                visits.pop(vid, None)
                await v.close()

    @app.post("/visits")
    async def open_visit(body: VisitIn, authorization: Annotated[str | None, Header()] = None) -> JSONResponse:
        check(authorization)
        await expire()
        if len(visits) >= MAX_VISITS:
            raise HTTPException(429, "too many visits at once")
        try:
            visit, st = await visits_browser.open(body.url, body.device, body.ops or None)
        except CrawlError as exc:
            return JSONResponse({"kind": exc.kind, "detail": exc.detail}, status_code=422)
        vid = new_visit_id()
        visits[vid] = visit
        return JSONResponse({"visit_id": vid, "state": state_to_json(st)})

    @app.post("/visits/{visit_id}/act")
    async def act(visit_id: str, body: ActIn, authorization: Annotated[str | None, Header()] = None) -> JSONResponse:
        check(authorization)
        visit = visits.get(visit_id)
        if visit is None:
            raise HTTPException(404, "unknown or expired visit")
        return JSONResponse({"state": state_to_json(await visit.act(body.model_dump()))})

    @app.delete("/visits/{visit_id}", status_code=204)
    async def close_visit(visit_id: str, authorization: Annotated[str | None, Header()] = None) -> None:
        check(authorization)
        visit = visits.pop(visit_id, None)
        if visit is not None:
            await visit.close()


class RemoteVisit:
    def __init__(self, client: HttpVisitBrowser, visit_id: str) -> None:
        self.client = client
        self.visit_id = visit_id

    async def act(self, action: dict) -> PageState:
        body = {k: action[k] for k in ("action", "ref", "text", "direction") if k in action}
        return state_from_json(
            (await asyncio.to_thread(self.client._request, "POST", f"/visits/{self.visit_id}/act", body))["state"]
        )

    async def close(self) -> None:
        await asyncio.to_thread(self.client._request, "DELETE", f"/visits/{self.visit_id}", None)


class HttpVisitBrowser:
    """Visits through the browser container. Same interface as ``VisitBrowser``."""

    def __init__(self, base_url: str | None = None, token: str | None = None, timeout: float = 60.0) -> None:
        self.base_url = (base_url or os.environ.get("OPENFRAME_BROWSER_URL", "http://browser:4100")).rstrip("/")
        self.token = token or os.environ.get("OPENFRAME_BROWSER_TOKEN", "dev-browser-token")
        self.timeout = timeout

    def _request(self, method: str, path: str, body: dict | None) -> dict:
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as res:
                raw = res.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as err:
            if err.code == 422:
                body_ = json.loads(err.read())
                raise CrawlError(body_["kind"], body_["detail"]) from None
            raise CrawlError("navigation", f"browser service returned {err.code}") from None
        except (urllib.error.URLError, TimeoutError) as err:
            raise CrawlError("timeout", f"browser service unreachable: {err}") from None

    async def open(self, url: str, device: str, ops: list[dict] | None = None) -> tuple[RemoteVisit, PageState]:
        body = {"url": url, "device": device, **({"ops": ops} if ops else {})}
        data = await asyncio.to_thread(self._request, "POST", "/visits", body)
        return RemoteVisit(self, data["visit_id"]), state_from_json(data["state"])

    async def close(self) -> None:
        return None
