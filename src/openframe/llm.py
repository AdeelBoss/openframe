"""Every model call goes through here: which endpoint, which model per agent, usage recording,
cost estimate, and the per-project budget.

Endpoint
    OPENFRAME_LLM_BASE_URL + OPENFRAME_LLM_API_KEY: a gateway (for example LiteLLM) that speaks the
    Anthropic Messages API. Otherwise Anthropic directly with ANTHROPIC_API_KEY.
Models (one per agent; the cheapest by default)
    OPENFRAME_MODEL_AUDITOR, OPENFRAME_MODEL_STRATEGIST, OPENFRAME_MODEL_BUILDER, OPENFRAME_MODEL_REVIEWER
    Default: OPENFRAME_MODEL_DEFAULT, or "claude-haiku".
Budget
    OPENFRAME_PROJECT_BUDGET_USD (default 0.50): before each call, a project that has already spent
    this much (estimated) stops with a clear, non-retryable failure.

Costs are estimates at Anthropic list prices (per million tokens). A gateway may bill differently;
override with OPENFRAME_PRICE_<MODEL>="input,output,cache_read,cache_write", e.g.
OPENFRAME_PRICE_CLAUDE_HAIKU="0.10,0.50,0.01,0.125".
"""

from __future__ import annotations

import contextvars
import logging
import os
from dataclasses import dataclass
from typing import Any

import anthropic
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from openframe.agents.runtime import AgentError
from openframe.db import LlmCall

log = logging.getLogger("openframe.llm")


def _env(*names: str) -> str:
    """The first of these environment variables that is set. The organizers' LITELLM_* names work too."""
    return next((os.environ[n] for n in names if os.environ.get(n)), "")


DEFAULT_MODEL = "claude-haiku"
DEFAULT_BUDGET_USD = 0.50

#: USD per million tokens: input, output, cache read, cache write (5-minute).
LIST_PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-haiku": (0.10, 0.50, 0.01, 0.125),  # a gateway alias; priced as Claude Haiku 5.5
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10, 2.50),
    "claude-opus-5-5": (4.00, 20.00, 0.20, 5.00),
}
#: Models that accept Anthropic's server-side refusal fallback, when calling Anthropic directly.
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2"}


@dataclass
class CallContext:
    project_id: str | None
    task_id: str | None
    agent: str


#: Set by the agent runtime for the task being worked on, so calls are attributed and budgeted.
current: contextvars.ContextVar[CallContext | None] = contextvars.ContextVar("openframe_llm_call", default=None)
_sessions: sessionmaker | None = None


def configure(sessions: sessionmaker | None) -> None:
    """Enables usage recording and the budget (the worker calls this at start)."""
    global _sessions
    _sessions = sessions


def using_gateway() -> bool:
    return bool(_env("OPENFRAME_LLM_BASE_URL", "LITELLM_BASE_URL") and _env("OPENFRAME_LLM_API_KEY", "LITELLM_API_KEY"))


def available() -> bool:
    return using_gateway() or bool(os.environ.get("ANTHROPIC_API_KEY"))


def make_client() -> anthropic.AsyncAnthropic:
    if using_gateway():
        return anthropic.AsyncAnthropic(
            base_url=_env("OPENFRAME_LLM_BASE_URL", "LITELLM_BASE_URL").rstrip("/"),
            api_key=_env("OPENFRAME_LLM_API_KEY", "LITELLM_API_KEY"),
        )
    return anthropic.AsyncAnthropic()


def model_for(agent: str) -> str:
    return (
        os.environ.get(f"OPENFRAME_MODEL_{agent.upper()}")
        or _env("OPENFRAME_MODEL_DEFAULT", "LITELLM_MODEL")
        or DEFAULT_MODEL
    )


def prices(model: str) -> tuple[float, float, float, float]:
    override = os.environ.get("OPENFRAME_PRICE_" + model.upper().replace("-", "_").replace(".", "_"))
    if override:
        a, b, c, d = (float(x) for x in override.split(","))
        return a, b, c, d
    return LIST_PRICES.get(model, LIST_PRICES["claude-opus-5-5"])  # unknown model: assume the dearest


def estimate_cost(
    model: str, input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0
) -> float:
    pin, pout, pread, pwrite = prices(model)
    return (input_tokens * pin + output_tokens * pout + cache_read * pread + cache_write * pwrite) / 1_000_000


def budget_usd() -> float:
    return float(os.environ.get("OPENFRAME_PROJECT_BUDGET_USD") or DEFAULT_BUDGET_USD)


def project_spend(sessions: sessionmaker, project_id: str) -> float:
    with sessions() as s:
        return float(
            s.scalar(select(func.coalesce(func.sum(LlmCall.cost_usd), 0)).where(LlmCall.project_id == project_id)) or 0
        )


def _check_budget() -> None:
    ctx = current.get()
    if _sessions is None or ctx is None or not ctx.project_id:
        return
    spent, limit = project_spend(_sessions, ctx.project_id), budget_usd()
    if spent >= limit:
        raise AgentError(
            "tool_error",
            f"budget: this project has used ${spent:.4f} of its ${limit:.2f} model budget",
            retryable=False,
        )


def _record(model: str, response: Any) -> None:
    ctx = current.get()
    usage = getattr(response, "usage", None)
    if usage is None:
        return
    inp = int(getattr(usage, "input_tokens", 0) or 0)
    out = int(getattr(usage, "output_tokens", 0) or 0)
    read = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
    write = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
    cost = estimate_cost(model, inp, out, read, write)
    log.info(
        "%s on %s: in=%d out=%d cache_read=%d cache_write=%d ~$%.5f",
        ctx.agent if ctx else "?",
        model,
        inp,
        out,
        read,
        write,
        cost,
    )
    if _sessions is None:
        return
    with _sessions.begin() as s:
        s.add(
            LlmCall(
                project_id=ctx.project_id if ctx else None,
                task_id=ctx.task_id if ctx else None,
                agent=ctx.agent if ctx else "unknown",
                model=model,
                input_tokens=inp,
                output_tokens=out,
                cache_read_tokens=read,
                cache_write_tokens=write,
                cost_usd=cost,
            )
        )


async def create(client: anthropic.AsyncAnthropic, model: str, **kwargs: Any) -> Any:
    """One Messages API call with the budget check before it and usage recording after it.
    Anthropic's server-side refusal fallback is added only when calling Anthropic directly with a
    model that supports it; through a gateway a refusal is a normal, non-retryable failure."""
    _check_budget()
    if not using_gateway() and model in FALLBACK_MODELS:
        kwargs.setdefault("betas", ["server-side-fallback-2026-07-01"])
        kwargs.setdefault("fallbacks", "default")
    response = await client.beta.messages.create(model=model, **kwargs)
    _record(model, response)
    return response
