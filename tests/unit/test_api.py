from __future__ import annotations

import copy
import time

import pytest
from fastapi.testclient import TestClient

from openframe.api.app import create_app
from openframe.demo import DEMO_EXPERIMENT
from openframe.settings import Settings
from openframe.store import Store

TOKEN = "test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
EXP = DEMO_EXPERIMENT["id"]
ORIGIN = "http://localhost:4000"


@pytest.fixture
def client(store: Store) -> TestClient:
    settings = Settings(admin_token=TOKEN, public_url=ORIGIN, seed_demo=True, collect_rate_limit_per_minute=10_000)
    return TestClient(create_app(settings, store))


def version(client: TestClient) -> int:
    return client.get("/v1/config", params={"site": "demo"}).json()["experiments"][0]["version"]


def send(client: TestClient, vid: str, events: list[dict], origin: str = ORIGIN):
    return client.post(
        "/v1/collect",
        content=__import__("json").dumps({"site": "demo", "vid": vid, "events": events}),
        headers={"Content-Type": "text/plain", "Origin": origin},
    )


def exposure(variant: str, cv: int, ep: int = 1, p: float = 0.5) -> dict:
    return {
        "type": "exposure",
        "exp": EXP,
        "variant": variant,
        "cv": cv,
        "ep": ep,
        "p": p,
        "ts": int(time.time() * 1000),
    }


def goal(variant: str, cv: int, goal_id: str = "shop_click") -> dict:
    return {"type": "goal", "exp": EXP, "variant": variant, "goal": goal_id, "cv": cv, "ts": int(time.time() * 1000)}


def results(client: TestClient) -> dict:
    body = client.get("/v1/results", params={"site": "demo"}, headers=AUTH).json()
    return next(e for e in body["experiments"] if e["experiment"] == EXP)


def test_serves_the_snippet_and_an_async_demo_tag(client: TestClient) -> None:
    js = client.get("/of.js")
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]
    page = client.get("/demo/").text
    assert '<script async src="/of.js" data-site="demo">' in page


def test_config_has_versions_and_epochs_and_is_not_cached_by_browsers(client: TestClient) -> None:
    res = client.get("/v1/config", params={"site": "demo"})
    assert res.headers["cache-control"] == "no-cache"
    (exp,) = res.json()["experiments"]
    assert (exp["id"], exp["version"], exp["epoch"]) == (EXP, 1, 1)
    assert client.get("/v1/config", params={"site": "nope"}).status_code == 404


def test_registers_a_site_and_returns_its_install_tag(client: TestClient) -> None:
    res = client.post(
        "/v1/sites",
        json={"name": "Acme", "origins": ["https://acme.example", "https://acme.example/a/b"]},
        headers=AUTH,
    )
    assert res.status_code == 201
    site = res.json()
    assert site["id"].startswith("site_") and len(site["id"]) == 17
    assert site["origins"] == ["https://acme.example"]
    assert site["install"] == f'<script async src="{ORIGIN}/of.js" data-site="{site["id"]}"></script>'


def test_rejects_unsafe_origins_and_missing_tokens(client: TestClient) -> None:
    assert (
        client.post("/v1/sites", json={"name": "X", "origins": ["http://acme.example"]}, headers=AUTH).status_code
        == 400
    )
    assert client.post("/v1/sites", json={"name": "X", "origins": ["https://x.example"]}).status_code == 401
    assert client.get("/v1/results", params={"site": "demo"}).status_code == 401


def test_counts_conversions_only_for_exposed_visitors_once_each(client: TestClient) -> None:
    cv = version(client)
    assert send(client, "visitor-0001", [exposure("control", cv)]).status_code == 204
    send(client, "visitor-0002", [exposure("control", cv), goal("control", cv)])
    for vid in ("visitor-0003", "visitor-0004"):
        send(client, vid, [exposure("single_cta", cv), goal("single_cta", cv), goal("single_cta", cv)])
    send(client, "visitor-0005", [goal("single_cta", cv)])  # never exposed
    r = results(client)
    assert [(v["variant"], v["visitors"], v["conversions"]) for v in r["variants"]] == [
        ("control", 2, 1),
        ("single_cta", 2, 2),
    ]


def test_rejects_events_from_unregistered_origins(client: TestClient) -> None:
    assert (
        send(client, "visitor-0100", [exposure("control", version(client))], origin="https://evil.example").status_code
        == 403
    )


def test_drops_events_that_do_not_match_a_live_version(client: TestClient) -> None:
    cv = version(client)
    res = send(
        client,
        "visitor-0101",
        [
            exposure("control", cv + 5),  # unknown version
            {**exposure("control", cv), "exp": "nope"},  # unknown experiment
            exposure("nope", cv),  # unknown variant
            goal("control", cv, goal_id="nope"),  # unknown goal
            {**exposure("control", cv), "ep": 9},  # epoch from the future
            {k: v for k, v in exposure("control", cv).items() if k != "cv"},  # no version at all
        ],
    )
    assert res.status_code == 204
    assert res.headers["x-openframe-dropped"] == "6"


def test_rate_limits_event_batches(store: Store) -> None:
    app = create_app(
        Settings(admin_token=TOKEN, public_url=ORIGIN, seed_demo=True, collect_rate_limit_per_minute=3), store
    )
    c = TestClient(app)
    codes = [send(c, "visitor-0200", [exposure("control", 1)]).status_code for _ in range(5)]
    assert codes == [204, 204, 204, 429, 429]


def test_simulation_experiments_never_reach_the_snippet_or_accept_its_events(client: TestClient) -> None:
    sim = {**copy.deepcopy(DEMO_EXPERIMENT), "id": "sim_hero", "mode": "simulation"}
    assert client.post("/v1/experiments", params={"site": "demo"}, json=sim, headers=AUTH).status_code == 201
    config = client.get("/v1/config", params={"site": "demo"}).json()
    assert [e["id"] for e in config["experiments"]] == [EXP]
    res = send(client, "visitor-0102", [{**exposure("control", 1), "exp": "sim_hero"}])
    assert res.headers["x-openframe-dropped"] == "1"
    flip = client.post("/v1/experiments", params={"site": "demo"}, json={**sim, "mode": "real"}, headers=AUTH)
    assert flip.status_code == 409


def test_pausing_removes_the_experiment_from_the_config(client: TestClient) -> None:
    res = client.post(f"/v1/experiments/{EXP}/status", params={"site": "demo"}, json={"status": "paused"}, headers=AUTH)
    assert res.status_code == 200 and res.json()["version"] == 2
    assert client.get("/v1/config", params={"site": "demo"}).json()["experiments"] == []
    client.post(f"/v1/experiments/{EXP}/status", params={"site": "demo"}, json={"status": "live"}, headers=AUTH)
    assert version(client) == 3


def test_refuses_unsafe_ops(client: TestClient) -> None:
    evil = copy.deepcopy(DEMO_EXPERIMENT)
    evil["id"] = "evil"
    evil["variants"][1]["ops"] = [{"op": "setAttr", "selector": "a", "name": "href", "value": "javascript:steal()"}]
    res = client.post("/v1/experiments", params={"site": "demo"}, json=evil, headers=AUTH)
    assert res.status_code == 400 and res.json()["error"] == "invalid experiment"
