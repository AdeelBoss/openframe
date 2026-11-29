"""Milestone 1 acceptance gate: Live Snippet Foundation.

A real browser, a real OpenFrame API on Postgres, and a customer site on a different origin.
The tests run in order and share one site and experiment.

    docker compose up -d postgres
    uv run pytest -m acceptance
"""

from __future__ import annotations

import copy
import json
import time
import urllib.request
from collections.abc import Iterator
from typing import Any

import pytest
from playwright.sync_api import Browser, BrowserContext, Page

from openframe.api.app import create_app
from openframe.settings import Settings
from openframe.store import Store

from .conftest import CustomerSite, ServerThread

pytestmark = pytest.mark.acceptance

TOKEN = "m1-token"
EXP = "m1_headline"

EXPERIMENT: dict[str, Any] = {
    "id": EXP,
    "name": "M1 headline test",
    "mode": "real",
    "status": "live",
    "pages": ["/", "/rerender", "/fight"],
    "variants": [
        {"id": "control", "weight": 50, "ops": []},
        {
            "id": "b",
            "weight": 50,
            "ops": [
                {"op": "setText", "selector": "#headline", "text": "New headline"},
                {"op": "setStyle", "selector": "#buy", "styles": {"background-color": "rgb(0, 128, 0)"}},
                {
                    "op": "createElement",
                    "selector": "#headline",
                    "position": "afterend",
                    "tag": "p",
                    "text": "Free shipping",
                    "attrs": {"class": "note"},
                },
            ],
        },
    ],
    "goals": [
        {"id": "buy_click", "type": "click", "selector": "#buy"},
        {"id": "thanks_view", "type": "pageview", "path": "/thanks"},
    ],
    "primary_goal": "buy_click",
}


class Env:
    openframe: str
    shop: str
    site_id: str
    customer: CustomerSite


ENV = Env()


@pytest.fixture(scope="module", autouse=True)
def servers(store: Store, customer_site: CustomerSite) -> Iterator[None]:
    app = create_app(
        Settings(admin_token=TOKEN, public_url="http://openframe.test", collect_rate_limit_per_minute=100_000), store
    )
    with ServerThread(app) as origin:
        ENV.openframe = origin
        ENV.shop = customer_site.origin
        ENV.customer = customer_site
        customer_site.openframe = origin
        yield


@pytest.fixture(scope="module")
def store(engine) -> Store:  # module-scoped: the whole gate shares one database state
    from sqlalchemy import text

    from openframe.db import make_sessionmaker

    with engine.begin() as conn:
        conn.execute(text("TRUNCATE events, experiment_versions, experiments, sites RESTART IDENTITY CASCADE"))
    return Store(make_sessionmaker(engine))


# ---- helpers --------------------------------------------------------------------------------------


def api(method: str, path: str, body: Any = None) -> tuple[int, Any]:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        f"{ENV.openframe}{path}", data=data, method=method, headers={"Authorization": f"Bearer {TOKEN}"}
    )
    try:
        with urllib.request.urlopen(req) as res:
            return res.status, json.loads(res.read() or b"null")
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read() or b"null")


def set_status(status: str) -> None:
    code, _ = api("POST", f"/v1/experiments/{EXP}/status?site={ENV.site_id}", {"status": status})
    assert code == 200


def results() -> dict:
    _, body = api("GET", f"/v1/results?site={ENV.site_id}")
    return next(e for e in body["experiments"] if e["experiment"] == EXP)


def visitors() -> int:
    return sum(v["visitors"] for v in results()["variants"])


def settled(page: Page) -> dict:
    """Waits until the snippet has decided what to do on this page view."""
    page.wait_for_function(
        "() => { const d = window.OpenFrame && window.OpenFrame.debug();"
        " return d && (d.applied.length > 0 || d.decision || d.reverted.length > 0); }",
        timeout=5000,
    )
    return page.evaluate("() => window.OpenFrame.debug()")


def headline(page: Page) -> str:
    return page.text_content("#headline") or ""


def bg(page: Page) -> str:
    return page.eval_on_selector("#buy", "el => getComputedStyle(el).backgroundColor")


def assignment(page: Page) -> dict:
    return page.evaluate("() => window.OpenFrame.assignments()")[0]


def close_and_flush(page: Page) -> None:
    """Closing the page fires pagehide, which flushes events with sendBeacon."""
    page.close(run_before_unload=True)
    time.sleep(0.4)


def url(path: str = "/", **params: str) -> str:
    query = "&".join(f"{k}={v}" for k, v in params.items())
    return f"{ENV.shop}{path}{'?' + query if query else ''}"


FORCE_B = f"{EXP}:b"


# ---- the gate -----------------------------------------------------------------------------------


def test_01_register_a_test_site() -> None:
    code, body = api("POST", "/v1/sites", {"name": "M1 test shop", "origins": [ENV.shop]})
    assert code == 201
    ENV.site_id = body["id"]
    ENV.customer.site_id = body["id"]  # the customer site's install tag now carries the real ID
    assert body["install"].startswith("<script async src=")


def test_02_publish_an_experiment_with_text_style_and_new_element() -> None:
    code, body = api("POST", f"/v1/experiments?site={ENV.site_id}", EXPERIMENT)
    assert code == 201, body
    assert (body["version"], body["epoch"]) == (1, 1)


def test_03_snippet_on_another_origin_applies_the_variant(browser: Browser) -> None:
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto(url(of_force=FORCE_B))
    assert settled(page)["source"] == "network"
    assert headline(page) == "New headline"
    assert bg(page) == "rgb(0, 128, 0)"
    assert page.text_content("#headline + p.note") == "Free shipping"
    ctx.close()

    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto(url(of_force=f"{EXP}:control"))
    settled(page)
    assert headline(page) == "Original headline"
    assert page.query_selector("p.note") is None
    ctx.close()


def test_04_visitors_keep_their_variant_and_are_split(browser: Browser) -> None:
    seen = set()
    for i in range(12):
        ctx = browser.new_context()
        page = ctx.new_page()
        variants = []
        for _ in range(3):
            page.goto(url())
            settled(page)
            variants.append(assignment(page)["variant"])
        assert len(set(variants)) == 1, f"visitor {i} switched variants: {variants}"
        seen.add(variants[0])
        ctx.close()
    assert seen == {"control", "b"}, "12 visitors should not all land in one variant"


def test_05_exposures_and_conversions_are_attributed_correctly(browser: Browser) -> None:
    before = {v["variant"]: v for v in results()["variants"]}
    expected = {"control": [0, 0], "b": [0, 0]}
    for i in range(6):
        ctx = browser.new_context()
        page = ctx.new_page()
        page.goto(url())
        settled(page)
        variant = assignment(page)["variant"]
        expected[variant][0] += 1
        if i % 2 == 0:
            with page.expect_navigation(url=url("/thanks")):
                page.click("#buy")
            settled(page)
            expected[variant][1] += 1
        close_and_flush(page)
        ctx.close()
    after = {v["variant"]: v for v in results()["variants"]}
    for v, (exposed, converted) in expected.items():
        assert after[v]["visitors"] - before[v]["visitors"] == exposed, v
        assert after[v]["conversions"] - before[v]["conversions"] == converted, v


def test_06_preview_links_record_nothing(browser: Browser) -> None:
    before = visitors()
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto(url(of_force=FORCE_B))
    settled(page)
    close_and_flush(page)
    ctx.close()
    assert visitors() == before


def test_07_a_valid_cached_config_needs_no_network_call(browser: Browser) -> None:
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto(url())
    assert settled(page)["source"] == "network"
    requests: list[str] = []
    page.on("request", lambda r: requests.append(r.url) if "/v1/config" in r.url else None)
    page.goto(url())
    assert settled(page)["source"] == "cache"
    assert requests == []
    ctx.close()


def test_08_pausing_undoes_the_variant_on_open_pages_and_for_returning_visitors(browser: Browser) -> None:
    # An open page with a 2 s cache, a returning visitor, and a new visitor.
    open_ctx = browser.new_context()
    open_page = open_ctx.new_page()
    open_page.goto(url(ttl="2", of_force=FORCE_B))
    settled(open_page)
    assert headline(open_page) == "New headline"

    returning = browser.new_context()
    rp = returning.new_page()
    rp.goto(url(ttl="2"))
    settled(rp)
    close_and_flush(rp)

    set_status("paused")
    before = visitors()

    # The open page refreshes in the background and undoes the variant.
    open_page.wait_for_function("() => window.OpenFrame.debug().reverted.length > 0", timeout=6000)
    assert headline(open_page) == "Original headline"
    assert open_page.query_selector("p.note") is None
    assert bg(open_page) == "rgb(0, 0, 255)"
    open_ctx.close()

    # The returning visitor's cache has expired: they get the original page.
    time.sleep(2.2)
    rp = returning.new_page()
    rp.goto(url(ttl="2"))
    assert settled(rp)["decision"] == "no experiment on this page"
    assert headline(rp) == "Original headline"
    close_and_flush(rp)
    returning.close()

    # A new visitor gets no experiment.
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto(url())
    settled(page)
    assert page.evaluate("() => window.OpenFrame.assignments()") == []
    close_and_flush(page)
    ctx.close()

    assert visitors() == before, "no exposures while paused"
    set_status("live")


def test_09_snippet_unreachable_page_renders_normally_and_nothing_is_hidden(browser: Browser) -> None:
    ctx = browser.new_context()
    page = ctx.new_page()
    t0 = time.monotonic()
    page.goto(url("/nosnippet"), wait_until="domcontentloaded")
    baseline = time.monotonic() - t0
    ctx.close()

    ctx = browser.new_context()
    ctx.route(f"{ENV.openframe}/**", lambda route: None)  # never respond
    page = ctx.new_page()
    t0 = time.monotonic()
    page.goto(url(), wait_until="domcontentloaded")
    with_hanging_snippet = time.monotonic() - t0
    assert headline(page) == "Original headline"
    assert page.eval_on_selector("#headline", "el => getComputedStyle(el).opacity") == "1"
    assert page.eval_on_selector("html", "el => getComputedStyle(el).opacity") == "1"
    assert with_hanging_snippet < baseline + 0.5, (
        f"{with_hanging_snippet:.3f}s with a hanging snippet, baseline {baseline:.3f}s"
    )
    ctx.close()


@pytest.mark.parametrize("failure", ["500", "hang"])
def test_10_config_failing_or_hanging_shows_the_original_and_records_nothing(browser: Browser, failure: str) -> None:
    before = visitors()
    ctx = browser.new_context()
    ctx.route(
        f"{ENV.openframe}/v1/config**",
        (lambda r: r.fulfill(status=500, body="{}")) if failure == "500" else (lambda r: None),
    )
    page = ctx.new_page()
    page.goto(url())
    page.wait_for_timeout(1500 if failure == "hang" else 500)
    assert headline(page) == "Original headline"
    assert page.eval_on_selector("#headline", "el => getComputedStyle(el).opacity") == "1"
    close_and_flush(page)
    ctx.close()
    assert visitors() == before


def test_11_server_down_valid_cache_still_works_stale_cache_falls_back(browser: Browser) -> None:
    # Within the cache lifetime the variant comes from the cache, even with the server down.
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto(url(of_force=FORCE_B))
    settled(page)
    ctx.route(f"{ENV.openframe}/v1/config**", lambda r: r.abort("connectionrefused"))
    page.goto(url(of_force=FORCE_B))
    assert settled(page)["source"] == "cache"
    assert headline(page) == "New headline"
    ctx.close()

    # Once the cache has expired, a failed fetch means the original page.
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto(url(ttl="1", of_force=FORCE_B))
    settled(page)
    page.goto(url("/nosnippet"))  # leave the page, or its background refresh keeps the cache fresh
    time.sleep(1.2)
    ctx.route(f"{ENV.openframe}/v1/config**", lambda r: r.abort("connectionrefused"))
    page.goto(url(ttl="1"))
    assert settled(page)["decision"] == "config unavailable; original page"
    assert headline(page) == "Original headline"
    ctx.close()


def test_12_config_after_the_deadline_is_ignored(browser: Browser) -> None:
    before = visitors()
    ctx = browser.new_context()

    def slow(route):
        time.sleep(1.8)
        route.continue_()

    ctx.route(f"{ENV.openframe}/v1/config**", slow)
    page = ctx.new_page()
    page.goto(url())
    assert "deadline" in settled(page)["decision"]
    assert headline(page) == "Original headline"
    close_and_flush(page)
    ctx.close()
    assert visitors() == before


def test_13_variant_is_reapplied_after_a_framework_rerender(browser: Browser) -> None:
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto(url("/rerender", of_force=FORCE_B))
    settled(page)
    assert headline(page) == "New headline"
    page.wait_for_timeout(800)  # the page replaces the hero at 400 ms
    assert headline(page) == "New headline"
    assert bg(page) == "rgb(0, 128, 0)"
    reapplies = page.evaluate("() => window.OpenFrame.debug().reapplies")
    assert 1 <= reapplies <= 3
    ctx.close()


def test_14_snippet_stops_when_the_page_keeps_undoing_the_variant(browser: Browser) -> None:
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto(url("/fight", of_force=FORCE_B))
    settled(page)
    page.wait_for_function("() => window.OpenFrame.debug().conflicts.length > 0", timeout=5000)
    first = page.evaluate("() => window.OpenFrame.debug().reapplies")
    page.wait_for_timeout(1000)
    assert first <= 11
    assert page.evaluate("() => window.OpenFrame.debug().reapplies") == first, "kept re-applying after the conflict"
    ctx.close()


def test_15_snippet_refuses_unsafe_ops_even_from_a_tampered_config(browser: Browser) -> None:
    evil = {
        **copy.deepcopy(EXPERIMENT),
        "id": "evil",
        "pages": ["/"],
        "version": 1,
        "epoch": 1,
        "variants": [
            {"id": "control", "weight": 1, "ops": []},
            {
                "id": "x",
                "weight": 1,
                "ops": [
                    {"op": "setAttr", "selector": "#buy", "name": "href", "value": "javascript:alert(1)"},
                    {"op": "setAttr", "selector": "#buy", "name": "onclick", "value": "alert(1)"},
                    {
                        "op": "createElement",
                        "selector": "body",
                        "position": "beforeend",
                        "tag": "script",
                        "text": "window.pwned=1",
                    },
                    {"op": "setStyle", "selector": "#buy", "styles": {"position": "fixed"}},
                    {
                        "op": "insertHTML",
                        "selector": "body",
                        "position": "beforeend",
                        "html": "<img src=x onerror=alert(1)>",
                    },
                ],
            },
        ],
    }
    ctx = browser.new_context()
    ctx.route(
        f"{ENV.openframe}/v1/config**",
        lambda r: r.fulfill(
            status=200, content_type="application/json", body=json.dumps({"site": ENV.site_id, "experiments": [evil]})
        ),
    )
    page = ctx.new_page()
    page.goto(url(of_force="evil:x"))
    d = settled(page)
    assert page.get_attribute("#buy", "href") == "/thanks"
    assert page.get_attribute("#buy", "onclick") is None
    assert page.evaluate("() => window.pwned") is None
    assert page.query_selector("img") is None
    assert page.eval_on_selector("#buy", "el => getComputedStyle(el).position") != "fixed"
    assert len([e for e in d["errors"] if "rejected by runtime rules" in e]) == 5
    ctx.close()


def test_16_changing_the_split_does_not_move_returning_visitors(browser: Browser) -> None:
    # Visitors assigned under 50/50.
    returning: list[tuple[BrowserContext, str]] = []
    for _ in range(8):
        ctx = browser.new_context()
        page = ctx.new_page()
        page.goto(url())
        settled(page)
        a = assignment(page)
        assert a["epoch"] == 1
        returning.append((ctx, a["variant"]))
        close_and_flush(page)

    # New split: epoch 2.
    changed = copy.deepcopy(EXPERIMENT)
    changed["variants"][0]["weight"], changed["variants"][1]["weight"] = 10, 90
    code, body = api("POST", f"/v1/experiments?site={ENV.site_id}", changed)
    assert code == 201 and body["epoch"] == 2
    epoch2_before = sum(v["visitors"] for e in results()["epochs"] if e["epoch"] == 2 for v in e["variants"].values())

    # Returning visitors (config cache cleared, assignment kept) keep their variant and epoch.
    for ctx, variant in returning:
        page = ctx.new_page()
        page.goto(url("/nosnippet"))
        page.evaluate(f"() => localStorage.removeItem('of_cfg:{ENV.site_id}')")
        page.goto(url())
        assert settled(page)["source"] == "network"
        a = assignment(page)
        assert (a["variant"], a["epoch"]) == (variant, 1)
        close_and_flush(page)
        ctx.close()

    # New visitors are assigned in epoch 2.
    for _ in range(6):
        ctx = browser.new_context()
        page = ctx.new_page()
        page.goto(url())
        settled(page)
        assert assignment(page)["epoch"] == 2
        close_and_flush(page)
        ctx.close()

    epoch2_after = sum(v["visitors"] for e in results()["epochs"] if e["epoch"] == 2 for v in e["variants"].values())
    assert epoch2_after - epoch2_before == 6, "only the new visitors belong to epoch 2"
