"""Milestone 6 acceptance gate: the competition demo.

- Simulation generates traffic, and simulated outcomes are clearly labeled.
- The Analyst shows Bayesian results with uncertainty.
- Traffic allocation changes according to the rules (burn-in, floor, cap), creating new epochs.
- The experiment concludes; the Librarian saves a lesson; the next round retrieves it.
- Simulated results never mix with real ones and never count as evidence.
(The statistics themselves are validated in tests/unit/test_stats.py.)
"""

from __future__ import annotations

import itertools

import pytest
from sqlalchemy import select

from openframe.agents.builder import BuilderAgent
from openframe.agents.experiments import AnalystAgent, LauncherAgent, LibrarianAgent, Simulator
from openframe.agents.qa import QAAgent
from openframe.agents.team import AuditorAgent, ScoutAgent, StrategistAgent
from openframe.db import FindingRow, Lesson, MessageRow
from openframe.store import CollectedEvent, ScanStore, Store, StoreError, insert_simulated_events

from .fakes import CleanPreviewer, FakeAuditor, FakeCrawler, FakeStrategist, ScriptedBuilder

SIMULATION = {"baseline_rate": 0.10, "lifts": [0.5], "visitors_per_tick": 300, "drift": 0.5}


def demo_team(store: Store, scans: ScanStore, strategist: FakeStrategist | None = None) -> list:
    return [
        ScoutAgent(FakeCrawler(), scans),
        AuditorAgent(FakeAuditor(revised=[]), scans.sessions),
        StrategistAgent(strategist or FakeStrategist(), scans.sessions),
        BuilderAgent(ScriptedBuilder(), scans.sessions),
        QAAgent(CleanPreviewer(), scans.sessions, scans.data_dir),
        LauncherAgent(store),
        AnalystAgent(store, Simulator(store, seed=7), simulation_interval=0),
        LibrarianAgent(store),
    ]


def run_demo(h, project_id: str = "prj_test") -> None:
    h.start(project_id=project_id, mode="simulation", simulation=SIMULATION)
    h.pump(h.state_is("AWAITING_APPROVAL", project_id=project_id))
    variants = [v for v, i in h.project(project_id).data["variants"].items() if i["status"] == "passed"]
    h.send(project_id, "approval.granted", {"variant_ids": variants, "decided_by": "judge"})
    h.pump(h.state_is("LEARNING_SAVED", "FAILED", project_id=project_id), timeout=120)


def results_updates(h, project_id: str = "prj_test") -> list[dict]:
    with h.sessions() as s:
        rows = s.scalars(
            select(MessageRow)
            .where(MessageRow.project_id == project_id, MessageRow.type == "results.update")
            .order_by(MessageRow.created_at)
        )
        return [m.payload for m in rows]


def test_simulated_experiment_runs_adapts_concludes_and_teaches(
    harness_factory, store: Store, scans: ScanStore
) -> None:
    h = harness_factory(demo_team(store, scans))
    run_demo(h)
    p = h.project()
    assert p.state == "LEARNING_SAVED", p.failure_reason

    # Simulated, and labeled so everywhere.
    (exp,) = store.experiments("demo")
    assert exp.mode == "simulation"
    assert store.snippet_config("demo") == []  # never served to real visitors
    updates = results_updates(h)
    assert updates and all(u["mode"] == "simulation" for u in updates)

    # Bayesian results with uncertainty, never a bare "winner".
    final = updates[-1]
    variant = next(v for v in final["lift"])
    lift = final["lift"][variant]
    assert lift["low"] < lift["median"] < lift["high"]
    assert 0 <= final["p_beat_control"][variant] <= 1
    assert "interval" in final["decision"]

    # Adaptive allocation: new epochs, every arm kept at the 20% floor or above, shifts capped at 10 points.
    allocations = [u["allocation"] for u in updates]
    assert len({tuple(sorted(a.items())) for a in allocations}) > 1, "allocation never changed"
    assert all(min(a.values()) >= 19.9 for a in allocations)
    for before, after in itertools.pairwise(allocations):
        assert all(abs(after[k] - before[k]) <= 10.05 for k in after)
    assert exp.epoch > 1

    # Concluded with a named outcome; the lesson is labeled as simulated.
    assert p.data["outcome"] in ("winner", "no_difference", "max_duration")
    with h.sessions() as s:
        (lesson,) = s.scalars(select(Lesson)).all()
    assert lesson.mode == "simulation" and "Simulated traffic" in lesson.summary
    assert lesson.heuristic == "single_primary_action"


def test_the_next_round_retrieves_the_lesson_but_never_counts_simulation_as_evidence(
    harness_factory, store: Store, scans: ScanStore
) -> None:
    strategist = FakeStrategist()
    h = harness_factory(demo_team(store, scans, strategist))
    run_demo(h, "prj_round1")
    run_demo(h, "prj_round2")

    round2 = strategist.inputs[-1]
    assert [x["mode"] for x in round2.lessons] == ["simulation"]
    assert "Simulated traffic" in round2.lessons[0]["summary"]
    with h.sessions() as s:
        snapshot = h.project("prj_round2").data["snapshot_id"]
        verified = s.scalars(
            select(FindingRow).where(FindingRow.snapshot_id == snapshot, FindingRow.status == "verified")
        ).all()
    assert verified and all(f.confidence["hypothesis"] == {"status": "untested"} for f in verified)


def test_a_real_lesson_does_become_a_prior(harness_factory, store: Store, scans: ScanStore) -> None:
    with store.sessions.begin() as s:
        s.add(
            Lesson(
                id="les_real",
                site_id="demo",
                experiment_id="exp_old",
                mode="real",
                heuristic="single_primary_action",
                page_type="home",
                outcome="winner",
                lift=0.08,
                p_beat_control=0.97,
                summary="A real test.",
            )
        )
    h = harness_factory(demo_team(store, scans))
    h.start()
    h.pump(h.state_is("STRATEGY", "BUILDING", "QA", "AWAITING_APPROVAL"))
    with h.sessions() as s:
        f = s.scalars(select(FindingRow).where(FindingRow.status == "verified")).first()
    assert f is not None and f.confidence["hypothesis"] == {"status": "prior", "similar_tests": 1, "wins": 1}


def test_simulated_traffic_cannot_enter_a_real_experiment(harness_factory, store: Store, scans: ScanStore) -> None:
    from openframe.demo import DEMO_EXPERIMENT

    store.save_experiment("demo", DEMO_EXPERIMENT)  # a real experiment
    with pytest.raises(StoreError, match="only accepted for simulation"):
        insert_simulated_events(
            store,
            "demo",
            DEMO_EXPERIMENT["id"],
            [
                (
                    "sim-1",
                    CollectedEvent(
                        type="exposure", exp=DEMO_EXPERIMENT["id"], variant="control", cv=1, ep=1, p=0.5, ts=1
                    ),
                )
            ],
        )
