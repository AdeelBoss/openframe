"""The event catalog: the only messages that may travel on the bus.

Every event type has exactly one payload model, a fixed set of producers that may send it, the
consumers that read it, and whether it can change a project's state. ``Envelope`` validates all of
that, so agents can't invent new message shapes or speak for someone else (for example, only the
validator code may emit ``finding.verified``, and only a signed-in user, through the API, may emit
``approval.granted``).

The catalog is versioned. A change to any payload is a new ``SCHEMA_VERSION``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from openframe.schemas.evidence import ConfidenceProfile, Finding, PredictedEffect
from openframe.schemas.ops import DomOp, ExperimentMode, Goal

SCHEMA_VERSION: Literal[1] = 1

Actor = Literal[
    "api",  # a signed-in user acting through the API or dashboard
    "orchestrator",
    "validator",  # code, not an LLM
    "scout",
    "auditor",
    "strategist",
    "builder",
    "qa_guard",
    "launcher",
    "analyst",
    "librarian",
    "dashboard",
    "visitor",  # simulated visitors (an AI usability walkthrough)
]

TaskKind = Literal[
    "scan",
    "visit",
    "audit",
    "answer",
    "strategize",
    "build",
    "qa",
    "publish",
    "analyze",
    "compare",
    "ship",
    "learn",
]

#: Which agent does each kind of task. "answer" goes to whichever agent a question was addressed to.
TASK_AGENTS: dict[str, str] = {
    "scan": "scout",
    "audit": "auditor",
    "strategize": "strategist",
    "build": "builder",
    "qa": "qa_guard",
    "publish": "launcher",
    "ship": "launcher",
    "compare": "visitor",
    "analyze": "analyst",
    "learn": "librarian",
    "visit": "visitor",
}
QuestionKind = Literal["request_evidence", "challenge_finding", "request_revision", "clarify_constraint"]

#: Collaboration limits the Orchestrator enforces.
MAX_ROUNDS_PER_THREAD = 2
MAX_OPEN_THREADS_PER_ROUND = 5
MAX_TOKENS_PER_THREAD = 20_000

Text = Annotated[str, Field(min_length=1, max_length=2000)]
Ref = Annotated[str, Field(min_length=1, max_length=128)]


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- payloads, in workflow order ---------------------------------------------------------------


class SimulationSpec(_Payload):
    """Hidden truth for simulation mode: the rates the generated visitors convert at. Shown on the
    dashboard as simulation inputs, never presented as measured behavior."""

    baseline_rate: Annotated[float, Field(gt=0, lt=1)] = 0.10
    #: Relative lift of each variant over control, in the order the variants are built.
    lifts: Annotated[list[Annotated[float, Field(ge=-0.9, le=5)]], Field(max_length=3)] = Field(
        default_factory=lambda: [0.15]
    )
    visitors_per_tick: Annotated[int, Field(ge=10, le=5000)] = 200
    #: Every other block of ticks converts this much better for all arms (shows why epochs matter).
    drift: Annotated[float, Field(ge=0, le=2)] = 0.0


class ProjectCreated(_Payload):
    site_id: Ref
    start_url: Annotated[str, Field(min_length=1, max_length=2000)]
    goal_metric: Ref
    #: experiment: the full loop up to a live A/B test. analysis: audit, plan, build and preview, then
    #: a report; nothing is published.
    purpose: Literal["experiment", "analysis"] = "experiment"
    #: The conversion the experiment measures (click, submit or pageview). Not needed for an analysis.
    goal: Goal | None = None
    #: real: the snippet on the live site. simulation: generated visitors, always labeled as such.
    mode: ExperimentMode = "real"
    simulation: SimulationSpec | None = None
    #: Simulated visitors (AI usability walkthrough) before the audit. 0 skips them.
    visitors: Annotated[int, Field(ge=0, le=5)] = 0
    #: An optional goal for one visitor, e.g. "buy a bag of coffee".
    visitor_goal: Annotated[str, Field(max_length=300)] | None = None
    constraints: list[Text] = Field(default_factory=list, max_length=20)


class TaskAssigned(_Payload):
    kind: TaskKind
    input_refs: list[Ref] = Field(default_factory=list, max_length=50)
    attempt: Annotated[int, Field(ge=1, le=3)]
    deadline_at: datetime


class TaskCompleted(_Payload):
    """Every task ends with task.completed or task.failed. The Orchestrator moves on only then."""

    kind: TaskKind
    result_refs: list[Ref] = Field(default_factory=list, max_length=50)
    summary: Annotated[str, Field(max_length=2000)] = ""


class TaskFailed(_Payload):
    error_kind: Literal["timeout", "invalid_output", "tool_error", "api_error", "refused"]
    retryable: bool
    detail: Text


class ScreenshotRef(_Payload):
    id: Ref
    viewport: Literal["desktop", "mobile"]
    width: Annotated[int, Field(gt=0)]
    height: Annotated[int, Field(gt=0)]


class SessionRecorded(_Payload):
    """One simulated visitor's walkthrough. AI behavior, not a real person's: shown as such."""

    session_id: Ref
    persona: Text
    device: Literal["desktop", "mobile"]
    task: Text
    outcome: Literal["succeeded", "gave_up", "step_limit", "blocked"]
    steps: Annotated[int, Field(ge=0, le=20)]
    struggles: list[Text] = Field(default_factory=list, max_length=12)
    #: In a before/after comparison: which version this visitor saw.
    arm: Literal["control", "variant"] | None = None


class ArmResult(_Payload):
    """How the AI visitors did on one version of the page."""

    visitors: Annotated[int, Field(ge=0, le=10)]
    succeeded: Annotated[int, Field(ge=0, le=10)]
    #: Average steps of the visitors who reached their goal; None if nobody did.
    avg_steps: Annotated[float, Field(ge=0, le=20)] | None = None
    struggles: Annotated[int, Field(ge=0, le=200)] = 0
    session_ids: list[Ref] = Field(default_factory=list, max_length=10)


class ComparisonRecorded(_Payload):
    """AI visitors tried the same tasks on the original page and on the page with the change (demo store
    only). A usability check with a small sample of AI visitors, not a statistical test of real people."""

    comparison_id: Ref
    variant_id: Ref
    control: ArmResult
    variant: ArmResult
    outcome: Literal["better", "not_better"]
    reason: Text


class SiteCrawled(_Payload):
    snapshot_id: Ref
    url: Annotated[str, Field(min_length=1, max_length=2000)]
    screenshots: Annotated[list[ScreenshotRef], Field(min_length=2, max_length=20)]
    metrics: dict[str, float] = Field(default_factory=dict)
    blocked_requests: Annotated[int, Field(ge=0)] = 0

    @model_validator(mode="after")
    def _both_viewports(self) -> SiteCrawled:
        if {s.viewport for s in self.screenshots} != {"desktop", "mobile"}:
            raise ValueError("needs at least one desktop and one mobile screenshot")
        return self


class FindingProposed(_Payload):
    finding: Finding


class CheckResult(_Payload):
    evidence_index: int | None
    ok: bool
    detail: Text


class FindingVerified(_Payload):
    finding_id: Ref
    confidence: ConfidenceProfile
    checks: list[CheckResult]


class FindingRejected(_Payload):
    finding_id: Ref
    reasons: Annotated[list[Text], Field(min_length=1)]
    attempt: Annotated[int, Field(ge=1, le=2)]


class Ice(_Payload):
    impact: Annotated[int, Field(ge=1, le=10)]
    confidence: Annotated[int, Field(ge=1, le=10)]
    ease: Annotated[int, Field(ge=1, le=10)]


class HypothesisProposed(_Payload):
    hypothesis_id: Ref
    finding_ids: Annotated[list[Ref], Field(min_length=1, max_length=10)]
    statement: Text
    predicted_effect: PredictedEffect
    ice: Ice


class VariantBuilt(_Payload):
    variant_id: Ref
    hypothesis_id: Ref
    #: The verified findings behind the hypothesis: the evidence chain continues into the experiment.
    finding_ids: Annotated[list[Ref], Field(min_length=1, max_length=10)]
    revision: Annotated[int, Field(ge=0, le=2)]
    ops: Annotated[list[DomOp], Field(min_length=1, max_length=30)]


class QaScreens(_Payload):
    desktop: Ref
    mobile: Ref


class QaPassed(_Payload):
    variant_id: Ref
    screenshots: QaScreens
    checks: list[CheckResult]


class QaFailed(_Payload):
    variant_id: Ref
    screenshots: QaScreens
    checks: list[CheckResult]
    reasons: Annotated[list[Text], Field(min_length=1)]


class QuestionAsked(_Payload):
    """Sent to the Orchestrator, which checks the limits and hands the question to ``ask``."""

    thread_id: Ref
    kind: QuestionKind
    ask: Literal["scout", "auditor", "strategist", "builder", "qa_guard", "launcher", "analyst", "librarian"]
    question: Text
    refs: list[Ref] = Field(default_factory=list, max_length=10)
    round: Annotated[int, Field(ge=1, le=MAX_ROUNDS_PER_THREAD)]


class QuestionAnswered(_Payload):
    thread_id: Ref
    answer: Text
    refs: list[Ref] = Field(default_factory=list, max_length=10)
    round: Annotated[int, Field(ge=1, le=MAX_ROUNDS_PER_THREAD)]


class DecisionRecorded(_Payload):
    subject_ref: Ref
    decision: Text
    reason: Text
    message_ids: Annotated[list[Ref], Field(min_length=1)]
    changes_state: bool = False


class ApprovalRequested(_Payload):
    variant_ids: Annotated[list[Ref], Field(min_length=1, max_length=3)]
    preview_refs: list[Ref]
    evidence_chain: list[Ref]


class TextEdit(_Payload):
    #: Index of the op in the current variant whose text the person rewrote.
    index: Annotated[int, Field(ge=0, le=29)]
    text: Annotated[str, Field(min_length=1, max_length=300)]


class FixRequested(_Payload):
    """From a finished analysis: build another suggested fix, or adjust one (the person's own words, or
    their edits to its text). The result is previewed and checked by QA Guard like any variant."""

    hypothesis_id: Ref
    instructions: Annotated[str, Field(max_length=1000)] = ""
    edits: Annotated[list[TextEdit], Field(max_length=30)] = Field(default_factory=list)
    #: The design to start from (one of this fix's variants); the latest one that passed QA if left out.
    variant_id: Ref | None = None


class ApprovalDecision(_Payload):
    variant_ids: Annotated[list[Ref], Field(min_length=1, max_length=3)]
    decided_by: Ref
    note: Annotated[str, Field(max_length=2000)] = ""


class ExperimentPublished(_Payload):
    experiment_id: Ref
    mode: ExperimentMode
    config_version: Annotated[int, Field(ge=1)]
    epoch: Annotated[int, Field(ge=1)]


class GuardrailTripped(_Payload):
    experiment_id: Ref
    rule: Literal["error_rate", "srm", "max_duration", "conversion_drop"]
    value: float
    threshold: float


class VariantCounts(_Payload):
    exposures: Annotated[int, Field(ge=0)]
    conversions: Annotated[int, Field(ge=0)]


class EpochCounts(_Payload):
    epoch: Annotated[int, Field(ge=1)]
    variants: dict[str, VariantCounts]


class LiftEstimate(_Payload):
    median: float
    low: float
    high: float


class ResultsUpdate(_Payload):
    experiment_id: Ref
    mode: ExperimentMode
    per_epoch: list[EpochCounts]
    per_variant: dict[str, VariantCounts]
    p_beat_control: dict[str, Annotated[float, Field(ge=0, le=1)]]
    #: Relative lift over control, 95% credible interval. An estimate, not a proof.
    lift: dict[str, LiftEstimate]
    allocation: dict[str, Annotated[float, Field(ge=0, le=100)]]
    srm_ok: bool
    decision: Text


class ExperimentConcluded(_Payload):
    experiment_id: Ref
    mode: ExperimentMode
    outcome: Literal["winner", "no_difference", "guardrail_stop", "max_duration"]
    stop_rule: Ref
    summary: Text


class ChangeShipped(_Payload):
    """A change applied to the demo store (demo only; real sites are never changed). The snippet on the
    store's pages applies it for every visitor; the store's own files stay as they are."""

    variant_id: Ref
    change_id: Ref
    page_url: Annotated[str, Field(min_length=1, max_length=2000)]
    #: The page path that now carries the change, e.g. "/".
    path: Annotated[str, Field(pattern=r"^/", max_length=500)]


class LearningSaved(_Payload):
    lesson_id: Ref
    mode: ExperimentMode
    heuristic: Ref
    page_type: Ref
    effect: Text
    experiment_id: Ref


class ProjectCancelled(_Payload):
    reason: Text


class ProjectResumed(_Payload):
    """A user restarts a FAILED project from its last good state."""

    note: Annotated[str, Field(max_length=2000)] = ""


# ---- the catalog ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class EventSpec:
    payload: type[_Payload]
    producers: frozenset[str]
    consumers: frozenset[str]
    changes_state: bool
    description: str


def _spec(
    payload: type[_Payload], producers: set[str], consumers: set[str], changes_state: bool, description: str
) -> EventSpec:
    return EventSpec(payload, frozenset(producers), frozenset(consumers), changes_state, description)


_AGENTS = {"scout", "visitor", "auditor", "strategist", "builder", "qa_guard", "launcher", "analyst", "librarian"}

CATALOG: dict[str, EventSpec] = {
    "project.created": _spec(ProjectCreated, {"api"}, {"orchestrator"}, True, "A user starts a project. -> CREATED"),
    "task.assigned": _spec(
        TaskAssigned, {"orchestrator"}, _AGENTS, False, "The Orchestrator gives one agent one task."
    ),
    "task.completed": _spec(TaskCompleted, _AGENTS, {"orchestrator"}, True, "A task finished."),
    "task.failed": _spec(
        TaskFailed, _AGENTS | {"validator"}, {"orchestrator"}, True, "A task failed. Retry, or -> FAILED."
    ),
    "site.crawled": _spec(SiteCrawled, {"scout"}, {"orchestrator"}, True, "Snapshot captured. SCANNING -> AUDITING"),
    "finding.proposed": _spec(
        FindingProposed, {"auditor"}, {"orchestrator", "validator"}, True, "A finding to validate."
    ),
    "finding.verified": _spec(
        FindingVerified, {"validator"}, {"orchestrator", "strategist"}, True, "Evidence checked by code."
    ),
    "finding.rejected": _spec(
        FindingRejected, {"validator"}, {"orchestrator", "auditor"}, False, "Evidence failed; one retry."
    ),
    "hypothesis.proposed": _spec(
        HypothesisProposed, {"strategist"}, {"orchestrator"}, True, "A testable hypothesis. -> BUILDING"
    ),
    "variant.built": _spec(
        VariantBuilt, {"builder"}, {"orchestrator", "qa_guard"}, True, "Structured ops for a variant. -> QA"
    ),
    "qa.passed": _spec(QaPassed, {"qa_guard"}, {"orchestrator"}, True, "-> AWAITING_APPROVAL"),
    "qa.failed": _spec(QaFailed, {"qa_guard"}, {"orchestrator", "builder"}, True, "-> REVISION"),
    "question.asked": _spec(
        QuestionAsked, _AGENTS, {"orchestrator"} | _AGENTS, False, "A bounded question to one agent."
    ),
    "question.answered": _spec(QuestionAnswered, _AGENTS, {"orchestrator"} | _AGENTS, False, "The answer."),
    "decision.recorded": _spec(DecisionRecorded, {"orchestrator"}, {"dashboard"}, True, "Why something was decided."),
    "approval.requested": _spec(ApprovalRequested, {"orchestrator"}, {"dashboard"}, True, "-> AWAITING_APPROVAL"),
    "approval.granted": _spec(ApprovalDecision, {"api"}, {"orchestrator"}, True, "A user approved. -> APPROVED"),
    "fix.requested": _spec(
        FixRequested, {"api"}, {"orchestrator"}, True, "Build or adjust a fix after the report. -> BUILDING"
    ),
    "approval.denied": _spec(ApprovalDecision, {"api"}, {"orchestrator"}, True, "A user declined. -> STRATEGY"),
    "experiment.published": _spec(ExperimentPublished, {"launcher"}, {"orchestrator", "analyst"}, True, "-> PUBLISHED"),
    "guardrail.tripped": _spec(
        GuardrailTripped, {"analyst", "api"}, {"launcher", "orchestrator"}, True, "Auto-pause. -> ANALYZING"
    ),
    "results.update": _spec(ResultsUpdate, {"analyst"}, {"orchestrator", "dashboard"}, False, "Current numbers."),
    "experiment.concluded": _spec(
        ExperimentConcluded, {"analyst"}, {"orchestrator", "librarian"}, True, "-> COMPLETED"
    ),
    "comparison.recorded": _spec(
        ComparisonRecorded, {"visitor"}, {"orchestrator"}, True, "AI visitors compared the original and the change."
    ),
    "change.shipped": _spec(
        ChangeShipped, {"launcher"}, {"orchestrator"}, True, "Demo only: the winner is applied to the demo store."
    ),
    "learning.saved": _spec(LearningSaved, {"librarian"}, {"orchestrator"}, True, "-> LEARNING_SAVED"),
    "project.cancelled": _spec(ProjectCancelled, {"api"}, {"orchestrator"}, True, "-> CANCELLED"),
    "project.resumed": _spec(ProjectResumed, {"api"}, {"orchestrator"}, True, "FAILED -> last good state"),
    "session.recorded": _spec(SessionRecorded, {"visitor"}, {"orchestrator"}, False, "A simulated visitor finished."),
}

EventType = Literal[
    "project.created",
    "task.assigned",
    "task.completed",
    "task.failed",
    "site.crawled",
    "finding.proposed",
    "finding.verified",
    "finding.rejected",
    "hypothesis.proposed",
    "variant.built",
    "qa.passed",
    "qa.failed",
    "question.asked",
    "question.answered",
    "decision.recorded",
    "approval.requested",
    "approval.granted",
    "fix.requested",
    "approval.denied",
    "experiment.published",
    "guardrail.tripped",
    "results.update",
    "experiment.concluded",
    "comparison.recorded",
    "change.shipped",
    "learning.saved",
    "project.cancelled",
    "project.resumed",
    "session.recorded",
]


class Envelope(BaseModel):
    """One message on the bus. ``id`` doubles as the idempotency key for at-least-once delivery."""

    model_config = ConfigDict(extra="forbid")

    id: Ref = Field(default_factory=lambda: f"msg_{uuid.uuid4().hex}")
    schema_version: Literal[1] = SCHEMA_VERSION
    type: EventType
    producer: Actor
    #: None means every consumer of this type.
    to: Actor | None = None
    project_id: Ref
    #: The task attempt this message belongs to. Late messages from older attempts are ignored.
    task_id: Ref | None = None
    #: Ties a whole thread together, e.g. the finding or hypothesis ID.
    correlation_id: Ref
    payload: dict[str, Any]
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @model_validator(mode="after")
    def _matches_catalog(self) -> Envelope:
        spec = CATALOG[self.type]
        if self.producer not in spec.producers:
            raise ValueError(f"{self.producer} may not emit {self.type}")
        if self.to is not None and self.to not in spec.consumers:
            raise ValueError(f"{self.type} can't be addressed to {self.to}")
        # Validate, and store the normalized payload.
        self.payload = spec.payload.model_validate(self.payload).model_dump(mode="json")
        return self

    def typed_payload(self) -> _Payload:
        return CATALOG[self.type].payload.model_validate(self.payload)
