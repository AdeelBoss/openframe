"""Browser acceptance fixtures: a real OpenFrame API and a separate "customer site" on another origin,
both served from background threads, plus a real browser (on Windows, the installed Microsoft Edge).

    docker compose up -d postgres
    uv run pytest -m acceptance
"""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Self
from urllib.parse import parse_qs, urlsplit

import pytest
import uvicorn
from fastapi import FastAPI

HERO = (
    '<section class="hero"><h1 id="headline">Original headline</h1>'
    '<a id="buy" class="btn" href="/thanks" style="background-color: rgb(0, 0, 255)">Buy now</a></section>'
)
HERO_INNER = HERO.removeprefix('<section class="hero">').removesuffix("</section>")


class ServerThread:
    """Runs an ASGI app with uvicorn on a free port in a background thread."""

    def __init__(self, app: FastAPI) -> None:
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="off"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> str:
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("API server did not start")
            time.sleep(0.02)
        port = self.server.servers[0].sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{port}"

    def __exit__(self, *exc: object) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)


class CustomerSite:
    """Plain pages carrying the install tag, on their own origin. ``?ttl=N`` sets data-cache-ttl."""

    def __init__(self) -> None:
        self.site_id = ""
        self.openframe = ""
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:  # quiet
                pass

            def do_GET(self) -> None:
                url = urlsplit(self.path)
                ttl = parse_qs(url.query).get("ttl", [""])[0]
                tag = f'<script async src="{site.openframe}/of.js" data-site="{site.site_id}"{f" data-cache-ttl={ttl!r}" if ttl else ""}></script>'
                pages = {
                    "/": HERO,
                    "/thanks": "<h1>Thanks</h1>",
                    # A framework re-render: the hero is replaced once, after the variant was applied.
                    "/rerender": HERO
                    + f"<script>setTimeout(function(){{document.querySelector('.hero').innerHTML={HERO_INNER!r};}},400)</script>",
                    # A page that keeps resetting the headline: the snippet must give up, not loop forever.
                    "/fight": HERO + "<script>setInterval(function(){var h=document.getElementById('headline');"
                    "if(h&&h.textContent!=='Original headline')h.textContent='Original headline';},30)</script>",
                }
                if url.path == "/nosnippet":
                    body, head = HERO, ""
                elif url.path in pages:
                    body, head = pages[url.path], tag
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                html = f"<!doctype html><html><head><meta charset='utf-8'><title>Shop</title>{head}</head><body>{body}</body></html>"
                data = html.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> Self:
        self.thread.start()
        return self

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def __exit__(self, *exc: object) -> None:
        self.httpd.shutdown()


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args: dict) -> dict:
    if sys.platform == "win32":
        return {**browser_type_launch_args, "channel": "msedge"}
    return browser_type_launch_args


@pytest.fixture(scope="module")
def customer_site() -> Iterator[CustomerSite]:
    with CustomerSite() as site:
        yield site
