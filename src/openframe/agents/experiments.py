"""Launcher, Analyst (with the simulator) and Librarian. All three are code, not models: publishing,
statistics and record-keeping must be predictable and explainable.

Launcher   publishes the approved variants as an experiment with a fixed, even split. On the demo store
           only, it also applies a change that helped: as an applied change, which the snippet already
           on the store's pages applies for every visitor. The store's own files are never touched.
Analyst    reads the counts per allocation epoch, runs the Bayesian analysis, publishes results
           updates, trips guardrails (error rate, sample ratio mismatch) and concludes when a stopping
           rule is met. Adaptive allocation is used only where enabled (by default: simulation).
Simulator  generates visitors for simulation experiments only, so a demo can run in minutes. Its
           traffic can never reach a real experiment (the store refuses it).
Librarian  turns the outcome into a lesson; simulated lessons are labeled and never used as evidence.
           (So are lessons from an AI-visitor comparison of a demo change: AI behavior, not people.)
"""

from __future__ import annotations

import asyncio
import os
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlsplit

import numpy as np
from sqlalchemy import select

from openframe.agents.runtime import AgentError, TaskContext, parked
from openframe.db import ExperimentRow, FindingRow, Lesson, MessageRow, Project, VariantRow
from openframe.schemas.events import Envelope
from openframe.stats import Rules, analyze
from openframe.store import CollectedEvent, Store, StoreError, analysis_input, insert_simulated_events


def _project(store: Store, project_id: str) -> Project:
    with store.sessions() as s:
        project = s.get(Project, project_id)
        if project is None:
            raise AgentError("tool_error", f"unknown project {project_id}", retryable=False)
        s.expunge(project)
        return project


def demo_hosts() -> frozenset[str]:
    """Hosts OpenFrame may change: the demo store only (OPENFRAME_DEMO_HOSTS, default "demo")."""
    return frozenset(
        h.strip().lower() for h in (os.environ.get("OPENFRAME_DEMO_HOSTS") or "demo").split(",") if h.strip()
    )


def is_demo_url(url: str) -> bool:
    return (urlsplit(url).hostname or "").lower() in demo_hosts()


def demo_site_id() -> str:
    """The site id on the demo store's snippet tag (data-site), OPENFRAME_DEMO_SITE_ID, default "demo"."""
    return os.environ.get("OPENFRAME_DEMO_SITE_ID") or "demo"


@dataclass
class LauncherAgent:
    store: Store
    actor: str = "launcher"

    async def perform(self, ctx: TaskContext) -> list[Envelope]:
        if ctx.kind == "ship":
            return await self._ship(ctx)
        project = _project(self.store, ctx.project_id)
        d = project.data
        goal = d.get("goal")
        if not goal:
            raise AgentError("tool_error", "the project has no goal to measure", retryable=False)
        with self.store.sessions() as s:
            rows = s.scalars(select(VariantRow).where(VariantRow.id.in_(ctx.input_refs))).all()
            variants = [(v.id, list(v.ops), list(v.finding_ids)) for v in rows if v.status == "passed"]
        if len(variants) != len(ctx.input_refs):
            raise AgentError(
                "tool_error", "only variants that passed QA and were approved can be published", retryable=False
            )
        share = round(100 / (len(variants) + 1), 3)
        experiment_id = f"exp_{secrets.token_hex(5)}"
        definition = {
            "id": experiment_id,
            "name": d["hypotheses"][d["chosen"]]["statement"][:200],
            "mode": d.get("mode", "real"),
            "status": "live",
            "pages": [urlsplit(project.start_url).path or "/"],
            "finding_id": variants[0][2][0],
            "variants": [{"id": "control", "weight": share, "ops": []}]
            + [{"id": vid, "weight": share, "ops": ops} for vid, ops, _ in variants],
            "goals": [goal],
            "primary_goal": goal["id"],
        }
        row = self.store.save_experiment(project.site_id, definition)
        ctx.result_refs, ctx.summary = (
            [experiment_id],
            f"{definition['mode']} experiment, even split across {len(variants) + 1} arms",
        )
        return [
            ctx.emit(
                "experiment.published",
                {"experiment_id": experiment_id, "mode": row.mode, "config_version": row.version, "epoch": row.epoch},
                correlation=experiment_id,
            )
        ]

    async def _ship(self, ctx: TaskContext) -> list[Envelope]:
        """Applies an approved change to the demo store the way OpenFrame changes any site: through its
        snippet, for every visitor on that page. The store's own files are never touched."""
        project = _project(self.store, ctx.project_id)
        url = project.start_url
        if not is_demo_url(url):
            raise AgentError("tool_error", "only the demo store can be changed", retryable=False)
        (variant_id,) = ctx.input_refs
        with self.store.sessions() as s:
            variant = s.get(VariantRow, variant_id)
            ops = list(variant.ops) if variant and variant.status == "passed" else None
            summary = variant.summary if variant else ""
        if not ops:
            raise AgentError("tool_error", "only a change that passed QA can be applied", retryable=False)
        page = urlsplit(url).path or "/"
        try:
            change_id = self.store.apply_change(
                site_id=demo_site_id(),
                pages=[page],
                ops=ops,
                variant_id=variant_id,
                project_id=project.id,
                summary=summary,
            )
        except StoreError as exc:
            raise AgentError("tool_error", f"could not apply the change: {exc}", retryable=False) from exc
        ctx.result_refs, ctx.summary = [change_id], f"applied {len(ops)} change(s) to {page} through the snippet"
        return [
            ctx.emit(
                "change.shipped",
                {"variant_id": variant_id, "change_id": change_id, "page_url": url, "path": page},
                correlation=variant_id,
            )
        ]


@dataclass
class Simulator:
    """Generated visitors with known conversion rates, for simulation experiments only."""

    store: Store
    seed: int | None = None
    rng: np.random.Generator = field(init=False)

    def __post_init__(self) -> None:
        self.rng = np.random.default_rng(self.seed)

    def run_tick(self, site_id: str, experiment_id: str, spec: dict, tick: int) -> int:
        with self.store.sessions() as s:
            row = s.get(ExperimentRow, (site_id, experiment_id))
            if row is None or row.mode != "simulation" or row.status != "live":
                return 0
            definition, version, epoch = row.definition, row.version, row.epoch
        variants = [v["id"] for v in definition["variants"]]
        weights = np.array([v["weight"] for v in definition["variants"]], dtype=float)
        weights = weights / weights.sum()
        lifts = [0.0, *spec.get("lifts", [0.15])]
        base = float(spec.get("baseline_rate", 0.10))
        # Optional "busy periods": every other block of ticks converts better for every arm alike.
        period = 1 + float(spec.get("drift", 0.0)) * ((tick // 10) % 2)
        rates = [min(0.95, base * period * (1 + (lifts[i] if i < len(lifts) else 0.0))) for i in range(len(variants))]
        goal = definition["primary_goal"]
        n = int(spec.get("visitors_per_tick", 200))
        picks = self.rng.choice(len(variants), size=n, p=weights)
        now = int(datetime.now(UTC).timestamp() * 1000)
        events = []
        for i in picks:
            vid = f"sim-{secrets.token_hex(8)}"
            variant = variants[i]
            events.append(
                (
                    vid,
                    CollectedEvent(
                        type="exposure",
                        exp=experiment_id,
                        variant=variant,
                        cv=version,
                        ep=epoch,
                        p=float(weights[i]),
                        ts=now,
                    ),
                )
            )
            if self.rng.random() < rates[i]:
                events.append(
                    (
                        vid,
                        CollectedEvent(type="goal", exp=experiment_id, variant=variant, goal=goal, cv=version, ts=now),
                    )
                )
        return insert_simulated_events(self.store, site_id, experiment_id, events)


@dataclass
class AnalystAgent:
    store: Store
    simulator: Simulator | None = None
    rules: Rules = field(default_factory=Rules)
    #: Simulation runs stop at this many visitors without a winner.
    simulation_rules: Rules = field(default_factory=lambda: Rules(max_visitors=40_000))
    adaptive_real: bool = False
    adaptive_simulation: bool = True
    #: Seconds between analyses. Real: OPENFRAME_ANALYST_INTERVAL_SECONDS (default 3600). Simulation: 0.3.
    real_interval: float = field(
        default_factory=lambda: float(os.environ.get("OPENFRAME_ANALYST_INTERVAL_SECONDS") or 3600)
    )
    simulation_interval: float = 0.3
    #: Adaptive allocation changes the split at most once every this many analysis rounds.
    rounds_between_shifts: int = 10
    max_simulation_ticks: int = 400
    #: Guardrail: a variant whose JS error rate is above this, with at least min_errors errors.
    error_rate_limit: float = 0.05
    min_errors: int = 10
    actor: str = "analyst"

    def _guardrail(
        self, ctx: TaskContext, experiment_id: str, rule: str, value: float, threshold: float, mode: str, summary: str
    ) -> list[Envelope]:
        ctx.publish_now(
            ctx.emit(
                "guardrail.tripped",
                {"experiment_id": experiment_id, "rule": rule, "value": value, "threshold": threshold},
                correlation=experiment_id,
            )
        )
        return [
            ctx.emit(
                "experiment.concluded",
                {
                    "experiment_id": experiment_id,
                    "mode": mode,
                    "outcome": "guardrail_stop",
                    "stop_rule": rule,
                    "summary": summary[:2000],
                },
                correlation=experiment_id,
            )
        ]

    async def perform(self, ctx: TaskContext) -> list[Envelope]:
        (experiment_id,) = ctx.input_refs
        project = _project(self.store, ctx.project_id)
        site_id, spec = project.site_id, project.data.get("simulation") or {}
        tick = 0
        last_shift = -self.rounds_between_shifts
        while ctx.still_running():
            data = analysis_input(self.store, site_id, experiment_id)
            mode: Literal["real", "simulation"] = "simulation" if data.mode == "simulation" else "real"
            if data.status != "live":
                return []  # paused or stopped from outside; the Orchestrator has moved on
            if mode == "simulation":
                if self.simulator is None:
                    raise AgentError("tool_error", "simulation experiment but no simulator", retryable=False)
                self.simulator.run_tick(site_id, experiment_id, spec, tick)
                data = analysis_input(self.store, site_id, experiment_id)
            rules = self.simulation_rules if mode == "simulation" else self.rules
            control = data.epochs[-1].weights and next(iter(data.epochs[-1].weights))
            for variant, errors in data.errors.items():
                if variant == control:
                    continue
                rate = errors / max(data.exposures.get(variant, 0), 1)
                if errors >= self.min_errors and rate > self.error_rate_limit:
                    return self._guardrail(
                        ctx,
                        experiment_id,
                        "error_rate",
                        rate,
                        self.error_rate_limit,
                        mode,
                        f"{variant} caused JavaScript errors on {rate:.1%} of page views.",
                    )
            elapsed = (datetime.now(UTC) - data.started_at).total_seconds() / 86400
            adaptive = self.adaptive_simulation if mode == "simulation" else self.adaptive_real
            a = analyze(data.epochs, rules, mode=mode, elapsed_days=elapsed, adaptive=adaptive, seed=tick)
            current = data.epochs[-1].weights
            total = sum(current.values())
            ctx.publish_now(
                ctx.emit(
                    "results.update",
                    {
                        "experiment_id": experiment_id,
                        "mode": mode,
                        "per_epoch": [
                            {
                                "epoch": e.epoch,
                                "variants": {
                                    v: {"exposures": c.visitors, "conversions": c.conversions}
                                    for v, c in e.counts.items()
                                },
                            }
                            for e in data.epochs
                        ],
                        "per_variant": {
                            v: {"exposures": c.visitors, "conversions": c.conversions} for v, c in a.totals.items()
                        },
                        "p_beat_control": a.p_beat_control,
                        "lift": {v: {"median": m, "low": lo, "high": hi} for v, (m, lo, hi) in a.lift.items()},
                        "allocation": a.allocation or {v: round(100 * w / total, 1) for v, w in current.items()},
                        "srm_ok": a.srm_ok,
                        "decision": a.decision[:2000],
                    },
                    correlation=experiment_id,
                )
            )
            if not a.srm_ok:
                worst = min(a.srm_p.values())
                return self._guardrail(ctx, experiment_id, "srm", worst, rules.srm_alpha, mode, a.decision)
            if a.stop and a.outcome:
                ctx.summary = a.decision
                return [
                    ctx.emit(
                        "experiment.concluded",
                        {
                            "experiment_id": experiment_id,
                            "mode": mode,
                            "outcome": a.outcome,
                            "stop_rule": a.outcome,
                            "summary": a.decision[:2000],
                        },
                        correlation=experiment_id,
                    )
                ]
            if a.allocation and tick - last_shift >= self.rounds_between_shifts:
                last_shift = tick
                with self.store.sessions() as s:
                    row = s.get(ExperimentRow, (site_id, experiment_id))
                    definition = dict(row.definition) if row else None
                if definition:
                    definition["variants"] = [{**v, "weight": a.allocation[v["id"]]} for v in definition["variants"]]
                    self.store.save_experiment(site_id, definition)  # a new split starts a new epoch
            tick += 1
            if mode == "simulation" and tick >= self.max_simulation_ticks:
                return [
                    ctx.emit(
                        "experiment.concluded",
                        {
                            "experiment_id": experiment_id,
                            "mode": mode,
                            "outcome": "max_duration",
                            "stop_rule": "max_ticks",
                            "summary": a.decision[:2000],
                        },
                        correlation=experiment_id,
                    )
                ]
            if mode == "simulation":
                await asyncio.sleep(self.simulation_interval)
            else:
                async with parked():  # an on-demand worker may stop here; the next one resumes the loop
                    await asyncio.sleep(self.real_interval)
        return []


@dataclass
class LibrarianAgent:
    store: Store
    actor: str = "librarian"

    async def perform(self, ctx: TaskContext) -> list[Envelope]:
        (experiment_id,) = ctx.input_refs
        project = _project(self.store, ctx.project_id)
        d = project.data
        with self.store.sessions() as s:
            exp = s.get(ExperimentRow, (project.site_id, experiment_id))
            mode = exp.mode if exp else d.get("mode", "real")
            hypothesis = d["hypotheses"].get(d.get("chosen") or "", {})
            finding_ids = hypothesis.get("finding_ids", [])
            finding = s.scalars(
                select(FindingRow).where(
                    FindingRow.snapshot_id == d["snapshot_id"], FindingRow.id.in_(finding_ids or [""])
                )
            ).first()
            heuristic = finding.data.get("heuristic", "unknown") if finding else "unknown"
            results = s.scalars(
                select(MessageRow)
                .where(MessageRow.project_id == project.id, MessageRow.type == "results.update")
                .order_by(MessageRow.created_at.desc())
            ).first()
            concluded = s.scalars(
                select(MessageRow).where(MessageRow.project_id == project.id, MessageRow.type == "experiment.concluded")
            ).first()
        path = urlsplit(project.start_url).path.strip("/")
        page_type = path.split("/")[0] if path else "home"
        lift = p_beat = None
        effect = "no measurable result"
        if results:
            r = results.payload
            best = max(r["p_beat_control"], key=lambda v: r["p_beat_control"][v]) if r["p_beat_control"] else None
            if best:
                lift, p_beat = r["lift"][best]["median"], r["p_beat_control"][best]
                lo, hi = r["lift"][best]["low"], r["lift"][best]["high"]
                effect = f"{lift:+.1%} estimated lift (95% interval {lo:+.1%} to {hi:+.1%}), {p_beat:.0%} chance better than control"
        outcome = d.get("outcome") or (concluded.payload["outcome"] if concluded else "unknown")
        label = " Simulated traffic: an illustration, not evidence." if mode == "simulation" else ""
        comparison = d.get("comparison")
        if comparison and comparison.get("comparison_id") == experiment_id:
            # A before/after comparison by AI visitors (demo store): never evidence about real people.
            mode, lift, p_beat = "simulation", None, None
            outcome = "winner" if comparison["outcome"] == "better" else "no_difference"
            effect = comparison["reason"].rstrip(".")
            label = " AI visitors, small sample: a usability check, not evidence about real people."
        summary = f"{heuristic} on the {page_type} page: {outcome}. {effect}.{label}"
        lesson_id = f"les_{secrets.token_hex(5)}"
        with self.store.sessions.begin() as s:
            s.add(
                Lesson(
                    id=lesson_id,
                    site_id=project.site_id,
                    experiment_id=experiment_id,
                    mode=mode,
                    heuristic=heuristic,
                    page_type=page_type,
                    outcome=outcome,
                    lift=lift,
                    p_beat_control=p_beat,
                    summary=summary,
                )
            )
        ctx.result_refs, ctx.summary = [lesson_id], summary
        return [
            ctx.emit(
                "learning.saved",
                {
                    "lesson_id": lesson_id,
                    "mode": mode,
                    "heuristic": heuristic,
                    "page_type": page_type,
                    "effect": effect[:2000],
                    "experiment_id": experiment_id,
                },
                correlation=experiment_id,
            )
        ]
