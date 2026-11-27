# One image for the backend. Entry points: the API now; the worker (orchestrator + agents) later.
FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    OPENFRAME_SNIPPET_PATH=/app/snippet/of.js \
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

RUN useradd --create-home --uid 10001 openframe
USER openframe
EXPOSE 4000
CMD ["sh", "-c", "alembic upgrade head && uvicorn openframe.api.app:create_app --factory --host 0.0.0.0 --port 4000"]
