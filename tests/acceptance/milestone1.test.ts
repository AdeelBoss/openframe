/**
 * Milestone 1 acceptance gate: Live Snippet Foundation.
 *
 * Runs in a real browser (Playwright; on Windows it uses the installed Microsoft Edge).
 * The "customer site" is served from a different origin than the OpenFrame server.
 *
 *   npm run test:m1
 */
import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { chromium, type Browser, type BrowserContext, type Page } from "playwright";
import { createApp } from "../../apps/server/src/server.ts";
import { Store } from "../../apps/server/src/store.ts";

const TOKEN = "m1-token";
const auth = { Authorization: `Bearer ${TOKEN}` };
const EXP = "m1_headline";

let store: Store;
let openframe: Server;
let customer: Server;
let browser: Browser;
let of: string; // OpenFrame server origin
let shop: string; // customer site origin
let siteId: string;

// ---------------------------------------------------------------------------------------------
// The customer site: plain pages with the install tag, on its own origin.

function page(siteIdValue: string, ofOrigin: string, body: string, extraHead = ""): string {
  return `<!doctype html><html><head><meta charset="utf-8"><title>Shop</title>
<script async src="${ofOrigin}/of.js" data-site="${siteIdValue}"></script>${extraHead}</head>
<body>${body}</body></html>`;
}

const HERO = `<section class="hero"><h1 id="headline">Original headline</h1>
<a id="buy" class="btn" href="/thanks" style="background-color: rgb(0, 0, 255)">Buy now</a></section>`;

function startCustomerSite(): Promise<Server> {
  const server = createServer((req, res) => {
    const url = new URL(req.url ?? "/", "http://x");
    const html = (body: string, head = "") => {
      res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
      res.end(page(siteId, of, body, head));
    };
    switch (url.pathname) {
      case "/":
        return html(HERO);
      case "/thanks":
        return html("<h1>Thanks</h1>");
      case "/rerender":
        // A framework re-render: the hero is replaced once, after the variant was applied.
        return html(HERO, `<script>setTimeout(function(){document.querySelector('.hero').innerHTML=${JSON.stringify(HERO.replace(/<\/?section[^>]*>/g, ""))};},400)</script>`);
      case "/fight":
        // A page that keeps resetting the headline: the snippet must give up, not loop forever.
        return html(HERO, `<script>setInterval(function(){var h=document.getElementById('headline');if(h&&h.textContent!=='Original headline')h.textContent='Original headline';},30)</script>`);
      case "/nosnippet":
        res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
        return res.end(`<!doctype html><html><head><title>Shop</title></head><body>${HERO}</body></html>`);
      default:
        res.writeHead(404).end();
    }
  });
  return new Promise((resolve) => server.listen(0, "127.0.0.1", () => resolve(server)));
}

// ---------------------------------------------------------------------------------------------
// Helpers

async function api(method: string, path: string, body?: unknown) {
  const res = await fetch(`${of}${path}`, { method, headers: auth, ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
  return { status: res.status, body: (await res.json().catch(() => null)) as any };
}

async function setStatus(status: string) {
  const r = await api("POST", `/v1/experiments/${EXP}/status?site=${siteId}`, { status });
  assert.equal(r.status, 200);
}

async function results(): Promise<Record<string, { visitors: number; conversions: number; errors: number }>> {
  const r = await api("GET", `/v1/results?site=${siteId}`);
  const exp = (r.body.experiments as any[]).find((e) => e.experiment === EXP);
  return Object.fromEntries(exp.variants.map((v: any) => [v.variant, { visitors: v.visitors, conversions: v.conversions, errors: v.errors }]));
}

function totalVisitors(r: Record<string, { visitors: number }>): number {
  return Object.values(r).reduce((n, v) => n + v.visitors, 0);
}

/** Waits until the snippet has made its decision for this page view. */
async function settled(p: Page): Promise<any> {
  await p.waitForFunction(() => {
    const d = (window as any).OpenFrame?.debug();
    return d && (d.applied.length > 0 || d.decision || d.reverted.length > 0);
  }, null, { timeout: 5000 });
  return p.evaluate(() => (window as any).OpenFrame.debug());
}

async function headline(p: Page): Promise<string> {
  return (await p.textContent("#headline")) ?? "";
}

/** Closing the page fires pagehide, which flushes events with sendBeacon. */
async function closeAndFlush(p: Page): Promise<void> {
  await p.close({ runBeforeUnload: true });
  await new Promise((r) => setTimeout(r, 400));
}

async function freshContext(): Promise<BrowserContext> {
  return browser.newContext();
}

// ---------------------------------------------------------------------------------------------

before(async () => {
  store = new Store(":memory:");
  openframe = createApp({ store, adminToken: TOKEN });
  await new Promise<void>((r) => openframe.listen(0, "127.0.0.1", () => r()));
  of = `http://127.0.0.1:${(openframe.address() as AddressInfo).port}`;
  customer = await startCustomerSite();
  shop = `http://127.0.0.1:${(customer.address() as AddressInfo).port}`;
  browser = await chromium.launch(process.platform === "win32" ? { channel: process.env.OPENFRAME_BROWSER_CHANNEL ?? "msedge" } : {});
});

after(async () => {
  await browser?.close();
  customer?.close();
  openframe?.close();
  store?.close();
});

test("1. register a test site", async () => {
  const r = await api("POST", "/v1/sites", { name: "M1 test shop", origins: [shop] });
  assert.equal(r.status, 201);
  siteId = r.body.id;
  assert.match(r.body.install, /<script async src=/);
});

test("2. publish an experiment with a text change, a style change and a new element", async () => {
  const r = await api("POST", `/v1/experiments?site=${siteId}`, {
    id: EXP,
    name: "M1 headline test",
    mode: "real",
    status: "live",
    pages: ["/", "/rerender", "/fight"],
    variants: [
      { id: "control", weight: 50, ops: [] },
      {
        id: "b",
        weight: 50,
        ops: [
          { op: "setText", selector: "#headline", text: "New headline" },
          { op: "setStyle", selector: "#buy", styles: { "background-color": "rgb(0, 128, 0)" } },
          { op: "createElement", selector: "#headline", position: "afterend", tag: "p", text: "Free shipping", attrs: { class: "note" } },
        ],
      },
    ],
    goals: [
      { id: "buy_click", type: "click", selector: "#buy" },
      { id: "thanks_view", type: "pageview", path: "/thanks" },
    ],
    primary_goal: "buy_click",
  });
  assert.equal(r.status, 201, JSON.stringify(r.body));
});

test("3. the snippet on another origin fetches the config and applies the variant", async () => {
  const ctx = await freshContext();
  const p = await ctx.newPage();
  await p.goto(`${shop}/?of_force=${EXP}:b`);
  const d = await settled(p);
  assert.equal(d.source, "network");
  assert.equal(await headline(p), "New headline");
  assert.equal(await p.$eval("#buy", (el) => getComputedStyle(el).backgroundColor), "rgb(0, 128, 0)");
  assert.equal(await p.textContent("#headline + p.note"), "Free shipping");
  await ctx.close();

  const ctx2 = await freshContext();
  const p2 = await ctx2.newPage();
  await p2.goto(`${shop}/?of_force=${EXP}:control`);
  await settled(p2);
  assert.equal(await headline(p2), "Original headline");
  assert.equal(await p2.$("p.note"), null);
  await ctx2.close();
});

test("4. a visitor keeps the same variant across visits, and visitors are split", async () => {
  const seen = new Set<string>();
  for (let i = 0; i < 12; i++) {
    const ctx = await freshContext();
    const p = await ctx.newPage();
    const variants: string[] = [];
    for (let visit = 0; visit < 3; visit++) {
      await p.goto(`${shop}/`);
      await settled(p);
      variants.push((await p.evaluate(() => (window as any).OpenFrame.assignments()))[0].variant);
    }
    assert.equal(new Set(variants).size, 1, `visitor ${i} switched variants: ${variants.join(",")}`);
    seen.add(variants[0]!);
    await ctx.close();
  }
  assert.deepEqual([...seen].sort(), ["b", "control"], "12 visitors should not all land in one variant");
});

test("5. exposures and conversions are attributed to the variant the visitor saw", async () => {
  const before = await results();
  const expected: Record<string, { visitors: number; conversions: number }> = { control: { visitors: 0, conversions: 0 }, b: { visitors: 0, conversions: 0 } };
  for (let i = 0; i < 6; i++) {
    const ctx = await freshContext();
    const p = await ctx.newPage();
    await p.goto(`${shop}/`);
    await settled(p);
    const variant: string = (await p.evaluate(() => (window as any).OpenFrame.assignments()))[0].variant;
    expected[variant]!.visitors++;
    if (i % 2 === 0) {
      await Promise.all([p.waitForURL(`${shop}/thanks`), p.click("#buy")]);
      await settled(p);
      expected[variant]!.conversions++;
    }
    await closeAndFlush(p);
    await ctx.close();
  }
  const after = await results();
  for (const v of ["control", "b"]) {
    assert.equal(after[v]!.visitors - before[v]!.visitors, expected[v]!.visitors, `visitors for ${v}`);
    assert.equal(after[v]!.conversions - before[v]!.conversions, expected[v]!.conversions, `conversions for ${v}`);
  }
});

test("6. preview links record nothing", async () => {
  const before = totalVisitors(await results());
  const ctx = await freshContext();
  const p = await ctx.newPage();
  await p.goto(`${shop}/?of_force=${EXP}:b`);
  await settled(p);
  await closeAndFlush(p);
  await ctx.close();
  assert.equal(totalVisitors(await results()), before);
});

test("7. pausing the experiment restores the original page, even for a visitor with a cached config", async () => {
  // A returning visitor in variant b, so their browser has the config cached.
  const ctx = await freshContext();
  const p = await ctx.newPage();
  await p.goto(`${shop}/?of_force=${EXP}:b`);
  await settled(p);
  assert.equal(await headline(p), "New headline");

  await setStatus("paused");
  const before = totalVisitors(await results());

  await p.goto(`${shop}/`);
  await p.waitForFunction(() => (window as any).OpenFrame?.debug().reverted.length > 0, null, { timeout: 5000 });
  assert.equal(await headline(p), "Original headline");
  assert.equal(await p.$("p.note"), null);
  assert.equal(await p.$eval("#buy", (el) => getComputedStyle(el).backgroundColor), "rgb(0, 0, 255)");
  await closeAndFlush(p);
  await ctx.close();

  // A new visitor gets no experiment at all.
  const ctx2 = await freshContext();
  const p2 = await ctx2.newPage();
  await p2.goto(`${shop}/`);
  await p2.waitForFunction(() => (window as any).OpenFrame !== undefined);
  await p2.waitForTimeout(300);
  assert.deepEqual(await p2.evaluate(() => (window as any).OpenFrame.assignments()), []);
  assert.equal(await headline(p2), "Original headline");
  await closeAndFlush(p2);
  await ctx2.close();

  assert.equal(totalVisitors(await results()), before, "no exposures while paused");
  await setStatus("live");
});

test("8a. OpenFrame unreachable: the page renders normally and nothing is hidden", async () => {
  // Baseline: the same page without the snippet.
  const base = await freshContext();
  const bp = await base.newPage();
  const t0 = Date.now();
  await bp.goto(`${shop}/nosnippet`, { waitUntil: "domcontentloaded" });
  const baseline = Date.now() - t0;
  await base.close();

  // The snippet script itself hangs forever.
  const ctx = await freshContext();
  await ctx.route(`${of}/**`, () => { /* never respond */ });
  const p = await ctx.newPage();
  const t1 = Date.now();
  await p.goto(`${shop}/`, { waitUntil: "domcontentloaded" });
  const withHangingSnippet = Date.now() - t1;
  assert.equal(await headline(p), "Original headline");
  assert.equal(await p.$eval("#headline", (el) => getComputedStyle(el).opacity), "1");
  assert.equal(await p.$eval("html", (el) => getComputedStyle(el).opacity), "1");
  assert.ok(withHangingSnippet < baseline + 500, `page took ${withHangingSnippet} ms with a hanging snippet (baseline ${baseline} ms)`);
  await ctx.close();
});

test("8b. config endpoint failing or hanging: original page, nothing recorded", async () => {
  const before = totalVisitors(await results());
  for (const mode of ["500", "hang"] as const) {
    const ctx = await freshContext();
    await ctx.route(`${of}/v1/config**`, (route) => (mode === "500" ? route.fulfill({ status: 500, body: "{}" }) : undefined));
    const p = await ctx.newPage();
    await p.goto(`${shop}/`);
    await p.waitForTimeout(mode === "hang" ? 1500 : 500);
    assert.equal(await headline(p), "Original headline", mode);
    assert.equal(await p.$eval("#headline", (el) => getComputedStyle(el).opacity), "1", mode);
    await closeAndFlush(p);
    await ctx.close();
  }
  assert.equal(totalVisitors(await results()), before);
});

test("8c. server down for a returning visitor: the cached variant is undone, nothing recorded", async () => {
  const ctx = await freshContext();
  const p = await ctx.newPage();
  await p.goto(`${shop}/?of_force=${EXP}:b`);
  await settled(p);
  const before = totalVisitors(await results());

  await ctx.route(`${of}/v1/config**`, (route) => route.abort("connectionrefused"));
  await p.goto(`${shop}/`);
  await p.waitForFunction(() => (window as any).OpenFrame?.debug().decision, null, { timeout: 5000 });
  assert.equal(await headline(p), "Original headline");
  await closeAndFlush(p);
  await ctx.close();
  assert.equal(totalVisitors(await results()), before);
});

test("8d. a config that arrives after the deadline is ignored for that page view", async () => {
  const before = totalVisitors(await results());
  const ctx = await freshContext();
  await ctx.route(`${of}/v1/config**`, async (route) => {
    await new Promise((r) => setTimeout(r, 1800));
    await route.continue();
  });
  const p = await ctx.newPage();
  await p.goto(`${shop}/?of_force=${EXP}:b`);
  const d = await settled(p);
  assert.match(d.decision, /deadline/);
  assert.equal(await headline(p), "Original headline");
  await closeAndFlush(p);
  await ctx.close();
  assert.equal(totalVisitors(await results()), before);
});

test("9a. after a framework re-render, the variant is re-applied", async () => {
  const ctx = await freshContext();
  const p = await ctx.newPage();
  await p.goto(`${shop}/rerender?of_force=${EXP}:b`);
  await settled(p);
  assert.equal(await headline(p), "New headline");
  await p.waitForTimeout(800); // the page replaces the hero at 400 ms
  assert.equal(await headline(p), "New headline");
  assert.equal(await p.$eval("#buy", (el) => getComputedStyle(el).backgroundColor), "rgb(0, 128, 0)");
  const d = await p.evaluate(() => (window as any).OpenFrame.debug());
  assert.ok(d.reapplies >= 1 && d.reapplies <= 3, `reapplies: ${d.reapplies}`);
  await ctx.close();
});

test("9b. when the page keeps undoing the variant, the snippet stops instead of looping", async () => {
  const ctx = await freshContext();
  const p = await ctx.newPage();
  await p.goto(`${shop}/fight?of_force=${EXP}:b`);
  await settled(p);
  await p.waitForFunction(() => (window as any).OpenFrame.debug().conflicts.length > 0, null, { timeout: 5000 });
  const first = (await p.evaluate(() => (window as any).OpenFrame.debug())).reapplies;
  await p.waitForTimeout(1000);
  const later = (await p.evaluate(() => (window as any).OpenFrame.debug())).reapplies;
  assert.ok(first <= 11, `reapplies before stopping: ${first}`);
  assert.equal(later, first, "the snippet kept re-applying after it detected the conflict");
  await ctx.close();
});

test("10. the snippet refuses unsafe ops even if a bad config reaches the browser", async () => {
  const ctx = await freshContext();
  await ctx.route(`${of}/v1/config**`, (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        site: siteId,
        experiments: [
          {
            id: "evil",
            name: "evil",
            mode: "real",
            status: "live",
            pages: ["/"],
            variants: [
              { id: "control", weight: 1, ops: [] },
              {
                id: "x",
                weight: 1,
                ops: [
                  { op: "setAttr", selector: "#buy", name: "href", value: "javascript:alert(1)" },
                  { op: "setAttr", selector: "#buy", name: "onclick", value: "alert(1)" },
                  { op: "createElement", selector: "body", position: "beforeend", tag: "script", text: "window.pwned=1" },
                  { op: "setStyle", selector: "#buy", styles: { position: "fixed" } },
                  { op: "insertHTML", selector: "body", position: "beforeend", html: "<img src=x onerror=alert(1)>" },
                ],
              },
            ],
            goals: [{ id: "g", type: "click", selector: "#buy" }],
            primary_goal: "g",
          },
        ],
      }),
    }),
  );
  const p = await ctx.newPage();
  await p.goto(`${shop}/?of_force=evil:x`);
  const d = await settled(p);
  assert.equal(await p.getAttribute("#buy", "href"), "/thanks");
  assert.equal(await p.getAttribute("#buy", "onclick"), null);
  assert.equal(await p.evaluate(() => (window as any).pwned), undefined);
  assert.equal(await p.$("img"), null);
  assert.notEqual(await p.$eval("#buy", (el) => getComputedStyle(el).position), "fixed");
  assert.equal(d.errors.filter((e: string) => /rejected by runtime rules/.test(e)).length, 5);
  await ctx.close();
});
