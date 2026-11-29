"""HTTP API: the snippet and its config, event collection, and the admin API for sites, experiments
and results. Run with:  uv run uvicorn openframe.api.app:create_app --factory --port 4000
"""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from collections import defaultdict, deque
from collections.abc import Callable
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from openframe.bus import publish
from openframe.db import (
    ExperimentRow,
    Lesson,
    MessageRow,
    Project,
    Task,
    Thread,
    VariantRow,
    make_engine,
    make_sessionmaker,
)
from openframe.demo import seed_demo
from openframe.schemas.events import Envelope
from openframe.settings import PACKAGE_DIR, Settings, require_secret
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


class ProjectIn(_Strict):
    site_id: str
    start_url: Annotated[str, Field(min_length=1, max_length=2000)]
    goal_metric: Annotated[str, Field(min_length=1, max_length=128)]
    #: {"id": "...", "type": "click" | "submit", "selector": "..."} or {"id", "type": "pageview", "path"}
    goal: dict
    mode: Literal["real", "simulation"] = "real"
    simulation: dict | None = None
    constraints: list[Annotated[str, Field(max_length=2000)]] = Field(default_factory=list, max_length=20)


class ReasonIn(_Strict):
    reason: Annotated[str, Field(min_length=1, max_length=2000)] = "Cancelled by a user."


class NoteIn(_Strict):
    note: Annotated[str, Field(max_length=2000)] = ""


class ApprovalIn(_Strict):
    variant_ids: Annotated[list[str], Field(min_length=1, max_length=3)]
    note: Annotated[str, Field(max_length=2000)] = ""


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


def _cost(session, project_id: str) -> dict:
    """Estimated model spend for a project, by agent and model (list prices unless overridden)."""
    from sqlalchemy import func as f

    from openframe import llm
    from openframe.db import LlmCall

    rows = session.execute(
        select(
            LlmCall.agent,
            LlmCall.model,
            f.count(),
            f.sum(LlmCall.input_tokens),
            f.sum(LlmCall.output_tokens),
            f.sum(LlmCall.cost_usd),
        )
        .where(LlmCall.project_id == project_id)
        .group_by(LlmCall.agent, LlmCall.model)
    ).all()
    by_agent = [
        {
            "agent": a,
            "model": m,
            "calls": n,
            "input_tokens": int(i or 0),
            "output_tokens": int(o or 0),
            "usd": round(float(c or 0), 5),
        }
        for a, m, n, i, o, c in rows
    ]
    return {
        "usd": round(sum(x["usd"] for x in by_agent), 5),
        "budget_usd": llm.budget_usd(),
        "by_agent": by_agent,
        "estimate": True,
    }


#: Requests that never queue work for the worker (the snippet's traffic), so they don't start one.
NO_WAKE_PATHS = frozenset({"/v1/collect", "/v1/config"})


def create_app(
    settings: Settings | None = None, store: Store | None = None, wake: Callable[[], None] | None = None
) -> FastAPI:
    """``wake``, when given, is called after every successful write so an on-demand worker starts
    (see ``openframe.wake``). It runs in a thread after the response, so it never slows a request."""
    settings = settings or Settings()
    require_secret("OPENFRAME_ADMIN_TOKEN", settings.admin_token)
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
        allow_headers=["Content-Type", "Authorization", "X-Access-Code"],
    )

    if wake is not None:
        pending: set[asyncio.Task] = set()

        @app.middleware("http")
        async def _wake_worker(request: Request, call_next):  # type: ignore[no-untyped-def]
            response = await call_next(request)
            if request.method == "POST" and response.status_code < 400 and request.url.path not in NO_WAKE_PATHS:
                task = asyncio.create_task(asyncio.to_thread(wake))
                pending.add(task)
                task.add_done_callback(pending.discard)
            return response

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
            {"site": site, "experiments": store.snippet_config(site), "applied": store.applied_config(site)},
            headers={"Cache-Control": "no-cache"},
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

    @app.get("/v1/sites", dependencies=[Depends(require_admin)])
    def list_sites() -> dict:
        from openframe.db import Site

        with store.sessions() as session:
            rows = session.scalars(select(Site).order_by(Site.created_at)).all()
            return {"sites": [{"id": r.id, "name": r.name, "origins": r.origins} for r in rows]}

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

    # ---- projects: every change goes to the Orchestrator as a catalog event -------------------------

    def send(project_id: str, type_: str, payload: dict) -> str:
        env = Envelope.model_validate(
            {
                "type": type_,
                "producer": "api",
                "to": "orchestrator",
                "project_id": project_id,
                "correlation_id": project_id,
                "payload": payload,
            }
        )
        with store.sessions.begin() as session:
            publish(session, env)
        return env.id

    def require_project(project_id: str) -> Project:
        with store.sessions() as session:
            project = session.get(Project, project_id)
        if project is None:
            raise HTTPException(404, "unknown project (it appears once the worker has processed project.created)")
        return project

    async def body_as(model: type[BaseModel], request: Request) -> BaseModel:
        raw = await request.body()
        try:
            return model.model_validate(json.loads(raw) if raw else {})
        except (ValueError, ValidationError) as exc:
            detail = "; ".join(_issues(exc)) if isinstance(exc, ValidationError) else "body must be JSON"
            raise HTTPException(400, detail) from None

    @app.post("/v1/projects", status_code=202, dependencies=[Depends(require_admin)])
    async def create_project(request: Request) -> dict:
        data = await body_as(ProjectIn, request)
        assert isinstance(data, ProjectIn)
        require_site(data.site_id)
        project_id = f"prj_{secrets.token_hex(8)}"
        try:
            message_id = send(project_id, "project.created", data.model_dump(exclude_none=True))
        except ValidationError as exc:
            raise HTTPException(400, "; ".join(_issues(exc))) from None
        return {"id": project_id, "message_id": message_id}

    @app.get("/v1/projects/{project_id}", dependencies=[Depends(require_admin)])
    def get_project(project_id: str) -> dict:
        project = require_project(project_id)
        with store.sessions() as session:
            tasks = session.scalars(select(Task).where(Task.project_id == project_id).order_by(Task.created_at)).all()
            threads = session.scalars(
                select(Thread).where(Thread.project_id == project_id).order_by(Thread.created_at)
            ).all()
            return {
                "id": project.id,
                "site_id": project.site_id,
                "start_url": project.start_url,
                "state": project.state,
                "last_good_state": project.last_good_state,
                "failure_reason": project.failure_reason,
                "current_task_id": project.current_task_id,
                "data": project.data,
                "tasks": [
                    {
                        "id": t.id,
                        "kind": t.kind,
                        "agent": t.agent,
                        "status": t.status,
                        "attempt": t.attempt,
                        "error": t.error,
                    }
                    for t in tasks
                ],
                "variants": [
                    {
                        "id": v.id,
                        "hypothesis_id": v.hypothesis_id,
                        "finding_ids": v.finding_ids,
                        "revision": v.revision,
                        "status": v.status,
                        "ops": v.ops,
                        "summary": v.summary,
                        "rationale": v.rationale,
                        "qa_reasons": v.qa_reasons,
                        "screenshots": sorted(v.screenshots),
                    }
                    for v in session.scalars(
                        select(VariantRow).where(VariantRow.project_id == project_id).order_by(VariantRow.created_at)
                    )
                ],
                "cost": _cost(session, project_id),
                "lessons": [
                    {"id": x.id, "mode": x.mode, "heuristic": x.heuristic, "outcome": x.outcome, "summary": x.summary}
                    for x in session.scalars(
                        select(Lesson).where(Lesson.site_id == project.site_id).order_by(Lesson.created_at)
                    )
                ],
                "threads": [
                    {
                        "id": t.id,
                        "kind": t.kind,
                        "asker": t.asker,
                        "answerer": t.answerer,
                        "rounds": t.rounds,
                        "status": t.status,
                        "exchanges": t.exchanges,
                    }
                    for t in threads
                ],
            }

    @app.get("/v1/projects/{project_id}/messages", dependencies=[Depends(require_admin)])
    def project_messages(project_id: str) -> dict:
        """The agent room: every catalog event of the project, in order."""
        with store.sessions() as session:
            rows = session.scalars(
                select(MessageRow).where(MessageRow.project_id == project_id).order_by(MessageRow.created_at)
            ).all()
            return {
                "project_id": project_id,
                "messages": [
                    {
                        "id": m.id,
                        "type": m.type,
                        "producer": m.producer,
                        "to": m.to,
                        "task_id": m.task_id,
                        "correlation_id": m.correlation_id,
                        "payload": m.payload,
                        "created_at": m.created_at.isoformat(),
                    }
                    for m in rows
                ],
            }

    @app.get("/v1/variants/{variant_id}/screenshots/{name}", dependencies=[Depends(require_admin)])
    def variant_screenshot(
        variant_id: str, name: Literal["desktop_before", "desktop_after", "mobile_before", "mobile_after"]
    ) -> FileResponse:
        with store.sessions() as session:
            variant = session.get(VariantRow, variant_id)
        path = variant.screenshots.get(name) if variant else None
        if not path:
            raise HTTPException(404, "no such screenshot")
        return FileResponse(path, media_type="image/png")

    @app.post("/v1/projects/{project_id}/cancel", status_code=202, dependencies=[Depends(require_admin)])
    async def cancel_project(project_id: str, request: Request) -> dict:
        require_project(project_id)
        data = await body_as(ReasonIn, request)
        return {"message_id": send(project_id, "project.cancelled", data.model_dump())}

    @app.post("/v1/projects/{project_id}/resume", status_code=202, dependencies=[Depends(require_admin)])
    async def resume_project(project_id: str, request: Request) -> dict:
        require_project(project_id)
        data = await body_as(NoteIn, request)
        return {"message_id": send(project_id, "project.resumed", data.model_dump())}

    @app.post("/v1/projects/{project_id}/approve", status_code=202, dependencies=[Depends(require_admin)])
    async def approve(project_id: str, request: Request) -> dict:
        require_project(project_id)
        data = await body_as(ApprovalIn, request)
        assert isinstance(data, ApprovalIn)
        payload = {"variant_ids": data.variant_ids, "decided_by": "admin", "note": data.note}
        return {"message_id": send(project_id, "approval.granted", payload)}

    @app.post("/v1/projects/{project_id}/deny", status_code=202, dependencies=[Depends(require_admin)])
    async def deny(project_id: str, request: Request) -> dict:
        require_project(project_id)
        data = await body_as(ApprovalIn, request)
        assert isinstance(data, ApprovalIn)
        payload = {"variant_ids": data.variant_ids, "decided_by": "admin", "note": data.note}
        return {"message_id": send(project_id, "approval.denied", payload)}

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

    from openframe.api.public import build_router

    app.include_router(build_router(store, data_dir=settings.data_dir))
    app.mount("/room", StaticFiles(directory=PACKAGE_DIR / "static" / "room", html=True), name="room")
    app.mount("/demo", StaticFiles(directory=PACKAGE_DIR / "static" / "demo", html=True), name="demo")
    return app
