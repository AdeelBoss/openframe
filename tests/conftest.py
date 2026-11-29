"""Shared fixtures. Tests that touch the database use the separate ``openframe_test`` database,
rebuilt from the Alembic migrations once per test session.

Start Postgres first:  docker compose up -d postgres
"""

from __future__ import annotations

import os
import sys

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError

from openframe.db import make_engine, make_sessionmaker
from openframe.settings import REPO_DIR
from openframe.store import Store

TEST_DATABASE_URL = os.environ.get(
    "OPENFRAME_TEST_DATABASE_URL", "postgresql+psycopg://openframe:openframe@127.0.0.1:15432/openframe_test"
)
TABLES = (
    "applied_changes",
    "visit_sessions",
    "llm_calls",
    "lessons",
    "variants",
    "outbox",
    "processed_messages",
    "dead_letters",
    "threads",
    "tasks",
    "projects",
    "messages",
    "findings",
    "snapshots",
    "events",
    "experiment_versions",
    "experiments",
    "sites",
)


@pytest.fixture(autouse=True)
def _no_local_open_access(monkeypatch: pytest.MonkeyPatch) -> None:
    """A developer's .env may switch open access on; tests decide it themselves."""
    monkeypatch.delenv("OPENFRAME_OPEN_ACCESS", raising=False)


@pytest.fixture(scope="session")
def engine() -> Engine:
    eng = make_engine(TEST_DATABASE_URL)
    try:
        with eng.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    except OperationalError as exc:
        pytest.skip(f"Postgres is not reachable ({exc.__class__.__name__}). Run: docker compose up -d postgres")
    cfg = Config(str(REPO_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)
    command.upgrade(cfg, "head")
    return eng


@pytest.fixture
def store(engine: Engine) -> Store:
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY CASCADE"))
    return Store(make_sessionmaker(engine))


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args: dict) -> dict:
    """On Windows the browser tests use the installed Microsoft Edge (no browser download needed)."""
    if sys.platform == "win32":
        return {**browser_type_launch_args, "channel": os.environ.get("OPENFRAME_BROWSER_CHANNEL", "msedge")}
    return browser_type_launch_args
