"""The on-demand worker: when it may stop, and when the API starts one."""

from __future__ import annotations

import asyncio
import time

import pytest

from openframe import wake
from openframe.agents.runtime import parked, parked_count
from openframe.settings import require_secret
from openframe.worker import Worker


class FakeInbox:
    def __init__(self, in_flight: int = 0) -> None:
        self.in_flight = in_flight


def make_worker(*, until_idle: float | None = 10, outbox_empty: bool = True, in_flight: int = 0) -> Worker:
    w = Worker(sessions=None, redis=None, orchestrator=None, agents=[], until_idle=until_idle)  # type: ignore[arg-type]
    w._inboxes = [FakeInbox(in_flight)]  # type: ignore[list-item]
    w._outbox_empty = lambda: outbox_empty  # type: ignore[method-assign]
    w._last_activity = time.monotonic() - 60
    return w


def test_idle_after_quiet_period_with_nothing_queued() -> None:
    assert make_worker().idle()


def test_never_idle_without_until_idle() -> None:
    assert not make_worker(until_idle=None).idle()


def test_not_idle_with_recent_activity() -> None:
    w = make_worker()
    w._last_activity = time.monotonic()
    assert not w.idle()


def test_not_idle_with_unsent_outbox_rows() -> None:
    assert not make_worker(outbox_empty=False).idle()


def test_not_idle_while_a_task_is_being_handled() -> None:
    assert not make_worker(in_flight=1).idle()


def test_idle_when_the_only_running_task_is_parked() -> None:
    async def check() -> bool:
        async with parked():
            assert parked_count() == 1
            return make_worker(in_flight=1).idle()

    assert asyncio.run(check())
    assert parked_count() == 0


class FakeRedis:
    def __init__(self, held: bool = False) -> None:
        self.held = held

    def set(self, key: str, value: str, nx: bool = False, ex: int | None = None) -> bool:
        if nx and self.held:
            return False
        self.held = True
        return True

    def delete(self, key: str) -> None:
        self.held = False


def make_waker(held: bool, start) -> wake.Waker:  # type: ignore[no-untyped-def]
    w = wake.Waker.__new__(wake.Waker)
    w.client, w.start = FakeRedis(held), start  # type: ignore[assignment]
    return w


def test_wake_starts_a_worker_when_none_is_running() -> None:
    started: list[int] = []
    make_waker(False, lambda: started.append(1)).wake()
    assert started == [1]


def test_wake_does_nothing_while_a_worker_holds_the_lease() -> None:
    started: list[int] = []
    make_waker(True, lambda: started.append(1)).wake()
    assert started == []


def test_failed_start_releases_the_lease() -> None:
    def boom() -> None:
        raise RuntimeError("no")

    w = make_waker(False, boom)
    w.wake()
    assert not w.client.held  # type: ignore[attr-defined]


def test_production_refuses_weak_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENFRAME_ENV", "production")
    for weak in ("", "dev-token", "dev-browser-token", "short"):
        with pytest.raises(RuntimeError):
            require_secret("X", weak)
    assert require_secret("X", "k" * 32) == "k" * 32
    monkeypatch.delenv("OPENFRAME_ENV")
    assert require_secret("X", "dev-token") == "dev-token"
