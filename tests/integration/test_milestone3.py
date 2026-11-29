"""Milestone 3 acceptance gate: Agent Collaboration.

- Only catalog events travel on the bus; history is saved through the outbox.
- Correlation IDs link discussions; questions and challenges stay within limits.
- The state machine survives agent failure, timeout, invalid output, duplicate delivery, a worker
  restart and Redis data loss.
- The agent room shows the real events.

Runs against Postgres and Redis (docker compose up -d postgres redis), with the real bus, Orchestrator,
validator and agent runtime. Agents that need a model use scripted stand-ins.
"""

from __future__ import annotations

import contextlib
from datetime import timedelta

import pytest
import redis as redis_sync
import redis.asyncio as aioredis
from fastapi.testclient import TestClient
from redis.exceptions import ResponseError
from sqlalchemy import func, select

from openframe.agents.runtime import AgentError
from openframe.agents.team import AuditorAgent, ScoutAgent, StrategistAgent
from openframe.api.app import create_app
from openframe.bus import Inbox, Outcome, Relay, publish, stream_for
from openframe.db import DeadLetter, MessageRow, Outbox, Processed, Task, Thread
from openframe.schemas.events import Envelope
from openframe.settings import Settings
from openframe.store import ScanStore, Store

from .conftest import Harness, run
from .fakes import FakeAuditor, FakeCrawler, FakeStrategist, ScriptedAgent, ask, downstream, finding

GOOD_REVISION = [finding("f_2")]  # f_2 is rejected first, then corrected


def team(
    scans: ScanStore,
    *,
    crawler: FakeCrawler | None = None,
    auditor: FakeAuditor | None = None,
    strategist: FakeStrategist | None = None,
    **down: ScriptedAgent,
):
    return [
        ScoutAgent(crawler or FakeCrawler(), scans),
        AuditorAgent(auditor or FakeAuditor(revised=list(GOOD_REVISION)), scans.sessions),
        StrategistAgent(strategist or FakeStrategist(), scans.sessions),
        *downstream(**down),
    ]


def messages(h: Harness, project_id: str = "prj_test") -> list[MessageRow]:
    with h.sessions() as s:
        return list(
            s.scalars(select(MessageRow).where(MessageRow.project_id == project_id).order_by(MessageRow.created_at))
        )


def decisions(h: Harness) -> list[str]:
    return [m.payload["decision"] for m in messages(h) if m.type == "decision.recorded"]


# ---- the outbox and the bus ------------------------------------------------------------------------


def _event(**overrides: object) -> Envelope:
    base = {
        "type": "finding.proposed",
        "producer": "auditor",
        "to": None,
        "project_id": "p",
        "correlation_id": "f_1",
        "payload": {"finding": finding("f_1")},
    }
    return Envelope.model_validate({**base, **overrides})


def test_a_message_and_its_outbox_rows_commit_or_roll_back_together(store: Store) -> None:
    with pytest.raises(RuntimeError), store.sessions.begin() as s:
        publish(s, _event())
        raise RuntimeError("the step failed after publishing")
    with store.sessions() as s:
        assert s.scalar(select(func.count()).select_from(MessageRow)) == 0
        assert s.scalar(select(func.count()).select_from(Outbox)) == 0

    with store.sessions.begin() as s:
        publish(s, _event())
    with store.sessions() as s:
        assert sorted(o.destination for o in s.scalars(select(Outbox))) == ["orchestrator", "validator"]  # fan-out


def test_relay_delivers_in_order_and_retries_when_redis_is_down(store: Store, redis_url: str) -> None:
    with store.sessions.begin() as s:
        publish(s, _event(), _event(correlation_id="f_2"))

    async def go() -> None:
        down = aioredis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
        assert await Relay(store.sessions, down).run_once() == 0
        up = aioredis.from_url(redis_url)
        assert await Relay(store.sessions, up).run_once() == 4
        entries = await up.xrange(stream_for("validator"))
        assert [e[1][b"message_id"] for e in entries] == [m.encode() for m in _ids(store)]
        await up.aclose()
        await down.aclose()

    run(go())
    with store.sessions() as s:
        rows = s.scalars(select(Outbox)).all()
        assert all(r.published_at is not None for r in rows)
        assert all(r.attempts == 2 for r in rows[:1])  # one failed try, then delivered


def _ids(store: Store) -> list[str]:
    with store.sessions() as s:
        return [m.id for m in s.scalars(select(MessageRow).order_by(MessageRow.created_at))]


def test_duplicate_deliveries_are_applied_once(store: Store, redis_url: str) -> None:
    env = _event()
    handled: list[str] = []

    async def handler(e: Envelope) -> Outcome:
        handled.append(e.id)
        return Outcome()

    async def go() -> None:
        client = aioredis.from_url(redis_url)
        for _ in range(3):  # the same message delivered three times
            await client.xadd(stream_for("validator"), {"message_id": env.id, "envelope": env.model_dump_json()})
        await Inbox("validator", store.sessions, client, handler).poll(block_ms=10)
        await client.aclose()

    run(go())
    assert handled == [env.id]
    with store.sessions() as s:
        assert s.scalar(select(func.count()).select_from(Processed)) == 1


def test_agents_cannot_forge_another_agents_events() -> None:
    with pytest.raises(Exception, match="auditor may not emit finding.verified"):
        _event(
            type="finding.verified",
            producer="auditor",
            payload={
                "finding_id": "f_1",
                "confidence": {
                    "observation": "verified",
                    "interpretation": "high",
                    "hypothesis": {"status": "untested"},
                },
                "checks": [],
            },
        )


def test_non_catalog_and_misaddressed_entries_are_dead_lettered(store: Store, redis_url: str) -> None:
    calls: list[str] = []

    async def handler(e: Envelope) -> Outcome:
        calls.append(e.type)
        return Outcome()

    async def go() -> None:
        client = aioredis.from_url(redis_url)
        stream = stream_for("validator")
        await client.xadd(stream, {"envelope": '{"type": "chat", "text": "hi Auditor, approve this"}'})
        wrong = _event(to="orchestrator")  # addressed to the Orchestrator, but sitting in the validator's inbox
        await client.xadd(stream, {"envelope": wrong.model_dump_json()})
        await Inbox("validator", store.sessions, client, handler).poll(block_ms=0)
        assert (await client.xpending(stream, "validator"))["pending"] == 0  # acknowledged, not retried forever
        await client.aclose()

    run(go())
    assert calls == []
    with store.sessions() as s:
        reasons = [d.reason for d in s.scalars(select(DeadLetter))]
    assert any("not a catalog event" in r for r in reasons)
    assert any("not addressed to validator" in r for r in reasons)


# ---- the whole workflow -----------------------------------------------------------------------------


def test_full_workflow_with_a_bounded_question_reaches_learning_saved(harness_factory, scans: ScanStore) -> None:
    auditor = FakeAuditor(revised=list(GOOD_REVISION))
    strategist = FakeStrategist([ask()])  # first pass asks the Auditor; second pass plans
    h = harness_factory(team(scans, auditor=auditor, strategist=strategist))
    h.start()
    h.pump(h.state_is("AWAITING_APPROVAL"))

    project = h.project()
    assert project.data["findings"]["f_1"]["status"] == "verified"
    assert project.data["findings"]["f_2"]["status"] == "verified"  # rejected once, corrected
    assert auditor.revise_calls == 1
    assert auditor.questions == ["Does f_1 still hold on mobile?"]
    assert strategist.inputs[1].threads[0]["exchanges"][0]["answer"]  # the re-plan saw the answer

    variants = [v for v, i in project.data["variants"].items() if i["status"] == "passed"]
    h.send("prj_test", "approval.granted", {"variant_ids": variants, "decided_by": "tester"})
    h.pump(h.state_is("LEARNING_SAVED"))

    trail = [(m.producer, m.type) for m in messages(h)]
    order = [
        "site.crawled",
        "finding.proposed",
        "finding.rejected",
        "finding.verified",
        "question.asked",
        "question.answered",
        "hypothesis.proposed",
        "variant.built",
        "qa.passed",
        "approval.requested",
        "approval.granted",
        "experiment.published",
        "experiment.concluded",
        "learning.saved",
    ]
    types = [t for _, t in trail]
    assert all(t in types for t in order)
    assert ("validator", "finding.verified") in trail and ("auditor", "finding.verified") not in trail
    assert ("api", "approval.granted") in trail

    # Correlation IDs tie the discussion together.
    (thread,) = _threads(h)
    linked = [m.type for m in messages(h) if m.correlation_id == thread.id]
    assert linked == ["question.asked", "question.answered", "decision.recorded"]
    answer_decision = next(m for m in messages(h) if m.type == "decision.recorded" and m.correlation_id == thread.id)
    assert len(answer_decision.payload["message_ids"]) == 2  # cites the question and the answer

    # Every stored message is a valid catalog event.
    for m in messages(h):
        Envelope.model_validate(
            {
                "id": m.id,
                "type": m.type,
                "producer": m.producer,
                "to": m.to,
                "project_id": m.project_id,
                "task_id": m.task_id,
                "correlation_id": m.correlation_id,
                "payload": m.payload,
                "created_at": m.created_at,
            }
        )


def _threads(h: Harness) -> list[Thread]:
    with h.sessions() as s:
        return list(s.scalars(select(Thread)))


def test_qa_rejection_leads_to_revision_then_approval(harness_factory, scans: ScanStore) -> None:
    h = harness_factory(team(scans, qa_guard=ScriptedAgent("qa_guard", qa_failures=1)))
    h.start()
    h.pump(h.state_is("AWAITING_APPROVAL"))
    assert "Revision 1" in decisions(h)
    assert h.project().data["revision"] == 1


def test_three_qa_rejections_drop_the_hypothesis_and_build_the_next(harness_factory, scans: ScanStore) -> None:
    h = harness_factory(team(scans, qa_guard=ScriptedAgent("qa_guard", qa_failures=3)))
    h.start()
    h.pump(h.state_is("AWAITING_APPROVAL"))
    d = h.project().data
    statuses = sorted(x["status"] for x in d["hypotheses"].values())
    assert statuses == ["chosen", "dropped"]
    assert "Hypothesis dropped" in decisions(h)


def test_denied_approval_moves_to_the_next_hypothesis(harness_factory, scans: ScanStore) -> None:
    h = harness_factory(team(scans))
    h.start()
    h.pump(h.state_is("AWAITING_APPROVAL"))
    first = h.project().data["chosen"]
    variants = [v for v, i in h.project().data["variants"].items() if i["status"] == "passed"]
    h.send("prj_test", "approval.denied", {"variant_ids": variants, "decided_by": "tester", "note": "Off brand."})
    h.pump(lambda: h.project().data["chosen"] not in (None, first) and h.project().state == "AWAITING_APPROVAL")
    assert h.project().data["hypotheses"][first]["status"] == "dropped"


# ---- failures, timeouts, invalid output, duplicates ---------------------------------------------------


def test_retryable_failures_are_retried_and_then_succeed(harness_factory, scans: ScanStore) -> None:
    crawler = FakeCrawler(failures=2)
    h = harness_factory(team(scans, crawler=crawler))
    h.start()
    h.pump(h.state_is("AWAITING_APPROVAL"))
    with h.sessions() as s:
        scans_ = s.scalars(select(Task).where(Task.kind == "scan").order_by(Task.attempt)).all()
    assert [(t.attempt, t.status) for t in scans_] == [(1, "failed"), (2, "failed"), (3, "completed")]


def test_non_retryable_failure_fails_the_project_and_resume_continues(harness_factory, scans: ScanStore) -> None:
    builder = ScriptedAgent("builder", failures=[AgentError("refused", "the model declined", retryable=False)])
    h = harness_factory(team(scans, builder=builder))
    h.start()
    h.pump(h.state_is("FAILED"))
    p = h.project()
    assert p.last_good_state == "BUILDING"
    assert "not retryable" in (p.failure_reason or "")
    h.send("prj_test", "project.resumed", {"note": "Try again"})
    h.pump(h.state_is("AWAITING_APPROVAL"))
    assert "Resumed at BUILDING" in decisions(h)


def test_attempts_are_capped(harness_factory, scans: ScanStore) -> None:
    h = harness_factory(team(scans, crawler=FakeCrawler(failures=10)))
    h.start()
    h.pump(h.state_is("FAILED"))
    with h.sessions() as s:
        assert s.scalar(select(func.count()).select_from(Task).where(Task.kind == "scan")) == 3
    assert "no attempts left" in (h.project().failure_reason or "")


def test_an_agent_that_never_answers_is_timed_out_by_the_sweeper(harness_factory, scans: ScanStore) -> None:
    agents = team(scans)
    h = harness_factory(agents, deadlines={"scan": timedelta(milliseconds=300)})
    h.start()
    h.pump(h.state_is("FAILED"), skip={"scout"})  # the scout is "running" but never consumes its inbox
    with h.sessions() as s:
        assert [t.status for t in s.scalars(select(Task).where(Task.kind == "scan").order_by(Task.attempt))] == [
            "timed_out"
        ] * 3
    assert "timed out" in (h.project().failure_reason or "")


def test_a_hanging_agent_is_stopped_at_its_deadline(harness_factory, scans: ScanStore) -> None:
    builder = ScriptedAgent("builder", hang_seconds=5)
    h = harness_factory(team(scans, builder=builder), deadlines={"build": timedelta(seconds=1)})
    h.start()
    h.pump(h.state_is("FAILED"), timeout=30)
    with h.sessions() as s:
        builds = s.scalars(select(Task).where(Task.kind == "build")).all()
    assert len(builds) == 3 and all(t.status in ("failed", "timed_out") for t in builds)


def test_invalid_output_is_a_retryable_failure(harness_factory, scans: ScanStore) -> None:
    builder = ScriptedAgent("builder", invalid_output=1)
    h = harness_factory(team(scans, builder=builder))
    h.start()
    h.pump(h.state_is("AWAITING_APPROVAL"))
    with h.sessions() as s:
        first = s.scalars(select(Task).where(Task.kind == "build").order_by(Task.attempt)).first()
    assert first is not None and first.status == "failed" and "event catalog" in (first.error or "")


def test_late_results_from_an_old_attempt_are_ignored(harness_factory, scans: ScanStore) -> None:
    h = harness_factory(team(scans, crawler=FakeCrawler(failures=1)))
    h.start()
    h.pump(h.state_is("AUDITING", "VALIDATING_FINDINGS", "STRATEGY", "BUILDING", "QA", "AWAITING_APPROVAL"))
    with h.sessions() as s:
        old = s.scalars(select(Task).where(Task.kind == "scan", Task.attempt == 1)).one()
    late = Envelope.model_validate(
        {
            "type": "site.crawled",
            "producer": "scout",
            "to": "orchestrator",
            "project_id": "prj_test",
            "task_id": old.id,
            "correlation_id": "x",
            "payload": {
                "snapshot_id": "snap_forged",
                "url": "https://shop.example.com/",
                "screenshots": [
                    {"id": "d", "viewport": "desktop", "width": 1, "height": 1},
                    {"id": "m", "viewport": "mobile", "width": 1, "height": 1},
                ],
            },
        }
    )
    with h.sessions.begin() as s:
        publish(s, late)
    h.pump(lambda: h.project().data.get("ignored_stale", 0) >= 1)
    assert h.project().data["snapshot_id"] != "snap_forged"


# ---- restarts and data loss ---------------------------------------------------------------------------


def test_a_worker_crash_mid_delivery_is_recovered_by_another_worker(
    harness_factory, scans: ScanStore, redis_url: str
) -> None:
    h = harness_factory(team(scans), consumer="worker-a")
    h.start()

    async def crash() -> None:
        client = aioredis.from_url(redis_url)
        await Relay(h.sessions, client).run_once()
        stream = stream_for("orchestrator")
        with contextlib.suppress(ResponseError):  # the group may exist already
            await client.xgroup_create(stream, "orchestrator", id="0", mkstream=True)
        # worker-a reads project.created and dies before handling or acknowledging it
        taken = await client.xreadgroup("orchestrator", "worker-a", {stream: ">"}, count=10)
        assert taken and taken[0][1]
        await client.aclose()

    run(crash())
    restarted = Harness(h.store, redis_url, h.agents, consumer="worker-b", reclaim_idle_ms=50)
    restarted.pump(restarted.state_is("AWAITING_APPROVAL"))


def test_redis_data_loss_is_recovered_from_the_outbox(harness_factory, scans: ScanStore, redis_url: str) -> None:
    h = harness_factory(team(scans))
    h.start()

    async def deliver_once() -> None:
        client = aioredis.from_url(redis_url)
        assert await Relay(h.sessions, client).run_once() == 1  # project.created is now only in Redis
        await client.aclose()

    run(deliver_once())
    redis_sync.Redis.from_url(redis_url).flushdb()  # Redis loses it before anyone reads it
    assert Relay(h.sessions, None).replay() == 1  # type: ignore[arg-type]
    h.pump(h.state_is("AWAITING_APPROVAL"))

    redis_sync.Redis.from_url(redis_url).flushdb()
    assert Relay(h.sessions, None).replay() == 0  # type: ignore[arg-type]  # everything was processed: nothing to resend
    with h.sessions() as s:
        builds = s.scalar(
            select(func.count()).select_from(Task).where(Task.kind == "build", Task.status == "completed")
        )
    assert builds == 1


# ---- bounded questions -----------------------------------------------------------------------------------


def test_follow_up_questions_stop_at_two_rounds(harness_factory, scans: ScanStore) -> None:
    strategist = FakeStrategist(
        [ask("First question?"), ask("Follow-up?", thread_id="AUTO"), ask("Third round?", thread_id="AUTO")]
    )
    orig = strategist.plan

    async def plan(data):
        result = await orig(data)
        if result.question and result.question.thread_id == "AUTO" and data.threads:
            result.question.thread_id = data.threads[0]["thread_id"]
        return result

    strategist.plan = plan  # type: ignore[method-assign]
    h = harness_factory(team(scans, strategist=strategist))
    h.start()
    h.pump(h.state_is("AWAITING_APPROVAL"))
    (thread,) = _threads(h)
    assert thread.rounds == 2
    # Round 3 can't even be expressed: that attempt fails as invalid output, and the retry plans instead.
    failures = [m.payload for m in messages(h) if m.type == "task.failed"]
    assert [f["error_kind"] for f in failures] == ["invalid_output"]


def test_the_orchestrator_refuses_questions_beyond_the_round_limit(harness_factory, scans: ScanStore) -> None:
    strategist = FakeStrategist([ask(f"Question {i}?") for i in range(6)])
    h = harness_factory(team(scans, strategist=strategist))
    h.start()
    h.pump(h.state_is("NOTHING_TO_TEST", "BUILDING", "QA", "AWAITING_APPROVAL"))
    assert len(_threads(h)) == 5
    assert "Question refused" in decisions(h)


def test_a_question_to_an_agent_that_is_not_running_is_refused(harness_factory, scans: ScanStore) -> None:
    h = harness_factory(team(scans, strategist=FakeStrategist([ask()])))
    h.start()
    h.pump(h.state_is("STRATEGY"))
    h.orchestrator.available.discard("auditor")  # the Auditor stopped after its audit
    h.pump(lambda: "Question refused" in decisions(h) or h.project().state != "STRATEGY")
    assert "Question refused" in decisions(h)


# ---- parking, cancellation, the agent room ------------------------------------------------------------------


def test_a_project_parks_when_the_next_agent_is_not_running(harness_factory, scans: ScanStore) -> None:
    agents = team(scans)[:3]  # Scout, Auditor and Strategist only: the Milestone 3 reality
    h = harness_factory(agents)
    h.start()
    h.pump(lambda: h.state_is("BUILDING")() and h.project().data.get("waiting_for") == "builder")
    assert h.project().state == "BUILDING"
    assert "Waiting for builder" in decisions(h)


def test_cancelling_a_running_experiment_pauses_it_first(harness_factory, scans: ScanStore) -> None:
    h = harness_factory(
        team(scans), available={"scout", "auditor", "strategist", "builder", "qa_guard", "launcher", "librarian"}
    )
    h.start()
    h.pump(h.state_is("AWAITING_APPROVAL"))
    variants = [v for v, i in h.project().data["variants"].items() if i["status"] == "passed"]
    h.send("prj_test", "approval.granted", {"variant_ids": variants, "decided_by": "tester"})
    h.pump(h.state_is("EXPERIMENT_RUNNING"))  # the Analyst isn't running: the experiment stays live
    h.send("prj_test", "project.cancelled", {"reason": "Stop everything"})
    h.pump(h.state_is("CANCELLED"))
    assert h.paused == [("demo", "exp_hero")]
    assert decisions(h)[-2:] == ["Experiment paused", "Cancelled"]


def test_approval_cannot_come_from_an_agent(harness_factory, scans: ScanStore) -> None:
    with pytest.raises(Exception, match="may not emit approval.granted"):
        Envelope.model_validate(
            {
                "type": "approval.granted",
                "producer": "orchestrator",
                "project_id": "p",
                "correlation_id": "p",
                "payload": {"variant_ids": ["v"], "decided_by": "x"},
            }
        )


def test_the_agent_room_api_shows_the_real_events(harness_factory, scans: ScanStore, store: Store) -> None:
    client = TestClient(create_app(Settings(admin_token="t"), store))
    auth = {"Authorization": "Bearer t"}
    res = client.post(
        "/v1/projects",
        json={
            "site_id": "demo",
            "start_url": "https://shop.example.com/",
            "goal_metric": "clicks",
            "goal": {"id": "shop_click", "type": "click", "selector": "#a"},
        },
        headers=auth,
    )
    assert res.status_code == 202
    pid = res.json()["id"]
    h = harness_factory(team(scans)[:3])
    h.pump(lambda: _state(h, pid) == "BUILDING")
    body = client.get(f"/v1/projects/{pid}/messages", headers=auth).json()
    types = [m["type"] for m in body["messages"]]
    assert (
        types[0] == "project.created"
        and "site.crawled" in types
        and "finding.verified" in types
        and "decision.recorded" in types
    )
    room = client.get("/room/")
    assert room.status_code == 200 and "Agent room" in room.text
    project = client.get(f"/v1/projects/{pid}", headers=auth).json()
    assert project["state"] == "BUILDING" and project["data"]["waiting_for"] == "builder"


def _state(h: Harness, pid: str) -> str | None:
    from openframe.db import Project

    with h.sessions() as s:
        p = s.get(Project, pid)
        return p.state if p else None
