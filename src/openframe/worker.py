"""The worker: one process running the outbox relay, the Orchestrator, the timeout sweeper, the
validator and the agents, each as an asyncio task.

    uv run python -m openframe.worker

State lives in Postgres and messages in Redis Streams, so the worker can be stopped and restarted at
any time: unfinished deliveries are reclaimed and late tasks are timed out and retried.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import signal
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import redis.asyncio as aioredis
from sqlalchemy.orm import sessionmaker

from openframe.agents.runtime import TaskAgent, task_handler
from openframe.bus import Inbox, Outcome, Relay, publish
from openframe.db import make_engine, make_sessionmaker
from openframe.orchestrator import Orchestrator
from openframe.schemas.events import Envelope
from openframe.settings import Settings
from openframe.store import ScanStore, Store

log = logging.getLogger("openframe.worker")

DEFAULT_REDIS_URL = "redis://127.0.0.1:16379/0"


def orchestrator_handler(orchestrator: Orchestrator):
    async def handle(env: Envelope) -> Outcome:
        return Outcome(apply=lambda s: orchestrator.handle(s, env))

    return handle


@dataclass
class Worker:
    sessions: sessionmaker
    redis: aioredis.Redis
    orchestrator: Orchestrator
    agents: list[TaskAgent]
    extra_inboxes: dict[str, Callable[[Envelope], Awaitable[Outcome]]] = field(default_factory=dict)
    consumer_name: str | None = None
    relay_interval: float = 0.1
    sweep_interval: float = 1.0
    reclaim_idle_ms: int = 30_000
    _stop: asyncio.Event = field(default_factory=asyncio.Event)

    def inboxes(self) -> list[Inbox]:
        handlers: dict[str, Callable[[Envelope], Awaitable[Outcome]]] = {
            "orchestrator": orchestrator_handler(self.orchestrator)
        }
        handlers.update(self.extra_inboxes)
        for agent in self.agents:
            handlers[agent.actor] = task_handler(agent, self.sessions)
        return [
            Inbox(
                actor,
                self.sessions,
                self.redis,
                handler,
                consumer_name=self.consumer_name,
                reclaim_idle_ms=self.reclaim_idle_ms,
            )
            for actor, handler in handlers.items()
        ]

    async def _loop(self, name: str, step: Callable[[], Awaitable[object]], idle: float) -> None:
        while not self._stop.is_set():
            try:
                await step()
            except Exception:
                log.exception("%s step failed", name)
                await asyncio.sleep(1)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=idle)
            except TimeoutError:
                pass

    async def _sweep(self) -> None:
        with self.sessions.begin() as s:
            publish(s, *self.orchestrator.sweep(s))

    async def run(self) -> None:
        relay = Relay(self.sessions, self.redis)
        tasks = [
            asyncio.create_task(self._loop("relay", relay.run_once, self.relay_interval)),
            asyncio.create_task(self._loop("sweeper", self._sweep, self.sweep_interval)),
        ]
        for inbox in self.inboxes():
            tasks.append(
                asyncio.create_task(self._loop(f"inbox:{inbox.actor}", functools.partial(inbox.poll, block_ms=200), 0))
            )
        await self._stop.wait()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def stop(self) -> None:
        self._stop.set()


def build_worker(settings: Settings | None = None) -> Worker:
    from openframe.agents.auditor import ClaudeAuditor
    from openframe.agents.builder import BuilderAgent, ClaudeBuilder
    from openframe.agents.experiments import AnalystAgent, LauncherAgent, LibrarianAgent, Simulator
    from openframe.agents.qa import ClaudeClaimReviewer, QAAgent
    from openframe.agents.strategist import ClaudeStrategist
    from openframe.agents.team import AuditorAgent, ScoutAgent, StrategistAgent, validator_handler
    from openframe.agents.visitor import ClaudeVisitor, VisitorAgent
    from openframe.browser.crawler import Crawler
    from openframe.browser.service import HttpCrawler, HttpVisitBrowser
    from openframe.browser.visit import VisitBrowser

    settings = settings or Settings()
    sessions = make_sessionmaker(make_engine(settings.database_url))
    redis = aioredis.from_url(os.environ.get("OPENFRAME_REDIS_URL", DEFAULT_REDIS_URL))
    store = Store(sessions)
    scans = ScanStore(sessions, settings.data_dir)
    browser_url = os.environ.get("OPENFRAME_BROWSER_URL")
    crawler = HttpCrawler(browser_url) if browser_url else Crawler(channel=settings.browser_channel)
    # Code agents always run. The model-backed ones need ANTHROPIC_API_KEY.
    agents: list[TaskAgent] = [
        ScoutAgent(crawler, scans),
        LauncherAgent(store),
        AnalystAgent(store, Simulator(store)),
        LibrarianAgent(store),
    ]
    reviewer = None
    from openframe import llm

    llm.configure(sessions)  # usage recording and the per-project budget
    if llm.available():
        reviewer = ClaudeClaimReviewer()
        agents += [
            AuditorAgent(ClaudeAuditor(), sessions),
            StrategistAgent(ClaudeStrategist(), sessions),
            BuilderAgent(ClaudeBuilder(), sessions),
        ]
    else:
        log.warning(
            "No model access (set OPENFRAME_LLM_BASE_URL and OPENFRAME_LLM_API_KEY, or ANTHROPIC_API_KEY): the Auditor, Strategist and Builder are not running"
        )
    agents.append(QAAgent(crawler, sessions, settings.data_dir, reviewer))
    if llm.available():
        # Simulated visitors browse inside the isolated browser container when there is one.
        visits = HttpVisitBrowser(browser_url) if browser_url else VisitBrowser(channel=settings.browser_channel)
        agents.append(VisitorAgent(ClaudeVisitor(), visits, sessions, settings.data_dir))

    def pause(site_id: str, experiment_id: str) -> None:
        store.set_status(site_id, experiment_id, "paused")

    orchestrator = Orchestrator({a.actor for a in agents}, pause_experiment=pause)
    return Worker(sessions, redis, orchestrator, agents, extra_inboxes={"validator": validator_handler(sessions)})


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    worker = build_worker()

    async def run() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, worker.stop)
            except NotImplementedError:  # Windows
                signal.signal(sig, lambda *_: worker.stop())
        log.info("worker running: agents %s", sorted(a.actor for a in worker.agents))
        await worker.run()

    asyncio.run(run())


if __name__ == "__main__":
    main()
