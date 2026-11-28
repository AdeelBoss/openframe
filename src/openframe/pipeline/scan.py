"""Scan: Scout -> Auditor -> validator, with one round of revision for rejected findings.

This is the Milestone 2 slice of the workflow, run directly. In Milestone 3 the Orchestrator runs the
same steps as tasks through the bus. Every step already emits catalog events (``Envelope``), so the
agent room can show exactly who said what.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import ValidationError

from openframe import llm
from openframe.agents.auditor import AuditInput, Auditor, AuditorError, Rejection
from openframe.browser.crawler import CrawlError, CrawlResult
from openframe.schemas.events import Envelope
from openframe.schemas.evidence import PageSnapshot, Rejected, Screenshot, Verified, validate_finding
from openframe.store import ScanStore

_ID = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


class Crawls(Protocol):
    async def crawl(self, url: str) -> CrawlResult: ...


class ScanFailed(Exception):
    def __init__(self, kind: str, detail: str, retryable: bool, messages: list[Envelope]) -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail
        self.retryable = retryable
        self.messages = messages


@dataclass
class ScanReport:
    snapshot_id: str
    project_id: str
    crawl: CrawlResult
    verified: list[Verified] = field(default_factory=list)
    #: Findings that failed validation twice, or that the Auditor withdrew: (finding, reasons).
    dropped: list[tuple[dict, list[str]]] = field(default_factory=list)
    #: How many findings were rejected once and then passed after revision.
    revised: int = 0
    messages: list[Envelope] = field(default_factory=list)


def _clip(text: str, limit: int = 2000) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _unique_ids(findings: list[dict]) -> list[dict]:
    seen: set[str] = set()
    out = []
    for i, f in enumerate(findings, start=1):
        fid = str(f.get("id", ""))
        if not _ID.fullmatch(fid) or fid in seen:
            fid = f"f_{i}"
            while fid in seen:
                fid += "x"
        seen.add(fid)
        out.append({**f, "id": fid})
    return out


async def run_scan(
    url: str, *, crawler: Crawls, auditor: Auditor, store: ScanStore, site_id: str | None = None
) -> ScanReport:
    snapshot_id = f"snap_{secrets.token_hex(8)}"
    project_id = f"scan_{snapshot_id}"
    messages: list[Envelope] = []
    # Model calls during this scan are metered under its project ID.
    token = llm.current.set(llm.CallContext(project_id, None, "auditor"))
    try:
        return await _run_scan(
            url, snapshot_id, project_id, messages, crawler=crawler, auditor=auditor, store=store, site_id=site_id
        )
    finally:
        llm.current.reset(token)


async def _run_scan(
    url: str,
    snapshot_id: str,
    project_id: str,
    messages: list[Envelope],
    *,
    crawler: Crawls,
    auditor: Auditor,
    store: ScanStore,
    site_id: str | None,
) -> ScanReport:

    def emit(
        type_: str, producer: str, payload: dict[str, Any], correlation_id: str, to: str | None = None
    ) -> Envelope:
        env = Envelope.model_validate(
            {
                "type": type_,
                "producer": producer,
                "to": to,
                "project_id": project_id,
                "correlation_id": correlation_id,
                "payload": payload,
            }
        )
        messages.append(env)
        return env

    def fail(producer: str, kind: str, detail: str, retryable: bool) -> ScanFailed:
        emit(
            "task.failed",
            producer,
            {"error_kind": kind, "retryable": retryable, "detail": _clip(detail)},
            project_id,
            to="orchestrator",
        )
        store.save_messages(messages)
        return ScanFailed(kind, detail, retryable, messages)

    # ---- Scout ----
    try:
        crawl = await crawler.crawl(url)
    except CrawlError as exc:
        kind = "timeout" if exc.kind == "timeout" else "tool_error"
        raise fail("scout", kind, f"{exc.kind}: {exc.detail}", retryable=exc.kind != "blocked") from exc
    store.save_snapshot(snapshot_id, crawl, site_id)
    emit(
        "site.crawled",
        "scout",
        {
            "snapshot_id": snapshot_id,
            "url": crawl.final_url,
            "screenshots": [
                {"id": s.id, "viewport": s.viewport, "width": s.width, "height": s.height} for s in crawl.screenshots
            ],
            "metrics": crawl.metrics,
            "blocked_requests": len(crawl.blocked),
        },
        snapshot_id,
        to="orchestrator",
    )
    report = ScanReport(snapshot_id=snapshot_id, project_id=project_id, crawl=crawl, messages=messages)

    page = PageSnapshot(
        url=crawl.final_url,
        html=crawl.html,
        screenshots=[Screenshot(s.id, s.viewport, s.width, s.height) for s in crawl.screenshots],
        metrics=crawl.metrics,
    )
    audit = AuditInput(
        url=crawl.final_url,
        metrics=crawl.metrics,
        elements=crawl.elements,
        text=crawl.text,
        screenshots={s.viewport: s.png for s in crawl.screenshots},
    )

    # ---- Auditor, first pass ----
    try:
        proposals = _unique_ids(await auditor.propose(audit))
    except AuditorError as exc:
        raise fail("auditor", exc.kind, exc.detail, exc.retryable) from exc

    def judge(finding: dict, attempt: int) -> Verified | Rejected:
        finding = {**finding, "page_url": crawl.final_url}  # the page is known; only evidence is the Auditor's
        try:
            emit("finding.proposed", "auditor", {"finding": finding}, finding["id"], to="orchestrator")
        except ValidationError as exc:
            result: Verified | Rejected = Rejected(
                reasons=[f"{'.'.join(str(p) for p in e['loc'][1:]) or 'finding'}: {e['msg']}" for e in exc.errors()],
                checks=[],
            )
        else:
            result = validate_finding(finding, page)
        checks = [{"evidence_index": c.evidence_index, "ok": c.ok, "detail": _clip(c.detail)} for c in result.checks]
        if isinstance(result, Verified):
            confidence = result.confidence.model_dump(mode="json")
            emit(
                "finding.verified",
                "validator",
                {"finding_id": finding["id"], "confidence": confidence, "checks": checks},
                finding["id"],
                to="strategist",
            )
            store.save_finding(
                snapshot_id,
                finding,
                attempt=attempt,
                status="verified",
                checks=checks,
                reasons=[],
                confidence=confidence,
            )
        else:
            reasons = [_clip(r) for r in result.reasons] or ["rejected"]
            emit(
                "finding.rejected",
                "validator",
                {"finding_id": finding["id"], "reasons": reasons, "attempt": attempt},
                finding["id"],
                to="auditor",
            )
            store.save_finding(
                snapshot_id,
                finding,
                attempt=attempt,
                status="rejected" if attempt == 1 else "dropped",
                checks=checks,
                reasons=reasons,
            )
        return result

    rejected: list[Rejection] = []
    for finding in proposals:
        result = judge(finding, attempt=1)
        if isinstance(result, Verified):
            report.verified.append(result)
        else:
            rejected.append(Rejection({**finding, "page_url": crawl.final_url}, result.reasons))

    # ---- One revision round for rejected findings ----
    if rejected:
        wanted = {r.finding["id"]: r for r in rejected}
        try:
            revisions = await auditor.revise(audit, rejected)
        except AuditorError as exc:
            revisions = []
            for r in rejected:
                report.dropped.append((r.finding, [*r.reasons, f"revision failed: {exc.kind}"]))
            wanted = {}
        returned: set[str] = set()
        for finding in revisions:
            fid = str(finding.get("id", ""))
            if fid not in wanted or fid in returned:
                continue  # a revision may only correct a rejected finding, not add new ones
            returned.add(fid)
            result = judge(finding, attempt=2)
            if isinstance(result, Verified):
                report.verified.append(result)
                report.revised += 1
            else:
                report.dropped.append((finding, result.reasons))
        for fid, r in wanted.items():
            if fid not in returned:
                report.dropped.append((r.finding, [*r.reasons, "the Auditor withdrew this finding"]))

    store.save_messages(messages)
    return report
