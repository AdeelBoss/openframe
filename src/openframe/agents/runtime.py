"""How every agent runs a task from its inbox.

An agent receives ``task.assigned``, does its work, and returns result events. The runtime adds
``task.completed``. Any failure becomes ``task.failed`` with a kind the Orchestrator understands:
an agent's own ``AgentError``, output that doesn't match the catalog (``invalid_output``), running
past the deadline (``timeout``), or an unexpected crash (``tool_error``). A task that was superseded
or already finished is skipped, so a late or duplicate assignment does no work.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from pydantic import ValidationError
from sqlalchemy.orm import sessionmaker

from openframe.bus import Handler, Outcome, publish
from openframe.db import Task
from openframe.schemas.events import Envelope

log = logging.getLogger("openframe.agents")

FailureKind = Literal["timeout", "invalid_output", "tool_error", "api_error", "refused"]


#: Tasks that are only waiting a long time (the Analyst between hourly checks). An on-demand worker
#: may stop while every running task is parked: the unacknowledged assignment is reclaimed by the next
#: worker, which simply resumes the wait-and-check loop.
_parked = 0


def parked_count() -> int:
    return _parked


@contextlib.asynccontextmanager
async def parked() -> AsyncIterator[None]:
    """Marks a long wait inside a task as idle time for the on-demand worker."""
    global _parked
    _parked += 1
    try:
        yield
    finally:
        _parked -= 1


class AgentError(Exception):
    def __init__(self, kind: FailureKind, detail: str, *, retryable: bool) -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail
        self.retryable = retryable


@dataclass
class TaskContext:
    actor: str
    assignment: Envelope
    task: Task
    result_refs: list[str] = field(default_factory=list)
    summary: str = ""
    publisher: Callable[[list[Envelope]], None] | None = None
    sessions: sessionmaker | None = None

    def publish_now(self, *envelopes: Envelope) -> None:
        """Sends interim events before the task ends (e.g. the Analyst's results updates), through
        the outbox like everything else."""
        if self.publisher:
            self.publisher(list(envelopes))

    def still_running(self) -> bool:
        """False once the Orchestrator has moved on (superseded, cancelled, timed out)."""
        if self.sessions is None:
            return True
        with self.sessions() as s:
            task = s.get(Task, self.task.id)
            return task is not None and task.status == "running"

    @property
    def kind(self) -> str:
        return self.task.kind

    @property
    def input_refs(self) -> list[str]:
        return list(self.task.input_refs)

    @property
    def project_id(self) -> str:
        return self.assignment.project_id

    def emit(
        self, type_: str, payload: dict[str, Any], *, correlation: str | None = None, to: str | None = "orchestrator"
    ) -> Envelope:
        """Builds a catalog event from this agent for this task. Raises ValidationError if invalid."""
        return Envelope.model_validate(
            {
                "type": type_,
                "producer": self.actor,
                "to": to,
                "project_id": self.project_id,
                "task_id": self.task.id,
                "correlation_id": correlation or self.task.id,
                "payload": payload,
            }
        )


class TaskAgent(Protocol):
    actor: str

    async def perform(self, ctx: TaskContext) -> list[Envelope]: ...


def _clip(text: str, n: int = 2000) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def task_handler(agent: TaskAgent, sessions: sessionmaker) -> Handler:
    async def handle(env: Envelope) -> Outcome:
        if env.type != "task.assigned":
            return Outcome()
        with sessions() as s:
            task = s.get(Task, env.task_id)
            if task is not None:
                s.expunge(task)
        if task is None or task.status != "running" or task.agent != agent.actor:
            return Outcome()  # superseded, finished, or not ours

        def publisher(envelopes: list[Envelope]) -> None:
            with sessions.begin() as s:
                publish(s, *envelopes)

        ctx = TaskContext(agent.actor, env, task, publisher=publisher, sessions=sessions)

        def failed(kind: FailureKind, detail: str, retryable: bool) -> Outcome:
            log.warning("%s: %s task %s failed: %s: %s", agent.actor, task.kind, task.id, kind, detail)
            return Outcome(
                envelopes=[
                    ctx.emit(
                        "task.failed", {"error_kind": kind, "retryable": retryable, "detail": _clip(detail) or kind}
                    )
                ]
            )

        from openframe import llm  # here, not at the top: llm imports this module

        remaining = (task.deadline_at - datetime.now(UTC)).total_seconds()
        token = llm.current.set(llm.CallContext(env.project_id, task.id, agent.actor))
        try:
            results = await asyncio.wait_for(agent.perform(ctx), timeout=max(remaining, 1))
            done = ctx.emit(
                "task.completed",
                {"kind": task.kind, "result_refs": ctx.result_refs[:50], "summary": _clip(ctx.summary)},
            )
        except AgentError as exc:
            return failed(exc.kind, exc.detail, exc.retryable)
        except ValidationError as exc:
            return failed(
                "invalid_output", f"output did not match the event catalog: {exc.error_count()} error(s)", True
            )
        except TimeoutError:
            return failed("timeout", f"{task.kind} did not finish before its deadline", True)
        except Exception as exc:
            log.exception("%s crashed", agent.actor)
            return failed("tool_error", f"{type(exc).__name__}: {exc}", True)
        finally:
            llm.current.reset(token)  # calls after this task are no longer attributed to it
        return Outcome(envelopes=[*results, done])

    return handle
