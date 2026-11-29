"""The scan pipeline with a scripted Auditor: verification, one revision round, dropping, and the
catalog events it emits. The crawl result is fixed, so no browser is needed."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from openframe.agents.auditor import AuditInput, AuditorError, Rejection
from openframe.browser.crawler import CrawlError, CrawlResult, ScreenshotData
from openframe.pipeline.scan import ScanFailed, run_scan
from openframe.store import ScanStore, Store

PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000")  # header only; enough for storage

HTML = """<html><body><section class="hero"><h1 id="headline">Coffee</h1>
<a class="btn" id="a">Shop</a><a class="btn" id="b">Subscribe</a><a class="btn" id="c">Cafés</a></section></body></html>"""

CRAWL = CrawlResult(
    url="https://shop.example.com/",
    final_url="https://shop.example.com/",
    status=200,
    html=HTML,
    text="Coffee Shop Subscribe Cafés",
    metrics={"cta_size_ratio": 1.08, "above_fold_cta_count": 3},
    elements={"desktop": [], "mobile": []},
    screenshots=[
        ScreenshotData("desktop", "desktop", 1440, 900, PNG),
        ScreenshotData("mobile", "mobile", 390, 844, PNG),
    ],
    blocked=[],
    request_count=4,
    duration_ms=900,
)


def finding(fid: str, **overrides: object) -> dict:
    base = {
        "id": fid,
        "category": "conversion",
        "priority": "high",
        "page_url": "https://wrong.example/",  # the pipeline sets the real page URL
        "observation": "Hero contains 3 buttons with similar visual weight",
        "evidence": [
            {"type": "dom", "selector": "section.hero a.btn", "expected_count": 3},
            {"type": "metric", "name": "cta_size_ratio", "value": 1.08},
        ],
        "inference": "Visitors face competing choices before the value is clear",
        "heuristic": "single_primary_action",
        "proposed_change": "Keep one primary button and style the others as links",
        "predicted_effect": {"metric": "primary_cta_ctr", "direction": "up"},
    }
    return {**base, **overrides}


HALLUCINATED = [{"type": "dom", "selector": "#hero-video", "expected_count": 1}]


class FakeCrawler:
    def __init__(self, error: CrawlError | None = None) -> None:
        self.error = error

    async def crawl(self, url: str) -> CrawlResult:
        if self.error:
            raise self.error
        return CRAWL


class ScriptedAuditor:
    def __init__(self, first: list[dict], revised: list[dict] | None = None, fail: AuditorError | None = None) -> None:
        self.first = first
        self.revised = revised or []
        self.fail = fail
        self.revise_calls: list[list[Rejection]] = []
        self.inputs: list[AuditInput] = []

    async def propose(self, audit: AuditInput) -> list[dict]:
        self.inputs.append(audit)
        if self.fail:
            raise self.fail
        return self.first

    async def revise(self, audit: AuditInput, rejections: list[Rejection]) -> list[dict]:
        self.revise_calls.append(rejections)
        return self.revised


@pytest.fixture
def scans(store: Store, tmp_path: Path) -> ScanStore:
    return ScanStore(store.sessions, tmp_path)


def scan(scans: ScanStore, auditor: ScriptedAuditor, crawler: FakeCrawler | None = None):
    return asyncio.run(
        run_scan("https://shop.example.com/", crawler=crawler or FakeCrawler(), auditor=auditor, store=scans)
    )


def test_verified_findings_pass_and_get_rule_based_confidence(scans: ScanStore) -> None:
    report = scan(scans, ScriptedAuditor([finding("f_1")]))
    (v,) = report.verified
    assert v.finding.page_url == "https://shop.example.com/"
    assert v.confidence.observation == "verified" and v.confidence.interpretation == "medium"
    assert [r.status for r in scans.findings(report.snapshot_id)] == ["verified"]


def test_auditor_sees_screenshots_metrics_and_page_text(scans: ScanStore) -> None:
    auditor = ScriptedAuditor([])
    scan(scans, auditor)
    (audit,) = auditor.inputs
    assert set(audit.screenshots) == {"desktop", "mobile"}
    assert audit.metrics["cta_size_ratio"] == 1.08


def test_rejected_finding_is_sent_back_once_and_can_pass_after_revision(scans: ScanStore) -> None:
    auditor = ScriptedAuditor([finding("f_1"), finding("f_2", evidence=HALLUCINATED)], revised=[finding("f_2")])
    report = scan(scans, auditor)
    assert len(auditor.revise_calls) == 1
    (rejection,) = auditor.revise_calls[0]
    assert rejection.finding["id"] == "f_2"
    assert any("matches 0 element(s)" in r for r in rejection.reasons)
    assert [v.finding.id for v in report.verified] == ["f_1", "f_2"]
    assert report.revised == 1 and report.dropped == []
    statuses = [(r.id, r.attempt, r.status) for r in scans.findings(report.snapshot_id)]
    assert statuses == [("f_1", 1, "verified"), ("f_2", 1, "rejected"), ("f_2", 2, "verified")]


def test_a_finding_that_fails_twice_is_dropped(scans: ScanStore) -> None:
    report = scan(
        scans, ScriptedAuditor([finding("f_1", evidence=HALLUCINATED)], revised=[finding("f_1", evidence=HALLUCINATED)])
    )
    assert report.verified == []
    (dropped,) = report.dropped
    assert dropped[0]["id"] == "f_1"
    assert [r.status for r in scans.findings(report.snapshot_id)] == ["rejected", "dropped"]


def test_a_revision_cannot_sneak_in_new_findings(scans: ScanStore) -> None:
    auditor = ScriptedAuditor([finding("f_1", evidence=HALLUCINATED)], revised=[finding("f_9")])
    report = scan(scans, auditor)
    assert report.verified == []
    assert "the Auditor withdrew this finding" in report.dropped[0][1]


def test_malformed_findings_are_rejected_at_the_bus_not_crashing_the_scan(scans: ScanStore) -> None:
    bad = finding("f_1", evidence=[{"type": "screenshot", "screenshot_id": "desktop", "bbox": [1, 2, 3]}])
    report = scan(scans, ScriptedAuditor([bad, finding("f_2")]))
    assert [v.finding.id for v in report.verified] == ["f_2"]
    assert len(report.dropped) == 1


def test_duplicate_or_invalid_ids_are_renumbered(scans: ScanStore) -> None:
    report = scan(scans, ScriptedAuditor([finding("f_1"), finding("f_1"), finding("bad id!")]))
    assert [v.finding.id for v in report.verified] == ["f_1", "f_2", "f_3"]


def test_every_step_emits_a_catalog_event_from_the_right_agent(scans: ScanStore) -> None:
    report = scan(scans, ScriptedAuditor([finding("f_1"), finding("f_2", evidence=HALLUCINATED)], revised=[]))
    trail = [(m.producer, m.type, m.to) for m in report.messages]
    assert trail == [
        ("scout", "site.crawled", "orchestrator"),
        ("auditor", "finding.proposed", "orchestrator"),
        ("validator", "finding.verified", "strategist"),
        ("auditor", "finding.proposed", "orchestrator"),
        ("validator", "finding.rejected", "auditor"),
    ]
    stored = [m.type for m in scans.messages(report.project_id)]
    assert stored == [m.type for m in report.messages]


def test_crawl_failures_and_auditor_failures_become_task_failed(scans: ScanStore) -> None:
    with pytest.raises(ScanFailed) as blocked:
        scan(scans, ScriptedAuditor([]), FakeCrawler(CrawlError("blocked", "169.254.169.254 is a non-public address")))
    assert (blocked.value.kind, blocked.value.retryable) == ("tool_error", False)
    assert blocked.value.messages[-1].type == "task.failed"

    with pytest.raises(ScanFailed) as refused:
        scan(scans, ScriptedAuditor([], fail=AuditorError("refused", "policy", retryable=False)))
    assert refused.value.kind == "refused"
    assert [m.type for m in refused.value.messages] == ["site.crawled", "task.failed"]
