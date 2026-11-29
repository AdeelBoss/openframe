// Talks to the OpenFrame API. Set NEXT_PUBLIC_API_URL at build time (e.g. on Vercel).
export const API_URL = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:4000").replace(/\/$/, "");

const CODE_KEY = "openframe_access_code";

export function getCode(): string {
  try {
    return localStorage.getItem(CODE_KEY) || "";
  } catch {
    return "";
  }
}

export function setCode(code: string): void {
  try {
    localStorage.setItem(CODE_KEY, code);
  } catch {
    /* private mode: the code is just not remembered */
  }
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

/** FastAPI sends `detail` as text for our own errors and as a list of objects for invalid requests. */
function errorText(status: number, detail: unknown): string {
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail) && detail.length) {
    const first = detail[0] as { msg?: string; loc?: unknown[] };
    const field = Array.isArray(first.loc) ? first.loc.filter((x) => x !== "body").join(".") : "";
    return `The server refused the request${field ? ` (${field}: ${first.msg ?? "invalid"})` : ""}. If you just updated OpenFrame, rebuild the API.`;
  }
  return `Request failed (${status})`;
}

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_URL}${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", "X-Access-Code": getCode(), ...(init.headers || {}) },
      cache: "no-store",
    });
  } catch {
    throw new ApiError(0, `Can't reach the OpenFrame API at ${API_URL}. Is it running?`);
  }
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(res.status, errorText(res.status, body.detail));
  return body as T;
}

export function startAnalysis(url: string, goal = "", fresh = false): Promise<{ id: string; reused: boolean }> {
  return call("/v1/analyses", { method: "POST", body: JSON.stringify({ url, goal, fresh }) });
}

/** Where people open the demo store in their own browser (the agents reach it as http://demo/). */
export const DEMO_STORE_URL = (process.env.NEXT_PUBLIC_DEMO_URL || "http://localhost:4300").replace(/\/$/, "");

/** Demo store only: test the previewed change with simulated visitors; a winner is applied to the store. */
export function approveAnalysis(id: string): Promise<{ id: string; approved: boolean }> {
  return call(`/v1/analyses/${encodeURIComponent(id)}/approve`, { method: "POST" });
}

export function getDemo(): Promise<{ enabled: boolean; changed_pages: string[] }> {
  return call("/v1/demo");
}

export function resetDemo(): Promise<{ ok: boolean }> {
  return call("/v1/demo/reset", { method: "POST" });
}

export function visitStepUrl(id: string, session: string, step: number): string {
  return `${API_URL}/v1/analyses/${encodeURIComponent(id)}/visits/${encodeURIComponent(session)}/${step}?code=${encodeURIComponent(getCode())}`;
}

export function getAnalysis(id: string): Promise<Analysis> {
  return call(`/v1/analyses/${encodeURIComponent(id)}`);
}

export function screenshotUrl(id: string, viewport: string): string {
  return `${API_URL}/v1/analyses/${encodeURIComponent(id)}/screenshots/${viewport}?code=${encodeURIComponent(getCode())}`;
}

export function variantShotUrl(id: string, variant: string, name: string): string {
  return `${API_URL}/v1/analyses/${encodeURIComponent(id)}/variants/${encodeURIComponent(variant)}/${name}?code=${encodeURIComponent(getCode())}`;
}

export type AgentStatus = "waiting" | "working" | "done" | "failed" | "skipped";

export interface Agent {
  key: string;
  name: string;
  role: string;
  status: AgentStatus;
  detail: string;
}

export interface Finding {
  id: string;
  status: "proposed" | "verified" | "rejected" | "dropped";
  category: string;
  priority: "high" | "medium" | "low";
  heuristic: string;
  observation: string;
  inference: string;
  proposed_change: string;
  confidence: { observation: string; interpretation: "high" | "medium" | "low"; hypothesis: { status: string } } | null;
  checks: string[];
  reasons: string[];
}

export interface Score {
  overall: number;
  categories: Record<string, number>;
  verified_findings: number;
  kind: "heuristic";
  explanation: string;
}

export interface Hypothesis {
  id: string;
  statement: string;
  ice: { impact: number; confidence: number; ease: number };
  status: string;
  finding_ids: string[];
  score: number;
}

export interface Variant {
  id: string;
  status: "built" | "passed" | "failed";
  revision: number;
  finding_ids: string[];
  summary: string;
  rationale: string;
  changes: string[];
  qa_reasons: string[];
  screenshots: string[];
}

export interface VisitStep {
  n: number;
  action: string;
  target: string;
  text: string;
  thought: string;
  struggle: string;
  result: string;
  url: string;
  blocked: string[];
  screenshot: boolean;
}

export interface Visitor {
  id: string;
  persona: string;
  device: "desktop" | "mobile";
  task: string;
  outcome: "succeeded" | "gave_up" | "step_limit" | "blocked";
  struggles: string[];
  steps: VisitStep[];
}

export interface Approval {
  allowed: boolean;
  reason: string;
  variant_ids: string[];
}

export interface TestStep {
  key: string;
  name: string;
  role: string;
  status: AgentStatus;
  detail: string;
}

export interface ArmResult {
  visitors: number;
  succeeded: number;
  avg_steps: number | null;
  struggles: number;
  session_ids: string[];
}

export interface TestView {
  state: string;
  done: boolean;
  steps: TestStep[];
  comparison: { control: ArmResult; variant: ArmResult; outcome: "better" | "not_better"; reason: string } | null;
  journeys: { control: Visitor[]; variant: Visitor[] };
  shipped: { variant_id: string; path: string; at: string } | null;
  lesson: string | null;
}

export interface FeedLine {
  time: string;
  agent: string;
  type: string;
  text: string;
  /** Readable form for the live activity panel (older API versions may not send these). */
  title?: string;
  detail?: string;
  category?: "agents" | "browser" | "qa";
  tone?: "ok" | "bad" | "warn" | "neutral";
}

export interface Analysis {
  id: string;
  url?: string;
  state: string;
  done: boolean;
  failure_reason?: string | null;
  created_at?: string;
  goal?: string;
  agents: Agent[];
  screenshots: { viewport: string; width: number; height: number }[];
  metrics?: Record<string, number>;
  findings: Finding[];
  visitors?: Visitor[];
  score?: Score | null;
  previous_score?: { id: string; overall: number; created_at: string; change_applied: boolean } | null;
  approval?: Approval;
  test?: TestView | null;
  hypotheses?: Hypothesis[];
  variants?: Variant[];
  feed: FeedLine[];
  cost_usd?: number;
}
