"""The worker: one process running the outbox relay, the Orchestrator, the timeout sweeper, the
validator and the agents, each as an asyncio task.

    uv run python -m openframe.worker                  # runs until stopped
    uv run python -m openframe.worker --until-idle 60  # stops after 60 s with nothing to do

State lives in Postgres and messages in Redis Streams, so the worker can be stopped and restarted at
any time: unfinished deliveries are reclaimed and late tasks are timed out and retried. That is what
makes the on-demand mode safe: the API starts a worker when it queues work (see ``openframe.wake``),
a schedule starts one every hour for the timed work (sweeper, Analyst), and each one stops when idle.
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import logging
import os
import signal
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import redis.asyncio as aioredis
from sqlalchemy import exists, select
from sqlalchemy.orm import sessionmaker

from openframe import wake
from openframe.agents.runtime import TaskAgent, parked_count, task_handler
from openframe.bus import Inbox, Outcome, Relay, publish
from openframe.db import Outbox, make_engine, make_sessionmaker
from openframe.orchestrator import Orchestrator
from openframe.schemas.events import Envelope
from openframe.settings import Settings, require_secret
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
    #: Seconds between reclaim checks per inbox (0: every poll). See ``Inbox.reclaim_interval``.
    reclaim_interval: float = 0.0
    #: How long each inbox read waits for new entries. Longer means fewer Redis commands while idle;
    #: a new entry still arrives at once.
    block_ms: int = 200
    #: Stop after this many seconds with nothing to do (None: run until stopped).
    until_idle: float | None = None
    _stop: asyncio.Event = field(default_factory=asyncio.Event)
    _inboxes: list[Inbox] = field(default_factory=list)
    _last_activity: float = field(default_factory=time.monotonic)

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
                reclaim_interval=self.reclaim_interval,
            )
            for actor, handler in handlers.items()
        ]

    async def _loop(self, name: str, step: Callable[[], Awaitable[object]], idle: float) -> None:
        while not self._stop.is_set():
            try:
                if await step():
                    self._last_activity = time.monotonic()
            except Exception:
                log.exception("%s step failed", name)
                await asyncio.sleep(1)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=idle)
            except TimeoutError:
                pass

    async def _sweep(self) -> int:
        with self.sessions.begin() as s:
            out = self.orchestrator.sweep(s)
            publish(s, *out)
        return len(out)

    def _outbox_empty(self) -> bool:
        with self.sessions() as s:
            return not s.scalar(select(exists().where(Outbox.published_at.is_(None))))

    def idle(self) -> bool:
        """Nothing to do: no recent activity, nothing waiting in the outbox, and every task being
        handled is only parked (waiting for its next check)."""
        if self.until_idle is None or time.monotonic() - self._last_activity < self.until_idle:
            return False
        if sum(i.in_flight for i in self._inboxes) > parked_count():
            return False
        return self._outbox_empty()

    async def _watch_idle(self, started: float) -> None:
        """Keeps the lease while running and stops the worker once it is idle."""
        # Live long enough for one full reclaim pass, so work a stopped worker left pending is found.
        min_life = self.reclaim_idle_ms / 1000 + self.reclaim_interval + 5
        while not self._stop.is_set():
            await wake.hold_lease(self.redis)
            if time.monotonic() - started >= min_life and self.idle():
                # Release first, then look once more: work queued in between either sees no lease
                # (and starts a new worker) or is already in the outbox (and this one carries on).
                await wake.release_lease(self.redis)
                if self.idle():
                    log.info("idle for %.0f s: stopping", self.until_idle)
                    self.stop()
                    return
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=5)
            except TimeoutError:
                pass

    async def run(self) -> None:
        relay = Relay(self.sessions, self.redis)
        self._inboxes = self.inboxes()
        self._last_activity = started = time.monotonic()
        tasks = [
            asyncio.create_task(self._loop("relay", relay.run_once, self.relay_interval)),
            asyncio.create_task(self._loop("sweeper", self._sweep, self.sweep_interval)),
        ]
        for inbox in self._inboxes:
            tasks.append(
                asyncio.create_task(
                    self._loop(f"inbox:{inbox.actor}", functools.partial(inbox.poll, block_ms=self.block_ms), 0)
                )
            )
        if self.until_idle is not None:
            tasks.append(asyncio.create_task(self._watch_idle(started)))
        await self._stop.wait()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def stop(self) -> None:
        self._stop.set()


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    return float(raw) if raw else default


def build_worker(settings: Settings | None = None, until_idle: float | None = None) -> Worker:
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
    block_ms = int(_env_float("OPENFRAME_INBOX_BLOCK_MS", 200))
    # redis-py's default 5 s socket timeout would cut off long blocking reads: allow for them.
    redis = aioredis.from_url(
        os.environ.get("OPENFRAME_REDIS_URL", DEFAULT_REDIS_URL), socket_timeout=max(5.0, block_ms / 1000 + 10)
    )
    store = Store(sessions)
    scans = ScanStore(sessions, settings.data_dir)
    browser_url = os.environ.get("OPENFRAME_BROWSER_URL")
    if browser_url:
        require_secret("OPENFRAME_BROWSER_TOKEN", os.environ.get("OPENFRAME_BROWSER_TOKEN", "dev-browser-token"))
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
    return Worker(
        sessions,
        redis,
        orchestrator,
        agents,
        extra_inboxes={"validator": validator_handler(sessions)},
        # Defaults suit a local Redis. On a hosted one (Upstash) set e.g. 1 / 15 / 5000 to stay well
        # inside a free command allowance.
        relay_interval=_env_float("OPENFRAME_RELAY_INTERVAL_SECONDS", 0.1),
        reclaim_interval=_env_float("OPENFRAME_RECLAIM_INTERVAL_SECONDS", 0.0),
        block_ms=block_ms,
        until_idle=until_idle,
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m openframe.worker")
    parser.add_argument(
        "--until-idle", type=float, metavar="SECONDS", help="stop after this many seconds with nothing to do"
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    worker = build_worker(until_idle=args.until_idle)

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
