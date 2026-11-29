"""Fixtures for tests that need Postgres and Redis: docker compose up -d postgres redis"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
import redis
import redis.asyncio as aioredis

from openframe.agents.runtime import TaskAgent
from openframe.agents.team import validator_handler
from openframe.bus import Relay, publish
from openframe.db import Project
from openframe.orchestrator import Orchestrator
from openframe.schemas.events import Envelope
from openframe.store import ScanStore, Store
from openframe.worker import Worker

TEST_REDIS_URL = os.environ.get("OPENFRAME_TEST_REDIS_URL", "redis://127.0.0.1:16379/1")


def run(coro):
    """Runs a coroutine on its own thread (safe even if another event loop runs on this one)."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


@pytest.fixture
def redis_url() -> Iterator[str]:
    client = redis.Redis.from_url(TEST_REDIS_URL)
    try:
        client.ping()
    except redis.exceptions.ConnectionError:
        pytest.skip("Redis is not reachable. Run: docker compose up -d redis")
    client.flushdb()
    yield TEST_REDIS_URL
    client.flushdb()


@pytest.fixture
def scans(store: Store, tmp_path: Path) -> ScanStore:
    return ScanStore(store.sessions, tmp_path)


class Harness:
    """Drives a worker step by step: relay, every inbox, sweeper, until a condition holds."""

    def __init__(
        self,
        store: Store,
        redis_url: str,
        agents: list[TaskAgent],
        *,
        available: set[str] | None = None,
        deadlines: dict[str, timedelta] | None = None,
        consumer: str = "test-worker",
        reclaim_idle_ms: int = 30_000,
    ) -> None:
        self.store = store
        self.sessions = store.sessions
        self.redis_url = redis_url
        self.paused: list[tuple[str, str]] = []
        self.orchestrator = Orchestrator(
            available if available is not None else {a.actor for a in agents},
            pause_experiment=lambda site, exp: self.paused.append((site, exp)),
            deadlines=deadlines,
        )
        self.agents = agents
        self.consumer = consumer
        self.reclaim_idle_ms = reclaim_idle_ms

    def start(self, project_id: str = "prj_test", url: str = "https://shop.example.com/", **payload: object) -> str:
        env = Envelope.model_validate(
            {
                "type": "project.created",
                "producer": "api",
                "to": "orchestrator",
                "project_id": project_id,
                "correlation_id": project_id,
                "payload": {
                    "site_id": "demo",
                    "start_url": url,
                    "goal_metric": "checkout_starts",
                    "goal": {"id": "shop_click", "type": "click", "selector": "#a"},
                    **payload,
                },
            }
        )
        with self.sessions.begin() as s:
            publish(s, env)
        return project_id

    def send(self, project_id: str, type_: str, payload: dict) -> None:
        env = Envelope.model_validate(
            {
                "type": type_,
                "producer": "api",
                "to": "orchestrator",
                "project_id": project_id,
                "correlation_id": project_id,
                "payload": payload,
            }
        )
        with self.sessions.begin() as s:
            publish(s, env)

    def project(self, project_id: str = "prj_test") -> Project:
        with self.sessions() as s:
            p = s.get(Project, project_id)
            assert p is not None
            s.expunge(p)
            return p

    def pump(self, until: Callable[[], bool], timeout: float = 20.0, *, skip: set[str] | None = None) -> None:
        async def go() -> None:
            client = aioredis.from_url(self.redis_url)
            worker = Worker(
                self.sessions,
                client,
                self.orchestrator,
                [a for a in self.agents if a.actor not in (skip or set())],
                extra_inboxes={"validator": validator_handler(self.sessions)},
                consumer_name=self.consumer,
                reclaim_idle_ms=self.reclaim_idle_ms,
            )
            relay = Relay(self.sessions, client)
            inboxes = worker.inboxes()
            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout
            try:
                while not until():
                    if loop.time() > deadline:
                        raise TimeoutError(f"condition not reached; project: {self._describe()}")
                    await relay.run_once()
                    for inbox in inboxes:
                        await inbox.poll(block_ms=0)
                    with self.sessions.begin() as s:
                        publish(s, *self.orchestrator.sweep(s))
            finally:
                await client.aclose()

        run(go())

    def _describe(self) -> str:
        with self.sessions() as s:
            projects = s.query(Project).all()
            return "; ".join(
                f"{p.id} {p.state} waiting_for={p.data.get('waiting_for')} reason={p.failure_reason}" for p in projects
            )

    def state_is(self, *states: str, project_id: str = "prj_test") -> Callable[[], bool]:
        def check() -> bool:
            with self.sessions() as s:
                p = s.get(Project, project_id)
                return p is not None and p.state in states

        return check


@pytest.fixture
def harness_factory(store: Store, redis_url: str) -> Callable[..., Harness]:
    store.save_site(site_id="demo", name="Demo", origins=["https://shop.example.com"])

    def make(agents: list[TaskAgent], **kwargs: object) -> Harness:
        return Harness(store, redis_url, agents, **kwargs)  # type: ignore[arg-type]

    return make
