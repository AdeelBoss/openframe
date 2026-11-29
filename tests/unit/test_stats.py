"""The statistics are validated on simulated data whose true answer is known."""

from __future__ import annotations

import numpy as np

from openframe.stats import Counts, EpochData, Rules, analyze, next_allocation

FAST = Rules(draws=4000)


def one_epoch(n_c: int, c_c: int, n_b: int, c_b: int, weights=(50, 50), epoch: int = 1) -> EpochData:
    return EpochData(
        epoch, {"control": weights[0], "b": weights[1]}, {"control": Counts(n_c, c_c), "b": Counts(n_b, c_b)}
    )


def test_aa_tests_rarely_declare_a_winner() -> None:
    rng = np.random.default_rng(1)
    winners = 0
    runs = 1000
    for i in range(runs):
        n = 2000
        c, b = rng.binomial(n, 0.10), rng.binomial(n, 0.10)  # no real difference
        result = analyze([one_epoch(n, c, n, b)], FAST, mode="simulation", seed=i)
        winners += result.outcome == "winner"
    assert winners / runs <= 0.05, f"false winners: {winners / runs:.1%}"


def test_a_real_lift_is_detected_and_estimated_close_to_the_truth() -> None:
    rng = np.random.default_rng(2)
    detected, estimates = 0, []
    runs = 200
    for i in range(runs):
        n = 5000
        c, b = rng.binomial(n, 0.10), rng.binomial(n, 0.12)  # +20% relative
        result = analyze([one_epoch(n, c, n, b)], FAST, mode="simulation", seed=i)
        detected += result.outcome == "winner" and result.winner == "b"
        estimates.append(result.lift["b"][0])
    assert detected / runs >= 0.85, f"detected only {detected / runs:.0%}"
    assert abs(float(np.mean(estimates)) - 0.20) < 0.03


def test_stratified_analysis_avoids_the_simpson_trap() -> None:
    # Epoch 1 (50/50): both convert at 5%. Epoch 2 (20/80, a busier period): both convert at 20%.
    # B got most of its traffic in the good period, so pooling all visitors makes B look much better.
    epochs = [
        one_epoch(1000, 50, 1000, 50, weights=(50, 50), epoch=1),
        one_epoch(400, 80, 1600, 320, weights=(20, 80), epoch=2),
    ]
    pooled = analyze([one_epoch(1400, 130, 2600, 370, weights=(35, 65))], FAST, mode="simulation", seed=1)
    assert pooled.outcome == "winner", "the trap is real: a pooled analysis declares B the winner"
    stratified = analyze(epochs, FAST, mode="simulation", seed=1)
    assert stratified.outcome != "winner"
    assert 0.2 < stratified.p_beat_control["b"] < 0.8
    assert abs(stratified.lift["b"][0]) < 0.05


def test_sample_ratio_mismatch_stops_the_analysis() -> None:
    ok = analyze([one_epoch(1000, 100, 1000, 110)], FAST, mode="simulation")
    assert ok.srm_ok
    broken = analyze([one_epoch(1000, 100, 850, 110)], FAST, mode="simulation")  # planned 50/50
    assert not broken.srm_ok and broken.stop and broken.outcome is None
    assert "Sample ratio mismatch" in broken.decision


def test_small_samples_never_produce_a_decision() -> None:
    result = analyze([one_epoch(100, 5, 100, 8)], FAST, mode="simulation")
    assert not result.stop and "Collecting data" in result.decision


def test_real_experiments_wait_for_the_minimum_duration() -> None:
    data = [one_epoch(5000, 500, 5000, 650)]
    assert analyze(data, FAST, mode="real", elapsed_days=2).outcome is None
    assert analyze(data, FAST, mode="real", elapsed_days=8).outcome == "winner"


def test_allocation_keeps_the_floor_and_moves_at_most_the_cap() -> None:
    rules = Rules()
    new = next_allocation({"control": 0.0, "b": 1.0}, {"control": 50, "b": 50}, rules)
    assert abs(sum(new.values()) - 1) < 1e-9
    assert abs(new["b"] - 0.60) < 1e-9 and abs(new["control"] - 0.40) < 1e-9  # capped at +10 points
    for _ in range(20):
        new = next_allocation({"control": 0.0, "b": 1.0}, new, rules)
    assert abs(new["control"] - 0.20) < 1e-9  # never below the floor


def test_adaptive_allocation_waits_for_the_burn_in() -> None:
    early = analyze(
        [one_epoch(150, 10, 150, 30)],
        Rules(draws=4000, min_visitors=100, min_conversions=5),
        mode="simulation",
        adaptive=True,
    )
    assert early.allocation == {}
    later = analyze(
        [one_epoch(300, 20, 300, 26)],
        Rules(draws=4000, min_visitors=100, min_conversions=5),
        mode="simulation",
        adaptive=True,
    )
    assert not later.stop
    assert later.allocation and later.allocation["b"] > 50


def test_a_small_early_lead_is_not_a_winner() -> None:
    # 20 vs 33 conversions out of 300 each: P(beat) is about 96%, but the interval spans -3% to +179%.
    result = analyze([one_epoch(300, 20, 300, 33)], Rules(draws=4000, min_conversions=20), mode="simulation")
    assert result.p_beat_control["b"] > 0.95
    assert result.lift["b"][1] < 0
    assert result.outcome is None
