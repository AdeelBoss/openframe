# OpenFrame

A multi-agent AI conversion-optimization system. Agents audit a website, propose
evidence-backed changes, build variants, and run A/B tests on the live site through
a single script tag.

## Status

| Milestone | State |
|---|---|
| 1. Live snippet foundation | **Passing** — `npm run test:m1` (14 browser acceptance tests) |
| 2. Website intelligence (Scout, Auditor, validator) | Validator done; Scout and Auditor next |
| 3. Agent collaboration (Postgres + Redis Streams + outbox) | Not started |
| 4. Builder and QA | Not started |
| 5. Approval and experiments | Partly (publish, pause, attribution) |
| 6. Competition demo (simulator, Analyst, Librarian) | Not started |

## Layout

| Path | What it is |
|---|---|
| `packages/snippet/of.js` | The script customers add to their site |
| `packages/core` | Shared schemas: agent messages, question kinds, DOM ops, experiments, evidence validator |
| `apps/server` | HTTP API: snippet, config, events, results, sites, experiments; demo store |
| `tests/acceptance` | Milestone acceptance tests in a real browser |
| `scripts/sync-snippet-rules.ts` | Copies the op allowlists from core into the snippet |

## Run it

Requires Node 24+ (TypeScript runs directly; no build step).

```sh
npm install
npm start            # http://localhost:4000
npm test             # unit tests
npm run test:m1      # Milestone 1 acceptance tests (uses installed Microsoft Edge on Windows)
npm run typecheck
```

- Demo store: http://localhost:4000/demo/
- Preview the variant (records nothing): http://localhost:4000/demo/?of_force=hero_single_cta:single_cta
- Results: `curl -H "Authorization: Bearer dev-token" "http://localhost:4000/v1/results?site=demo"`

Set `OPENFRAME_ADMIN_TOKEN` and `OPENFRAME_PUBLIC_URL` for anything other than local development.

## Install on a site

```html
<script async src="https://YOUR-OPENFRAME-HOST/of.js" data-site="YOUR_SITE_ID"></script>
```

`POST /v1/sites` returns this tag for a new site. It also works through Google Tag Manager.

### How the snippet behaves

- **Fails open.** The tag is `async`, the whole page is never hidden, and if OpenFrame is slow,
  down or broken, visitors see the original page.
- **Deadline.** A variant is applied only if the config is ready within 1 s of navigation start
  (`data-deadline`). Otherwise the visitor sees the original page and isn't counted.
- **Only confirmed exposures count.** Repeat visitors get the variant from a 10-minute cache, but
  events are held until the server confirms the experiment is still live. If it isn't, or the server
  can't be reached, the snippet undoes the variant and records nothing.
- **Bounded re-apply.** After a framework re-render the variant is re-applied, for 15 s after load or
  a route change, ignoring the snippet's own changes. If the page undoes the variant more than
  10 times, the snippet stops and reports a `conflict` error.
- **Element anti-flicker is opt-in** (`data-antiflicker="on"`): hides only the target elements, at
  most 300 ms, only while the page is still loading. Off by default until its cost is measured.
- **Preview:** `?of_force=<experiment>:<variant>` shows a variant and records nothing.
- **Consent:** `window.openframeConsent = false` turns tracking off.

## Allowed page changes (V1)

| Op | Rules |
|---|---|
| `setText` | text only |
| `setAttr` | `href` (relative or `https:` only), `title`, `aria-label`, `alt`, `class` |
| `setStyle` | allowlisted properties (no `position`, `z-index`, backgrounds images); plain values only |
| `hide` | allowed |
| `createElement` | tags `span p strong em small b i a button div li h2 h3 h4`; text plus allowlisted attributes and styles; built by the snippet, never from HTML |

`insertHTML` and `move` are not in V1. The server rejects anything else, and the snippet checks the
same rules again in the browser (`packages/core/test/snippet-sync.test.ts` keeps them identical).

## Experiment modes

Every experiment is `real` or `simulation`, set at creation and immutable. Simulation experiments
are never sent to the snippet, never accept snippet events, and never appear in real statistics.

## API

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/of.js` | none | the snippet |
| GET | `/v1/config?site=` | none | live, real-mode experiments |
| POST | `/v1/collect` | none (origin checked) | event batches from the snippet |
| POST | `/v1/sites` | admin | register a site; returns the install tag |
| GET / POST | `/v1/experiments?site=` | admin | list, or create/update (validated) |
| POST | `/v1/experiments/:id/status?site=` | admin | `live`, `paused`, `draft`, `concluded` |
| GET | `/v1/results?site=` | admin | visitors, conversions, errors per variant |

## Evidence validator

`validateFinding()` in `packages/core` passes a finding on only if every piece of evidence checks
out against the Scout's page snapshot (selector counts, screenshot boxes, measured metrics) and the
observation contains facts only. Confidence is kept per layer:

- **observation:** verified by code
- **interpretation:** high / medium / low, from a reviewed heuristic table, never a percentage
- **hypothesis:** untested, or a prior from similar past experiments
- the only real percentage comes later, from experiment results
