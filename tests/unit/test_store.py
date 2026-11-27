"""Experiment versions, allocation epochs, and which exposures count."""

from __future__ import annotations

import copy
from datetime import timedelta

from sqlalchemy import update

from openframe.db import ExperimentVersion
from openframe.demo import DEMO_EXPERIMENT
from openframe.store import CollectedEvent, Store, utcnow

EXP = DEMO_EXPERIMENT["id"]


def setup(store: Store) -> None:
    store.save_site(site_id="demo", name="Demo", origins=["http://localhost:4000"])
    store.save_experiment("demo", DEMO_EXPERIMENT)


def with_weights(control: float, variant: float) -> dict:
    exp = copy.deepcopy(DEMO_EXPERIMENT)
    exp["variants"][0]["weight"] = control
    exp["variants"][1]["weight"] = variant
    return exp


def exposure(cv: int, ep: int = 1) -> CollectedEvent:
    return CollectedEvent(type="exposure", exp=EXP, variant="control", cv=cv, ep=ep, p=0.5, ts=1)


def test_every_change_is_a_new_version_and_only_split_changes_start_an_epoch(store: Store) -> None:
    setup(store)
    renamed = {**copy.deepcopy(DEMO_EXPERIMENT), "name": "Renamed"}
    row = store.save_experiment("demo", renamed)
    assert (row.version, row.epoch) == (2, 1)
    row = store.save_experiment("demo", {**with_weights(40, 60), "name": "Renamed"})
    assert (row.version, row.epoch) == (3, 2)
    row = store.save_experiment("demo", {**with_weights(40, 60), "name": "Renamed"})  # no change
    assert (row.version, row.epoch) == (3, 2)


def test_exposures_count_only_for_a_version_that_was_live(store: Store) -> None:
    setup(store)
    assert store.insert_snippet_events("demo", "visitor-0001", [exposure(cv=1)]) == (1, 0)
    store.set_status("demo", EXP, "paused")  # version 2, paused
    # A browser with a cached version 1 within the grace period still counts: it really showed it.
    assert store.insert_snippet_events("demo", "visitor-0002", [exposure(cv=1)]) == (1, 0)
    # Version 2 is the paused version: nothing under it counts.
    assert store.insert_snippet_events("demo", "visitor-0003", [exposure(cv=2)]) == (0, 1)


def test_exposures_after_the_grace_period_are_dropped(store: Store) -> None:
    setup(store)
    store.set_status("demo", EXP, "paused")
    with store.sessions.begin() as s:
        s.execute(
            update(ExperimentVersion)
            .where(ExperimentVersion.experiment_id == EXP, ExperimentVersion.version == 1)
            .values(valid_to=utcnow() - timedelta(seconds=store.grace.total_seconds() + 5))
        )
    assert store.insert_snippet_events("demo", "visitor-0004", [exposure(cv=1)]) == (0, 1)


def test_results_are_split_by_assignment_epoch(store: Store) -> None:
    setup(store)
    store.insert_snippet_events("demo", "visitor-0001", [exposure(cv=1, ep=1)])
    store.save_experiment("demo", with_weights(20, 80))  # version 2, epoch 2
    store.insert_snippet_events("demo", "visitor-0002", [exposure(cv=2, ep=2)])
    # visitor 1 comes back under the new split: still counted in the epoch they were assigned in
    store.insert_snippet_events("demo", "visitor-0001", [exposure(cv=2, ep=1)])
    (r,) = store.results("demo")
    assert r["epoch"] == 2
    assert r["epochs"] == [
        {"epoch": 1, "variants": {"control": {"visitors": 1, "conversions": 0}}},
        {"epoch": 2, "variants": {"control": {"visitors": 1, "conversions": 0}}},
    ]
    assert r["variants"][0]["visitors"] == 2
