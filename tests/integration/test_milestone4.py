"""Milestone 4 acceptance gate: Builder and QA.

- The Builder generates structured patches, checked before they leave the agent.
- Variants are previewed on the real page with the snippet's own code.
- QA tests desktop and mobile, and can reject a variant.
- The Builder revises based on QA's feedback.
- Changes are linked to the original finding.

The Scout and QA Guard use a real browser against a local shop page; the Builder's model is scripted.
    docker compose up -d postgres redis
    uv run pytest -m acceptance tests/integration/test_milestone4.py
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from sqlalchemy import select

from openframe.agents.builder import BuilderAgent
from openframe.agents.qa import QAAgent
from openframe.agents.team import AuditorAgent, ScoutAgent, StrategistAgent
from openframe.browser.crawler import Crawler
from openframe.db import MessageRow, VariantRow
from openframe.security.urls import UrlPolicy
from openframe.store import ScanStore

from .fakes import FakeAuditor, FakeStrategist, ScriptedAgent, ScriptedBuilder

pytestmark = pytest.mark.acceptance
CHANNEL = "msedge" if sys.platform == "win32" else None

PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<style>body{font-family:sans-serif;margin:0;background:#fff;color:#222}.hero{padding:40px 20px}
.btn{display:inline-block;padding:12px 20px;background:#6b3b1f;color:#fff;text-decoration:none;margin:4px}</style>
</head><body><section class="hero"><h1 id="headline">Coffee</h1><p>Roasted every Monday.</p>
<a class="btn" id="a" href="/shop">Shop</a><a class="btn" id="b" href="/sub">Subscribe</a><a class="btn" id="c" href="/cafes">Cafés</a>
</section></body></html>"""


@pytest.fixture(scope="module")
def shop() -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            body = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/"
    server.shutdown()


def dom_finding(fid: str) -> dict:
    return {
        "id": fid,
        "category": "conversion",
        "priority": "high",
        "page_url": "",
        "observation": "Hero contains 3 buttons with the same styling",
        "evidence": [
            {"type": "dom", "selector": "section.hero a.btn", "expected_count": 3},
            {"type": "screenshot", "screenshot_id": "desktop", "bbox": [0, 0, 100, 50]},
        ],
        "inference": "Visitors face competing choices before the value is clear",
        "heuristic": "single_primary_action",
        "proposed_change": "Keep one primary button and style the others as links",
        "predicted_effect": {"metric": "primary_cta_ctr", "direction": "up"},
    }


OVERFLOWING = [{"op": "setStyle", "selector": "#a", "styles": {"padding-left": "600px"}}]
LOW_CONTRAST = [{"op": "setStyle", "selector": "#b", "styles": {"background-color": "#ffffff", "color": "#f2f2f2"}}]
GOOD = [
    {
        "op": "setStyle",
        "selector": "#b",
        "styles": {"background-color": "transparent", "color": "#6b3b1f", "text-decoration": "underline"},
    },
    {
        "op": "setStyle",
        "selector": "#c",
        "styles": {"background-color": "transparent", "color": "#6b3b1f", "text-decoration": "underline"},
    },
    {"op": "setText", "selector": "#a", "text": "Shop this week's beans"},
]


def build_team(shop_url: str, scans: ScanStore, builder: ScriptedBuilder) -> list:
    host = shop_url.removeprefix("http://").rstrip("/")
    crawler = Crawler(UrlPolicy(allow_hosts=frozenset({host})), channel=CHANNEL)
    return [
        ScoutAgent(crawler, scans),
        AuditorAgent(FakeAuditor(first=[dom_finding("f_1")]), scans.sessions),
        StrategistAgent(FakeStrategist(), scans.sessions),
        BuilderAgent(builder, scans.sessions),
        QAAgent(crawler, scans.sessions, scans.data_dir),
        *[ScriptedAgent(n) for n in ("launcher", "analyst", "librarian")],
    ]


def variants(h) -> list[VariantRow]:
    with h.sessions() as s:
        return list(s.scalars(select(VariantRow).order_by(VariantRow.created_at)))


def test_qa_rejects_on_mobile_and_the_builder_revises_with_the_feedback(
    harness_factory, scans: ScanStore, shop: str
) -> None:
    builder = ScriptedBuilder(OVERFLOWING, LOW_CONTRAST, GOOD)
    h = harness_factory(build_team(shop, scans, builder))
    h.start(url=shop)
    h.pump(h.state_is("AWAITING_APPROVAL", "FAILED", "NOTHING_TO_TEST"), timeout=120)
    assert h.project().state == "AWAITING_APPROVAL", h.project().failure_reason

    rows = variants(h)
    assert [(v.revision, v.status) for v in rows] == [(0, "failed"), (1, "failed"), (2, "passed")]
    assert any("390px screen" in r for r in rows[0].qa_reasons), rows[0].qa_reasons  # mobile overflow
    assert not any(r.startswith("desktop") for r in rows[0].qa_reasons)  # fine on desktop
    assert any("contrast" in r for r in rows[1].qa_reasons), rows[1].qa_reasons

    # Each revision saw QA's reasons for the attempts before it.
    assert builder.inputs[0].qa_feedback == []
    assert builder.inputs[1].qa_feedback[0]["rejected_because"] == rows[0].qa_reasons
    assert len(builder.inputs[2].qa_feedback) == 2

    # Both viewports were checked, with before and after screenshots.
    passed = rows[-1]
    assert {c["detail"].split(":")[0] for c in passed.qa_checks} == {"desktop", "mobile"}
    assert sorted(passed.screenshots) == ["desktop_after", "desktop_before", "mobile_after", "mobile_before"]
    assert all(Path(p).read_bytes().startswith(b"\x89PNG") for p in passed.screenshots.values())

    # The change is linked to the finding it tests, in the variant and in the messages.
    assert passed.finding_ids == ["f_1"]
    with h.sessions() as s:
        built = s.scalars(select(MessageRow).where(MessageRow.type == "variant.built")).all()
    assert all(m.payload["finding_ids"] == ["f_1"] for m in built)


def test_unsafe_or_off_page_builder_output_never_reaches_qa(harness_factory, scans: ScanStore, shop: str) -> None:
    unsafe = [{"op": "setAttr", "selector": "#a", "name": "href", "value": "javascript:steal()"}]
    missing = [{"op": "setText", "selector": "#hero-video", "text": "Watch"}]
    h = harness_factory(build_team(shop, scans, ScriptedBuilder(unsafe, missing, GOOD)))
    h.start(url=shop)
    h.pump(h.state_is("AWAITING_APPROVAL", "FAILED"), timeout=120)
    assert h.project().state == "AWAITING_APPROVAL"
    rows = variants(h)
    assert len(rows) == 1 and rows[0].ops == GOOD  # the first two attempts were stopped inside the Builder
    with h.sessions() as s:
        failures = [m.payload["detail"] for m in s.scalars(select(MessageRow).where(MessageRow.type == "task.failed"))]
    assert any("unsafe" in f for f in failures) and any("not on the page" in f for f in failures)
