"""Applied changes reach a site through its snippet: a real API, a customer page on another origin with
the snippet tag, and real browsers. The page's own files never change.

- every visitor gets the applied change, and a removed one is gone on the next page view;
- OpenFrame's own agents (experiments and events off) see the page as visitors do, change included;
- a preview or a comparison's variant side shows the new change on top of the applied one.

    docker compose up -d postgres
    uv run pytest -m acceptance tests/acceptance/test_applied_changes.py
"""

from __future__ import annotations

import pytest
from selectolax.lexbor import LexborHTMLParser

from openframe.api.app import create_app
from openframe.browser.crawler import Crawler
from openframe.browser.visit import VisitBrowser
from openframe.security.urls import UrlPolicy
from openframe.settings import Settings
from openframe.store import Store

from .conftest import CustomerSite, ServerThread
from .test_milestone2 import CHANNEL, run

pytestmark = pytest.mark.acceptance

APPLIED = [{"op": "setText", "selector": "#headline", "text": "Roasted every Monday"}]
NEW = [{"op": "setText", "selector": "#headline", "text": "Fresh beans, every week"}]


def headline(html: str) -> str:
    node = LexborHTMLParser(html).css_first("#headline")
    return node.text() if node else ""


def test_applied_changes_reach_every_visitor_through_the_snippet(store: Store, customer_site: CustomerSite) -> None:
    app = create_app(Settings(admin_token="t", public_url="http://openframe.test"), store)
    with ServerThread(app) as api:
        site = store.save_site(name="Shop", origins=[customer_site.origin], allow_http=True)
        customer_site.site_id, customer_site.openframe = site.id, api
        hosts = frozenset({customer_site.origin.removeprefix("http://"), api.removeprefix("http://")})
        crawler = Crawler(UrlPolicy(allow_hosts=hosts), channel=CHANNEL)
        page = customer_site.origin + "/"

        # Before: the original page.
        assert headline(run(crawler.crawl(page)).html) == "Original headline"

        change = store.apply_change(site_id=site.id, pages=["/"], ops=APPLIED, variant_id="v1", project_id="p1")
        assert change.startswith("chg_")

        # The Scout (experiments and events off) sees the page as visitors do: with the change.
        assert headline(run(crawler.crawl(page)).html) == "Roasted every Monday"
        # Other pages are left alone.
        assert "Thanks" in run(crawler.crawl(customer_site.origin + "/thanks")).html

        async def visits() -> tuple[str, str]:
            browser = VisitBrowser(UrlPolicy(allow_hosts=hosts), channel=CHANNEL)
            try:
                plain, state = await browser.open(page, "desktop")
                await plain.close()
                variant, changed = await browser.open(page, "desktop", NEW)
                await variant.close()
                return state.text, changed.text
            finally:
                await browser.close()

        async def ordinary_visitor() -> tuple[str, int]:
            from playwright.async_api import async_playwright

            async with async_playwright() as p:
                b = await (p.chromium.launch(channel=CHANNEL) if CHANNEL else p.chromium.launch())
                try:
                    tab = await b.new_page()
                    configs: list[str] = []
                    tab.on("request", lambda r: configs.append(r.url) if "/v1/config" in r.url else None)
                    await tab.goto(page)
                    await tab.wait_for_function("() => window.openframeApplied === true", timeout=6000)
                    return (await tab.text_content("#headline")) or "", len(configs)
                finally:
                    await b.close()

        # An ordinary visitor (experiments on) gets it too, from the one config request the snippet makes.
        text, config_requests = run(ordinary_visitor())
        assert text == "Roasted every Monday" and config_requests == 1

        # A visitor sees the applied change; a comparison's variant side sees the new change on top.
        live_text, variant_text = run(visits())
        assert "Roasted every Monday" in live_text
        assert "Fresh beans, every week" in variant_text and "Roasted every Monday" not in variant_text

        # Removed: the next page view shows the original again. Nothing else was published.
        assert store.remove_applied(site.id) == 1
        assert headline(run(crawler.crawl(page)).html) == "Original headline"
        assert store.snippet_config(site.id) == []


def test_a_page_without_the_snippet_is_measured_without_waiting(customer_site: CustomerSite) -> None:
    import time

    crawler = Crawler(UrlPolicy(allow_hosts=frozenset({customer_site.origin.removeprefix("http://")})), channel=CHANNEL)
    started = time.monotonic()
    result = run(crawler.crawl(customer_site.origin + "/nosnippet"))
    assert headline(result.html) == "Original headline"
    assert time.monotonic() - started < 12  # no 4 s wait for a snippet that isn't there
