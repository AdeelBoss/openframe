"""The public analysis API behind the "paste a URL" page.

Access: an access code (OPENFRAME_ACCESS_CODES, comma-separated) in the X-Access-Code header, or in
?code= for images. Without configured codes the public API is off.

Limits, before any model is called:
- the URL must pass the same safety policy the crawler uses (no private or local addresses);
- each client may start OPENFRAME_ANALYSES_PER_HOUR analyses per hour (default 10);
- all projects together may spend OPENFRAME_DAILY_BUDGET_USD per day (default 1.00), estimated;
- the same URL and goal analyzed in the last 24 hours returns that analysis instead of starting a new
  one, unless the visitor asks to run it again ("fresh"), or the demo store changed since. A run still
  in progress is always returned.

Approval (demo store only): a finished analysis of the demo store whose previewed change passed QA may
be approved. It runs as a simulated test, and a winner is applied to the demo store's files, so the
next analysis shows whether the page improved. Other sites are only ever analyzed, never changed.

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

from openframe.agents.experiments import demo_site_id, is_demo_url
from openframe.bus import publish
from openframe.db import (
    FindingRow,
    Lesson,
    LlmCall,
    MessageRow,
    Project,
    Snapshot,
    Task,
    VariantRow,
    VisitSessionRow,
)
from openframe.schemas.events import Envelope
from openframe.score import page_health
from openframe.security.urls import UrlBlocked, UrlPolicy
from openframe.store import Store

AGENTS = [
    ("scout", "Scout", "Captures the page on desktop and mobile"),
    ("visitor", "Visitors", "Simulated visitors try to use the site (AI walkthrough)"),
    ("auditor", "Auditor", "Finds what may cost conversions, with evidence"),
    ("validator", "Validator", "Checks every piece of evidence against the page"),
    ("strategist", "Strategist", "Turns verified findings into ranked test ideas"),
    ("builder", "Builder", "Writes the best idea as safe page changes"),
    ("qa_guard", "QA Guard", "Previews the change on desktop and mobile"),
]
TASK_KINDS = {
    "scout": {"scan"},
    "visitor": {"visit"},
    "auditor": {"audit", "answer"},
    "strategist": {"strategize"},
    "builder": {"build"},
    "qa_guard": {"qa"},
}
REUSE_WINDOW = timedelta(hours=24)
DONE = ("REPORT_READY", "NOTHING_TO_TEST", "FAILED", "CANCELLED", "LEARNING_SAVED")
#: States of the AI comparison that follows an approved demo analysis.
TEST_STATES = ("COMPARING", "SHIPPING", "COMPLETED", "LEARNING_SAVED")


class AnalyzeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: Annotated[str, Field(min_length=4, max_length=2000)]
    #: Optional: what one simulated visitor should try to do, e.g. "buy a bag of coffee".
    goal: Annotated[str, Field(max_length=300)] = ""
    #: Run again instead of returning a recent analysis of the same page. Limits and budget still apply.
    fresh: bool = False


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
        case "session.recorded":
            outcome = {
                "succeeded": "reached the goal",
                "gave_up": "gave up",
                "step_limit": "ran out of steps",
                "blocked": "could not open the page",
            }[p["outcome"]]
            first = f" First struggle: {p['struggles'][0]}" if p["struggles"] else ""
            where = {"control": " on the original page", "variant": " on the page with the change"}.get(
                p.get("arm") or "", ""
            )
            return (
                f"Simulated visitor ({p['persona']}, {p['device']}){where} {outcome} after {p['steps']} step(s).{first}"
            )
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
        case "experiment.published":
            return (
                f"Started the {p['mode']} test {p['experiment_id']}: visitors split between the original and the change"
            )
        case "guardrail.tripped":
            return f"Paused the test: {p['rule']} at {p['value']:g} (limit {p['threshold']:g})"
        case "experiment.concluded":
            return f"Test finished ({p['outcome'].replace('_', ' ')}): {p['summary']}"
        case "comparison.recorded":
            verdict = "The change helped" if p["outcome"] == "better" else "The change did not help"
            return f"{verdict}: {p['reason']}"
        case "change.shipped":
            return f"Applied the change to the demo store's page {p['path']}, through its snippet"
        case "learning.saved":
            return f"Saved the lesson: {p['effect']}"
    return None


def _health(s: Any, snapshot_id: str | None) -> dict | None:
    if not snapshot_id:
        return None
    rows = s.scalars(
        select(FindingRow).where(FindingRow.snapshot_id == snapshot_id).order_by(FindingRow.id, FindingRow.attempt)
    ).all()
    latest = {r.id: r for r in rows}
    return page_health(
        {"category": r.data.get("category"), "priority": r.data.get("priority"), "confidence": r.confidence}
        for r in latest.values()
        if r.status == "verified"
    )


def approval_status(project: Project, variants: list[VariantRow], demo_ready: bool) -> dict:
    """Whether this analysis's change may be approved, and if not, why (in plain words)."""
    d = project.data
    current = [
        v.id
        for v in variants
        if v.hypothesis_id == d.get("chosen") and v.revision == d.get("revision") and v.status == "passed"
    ]
    reason = ""
    if d.get("comparison") or project.state in TEST_STATES:
        reason = "Already approved."
    elif not is_demo_url(project.start_url):
        reason = "OpenFrame only analyzes this site. Changes can be applied to the demo store only."
    elif not demo_ready:
        reason = "The demo store is not set up on this server, so nothing can be applied to it."
    elif project.state != "REPORT_READY":
        reason = "The analysis has not finished."
    elif not current:
        reason = "Only a change that passed QA on desktop and mobile can be approved."
    return {"allowed": not reason, "reason": reason, "variant_ids": current if not reason else []}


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
    if agent == "visitor" and not project.data.get("visitors"):
        return "skipped", "Not requested"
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
            s.scalars(
                select(MessageRow)
                .where(MessageRow.project_id == project_id, MessageRow.type != "results.update")
                .order_by(MessageRow.created_at)
            )
        )
        # The analysis of the same page before this one, to show whether the score changed.
        previous = s.scalars(
            select(Project)
            .where(
                Project.start_url == project.start_url,
                Project.created_at < project.created_at,
                Project.data["purpose"].astext == "analysis",
                Project.state.notin_(["FAILED", "CANCELLED", "NOTHING_TO_TEST", "CREATED", "SCANNING"]),
            )
            .order_by(Project.created_at.desc())
        ).first()
        previous_score = None
        if previous is not None:
            health = _health(s, previous.data.get("snapshot_id"))
            if health is not None:
                previous_score = {
                    "id": previous.id,
                    "overall": health["overall"],
                    "created_at": previous.created_at.isoformat(),
                    "change_applied": bool(previous.data.get("shipped")),
                }
        test = _test_view(s, project, tasks)
        journeys = list(
            s.scalars(
                select(VisitSessionRow)
                .where(VisitSessionRow.project_id == project_id, VisitSessionRow.arm.is_(None))
                .order_by(VisitSessionRow.created_at)
            )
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
        "done": project.state in DONE,
        "failure_reason": project.failure_reason,
        "created_at": project.created_at.isoformat(),
        "goal": project.data.get("visitor_goal") or "",
        "agents": agents,
        "screenshots": [
            {"viewport": x["viewport"], "width": x["width"], "height": x["height"]} for x in snap.screenshots
        ]
        if snap
        else [],
        "metrics": {k: v for k, v in (snap.metrics.items() if snap else []) if k in METRICS_SHOWN},
        "findings": findings,
        "visitors": [_journey(j) for j in journeys],
        "score": page_health(verified) if snap and project.state not in ("SCANNING", "CREATED") else None,
        "previous_score": previous_score,
        "approval": approval_status(project, variants, store.site(demo_site_id()) is not None),
        "test": test,
        "hypotheses": hypotheses,
        "variants": [
            {
                "id": v.id,
                "status": v.status,
                "revision": v.revision,
                "finding_ids": v.finding_ids,
                "summary": v.summary,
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


TEST_STEPS = [
    ("visitor", "Visitors", "AI visitors try the same tasks on the original and on the change", {"compare"}),
    ("shipper", "Launcher", "Applies the change to the demo store, if it helped", {"ship"}),
    ("librarian", "Librarian", "Saves what was learned", {"learn"}),
]


def _test_view(s: Any, project: Project, tasks: list[Task]) -> dict | None:
    """The AI comparison after an approved demo analysis, or None before approval."""
    d = project.data
    if project.state not in TEST_STATES and not d.get("comparison"):
        return None
    steps = []
    for key, name, role, kinds in TEST_STEPS:
        mine = [t for t in tasks if t.kind in kinds]
        if not mine:
            skipped = project.state in ("COMPLETED", "LEARNING_SAVED")
            status = "skipped" if skipped else "waiting"
            detail = "The change did not help, so nothing was applied" if key == "shipper" and skipped else ""
        else:
            last = mine[-1]
            status = {"running": "working", "failed": "failed", "timed_out": "failed"}.get(last.status, "done")
            detail = (last.error or "")[:200] if status == "failed" else ""
        steps.append({"key": key, "name": name, "role": role, "status": status, "detail": detail})
    lesson = s.get(Lesson, d["lesson_id"]) if d.get("lesson_id") else None
    comparison = d.get("comparison")
    rows = s.scalars(
        select(VisitSessionRow)
        .where(VisitSessionRow.project_id == project.id, VisitSessionRow.arm.is_not(None))
        .order_by(VisitSessionRow.created_at)
    ).all()
    arms: dict[str, list[dict]] = {"control": [], "variant": []}
    for r in rows:
        arms.setdefault(r.arm or "control", []).append(_journey(r))
    return {
        "state": project.state,
        "done": project.state in DONE,
        "steps": steps,
        "comparison": {k: comparison[k] for k in ("control", "variant", "outcome", "reason")} if comparison else None,
        "journeys": arms,
        "shipped": d.get("shipped"),
        "lesson": lesson.summary if lesson else None,
    }


def _journey(j: VisitSessionRow) -> dict:
    return {
        "id": j.id,
        "persona": j.persona,
        "device": j.device,
        "task": j.task,
        "outcome": j.outcome,
        "struggles": j.struggles,
        "steps": [
            {
                "n": st["n"],
                "action": st["action"],
                "target": st.get("target", ""),
                "text": st.get("text", ""),
                "thought": st.get("thought", ""),
                "struggle": st.get("struggle", ""),
                "result": st.get("result", ""),
                "url": st.get("url", ""),
                "blocked": st.get("blocked", []),
                "screenshot": bool(st.get("screenshot")),
            }
            for st in j.steps
        ],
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
            ).all()
            goal = body.goal.strip()
            changed = store.applied_changed_at(demo_site_id()) if is_demo_url(url) else None
            same = [
                p
                for p in recent
                if (p.data.get("visitor_goal") or "") == goal and (changed is None or p.created_at > changed)
            ]
            running = next((p for p in same if p.state not in DONE), None)
            if running is not None:
                return {"id": running.id, "reused": True}  # never two runs of the same page at once
            if same and not body.fresh:
                return {"id": same[0].id, "reused": True}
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
                    "visitors": int(os.environ.get("OPENFRAME_ANALYSIS_VISITORS") or 3),
                    **({"visitor_goal": body.goal.strip()} if body.goal.strip() else {}),
                    "mode": "real",
                },
            }
        )
        with store.sessions.begin() as s:
            publish(s, env)
        return {"id": project_id, "reused": False}

    @router.post("/v1/analyses/{project_id}/approve", status_code=202)
    def approve(project_id: str, request: Request) -> dict:
        """Demo store only: test the previewed change with simulated visitors; apply it if it wins."""
        require_code(request)
        with store.sessions() as s:
            project = s.get(Project, project_id)
            if project is None or project.data.get("purpose") != "analysis":
                raise HTTPException(404, "unknown analysis")
            variants = list(s.scalars(select(VariantRow).where(VariantRow.project_id == project_id)))
            status = approval_status(project, variants, store.site(demo_site_id()) is not None)
        if not status["allowed"]:
            raise HTTPException(409, status["reason"])
        env = Envelope.model_validate(
            {
                "type": "approval.granted",
                "producer": "api",
                "to": "orchestrator",
                "project_id": project_id,
                "correlation_id": project_id,
                "payload": {"variant_ids": status["variant_ids"], "decided_by": "access-code"},
            }
        )
        with store.sessions.begin() as s:
            publish(s, env)
        return {"id": project_id, "approved": True}

    @router.get("/v1/demo")
    def demo_status(request: Request) -> dict:
        """The demo store's applied changes: what its snippet applies for every visitor."""
        require_code(request)
        site = demo_site_id()
        changes = store.applied_changes(site)
        return {
            "enabled": store.site(site) is not None,
            "changed_pages": sorted({p for c in changes for p in c.pages}),
            "changes": [
                {"id": c.id, "pages": c.pages, "summary": c.summary, "created_at": c.created_at.isoformat()}
                for c in changes
            ],
        }

    @router.post("/v1/demo/reset")
    def demo_reset(request: Request) -> dict:
        """Removes the demo store's applied changes: its snippet shows the original pages again."""
        require_code(request)
        if store.site(demo_site_id()) is None:
            raise HTTPException(409, "The demo store is not set up on this server.")
        return {"ok": True, "removed": store.remove_applied(demo_site_id())}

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

    @router.get("/v1/analyses/{project_id}/visits/{session_id}/{step}")
    def visit_step(project_id: str, session_id: str, step: int, request: Request) -> FileResponse:
        require_code(request)
        with store.sessions() as s:
            row = s.get(VisitSessionRow, session_id)
        shot = next((st.get("screenshot") for st in (row.steps if row else []) if st.get("n") == step), None)
        if row is None or row.project_id != project_id or not shot:
            raise HTTPException(404, "no such step")
        return FileResponse(shot, media_type="image/png")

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
