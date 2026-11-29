from datetime import UTC, datetime, timedelta
from typing import get_args

import pytest
from pydantic import ValidationError

from openframe.schemas.events import CATALOG, Envelope, EventType

VERIFIED = {
    "finding_id": "f_1",
    "confidence": {"observation": "verified", "interpretation": "medium", "hypothesis": {"status": "untested"}},
    "checks": [{"evidence_index": 0, "ok": True, "detail": "selector matches 3 element(s)"}],
}


def envelope(**fields: object) -> Envelope:
    base: dict = {"project_id": "p_1", "correlation_id": "f_1"}
    return Envelope.model_validate({**base, **fields})


def test_every_event_type_has_exactly_one_catalog_entry() -> None:
    assert set(get_args(EventType)) == set(CATALOG)
    for name, spec in CATALOG.items():
        assert spec.producers, name
        assert spec.consumers, name


def test_accepts_a_catalog_event_and_normalizes_its_payload() -> None:
    env = envelope(type="finding.verified", producer="validator", payload=VERIFIED)
    assert env.schema_version == 1
    assert env.id.startswith("msg_")
    assert env.typed_payload().finding_id == "f_1"


def test_rejects_unknown_event_types() -> None:
    with pytest.raises(ValidationError):
        envelope(type="finding.approved", producer="validator", payload={})


def test_only_the_validator_can_verify_a_finding() -> None:
    with pytest.raises(ValidationError, match="auditor may not emit finding.verified"):
        envelope(type="finding.verified", producer="auditor", payload=VERIFIED)


def test_only_a_user_can_approve() -> None:
    payload = {"variant_ids": ["v_1"], "decided_by": "user_1"}
    envelope(type="approval.granted", producer="api", payload=payload)
    for agent in ("orchestrator", "builder", "qa_guard"):
        with pytest.raises(ValidationError, match="may not emit approval.granted"):
            envelope(type="approval.granted", producer=agent, payload=payload)


def test_rejects_payloads_that_do_not_match_the_schema() -> None:
    with pytest.raises(ValidationError):
        envelope(type="finding.verified", producer="validator", payload={**VERIFIED, "extra": 1})
    with pytest.raises(ValidationError):
        envelope(
            type="question.asked",
            producer="strategist",
            to="auditor",
            payload={"thread_id": "t", "kind": "chat", "question": "hello?", "round": 1},
        )


def test_questions_are_bounded_to_two_rounds() -> None:
    base = {
        "thread_id": "t_1",
        "kind": "request_evidence",
        "ask": "auditor",
        "question": "Show the mobile screenshot behind f_1.",
        "refs": ["f_1"],
    }
    envelope(type="question.asked", producer="strategist", to="orchestrator", payload={**base, "round": 2})
    with pytest.raises(ValidationError):
        envelope(type="question.asked", producer="strategist", to="orchestrator", payload={**base, "round": 3})


def test_rejects_addressing_an_event_to_an_actor_that_does_not_consume_it() -> None:
    with pytest.raises(ValidationError, match="can't be addressed"):
        envelope(type="finding.verified", producer="validator", to="builder", payload=VERIFIED)


def test_site_crawled_needs_both_viewports() -> None:
    shots = [
        {"id": "s1", "viewport": "desktop", "width": 1440, "height": 900},
        {"id": "s2", "viewport": "desktop", "width": 1440, "height": 900},
    ]
    with pytest.raises(ValidationError, match="desktop and one mobile"):
        envelope(
            type="site.crawled",
            producer="scout",
            payload={"snapshot_id": "snap", "url": "https://x.example", "screenshots": shots},
        )


def test_task_attempts_are_limited() -> None:
    deadline = (datetime.now(UTC) + timedelta(minutes=2)).isoformat()
    envelope(
        type="task.assigned",
        producer="orchestrator",
        to="scout",
        payload={"kind": "scan", "attempt": 3, "deadline_at": deadline},
    )
    with pytest.raises(ValidationError):
        envelope(
            type="task.assigned",
            producer="orchestrator",
            to="scout",
            payload={"kind": "scan", "attempt": 4, "deadline_at": deadline},
        )
