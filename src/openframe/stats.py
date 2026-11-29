"""Experiment statistics for the Analyst. Plain code, no model.

Bayesian beta-binomial, stratified by allocation epoch. When traffic allocation changes over time,
pooling all visitors into one Beta posterior can mislead (if B got more traffic while visitors were
converting better anyway, B looks better). So each epoch gets its own posterior per variant, and each
Monte Carlo draw combines the epochs with the same weights for every variant: each epoch's share of
all traffic (standardization). Time effects that hit every variant equally then cancel out.

Guardrails against reading too much into small samples:
- minimum visitors and conversions per variant before any decision;
- a winner needs P(beat control) >= 95%, a median lift above a minimum worth acting on, *and* a 95%
  credible interval for the lift that lies entirely above zero (a wide interval is not a result);
- a sample ratio mismatch check per epoch (planned vs actual split) stops the analysis;
- adaptive allocation only after a burn-in, with a floor per variant and a cap on each shift.

Results are estimates with credible intervals, never "proven" winners.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import numpy as np
from scipy import stats as sps

Outcome = Literal["winner", "no_difference", "max_duration"]


@dataclass(frozen=True)
class Rules:
    min_visitors: int = 200
    min_conversions: int = 50
    p_win: float = 0.95
    min_lift: float = 0.05
    #: Stop without a winner once this many visitors have been exposed in all. None: no cap.
    max_visitors: int | None = None
    #: Real experiments run at least this long, so weekday effects average out. Not used in simulation.
    min_days: float = 7.0
    #: Adaptive allocation: an even split until every variant has this many visitors.
    burn_in: int = 200
    #: Every variant keeps at least this share of traffic.
    floor: float = 0.20
    #: No variant's share moves by more than this per update.
    max_shift: float = 0.10
    #: Smaller proposed changes are ignored, so noise doesn't start a new epoch every round.
    min_step: float = 0.05
    #: SRM: an epoch whose split this unlikely under the plan stops the analysis.
    srm_alpha: float = 0.001
    draws: int = 20_000


@dataclass
class Counts:
    visitors: int
    conversions: int


@dataclass
class EpochData:
    epoch: int
    #: Planned traffic weights in this epoch, by variant (any scale).
    weights: dict[str, float]
    counts: dict[str, Counts]


@dataclass
class Analysis:
    variants: list[str]
    totals: dict[str, Counts]
    p_beat_control: dict[str, float]
    lift: dict[str, tuple[float, float, float]]  # (median, 2.5%, 97.5%)
    prob_best: dict[str, float]
    srm_ok: bool
    srm_p: dict[int, float]
    decision: str
    stop: bool
    outcome: Outcome | None = None
    winner: str | None = None
    allocation: dict[str, float] = field(default_factory=dict)  # percent; empty when unchanged


def srm_p_value(counts: dict[str, Counts], weights: dict[str, float]) -> float:
    """Chi-square test of the actual split against the planned one."""
    variants = [v for v in weights if weights[v] > 0]
    observed = np.array([counts.get(v, Counts(0, 0)).visitors for v in variants], dtype=float)
    total = observed.sum()
    if total == 0 or len(variants) < 2:
        return 1.0
    w = np.array([weights[v] for v in variants], dtype=float)
    expected = total * w / w.sum()
    return float(sps.chisquare(observed, expected).pvalue)


def stratified_draws(
    epochs: list[EpochData], variants: list[str], draws: int, rng: np.random.Generator
) -> dict[str, np.ndarray]:
    """Posterior draws of each variant's conversion rate, standardized to the overall epoch mix."""
    totals = np.array([sum(c.visitors for c in e.counts.values()) for e in epochs], dtype=float)
    if totals.sum() == 0:
        return {v: rng.beta(1, 1, draws) for v in variants}
    mix = totals / totals.sum()
    out: dict[str, np.ndarray] = {}
    for v in variants:
        pooled_n = sum(e.counts.get(v, Counts(0, 0)).visitors for e in epochs)
        pooled_c = sum(e.counts.get(v, Counts(0, 0)).conversions for e in epochs)
        rate = np.zeros(draws)
        for share, e in zip(mix, epochs, strict=True):
            if share == 0:
                continue
            c = e.counts.get(v, Counts(0, 0))
            if c.visitors == 0:  # a variant absent from an epoch: fall back to its pooled posterior
                rate += share * rng.beta(1 + pooled_c, 1 + pooled_n - pooled_c, draws)
            else:
                rate += share * rng.beta(1 + c.conversions, 1 + c.visitors - c.conversions, draws)
        out[v] = rate
    return out


def next_allocation(prob_best: dict[str, float], current: dict[str, float], rules: Rules) -> dict[str, float]:
    """Thompson-style target shares, then the floor, then the per-update cap. Shares sum to 1."""
    variants = list(current)
    total = sum(current.values())
    cur = np.array([current[v] / total for v in variants])
    target = np.array([prob_best.get(v, 0.0) for v in variants])
    target = target / target.sum() if target.sum() > 0 else np.full(len(variants), 1 / len(variants))
    floor = min(rules.floor, 1 / len(variants))
    target = floor + (1 - floor * len(variants)) * target  # every variant keeps at least the floor
    step = np.clip(target - cur, -rules.max_shift, rules.max_shift)
    new = cur + step
    new = new + (1 - new.sum()) / len(new)  # keep the sum at 1 after clipping
    new = np.maximum(new, floor)
    new = new / new.sum()
    return {v: float(x) for v, x in zip(variants, new, strict=True)}


def analyze(
    epochs: list[EpochData],
    rules: Rules | None = None,
    *,
    mode: Literal["real", "simulation"] = "real",
    elapsed_days: float = 0.0,
    adaptive: bool = False,
    seed: int | None = 0,
) -> Analysis:
    rules = rules or Rules()
    rng = np.random.default_rng(seed)
    variants = list(epochs[-1].weights) if epochs else []
    control, others = variants[0], variants[1:]
    totals = {
        v: Counts(
            sum(e.counts.get(v, Counts(0, 0)).visitors for e in epochs),
            sum(e.counts.get(v, Counts(0, 0)).conversions for e in epochs),
        )
        for v in variants
    }

    srm = {e.epoch: srm_p_value(e.counts, e.weights) for e in epochs}
    srm_ok = all(p >= rules.srm_alpha for p in srm.values())

    rates = stratified_draws(epochs, variants, rules.draws, rng)
    p_beat = {v: float(np.mean(rates[v] > rates[control])) for v in others}
    lift = {}
    for v in others:
        rel = rates[v] / np.maximum(rates[control], 1e-12) - 1
        lo, med, hi = np.quantile(rel, [0.025, 0.5, 0.975])
        lift[v] = (float(med), float(lo), float(hi))
    stacked = np.vstack([rates[v] for v in variants])
    best = np.argmax(stacked, axis=0)
    prob_best = {v: float(np.mean(best == i)) for i, v in enumerate(variants)}

    result = Analysis(variants, totals, p_beat, lift, prob_best, srm_ok, srm, decision="", stop=False)
    if not srm_ok:
        bad = ", ".join(str(e) for e, p in srm.items() if p < rules.srm_alpha)
        result.decision = (
            f"Sample ratio mismatch in epoch {bad}: the split differs from the plan, so the data is suspect."
        )
        result.stop = True
        return result

    short = [
        v for v in variants if totals[v].visitors < rules.min_visitors or totals[v].conversions < rules.min_conversions
    ]
    exposed = sum(t.visitors for t in totals.values())
    if short:
        result.decision = (
            f"Collecting data: every variant needs at least {rules.min_visitors} visitors and "
            f"{rules.min_conversions} conversions ({', '.join(short)} not yet)."
        )
    else:
        candidate = max(others, key=lambda v: p_beat[v])
        too_early = mode == "real" and elapsed_days < rules.min_days
        median, low, _high = lift[candidate]
        if p_beat[candidate] >= rules.p_win and median >= rules.min_lift and low > 0 and not too_early:
            result.decision = (
                f"{candidate} is the likely winner: {p_beat[candidate]:.0%} chance it beats control, "
                f"estimated lift {lift[candidate][0]:+.1%} (95% interval {lift[candidate][1]:+.1%} to {lift[candidate][2]:+.1%})."
            )
            result.stop, result.outcome, result.winner = True, "winner", candidate
        elif all(p_beat[v] <= 1 - rules.p_win for v in others) and not too_early:
            result.decision = "Control is very likely better than every variant: no winner."
            result.stop, result.outcome = True, "no_difference"
        elif rules.max_visitors is not None and exposed >= rules.max_visitors:
            result.decision = f"Reached {exposed} visitors without a clear winner: no meaningful difference."
            result.stop, result.outcome = True, "max_duration"
        else:
            wait = " (minimum duration not reached)" if too_early else ""
            result.decision = (
                f"No decision yet{wait}: {candidate} has a {p_beat[candidate]:.0%} chance of beating control."
            )

    if adaptive and not result.stop and all(totals[v].visitors >= rules.burn_in for v in variants):
        current = epochs[-1].weights
        proposed = next_allocation(prob_best, current, rules)
        total = sum(current.values())
        if max(abs(proposed[v] - current[v] / total) for v in variants) >= rules.min_step:
            result.allocation = {v: round(100 * proposed[v], 1) for v in variants}
    return result
