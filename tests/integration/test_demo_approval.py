"""Approving a demo-store analysis: AI visitors try the same tasks on the original page and on the
page with the change; if it helps them, it is applied to the demo store through its snippet (the
store's files never change), and the next analysis of the store is a fresh one that can be compared
with the last. Other sites are never changed."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openframe.agents.builder import BuilderAgent
from openframe.agents.experiments import LauncherAgent, LibrarianAgent
from openframe.agents.qa import QAAgent
from openframe.agents.team import AuditorAgent, ScoutAgent, StrategistAgent
from openframe.agents.visitor import Decision, VisitorAgent, compare_arms
from openframe.api.app import create_app
from openframe.db import ExperimentRow, Lesson, VisitSessionRow
from openframe.settings import Settings
from openframe.store import ScanStore, Store

from .fakes import (
    CleanPreviewer,
    FakeAuditor,
    FakeCrawler,
    FakeStrategist,
    FakeVisitorModel,
    FakeVisits,
    PriceSeekingVisitor,
    ScriptedBuilder,
)

CODE = {"X-Access-Code": "judges-123"}
DONE = ("REPORT_READY", "FAILED", "NOTHING_TO_TEST", "LEARNING_SAVED")


class AlwaysFinds(FakeVisitorModel):
    """Finds what it looks for at once, on any version: the change makes no difference."""

    async def decide(self, persona, state, history, step):  # type: ignore[no-untyped-def]
        return Decision("done", "Found it", success=True)


@pytest.fixture
def client(store: Store, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("OPENFRAME_ACCESS_CODES", "judges-123")
    monkeypatch.setenv("OPENFRAME_ANALYSIS_VISITORS", "0")
    monkeypatch.setenv("OPENFRAME_CRAWL_ALLOW_HOSTS", "demo:80")
    return TestClient(create_app(Settings(admin_token="t"), store))


def team(store: Store, scans: ScanStore, model: FakeVisitorModel, visits: FakeVisits) -> list:
    return [
        ScoutAgent(FakeCrawler(), scans),
        VisitorAgent(model, visits, scans.sessions, Path(scans.data_dir)),
        AuditorAgent(FakeAuditor(revised=[]), scans.sessions),
        StrategistAgent(FakeStrategist(), scans.sessions),
        BuilderAgent(ScriptedBuilder(), scans.sessions),
        QAAgent(CleanPreviewer(), scans.sessions, scans.data_dir),
        LauncherAgent(store),
        LibrarianAgent(store),
    ]


def analyze(client: TestClient, url: str = "http://demo/", **extra: object) -> str:
    res = client.post("/v1/analyses", json={"url": url, **extra}, headers=CODE)
    assert res.status_code == 202, res.text
    return res.json()["id"]


def feed(view: dict) -> list[str]:
    return [line["text"] for line in view["feed"]]


def applied(client: TestClient) -> list[dict]:
    """What the demo store's snippet receives: the store's applied changes."""
    return client.get("/v1/config", params={"site": "demo"}).json()["applied"]


def test_a_change_that_helps_ai_visitors_is_applied_through_the_snippet(
    client: TestClient, harness_factory, store: Store, scans: ScanStore
) -> None:
    visits = FakeVisits()
    h = harness_factory(team(store, scans, PriceSeekingVisitor(), visits))
    first = analyze(client)
    h.pump(h.state_is(*DONE, project_id=first))
    view = client.get(f"/v1/analyses/{first}", headers=CODE).json()
    assert view["state"] == "REPORT_READY" and view["test"] is None
    assert view["approval"]["allowed"] is True and view["previous_score"] is None
    assert applied(client) == []

    assert client.post(f"/v1/analyses/{first}/approve").status_code == 401
    assert client.post(f"/v1/analyses/{first}/approve", headers=CODE).status_code == 202
    h.pump(h.state_is("LEARNING_SAVED", "FAILED", project_id=first), timeout=30)

    view = client.get(f"/v1/analyses/{first}", headers=CODE).json()
    test = view["test"]
    assert view["state"] == "LEARNING_SAVED" and view["done"] and test["done"], feed(view)[-6:]
    # The same three visitors and tasks on each version; only the variant's visits got the change.
    assert visits.ops.count(None) == 3 and len([o for o in visits.ops if o]) == 3
    assert test["comparison"]["control"]["succeeded"] == 0 and test["comparison"]["variant"]["succeeded"] == 3
    assert test["comparison"]["outcome"] == "better"
    assert test["comparison"]["reason"] == "3 of 3 reached their goal with the change, 0 of 3 without it."
    assert len(test["journeys"]["control"]) == 3 and len(test["journeys"]["variant"]) == 3
    assert {j["task"] for j in test["journeys"]["control"]} == {j["task"] for j in test["journeys"]["variant"]}
    assert view["visitors"] == []  # the comparison's visitors are not the analysis's walkthrough
    assert [s["status"] for s in test["steps"]] == ["done", "done", "done"]
    assert test["shipped"]["path"] == "/" and test["shipped"]["change_id"].startswith("chg_")
    assert "AI visitors, small sample" in test["lesson"]
    lines = feed(view)
    assert any("on the page with the change reached the goal" in x for x in lines)
    assert any(x.startswith("The change helped: 3 of 3") for x in lines)
    assert any("Applied the change to the demo store's page /, through its snippet" in x for x in lines)

    # The change now reaches every visitor of the demo store's home page through the snippet config.
    (change,) = applied(client)
    assert change["pages"] == ["/"] and change["ops"][0]["selector"] == "#headline"
    assert change["id"] == test["shipped"]["change_id"]
    with store.sessions() as s:
        assert s.query(ExperimentRow).count() == 0  # nothing was published as an experiment
        assert s.query(Lesson).one().mode == "simulation"  # AI visitors are never evidence about people
        assert s.query(VisitSessionRow).filter(VisitSessionRow.arm.is_not(None)).count() == 6
    assert client.post(f"/v1/analyses/{first}/approve", headers=CODE).status_code == 409  # only once

    # The store changed, so the same request now starts a new analysis that compares with the last one.
    second = analyze(client)
    assert second != first
    h.pump(h.state_is(*DONE, project_id=second))
    later = client.get(f"/v1/analyses/{second}", headers=CODE).json()
    assert later["previous_score"]["id"] == first and later["previous_score"]["change_applied"] is True
    demo = client.get("/v1/demo", headers=CODE).json()
    assert demo["enabled"] is True and demo["changed_pages"] == ["/"] and len(demo["changes"]) == 1

    # Reset takes the change out of the snippet config, and again counts as a change to the store.
    assert client.post("/v1/demo/reset", headers=CODE).json() == {"ok": True, "removed": 1}
    assert applied(client) == []
    assert client.get("/v1/demo", headers=CODE).json()["changed_pages"] == []
    assert analyze(client) != second


def test_a_change_that_does_not_help_is_not_applied(
    client: TestClient, harness_factory, store: Store, scans: ScanStore
) -> None:
    h = harness_factory(team(store, scans, AlwaysFinds(), FakeVisits()))
    pid = analyze(client)
    h.pump(h.state_is(*DONE, project_id=pid))
    assert client.post(f"/v1/analyses/{pid}/approve", headers=CODE).status_code == 202
    h.pump(h.state_is("LEARNING_SAVED", "FAILED", project_id=pid), timeout=30)
    view = client.get(f"/v1/analyses/{pid}", headers=CODE).json()
    test = view["test"]
    assert view["state"] == "LEARNING_SAVED" and test["comparison"]["outcome"] == "not_better"
    assert test["shipped"] is None and applied(client) == []
    assert [s["status"] for s in test["steps"]] == ["done", "skipped", "done"]
    assert any(x.startswith("Nothing applied: The change did not help") for x in feed(view))


def test_a_failed_comparison_changes_nothing_and_can_be_approved_again(
    client: TestClient, harness_factory, store: Store, scans: ScanStore
) -> None:
    from openframe.agents.runtime import AgentError

    model = FakeVisitorModel(fail_decide=AgentError("api_error", "gateway down", retryable=True))
    h = harness_factory(team(store, scans, model, FakeVisits()))
    pid = analyze(client)
    h.pump(h.state_is(*DONE, project_id=pid))
    assert client.post(f"/v1/analyses/{pid}/approve", headers=CODE).status_code == 202

    def stopped() -> bool:
        return any("comparison stopped" in x for x in feed(client.get(f"/v1/analyses/{pid}", headers=CODE).json()))

    h.pump(stopped)
    view = client.get(f"/v1/analyses/{pid}", headers=CODE).json()
    assert view["state"] == "REPORT_READY" and view["approval"]["allowed"] is True
    assert applied(client) == []


def test_other_sites_are_analyzed_but_never_approved(
    client: TestClient, harness_factory, store: Store, scans: ScanStore
) -> None:
    h = harness_factory(team(store, scans, PriceSeekingVisitor(), FakeVisits()))
    pid = analyze(client, "https://example.com/")
    h.pump(h.state_is(*DONE, project_id=pid))
    view = client.get(f"/v1/analyses/{pid}", headers=CODE).json()
    assert view["state"] == "REPORT_READY"
    assert view["approval"]["allowed"] is False and "isn't yours" in view["approval"]["reason"]
    res = client.post(f"/v1/analyses/{pid}/approve", headers=CODE)
    assert res.status_code == 409 and "try it on the demo store" in res.json()["detail"]
    assert applied(client) == []


def test_nothing_can_be_approved_without_the_demo_store(
    client: TestClient, harness_factory, store: Store, scans: ScanStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENFRAME_DEMO_SITE_ID", "not-installed")
    h = harness_factory(team(store, scans, PriceSeekingVisitor(), FakeVisits()))
    pid = analyze(client)
    h.pump(h.state_is(*DONE, project_id=pid))
    view = client.get(f"/v1/analyses/{pid}", headers=CODE).json()
    assert view["approval"]["allowed"] is False and "not set up" in view["approval"]["reason"]
    assert client.post("/v1/demo/reset", headers=CODE).status_code == 409


def test_an_applied_change_is_validated_like_any_variant(store: Store) -> None:
    from openframe.store import StoreError

    store.save_site(site_id="demo", name="Demo", origins=["https://shop.example.com"])
    with pytest.raises(Exception):  # an unsafe op never reaches the snippet  # noqa: B017
        store.apply_change(
            site_id="demo",
            pages=["/"],
            ops=[{"op": "setAttr", "selector": "a", "name": "onclick", "value": "x()"}],
            variant_id="v",
            project_id="p",
        )
    with pytest.raises(StoreError):
        store.apply_change(
            site_id="nope",
            pages=["/"],
            ops=[{"op": "setText", "selector": "h1", "text": "Hi"}],
            variant_id="v",
            project_id="p",
        )
    assert store.applied_config("demo") == []


def _arm(ok: int, steps: float | None) -> dict:
    return {"visitors": 3, "succeeded": ok, "avg_steps": steps, "struggles": 0, "session_ids": []}


@pytest.mark.parametrize(
    ("control", "variant", "outcome", "reason"),
    [
        ((1, None), (3, 4.0), "better", "3 of 3 reached their goal with the change, 1 of 3 without it."),
        (
            (2, 6.0),
            (2, 4.5),
            "better",
            "As many reached their goal (2 of 3), in 1.5 fewer steps on average (4.5 against 6).",
        ),
        (
            (2, 5.0),
            (2, 4.5),
            "not_better",
            "As many reached their goal (2 of 3), and not faster (4.5 against 5 steps).",
        ),
        ((0, None), (0, None), "not_better", "No AI visitor reached their goal on either version (3 each)."),
        (
            (3, 3.0),
            (2, 2.0),
            "not_better",
            "Fewer reached their goal: 2 of 3 reached their goal with the change, 3 of 3 without it.",
        ),
    ],
)
def test_the_comparison_rule(control: tuple, variant: tuple, outcome: str, reason: str) -> None:
    assert compare_arms(_arm(*control), _arm(*variant)) == (outcome, reason)


def test_any_fix_that_passed_qa_can_be_the_one_approved(
    client: TestClient, harness_factory, store: Store, scans: ScanStore
) -> None:
    visits = FakeVisits()
    h = harness_factory(team(store, scans, PriceSeekingVisitor(), visits))
    pid = analyze(client)
    h.pump(h.state_is(*DONE, project_id=pid))
    view = client.get(f"/v1/analyses/{pid}", headers=CODE).json()
    first_fix = view["variants"][0]["id"]
    second = view["hypotheses"][1]["id"]
    assert client.post(f"/v1/analyses/{pid}/fixes", json={"hypothesis_id": second}, headers=CODE).status_code == 202
    h.pump(
        lambda: (
            len(client.get(f"/v1/analyses/{pid}", headers=CODE).json()["variants"]) == 2
            and h.state_is("REPORT_READY", project_id=pid)()
        )
    )
    view = client.get(f"/v1/analyses/{pid}", headers=CODE).json()
    assert set(view["approval"]["variant_ids"]) == {v["id"] for v in view["variants"]}
    assert view["approval"]["variant_ids"][0] == view["variants"][1]["id"]  # the current fix first

    # Approve the first fix, not the current one: that is the one the AI visitors check.
    res = client.post(f"/v1/analyses/{pid}/approve", json={"variant_id": first_fix}, headers=CODE)
    assert res.status_code == 202
    h.pump(h.state_is("LEARNING_SAVED", "FAILED", project_id=pid), timeout=30)
    view = client.get(f"/v1/analyses/{pid}", headers=CODE).json()
    assert view["test"]["shipped"]["variant_id"] == first_fix
    assert {x["id"]: x["status"] for x in view["hypotheses"]}[view["variants"][0]["hypothesis_id"]] == "chosen"
    assert client.post(f"/v1/analyses/{pid}/approve", json={"variant_id": "var_nope"}, headers=CODE).status_code == 409
