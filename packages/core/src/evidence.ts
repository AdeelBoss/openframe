import { z } from "zod";
import { parseHTML } from "linkedom";

/**
 * Evidence chain: Evidence -> Finding -> Hypothesis -> Variant -> Experiment -> Result -> Lesson.
 *
 * An agent (the Auditor) proposes a Finding. Before any other agent sees it,
 * validateFinding() checks every piece of evidence against the PageSnapshot that
 * the Scout captured with code. A finding whose evidence doesn't check out is rejected.
 * Confidence is assigned here by rules, per layer, never taken from the model.
 */

export type Level = "high" | "medium" | "low";

/**
 * How well established each heuristic is in CRO practice. This is a rule table that
 * people review and edit; it is not model output. A heuristic not listed here is "low".
 */
export const HEURISTIC_STRENGTH: Readonly<Record<string, Level>> = {
  value_prop_clarity: "high",
  cta_visibility: "high",
  form_field_reduction: "high",
  mobile_tap_targets: "high",
  page_speed: "high",
  single_primary_action: "medium",
  cta_contrast: "medium",
  social_proof_near_cta: "medium",
  trust_signals: "medium",
  above_fold_content: "medium",
  pricing_clarity: "medium",
  objection_handling: "low",
};

export const FINDING_CATEGORIES = [
  "conversion",
  "clarity",
  "trust",
  "friction",
  "mobile",
  "performance",
  "accessibility",
] as const;

/** [x, y, width, height] in screenshot pixels. */
const BBox = z.tuple([z.number().min(0), z.number().min(0), z.number().positive(), z.number().positive()]);

export const Evidence = z.discriminatedUnion("type", [
  z.strictObject({
    type: z.literal("dom"),
    selector: z.string().min(1).max(300),
    expected_count: z.number().int().min(0),
  }),
  z.strictObject({
    type: z.literal("screenshot"),
    screenshot_id: z.string().min(1),
    bbox: BBox,
  }),
  z.strictObject({
    type: z.literal("metric"),
    name: z.string().min(1),
    value: z.number(),
  }),
]);
export type Evidence = z.infer<typeof Evidence>;

export const Finding = z.strictObject({
  id: z.string().min(1).max(64),
  category: z.enum(FINDING_CATEGORIES),
  priority: z.enum(["high", "medium", "low"]),
  page_url: z.url(),
  /** Facts only. Interpretation goes in `inference`. */
  observation: z.string().min(10).max(500),
  evidence: z.array(Evidence).min(1).max(10),
  inference: z.string().min(10).max(500),
  heuristic: z.string().min(1).max(64),
  proposed_change: z.string().min(10).max(500),
  /** What the experiment should move, so a test can prove the finding wrong. */
  predicted_effect: z.strictObject({
    metric: z.string().min(1).max(64),
    direction: z.enum(["up", "down"]),
  }),
});
export type Finding = z.infer<typeof Finding>;

/** What the Scout captured with code (Playwright), never written by an LLM. */
export interface PageSnapshot {
  url: string;
  html: string;
  screenshots: { id: string; viewport: "desktop" | "mobile"; width: number; height: number }[];
  /** Measured values, e.g. cta_size_ratio, min_contrast_ratio, form_field_count. */
  metrics: Record<string, number>;
}

/**
 * Confidence is kept separate per layer, so an AI assumption is never shown as a verified fact.
 *  - observation:    the facts were checked against the snapshot by code.
 *  - interpretation: how strongly CRO practice supports the explanation. A level, not a probability.
 *  - hypothesis:     untested until there is data. A prior comes from past experiments (Librarian);
 *                    the only real percentage comes later, from this experiment's results (Analyst).
 */
export interface ConfidenceProfile {
  observation: "verified";
  interpretation: Level;
  hypothesis: { status: "untested" } | { status: "prior"; similar_tests: number; wins: number };
}

export interface HypothesisPrior {
  similar_tests: number;
  wins: number;
}

export interface Check {
  /** Index into finding.evidence, or null for checks on the finding as a whole. */
  evidence_index: number | null;
  ok: boolean;
  detail: string;
}

export type ValidationResult =
  | { status: "verified"; finding: Finding; confidence: ConfidenceProfile; checks: Check[] }
  | { status: "rejected"; reasons: string[]; checks: Check[] };

export interface ValidatorOptions {
  /** Allowed relative difference between a claimed and a measured metric. */
  metricRelTolerance?: number;
  /** Allowed absolute difference, for values near zero. */
  metricAbsTolerance?: number;
}

/** Words that signal interpretation leaking into the observation field. */
const SPECULATIVE =
  /\b(may|might|could|likely|unlikely|probably|perhaps|possibly|seems?|appears? to|users? (feel|think|want|prefer)|visitors? (feel|think|want|prefer)|confus\w*|frustrat\w*|overwhelm\w*)\b/i;

type ParsedDocument = ReturnType<typeof parseHTML>["document"];
const documentCache = new WeakMap<PageSnapshot, ParsedDocument>();

function documentFor(snapshot: PageSnapshot): ParsedDocument {
  let doc = documentCache.get(snapshot);
  if (!doc) {
    doc = parseHTML(snapshot.html).document;
    documentCache.set(snapshot, doc);
  }
  return doc;
}

function normalizeUrl(u: string): string {
  try {
    const url = new URL(u);
    url.hash = "";
    return url.toString().replace(/\/$/, "");
  } catch {
    return u;
  }
}

function checkEvidence(ev: Evidence, snapshot: PageSnapshot, opts: Required<ValidatorOptions>): Omit<Check, "evidence_index"> {
  switch (ev.type) {
    case "dom": {
      let count: number;
      try {
        count = documentFor(snapshot).querySelectorAll(ev.selector).length;
      } catch {
        return { ok: false, detail: `invalid CSS selector "${ev.selector}"` };
      }
      return count === ev.expected_count
        ? { ok: true, detail: `selector "${ev.selector}" matches ${count} element(s)` }
        : { ok: false, detail: `selector "${ev.selector}" matches ${count} element(s), finding claims ${ev.expected_count}` };
    }
    case "screenshot": {
      const shot = snapshot.screenshots.find((s) => s.id === ev.screenshot_id);
      if (!shot) return { ok: false, detail: `screenshot "${ev.screenshot_id}" does not exist in the snapshot` };
      const [x, y, w, h] = ev.bbox;
      if (x + w > shot.width || y + h > shot.height) {
        return {
          ok: false,
          detail: `box [${ev.bbox.join(", ")}] falls outside screenshot "${shot.id}" (${shot.width}x${shot.height})`,
        };
      }
      return { ok: true, detail: `box lies inside ${shot.viewport} screenshot "${shot.id}"` };
    }
    case "metric": {
      const measured = snapshot.metrics[ev.name];
      if (measured === undefined) {
        return { ok: false, detail: `metric "${ev.name}" was not measured by the Scout, so it can't be verified` };
      }
      const tolerance = Math.max(Math.abs(measured) * opts.metricRelTolerance, opts.metricAbsTolerance);
      return Math.abs(ev.value - measured) <= tolerance
        ? { ok: true, detail: `metric "${ev.name}" = ${measured} (claimed ${ev.value})` }
        : { ok: false, detail: `metric "${ev.name}" measured ${measured}, finding claims ${ev.value}` };
    }
  }
}

const DOWNGRADE: Record<Level, Level> = { high: "medium", medium: "low", low: "low" };

export function confidenceProfile(finding: Finding, prior?: HypothesisPrior): ConfidenceProfile {
  let interpretation: Level = HEURISTIC_STRENGTH[finding.heuristic] ?? "low";
  // An interpretation resting on one kind of evidence is weaker than one checked two ways.
  if (new Set(finding.evidence.map((e) => e.type)).size < 2) interpretation = DOWNGRADE[interpretation];
  return {
    observation: "verified",
    interpretation,
    hypothesis:
      prior && prior.similar_tests > 0
        ? { status: "prior", similar_tests: prior.similar_tests, wins: Math.min(prior.wins, prior.similar_tests) }
        : { status: "untested" },
  };
}

export interface ValidateOptions extends ValidatorOptions {
  /** Results of similar past experiments, from the Librarian. */
  prior?: HypothesisPrior;
}

export function validateFinding(input: unknown, snapshot: PageSnapshot, options: ValidateOptions = {}): ValidationResult {
  const opts: Required<ValidatorOptions> = {
    metricRelTolerance: options.metricRelTolerance ?? 0.05,
    metricAbsTolerance: options.metricAbsTolerance ?? 0.01,
  };

  const parsed = Finding.safeParse(input);
  if (!parsed.success) {
    const reasons = parsed.error.issues.map((i) => `${i.path.join(".") || "finding"}: ${i.message}`);
    return { status: "rejected", reasons, checks: [] };
  }
  const finding = parsed.data;
  const checks: Check[] = [];

  const sameUrl = normalizeUrl(finding.page_url) === normalizeUrl(snapshot.url);
  checks.push({
    evidence_index: null,
    ok: sameUrl,
    detail: sameUrl ? "page_url matches the snapshot" : `page_url ${finding.page_url} is not the snapshot page ${snapshot.url}`,
  });

  const speculative = finding.observation.match(SPECULATIVE);
  checks.push({
    evidence_index: null,
    ok: !speculative,
    detail: speculative
      ? `observation contains interpretation ("${speculative[0]}"); move it to inference`
      : "observation states facts only",
  });

  finding.evidence.forEach((ev, i) => checks.push({ evidence_index: i, ...checkEvidence(ev, snapshot, opts) }));

  const failed = checks.filter((c) => !c.ok);
  if (failed.length > 0) {
    return {
      status: "rejected",
      reasons: failed.map((c) => (c.evidence_index === null ? c.detail : `evidence[${c.evidence_index}]: ${c.detail}`)),
      checks,
    };
  }
  return { status: "verified", finding, confidence: confidenceProfile(finding, options.prior), checks };
}
