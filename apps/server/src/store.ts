import { DatabaseSync } from "node:sqlite";
import { mkdirSync } from "node:fs";
import { dirname } from "node:path";
import { randomBytes } from "node:crypto";
import { Experiment, type ExperimentStatus } from "@openframe/core";

export interface Site {
  id: string;
  name: string;
  /** Origins allowed to send events for this site, e.g. https://shop.example.com */
  origins: string[];
}

export interface CollectedEvent {
  type: "exposure" | "goal" | "error";
  exp?: string | undefined;
  variant?: string | undefined;
  goal?: string | undefined;
  detail?: string | undefined;
  url?: string | undefined;
  ts: number;
}

export interface VariantResult {
  variant: string;
  visitors: number;
  conversions: number;
  conversion_rate: number;
  errors: number;
}

export interface ExperimentResult {
  experiment: string;
  name: string;
  mode: string;
  status: string;
  primary_goal: string;
  variants: VariantResult[];
}

export class StoreError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

const SCHEMA = `
CREATE TABLE IF NOT EXISTS sites (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  origins TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS experiments (
  site_id TEXT NOT NULL REFERENCES sites(id),
  id TEXT NOT NULL,
  mode TEXT NOT NULL CHECK (mode IN ('real', 'simulation')),
  status TEXT NOT NULL,
  definition TEXT NOT NULL,
  updated_at TEXT NOT NULL DEFAULT (datetime('now')),
  PRIMARY KEY (site_id, id)
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY,
  site_id TEXT NOT NULL,
  visitor_id TEXT NOT NULL,
  type TEXT NOT NULL,
  experiment_id TEXT,
  variant_id TEXT,
  goal_id TEXT,
  detail TEXT,
  url TEXT,
  ts INTEGER NOT NULL,
  received_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS events_by_experiment ON events (site_id, experiment_id, type, variant_id);
`;

export function normalizeOrigin(input: string): string {
  let url: URL;
  try {
    url = new URL(input);
  } catch {
    throw new StoreError(400, `not a valid origin: ${input}`);
  }
  const local = url.hostname === "localhost" || url.hostname === "127.0.0.1";
  if (url.protocol !== "https:" && !(url.protocol === "http:" && local)) {
    throw new StoreError(400, `origin must use https (http is allowed only for localhost): ${input}`);
  }
  return url.origin;
}

export class Store {
  readonly db: DatabaseSync;

  constructor(file: string) {
    if (file !== ":memory:") mkdirSync(dirname(file), { recursive: true });
    this.db = new DatabaseSync(file);
    this.db.exec("PRAGMA journal_mode = WAL; PRAGMA foreign_keys = ON;");
    this.db.exec(SCHEMA);
  }

  close(): void {
    this.db.close();
  }

  siteCount(): number {
    return (this.db.prepare("SELECT COUNT(*) AS n FROM sites").get() as { n: number }).n;
  }

  site(siteId: string): Site | undefined {
    const row = this.db.prepare("SELECT id, name, origins FROM sites WHERE id = ?").get(siteId) as
      | { id: string; name: string; origins: string }
      | undefined;
    return row && { id: row.id, name: row.name, origins: JSON.parse(row.origins) as string[] };
  }

  /** Creates or updates a site. Without an id, a new random one is generated. */
  saveSite(input: { id?: string | undefined; name: string; origins: string[] }): Site {
    if (!input.name.trim() || input.name.length > 200) throw new StoreError(400, "name is required (max 200 characters)");
    if (input.origins.length === 0 || input.origins.length > 10) throw new StoreError(400, "give 1 to 10 origins");
    const id = input.id ?? `site_${randomBytes(6).toString("hex")}`;
    if (!/^[a-zA-Z0-9_-]{1,64}$/.test(id)) throw new StoreError(400, "invalid site id");
    const origins = [...new Set(input.origins.map(normalizeOrigin))];
    this.db
      .prepare("INSERT INTO sites (id, name, origins) VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET name = excluded.name, origins = excluded.origins")
      .run(id, input.name.trim(), JSON.stringify(origins));
    return { id, name: input.name.trim(), origins };
  }

  private experimentRow(siteId: string, id: string): { mode: string; definition: string } | undefined {
    return this.db.prepare("SELECT mode, definition FROM experiments WHERE site_id = ? AND id = ?").get(siteId, id) as
      | { mode: string; definition: string }
      | undefined;
  }

  /** Validates the experiment with the core schema before saving it. The mode can never change. */
  saveExperiment(siteId: string, input: unknown): Experiment {
    const exp = Experiment.parse(input);
    const existing = this.experimentRow(siteId, exp.id);
    if (existing && existing.mode !== exp.mode) {
      throw new StoreError(409, `experiment ${exp.id} is a ${existing.mode} experiment; its mode can't be changed`);
    }
    this.db
      .prepare(
        `INSERT INTO experiments (site_id, id, mode, status, definition) VALUES (?, ?, ?, ?, ?)
         ON CONFLICT(site_id, id) DO UPDATE SET status = excluded.status, definition = excluded.definition, updated_at = datetime('now')`,
      )
      .run(siteId, exp.id, exp.mode, exp.status, JSON.stringify(exp));
    return exp;
  }

  setExperimentStatus(siteId: string, id: string, status: ExperimentStatus): Experiment {
    const existing = this.experimentRow(siteId, id);
    if (!existing) throw new StoreError(404, "unknown experiment");
    return this.saveExperiment(siteId, { ...(JSON.parse(existing.definition) as Experiment), status });
  }

  experiments(siteId: string): Experiment[] {
    const rows = this.db.prepare("SELECT definition FROM experiments WHERE site_id = ? ORDER BY id").all(siteId) as { definition: string }[];
    return rows.map((r) => JSON.parse(r.definition) as Experiment);
  }

  /** What the snippet gets: live, real-mode experiments only. Simulations are never served. */
  snippetExperiments(siteId: string): Experiment[] {
    const rows = this.db
      .prepare("SELECT definition FROM experiments WHERE site_id = ? AND mode = 'real' AND status = 'live' ORDER BY id")
      .all(siteId) as { definition: string }[];
    return rows.map((r) => JSON.parse(r.definition) as Experiment);
  }

  /**
   * Stores events from the snippet. Events about experiments that are unknown, not real-mode,
   * or name a variant/goal the experiment doesn't have are dropped. Returns how many were stored.
   */
  insertSnippetEvents(siteId: string, visitorId: string, events: CollectedEvent[]): { stored: number; dropped: number } {
    const real = new Map(
      (this.db.prepare("SELECT id, definition FROM experiments WHERE site_id = ? AND mode = 'real'").all(siteId) as { id: string; definition: string }[]).map(
        (r) => [r.id, JSON.parse(r.definition) as Experiment],
      ),
    );
    const accepted = events.filter((e) => {
      if (!e.exp) return e.type === "error";
      const exp = real.get(e.exp);
      if (!exp || !exp.variants.some((v) => v.id === e.variant)) return false;
      if (e.type === "goal") return exp.goals.some((g) => g.id === e.goal);
      return true;
    });
    const insert = this.db.prepare(
      `INSERT INTO events (site_id, visitor_id, type, experiment_id, variant_id, goal_id, detail, url, ts, received_at)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
    );
    const now = Date.now();
    this.db.exec("BEGIN");
    try {
      for (const e of accepted) {
        insert.run(siteId, visitorId, e.type, e.exp ?? null, e.variant ?? null, e.goal ?? null, e.detail ?? null, e.url ?? null, e.ts, now);
      }
      this.db.exec("COMMIT");
    } catch (err) {
      this.db.exec("ROLLBACK");
      throw err;
    }
    return { stored: accepted.length, dropped: events.length - accepted.length };
  }

  /**
   * Visitors = unique visitors exposed to the variant.
   * Conversions = those exposed visitors who also hit the primary goal for that variant.
   */
  results(siteId: string): ExperimentResult[] {
    const query = this.db.prepare(`
      WITH exposed AS (
        SELECT DISTINCT variant_id, visitor_id FROM events
        WHERE site_id = :site AND experiment_id = :exp AND type = 'exposure'
      ),
      converted AS (
        SELECT DISTINCT variant_id, visitor_id FROM events
        WHERE site_id = :site AND experiment_id = :exp AND type = 'goal' AND goal_id = :goal
      ),
      errors AS (
        SELECT variant_id, COUNT(*) AS n FROM events
        WHERE site_id = :site AND experiment_id = :exp AND type = 'error'
        GROUP BY variant_id
      )
      SELECT e.variant_id AS variant,
             COUNT(DISTINCT e.visitor_id) AS visitors,
             COUNT(DISTINCT c.visitor_id) AS conversions,
             COALESCE(MAX(er.n), 0) AS errors
      FROM exposed e
      LEFT JOIN converted c ON c.variant_id = e.variant_id AND c.visitor_id = e.visitor_id
      LEFT JOIN errors er ON er.variant_id = e.variant_id
      GROUP BY e.variant_id
    `);
    return this.experiments(siteId).map((exp) => {
      const rows = query.all({ site: siteId, exp: exp.id, goal: exp.primary_goal }) as unknown as {
        variant: string;
        visitors: number;
        conversions: number;
        errors: number;
      }[];
      const byId = new Map(rows.map((r) => [r.variant, r]));
      return {
        experiment: exp.id,
        name: exp.name,
        mode: exp.mode,
        status: exp.status,
        primary_goal: exp.primary_goal,
        variants: exp.variants.map((v) => {
          const r = byId.get(v.id);
          const visitors = r?.visitors ?? 0;
          const conversions = r?.conversions ?? 0;
          return { variant: v.id, visitors, conversions, conversion_rate: visitors ? conversions / visitors : 0, errors: r?.errors ?? 0 };
        }),
      };
    });
  }
}
