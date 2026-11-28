"""The public analysis API behind the "paste a URL" page.

Access: an access code (OPENFRAME_ACCESS_CODES, comma-separated) in the X-Access-Code header, or in
?code= for images. Without configured codes the public API is off.

Limits, before any model is called:
- the URL must pass the same safety policy the crawler uses (no private or local addresses);
- each client may start OPENFRAME_ANALYSES_PER_HOUR analyses per hour (default 10);
- all projects together may spend OPENFRAME_DAILY_BUDGET_USD per day (default 1.00), estimated;
- the same URL analyzed in the last 24 hours returns that analysis instead of starting a new one.

The view shows what the page needs and nothing internal: no raw payloads, no admin data.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import time
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from openframe.bus import publish
from openframe.db import FindingRow, LlmCall, MessageRow, Project, Snapshot, Task, VariantRow
from openframe.schemas.events import Envelope
from openframe.score import page_health
from openframe.security.urls import UrlBlocked, UrlPolicy
from openframe.store import Store

AGENTS = [
    ("scout", "Scout", "Captures the page on desktop and mobile"),
    ("auditor", "Auditor", "Finds what may cost conversions, with evidence"),
    ("validator", "Validator", "Checks every piece of evidence against the page"),
    ("strategist", "Strategist", "Turns verified findings into ranked test ideas"),
    ("builder", "Builder", "Writes the best idea as safe page changes"),
    ("qa_guard", "QA Guard", "Previews the change on desktop and mobile"),
]
TASK_KINDS = {
    "scout": {"scan"},
    "auditor": {"audit", "answer"},
    "strategist": {"strategize"},
    "builder": {"build"},
    "qa_guard": {"qa"},
}
REUSE_WINDOW = timedelta(hours=24)


class AnalyzeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: Annotated[str, Field(min_length=4, max_length=2000)]


def access_codes() -> set[str]:
    return {c.strip() for c in os.environ.get("OPENFRAME_ACCESS_CODES", "").split(",") if c.strip()}


def normalize_url(raw: str) -> str:
    raw = raw.strip()
    if "://" not in raw:
        raw = "https://" + raw
    parts = urlsplit(raw)
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", parts.query, ""))


class _Limiter:
    def __init__(self) -> None:
        self.hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str, per_hour: int) -> bool:
        now = time.monotonic()
        window = self.hits[key]
        while window and now - window[0] > 3600:
            window.popleft()
        if len(window) >= per_hour:
            return False
        window.append(now)
        return True


def _feed_text(m: MessageRow) -> str | None:
    """Plain-language lines for the live feed. Internal bookkeeping is left out."""
    p = m.payload
    match m.type:
        case "project.created":
            return f"Started an analysis of {p['start_url']}"
        case "site.crawled":
            return f"Captured the page on desktop and mobile ({p['blocked_requests']} unsafe requests blocked)"
        case "finding.proposed":
            return f"Proposed finding {p['finding']['id']}: {p['finding']['observation']}"
        case "finding.verified":
            return f"Verified {p['finding_id']}: every piece of evidence matches the page"
        case "finding.rejected":
            return f"Rejected {p['finding_id']}: {p['reasons'][0]}"
        case "hypothesis.proposed":
            return f"Test idea: {p['statement']}"
        case "question.asked":
            return f"Asked the {p['ask']}: {p['question']}"
        case "question.answered":
            return f"Answered: {p['answer']}"
        case "variant.built":
            return f"Built variant {p['variant_id']} with {len(p['ops'])} change(s)"
        case "qa.passed":
            return f"Passed {p['variant_id']} on desktop and mobile"
        case "qa.failed":
            return f"Sent {p['variant_id']} back: {p['reasons'][0]}"
        case "task.failed":
            return f"Problem ({p['error_kind']}): {p['detail']}" + (" Retrying." if p["retryable"] else "")
        case "decision.recorded":
            return f"{p['decision']}: {p['reason']}"
    return None


def _agent_status(agent: str, tasks: list[Task], findings: dict[str, dict], project: Project) -> tuple[str, str]:
    terminal = project.state in ("REPORT_READY", "NOTHING_TO_TEST", "FAILED", "CANCELLED", "LEARNING_SAVED")
    if agent == "validator":
        if not findings:
            return (
                ("skipped", "No findings to check") if terminal and project.data.get("snapshot_id") else ("waiting", "")
            )
        pending = sum(f["status"] == "proposed" for f in findings.values())
        verified = sum(f["status"] == "verified" for f in findings.values())
        if pending:
            return "working", f"Checking {pending} finding(s)"
        return "done", f"{verified} verified, {len(findings) - verified} rejected"
    mine = [t for t in tasks if t.kind in TASK_KINDS[agent]]
    if not mine:
        return ("skipped", "Not needed") if terminal else ("waiting", "")
    last = mine[-1]
    if last.status == "running":
        return "working", f"Attempt {last.attempt}" if last.attempt > 1 else "Working"
    if last.status in ("failed", "timed_out") and project.state == "FAILED":
        return "failed", (last.error or "failed")[:200]
    if last.status == "superseded" and terminal:
        return "done", ""
    return "done", f"{len(mine)} run(s)" if len(mine) > 1 else ""


def analysis_view(store: Store, project_id: str) -> dict[str, Any]:
    with store.sessions() as s:
        project = s.get(Project, project_id)
        if project is None or project.data.get("purpose") != "analysis":
            raise HTTPException(404, "unknown analysis")
        d = project.data
        tasks = list(s.scalars(select(Task).where(Task.project_id == project_id).order_by(Task.created_at)))
        snap = s.get(Snapshot, d["snapshot_id"]) if d.get("snapshot_id") else None
        rows = (
            list(
                s.scalars(
                    select(FindingRow)
                    .where(FindingRow.snapshot_id == snap.id)
                    .order_by(FindingRow.id, FindingRow.attempt)
                )
            )
            if snap
            else []
        )
        latest = {r.id: r for r in rows}
        variants = list(
            s.scalars(select(VariantRow).where(VariantRow.project_id == project_id).order_by(VariantRow.created_at))
        )
        messages = list(
            s.scalars(select(MessageRow).where(MessageRow.project_id == project_id).order_by(MessageRow.created_at))
        )
        cost = float(
            s.scalar(select(func.coalesce(func.sum(LlmCall.cost_usd), 0)).where(LlmCall.project_id == project_id)) or 0
        )

    findings = []
    for fid, row in latest.items():
        f = row.data
        findings.append(
            {
                "id": fid,
                "status": row.status,
                "category": f.get("category"),
                "priority": f.get("priority"),
                "heuristic": f.get("heuristic"),
                "observation": f.get("observation"),
                "inference": f.get("inference"),
                "proposed_change": f.get("proposed_change"),
                "confidence": row.confidence,
                "checks": [c["detail"] for c in row.checks if c.get("evidence_index") is not None],
                "reasons": row.reasons,
            }
        )
    order = {"high": 0, "medium": 1, "low": 2}
    findings.sort(key=lambda f: (f["status"] != "verified", order.get(f["priority"] or "low", 3)))
    verified = [f for f in findings if f["status"] == "verified"]

    agents = []
    for key, name, role in AGENTS:
        status, detail = _agent_status(key, tasks, d.get("findings", {}), project)
        agents.append({"key": key, "name": name, "role": role, "status": status, "detail": detail})

    hypotheses = sorted(
        (
            {
                "id": h["hypothesis_id"],
                "statement": h["statement"],
                "ice": h["ice"],
                "status": h["status"],
                "finding_ids": h["finding_ids"],
                "score": h["ice"]["impact"] * h["ice"]["confidence"] * h["ice"]["ease"],
            }
            for h in d.get("hypotheses", {}).values()
        ),
        key=lambda h: -h["score"],
    )
    feed = []
    for m in messages:
        text = _feed_text(m)
        if text:
            feed.append({"time": m.created_at.isoformat(), "agent": m.producer, "type": m.type, "text": text[:400]})

    return {
        "id": project.id,
        "url": project.start_url,
        "state": project.state,
        "done": project.state in ("REPORT_READY", "NOTHING_TO_TEST", "FAILED", "CANCELLED"),
        "failure_reason": project.failure_reason,
        "created_at": project.created_at.isoformat(),
        "agents": agents,
        "screenshots": [
            {"viewport": x["viewport"], "width": x["width"], "height": x["height"]} for x in snap.screenshots
        ]
        if snap
        else [],
        "metrics": {k: v for k, v in (snap.metrics.items() if snap else []) if k in METRICS_SHOWN},
        "findings": findings,
        "score": page_health(verified) if snap and project.state not in ("SCANNING", "CREATED") else None,
        "hypotheses": hypotheses,
        "variants": [
            {
                "id": v.id,
                "status": v.status,
                "revision": v.revision,
                "finding_ids": v.finding_ids,
                "rationale": v.rationale,
                "changes": [_describe_op(op) for op in v.ops],
                "qa_reasons": v.qa_reasons,
                "screenshots": sorted(v.screenshots),
            }
            for v in variants
        ],
        "feed": feed,
        "cost_usd": round(cost, 4),
    }


METRICS_SHOWN = {
    "cta_count",
    "above_fold_cta_count",
    "min_cta_contrast_ratio",
    "form_field_count",
    "h1_count",
    "images_missing_alt",
    "mobile_small_tap_targets",
    "load_time_ms",
}


def _describe_op(op: dict) -> str:
    match op.get("op"):
        case "setText":
            return f'Change the text of {op["selector"]} to "{op["text"]}"'
        case "setAttr":
            return f'Set {op["name"]} of {op["selector"]} to "{op["value"]}"'
        case "setStyle":
            return f"Restyle {op['selector']}: " + ", ".join(f"{k} {v}" for k, v in op["styles"].items())
        case "hide":
            return f"Hide {op['selector']}"
        case "createElement":
            return f'Add a {op["tag"]} "{op["text"]}" {op["position"].replace("before", "before ").replace("after", "after ")} {op["selector"]}'
    return str(op)


def build_router(store: Store, policy: UrlPolicy | None = None) -> APIRouter:
    router = APIRouter()
    limiter = _Limiter()
    policy = policy or UrlPolicy()

    def require_code(request: Request) -> None:
        codes = access_codes()
        if not codes:
            raise HTTPException(403, "The public analysis page is not enabled on this server.")
        given = request.headers.get("x-access-code") or request.query_params.get("code") or ""
        if not any(secrets.compare_digest(given, c) for c in codes):
            raise HTTPException(401, "That access code is not valid.")

    @router.post("/v1/analyses", status_code=202)
    async def start(body: AnalyzeIn, request: Request) -> dict:
        require_code(request)
        url = normalize_url(body.url)
        try:
            await policy.check(url)
        except UrlBlocked as exc:
            raise HTTPException(400, f"This address can't be analyzed: {exc.reason}.") from None

        with store.sessions() as s:
            recent = s.scalars(
                select(Project)
                .where(
                    Project.start_url == url,
                    Project.created_at > datetime.now(UTC) - REUSE_WINDOW,
                    Project.state.notin_(["FAILED", "CANCELLED"]),
                    Project.data["purpose"].astext == "analysis",
                )
                .order_by(Project.created_at.desc())
            ).first()
            if recent is not None:
                return {"id": recent.id, "reused": True}
            today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
            spent = float(
                s.scalar(select(func.coalesce(func.sum(LlmCall.cost_usd), 0)).where(LlmCall.created_at >= today)) or 0
            )
        if spent >= float(os.environ.get("OPENFRAME_DAILY_BUDGET_USD") or 1.0):
            raise HTTPException(429, "Today's analysis budget is used up. Please try again tomorrow.")
        client = request.client.host if request.client else "unknown"
        if not limiter.allow(client, int(os.environ.get("OPENFRAME_ANALYSES_PER_HOUR") or 10)):
            raise HTTPException(429, "Too many analyses from here in the last hour. Please wait a little.")

        origin = f"{urlsplit(url).scheme}://{urlsplit(url).netloc}"
        site_id = "web_" + hashlib.sha256(origin.encode()).hexdigest()[:12]
        store.save_site(site_id=site_id, name=urlsplit(url).hostname or origin, origins=[origin], allow_http=True)
        project_id = f"prj_{secrets.token_hex(8)}"
        env = Envelope.model_validate(
            {
                "type": "project.created",
                "producer": "api",
                "to": "orchestrator",
                "project_id": project_id,
                "correlation_id": project_id,
                "payload": {
                    "site_id": site_id,
                    "start_url": url,
                    "goal_metric": "conversions",
                    "purpose": "analysis",
                    "mode": "real",
                },
            }
        )
        with store.sessions.begin() as s:
            publish(s, env)
        return {"id": project_id, "reused": False}

    @router.get("/v1/analyses/{project_id}")
    def view(project_id: str, request: Request) -> dict:
        require_code(request)
        with store.sessions() as s:
            exists = s.get(Project, project_id) is not None
        if not exists:
            return {
                "id": project_id,
                "state": "STARTING",
                "done": False,
                "agents": [],
                "feed": [],
                "findings": [],
                "screenshots": [],
            }
        return analysis_view(store, project_id)

    @router.get("/v1/analyses/{project_id}/screenshots/{viewport}")
    def screenshot(project_id: str, viewport: Literal["desktop", "mobile"], request: Request) -> FileResponse:
        require_code(request)
        with store.sessions() as s:
            project = s.get(Project, project_id)
            snap = s.get(Snapshot, project.data["snapshot_id"]) if project and project.data.get("snapshot_id") else None
            shot = next((x for x in (snap.screenshots if snap else []) if x["viewport"] == viewport), None)
        if shot is None:
            raise HTTPException(404, "no screenshot yet")
        return FileResponse(shot["path"], media_type="image/png")

    @router.get("/v1/analyses/{project_id}/variants/{variant_id}/{name}")
    def variant_screenshot(
        project_id: str,
        variant_id: str,
        name: Literal["desktop_before", "desktop_after", "mobile_before", "mobile_after"],
        request: Request,
    ) -> FileResponse:
        require_code(request)
        with store.sessions() as s:
            v = s.get(VariantRow, variant_id)
        if v is None or v.project_id != project_id or name not in v.screenshots:
            raise HTTPException(404, "no such screenshot")
        return FileResponse(v.screenshots[name], media_type="image/png")

    return router
