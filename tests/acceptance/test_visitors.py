"""Simulated visitors acceptance gate: a real browser visit is read-only and stays on the site.

A local two-page shop records every request it receives. A visitor may click, type, scroll and go
back, but no form submission (POST) may ever reach the shop, links to other sites are refused, and
links that open new tabs stay in the same tab.

    uv run pytest -m acceptance tests/acceptance/test_visitors.py

The browser-container test runs only when OPENFRAME_TEST_BROWSER_URL points at it.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from openframe.agents.runtime import TaskContext
from openframe.agents.visitor import Decision, Persona, VisitorAgent
from openframe.browser.crawler import CrawlError
from openframe.browser.service import HttpVisitBrowser
from openframe.browser.visit import PageState, VisitBrowser
from openframe.db import Project, Task, VisitSessionRow
from openframe.schemas.events import Envelope
from openframe.security.urls import UrlPolicy

from .test_milestone2 import CHANNEL, run

pytestmark = pytest.mark.acceptance


class Shop(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        self.hits: list[tuple[str, str]] = []
        shop = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def _serve(self) -> None:
                shop.hits.append((self.command, self.path))
                port = shop.server_address[1]
                pages = {
                    "/": (
                        "<h1>Small-batch coffee</h1><p>Roasted every Monday.</p>"
                        '<a id="pricing" href="/pricing">See prices</a> '
                        '<a id="tab" href="/pricing?tab=1" target="_blank">Prices in a new tab</a> '
                        f'<a id="away" href="http://localhost:{port}/elsewhere">Our partner site</a>'
                        '<form method="post" action="/signup"><input id="email" name="email" placeholder="Email">'
                        '<button id="join">Join</button></form>'
                        '<div style="height:3000px"></div><p id="bottom">Footer</p>'
                    ),
                    "/pricing": "<h1>Prices</h1><p>250 g: 12 EUR</p>",
                }
                body = pages.get(self.path.split("?")[0])
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                data = f"<!doctype html><html><head><title>Shop</title></head><body>{body}</body></html>".encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = _serve
            do_POST = _serve

        super().__init__(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


@pytest.fixture(scope="module")
def shop() -> Iterator[Shop]:
    server = Shop()
    yield server
    server.shutdown()


def browser(shop: Shop) -> VisitBrowser:
    port = shop.server_address[1]
    # localhost is allowed too, so that only the visitor's same-site rule can refuse it.
    hosts = frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})
    return VisitBrowser(UrlPolicy(allow_hosts=hosts), channel=CHANNEL)


def ref(state: PageState, text: str) -> int:
    return next(e["ref"] for e in state.elements if text in e["text"])


def test_01_a_visit_reads_clicks_scrolls_and_goes_back(shop: Shop) -> None:
    async def scenario() -> list[PageState]:
        b = browser(shop)
        try:
            visit, first = await b.open(shop.origin + "/", "desktop")
            down = await visit.act({"action": "scroll", "direction": "down"})
            top = await visit.act({"action": "scroll", "direction": "up"})
            clicked = await visit.act({"action": "click", "ref": ref(top, "See prices")})
            back = await visit.act({"action": "back"})
            missing = await visit.act({"action": "click", "ref": 999})
            await visit.close()
            return [first, down, top, clicked, back, missing]
        finally:
            await b.close()

    first, down, top, clicked, back, missing = run(scenario())
    assert first.title == "Shop" and first.screenshot.startswith(b"\x89PNG")
    assert {e["kind"] for e in first.elements} >= {"link", "field", "button"}
    assert "Small-batch coffee" in first.text
    assert down.scroll_y > 0 and top.scroll_y == 0
    assert clicked.url.endswith("/pricing") and "new page opened" in clicked.note and "12 EUR" in clicked.text
    assert back.url == shop.origin + "/" and back.note == "went back"
    assert "no element number 999" in missing.note


def test_02_forms_are_never_submitted(shop: Shop) -> None:
    async def scenario() -> PageState:
        b = browser(shop)
        try:
            visit, first = await b.open(shop.origin + "/", "mobile")
            typed = await visit.act({"action": "type", "ref": ref(first, "Email"), "text": "test@example.com"})
            assert 'typed "test@example.com"' in typed.note
            submitted = await visit.act({"action": "click", "ref": ref(typed, "Join")})
            await visit.close()
            return submitted
        finally:
            await b.close()

    shop.hits.clear()
    after = run(scenario())
    assert not [h for h in shop.hits if h[0] == "POST"], shop.hits
    assert any("read-only visit" in b and "POST" in b for b in after.blocked)
    assert after.url == shop.origin + "/" and "not allowed" in after.note  # not stranded on an error page


def test_03_other_sites_are_refused_and_new_tabs_stay_in_the_tab(shop: Shop) -> None:
    async def scenario() -> tuple[PageState, PageState]:
        b = browser(shop)
        try:
            visit, first = await b.open(shop.origin + "/", "desktop")
            away = await visit.act({"action": "click", "ref": ref(first, "partner")})
            tab = await visit.act({"action": "click", "ref": ref(away, "new tab")})
            await visit.close()
            return away, tab
        finally:
            await b.close()

    shop.hits.clear()
    away, tab = run(scenario())
    assert any("left the site" in b and "localhost" in b for b in away.blocked)
    assert away.url == shop.origin + "/" and "not allowed" in away.note
    assert not any(path.startswith("/elsewhere") for _, path in shop.hits)
    assert tab.url.endswith("/pricing?tab=1")  # same tab: the visit can see where the link led


def test_04_unsafe_start_addresses_fail_before_a_browser_starts() -> None:
    b = VisitBrowser(UrlPolicy(allow_hosts=frozenset()), channel=CHANNEL)
    for url in ("http://127.0.0.1:9/", "http://169.254.169.254/latest/meta-data/", "file:///etc/passwd"):
        with pytest.raises(CrawlError) as err:
            run(b.open(url, "desktop"))
        assert err.value.kind == "blocked"
    assert b._browser is None


class ScriptedVisitor:
    """Clicks to the prices, tries to submit the form on the way, then reports success."""

    async def personas(self, url: str, page_text: str, goal: str | None, count: int) -> list[Persona]:
        return [Persona("Price checker", "mobile", goal or "Find the price")]

    async def decide(self, persona: Persona, state: PageState, history: list[dict], step: int) -> Decision:
        if step == 1:
            return Decision("type", "Let me join first", ref=ref(state, "Email"), text="a@example.com")
        if step == 2:
            return Decision("click", "Join", ref=ref(state, "Join"), struggle="Joining did nothing")
        if step == 3:
            return Decision("click", "Prices", ref=ref(state, "See prices"))
        return Decision("done", "Found it: 12 EUR", success=True)


def test_05_a_visitor_agent_records_a_real_session(shop: Shop, store, tmp_path: Path) -> None:
    with store.sessions.begin() as s:
        s.add(
            Project(
                id="prj_visit",
                site_id="demo",
                start_url=shop.origin + "/",
                goal_metric="conversions",
                state="VISITING",
                data={"visitors": 1, "visitor_goal": "Find the price of 250 g"},
            )
        )
    agent = VisitorAgent(ScriptedVisitor(), browser(shop), store.sessions, tmp_path)
    deadline = datetime.now(UTC) + timedelta(minutes=5)
    task = Task(
        id="tsk_visit",
        project_id="prj_visit",
        kind="visit",
        agent="visitor",
        status="running",
        attempt=1,
        input_refs=[],
        deadline_at=deadline,
    )
    assignment = Envelope.model_validate(
        {
            "type": "task.assigned",
            "producer": "orchestrator",
            "to": "visitor",
            "project_id": "prj_visit",
            "task_id": "tsk_visit",
            "correlation_id": "tsk_visit",
            "payload": {"kind": "visit", "input_refs": [], "attempt": 1, "deadline_at": deadline.isoformat()},
        }
    )
    ctx = TaskContext("visitor", assignment, task)

    async def go() -> list:
        try:
            return await agent.perform(ctx)
        finally:
            await agent.browser.close()  # type: ignore[attr-defined]

    shop.hits.clear()
    (env,) = run(go())
    assert env.type == "session.recorded" and env.payload["outcome"] == "succeeded"
    assert env.payload["struggles"] == ["Step 2: Joining did nothing"]
    with store.sessions() as s:
        row = s.get(VisitSessionRow, env.payload["session_id"])
        assert row is not None and row.task == "Find the price of 250 g" and len(row.steps) == 4
        assert [st["action"] for st in row.steps] == ["type", "click", "click", "done"]
        assert row.steps[1]["result"] and row.steps[3]["url"].endswith("/pricing")
        assert all(Path(st["screenshot"]).exists() for st in row.steps)
    assert not [h for h in shop.hits if h[0] == "POST"]


@pytest.mark.skipif(not os.environ.get("OPENFRAME_TEST_BROWSER_URL"), reason="needs the browser container")
def test_06_browser_container_visits_public_sites_and_refuses_internal_ones() -> None:
    remote = HttpVisitBrowser(os.environ["OPENFRAME_TEST_BROWSER_URL"])

    async def scenario() -> PageState:
        visit, first = await remote.open("https://example.com/", "mobile")
        await visit.close()
        return first

    first = run(scenario())
    assert first.screenshot.startswith(b"\x89PNG") and first.title == "Example Domain"
    for url in ("http://api:4000/demo/", "http://169.254.169.254/latest/meta-data/"):
        with pytest.raises(CrawlError) as err:
            run(remote.open(url, "desktop"))
        assert err.value.kind == "blocked"


def test_07_the_variant_side_of_a_comparison_sees_the_change_on_the_start_page_only(shop: Shop) -> None:
    ops = [{"op": "setText", "selector": "h1", "text": "Prices from 12 EUR"}]

    async def scenario() -> tuple[PageState, PageState, PageState]:
        b = browser(shop)
        try:
            original, plain = await b.open(shop.origin + "/", "desktop")
            await original.close()
            visit, changed = await b.open(shop.origin + "/", "desktop", ops)
            other = await visit.act({"action": "click", "ref": ref(changed, "See prices")})
            await visit.close()
            return plain, changed, other
        finally:
            await b.close()

    plain, changed, other = run(scenario())
    assert "Small-batch coffee" in plain.text and "Prices from 12 EUR" not in plain.text
    assert "Prices from 12 EUR" in changed.text and "Small-batch coffee" not in changed.text
    assert other.url.endswith("/pricing") and "Prices" in other.text and "12 EUR" in other.text
    assert "Prices from 12 EUR" not in other.text  # other pages are left as they are
