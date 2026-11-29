# One codebase, two images built from it:
#   api      (default) FastAPI; later also the worker entry point
#   browser  Playwright + Chromium for the Scout, previews and QA; runs isolated
FROM python:3.13-slim AS base

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    OPENFRAME_SNIPPET_PATH=/app/snippet/of.js \
    OPENFRAME_DATA_DIR=/data \
    PYTHONUNBUFFERED=1

WORKDIR /app
# Dependencies first, so code changes don't reinstall them.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev
COPY snippet ./snippet
COPY migrations ./migrations
COPY alembic.ini ./
RUN useradd --create-home --uid 10001 openframe && mkdir -p /data && chown openframe /data

FROM base AS browser
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
# Playwright's bundled Node needs libatomic, which the slim image lacks.
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 && rm -rf /var/lib/apt/lists/* \
    && playwright install --with-deps chromium && chmod -R a+rx /ms-playwright
USER openframe
EXPOSE 4100
CMD ["uvicorn", "openframe.browser.service:create_browser_app", "--factory", "--host", "0.0.0.0", "--port", "4100"]

FROM base AS api
USER openframe
EXPOSE 4000
CMD ["sh", "-c", "alembic upgrade head && uvicorn openframe.api.app:create_app --factory --host 0.0.0.0 --port 4000"]
