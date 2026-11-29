import asyncio
from types import SimpleNamespace

import pytest

from openframe import llm
from openframe.agents.runtime import AgentError
from openframe.store import Store


def test_every_agent_defaults_to_the_cheapest_model(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("OPENFRAME_MODEL_DEFAULT", "OPENFRAME_MODEL_AUDITOR", "OPENFRAME_MODEL_BUILDER"):
        monkeypatch.delenv(var, raising=False)
    assert llm.model_for("auditor") == "claude-haiku"
    monkeypatch.setenv("OPENFRAME_MODEL_AUDITOR", "claude-sonnet-5-5")
    assert llm.model_for("auditor") == "claude-sonnet-5-5"
    assert llm.model_for("builder") == "claude-haiku"


def test_cost_estimates_use_list_prices_or_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    assert llm.estimate_cost("claude-haiku", 1_000_000, 0) == pytest.approx(0.10)
    assert llm.estimate_cost("claude-sonnet-5-5", 10_000, 2_000, cache_read=5_000) == pytest.approx(
        0.02 + 0.02 + 0.0005
    )
    assert llm.estimate_cost("some-unknown-model", 1_000_000, 0) == pytest.approx(4.00)  # assume the dearest
    monkeypatch.setenv("OPENFRAME_PRICE_CLAUDE_HAIKU", "1,2,0,0")
    assert llm.estimate_cost("claude-haiku", 1_000_000, 1_000_000) == pytest.approx(3.0)


class FakeClient:
    def __init__(self) -> None:
        self.kwargs: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        self.kwargs.append(kwargs)
        usage = SimpleNamespace(
            input_tokens=100_000, output_tokens=20_000, cache_read_input_tokens=0, cache_creation_input_tokens=0
        )
        return SimpleNamespace(usage=usage, content=[], stop_reason="end_turn")


def test_calls_are_recorded_and_the_project_budget_is_enforced(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENFRAME_PROJECT_BUDGET_USD", "0.03")
    llm.configure(store.sessions)
    token = llm.current.set(llm.CallContext("prj_budget", "task_1", "auditor"))
    try:
        client = FakeClient()
        asyncio.run(llm.create(client, "claude-haiku", max_tokens=10, messages=[]))  # ~$0.02
        asyncio.run(llm.create(client, "claude-haiku", max_tokens=10, messages=[]))  # ~$0.04 in all
        assert llm.project_spend(store.sessions, "prj_budget") == pytest.approx(0.04)
        with pytest.raises(AgentError, match="budget") as err:
            asyncio.run(llm.create(client, "claude-haiku", max_tokens=10, messages=[]))
        assert err.value.retryable is False
        assert len(client.kwargs) == 2  # the third call never left
    finally:
        llm.current.reset(token)
        llm.configure(None)


def test_refusal_fallbacks_only_when_calling_anthropic_directly(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeClient()
    monkeypatch.delenv("OPENFRAME_LLM_BASE_URL", raising=False)
    asyncio.run(llm.create(client, "claude-sonnet-5-5", max_tokens=10, messages=[]))
    assert client.kwargs[-1]["fallbacks"] == "default"
    asyncio.run(llm.create(client, "claude-haiku", max_tokens=10, messages=[]))
    assert "fallbacks" not in client.kwargs[-1]
    monkeypatch.setenv("OPENFRAME_LLM_BASE_URL", "https://gateway.example/litellm")
    monkeypatch.setenv("OPENFRAME_LLM_API_KEY", "x")
    asyncio.run(llm.create(client, "claude-sonnet-5-5", max_tokens=10, messages=[]))
    assert "fallbacks" not in client.kwargs[-1]


def test_the_organizers_litellm_names_work_too(monkeypatch) -> None:
    from openframe import llm

    for name in (
        "OPENFRAME_LLM_BASE_URL",
        "OPENFRAME_LLM_API_KEY",
        "OPENFRAME_MODEL_DEFAULT",
        "OPENFRAME_MODEL_AUDITOR",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LITELLM_BASE_URL", "https://gateway.example/")
    monkeypatch.setenv("LITELLM_API_KEY", "test-key")
    monkeypatch.setenv("LITELLM_MODEL", "claude-sonnet-5-5")
    assert llm.using_gateway() and llm.available()
    assert llm.model_for("auditor") == "claude-sonnet-5-5"
