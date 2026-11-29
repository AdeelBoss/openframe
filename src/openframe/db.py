"""Database tables (PostgreSQL). Schema changes go through Alembic migrations in migrations/."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    create_engine,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


class Base(DeclarativeBase):
    pass


class Site(Base):
    __tablename__ = "sites"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    #: Origins whose browsers may send events. Filtering, not authentication.
    origins: Mapped[list[str]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ExperimentRow(Base):
    """The current definition of an experiment. Every change also writes an ExperimentVersion."""

    __tablename__ = "experiments"
    __table_args__ = (CheckConstraint("mode IN ('real', 'simulation')", name="experiment_mode"),)

    site_id: Mapped[str] = mapped_column(ForeignKey("sites.id"), primary_key=True)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    mode: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))
    #: Increases on every change. The snippet sends it with each event.
    version: Mapped[int] = mapped_column(Integer)
    #: Increases when the traffic split changes. Analysis is stratified by epoch.
    epoch: Mapped[int] = mapped_column(Integer)
    definition: Mapped[dict] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ExperimentVersion(Base):
    """History: which definition and status was in force, from when to when."""

    __tablename__ = "experiment_versions"
    __table_args__ = (ForeignKeyConstraint(["site_id", "experiment_id"], ["experiments.site_id", "experiments.id"]),)

    site_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    experiment_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    epoch: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))
    definition: Mapped[dict] = mapped_column(JSONB)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Event(Base):
    """An event from the snippet that passed ingestion checks."""

    __tablename__ = "events"
    __table_args__ = (Index("events_by_experiment", "site_id", "experiment_id", "type", "variant_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    site_id: Mapped[str] = mapped_column(String(64))
    visitor_id: Mapped[str] = mapped_column(String(64))
    type: Mapped[str] = mapped_column(String(16))
    experiment_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    variant_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    goal_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: The experiment version the browser was applying.
    config_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: The allocation epoch in which this visitor was assigned (sticky).
    epoch: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: The probability of the assigned variant at assignment time.
    assign_prob: Mapped[float | None] = mapped_column(Float, nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    client_ts: Mapped[int] = mapped_column(BigInteger)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Snapshot(Base):
    """What the Scout captured: rendered HTML, measured metrics, element inventory, screenshots."""

    __tablename__ = "snapshots"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    site_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    url: Mapped[str] = mapped_column(Text)
    final_url: Mapped[str] = mapped_column(Text)
    status: Mapped[int] = mapped_column(Integer)
    html: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    metrics: Mapped[dict] = mapped_column(JSONB)
    elements: Mapped[dict] = mapped_column(JSONB)
    #: [{id, viewport, width, height, path}]; the PNG files live under the data directory.
    screenshots: Mapped[list] = mapped_column(JSONB)
    blocked: Mapped[list] = mapped_column(JSONB)
    request_count: Mapped[int] = mapped_column(Integer)
    duration_ms: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FindingRow(Base):
    """A finding and what the validator decided about it, per attempt."""

    __tablename__ = "findings"

    snapshot_id: Mapped[str] = mapped_column(ForeignKey("snapshots.id"), primary_key=True)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    attempt: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: verified, rejected (sent back once) or dropped (failed again).
    status: Mapped[str] = mapped_column(String(16))
    data: Mapped[dict] = mapped_column(JSONB)
    confidence: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    checks: Mapped[list] = mapped_column(JSONB)
    reasons: Mapped[list] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MessageRow(Base):
    """Every catalog event an agent sent. Append-only; the agent room reads it.
    (Milestone 3 adds the outbox and delivery through Redis Streams.)"""

    __tablename__ = "messages"
    __table_args__ = (Index("messages_by_project", "project_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    type: Mapped[str] = mapped_column(String(64))
    producer: Mapped[str] = mapped_column(String(32))
    to: Mapped[str | None] = mapped_column(String(32), nullable=True)
    project_id: Mapped[str] = mapped_column(String(128))
    task_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    correlation_id: Mapped[str] = mapped_column(String(128))
    payload: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


# ---- Milestone 3: orchestration and reliable delivery ----------------------------------------------


class Outbox(Base):
    """Transactional outbox. A message and its outbox rows are written in one transaction; the relay
    then delivers each row to its destination's Redis stream and marks it published. Postgres is the
    record; Redis only delivers."""

    __tablename__ = "outbox"
    __table_args__ = (Index("outbox_unpublished", "id", postgresql_where="published_at IS NULL"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    message_id: Mapped[str] = mapped_column(ForeignKey("messages.id"))
    destination: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class Processed(Base):
    """Which consumer has handled which message. Written in the same transaction as the consumer's
    work, so at-least-once delivery never applies a message twice."""

    __tablename__ = "processed_messages"

    consumer: Mapped[str] = mapped_column(String(32), primary_key=True)
    message_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DeadLetter(Base):
    """Stream entries a consumer refused (not in the catalog, wrong destination) or kept failing on."""

    __tablename__ = "dead_letters"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    consumer: Mapped[str] = mapped_column(String(32))
    stream_id: Mapped[str] = mapped_column(String(64))
    raw: Mapped[dict] = mapped_column(JSONB)
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Project(Base):
    """One optimization project. Its state changes only through the Orchestrator."""

    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    site_id: Mapped[str] = mapped_column(String(64))
    start_url: Mapped[str] = mapped_column(Text)
    goal_metric: Mapped[str] = mapped_column(String(128))
    state: Mapped[str] = mapped_column(String(32))
    #: The task whose results the Orchestrator is waiting for. Results from any other task are ignored.
    current_task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_good_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Working memory: snapshot, finding statuses, hypotheses, variants, experiment, counters.
    data: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    state_entered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (Index("tasks_running_deadline", "deadline_at", postgresql_where="status = 'running'"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))
    kind: Mapped[str] = mapped_column(String(16))
    agent: Mapped[str] = mapped_column(String(32))
    #: running, completed, failed, timed_out, superseded
    status: Mapped[str] = mapped_column(String(16))
    attempt: Mapped[int] = mapped_column(Integer)
    input_refs: Mapped[list] = mapped_column(JSONB)
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Thread(Base):
    """A bounded question between two agents, routed through the Orchestrator."""

    __tablename__ = "threads"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))
    kind: Mapped[str] = mapped_column(String(32))
    asker: Mapped[str] = mapped_column(String(32))
    answerer: Mapped[str] = mapped_column(String(32))
    refs: Mapped[list] = mapped_column(JSONB)
    rounds: Mapped[int] = mapped_column(Integer, default=0)
    #: open, answered, refused
    status: Mapped[str] = mapped_column(String(16))
    #: [{round, question, answer, ask_message_id, answer_message_id}]
    exchanges: Mapped[list] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ---- Milestones 4 to 6: variants, lessons ------------------------------------------------------------


class VariantRow(Base):
    """A variant the Builder wrote, linked back to its hypothesis and findings, with QA's verdict."""

    __tablename__ = "variants"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))
    hypothesis_id: Mapped[str] = mapped_column(String(64))
    finding_ids: Mapped[list] = mapped_column(JSONB)
    revision: Mapped[int] = mapped_column(Integer)
    ops: Mapped[list] = mapped_column(JSONB)
    rationale: Mapped[str] = mapped_column(Text)
    #: One plain sentence for people; the rationale holds the technical reasoning.
    summary: Mapped[str] = mapped_column(Text, server_default="", default="")
    #: built, passed, failed
    status: Mapped[str] = mapped_column(String(16))
    qa_checks: Mapped[list] = mapped_column(JSONB, default=list)
    qa_reasons: Mapped[list] = mapped_column(JSONB, default=list)
    #: {viewport: path} before and after the change
    screenshots: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Lesson(Base):
    """What a concluded experiment taught. Simulated lessons are kept apart from real evidence."""

    __tablename__ = "lessons"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    site_id: Mapped[str] = mapped_column(String(64))
    experiment_id: Mapped[str] = mapped_column(String(64))
    mode: Mapped[str] = mapped_column(String(16))
    heuristic: Mapped[str] = mapped_column(String(64))
    page_type: Mapped[str] = mapped_column(String(64))
    outcome: Mapped[str] = mapped_column(String(32))
    #: Median relative lift and the chance the variant beat control, from the Analyst.
    lift: Mapped[float | None] = mapped_column(Float, nullable=True)
    p_beat_control: Mapped[float | None] = mapped_column(Float, nullable=True)
    summary: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AppliedChange(Base):
    """An approved change that is now part of a site: the snippet applies it for every visitor, on the
    given pages, the way a winning variant is rolled out. The site's own files never change. Removing
    it (removed_at) puts the original back."""

    __tablename__ = "applied_changes"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    site_id: Mapped[str] = mapped_column(ForeignKey("sites.id"))
    #: Page paths, as in an experiment: "/", "/pricing", "/blog/*".
    pages: Mapped[list] = mapped_column(JSONB)
    ops: Mapped[list] = mapped_column(JSONB)
    variant_id: Mapped[str] = mapped_column(String(64))
    project_id: Mapped[str] = mapped_column(String(64))
    summary: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class VisitSessionRow(Base):
    """One simulated visitor's walkthrough: persona, task, every step, and how it ended.
    AI behavior, not a real person's; always presented as such."""

    __tablename__ = "visit_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"))
    persona: Mapped[str] = mapped_column(Text)
    device: Mapped[str] = mapped_column(String(16))
    task: Mapped[str] = mapped_column(Text)
    #: succeeded, gave_up, step_limit, blocked
    outcome: Mapped[str] = mapped_column(String(16))
    #: [{n, url, action, target, thought, struggle, note, blocked, screenshot}]
    steps: Mapped[list] = mapped_column(JSONB)
    struggles: Mapped[list] = mapped_column(JSONB)
    #: None for the analysis's walkthrough; "control" or "variant" in a before/after comparison.
    arm: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LlmCall(Base):
    """One model call: who made it, for which project, how many tokens, and the estimated cost."""

    __tablename__ = "llm_calls"
    __table_args__ = (Index("llm_calls_by_project", "project_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    agent: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(64))
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    cache_read_tokens: Mapped[int] = mapped_column(Integer)
    cache_write_tokens: Mapped[int] = mapped_column(Integer)
    cost_usd: Mapped[float] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


def make_engine(url: str) -> Engine:
    return create_engine(url, pool_pre_ping=True)


def make_sessionmaker(engine: Engine) -> sessionmaker:
    return sessionmaker(engine, expire_on_commit=False)
