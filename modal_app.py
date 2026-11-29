"""OpenFrame on Modal: the API, the on-demand worker and the isolated browser.

    uvx modal deploy modal_app.py          # deploy or update everything
    uvx modal run modal_app.py::migrate    # apply database migrations (before the first deploy, and after new ones)

Secrets never come from files. Each service reads only its own Modal Secret, created in the Modal
dashboard (see DEPLOY.md):

    openframe-api      database URL, Redis URL, admin token, access codes, public URL
    openframe-worker   database URL, Redis URL, LiteLLM URL and key, browser URL and token, models
    openframe-browser  its own token, nothing else

Only these folders go into the images: src/openframe, snippet, migrations and alembic.ini, plus the
pyproject.toml and uv.lock that `uv sync` installs from. Your .env stays on your computer, and in
production OPENFRAME_ENV=production makes the code ignore any .env file anyway.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import modal

ROOT = Path(__file__).resolve().parent
APP_NAME = "openframe"

app = modal.App(APP_NAME)
data = modal.Volume.from_name("openframe-data", create_if_missing=True)

api_secret = modal.Secret.from_name("openframe-api")
worker_secret = modal.Secret.from_name("openframe-worker")
browser_secret = modal.Secret.from_name("openframe-browser")

#: Modal skips a deploy when no code changed, and a changed Secret doesn't count, so running containers
#: would keep the old values. After changing a secret, deploy with a new value to restart them:
#:     OPENFRAME_RELOAD=$(date +%s) uvx modal deploy modal_app.py
RELOAD_ENV = {"OPENFRAME_RELOAD": os.environ.get("OPENFRAME_RELOAD", "")}

#: Not secret: how the code behaves on Modal.
RUNTIME_ENV = {
    "OPENFRAME_ENV": "production",
    "OPENFRAME_DATA_DIR": "/data",
    "OPENFRAME_SNIPPET_PATH": "/app/snippet/of.js",
    "PYTHONUNBUFFERED": "1",
    # Few Redis commands while idle, to stay inside Upstash's free allowance.
    "OPENFRAME_RELAY_INTERVAL_SECONDS": "1",
    "OPENFRAME_RECLAIM_INTERVAL_SECONDS": "15",
    "OPENFRAME_INBOX_BLOCK_MS": "5000",
}

IGNORE = ["**/__pycache__", "**/*.pyc", "**/.env", "**/.env.*"]


def _deps(image: modal.Image) -> modal.Image:
    # Only pyproject.toml and uv.lock are sent for this step: the exact locked versions, no dev tools.
    return image.uv_sync(str(ROOT), frozen=True).env(RUNTIME_ENV)


def _code(image: modal.Image) -> modal.Image:
    return (
        image.add_local_dir(ROOT / "src" / "openframe", "/root/openframe", ignore=IGNORE)
        .add_local_dir(ROOT / "snippet", "/app/snippet", ignore=IGNORE)
        .add_local_dir(ROOT / "migrations", "/app/migrations", ignore=IGNORE)
        .add_local_file(ROOT / "alembic.ini", "/app/alembic.ini")
    )


base_image = _code(_deps(modal.Image.debian_slim(python_version="3.13")))
browser_image = _code(
    _deps(modal.Image.debian_slim(python_version="3.13").apt_install("libatomic1")).run_commands(
        "python -m playwright install --with-deps chromium"
    )
)

log = logging.getLogger("openframe.modal")


class ReloadVolume:
    """ASGI wrapper: the worker writes screenshots and live-visit files to the shared volume; this
    container sees them after a reload. At most one reload every few seconds, only for reads."""

    SKIP = ("/v1/collect", "/v1/config", "/of.js")

    def __init__(self, inner, volume: modal.Volume, every: float = 3.0) -> None:  # type: ignore[no-untyped-def]
        self.inner, self.volume, self.every = inner, volume, every
        self.last = 0.0
        self.lock = asyncio.Lock()

    async def __call__(self, scope, receive, send):  # type: ignore[no-untyped-def]
        is_read = scope["type"] == "http" and scope["method"] == "GET" and not scope["path"].startswith(self.SKIP)
        if is_read and time.monotonic() - self.last >= self.every:
            async with self.lock:
                if time.monotonic() - self.last >= self.every:
                    self.last = time.monotonic()
                    try:
                        await asyncio.to_thread(self.volume.reload)
                    except Exception as exc:  # noqa: BLE001  e.g. a file is being streamed: try next time
                        log.debug("volume reload skipped: %s", exc)
        await self.inner(scope, receive, send)


@app.function(
    image=base_image,
    secrets=[api_secret],
    env=RELOAD_ENV,
    volumes={"/data": data},
    # One container: the rate limits and the daily budget counter live in its memory.
    max_containers=1,
    scaledown_window=300,
)
@modal.concurrent(max_inputs=100)
@modal.asgi_app()
def api():
    from openframe.api.app import create_app
    from openframe.wake import Waker

    waker = Waker(os.environ["OPENFRAME_REDIS_URL"], start=lambda: worker.spawn())
    return ReloadVolume(create_app(wake=waker.wake), data)


@app.function(
    image=base_image,
    secrets=[worker_secret],
    env=RELOAD_ENV,
    volumes={"/data": data},
    max_containers=1,
    timeout=3600,
    # The timed work: task timeouts, approval expiry and the Analyst's hourly check of live experiments.
    schedule=modal.Cron("7 * * * *"),
)
def worker() -> None:
    """Runs until idle (OPENFRAME_WORKER_IDLE_SECONDS, default 60), then stops."""
    from openframe.worker import build_worker

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    w = build_worker(until_idle=float(os.environ.get("OPENFRAME_WORKER_IDLE_SECONDS") or 60))

    async def commit_often() -> None:
        while True:
            await asyncio.sleep(5)
            try:
                await asyncio.to_thread(data.commit)  # so the API sees screenshots while visits run
            except Exception as exc:  # noqa: BLE001  the next commit retries
                log.warning("volume commit failed: %s", exc)

    async def main() -> None:
        committer = asyncio.create_task(commit_often())
        try:
            await w.run()
        finally:
            committer.cancel()
            await asyncio.to_thread(data.commit)

    asyncio.run(main())


@app.function(
    image=browser_image,
    secrets=[browser_secret],
    env=RELOAD_ENV,
    # Visits are kept in this container's memory between requests, so there must be exactly one.
    max_containers=1,
    scaledown_window=600,
    memory=2048,
    timeout=600,
)
@modal.concurrent(max_inputs=20)
@modal.asgi_app()
def browser():
    from openframe.browser.service import create_browser_app

    return create_browser_app()


@app.function(image=base_image, secrets=[api_secret], timeout=600)
def migrate() -> None:
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd="/app", check=True)
