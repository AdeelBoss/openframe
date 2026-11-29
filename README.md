# OpenFrame

A multi-agent AI conversion-optimization system. Agents audit a website, propose evidence-backed
changes, build variants, and run A/B tests on the live site through a single script tag.

Blueprint: architecture, event catalog, state machine and milestones are in the project blueprint.

## Status

| Milestone | State |
|---|---|
| 1. Live snippet foundation | **Passing** — 17 browser tests |
| 2. Website intelligence (Scout, Auditor, validator) | **Passing** — 14 tests; the real-Claude audit test runs once `ANTHROPIC_API_KEY` is set |
| 3. Agent collaboration (Redis Streams + outbox, state machine) | **Passing** — 25 tests against Postgres and Redis |
| 4. Builder and QA | **Passing** — 2 browser tests + unit tests |
| 5. Approval and experiments (fixed split) | **Passing** — 5 tests, one in a real browser |
| 6. Competition demo (simulator, Analyst, Librarian) | **Passing** — 4 tests + 9 statistics validation tests |

## Stack

Python 3.13 (`uv`), FastAPI, Pydantic v2, PostgreSQL (SQLAlchemy 2 + psycopg 3, Alembic),
Redis Streams, Playwright, pytest. The snippet is dependency-free JavaScript.

## Layout

| Path | What it is |
|---|---|
| `snippet/of.js` | The script customers add to their site |
| `src/openframe/schemas/ops.py` | Allowed page changes and experiments |
| `src/openframe/schemas/evidence.py` | Findings and the evidence validator |
| `src/openframe/schemas/events.py` | The event catalog: every message allowed on the bus |
| `src/openframe/security/urls.py` | URL policy: SSRF protection for every crawler request |
| `src/openframe/browser/` | The Scout's crawler, its in-page measurements, and the browser container's API |
| `src/openframe/agents/auditor.py` | The Auditor (Claude) |
| `src/openframe/pipeline/scan.py` | Scout -> Auditor -> validator, with one revision round |
| `src/openframe/bus.py` | Transactional outbox, Redis Streams relay, deduplicating inboxes |
| `src/openframe/orchestrator.py` | The project state machine |
| `src/openframe/agents/runtime.py`, `team.py` | How agents run tasks; Scout, Auditor, Strategist, validator |
| `src/openframe/worker.py` | One process: relay, Orchestrator, sweeper, validator, agents |
| `src/openframe/agents/builder.py` | Builder (Claude): structured page changes, checked before they leave |
| `src/openframe/agents/qa.py` | QA Guard: previews on desktop and mobile; optional Claude claim check |
| `src/openframe/agents/experiments.py` | Launcher, Analyst + simulator, Librarian (all code, no model) |
| `src/openframe/stats.py` | Bayesian analysis stratified by epoch, SRM, stopping rules, allocation |
| `src/openframe/api/app.py` | HTTP API |
| `src/openframe/store.py`, `db.py` | Data access and tables; migrations in `migrations/` |
| `tests/unit`, `tests/acceptance` | Unit tests; milestone acceptance tests in a real browser |

## Run it

Needs Docker (Postgres and Redis run there) and `uv`.

```sh
docker compose up -d postgres redis    # Postgres on 127.0.0.1:15432, Redis on 127.0.0.1:16379
uv sync
uv run alembic upgrade head
OPENFRAME_SEED_DEMO=1 uv run uvicorn openframe.api.app:create_app --factory --port 4000
```

Or everything in containers: `docker compose up -d --build`.

- Demo store: http://localhost:4000/demo/
- Preview the variant (records nothing): http://localhost:4000/demo/?of_force=hero_single_cta:single_cta
- Results: `curl -H "Authorization: Bearer dev-token" "http://localhost:4000/v1/results?site=demo"`

Tests (they use the separate `openframe_test` database):

```sh
uv run pytest                  # unit and integration tests (Postgres and Redis must be running)
uv run pytest -m acceptance    # Milestone 1 and 2 gates in a real browser (installed Edge on Windows)
OPENFRAME_TEST_BROWSER_URL=http://127.0.0.1:4100 uv run pytest -m acceptance   # also checks the browser container
uv run ruff check src tests && uv run mypy src --ignore-missing-imports
```

After changing the allowlists in `ops.py`, run `uv run python -m openframe.tools.sync_snippet_rules`.

Ports 15432 and 16379 avoid Windows' reserved port ranges and other local Redis containers. Override
them with `OPENFRAME_PG_PORT` and `OPENFRAME_REDIS_PORT`. Set `OPENFRAME_ADMIN_TOKEN` and
`OPENFRAME_PUBLIC_URL` for anything other than local development.

## The analysis page (web/)

A Next.js app: paste a URL, then watch the agents work (Scout, Auditor, Validator, Strategist, Builder,
QA Guard), with the page health score, findings marked verified or rejected, ranked test ideas, and a
before/after preview of the best change. An analysis never publishes anything; it ends in REPORT_READY.

```sh
docker compose up -d --build              # the API and the agents
cd web && npm install && npm run dev      # http://localhost:3000
```

It needs an access code from `OPENFRAME_ACCESS_CODES` in `.env` (share it with judges). Limits:
`OPENFRAME_ANALYSES_PER_HOUR` per visitor, `OPENFRAME_DAILY_BUDGET_USD` for all analyses, and the same URL
within 24 hours reuses the earlier analysis. For Vercel, set `NEXT_PUBLIC_API_URL` to the API's public URL
at build time. "Analyze the demo coffee store" uses `http://demo/` (the store inside Docker).

The score is a heuristic summary of verified findings (100 minus a penalty per finding, by priority and
by how well its reasoning is supported). It is not a prediction of conversion rate.

## Model access and cost

Put your settings in `.env` (copy `.env.example`; `.env` is ignored by git and Docker builds):

- a gateway that speaks the Anthropic Messages API (e.g. LiteLLM): `OPENFRAME_LLM_BASE_URL` and
  `OPENFRAME_LLM_API_KEY`; or Anthropic directly: `ANTHROPIC_API_KEY`;
- the model per agent: `claude-haiku` by default; upgrade one with e.g. `OPENFRAME_MODEL_AUDITOR=claude-sonnet-5-5`;
- `OPENFRAME_PROJECT_BUDGET_USD` (default 0.50): a project that reaches it stops cleanly with reason "budget".

Every call is recorded (`llm_calls`), and the agent room shows each project's estimated cost. Measured
with `claude-haiku`: a scan about $0.0015; a full demo run (audit, plan, build, QA, simulated experiment,
lesson) about $0.004. Estimates use Anthropic list prices; a gateway may bill differently (override with
`OPENFRAME_PRICE_<MODEL>`). Tests that call a real model run only with `OPENFRAME_RUN_PAID_TESTS=1`.

Not every gateway enforces the JSON output schema strictly, so each finding and hypothesis is checked on
its own: a malformed one is dropped, not the whole response, and the validator still checks the rest.

## The competition demo

```sh
# model access in .env (see "Model access and cost")
docker compose up -d --build          # postgres, redis, api, browser, worker, demo
uv run python -m openframe.tools.demo # simulation (minutes); --mode real waits for real visitors
```

Open the printed agent-room link (admin token `dev-token`). You'll see the Scout crawl the demo store
(http://localhost:4300, a separate container with the real snippet tag), the Auditor's findings verified
or rejected by the validator, the Strategist's hypotheses, the Builder's variant and QA Guard's
before/after previews on desktop and mobile. **Approve** it in the room; the Launcher publishes it with
an even split. In simulation mode the Analyst then runs generated visitors with known conversion rates
(labeled SIMULATED everywhere), shows the estimate with its 95% interval, shifts traffic within the
rules, concludes, and the Librarian saves a lesson the next round's Strategist sees.

Which agents are models: only the Auditor, Strategist and Builder (and QA Guard's optional claim check).
QA Guard's layout checks, the Launcher, the Analyst's statistics and the Librarian are plain code.

Statistics (validated in `tests/unit/test_stats.py` on data with a known answer: A/A, known lift,
Simpson trap, SRM): Bayesian beta-binomial per allocation epoch, combined with the same epoch weights for
every arm; a winner needs at least 200 visitors and 50 conversions per arm, a 95% chance of beating
control, a median lift of 5% or more, and a 95% interval entirely above zero; real experiments also run
at least 7 days. Adaptive allocation (on in simulation, off for real experiments by default) starts after
a burn-in, keeps every arm at 20% or more and moves at most 10 points per update; visitors keep their
first variant. Simulated traffic can only enter simulation experiments, and simulated lessons never
count as evidence for real hypotheses.

## Run a project (Milestone 3)

```sh
docker compose up -d --build          # postgres, redis, api, browser, worker
export ANTHROPIC_API_KEY=...           # before starting the worker, for the Auditor and Strategist
curl -X POST localhost:4000/v1/sites -H "Authorization: Bearer dev-token" -d '{"name":"Shop","origins":["https://shop.example.com"]}'
curl -X POST localhost:4000/v1/projects -H "Authorization: Bearer dev-token"      -d '{"site_id":"site_...","start_url":"https://shop.example.com/","goal_metric":"checkout_starts"}'
```

Watch it at http://localhost:4000/room/ (project ID and admin token), or `GET /v1/projects/{id}` and
`/v1/projects/{id}/messages`. Approve, deny, cancel and resume with `POST /v1/projects/{id}/approve`,
`/deny`, `/cancel`, `/resume`. Agents that aren't built yet (Builder onward) park the project with a
recorded reason; `resume` continues once they run.

How it stays reliable:
- every message is a catalog event, written with its outbox rows in one transaction; the relay
  delivers them to Redis Streams, and `Relay.replay()` re-sends anything unprocessed after Redis data loss;
- each consumer records processed message IDs in the same transaction as its work, so duplicates are no-ops;
- a result counts only if it comes from the project's current task in the expected state;
- every task has a deadline, failures and timeouts are retried up to 3 attempts, then FAILED with the
  reason and last good state;
- questions between agents go through the Orchestrator: at most 2 rounds per thread and 5 threads per
  round, and each answer is recorded as a decision citing both messages.

## Scan a page (Milestone 2)

```sh
export ANTHROPIC_API_KEY=...            # the Auditor runs on claude-opus-5-5
OPENFRAME_BROWSER_CHANNEL=msedge uv run python -m openframe.tools.scan https://example.com
uv run python -m openframe.tools.scan http://localhost:4000/demo/ --allow-host localhost:4000
uv run python -m openframe.tools.scan https://example.com --browser-url http://127.0.0.1:4100   # isolated container
```

It prints the agent room (every catalog event), the verified findings with their evidence checks and
per-layer confidence, and the dropped findings with reasons. Snapshots, screenshots, findings and
messages are stored; `GET /v1/snapshots/{id}` returns them.

The crawler checks every request, including each redirect hop, against the URL policy: http(s) on
standard ports only, no credentials, and only public addresses (no loopback, private, link-local or
metadata ranges, in any numeric or IPv6 form). It never triggers the OpenFrame snippet
(`window.openframeDisabled`) and never counts as a visitor. In Docker it runs in the `browser`
container, on its own network, with no database access or secrets.

## Install on a site

```html
<script async src="https://YOUR-OPENFRAME-HOST/of.js" data-site="YOUR_SITE_ID"></script>
```

`POST /v1/sites` returns this tag for a new site. It also works through Google Tag Manager.

### How the snippet behaves

- **Fails open.** The tag is `async`, the page is never hidden, and if OpenFrame is slow, down or
  broken, visitors see the original site.
- **Cached config first.** A cached config younger than 60 s is used immediately, with no network
  call. Without one, the config is fetched once; if it isn't ready within 1 s of navigation start,
  the visitor sees the original page and isn't counted.
- **Background refresh.** The config is refreshed when it expires. An experiment that is no longer
  live is undone on open pages. Pausing reaches returning visitors within 60 s, new ones at once.
- **Sticky assignment.** A visitor keeps their first variant, even when the split changes. Each
  exposure carries its allocation epoch and assignment probability.
- **The server decides what counts.** Every event carries the experiment version it was applied
  under; the server keeps it only if that version was live (with a 120 s grace for the cache).
- **Bounded re-apply** after framework re-renders: 15 s windows, own mutations ignored, stops after
  10 re-applies and reports a `conflict`.
- **Element anti-flicker is opt-in** (`data-antiflicker="on"`) until its cost is measured.
- **Preview:** `?of_force=<experiment>:<variant>` shows a variant and records nothing.
- **Consent:** `window.openframeConsent = false` turns tracking off.

Event data is not authenticated: any script can forge browser events. The origin check, rate limit
and plausibility checks filter noise; they are not security.

## Allowed page changes (V1)

| Op | Rules |
|---|---|
| `setText` | text only |
| `setAttr` | `href` (relative or `https:` only), `title`, `aria-label`, `alt`, `class` |
| `setStyle` | allowlisted properties (no `position`, `z-index`, background images); plain values |
| `hide` | allowed |
| `createElement` | allowlisted tags, text, attributes and styles; built by the snippet, never from HTML |

`insertHTML` and `move` are not in V1. The server rejects anything else, and the snippet checks the
same rules again in the browser.

## API

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/of.js` | none | the snippet |
| GET | `/v1/config?site=` | none | live, real-mode experiments with version and epoch |
| POST | `/v1/collect` | none (filtered) | event batches from the snippet |
| POST | `/v1/sites` | admin | register a site; returns the install tag |
| GET / POST | `/v1/experiments?site=` | admin | list, or create/update (validated, versioned) |
| POST | `/v1/experiments/{id}/status?site=` | admin | `live`, `paused`, `draft`, `concluded` |
| GET | `/v1/results?site=` | admin | counts per variant and per allocation epoch |
