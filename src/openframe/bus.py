"""The message bus: catalog events, written through a transactional outbox, delivered by Redis Streams.

Publishing (``publish``) writes the message and one outbox row per destination in the caller's
database transaction. Either the whole result of a step exists, or none of it does.

The ``Relay`` reads unpublished outbox rows in order, adds each to its destination's stream
(``openframe:inbox:<actor>``) and marks it published. If Redis is down, rows stay unpublished and are
retried. If Redis loses data, ``Relay.replay`` re-sends whatever a consumer has not processed yet.

An ``Inbox`` reads one actor's stream through a consumer group. Delivery is at least once, so every
consumer records the message IDs it has handled (``processed_messages``) in the same transaction as
its work, and skips duplicates. Entries that are not catalog events, or are addressed to someone
else, go to ``dead_letters``. Entries left pending by a crashed worker are reclaimed.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import redis.asyncio as aioredis
from pydantic import ValidationError
from redis.exceptions import RedisError, ResponseError
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from openframe.db import DeadLetter, MessageRow, Outbox, Processed
from openframe.schemas.events import CATALOG, Envelope

log = logging.getLogger("openframe.bus")

STREAM_PREFIX = "openframe:inbox:"
#: Actors that read an inbox. Others (the dashboard) read the message history instead.
INBOX_ACTORS = frozenset(
    {
        "orchestrator",
        "validator",
        "visitor",
        "scout",
        "auditor",
        "strategist",
        "builder",
        "qa_guard",
        "launcher",
        "analyst",
        "librarian",
    }
)
#: A message that keeps failing this many times goes to dead_letters.
MAX_DELIVERIES = 5


def stream_for(actor: str) -> str:
    return STREAM_PREFIX + actor


def destinations(env: Envelope) -> list[str]:
    targets = [env.to] if env.to else sorted(CATALOG[env.type].consumers)
    return [t for t in targets if t in INBOX_ACTORS]


def publish(session: Session, *envelopes: Envelope) -> None:
    """Adds messages and their outbox rows to the caller's transaction."""
    for env in envelopes:
        session.add(
            MessageRow(
                id=env.id,
                type=env.type,
                producer=env.producer,
                to=env.to,
                project_id=env.project_id,
                task_id=env.task_id,
                correlation_id=env.correlation_id,
                payload=env.payload,
                created_at=env.created_at,
            )
        )
        session.flush()
        for dest in destinations(env):
            session.add(Outbox(message_id=env.id, destination=dest, attempts=0))


def envelope_json(row: MessageRow) -> str:
    return json.dumps(
        {
            "id": row.id,
            "type": row.type,
            "producer": row.producer,
            "to": row.to,
            "project_id": row.project_id,
            "task_id": row.task_id,
            "correlation_id": row.correlation_id,
            "payload": row.payload,
            "created_at": row.created_at.isoformat(),
        }
    )


class Relay:
    def __init__(self, sessions: sessionmaker, redis: aioredis.Redis) -> None:
        self.sessions = sessions
        self.redis = redis

    async def run_once(self, limit: int = 200) -> int:
        """Delivers up to ``limit`` unpublished rows, oldest first. Returns how many were delivered."""
        delivered = 0
        with self.sessions.begin() as s:
            rows = s.execute(
                select(Outbox, MessageRow)
                .join(MessageRow, MessageRow.id == Outbox.message_id)
                .where(Outbox.published_at.is_(None))
                .order_by(Outbox.id)
                .limit(limit)
                .with_for_update(skip_locked=True, of=Outbox)
            ).all()
            for outbox, message in rows:
                try:
                    await self.redis.xadd(
                        stream_for(outbox.destination), {"message_id": message.id, "envelope": envelope_json(message)}
                    )
                except RedisError as exc:
                    outbox.attempts += 1
                    outbox.last_error = str(exc)[:500]
                    log.warning("relay: redis unavailable, will retry: %s", exc)
                    break  # keep order: stop at the first failure
                outbox.published_at = datetime.now(UTC)
                outbox.attempts += 1
                delivered += 1
        return delivered

    def replay(self) -> int:
        """After Redis lost data: marks every row whose destination hasn't processed it as unpublished."""
        with self.sessions.begin() as s:
            result = s.execute(
                text(
                    """
                    UPDATE outbox SET published_at = NULL
                    WHERE published_at IS NOT NULL
                      AND NOT EXISTS (
                        SELECT 1 FROM processed_messages p
                        WHERE p.consumer = outbox.destination AND p.message_id = outbox.message_id)
                    """
                )
            )
            return result.rowcount or 0


@dataclass
class Outcome:
    """What a handler wants done. ``apply`` runs inside the transaction that also records the message
    as processed; it may read and lock rows, and returns more envelopes to publish."""

    envelopes: list[Envelope] = field(default_factory=list)
    apply: Callable[[Session], list[Envelope]] | None = None


Handler = Callable[[Envelope], Awaitable[Outcome]]


class Inbox:
    def __init__(
        self,
        actor: str,
        sessions: sessionmaker,
        redis: aioredis.Redis,
        handler: Handler,
        *,
        consumer_name: str | None = None,
        reclaim_idle_ms: int = 30_000,
        reclaim_interval: float = 0.0,
    ) -> None:
        self.actor = actor
        self.sessions = sessions
        self.redis = redis
        self.handler = handler
        self.stream = stream_for(actor)
        self.group = actor
        self.consumer = consumer_name or f"{socket.gethostname()}-{os.getpid()}"
        self.reclaim_idle_ms = reclaim_idle_ms
        #: Seconds between looks for entries a crashed worker left pending (0: every poll). Each look
        #: is a Redis command, which matters on a hosted Redis that bills or caps per command.
        self.reclaim_interval = reclaim_interval
        self._last_reclaim = float("-inf")
        self._group_ready = False
        #: Entries being handled right now (the on-demand worker stops only when nothing is).
        self.in_flight = 0

    async def _ensure_group(self) -> None:
        if self._group_ready:
            return
        try:
            await self.redis.xgroup_create(self.stream, self.group, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise
        self._group_ready = True

    async def poll(self, block_ms: int = 500, count: int = 20) -> int:
        """Handles reclaimed and new entries once. Returns how many entries it looked at."""
        await self._ensure_group()
        entries: list[tuple[str, dict]] = []
        try:
            if time.monotonic() - self._last_reclaim >= self.reclaim_interval:
                self._last_reclaim = time.monotonic()
                claimed: Any = await self.redis.xautoclaim(
                    self.stream,
                    self.group,
                    self.consumer,
                    min_idle_time=self.reclaim_idle_ms,
                    start_id="0-0",
                    count=count,
                )
                entries.extend(claimed[1])
            if not entries:
                # block_ms=0 reads without waiting. (Redis checks blocking timeouts about ten times a second,
                # so very short blocks round up to ~100 ms.)
                response: Any = await self.redis.xreadgroup(
                    self.group, self.consumer, {self.stream: ">"}, count=count, block=block_ms or None
                )
                for _stream, items in response or []:
                    entries.extend(items)
        except ResponseError as exc:
            if "NOGROUP" in str(exc):  # the stream was wiped (Redis data loss): recreate on the next poll
                self._group_ready = False
                return 0
            raise
        for stream_id, fields in entries:
            self.in_flight += 1
            try:
                await self._handle(stream_id if isinstance(stream_id, str) else stream_id.decode(), fields)
            finally:
                self.in_flight -= 1
        return len(entries)

    def _dead_letter(self, stream_id: str, raw: dict, reason: str) -> None:
        with self.sessions.begin() as s:
            s.add(DeadLetter(consumer=self.actor, stream_id=stream_id, raw=raw, reason=reason[:2000]))
        log.warning("%s: dead letter %s: %s", self.actor, stream_id, reason)

    async def _handle(self, stream_id: str, fields: dict) -> None:
        raw = {
            (k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v)
            for k, v in fields.items()
        }
        try:
            env = Envelope.model_validate_json(raw.get("envelope", ""))
        except ValidationError as exc:
            self._dead_letter(stream_id, raw, f"not a catalog event: {exc.error_count()} errors")
            await self.redis.xack(self.stream, self.group, stream_id)
            return
        if self.actor not in destinations(env):
            self._dead_letter(stream_id, raw, f"{env.type} is not addressed to {self.actor}")
            await self.redis.xack(self.stream, self.group, stream_id)
            return

        with self.sessions() as s:
            if s.get(Processed, (self.actor, env.id)) is not None:
                await self.redis.xack(self.stream, self.group, stream_id)
                return  # duplicate delivery
        try:
            outcome = await self.handler(env)
            with self.sessions.begin() as s:
                fresh = s.execute(
                    insert(Processed)
                    .values(consumer=self.actor, message_id=env.id)
                    .on_conflict_do_nothing()
                    .returning(Processed.message_id)
                ).first()
                if fresh is None:
                    s.rollback()  # another worker handled it meanwhile; drop this result
                else:
                    more = outcome.apply(s) if outcome.apply else []
                    publish(s, *outcome.envelopes, *more)
        except Exception as exc:
            failures = await self.redis.hincrby(f"openframe:failures:{self.actor}", stream_id, 1)
            log.exception("%s: handling %s failed (%s/%s)", self.actor, env.type, failures, MAX_DELIVERIES)
            if failures >= MAX_DELIVERIES:
                self._dead_letter(stream_id, raw, f"failed {failures} times: {exc}")
                await self.redis.xack(self.stream, self.group, stream_id)
            return
        await self.redis.xack(self.stream, self.group, stream_id)
