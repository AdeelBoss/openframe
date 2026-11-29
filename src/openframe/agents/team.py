"""The agents that exist so far, as inbox consumers: Scout, Auditor, Strategist, and the validator.

Builder, QA Guard, Launcher, Analyst and Librarian arrive in Milestones 4 to 6. Until then the
Orchestrator parks a project that needs them, with a recorded reason.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from openframe.agents.auditor import AuditInput, Auditor, AuditorError, Rejection
from openframe.agents.runtime import AgentError, FailureKind, TaskContext
from openframe.agents.strategist import Strategist, StrategyInput
from openframe.browser.crawler import CrawlError
from openframe.bus import Handler, Outcome
from openframe.db import FindingRow, Lesson, Project, Snapshot, Thread, VisitSessionRow
from openframe.pipeline.scan import Crawls, _unique_ids
from openframe.schemas.events import Envelope
from openframe.schemas.evidence import HypothesisPrior, PageSnapshot, Screenshot, Verified, validate_finding
from openframe.store import ScanStore


def _project(sessions: sessionmaker, project_id: str) -> Project:
    with sessions() as s:
        project = s.get(Project, project_id)
        if project is None:
            raise AgentError("tool_error", f"unknown project {project_id}", retryable=False)
        s.expunge(project)
        return project


def _snapshot(sessions: sessionmaker, snapshot_id: str) -> Snapshot:
    with sessions() as s:
        snap = s.get(Snapshot, snapshot_id)
        if snap is None:
            raise AgentError("tool_error", f"unknown snapshot {snapshot_id}", retryable=False)
        s.expunge(snap)
        return snap


def _audit_input(snap: Snapshot, sessions: list[dict] | None = None) -> AuditInput:
    return AuditInput(
        url=snap.final_url,
        metrics=snap.metrics,
        elements=snap.elements,
        text=snap.text,
        screenshots={s["viewport"]: Path(s["path"]).read_bytes() for s in snap.screenshots if Path(s["path"]).exists()},
        sessions=sessions or [],
    )


def _journeys(sessions: sessionmaker, project_id: str) -> list[dict]:
    """The simulated visitors' journeys, condensed for the Auditor."""
    with sessions() as s:
        rows = s.scalars(
            select(VisitSessionRow)
            .where(VisitSessionRow.project_id == project_id, VisitSessionRow.arm.is_(None))
            .order_by(VisitSessionRow.created_at)
        ).all()
        return [
            {
                "session_id": r.id,
                "persona": r.persona,
                "device": r.device,
                "task": r.task,
                "outcome": r.outcome,
                "steps": [
                    {k: st[k] for k in ("n", "url", "action", "target", "thought", "struggle", "result") if st.get(k)}
                    for st in r.steps
                ],
            }
            for r in rows
        ]


def session_step_counts(s: Session, project_id: str) -> dict[str, int]:
    rows = s.scalars(select(VisitSessionRow).where(VisitSessionRow.project_id == project_id)).all()
    return {r.id: len(r.steps) for r in rows}


def _latest_findings(s: Session, snapshot_id: str) -> dict[str, FindingRow]:
    rows = s.scalars(
        select(FindingRow).where(FindingRow.snapshot_id == snapshot_id).order_by(FindingRow.id, FindingRow.attempt)
    ).all()
    return {r.id: r for r in rows}  # later attempts overwrite earlier ones


def _auditor_error(exc: AuditorError) -> AgentError:
    return AgentError(exc.kind, exc.detail, retryable=exc.retryable)


@dataclass
class ScoutAgent:
    crawler: Crawls
    scans: ScanStore
    actor: str = "scout"

    async def perform(self, ctx: TaskContext) -> list[Envelope]:
        project = _project(self.scans.sessions, ctx.project_id)
        try:
            crawl = await self.crawler.crawl(project.start_url)
        except CrawlError as exc:
            kind: FailureKind = "timeout" if exc.kind == "timeout" else "tool_error"
            detail = f"{exc.kind}: {exc.detail}"
            host = (urlsplit(project.start_url).hostname or "").lower()
            if exc.kind == "blocked" and host in ("localhost", "127.0.0.1", "::1"):
                detail += (
                    ". The agents' browser runs in its own container, where localhost is not your computer."
                    " For the demo store use http://demo/ (you visit it at http://localhost:4300/)."
                )
            raise AgentError(kind, detail, retryable=exc.kind != "blocked") from exc
        snapshot_id = f"snap_{secrets.token_hex(8)}"
        self.scans.save_snapshot(snapshot_id, crawl, project.site_id)
        ctx.result_refs = [snapshot_id]
        ctx.summary = f"{crawl.final_url}: {crawl.request_count} requests, {len(crawl.blocked)} blocked"
        shots = [{"id": s.id, "viewport": s.viewport, "width": s.width, "height": s.height} for s in crawl.screenshots]
        return [
            ctx.emit(
                "site.crawled",
                {
                    "snapshot_id": snapshot_id,
                    "url": crawl.final_url,
                    "screenshots": shots,
                    "metrics": crawl.metrics,
                    "blocked_requests": len(crawl.blocked),
                },
                correlation=snapshot_id,
            )
        ]


@dataclass
class AuditorAgent:
    auditor: Auditor
    sessions: sessionmaker
    actor: str = "auditor"

    async def perform(self, ctx: TaskContext) -> list[Envelope]:
        if ctx.kind == "answer":
            return await self._answer(ctx)
        snapshot_id, *rejected_ids = ctx.input_refs
        snap = _snapshot(self.sessions, snapshot_id)
        audit = _audit_input(snap, _journeys(self.sessions, ctx.project_id))
        try:
            if rejected_ids:
                with self.sessions() as s:
                    latest = _latest_findings(s, snapshot_id)
                rejections = [Rejection(latest[f].data, list(latest[f].reasons)) for f in rejected_ids if f in latest]
                proposals = await self.auditor.revise(audit, rejections)
            else:
                proposals = _unique_ids(await self.auditor.propose(audit))
        except AuditorError as exc:
            raise _auditor_error(exc) from exc
        out, discarded = [], 0
        for finding in proposals:
            finding = {**finding, "page_url": snap.final_url}
            try:
                # Both the Orchestrator and the validator consume proposals.
                out.append(
                    ctx.emit("finding.proposed", {"finding": finding}, correlation=str(finding.get("id")), to=None)
                )
            except Exception:  # noqa: BLE001 - a malformed finding is dropped, not the whole audit
                discarded += 1
        ctx.result_refs = [e.payload["finding"]["id"] for e in out]
        ctx.summary = f"{len(out)} finding(s)" + (f", {discarded} malformed and discarded" if discarded else "")
        return out

    async def _answer(self, ctx: TaskContext) -> list[Envelope]:
        (thread_id,) = ctx.input_refs
        project = _project(self.sessions, ctx.project_id)
        with self.sessions() as s:
            thread = s.get(Thread, thread_id)
            if thread is None:
                raise AgentError("tool_error", f"unknown thread {thread_id}", retryable=False)
            question, rounds, refs = thread.exchanges[-1]["question"], thread.rounds, list(thread.refs)
            latest = _latest_findings(s, project.data["snapshot_id"])
        findings = [r.data for r in latest.values() if r.status == "verified" or r.id in refs]
        try:
            answer = await self.auditor.answer(
                _audit_input(_snapshot(self.sessions, project.data["snapshot_id"])), question, findings
            )
        except AuditorError as exc:
            raise _auditor_error(exc) from exc
        ctx.result_refs = [thread_id]
        return [
            ctx.emit(
                "question.answered",
                {"thread_id": thread_id, "answer": answer, "refs": refs, "round": rounds},
                correlation=thread_id,
            )
        ]


@dataclass
class StrategistAgent:
    strategist: Strategist
    sessions: sessionmaker
    actor: str = "strategist"

    async def perform(self, ctx: TaskContext) -> list[Envelope]:
        project = _project(self.sessions, ctx.project_id)
        snapshot_id = project.data["snapshot_id"]
        with self.sessions() as s:
            verified = [r for r in _latest_findings(s, snapshot_id).values() if r.status == "verified"]
            threads = s.scalars(select(Thread).where(Thread.project_id == project.id).order_by(Thread.created_at)).all()
            thread_data = [
                {
                    "thread_id": t.id,
                    "kind": t.kind,
                    "ask": t.answerer,
                    "rounds": t.rounds,
                    "status": t.status,
                    "exchanges": [{"question": x["question"], "answer": x.get("answer")} for x in t.exchanges],
                }
                for t in threads
            ]
            snap = s.get(Snapshot, snapshot_id)
            metrics = dict(snap.metrics) if snap else {}
            lessons = [
                {
                    "heuristic": x.heuristic,
                    "page_type": x.page_type,
                    "outcome": x.outcome,
                    "summary": x.summary,
                    "mode": x.mode,
                }
                for x in s.scalars(select(Lesson).where(Lesson.site_id == project.site_id).order_by(Lesson.created_at))
            ]
        data = StrategyInput(
            goal_metric=project.goal_metric,
            constraints=list(project.data.get("constraints", [])),
            findings=[{"finding": r.data, "confidence": r.confidence} for r in verified],
            metrics=metrics,
            threads=thread_data,
            lessons=lessons,
        )
        result = await self.strategist.plan(data)
        if result.question is not None:
            q = result.question
            existing = next((t for t in thread_data if t["thread_id"] == q.thread_id), None)
            thread_id = existing["thread_id"] if existing else f"thr_{secrets.token_hex(6)}"
            round_ = existing["rounds"] + 1 if existing else 1
            ctx.result_refs, ctx.summary = [thread_id], "asked a question instead of planning"
            payload = {
                "thread_id": thread_id,
                "kind": q.kind,
                "ask": q.ask,
                "question": q.question[:2000],
                "refs": q.refs,
                "round": round_,
            }
            return [ctx.emit("question.asked", payload, correlation=thread_id)]
        out = []
        for h in result.hypotheses:
            hid = f"h_{secrets.token_hex(4)}"
            ice = {k: max(1, min(10, int(v))) for k, v in h["ice"].items()}
            out.append(
                ctx.emit(
                    "hypothesis.proposed",
                    {
                        "hypothesis_id": hid,
                        "finding_ids": h["finding_ids"],
                        "statement": h["statement"][:2000],
                        "predicted_effect": h["predicted_effect"],
                        "ice": ice,
                    },
                    correlation=hid,
                )
            )
        ctx.result_refs, ctx.summary = [e.payload["hypothesis_id"] for e in out], f"{len(out)} hypothesis(es)"
        return out


def validator_handler(sessions: sessionmaker) -> Handler:
    """The validator: code, not an LLM. The only producer of finding.verified."""

    async def handle(env: Envelope) -> Outcome:
        if env.type != "finding.proposed":
            return Outcome()
        finding = env.payload["finding"]

        def apply(s: Session) -> list[Envelope]:
            project = s.get(Project, env.project_id)
            snap = s.get(Snapshot, project.data["snapshot_id"]) if project else None
            if snap is None:
                return []
            page = PageSnapshot(
                snap.final_url,
                snap.html,
                [Screenshot(x["id"], x["viewport"], x["width"], x["height"]) for x in snap.screenshots],
                snap.metrics,
                session_step_counts(s, env.project_id),
            )
            # The hypothesis prior counts real experiments only: simulated lessons are never evidence.
            past = s.scalars(
                select(Lesson).where(Lesson.mode == "real", Lesson.heuristic == finding.get("heuristic", ""))
            ).all()
            prior = (
                HypothesisPrior(similar_tests=len(past), wins=sum(x.outcome == "winner" for x in past))
                if past
                else None
            )
            result = validate_finding({**finding, "page_url": snap.final_url}, page, prior=prior)
            attempt = min(
                2,
                (
                    s.scalar(
                        select(func.count())
                        .select_from(FindingRow)
                        .where(FindingRow.snapshot_id == snap.id, FindingRow.id == finding["id"])
                    )
                    or 0
                )
                + 1,
            )
            checks = [
                {"evidence_index": c.evidence_index, "ok": c.ok, "detail": c.detail[:2000]} for c in result.checks
            ]
            base = {
                "producer": "validator",
                "to": "orchestrator",
                "project_id": env.project_id,
                "task_id": env.task_id,
                "correlation_id": finding["id"],
            }
            if isinstance(result, Verified):
                confidence = result.confidence.model_dump(mode="json")
                s.add(
                    FindingRow(
                        snapshot_id=snap.id,
                        id=finding["id"],
                        attempt=attempt,
                        status="verified",
                        data=finding,
                        confidence=confidence,
                        checks=checks,
                        reasons=[],
                    )
                )
                return [
                    Envelope.model_validate(
                        {
                            **base,
                            "type": "finding.verified",
                            "payload": {"finding_id": finding["id"], "confidence": confidence, "checks": checks},
                        }
                    )
                ]
            reasons = [r[:2000] for r in result.reasons] or ["rejected"]
            status = "rejected" if attempt == 1 else "dropped"
            s.add(
                FindingRow(
                    snapshot_id=snap.id,
                    id=finding["id"],
                    attempt=attempt,
                    status=status,
                    data=finding,
                    checks=checks,
                    reasons=reasons,
                )
            )
            return [
                Envelope.model_validate(
                    {
                        **base,
                        "type": "finding.rejected",
                        "payload": {"finding_id": finding["id"], "reasons": reasons, "attempt": attempt},
                    }
                )
            ]

        return Outcome(apply=apply)

    return handle
