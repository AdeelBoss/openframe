import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import { readFile } from "node:fs/promises";
import { extname, join, normalize, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { z } from "zod";
import { EXPERIMENT_STATUSES } from "@openframe/core";
import { Store, StoreError, type CollectedEvent } from "./store.ts";
import { seedDemo } from "./demo-seed.ts";

const here = fileURLToPath(new URL(".", import.meta.url));
const SNIPPET_FILE = join(here, "../../../packages/snippet/of.js");
const PUBLIC_DIR = join(here, "../public");
const MAX_BODY_BYTES = 64 * 1024;

const CollectBody = z.strictObject({
  site: z.string().min(1).max(64),
  vid: z.string().regex(/^[a-zA-Z0-9-]{8,64}$/),
  events: z
    .array(
      z.strictObject({
        type: z.enum(["exposure", "goal", "error"]),
        exp: z.string().max(64).optional(),
        variant: z.string().max(64).optional(),
        goal: z.string().max(64).optional(),
        detail: z.string().max(300).optional(),
        url: z.string().max(2000).optional(),
        ts: z.number().int().positive(),
      }),
    )
    .min(1)
    .max(50),
});

const SiteBody = z.strictObject({
  id: z.string().optional(),
  name: z.string(),
  origins: z.array(z.string()),
});

const StatusBody = z.strictObject({ status: z.enum(EXPERIMENT_STATUSES) });

const CONTENT_TYPES: Record<string, string> = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
};

export interface AppOptions {
  store: Store;
  adminToken: string;
  /** Public URL of this server, used in the install snippet returned when a site is registered. */
  publicUrl?: string;
}

class HttpError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

function cors(res: ServerResponse): void {
  res.setHeader("Access-Control-Allow-Origin", "*");
  res.setHeader("Access-Control-Allow-Methods", "GET, POST, OPTIONS");
  res.setHeader("Access-Control-Allow-Headers", "Content-Type, Authorization");
}

function sendJson(res: ServerResponse, status: number, body: unknown, cacheSeconds = 0): void {
  res.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": cacheSeconds ? `public, max-age=${cacheSeconds}` : "no-store",
  });
  res.end(JSON.stringify(body));
}

async function readBody(req: IncomingMessage): Promise<unknown> {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of req) {
    size += (chunk as Buffer).length;
    if (size > MAX_BODY_BYTES) throw new HttpError(413, "request body too large");
    chunks.push(chunk as Buffer);
  }
  try {
    return JSON.parse(Buffer.concat(chunks).toString("utf8"));
  } catch {
    throw new HttpError(400, "body must be JSON");
  }
}

function parse<T>(schema: z.ZodType<T>, value: unknown): T {
  const result = schema.safeParse(value);
  if (!result.success) throw new HttpError(400, result.error.issues.map((i) => `${i.path.join(".")}: ${i.message}`).join("; "));
  return result.data;
}

async function serveStatic(res: ServerResponse, relPath: string): Promise<void> {
  const target = normalize(join(PUBLIC_DIR, relPath.endsWith("/") ? relPath + "index.html" : relPath));
  if (!target.startsWith(PUBLIC_DIR + sep)) throw new HttpError(404, "not found");
  try {
    const data = await readFile(target);
    res.writeHead(200, { "Content-Type": CONTENT_TYPES[extname(target)] ?? "application/octet-stream" });
    res.end(data);
  } catch {
    throw new HttpError(404, "not found");
  }
}

export function createApp({ store, adminToken, publicUrl }: AppOptions): Server {
  function requireAdmin(req: IncomingMessage): void {
    if (req.headers.authorization !== `Bearer ${adminToken}`) throw new HttpError(401, "missing or wrong admin token");
  }
  function requireSite(siteId: string) {
    const site = store.site(siteId);
    if (!site) throw new HttpError(404, "unknown site");
    return site;
  }

  async function route(req: IncomingMessage, res: ServerResponse): Promise<void> {
    const url = new URL(req.url ?? "/", "http://localhost");
    const method = req.method ?? "GET";
    const path = url.pathname;
    cors(res);

    if (method === "OPTIONS") {
      res.writeHead(204).end();
      return;
    }

    // ---- public: used by the snippet on customer sites ----
    if (method === "GET" && path === "/of.js") {
      const js = await readFile(SNIPPET_FILE);
      res.writeHead(200, { "Content-Type": CONTENT_TYPES[".js"]!, "Cache-Control": "public, max-age=300" });
      res.end(js);
      return;
    }

    if (method === "GET" && path === "/v1/config") {
      const site = requireSite(url.searchParams.get("site") ?? "");
      sendJson(res, 200, { site: site.id, experiments: store.snippetExperiments(site.id) }, 30);
      return;
    }

    if (method === "POST" && path === "/v1/collect") {
      const { site: siteId, vid, events } = parse(CollectBody, await readBody(req));
      const site = requireSite(siteId);
      const origin = req.headers.origin;
      if (origin && !site.origins.includes(origin)) throw new HttpError(403, "events from this origin are not accepted for this site");
      const result = store.insertSnippetEvents(site.id, vid, events as CollectedEvent[]);
      res.writeHead(204, { "X-OpenFrame-Stored": String(result.stored), "X-OpenFrame-Dropped": String(result.dropped) }).end();
      return;
    }

    // ---- admin: used by the dashboard and the agents ----
    if (path === "/v1/sites" && method === "POST") {
      requireAdmin(req);
      const site = store.saveSite(parse(SiteBody, await readBody(req)));
      const host = publicUrl ?? `http://${req.headers.host ?? "localhost"}`;
      sendJson(res, 201, { ...site, install: `<script async src="${host}/of.js" data-site="${site.id}"></script>` });
      return;
    }

    const statusRoute = path.match(/^\/v1\/experiments\/([a-zA-Z0-9_-]{1,64})\/status$/);
    if (statusRoute && method === "POST") {
      requireAdmin(req);
      const site = requireSite(url.searchParams.get("site") ?? "");
      const { status } = parse(StatusBody, await readBody(req));
      sendJson(res, 200, store.setExperimentStatus(site.id, statusRoute[1]!, status));
      return;
    }

    if (path === "/v1/experiments" || path === "/v1/results") {
      requireAdmin(req);
      const site = requireSite(url.searchParams.get("site") ?? "");
      if (method === "GET" && path === "/v1/results") {
        sendJson(res, 200, { site: site.id, experiments: store.results(site.id) });
        return;
      }
      if (method === "GET" && path === "/v1/experiments") {
        sendJson(res, 200, { site: site.id, experiments: store.experiments(site.id) });
        return;
      }
      if (method === "POST" && path === "/v1/experiments") {
        try {
          sendJson(res, 201, store.saveExperiment(site.id, await readBody(req)));
        } catch (err) {
          if (err instanceof z.ZodError) {
            sendJson(res, 400, { error: "invalid experiment", issues: err.issues.map((i) => `${i.path.join(".")}: ${i.message}`) });
            return;
          }
          throw err;
        }
        return;
      }
    }

    if (method === "GET" && path.startsWith("/demo/")) {
      await serveStatic(res, path);
      return;
    }

    if (method === "GET" && path === "/") {
      res.writeHead(200, { "Content-Type": "text/plain; charset=utf-8" });
      res.end("OpenFrame server is running. Demo store: /demo/  Snippet: /of.js\n");
      return;
    }

    throw new HttpError(404, "not found");
  }

  return createServer((req, res) => {
    route(req, res).catch((err: unknown) => {
      const known = err instanceof HttpError || err instanceof StoreError;
      const status = known ? err.status : 500;
      if (!known) console.error(err);
      if (!res.headersSent) sendJson(res, status, { error: known ? err.message : "internal error" });
      else res.end();
    });
  });
}

if (import.meta.main) {
  const port = Number(process.env.PORT ?? 4000);
  const adminToken = process.env.OPENFRAME_ADMIN_TOKEN ?? "dev-token";
  if (!process.env.OPENFRAME_ADMIN_TOKEN) console.warn('OPENFRAME_ADMIN_TOKEN not set; using "dev-token" (local development only).');
  const store = new Store(process.env.OPENFRAME_DB ?? join(here, "../../../data/openframe.db"));
  if (store.siteCount() === 0) seedDemo(store, port);
  const publicUrl = process.env.OPENFRAME_PUBLIC_URL ?? `http://localhost:${port}`;
  createApp({ store, adminToken, publicUrl }).listen(port, () => {
    console.log(`OpenFrame listening on ${publicUrl}`);
    console.log(`Demo store:  ${publicUrl}/demo/`);
    console.log(`Preview B:   ${publicUrl}/demo/?of_force=hero_single_cta:single_cta`);
  });
}
