"""Starting the on-demand worker.

A running worker holds a short lease in Redis (``openframe:worker:lease``) and renews it every few
seconds. When the API has queued work, it calls ``Waker.wake()``: if no worker holds the lease it takes
the lease for a start-up grace period and starts one (on Modal: ``worker.spawn()``). Starting one too
many is harmless (deliveries are deduplicated), so this only saves cost; it is not a lock.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

import redis
import redis.asyncio as aioredis

log = logging.getLogger("openframe.wake")

LEASE_KEY = "openframe:worker:lease"
#: A running worker renews every 5 s; the lease lapses this long after it stops renewing.
LEASE_SECONDS = 30
#: Time a freshly started worker gets to boot and take the lease over.
STARTUP_GRACE_SECONDS = 120


async def hold_lease(client: aioredis.Redis) -> None:
    try:
        await client.set(LEASE_KEY, "running", ex=LEASE_SECONDS)
    except redis.RedisError as exc:
        log.warning("could not renew the worker lease: %s", exc)


async def release_lease(client: aioredis.Redis) -> None:
    try:
        await client.delete(LEASE_KEY)
    except redis.RedisError as exc:
        log.warning("could not release the worker lease: %s", exc)


class Waker:
    """Starts a worker unless one is running. ``start`` does the starting (e.g. a Modal spawn)."""

    def __init__(self, redis_url: str, start: Callable[[], object]) -> None:
        self.client = redis.Redis.from_url(redis_url)
        self.start = start

    def wake(self) -> None:
        try:
            if not self.client.set(LEASE_KEY, "starting", nx=True, ex=STARTUP_GRACE_SECONDS):
                return  # a worker is running or starting
        except redis.RedisError as exc:
            log.warning("worker lease unreadable, starting a worker anyway: %s", exc)
        try:
            self.start()
            log.info("started a worker")
        except Exception:
            log.exception("could not start a worker")
            try:
                self.client.delete(LEASE_KEY)  # let the next request try again
            except redis.RedisError:
                pass
