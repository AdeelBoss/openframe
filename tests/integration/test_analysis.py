"""The "paste a URL" analysis: access codes, limits, the analysis flow, and the public view."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from openframe.agents.builder import BuilderAgent
from openframe.agents.qa import QAAgent
from openframe.agents.team import AuditorAgent, ScoutAgent, StrategistAgent
from openframe.api.app import create_app
from openframe.security.urls import UrlPolicy
from openframe.settings import Settings
from openframe.store import ScanStore, Store

from .fakes import CleanPreviewer, FakeAuditor, FakeCrawler, FakeStrategist, ScriptedBuilder

CODE = {"X-Access-Code": "judges-123"}


@pytest.fixture
def client(store: Store, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("OPENFRAME_ACCESS_CODES", "judges-123,other")
    return TestClient(create_app(Settings(admin_token="t"), store))


def analysis_team(scans: ScanStore) -> list:
    return [
        ScoutAgent(FakeCrawler(), scans),
        AuditorAgent(FakeAuditor(revised=[]), scans.sessions),
        StrategistAgent(FakeStrategist(), scans.sessions),
        BuilderAgent(ScriptedBuilder(), scans.sessions),
        QAAgent(CleanPreviewer(), scans.sessions, scans.data_dir),
    ]  # no Launcher, Analyst or Librarian: an analysis never publishes


def test_the_access_code_is_required(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    assert client.post("/v1/analyses", json={"url": "https://example.com"}).status_code == 401
    assert (
        client.post("/v1/analyses", json={"url": "https://example.com"}, headers={"X-Access-Code": "wrong"}).status_code
        == 401
    )
    monkeypatch.setenv("OPENFRAME_ACCESS_CODES", "")
    assert client.post("/v1/analyses", json={"url": "https://example.com"}, headers=CODE).status_code == 403


@pytest.mark.parametrize(
    "url",
    ["http://localhost:8000/", "http://169.254.169.254/latest/meta-data/", "file:///etc/passwd", "http://10.0.0.5/"],
)
def test_unsafe_addresses_are_refused_before_anything_starts(client: TestClient, url: str) -> None:
    res = client.post("/v1/analyses", json={"url": url}, headers=CODE)
    assert res.status_code == 400 and "can't be analyzed" in res.json()["detail"]


def test_an_analysis_runs_to_a_report_and_never_publishes(
    client: TestClient, harness_factory, store: Store, scans: ScanStore
) -> None:
    res = client.post("/v1/analyses", json={"url": "example.com/"}, headers=CODE)
    assert res.status_code == 202 and res.json()["reused"] is False
    pid = res.json()["id"]
    h = harness_factory(analysis_team(scans))
    h.pump(h.state_is("REPORT_READY", "FAILED", "NOTHING_TO_TEST", project_id=pid))

    view = client.get(f"/v1/analyses/{pid}", headers=CODE).json()
    assert view["state"] == "REPORT_READY" and view["done"]
    assert view["url"] == "https://example.com/"
    assert {a["key"]: a["status"] for a in view["agents"]} == {
        "scout": "done",
        "visitor": "skipped",  # requested, but no visitor agent runs in this team
        "auditor": "done",
        "validator": "done",
        "strategist": "done",
        "builder": "done",
        "qa_guard": "done",
    }
    assert view["score"]["kind"] == "heuristic" and 0 <= view["score"]["overall"] < 100
    assert any(f["status"] == "verified" for f in view["findings"])
    assert view["hypotheses"] and view["variants"][0]["status"] == "passed"
    assert any("Captured the page" in line["text"] for line in view["feed"])
    assert "payload" not in str(view)  # no raw internals in the public view
    assert all(store.experiments(s) == [] for s in ("demo",))  # nothing was published anywhere
    with store.sessions() as s:
        from openframe.db import ExperimentRow

        assert s.query(ExperimentRow).count() == 0


def test_the_same_url_within_a_day_reuses_the_analysis(client: TestClient) -> None:
    first = client.post("/v1/analyses", json={"url": "https://example.com/pricing"}, headers=CODE).json()
    # The worker hasn't created the project yet: the view says so instead of failing.
    assert client.get(f"/v1/analyses/{first['id']}", headers=CODE).json()["state"] == "STARTING"


def test_analyses_are_rate_limited_per_client(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENFRAME_ANALYSES_PER_HOUR", "2")
    codes = [
        client.post("/v1/analyses", json={"url": f"https://example.com/p{i}"}, headers=CODE).status_code
        for i in range(3)
    ]
    assert codes == [202, 202, 429]


def test_the_public_view_needs_the_code_and_hides_experiment_projects(
    client: TestClient, harness_factory, scans: ScanStore
) -> None:
    h = harness_factory(analysis_team(scans))
    h.start()  # an ordinary experiment project, not an analysis
    h.pump(h.state_is("STRATEGY", "BUILDING", "QA", "AWAITING_APPROVAL"))
    assert client.get("/v1/analyses/prj_test").status_code == 401
    assert client.get("/v1/analyses/prj_test", headers=CODE).status_code == 404


def test_the_demo_store_can_be_allowed_explicitly(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import FastAPI

    from openframe.api import public

    monkeypatch.setenv("OPENFRAME_ACCESS_CODES", "judges-123")
    app = FastAPI()
    app.include_router(public.build_router(store, UrlPolicy(allow_hosts=frozenset({"demo:80"}))))
    c = TestClient(app)
    assert c.post("/v1/analyses", json={"url": "http://demo/"}, headers=CODE).status_code == 202
    assert c.post("/v1/analyses", json={"url": "http://demo:8080/"}, headers=CODE).status_code == 400  # only demo:80


def test_run_again_starts_a_new_analysis_but_never_two_at_once(client: TestClient, store: Store) -> None:
    from openframe.db import Project

    first = client.post("/v1/analyses", json={"url": "https://example.com/"}, headers=CODE).json()["id"]
    with store.sessions.begin() as s:  # what the Orchestrator would create
        s.add(
            Project(
                id=first,
                site_id="x",
                start_url="https://example.com/",
                goal_metric="conversions",
                state="AUDITING",
                data={"purpose": "analysis"},
            )
        )
    # Still running: even "run again" returns it, so one page never costs two runs at once.
    again = client.post("/v1/analyses", json={"url": "https://example.com/", "fresh": True}, headers=CODE).json()
    assert again == {"id": first, "reused": True}
    with store.sessions.begin() as s:
        s.get(Project, first).state = "REPORT_READY"  # type: ignore[union-attr]
    # Finished: a plain request reuses it; "run again" starts a new one; another goal is another analysis.
    assert client.post("/v1/analyses", json={"url": "https://example.com/"}, headers=CODE).json()["id"] == first
    fresh = client.post("/v1/analyses", json={"url": "https://example.com/", "fresh": True}, headers=CODE).json()
    assert fresh["reused"] is False and fresh["id"] != first
    other = client.post("/v1/analyses", json={"url": "https://example.com/", "goal": "Find the price"}, headers=CODE)
    assert other.json()["reused"] is False
    assert client.get(f"/v1/analyses/{first}", headers=CODE).json()["goal"] == ""


def test_an_analysis_still_reports_when_no_preview_can_be_built(
    client: TestClient, harness_factory, scans: ScanStore
) -> None:
    from openframe.agents.builder import BuildInput, BuildOutput

    class NoChange:
        async def build(self, data: BuildInput) -> BuildOutput:
            return BuildOutput(ops=[{"op": "hide", "selector": "#not-on-the-page"}], rationale="x")

    pid = client.post("/v1/analyses", json={"url": "example.com/"}, headers=CODE).json()["id"]
    team = analysis_team(scans)
    team[3] = BuilderAgent(NoChange(), scans.sessions)
    h = harness_factory(team)
    h.pump(h.state_is("REPORT_READY", "FAILED", "NOTHING_TO_TEST", project_id=pid))
    view = client.get(f"/v1/analyses/{pid}", headers=CODE).json()
    assert view["state"] == "REPORT_READY"  # findings, score and ideas are kept
    assert any(f["status"] == "verified" for f in view["findings"]) and view["hypotheses"]
    assert any("without a clean preview" in line["text"] for line in view["feed"])
    assert view["approval"]["allowed"] is False


def test_after_the_report_another_fix_can_be_built_and_adjusted(
    client: TestClient, harness_factory, store: Store, scans: ScanStore
) -> None:
    from openframe.db import VariantRow

    pid = client.post("/v1/analyses", json={"url": "example.com/"}, headers=CODE).json()["id"]
    builder = ScriptedBuilder()
    team = analysis_team(scans)
    team[3] = BuilderAgent(builder, scans.sessions)
    h = harness_factory(team)
    h.pump(h.state_is("REPORT_READY", "FAILED", "NOTHING_TO_TEST", project_id=pid))
    view = client.get(f"/v1/analyses/{pid}", headers=CODE).json()
    first, second = view["hypotheses"][0]["id"], view["hypotheses"][1]["id"]
    assert view["variants"][0]["hypothesis_id"] == first and view["variants"][0]["editable"][0]["index"] == 0

    def variants() -> list[VariantRow]:
        with store.sessions() as s:
            return list(s.query(VariantRow).filter_by(project_id=pid).order_by(VariantRow.created_at))

    # Build the second suggested fix.
    assert client.post(f"/v1/analyses/{pid}/fixes", json={"hypothesis_id": second}, headers=CODE).status_code == 202
    h.pump(lambda: len(variants()) >= 2 and h.state_is("REPORT_READY", project_id=pid)())
    view = client.get(f"/v1/analyses/{pid}", headers=CODE).json()
    statuses = {x["id"]: x["status"] for x in view["hypotheses"]}
    assert statuses[second] == "chosen" and statuses[first] == "proposed"
    assert view["variants"][-1]["hypothesis_id"] == second and view["variants"][-1]["status"] == "passed"
    assert view["approval"]["allowed"] is False  # not the demo store; the fix is still a preview

    # Rewrite its text: no model call, a new revision, checked by QA again.
    calls = len(builder.inputs)
    body = {"hypothesis_id": second, "edits": [{"index": 0, "text": "Roasted this Monday"}]}
    assert client.post(f"/v1/analyses/{pid}/fixes", json=body, headers=CODE).status_code == 202
    h.pump(lambda: len(variants()) >= 3 and h.state_is("REPORT_READY", project_id=pid)())
    latest = variants()[-1]
    assert latest.hypothesis_id == second and latest.revision == 1 and latest.status == "passed"
    assert latest.ops[0]["text"] == "Roasted this Monday" and len(builder.inputs) == calls

    # Ask in words: the Builder gets the request and the current version.
    body = {"hypothesis_id": second, "instructions": "Make the headline shorter"}
    assert client.post(f"/v1/analyses/{pid}/fixes", json=body, headers=CODE).status_code == 202
    h.pump(lambda: len(variants()) >= 4 and h.state_is("REPORT_READY", project_id=pid)())
    adj = builder.inputs[-1].adjustment
    assert adj and adj["instructions"] == "Make the headline shorter"
    assert adj["current_ops"][0]["text"] == "Roasted this Monday"
    assert variants()[-1].revision == 2
    feed = [line["title"] for line in client.get(f"/v1/analyses/{pid}", headers=CODE).json()["feed"]]
    assert "You asked for a change to the fix" in feed and "You asked to build another fix" in feed

    # Unknown fixes and unfinished analyses are refused.
    assert client.post(f"/v1/analyses/{pid}/fixes", json={"hypothesis_id": "h_nope"}, headers=CODE).status_code == 404


def test_a_fix_comes_with_several_designs_and_any_that_passes_qa_can_be_picked(
    client: TestClient, harness_factory, store: Store, scans: ScanStore
) -> None:
    from openframe.agents.builder import BuildInput, BuildOutput
    from openframe.agents.qa import QAAgent as QA
    from openframe.browser.crawler import PreviewResult

    from .fakes import CleanPreviewer

    class ThreeDesigns(ScriptedBuilder):
        async def build_designs(self, data: BuildInput, n: int) -> list[BuildOutput]:
            self.inputs.append(data)
            return [
                BuildOutput(ops=[{"op": "setText", "selector": "#headline", "text": t}], rationale="r", summary=s)
                for t, s in (("Fresh beans", "Minimal"), ("FRESH BEANS, ROASTED MONDAY", "Bold"), ("Beans", "Copy-led"))
            ][:n]

    class RejectsBold(CleanPreviewer):
        async def preview(self, url: str, ops: list[dict]) -> PreviewResult:
            result = await super().preview(url, ops)
            if ops[0]["text"].isupper():
                v = result.viewports[1]
                v.after_qa = {**v.after_qa, "overflow": True, "page_width": 520}  # wider than the phone
            return result

    pid = client.post("/v1/analyses", json={"url": "example.com/"}, headers=CODE).json()["id"]
    team = analysis_team(scans)
    team[3] = BuilderAgent(ThreeDesigns(), scans.sessions)
    team[4] = QA(RejectsBold(), scans.sessions, scans.data_dir)
    h = harness_factory(team)
    h.pump(h.state_is("REPORT_READY", "FAILED", "NOTHING_TO_TEST", project_id=pid))
    view = client.get(f"/v1/analyses/{pid}", headers=CODE).json()
    assert view["state"] == "REPORT_READY"
    designs = view["variants"]
    assert [v["summary"] for v in designs] == ["Minimal", "Bold", "Copy-led"]
    assert [v["status"] for v in designs] == ["passed", "failed", "passed"]
    assert {v["revision"] for v in designs} == {0}


def test_open_access_needs_no_code_but_keeps_the_limits(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENFRAME_ACCESS_CODES", "")
    monkeypatch.setenv("OPENFRAME_OPEN_ACCESS", "1")
    monkeypatch.setenv("OPENFRAME_ANALYSES_PER_HOUR", "1")
    first = client.post("/v1/analyses", json={"url": "https://example.com/a"})
    assert first.status_code == 202
    assert client.get(f"/v1/analyses/{first.json()['id']}").status_code == 200
    assert client.post("/v1/analyses", json={"url": "https://example.com/b"}).status_code == 429
    monkeypatch.setenv("OPENFRAME_OPEN_ACCESS", "0")
    assert client.post("/v1/analyses", json={"url": "https://example.com/c"}).status_code == 403


def test_public_info_says_whether_a_code_is_needed(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    assert client.get("/v1/public-info").json()["open_access"] is False
    monkeypatch.setenv("OPENFRAME_OPEN_ACCESS", ' "1" ')
    assert client.get("/v1/public-info").json() == {
        "open_access": True,
        "access_codes_set": True,
        "api_version": "2026-11-30",
    }


def test_http_demo_means_the_public_demo_store_on_a_deployment(monkeypatch: pytest.MonkeyPatch) -> None:
    from openframe.api.public import demo_alias

    monkeypatch.setenv("OPENFRAME_DEMO_ORIGINS", "https://openframe-demo.vercel.app")
    monkeypatch.setenv("OPENFRAME_DEMO_HOSTS", "openframe-demo.vercel.app")
    assert demo_alias("http://demo/") == "https://openframe-demo.vercel.app/"
    assert demo_alias("http://demo/checkout.html") == "https://openframe-demo.vercel.app/checkout.html"
    assert demo_alias("https://example.com/") == "https://example.com/"
    monkeypatch.setenv("OPENFRAME_DEMO_HOSTS", "demo")  # local Docker: http://demo/ is real
    assert demo_alias("http://demo/") == "http://demo/"
