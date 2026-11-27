import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import type { AddressInfo } from "node:net";
import type { Server } from "node:http";
import { createApp } from "../src/server.ts";
import { Store } from "../src/store.ts";
import { seedDemo, DEMO_EXPERIMENT } from "../src/demo-seed.ts";

const TOKEN = "test-token";
let server: Server;
let store: Store;
let base: string;
const auth = { Authorization: `Bearer ${TOKEN}` };
const exp = DEMO_EXPERIMENT.id;

before(async () => {
  store = new Store(":memory:");
  seedDemo(store, 4000);
  server = createApp({ store, adminToken: TOKEN });
  await new Promise<void>((resolve) => server.listen(0, resolve));
  base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
});

after(() => {
  server.close();
  store.close();
});

function send(vid: string, events: object[], origin = "http://localhost:4000") {
  return fetch(`${base}/v1/collect`, {
    method: "POST",
    headers: { "Content-Type": "text/plain", Origin: origin },
    body: JSON.stringify({ site: "demo", vid, events }),
  });
}

async function results() {
  const res = await fetch(`${base}/v1/results?site=demo`, { headers: auth });
  const body = (await res.json()) as { experiments: { experiment: string; mode: string; variants: { variant: string; visitors: number; conversions: number }[] }[] };
  return body.experiments;
}

test("serves the snippet and the demo store with an async tag", async () => {
  const js = await fetch(`${base}/of.js`);
  assert.equal(js.status, 200);
  assert.match(js.headers.get("content-type") ?? "", /javascript/);
  const page = await (await fetch(`${base}/demo/`)).text();
  assert.match(page, /<script async src="\/of.js" data-site="demo">/);
});

test("registers a site and returns its install tag", async () => {
  const res = await fetch(`${base}/v1/sites`, {
    method: "POST",
    headers: auth,
    body: JSON.stringify({ name: "Acme", origins: ["https://acme.example", "https://acme.example/some/path"] }),
  });
  assert.equal(res.status, 201);
  const site = (await res.json()) as { id: string; origins: string[]; install: string };
  assert.match(site.id, /^site_[0-9a-f]{12}$/);
  assert.deepEqual(site.origins, ["https://acme.example"]);
  assert.match(site.install, new RegExp(`<script async src=".*/of.js" data-site="${site.id}"></script>`));
  assert.equal((await fetch(`${base}/v1/config?site=${site.id}`)).status, 200);
});

test("rejects sites with unsafe origins or no token", async () => {
  const bad = await fetch(`${base}/v1/sites`, { method: "POST", headers: auth, body: JSON.stringify({ name: "X", origins: ["http://acme.example"] }) });
  assert.equal(bad.status, 400);
  const noToken = await fetch(`${base}/v1/sites`, { method: "POST", body: JSON.stringify({ name: "X", origins: ["https://x.example"] }) });
  assert.equal(noToken.status, 401);
});

test("counts conversions only for exposed visitors, once each", async () => {
  const ts = Date.now();
  assert.equal((await send("visitor-0001", [{ type: "exposure", exp, variant: "control", ts }])).status, 204);
  await send("visitor-0002", [
    { type: "exposure", exp, variant: "control", ts },
    { type: "goal", exp, variant: "control", goal: "shop_click", ts },
  ]);
  for (const vid of ["visitor-0003", "visitor-0004"]) {
    await send(vid, [
      { type: "exposure", exp, variant: "single_cta", ts },
      { type: "goal", exp, variant: "single_cta", goal: "shop_click", ts },
      { type: "goal", exp, variant: "single_cta", goal: "shop_click", ts },
    ]);
  }
  await send("visitor-0005", [{ type: "goal", exp, variant: "single_cta", goal: "shop_click", ts }]); // never exposed
  const demo = (await results()).find((e) => e.experiment === exp)!;
  assert.deepEqual(
    demo.variants.map((v) => [v.variant, v.visitors, v.conversions]),
    [
      ["control", 2, 1],
      ["single_cta", 2, 2],
    ],
  );
});

test("rejects events from origins the site did not register", async () => {
  const res = await send("visitor-0100", [{ type: "exposure", exp, variant: "control", ts: Date.now() }], "https://evil.example");
  assert.equal(res.status, 403);
});

test("drops events naming unknown experiments, variants or goals", async () => {
  const ts = Date.now();
  const res = await send("visitor-0101", [
    { type: "exposure", exp: "nope", variant: "control", ts },
    { type: "exposure", exp, variant: "nope", ts },
    { type: "goal", exp, variant: "control", goal: "nope", ts },
  ]);
  assert.equal(res.status, 204);
  assert.equal(res.headers.get("x-openframe-dropped"), "3");
});

test("simulation experiments are never served to the snippet and never accept snippet events", async () => {
  const sim = { ...DEMO_EXPERIMENT, id: "sim_hero", mode: "simulation" };
  assert.equal((await fetch(`${base}/v1/experiments?site=demo`, { method: "POST", headers: auth, body: JSON.stringify(sim) })).status, 201);
  const config = (await (await fetch(`${base}/v1/config?site=demo`)).json()) as { experiments: { id: string }[] };
  assert.equal(config.experiments.some((e) => e.id === "sim_hero"), false);
  const res = await send("visitor-0102", [{ type: "exposure", exp: "sim_hero", variant: "control", ts: Date.now() }]);
  assert.equal(res.headers.get("x-openframe-dropped"), "1");
  // and its mode can't be switched to real afterwards
  const flip = await fetch(`${base}/v1/experiments?site=demo`, { method: "POST", headers: auth, body: JSON.stringify({ ...sim, mode: "real" }) });
  assert.equal(flip.status, 409);
});

test("pausing an experiment removes it from the snippet config", async () => {
  const pause = await fetch(`${base}/v1/experiments/${exp}/status?site=demo`, { method: "POST", headers: auth, body: JSON.stringify({ status: "paused" }) });
  assert.equal(pause.status, 200);
  let config = (await (await fetch(`${base}/v1/config?site=demo`)).json()) as { experiments: { id: string }[] };
  assert.equal(config.experiments.length, 0);
  await fetch(`${base}/v1/experiments/${exp}/status?site=demo`, { method: "POST", headers: auth, body: JSON.stringify({ status: "live" }) });
  config = (await (await fetch(`${base}/v1/config?site=demo`)).json()) as { experiments: { id: string }[] };
  assert.equal(config.experiments.length, 1);
});

test("refuses unsafe ops and requires the admin token", async () => {
  assert.equal((await fetch(`${base}/v1/results?site=demo`)).status, 401);
  const res = await fetch(`${base}/v1/experiments?site=demo`, {
    method: "POST",
    headers: auth,
    body: JSON.stringify({
      ...DEMO_EXPERIMENT,
      id: "evil",
      variants: [
        { id: "control", weight: 50, ops: [] },
        { id: "x", weight: 50, ops: [{ op: "setAttr", selector: "a", name: "href", value: "javascript:steal()" }] },
      ],
    }),
  });
  assert.equal(res.status, 400);
});
