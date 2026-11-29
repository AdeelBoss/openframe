# Deploying OpenFrame: Vercel + Modal + Neon + Upstash

```
Vercel   web/ (Next.js)            ──►  Modal  api      (FastAPI, scales to zero)
Vercel   docker/demo-site (static) ──►         worker   (starts on demand + hourly, stops when idle)
                                               browser  (Playwright, only its own token)
Neon     Postgres   ◄── api, worker
Upstash  Redis      ◄── api (worker lease), worker (message streams)
LiteLLM  models     ◄── worker only
```

## Secrets: the rules

- `.env` is for your laptop only. It is git-ignored, excluded from Docker builds, and never copied into
  a Modal image (`modal_app.py` copies only `src/openframe`, `snippet`, `migrations`, `alembic.ini`,
  `pyproject.toml` and `uv.lock`). On Modal, `OPENFRAME_ENV=production` also makes the code ignore any `.env`.
- Type every secret into the dashboards (Modal Secrets, Vercel environment variables), not into a terminal
  command, so the values don't end up in your shell history.
- Each service gets only what it needs. The browser gets no database or model access.
- Vercel gets **no secrets**: values starting with `NEXT_PUBLIC_` end up in the JavaScript every visitor downloads.
- In production the API and browser refuse to start with a missing, default or short token (under 24 characters).
- Make tokens with: `python -c "import secrets; print(secrets.token_urlsafe(32))"`
- Use a **separate LiteLLM virtual key** for production, with a spending limit set in LiteLLM.

## 1. Neon (Postgres)

Create a project and copy the connection string. Change its start to use the psycopg driver:

```
postgresql+psycopg://USER:PASSWORD@HOST/DB?sslmode=require
```

## 2. Upstash (Redis)

Create a Redis database and copy the TLS URL (`rediss://default:PASSWORD@HOST:6379`).
The worker uses Redis Streams with consumer groups (XREADGROUP, XAUTOCLAIM).

## 3. Modal secrets (dashboard → Secrets → Custom)

| Secret | Keys |
|---|---|
| `openframe-api` | `OPENFRAME_DATABASE_URL`, `OPENFRAME_REDIS_URL`, `OPENFRAME_ADMIN_TOKEN`, `OPENFRAME_PUBLIC_URL` (the api URL from step 4), `OPENFRAME_SEED_DEMO=1`, `OPENFRAME_DEMO_ORIGINS` (demo store URL), `OPENFRAME_DEMO_HOSTS` (demo store host name, e.g. `openframe-demo-sigma.vercel.app`), `OPENFRAME_ACCESS_CODES`, `OPENFRAME_ANALYSES_PER_HOUR`, `OPENFRAME_DAILY_BUDGET_USD`, `OPENFRAME_ANALYSIS_VISITORS` |
| `openframe-worker` | `OPENFRAME_DATABASE_URL`, `OPENFRAME_REDIS_URL`, `OPENFRAME_LLM_BASE_URL`, `OPENFRAME_LLM_API_KEY`, `OPENFRAME_BROWSER_URL` (browser URL from step 4), `OPENFRAME_BROWSER_TOKEN`, `OPENFRAME_DEMO_HOSTS` (demo store host name), `OPENFRAME_MODEL_*`, `OPENFRAME_PRICE_*`, `OPENFRAME_PROJECT_BUDGET_USD`, `OPENFRAME_COMPARE_VISITORS`, `OPENFRAME_ANALYST_INTERVAL_SECONDS=3600` |
| `openframe-browser` | `OPENFRAME_BROWSER_TOKEN` (same value as in the worker) |

No `ANTHROPIC_API_KEY` anywhere: the worker uses LiteLLM.

## 4. Deploy the backend

```
uvx modal setup                         # once: log in
uvx modal run modal_app.py::migrate     # create the tables in Neon
uvx modal deploy modal_app.py
```

The deploy prints two URLs, `…--openframe-api.modal.run` and `…--openframe-browser.modal.run`.
Put them in the secrets (`OPENFRAME_PUBLIC_URL`, `OPENFRAME_BROWSER_URL`) and deploy once more.
Set `OPENFRAME_DEMO_ORIGINS` before the API's first start: the demo site is created only once.

## 5. Vercel

**Frontend:** import the repo, Root Directory `web`. Environment variables:
`NEXT_PUBLIC_API_URL` = the api URL, `NEXT_PUBLIC_DEMO_URL` = the demo store URL.

**Demo store:** a second Vercel project from the same repo, Root Directory `docker/demo-site`,
no framework. First replace `YOUR-MODAL-WORKSPACE` in `docker/demo-site/vercel.json` with your Modal
workspace name, so the snippet's requests reach the API.

## How the on-demand worker runs

- After a successful POST (except the snippet's `/v1/collect`), the API starts the worker unless one
  holds the lease `openframe:worker:lease` in Redis.
- A schedule also starts it every hour, at minute 7, for task timeouts, approval expiry and the
  Analyst's hourly check of live experiments.
- It stops after `OPENFRAME_WORKER_IDLE_SECONDS` (60) with nothing to do. A running Analyst counts as
  idle while it waits for its next check; the next worker picks the task up again.
- Restarting is safe by design: state is in Postgres, unfinished deliveries are reclaimed.

## Known limits

- **Free plans change.** Check the current Modal credits and the Upstash and Neon allowances.
  An idle hourly run uses a few hundred Redis commands and wakes Neon for a few minutes.
- **The first request after a quiet period is slow** (cold start of the API, the worker and Chromium).
- **The browser can't be firewalled on Modal.** The URL policy refuses private addresses on every
  request, but there is no network egress firewall like the compose file recommends. Keep
  `OPENFRAME_ACCESS_CODES` set so only people you invite can submit URLs.
- **The API runs one container** (`max_containers=1`) because its rate limits live in memory.
