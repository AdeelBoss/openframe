"""The Orchestrator: the project state machine.

Code, not an LLM, decides which agent runs next, what it receives, task order, deadlines, retries,
limits and budgets. A project's state lives in Postgres and changes only here, inside the same
transaction that records the triggering message as processed and writes the outgoing messages to
the outbox.

Reliability rules
- A result is applied only if the project is in the state that expects it and the message belongs to
  the project's current task. Late or duplicate results from older attempts are ignored and counted.
- Every task has a deadline. ``sweep`` times out late tasks; a timed-out or retryable failure is
  retried with the same input, at most ``MAX_ATTEMPTS`` times in all, then the project goes to FAILED
  with the reason and its last good state. A user can resume a FAILED project from that state.
- A task for an agent that isn't running yet parks the project with a recorded reason.
- Cancelling pauses a live experiment first. Nothing is ever approved automatically.

States (see the blueprint's diagram):
CREATED -> SCANNING -> AUDITING -> VALIDATING_FINDINGS -> STRATEGY -> BUILDING -> QA
  -> AWAITING_APPROVAL -> APPROVED -> PUBLISHED -> EXPERIMENT_RUNNING -> (ANALYZING) -> COMPLETED
  -> LEARNING_SAVED; plus REVISION (QA failed, transient), NOTHING_TO_TEST, FAILED, CANCELLED.

An analysis (the "paste a URL" page) stops at REPORT_READY and never publishes. On the demo store only,
a user may approve its previewed change: AI visitors try the same tasks on the original page and on the
page with the change (COMPARING); if the change helped, it is applied to the demo store's files
(SHIPPING), so a new analysis can show whether the page scores better.
REPORT_READY -> COMPARING -> (SHIPPING) -> COMPLETED -> LEARNING_SAVED
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from openframe.db import Project, Task, Thread
from openframe.schemas.events import (
    MAX_OPEN_THREADS_PER_ROUND,
    MAX_ROUNDS_PER_THREAD,
    TASK_AGENTS,
    Envelope,
)

log = logging.getLogger("openframe.orchestrator")

TERMINAL = frozenset({"LEARNING_SAVED", "REPORT_READY", "NOTHING_TO_TEST", "FAILED", "CANCELLED"})
MAX_ATTEMPTS = 3
MAX_TASKS_PER_PROJECT = 60
MAX_HYPOTHESES_PER_ROUND = 3
MAX_REVISIONS = 2
APPROVAL_EXPIRY = timedelta(days=14)
DEADLINES = {
    "scan": timedelta(seconds=90),
    "visit": timedelta(seconds=420),
    "audit": timedelta(seconds=180),
    "answer": timedelta(seconds=120),
    "strategize": timedelta(seconds=120),
    "build": timedelta(seconds=240),
    "qa": timedelta(seconds=420),
    "publish": timedelta(seconds=60),
    "compare": timedelta(seconds=600),
    "ship": timedelta(seconds=120),
    "analyze": timedelta(days=30),
    "learn": timedelta(seconds=120),
}
#: Results that must come from the project's current task.
TASK_BOUND = frozenset(
    {
        "task.completed",
        "task.failed",
        "site.crawled",
        "session.recorded",
        "finding.proposed",
        "finding.verified",
        "finding.rejected",
        "hypothesis.proposed",
        "question.asked",
        "question.answered",
        "variant.built",
        "qa.passed",
        "qa.failed",
        "experiment.published",
        "results.update",
        "experiment.concluded",
        "comparison.recorded",
        "change.shipped",
        "learning.saved",
    }
)


def now() -> datetime:
    return datetime.now(UTC)


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


class Orchestrator:
    def __init__(
        self,
        available_agents: set[str],
        *,
        pause_experiment: Callable[[str, str], None] | None = None,
        deadlines: dict[str, timedelta] | None = None,
    ) -> None:
        self.available = set(available_agents)
        self.pause_experiment = pause_experiment
        self.deadlines = {**DEADLINES, **(deadlines or {})}

    # ---- entry points ---------------------------------------------------------------------------

    def handle(self, s: Session, env: Envelope) -> list[Envelope]:
        """Applies one incoming event. Runs inside the inbox transaction."""
        out: list[Envelope] = []
        if env.type == "project.created":
            return self._create(s, env)
        project = s.get(Project, env.project_id, with_for_update=True)
        if project is None:
            log.warning("event %s for unknown project %s", env.type, env.project_id)
            return out
        if env.type in TASK_BOUND and env.task_id != project.current_task_id:
            self._count(project, "ignored_stale")
            return out
        reopens = env.type == "project.resumed" or (
            env.type in ("approval.granted", "fix.requested") and project.state == "REPORT_READY"
        )
        if project.state in TERMINAL and not reopens:
            self._count(project, "ignored_terminal")
            return out
        handler = getattr(self, "_on_" + env.type.replace(".", "_"), None)
        if handler is None:
            self._count(project, "ignored_unhandled")
            return out
        handler(s, project, env, out)
        project.updated_at = now()
        flag_modified(project, "data")
        return out

    def sweep(self, s: Session) -> list[Envelope]:
        """Times out late tasks and expires old approval requests. Run periodically."""
        out: list[Envelope] = []
        late = s.scalars(
            select(Task).where(Task.status == "running", Task.deadline_at < now()).with_for_update(skip_locked=True)
        ).all()
        for task in late:
            task.status, task.finished_at, task.error = "timed_out", now(), "deadline passed"
            project = s.get(Project, task.project_id, with_for_update=True)
            if project and project.current_task_id == task.id and project.state not in TERMINAL:
                self._retry_or_fail(s, project, task, "timeout", f"{task.kind} task timed out", True, [], out)
                flag_modified(project, "data")
        waiting = s.scalars(
            select(Project)
            .where(Project.state == "AWAITING_APPROVAL", Project.state_entered_at < now() - APPROVAL_EXPIRY)
            .with_for_update(skip_locked=True)
        ).all()
        for project in waiting:
            self._state(project, "CANCELLED")
            out.append(
                self._decision(project, project.id, "Cancelled", "The approval request expired after 14 days.", [])
            )
        return out

    # ---- helpers --------------------------------------------------------------------------------

    def _create(self, s: Session, env: Envelope) -> list[Envelope]:
        if s.get(Project, env.project_id) is not None:
            return []
        p = env.payload
        project = Project(
            id=env.project_id,
            site_id=p["site_id"],
            start_url=p["start_url"],
            goal_metric=p["goal_metric"],
            state="CREATED",
            data={
                "constraints": p.get("constraints", []),
                "mode": p.get("mode", "real"),
                "purpose": p.get("purpose", "experiment"),
                "goal": p.get("goal"),
                "simulation": p.get("simulation"),
                "visitors": p.get("visitors", 0),
                "visitor_goal": p.get("visitor_goal"),
                "sessions": [],
                "results": None,
                "snapshot_id": None,
                "findings": {},
                "audit_round": 1,
                "hypotheses": {},
                "chosen": None,
                "dropped_hypotheses": 0,
                "variants": {},
                "revision": 0,
                "experiment_id": None,
                "outcome": None,
                "lesson_id": None,
                "tasks_used": 0,
                "questions": 0,
                "waiting_for": None,
            },
            state_entered_at=now(),
        )
        s.add(project)
        s.flush()
        out: list[Envelope] = []
        self._dispatch(s, project, "SCANNING", "scan", [], out)
        return out

    def _env(
        self,
        project: Project,
        type_: str,
        payload: dict[str, Any],
        *,
        to: str | None,
        task_id: str | None = None,
        correlation: str | None = None,
    ) -> Envelope:
        return Envelope.model_validate(
            {
                "type": type_,
                "producer": "orchestrator",
                "to": to,
                "project_id": project.id,
                "task_id": task_id,
                "correlation_id": correlation or project.id,
                "payload": payload,
            }
        )

    def _decision(
        self,
        project: Project,
        subject: str,
        decision: str,
        reason: str,
        message_ids: list[str],
        changes_state: bool = True,
    ) -> Envelope:
        return self._env(
            project,
            "decision.recorded",
            {
                "subject_ref": subject,
                "decision": decision,
                "reason": reason,
                "message_ids": message_ids or [project.id],
                "changes_state": changes_state,
            },
            to=None,
            correlation=subject,
        )

    def _state(self, project: Project, state: str) -> None:
        if project.state != state:
            project.state = state
            project.state_entered_at = now()

    def _count(self, project: Project, key: str) -> None:
        project.data[key] = project.data.get(key, 0) + 1
        flag_modified(project, "data")

    def _finish_current(self, s: Session, project: Project, status: str) -> Task | None:
        if not project.current_task_id:
            return None
        task = s.get(Task, project.current_task_id)
        if task and task.status == "running":
            task.status, task.finished_at = status, now()
        return task

    def _dispatch(
        self,
        s: Session,
        project: Project,
        state: str,
        kind: str,
        input_refs: list[str],
        out: list[Envelope],
        *,
        agent: str | None = None,
        attempt: int = 1,
    ) -> None:
        """Moves to ``state`` and gives the task for it to the right agent."""
        self._finish_current(s, project, "superseded")
        self._state(project, state)
        agent = agent or TASK_AGENTS[kind]
        if project.data["tasks_used"] >= MAX_TASKS_PER_PROJECT:
            self._fail(project, "budget: too many tasks for one project", out)
            return
        if agent not in self.available:
            project.current_task_id = None
            project.data["waiting_for"] = agent
            out.append(
                self._decision(
                    project,
                    project.id,
                    f"Waiting for {agent}",
                    f"The {kind} task needs the {agent} agent, which is not running yet.",
                    [],
                )
            )
            return
        project.data["waiting_for"] = None
        project.data["tasks_used"] += 1
        task = Task(
            id=new_id("task"),
            project_id=project.id,
            kind=kind,
            agent=agent,
            status="running",
            attempt=attempt,
            input_refs=input_refs,
            deadline_at=now() + self.deadlines[kind],
        )
        s.add(task)
        project.current_task_id = task.id
        out.append(
            self._env(
                project,
                "task.assigned",
                {
                    "kind": kind,
                    "input_refs": input_refs,
                    "attempt": attempt,
                    "deadline_at": task.deadline_at.isoformat(),
                },
                to=agent,
                task_id=task.id,
            )
        )

    def _fail(self, project: Project, reason: str, out: list[Envelope]) -> None:
        if project.state not in TERMINAL:
            project.last_good_state = project.state
        project.failure_reason = reason
        project.current_task_id = None
        self._state(project, "FAILED")
        out.append(self._decision(project, project.id, "Failed", reason, []))

    def _retry_or_fail(
        self,
        s: Session,
        project: Project,
        task: Task,
        kind: str,
        detail: str,
        retryable: bool,
        message_ids: list[str],
        out: list[Envelope],
    ) -> None:
        if task.kind == "ship" and project.state == "SHIPPING":
            # The test result stands; only applying it to the demo store failed. Save the lesson anyway.
            out.append(
                self._decision(
                    project, task.id, "Could not apply the change to the demo store", f"{kind}: {detail}", message_ids
                )
            )
            self._dispatch(s, project, "COMPLETED", "learn", [self._lesson_ref(project)], out)
            return
        if task.kind == "compare" and project.state == "COMPARING":
            # Nothing was applied; the report stands and the change can be approved again. No retry here:
            # each attempt pays for every AI visitor again.
            project.current_task_id = None
            self._state(project, "REPORT_READY")
            out.append(
                self._decision(
                    project, task.id, "The AI comparison stopped; nothing was changed", f"{kind}: {detail}", message_ids
                )
            )
            return
        if task.kind == "visit" and project.state == "VISITING":
            # Simulated visitors are an extra, not a requirement: audit without them (or with the sessions
            # already recorded) instead of failing. No retry: it would pay for every visitor again.
            out.append(
                self._decision(
                    project,
                    task.id,
                    "Simulated visitors stopped; auditing without them",
                    f"{kind}: {detail}",
                    message_ids,
                    False,
                )
            )
            self._dispatch(s, project, "AUDITING", "audit", [project.data["snapshot_id"]], out)
            return
        if retryable and task.attempt < MAX_ATTEMPTS:
            out.append(
                self._decision(
                    project,
                    task.id,
                    f"Retry {task.kind} (attempt {task.attempt + 1})",
                    f"{kind}: {detail}",
                    message_ids,
                    False,
                )
            )
            self._dispatch(
                s,
                project,
                project.state,
                task.kind,
                list(task.input_refs),
                out,
                agent=task.agent,
                attempt=task.attempt + 1,
            )
        elif project.data.get("purpose") == "analysis" and task.kind in ("build", "qa"):
            # The findings, score and test ideas are done and verified; only the preview is missing.
            # An analysis still ends with its report, saying so, instead of failing as a whole.
            project.current_task_id = None
            self._state(project, "REPORT_READY")
            out.append(
                self._decision(
                    project,
                    project.id,
                    "Report ready without a clean preview",
                    f"The {'Builder' if task.kind == 'build' else 'QA Guard'} could not finish ({kind}): {detail}",
                    message_ids,
                )
            )
        else:
            why = "no attempts left" if retryable else "not retryable"
            self._fail(project, f"{task.kind} failed ({kind}, {why}): {detail}", out)

    def _redispatch(self, s: Session, project: Project, state: str, out: list[Envelope]) -> None:
        """Starts the work for ``state`` again (resume, or an agent that became available)."""
        d = project.data
        if state in ("CREATED", "SCANNING"):
            self._dispatch(s, project, "SCANNING", "scan", [], out)
        elif state == "VISITING":
            self._dispatch(s, project, "VISITING", "visit", [d["snapshot_id"]], out)
        elif state in ("AUDITING", "VALIDATING_FINDINGS"):
            pending = (
                [f for f, v in d["findings"].items() if v["status"] == "rejected"] if d["audit_round"] == 2 else []
            )
            self._dispatch(s, project, "AUDITING", "audit", [d["snapshot_id"], *pending], out)
        elif state == "STRATEGY":
            self._dispatch(s, project, "STRATEGY", "strategize", [d["snapshot_id"]], out)
        elif state in ("BUILDING", "REVISION"):
            self._dispatch(s, project, "BUILDING", "build", [d["chosen"]], out)
        elif state == "QA":
            self._dispatch(s, project, "QA", "qa", self._current_variants(project), out)
        elif state == "AWAITING_APPROVAL":
            self._state(project, "AWAITING_APPROVAL")
        elif state == "APPROVED":
            self._dispatch(s, project, "APPROVED", "publish", self._current_variants(project), out)
        elif state in ("PUBLISHED", "EXPERIMENT_RUNNING", "ANALYZING"):
            self._dispatch(s, project, state, "analyze", [d["experiment_id"]], out)
        elif state == "COMPARING":
            self._dispatch(s, project, "COMPARING", "compare", [d["comparison_variant"]], out)
        elif state == "SHIPPING":
            self._dispatch(s, project, "SHIPPING", "ship", [d["comparison_variant"]], out)
        elif state == "COMPLETED":
            self._dispatch(s, project, "COMPLETED", "learn", [self._lesson_ref(project)], out)

    def _after_scan(self, s: Session, project: Project, out: list[Envelope]) -> None:
        """Simulated visitors walk the site first, when asked for and running; then the audit."""
        d = project.data
        if d.get("visitors", 0) > 0 and "visitor" in self.available:
            self._dispatch(s, project, "VISITING", "visit", [d["snapshot_id"]], out)
            return
        if d.get("visitors", 0) > 0:
            out.append(
                self._decision(
                    project, project.id, "Simulated visitors skipped", "The visitor agent is not running.", [], False
                )
            )
        self._dispatch(s, project, "AUDITING", "audit", [d["snapshot_id"]], out)

    def _current_variants(self, project: Project) -> list[str]:
        d = project.data
        return [
            v
            for v, info in d["variants"].items()
            if info["hypothesis"] == d["chosen"] and info["revision"] == d["revision"]
        ]

    def _next_hypothesis(self, s: Session, project: Project, out: list[Envelope], reason: str) -> None:
        """Drops the chosen hypothesis and builds the next best one, or ends the round."""
        d = project.data
        if d["chosen"]:
            d["hypotheses"][d["chosen"]]["status"] = "dropped"
            d["dropped_hypotheses"] += 1
            out.append(self._decision(project, d["chosen"], "Hypothesis dropped", reason, []))
        d["chosen"], d["revision"] = None, 0
        candidates = sorted(
            (h for h in d["hypotheses"].values() if h["status"] == "proposed"),
            key=lambda h: h["ice"]["impact"] * h["ice"]["confidence"] * h["ice"]["ease"],
            reverse=True,
        )
        if d["dropped_hypotheses"] >= MAX_HYPOTHESES_PER_ROUND or not candidates:
            self._finish_current(s, project, "completed")
            project.current_task_id = None
            self._state(project, "NOTHING_TO_TEST")
            out.append(
                self._decision(project, project.id, "Nothing to test this round", "No hypothesis is left to build.", [])
            )
            return
        chosen = candidates[0]
        chosen["status"] = "chosen"
        d["chosen"] = chosen["hypothesis_id"]
        ice = chosen["ice"]
        out.append(
            self._decision(
                project,
                chosen["hypothesis_id"],
                f"Build {chosen['hypothesis_id']}",
                f"Highest ICE score ({ice['impact']}x{ice['confidence']}x{ice['ease']}) among {len(candidates)} hypotheses.",
                [chosen["message_id"]],
            )
        )
        self._dispatch(s, project, "BUILDING", "build", [chosen["hypothesis_id"]], out)

    def _check_validation(self, s: Session, project: Project, out: list[Envelope]) -> None:
        d = project.data
        if project.state != "VALIDATING_FINDINGS" or any(f["status"] == "proposed" for f in d["findings"].values()):
            return
        rejected = [fid for fid, f in d["findings"].items() if f["status"] == "rejected"]
        if rejected and d["audit_round"] == 1:
            d["audit_round"] = 2
            out.append(
                self._decision(
                    project,
                    project.id,
                    "Send rejected findings back to the Auditor",
                    f"{len(rejected)} finding(s) failed validation; one revision is allowed.",
                    [],
                )
            )
            self._dispatch(s, project, "AUDITING", "audit", [d["snapshot_id"], *rejected], out)
            return
        for fid in rejected:
            d["findings"][fid]["status"] = "dropped"
        verified = [fid for fid, f in d["findings"].items() if f["status"] == "verified"]
        if not verified:
            self._finish_current(s, project, "completed")
            project.current_task_id = None
            self._state(project, "NOTHING_TO_TEST")
            out.append(self._decision(project, project.id, "Nothing to test", "No finding survived validation.", []))
            return
        self._dispatch(s, project, "STRATEGY", "strategize", [d["snapshot_id"]], out)

    # ---- event handlers -------------------------------------------------------------------------

    def _on_task_completed(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        kind, d = env.payload["kind"], project.data
        task = self._finish_current(s, project, "completed")
        if task is None or task.kind != kind:
            self._count(project, "ignored_unexpected")
            return
        state = project.state
        if kind == "scan" and state == "SCANNING":
            if not d["snapshot_id"]:
                self._retry_or_fail(
                    s, project, task, "invalid_output", "scan finished without site.crawled", True, [env.id], out
                )
                return
            self._after_scan(s, project, out)
        elif kind == "visit" and state == "VISITING":
            self._dispatch(s, project, "AUDITING", "audit", [d["snapshot_id"]], out)
        elif kind == "audit" and state == "AUDITING":
            if not d["findings"]:
                self._state(project, "NOTHING_TO_TEST")
                project.current_task_id = None
                out.append(
                    self._decision(
                        project, project.id, "Nothing to test", "The Auditor reported no findings.", [env.id]
                    )
                )
                return
            self._state(project, "VALIDATING_FINDINGS")
            self._check_validation(s, project, out)
        elif kind == "answer" and state == "STRATEGY":
            thread_id = task.input_refs[0]
            self._dispatch(s, project, "STRATEGY", "strategize", [d["snapshot_id"], thread_id], out)
        elif kind == "strategize" and state == "STRATEGY":
            self._next_hypothesis(s, project, out, "")
        elif kind == "build" and state == "BUILDING":
            variants = self._current_variants(project)
            if not variants:
                self._retry_or_fail(
                    s, project, task, "invalid_output", "build finished without variant.built", True, [env.id], out
                )
                return
            self._dispatch(s, project, "QA", "qa", variants, out)
        elif kind == "qa" and state == "QA":
            variants = self._current_variants(project)
            statuses = {d["variants"][v]["status"] for v in variants}
            if "passed" in statuses and d.get("purpose") == "analysis":
                # An analysis offers several designs: ready once one of them passed (the others stay visible).
                # An analysis ends here: a report and a previewed variant. Nothing is published.
                self._finish_current(s, project, "completed")
                project.current_task_id = None
                self._state(project, "REPORT_READY")
                out.append(
                    self._decision(
                        project,
                        project.id,
                        "Report ready",
                        "QA Guard passed the variant preview; nothing is published.",
                        [env.id],
                    )
                )
            elif statuses == {"passed"}:
                self._finish_current(s, project, "completed")
                project.current_task_id = None
                self._state(project, "AWAITING_APPROVAL")
                out.append(
                    self._env(
                        project,
                        "approval.requested",
                        {"variant_ids": variants, "preview_refs": variants, "evidence_chain": [d["chosen"]]},
                        to=None,
                    )
                )
            elif d["revision"] < d.get("revision_limit", MAX_REVISIONS):
                d["revision"] += 1
                self._state(project, "REVISION")
                out.append(
                    self._decision(
                        project,
                        d["chosen"],
                        f"Revision {d['revision']}",
                        "QA Guard rejected the variant; the Builder revises it.",
                        [env.id],
                    )
                )
                self._dispatch(s, project, "BUILDING", "build", [d["chosen"]], out)
            elif d.get("purpose") == "analysis":
                self._finish_current(s, project, "completed")
                project.current_task_id = None
                self._state(project, "REPORT_READY")
                out.append(
                    self._decision(
                        project,
                        project.id,
                        "Report ready without a clean preview",
                        f"QA Guard rejected the preview {MAX_REVISIONS + 1} times; the last attempt is shown.",
                        [env.id],
                    )
                )
            else:
                self._next_hypothesis(s, project, out, f"QA rejected it {MAX_REVISIONS + 1} times.")
        elif kind == "publish" and state == "APPROVED":
            if not d["experiment_id"]:
                self._retry_or_fail(
                    s,
                    project,
                    task,
                    "invalid_output",
                    "publish finished without experiment.published",
                    True,
                    [env.id],
                    out,
                )
                return
            self._state(project, "PUBLISHED")
            self._dispatch(s, project, "EXPERIMENT_RUNNING", "analyze", [d["experiment_id"]], out)
        elif kind == "analyze" and state in ("EXPERIMENT_RUNNING", "ANALYZING"):
            if not d["outcome"]:
                self._retry_or_fail(
                    s,
                    project,
                    task,
                    "invalid_output",
                    "analysis finished without experiment.concluded",
                    True,
                    [env.id],
                    out,
                )
                return
            self._dispatch(s, project, "COMPLETED", "learn", [d["experiment_id"]], out)
        elif kind == "compare" and state == "COMPARING":
            comparison = d.get("comparison")
            if not comparison:
                self._retry_or_fail(
                    s,
                    project,
                    task,
                    "invalid_output",
                    "compare finished without comparison.recorded",
                    True,
                    [env.id],
                    out,
                )
                return
            if comparison["outcome"] == "better":
                out.append(
                    self._decision(
                        project,
                        comparison["comparison_id"],
                        "Apply the change to the demo store",
                        f"It helped the AI visitors: {comparison['reason']}",
                        [env.id],
                    )
                )
                self._dispatch(s, project, "SHIPPING", "ship", [comparison["variant_id"]], out)
                return
            out.append(
                self._decision(
                    project,
                    comparison["comparison_id"],
                    "Nothing applied",
                    f"The change did not help the AI visitors: {comparison['reason']}",
                    [env.id],
                )
            )
            self._dispatch(s, project, "COMPLETED", "learn", [comparison["comparison_id"]], out)
        elif kind == "ship" and state == "SHIPPING":
            self._dispatch(s, project, "COMPLETED", "learn", [self._lesson_ref(project)], out)
        elif kind == "learn" and state == "COMPLETED":
            project.current_task_id = None
            self._state(project, "LEARNING_SAVED")
        else:
            self._count(project, "ignored_unexpected")

    def _on_task_failed(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        task = self._finish_current(s, project, "failed")
        if task is None:
            return
        p = env.payload
        task.error = p["detail"]
        self._retry_or_fail(s, project, task, p["error_kind"], p["detail"], p["retryable"], [env.id], out)

    def _on_session_recorded(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        if project.state == "VISITING" and env.payload["session_id"] not in project.data["sessions"]:
            project.data["sessions"].append(env.payload["session_id"])

    def _on_site_crawled(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        if project.state == "SCANNING":
            project.data["snapshot_id"] = env.payload["snapshot_id"]

    def _on_finding_proposed(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        if project.state not in ("AUDITING", "VALIDATING_FINDINGS"):
            return
        d = project.data
        fid = env.payload["finding"]["id"]
        known = d["findings"].get(fid)
        if d["audit_round"] == 1 and known is None:
            d["findings"][fid] = {"status": "proposed", "round": 1}
        elif d["audit_round"] == 2 and known is not None and known["status"] == "rejected" and known["round"] == 1:
            d["findings"][fid] = {"status": "proposed", "round": 2}  # a revision may only correct a rejected finding

    def _on_finding_verified(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        self._judged(s, project, env.payload["finding_id"], "verified", out)

    def _on_finding_rejected(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        self._judged(s, project, env.payload["finding_id"], "rejected", out)

    def _judged(self, s: Session, project: Project, fid: str, verdict: str, out: list[Envelope]) -> None:
        """Order-independent: a verdict may arrive before the proposal if a delivery was retried."""
        d = project.data
        finding = d["findings"].get(fid)
        if finding is None:
            if d["audit_round"] != 1:
                return  # a finding the revision was not allowed to add
            finding = d["findings"][fid] = {"status": "proposed", "round": 1}
        if finding["status"] != "proposed":
            return
        finding["status"] = "dropped" if verdict == "rejected" and finding["round"] == 2 else verdict
        self._check_validation(s, project, out)

    def _on_hypothesis_proposed(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        if project.state != "STRATEGY":
            return
        p, d = env.payload, project.data
        unverified = [f for f in p["finding_ids"] if d["findings"].get(f, {}).get("status") != "verified"]
        if unverified:
            out.append(
                self._decision(
                    project,
                    p["hypothesis_id"],
                    "Hypothesis refused",
                    f"It cites findings that were not verified: {', '.join(unverified)}.",
                    [env.id],
                    False,
                )
            )
            return
        d["hypotheses"][p["hypothesis_id"]] = {**p, "status": "proposed", "message_id": env.id}

    def _on_question_asked(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        p, d = env.payload, project.data
        if project.state != "STRATEGY":
            return
        thread = s.get(Thread, p["thread_id"], with_for_update=True)
        refusal = None
        if p["ask"] not in self.available:
            refusal = f"{p['ask']} is not running"
        elif thread is None and d["questions"] >= MAX_OPEN_THREADS_PER_ROUND:
            refusal = f"the round already has {MAX_OPEN_THREADS_PER_ROUND} questions"
        elif thread is not None and (thread.rounds >= MAX_ROUNDS_PER_THREAD or thread.answerer != p["ask"]):
            refusal = f"thread {thread.id} has used its {MAX_ROUNDS_PER_THREAD} rounds"
        elif p["round"] != (thread.rounds + 1 if thread else 1):
            refusal = f"round {p['round']} is out of order"
        if refusal:
            out.append(
                self._decision(
                    project,
                    p["thread_id"],
                    "Question refused",
                    f"{refusal}; the {env.producer} decides with what it has.",
                    [env.id],
                    False,
                )
            )
            return
        if thread is None:
            thread = Thread(
                id=p["thread_id"],
                project_id=project.id,
                kind=p["kind"],
                asker=env.producer,
                answerer=p["ask"],
                refs=p["refs"],
                rounds=0,
                status="open",
                exchanges=[],
            )
            s.add(thread)
            d["questions"] += 1
        thread.rounds += 1
        thread.status = "open"
        thread.exchanges = [
            *thread.exchanges,
            {"round": thread.rounds, "question": p["question"], "ask_message_id": env.id},
        ]
        self._dispatch(s, project, "STRATEGY", "answer", [thread.id], out, agent=p["ask"])

    def _on_question_answered(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        thread = s.get(Thread, env.payload["thread_id"], with_for_update=True)
        if thread is None or not thread.exchanges:
            return
        last = dict(thread.exchanges[-1])
        last.update({"answer": env.payload["answer"], "answer_message_id": env.id})
        thread.exchanges = [*thread.exchanges[:-1], last]
        thread.status = "answered"
        out.append(
            self._decision(
                project,
                thread.id,
                "Answer passed to the Strategist",
                f"{thread.answerer} answered the {thread.kind.replace('_', ' ')} question; the Strategist re-plans with it.",
                [last["ask_message_id"], env.id],
                False,
            )
        )

    def _on_variant_built(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        d, p = project.data, env.payload
        if project.state == "BUILDING" and p["hypothesis_id"] == d["chosen"]:
            d["variants"][p["variant_id"]] = {
                "hypothesis": p["hypothesis_id"],
                "finding_ids": p["finding_ids"],
                "revision": d["revision"],
                "status": "built",
            }

    def _on_qa_passed(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        if project.state == "QA" and env.payload["variant_id"] in project.data["variants"]:
            project.data["variants"][env.payload["variant_id"]]["status"] = "passed"

    def _on_qa_failed(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        if project.state == "QA" and env.payload["variant_id"] in project.data["variants"]:
            project.data["variants"][env.payload["variant_id"]].update(status="failed", reasons=env.payload["reasons"])

    def _on_approval_granted(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        if project.state == "REPORT_READY":
            self._approve_demo_test(s, project, env, out)
            return
        if project.state != "AWAITING_APPROVAL":
            return
        if set(env.payload["variant_ids"]) != set(self._current_variants(project)):
            out.append(
                self._decision(
                    project,
                    project.id,
                    "Approval refused",
                    "It names variants other than the ones awaiting approval.",
                    [env.id],
                    False,
                )
            )
            return
        self._state(project, "APPROVED")
        out.append(
            self._decision(project, project.id, "Approved", f"Approved by {env.payload['decided_by']}.", [env.id])
        )
        self._dispatch(s, project, "APPROVED", "publish", self._current_variants(project), out)

    def _lesson_ref(self, project: Project) -> str:
        d = project.data
        return d.get("experiment_id") or (d.get("comparison") or {}).get("comparison_id") or project.id

    def _approve_demo_test(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        """An analysis of the demo store whose preview passed QA: AI visitors compare the original page
        with the changed one, and the change is applied to the demo store if it helped. (The API allows
        this for the demo store only.)"""
        d = project.data
        # The person may approve any fix that passed QA: it becomes the chosen one.
        (wanted,) = env.payload["variant_ids"][:1] or [""]
        info = d["variants"].get(wanted)
        if info and info["status"] == "passed" and d.get("purpose") == "analysis" and not d.get("comparison"):
            if d["chosen"] != info["hypothesis"] and d["chosen"] and d["hypotheses"][d["chosen"]]["status"] == "chosen":
                d["hypotheses"][d["chosen"]]["status"] = "proposed"
            d["chosen"], d["revision"] = info["hypothesis"], info["revision"]
            d["hypotheses"][d["chosen"]]["status"] = "chosen"
        current = self._current_variants(project)
        passed = [v for v in current if d["variants"][v]["status"] == "passed"]
        if d.get("purpose") != "analysis" or d.get("comparison") or not passed or wanted not in passed:
            out.append(
                self._decision(
                    project,
                    project.id,
                    "Approval refused",
                    "Only a previewed change that passed QA, on an analysis not tested yet, can be approved.",
                    [env.id],
                    False,
                )
            )
            return
        d["comparison_variant"] = wanted
        out.append(
            self._decision(
                project,
                project.id,
                "Approved for an AI comparison",
                f"Approved by {env.payload['decided_by']}. AI visitors try the same tasks on the original page and on "
                "the page with the change; if it helps them, it is applied to the demo store.",
                [env.id],
            )
        )
        self._dispatch(s, project, "COMPARING", "compare", [wanted], out)

    def _on_fix_requested(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        """After the report: build another suggested fix, or adjust one. QA Guard checks the result as
        always; the analysis then returns to REPORT_READY with that fix ready (or explains why not)."""
        d, p = project.data, env.payload
        hypothesis = d["hypotheses"].get(p["hypothesis_id"])
        if (
            project.state != "REPORT_READY"
            or d.get("purpose") != "analysis"
            or d.get("comparison")
            or hypothesis is None
        ):
            out.append(
                self._decision(
                    project,
                    project.id,
                    "Fix request refused",
                    "Only a finished analysis that has not been approved can build or adjust its fixes.",
                    [env.id],
                    False,
                )
            )
            return
        if (
            d["chosen"]
            and d["chosen"] != hypothesis["hypothesis_id"]
            and d["hypotheses"][d["chosen"]]["status"] == "chosen"
        ):
            d["hypotheses"][d["chosen"]]["status"] = "proposed"
        hypothesis["status"] = "chosen"
        d["chosen"] = hypothesis["hypothesis_id"]
        built = [v["revision"] for v in d["variants"].values() if v["hypothesis"] == d["chosen"]]
        d["revision"] = max(built) + 1 if built else 0
        d["revision_limit"] = d["revision"] + MAX_REVISIONS
        adjusting = bool(p.get("instructions") or p.get("edits"))
        d["fix_request"] = (
            {
                "hypothesis_id": d["chosen"],
                "revision": d["revision"],
                "instructions": p.get("instructions", ""),
                "edits": p.get("edits", []),
                "variant_id": p.get("variant_id"),
            }
            if adjusting and built
            else None
        )
        out.append(
            self._decision(
                project,
                d["chosen"],
                "Adjusting the fix" if d["fix_request"] else "Building another fix",
                (p.get("instructions") or f"{len(p.get('edits', []))} text edit(s)")
                if d["fix_request"]
                else hypothesis["statement"],
                [env.id],
            )
        )
        self._dispatch(s, project, "BUILDING", "build", [d["chosen"]], out)

    def _on_comparison_recorded(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        if project.state == "COMPARING":
            project.data["comparison"] = dict(env.payload)

    def _on_change_shipped(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        if project.state == "SHIPPING":
            project.data["shipped"] = {
                "variant_id": env.payload["variant_id"],
                "change_id": env.payload["change_id"],
                "path": env.payload["path"],
                "at": now().isoformat(),
            }

    def _on_approval_denied(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        if project.state == "AWAITING_APPROVAL":
            self._state(project, "STRATEGY")
            self._next_hypothesis(
                s, project, out, f"Declined by {env.payload['decided_by']}. {env.payload.get('note', '')}".strip()
            )

    def _on_experiment_published(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        if project.state == "APPROVED":
            project.data["experiment_id"] = env.payload["experiment_id"]

    def _on_guardrail_tripped(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        if project.state != "EXPERIMENT_RUNNING":
            return
        p = env.payload
        if self.pause_experiment:
            self.pause_experiment(project.site_id, p["experiment_id"])
        self._state(project, "ANALYZING")
        out.append(
            self._decision(
                project,
                p["experiment_id"],
                "Experiment paused",
                f"Guardrail {p['rule']}: {p['value']:g} against a limit of {p['threshold']:g}.",
                [env.id],
            )
        )

    def _on_results_update(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        if project.state in ("EXPERIMENT_RUNNING", "ANALYZING"):
            p = env.payload
            project.data["results"] = {
                k: p[k] for k in ("mode", "per_variant", "p_beat_control", "lift", "allocation", "srm_ok", "decision")
            }
            project.data["results"]["epochs"] = len(p["per_epoch"])

    def _on_experiment_concluded(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        if project.state in ("EXPERIMENT_RUNNING", "ANALYZING"):
            project.data["outcome"] = env.payload["outcome"]

    def _on_learning_saved(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        if project.state == "COMPLETED":
            project.data["lesson_id"] = env.payload["lesson_id"]

    def _on_project_cancelled(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        d = project.data
        if (
            d["experiment_id"]
            and project.state in ("PUBLISHED", "EXPERIMENT_RUNNING", "ANALYZING")
            and self.pause_experiment
        ):
            self.pause_experiment(project.site_id, d["experiment_id"])
            out.append(
                self._decision(project, d["experiment_id"], "Experiment paused", "The project was cancelled.", [env.id])
            )
        self._finish_current(s, project, "superseded")
        project.current_task_id = None
        self._state(project, "CANCELLED")
        out.append(self._decision(project, project.id, "Cancelled", env.payload["reason"], [env.id]))

    def _on_project_resumed(self, s: Session, project: Project, env: Envelope, out: list[Envelope]) -> None:
        if project.state == "FAILED" and project.last_good_state:
            state, project.failure_reason = project.last_good_state, None
            out.append(
                self._decision(
                    project,
                    project.id,
                    f"Resumed at {state}",
                    env.payload.get("note") or "Resumed by a user.",
                    [env.id],
                )
            )
            self._redispatch(s, project, state, out)
        elif project.data.get("waiting_for") and project.state not in TERMINAL:
            self._redispatch(s, project, project.state, out)
