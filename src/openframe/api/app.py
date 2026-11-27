"""HTTP API: the snippet and its config, event collection, and the admin API for sites, experiments
and results. Run with:  uv run uvicorn openframe.api.app:create_app --factory --port 4000
"""

from __future__ import annotations

import json
import secrets
import time
from collections import defaultdict, deque
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from openframe.db import ExperimentRow, make_engine, make_sessionmaker
from openframe.demo import seed_demo
from openframe.settings import PACKAGE_DIR, Settings
from openframe.store import CollectedEvent, ScanStore, Store, StoreError

MAX_BODY_BYTES = 64 * 1024


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CollectEventIn(_Strict):
    type: Literal["exposure", "goal", "error"]
    exp: Annotated[str, Field(max_length=64)] | None = None
    variant: Annotated[str, Field(max_length=64)] | None = None
    goal: Annotated[str, Field(max_length=64)] | None = None
    cv: Annotated[int, Field(ge=1)] | None = None
    ep: Annotated[int, Field(ge=1)] | None = None
    p: Annotated[float, Field(gt=0, le=1)] | None = None
    detail: Annotated[str, Field(max_length=300)] | None = None
    url: Annotated[str, Field(max_length=2000)] | None = None
    ts: Annotated[int, Field(gt=0)]


class CollectBody(_Strict):
    site: Annotated[str, Field(min_length=1, max_length=64)]
    vid: Annotated[str, Field(pattern=r"^[a-zA-Z0-9-]{8,64}$")]
    events: Annotated[list[CollectEventIn], Field(min_length=1, max_length=50)]


class SiteIn(_Strict):
    id: str | None = None
    name: str
    origins: list[str]


class StatusIn(_Strict):
    status: Literal["draft", "live", "paused", "concluded"]


class RateLimiter:
    """Per-IP sliding window. A cheap filter against noisy or abusive clients, not security."""

    def __init__(self, per_minute: int) -> None:
        self.per_minute = per_minute
        self.hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        window = self.hits[key]
        while window and now - window[0] > 60:
            window.popleft()
        if len(window) >= self.per_minute:
            return False
        window.append(now)
        return True


def _experiment_json(row: ExperimentRow) -> dict:
    return {**row.definition, "version": row.version, "epoch": row.epoch}


def _issues(exc: ValidationError) -> list[str]:
    return [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]


def create_app(settings: Settings | None = None, store: Store | None = None) -> FastAPI:
    settings = settings or Settings()
    if store is None:
        store = Store(
            make_sessionmaker(make_engine(settings.database_url)),
            exposure_grace_seconds=settings.exposure_grace_seconds,
        )
    if settings.seed_demo and store.site_count() == 0:
        seed_demo(store, settings.public_url)

    app = FastAPI(title="OpenFrame", version="0.2.0")
    app.state.store = store
    scans = ScanStore(store.sessions, settings.data_dir)
    limiter = RateLimiter(settings.collect_rate_limit_per_minute)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization"],
    )

    @app.exception_handler(StoreError)
    async def _store_error(_: Request, exc: StoreError) -> JSONResponse:
        return JSONResponse({"error": exc.message}, status_code=exc.status)

    def require_admin(authorization: Annotated[str | None, Header()] = None) -> None:
        if not authorization or not secrets.compare_digest(authorization, f"Bearer {settings.admin_token}"):
            raise HTTPException(401, "missing or wrong admin token")

    def require_site(site: str) -> str:
        if store.site(site) is None:
            raise HTTPException(404, "unknown site")
        return site

    async def json_body(request: Request) -> object:
        raw = await request.body()
        if len(raw) > MAX_BODY_BYTES:
            raise HTTPException(413, "request body too large")
        try:
            return json.loads(raw)
        except ValueError:
            raise HTTPException(400, "body must be JSON") from None

    # ---- public: used by the snippet on customer sites -------------------------------------------

    @app.get("/of.js")
    def snippet() -> FileResponse:
        return FileResponse(
            settings.snippet_path, media_type="application/javascript", headers={"Cache-Control": "public, max-age=300"}
        )

    @app.get("/v1/config")
    def config(site: Annotated[str, Query()]) -> JSONResponse:
        require_site(site)
        # no-cache: pausing an experiment must reach browsers within the snippet's own 60 s cache.
        return JSONResponse(
            {"site": site, "experiments": store.snippet_config(site)}, headers={"Cache-Control": "no-cache"}
        )

    @app.post("/v1/collect", status_code=204)
    async def collect(request: Request) -> Response:
        client = request.client.host if request.client else "unknown"
        if not limiter.allow(client):
            raise HTTPException(429, "too many event batches")
        try:
            body = CollectBody.model_validate(await json_body(request))
        except ValidationError:
            raise HTTPException(400, "invalid event batch") from None
        site = store.site(body.site)
        if site is None:
            raise HTTPException(404, "unknown site")
        # The Origin check filters out other websites' browsers. It is not authentication: any
        # non-browser client can send any Origin header.
        origin = request.headers.get("origin")
        if origin and origin not in site.origins:
            raise HTTPException(403, "events from this origin are not accepted for this site")
        stored, dropped = store.insert_snippet_events(
            site.id, body.vid, [CollectedEvent(**e.model_dump()) for e in body.events]
        )
        return Response(
            status_code=204, headers={"X-OpenFrame-Stored": str(stored), "X-OpenFrame-Dropped": str(dropped)}
        )

    # ---- admin: dashboard and agents ------------------------------------------------------------

    @app.post("/v1/sites", status_code=201, dependencies=[Depends(require_admin)])
    async def create_site(request: Request) -> dict:
        try:
            data = SiteIn.model_validate(await json_body(request))
        except ValidationError as exc:
            raise HTTPException(400, "; ".join(_issues(exc))) from None
        site = store.save_site(name=data.name, origins=data.origins, site_id=data.id)
        install = f'<script async src="{settings.public_url}/of.js" data-site="{site.id}"></script>'
        return {"id": site.id, "name": site.name, "origins": site.origins, "install": install}

    @app.get("/v1/experiments", dependencies=[Depends(require_admin)])
    def list_experiments(site: Annotated[str, Query()]) -> dict:
        require_site(site)
        return {"site": site, "experiments": [_experiment_json(r) for r in store.experiments(site)]}

    @app.post("/v1/experiments", status_code=201, dependencies=[Depends(require_admin)])
    async def save_experiment(request: Request, site: Annotated[str, Query()]) -> JSONResponse:
        require_site(site)
        try:
            row = store.save_experiment(site, await json_body(request))
        except ValidationError as exc:
            return JSONResponse({"error": "invalid experiment", "issues": _issues(exc)}, status_code=400)
        return JSONResponse(_experiment_json(row), status_code=201)

    @app.post("/v1/experiments/{experiment_id}/status", dependencies=[Depends(require_admin)])
    async def set_status(request: Request, experiment_id: str, site: Annotated[str, Query()]) -> dict:
        require_site(site)
        try:
            data = StatusIn.model_validate(await json_body(request))
        except ValidationError as exc:
            raise HTTPException(400, "; ".join(_issues(exc))) from None
        return _experiment_json(store.set_status(site, experiment_id, data.status))

    @app.get("/v1/results", dependencies=[Depends(require_admin)])
    def results(site: Annotated[str, Query()]) -> dict:
        require_site(site)
        return {"site": site, "experiments": store.results(site)}

    @app.get("/v1/snapshots/{snapshot_id}", dependencies=[Depends(require_admin)])
    def snapshot(snapshot_id: str) -> dict:
        snap = scans.snapshot(snapshot_id)
        if snap is None:
            raise HTTPException(404, "unknown snapshot")
        return {
            "id": snap.id,
            "url": snap.url,
            "final_url": snap.final_url,
            "status": snap.status,
            "metrics": snap.metrics,
            "screenshots": [{k: v for k, v in s.items() if k != "path"} for s in snap.screenshots],
            "blocked": snap.blocked,
            "findings": [
                {
                    "id": f.id,
                    "attempt": f.attempt,
                    "status": f.status,
                    "finding": f.data,
                    "confidence": f.confidence,
                    "reasons": f.reasons,
                }
                for f in scans.findings(snapshot_id)
            ],
            "messages": [
                {
                    "type": m.type,
                    "producer": m.producer,
                    "to": m.to,
                    "correlation_id": m.correlation_id,
                    "created_at": m.created_at.isoformat(),
                }
                for m in scans.messages(f"scan_{snapshot_id}")
            ],
        }

    @app.get("/v1/snapshots/{snapshot_id}/screenshots/{viewport}", dependencies=[Depends(require_admin)])
    def screenshot(snapshot_id: str, viewport: Literal["desktop", "mobile"]) -> FileResponse:
        snap = scans.snapshot(snapshot_id)
        shot = next((s for s in (snap.screenshots if snap else []) if s["viewport"] == viewport), None)
        if shot is None:
            raise HTTPException(404, "unknown screenshot")
        return FileResponse(shot["path"], media_type="image/png")

    @app.get("/", response_class=PlainTextResponse)
    def root() -> str:
        return "OpenFrame API is running. Demo store: /demo/  Snippet: /of.js\n"

    app.mount("/demo", StaticFiles(directory=PACKAGE_DIR / "static" / "demo", html=True), name="demo")
    return app
