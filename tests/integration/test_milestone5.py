"""Milestone 5 acceptance gate: Approval and Experiments.

- Human approval is required: nothing is published before a person approves.
- The approved variants are published with a fixed, even split.
- Real visitor assignment is stable; exposures are attributed by config version (Milestone 1 gate).
- The built changes reach the live snippet on a customer site.
- Rollback works: a guardrail or a cancellation pauses the experiment.
"""

from __future__ import annotations

import time

import pytest
from sqlalchemy import select

from openframe.agents.builder import BuilderAgent
from openframe.agents.experiments import AnalystAgent, LauncherAgent, LibrarianAgent
from openframe.agents.qa import QAAgent
from openframe.agents.team import AuditorAgent, ScoutAgent, StrategistAgent
from openframe.db import MessageRow
from openframe.store import CollectedEvent, ScanStore, Store

from .fakes import CleanPreviewer, FakeAuditor, FakeCrawler, FakeStrategist, ScriptedBuilder

CHANGE = [{"op": "setText", "selector": "#headline", "text": "Fresh beans, roasted Monday"}]


def real_team(
    store: Store, scans: ScanStore, launcher: LauncherAgent | None = None, analyst: AnalystAgent | None = None
) -> list:
    return [
        ScoutAgent(FakeCrawler(), scans),
        AuditorAgent(FakeAuditor(revised=[]), scans.sessions),
        StrategistAgent(FakeStrategist(), scans.sessions),
        BuilderAgent(ScriptedBuilder(CHANGE), scans.sessions),
        QAAgent(CleanPreviewer(), scans.sessions, scans.data_dir),
        launcher or LauncherAgent(store),
        analyst or AnalystAgent(store, real_interval=0.05),
        LibrarianAgent(store),
    ]


def approve(h) -> list[str]:
    variants = [v for v, i in h.project().data["variants"].items() if i["status"] == "passed"]
    h.send("prj_test", "approval.granted", {"variant_ids": variants, "decided_by": "tester"})
    return variants


def use_real_pause(h, store: Store) -> None:
    def pause(site: str, exp: str) -> None:
        h.paused.append((site, exp))
        store.set_status(site, exp, "paused")

    h.orchestrator.pause_experiment = pause


def test_nothing_is_published_without_a_person_approving(harness_factory, store: Store, scans: ScanStore) -> None:
    h = harness_factory(real_team(store, scans))
    h.start()
    h.pump(h.state_is("AWAITING_APPROVAL"))
    for _ in range(3):  # keep the workers running: nothing may happen on its own
        try:
            h.pump(lambda: h.project().state != "AWAITING_APPROVAL", timeout=0.5)
        except TimeoutError:
            pass
    assert h.project().state == "AWAITING_APPROVAL"
    assert store.experiments("demo") == []


def test_approved_variants_are_published_with_a_fixed_split_and_reach_the_snippet(
    harness_factory, store: Store, scans: ScanStore
) -> None:
    # The Analyst would run for days in real mode; here it is left out so the experiment stays live.
    team = [a for a in real_team(store, scans) if a.actor != "analyst"]
    h = harness_factory(team)
    h.start()
    h.pump(h.state_is("AWAITING_APPROVAL"))
    (variant,) = approve(h)
    h.pump(h.state_is("EXPERIMENT_RUNNING"))

    (row,) = store.experiments("demo")
    d = row.definition
    assert (row.mode, row.status, row.epoch) == ("real", "live", 1)
    assert [(v["id"], v["weight"]) for v in d["variants"]] == [("control", 50), (variant, 50)]
    assert d["variants"][1]["ops"] == CHANGE  # exactly what QA previewed and the person approved
    assert d["finding_id"] == "f_1" and d["primary_goal"] == "shop_click"
    config = store.snippet_config("demo")
    assert config[0]["id"] == row.id and config[0]["variants"][1]["ops"] == CHANGE

    # Exposures from the live snippet are attributed by config version.
    cv = config[0]["version"]
    ts = int(time.time() * 1000)
    for i, v in enumerate(["control", variant, variant]):
        store.insert_snippet_events(
            "demo",
            f"visitor-{i:04d}",
            [CollectedEvent(type="exposure", exp=row.id, variant=v, cv=cv, ep=1, p=0.5, ts=ts)],
        )
    counts = {v["variant"]: v["visitors"] for v in store.results("demo")[0]["variants"]}
    assert counts == {"control": 1, variant: 2}


def test_an_error_rate_guardrail_pauses_the_experiment(harness_factory, store: Store, scans: ScanStore) -> None:
    class BrokenVariantLauncher(LauncherAgent):
        """Publishes, then real visitors start hitting JavaScript errors in the variant."""

        async def perform(self, ctx):
            out = await super().perform(ctx)
            exp = out[0].payload["experiment_id"]
            (row,) = [r for r in self.store.experiments("demo") if r.id == exp]
            variant = row.definition["variants"][1]["id"]
            ts = int(time.time() * 1000)
            for i in range(100):
                events = [CollectedEvent(type="exposure", exp=exp, variant=variant, cv=row.version, ep=1, p=0.5, ts=ts)]
                if i % 5 == 0:
                    events.append(
                        CollectedEvent(
                            type="error", exp=exp, variant=variant, cv=row.version, detail="TypeError", ts=ts
                        )
                    )
                self.store.insert_snippet_events("demo", f"visitor-{i:04d}", events)
            return out

    h = harness_factory(real_team(store, scans, launcher=BrokenVariantLauncher(store)))
    use_real_pause(h, store)
    h.start()
    h.pump(h.state_is("AWAITING_APPROVAL"))
    approve(h)
    h.pump(h.state_is("LEARNING_SAVED"))
    (row,) = store.experiments("demo")
    assert row.status == "paused"
    assert store.snippet_config("demo") == []  # the snippet undoes it on open pages (Milestone 1 gate)
    with h.sessions() as s:
        trail = [m.type for m in s.scalars(select(MessageRow).order_by(MessageRow.created_at))]
    assert "guardrail.tripped" in trail
    assert h.project().data["outcome"] == "guardrail_stop"


def test_cancelling_a_live_experiment_pauses_it(harness_factory, store: Store, scans: ScanStore) -> None:
    team = [a for a in real_team(store, scans) if a.actor != "analyst"]
    h = harness_factory(team)
    use_real_pause(h, store)
    h.start()
    h.pump(h.state_is("AWAITING_APPROVAL"))
    approve(h)
    h.pump(h.state_is("EXPERIMENT_RUNNING"))
    h.send("prj_test", "project.cancelled", {"reason": "Stop the test"})
    h.pump(h.state_is("CANCELLED"))
    assert [r.status for r in store.experiments("demo")] == ["paused"]
    assert store.snippet_config("demo") == []


@pytest.mark.acceptance
def test_the_built_change_shows_on_a_customer_site_in_a_real_browser(
    harness_factory, store: Store, scans: ScanStore, browser
) -> None:
    from openframe.api.app import create_app
    from openframe.settings import Settings
    from tests.acceptance.conftest import CustomerSite, ServerThread

    team = [a for a in real_team(store, scans) if a.actor != "analyst"]
    with CustomerSite() as site, ServerThread(create_app(Settings(admin_token="t"), store)) as api:
        store.save_site(site_id="demo", name="Demo", origins=["https://shop.example.com", site.origin])
        site.site_id, site.openframe = "demo", api
        h = harness_factory(team)
        h.start(url=site.origin + "/")
        h.pump(h.state_is("AWAITING_APPROVAL"))
        (variant,) = approve(h)
        h.pump(h.state_is("EXPERIMENT_RUNNING"))
        (row,) = store.experiments("demo")
        page = browser.new_page()
        page.goto(f"{site.origin}/?of_force={row.id}:{variant}")
        page.wait_for_function("() => window.OpenFrame && window.OpenFrame.debug().applied.length > 0", timeout=5000)
        assert page.text_content("#headline") == "Fresh beans, roasted Monday"
        page.close()
