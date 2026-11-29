"""Simulated visitors in an analysis: sessions are recorded, the Auditor can cite them, the validator
checks the citations, the public view shows the journeys, and a visitor failure never sinks the analysis."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openframe.agents.builder import BuilderAgent
from openframe.agents.qa import QAAgent
from openframe.agents.runtime import AgentError
from openframe.agents.team import AuditorAgent, ScoutAgent, StrategistAgent
from openframe.agents.visitor import VisitorAgent
from openframe.api.app import create_app
from openframe.db import VisitSessionRow
from openframe.settings import Settings
from openframe.store import ScanStore, Store

from .fakes import (
    CleanPreviewer,
    FakeCrawler,
    FakeStrategist,
    FakeVisitorModel,
    FakeVisits,
    ScriptedBuilder,
    SessionCitingAuditor,
)

CODE = {"X-Access-Code": "judges-123"}


@pytest.fixture
def client(store: Store, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("OPENFRAME_ACCESS_CODES", "judges-123")
    return TestClient(create_app(Settings(admin_token="t"), store))


def team(scans: ScanStore, model: FakeVisitorModel, browser: FakeVisits, auditor: SessionCitingAuditor) -> list:
    return [
        ScoutAgent(FakeCrawler(), scans),
        VisitorAgent(model, browser, scans.sessions, Path(scans.data_dir)),
        AuditorAgent(auditor, scans.sessions),
        StrategistAgent(FakeStrategist(), scans.sessions),
        BuilderAgent(ScriptedBuilder(), scans.sessions),
        QAAgent(CleanPreviewer(), scans.sessions, scans.data_dir),
    ]


def start(client: TestClient, goal: str = "") -> str:
    res = client.post("/v1/analyses", json={"url": "https://example.com/", "goal": goal}, headers=CODE)
    assert res.status_code == 202, res.text
    return res.json()["id"]


def test_visitor_sessions_become_checked_evidence_and_show_in_the_view(
    client: TestClient, harness_factory, store: Store, scans: ScanStore
) -> None:
    pid = start(client, goal="Find the price of the large bag")
    model, browser, auditor = FakeVisitorModel(), FakeVisits(), SessionCitingAuditor()
    h = harness_factory(team(scans, model, browser, auditor))
    h.pump(h.state_is("REPORT_READY", "FAILED", "NOTHING_TO_TEST", project_id=pid))

    # Three visitors, each in its own browser session, all closed; the owner's goal reached the model.
    assert model.goals == ["Find the price of the large bag"]
    assert len(browser.visits) == 3 and all(v.closed for v in browser.visits)
    with store.sessions() as s:
        rows = s.query(VisitSessionRow).filter_by(project_id=pid).all()
        assert len(rows) == 3 and {r.outcome for r in rows} == {"succeeded"}
        assert all(r.struggles == ["Step 1: The price is not shown anywhere"] for r in rows)
        assert all(Path(r.steps[0]["screenshot"]).exists() for r in rows)
        first = rows[0].id

    # The Auditor saw the journeys; a real citation is verified, a made-up session is rejected.
    assert len(auditor.seen_sessions) == 3 and auditor.seen_sessions[0]["steps"][0]["struggle"]
    view = client.get(f"/v1/analyses/{pid}", headers=CODE).json()
    assert view["state"] == "REPORT_READY"
    status = {f["id"]: f for f in view["findings"]}
    assert status["f_s"]["status"] == "verified"
    assert status["f_x"]["status"] != "verified"
    assert any("ses_madeup" in r for r in status["f_x"]["reasons"])

    # The public view shows the journeys and serves each step's screenshot behind the access code.
    agents = {a["key"]: a["status"] for a in view["agents"]}
    assert agents["visitor"] == "done"
    assert len(view["visitors"]) == 3
    journey = next(v for v in view["visitors"] if v["id"] == first)
    assert journey["steps"][0]["action"] == "click" and journey["steps"][0]["target"] == "Shop"
    assert journey["steps"][0]["result"] == "did click" and journey["steps"][0]["screenshot"] is True
    assert 'screenshot": "' not in str(view)  # file paths stay private
    assert client.get(f"/v1/analyses/{pid}/visits/{first}/1").status_code == 401
    img = client.get(f"/v1/analyses/{pid}/visits/{first}/1", headers=CODE)
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    assert client.get(f"/v1/analyses/{pid}/visits/{first}/9", headers=CODE).status_code == 404
    assert client.get(f"/v1/analyses/other/visits/{first}/1", headers=CODE).status_code == 404


def test_default_personas_are_used_when_persona_planning_fails(
    client: TestClient, harness_factory, store: Store, scans: ScanStore
) -> None:
    pid = start(client, goal="Find the opening hours")
    model = FakeVisitorModel(broken_personas=True)
    h = harness_factory(team(scans, model, FakeVisits(fail_open=frozenset({"desktop"})), SessionCitingAuditor()))
    h.pump(h.state_is("REPORT_READY", "FAILED", "NOTHING_TO_TEST", project_id=pid))
    with store.sessions() as s:
        rows = s.query(VisitSessionRow).filter_by(project_id=pid).all()
    assert len(rows) == 3
    assert rows and any(r.task == "Find the opening hours" for r in rows)  # the goal replaces the first task
    # The desktop persona's page would not open: recorded as blocked, the others still ran.
    assert sorted(r.outcome for r in rows) == ["blocked", "succeeded", "succeeded"]


def test_a_failing_visitor_never_sinks_the_analysis(
    client: TestClient, harness_factory, store: Store, scans: ScanStore
) -> None:
    pid = start(client)
    model = FakeVisitorModel(fail_decide=AgentError("api_error", "gateway down", retryable=True))
    auditor = SessionCitingAuditor()
    h = harness_factory(team(scans, model, FakeVisits(), auditor))
    h.pump(h.state_is("REPORT_READY", "FAILED", "NOTHING_TO_TEST", project_id=pid))
    view = client.get(f"/v1/analyses/{pid}", headers=CODE).json()
    assert view["state"] == "REPORT_READY"
    assert any("auditing without them" in line["text"] for line in view["feed"])
    assert auditor.seen_sessions == []  # audited without visitor evidence
    assert {f["id"]: f["status"] for f in view["findings"]}["f_s"] != "verified"  # cites a session that isn't there


def test_no_visitors_when_none_are_requested(
    client: TestClient, harness_factory, scans: ScanStore, monkeypatch
) -> None:
    monkeypatch.setenv("OPENFRAME_ANALYSIS_VISITORS", "0")
    pid = start(client)
    browser = FakeVisits()
    h = harness_factory(team(scans, FakeVisitorModel(), browser, SessionCitingAuditor()))
    h.pump(h.state_is("REPORT_READY", "FAILED", "NOTHING_TO_TEST", project_id=pid))
    view = client.get(f"/v1/analyses/{pid}", headers=CODE).json()
    assert browser.visits == [] and view["visitors"] == []
    assert {a["key"]: a["status"] for a in view["agents"]}["visitor"] == "skipped"
