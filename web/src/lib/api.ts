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
  if (!res.ok) throw new ApiError(res.status, body.detail || `Request failed (${res.status})`);
  return body as T;
}

export function startAnalysis(url: string): Promise<{ id: string; reused: boolean }> {
  return call("/v1/analyses", { method: "POST", body: JSON.stringify({ url }) });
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
  rationale: string;
  changes: string[];
  qa_reasons: string[];
  screenshots: string[];
}

export interface FeedLine {
  time: string;
  agent: string;
  type: string;
  text: string;
}

export interface Analysis {
  id: string;
  url?: string;
  state: string;
  done: boolean;
  failure_reason?: string | null;
  created_at?: string;
  agents: Agent[];
  screenshots: { viewport: string; width: number; height: number }[];
  metrics?: Record<string, number>;
  findings: Finding[];
  score?: Score | null;
  hypotheses?: Hypothesis[];
  variants?: Variant[];
  feed: FeedLine[];
  cost_usd?: number;
}
