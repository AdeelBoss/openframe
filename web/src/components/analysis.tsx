"use client";

import type { Agent, Analysis, FeedLine, Finding, Hypothesis, Score, Variant, Visitor } from "@/lib/api";
import { screenshotUrl, variantShotUrl, visitStepUrl } from "@/lib/api";
import { useEffect, useRef, useState } from "react";

const STATUS_STYLE: Record<string, string> = {
  waiting: "text-muted border-line",
  working: "text-accent border-accent",
  done: "text-ok border-ok/40",
  failed: "text-bad border-bad/50",
  skipped: "text-muted border-line opacity-60",
};
const STATUS_LABEL: Record<string, string> = { waiting: "Waiting", working: "Working", done: "Done", failed: "Failed", skipped: "Skipped" };

function StatusIcon({ status }: { status: string }) {
  if (status === "working")
    return <span aria-hidden className="inline-block h-3 w-3 animate-spin rounded-full border-2 border-accent border-t-transparent" />;
  const glyph = { done: "✓", failed: "✕", skipped: "–", waiting: "○" }[status] ?? "○";
  return <span aria-hidden className="font-mono text-sm">{glyph}</span>;
}

export function AgentPipeline({ agents }: { agents: Agent[] }) {
  return (
    <ol className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-7">
      {agents.map((a, i) => (
        <li key={a.key} className={`rounded-xl border bg-panel p-3 ${STATUS_STYLE[a.status]}`}>
          <div className="flex items-center justify-between gap-2">
            <span className="font-mono text-xs text-muted">{i + 1}</span>
            <span className="flex items-center gap-1 text-xs font-medium">
              <StatusIcon status={a.status} />
              {STATUS_LABEL[a.status]}
            </span>
          </div>
          <p className="mt-1 font-semibold text-foreground">{a.name}</p>
          <p className="text-xs leading-snug text-muted">{a.role}</p>
          {a.detail && <p className="mt-1 text-xs text-foreground/80">{a.detail}</p>}
        </li>
      ))}
    </ol>
  );
}

export function ScoreCard({ score, previous }: { score: Score; previous?: Analysis["previous_score"] }) {
  const r = 46;
  const circ = 2 * Math.PI * r;
  const color = score.overall >= 80 ? "var(--ok)" : score.overall >= 60 ? "var(--warn)" : "var(--bad)";
  return (
    <section className="rounded-2xl border border-line bg-panel p-5">
      <div className="flex flex-wrap items-baseline gap-2">
        <h2 className="text-sm font-semibold">Page health</h2>
        {previous && (
          <span className={`text-xs ${score.overall > previous.overall ? "text-ok" : score.overall < previous.overall ? "text-bad" : "text-muted"}`}>
            {previous.overall} → {score.overall} since the analysis of {new Date(previous.created_at).toLocaleString()}
            {previous.change_applied ? ", before its change was applied" : ""}
          </span>
        )}
      </div>
      <div className="mt-3 flex items-center gap-5">
        <svg width="120" height="120" viewBox="0 0 120 120" role="img" aria-label={`Page health ${score.overall} out of 100`}>
          <circle cx="60" cy="60" r={r} fill="none" stroke="var(--line)" strokeWidth="10" />
          <circle
            cx="60"
            cy="60"
            r={r}
            fill="none"
            stroke={color}
            strokeWidth="10"
            strokeLinecap="round"
            strokeDasharray={`${(score.overall / 100) * circ} ${circ}`}
            transform="rotate(-90 60 60)"
            style={{ transition: "stroke-dasharray 600ms ease" }}
          />
          <text x="60" y="66" textAnchor="middle" fontSize="28" fontWeight="600" fill="var(--foreground)">
            {score.overall}
          </text>
        </svg>
        <div className="min-w-0 flex-1 space-y-1.5">
          {Object.entries(score.categories).map(([cat, value]) => (
            <div key={cat} className="flex items-center gap-2 text-xs">
              <span className="w-24 shrink-0 capitalize text-muted">{cat}</span>
              <span className="h-1.5 flex-1 overflow-hidden rounded-full bg-line">
                <span className="block h-full rounded-full" style={{ width: `${value}%`, background: value >= 80 ? "var(--ok)" : value >= 60 ? "var(--warn)" : "var(--bad)" }} />
              </span>
              <span className="w-7 text-right font-mono tabular-nums">{value}</span>
            </div>
          ))}
        </div>
      </div>
      <p className="mt-3 text-xs leading-relaxed text-muted">
        Heuristic, from {score.verified_findings} verified finding(s). {score.explanation.split(". ").slice(-1)[0]}
      </p>
    </section>
  );
}

const FINDING_BADGE: Record<string, [string, string]> = {
  verified: ["Verified", "bg-ok/15 text-ok"],
  proposed: ["Checking…", "bg-accent/15 text-accent"],
  rejected: ["Rejected", "bg-bad/15 text-bad"],
  dropped: ["Rejected", "bg-bad/15 text-bad"],
};

export function FindingCard({ f }: { f: Finding }) {
  const [label, style] = FINDING_BADGE[f.status] ?? ["?", ""];
  const verified = f.status === "verified";
  return (
    <article className={`rounded-xl border border-line bg-panel p-4 ${verified ? "" : "opacity-75"}`}>
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className={`rounded-full px-2 py-0.5 font-medium ${style}`}>{label}</span>
        <span className="rounded-full border border-line px-2 py-0.5 capitalize">{f.priority} priority</span>
        <span className="capitalize text-muted">{f.category}</span>
        <span className="ml-auto font-mono text-muted">{f.id}</span>
      </div>
      <p className="mt-2 text-sm">
        <span className="font-medium">{verified ? "Verified fact: " : "Claimed: "}</span>
        {f.observation}
      </p>
      <p className="mt-1 text-sm text-muted">
        <span className="font-medium text-foreground/80">AI interpretation{f.confidence ? ` (support: ${f.confidence.interpretation})` : ""}: </span>
        {f.inference}
      </p>
      {verified && <p className="mt-1 text-sm"><span className="font-medium">Suggested change: </span>{f.proposed_change}</p>}
      {f.reasons.length > 0 && <p className="mt-2 text-xs text-bad">Why it was rejected: {f.reasons[0]}</p>}
      {f.checks.length > 0 && (
        <details className="mt-2 text-xs text-muted">
          <summary className="cursor-pointer">Evidence checks ({f.checks.length})</summary>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">
            {f.checks.map((c, i) => (
              <li key={i}>{c}</li>
            ))}
          </ul>
        </details>
      )}
    </article>
  );
}

export function Ideas({ ideas }: { ideas: Hypothesis[] }) {
  return (
    <ol className="space-y-2">
      {ideas.map((h, i) => (
        <li key={h.id} className="rounded-xl border border-line bg-panel p-3 text-sm">
          <div className="flex items-center gap-2 text-xs text-muted">
            <span className="font-mono">#{i + 1}</span>
            <span>
              Impact {h.ice.impact} · Confidence {h.ice.confidence} · Ease {h.ice.ease}
            </span>
            {h.status === "chosen" && <span className="ml-auto rounded-full bg-accent/15 px-2 py-0.5 text-accent">Built</span>}
            {h.status === "dropped" && <span className="ml-auto text-bad">Dropped</span>}
          </div>
          <p className="mt-1">{h.statement}</p>
        </li>
      ))}
    </ol>
  );
}

function Shot({ src, alt, caption }: { src: string; alt: string; caption: string }) {
  return (
    <figure className="min-w-0">
      {/* eslint-disable-next-line @next/next/no-img-element -- screenshots come from the API, per analysis */}
      <img src={src} alt={alt} loading="lazy" className="max-h-[420px] w-full rounded-lg border border-line bg-white object-cover object-top" />
      <figcaption className="mt-1 text-xs text-muted">{caption}</figcaption>
    </figure>
  );
}

export function Screenshots({ analysis }: { analysis: Analysis }) {
  if (!analysis.screenshots.length) return null;
  return (
    <div className="grid grid-cols-[3fr_1fr] gap-3">
      {analysis.screenshots.map((s) => (
        <Shot key={s.viewport} src={screenshotUrl(analysis.id, s.viewport)} alt={`${s.viewport} screenshot of the page`} caption={`${s.viewport}, ${s.width}px wide`} />
      ))}
    </div>
  );
}

export function VariantPreview({ id, variants }: { id: string; variants: Variant[] }) {
  const passed = [...variants].reverse().find((v) => v.status === "passed");
  const shown = passed ?? variants[variants.length - 1];
  const failed = variants.filter((v) => v.status === "failed");
  if (!shown) return null;
  const has = (n: string) => shown.screenshots.includes(n);
  return (
    <section className="rounded-2xl border border-line bg-panel p-5">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-sm font-semibold">Variant preview</h2>
        <span className={`rounded-full px-2 py-0.5 text-xs ${shown.status === "passed" ? "bg-ok/15 text-ok" : "bg-accent/15 text-accent"}`}>
          {shown.status === "passed" ? "Passed QA on desktop and mobile" : shown.status === "failed" ? "Rejected by QA" : "Checking…"}
        </span>
        <span className="text-xs text-muted">for {shown.finding_ids.join(", ")} · revision {shown.revision}</span>
      </div>
      <p className="mt-2 text-base font-medium">{shown.summary || shown.changes[0]}</p>
      <details className="mt-2 text-sm text-muted">
        <summary className="cursor-pointer">Exact changes ({shown.changes.length}) and the Builder&apos;s reasoning</summary>
        <ul className="mt-2 list-disc space-y-0.5 pl-5 text-foreground">
          {shown.changes.map((c, i) => (
            <li key={i}>{c}</li>
          ))}
        </ul>
        {shown.rationale && <p className="mt-2">{shown.rationale}</p>}
      </details>
      {(has("desktop_before") || has("mobile_before")) && (
        <div className="mt-4 grid gap-3 sm:grid-cols-2">
          {has("desktop_before") && <Shot src={variantShotUrl(id, shown.id, "desktop_before")} alt="Desktop, original" caption="Desktop, original" />}
          {has("desktop_after") && <Shot src={variantShotUrl(id, shown.id, "desktop_after")} alt="Desktop, with the change" caption="Desktop, with the change" />}
          {has("mobile_before") && <Shot src={variantShotUrl(id, shown.id, "mobile_before")} alt="Mobile, original" caption="Mobile, original" />}
          {has("mobile_after") && <Shot src={variantShotUrl(id, shown.id, "mobile_after")} alt="Mobile, with the change" caption="Mobile, with the change" />}
        </div>
      )}
      {failed.length > 0 && (
        <details className="mt-3 text-xs text-muted">
          <summary className="cursor-pointer">Earlier attempts QA Guard sent back ({failed.length})</summary>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">
            {failed.flatMap((v) => v.qa_reasons.map((r, i) => <li key={`${v.id}-${i}`}>Revision {v.revision}: {r}</li>))}
          </ul>
        </details>
      )}
      <p className="mt-3 text-xs text-muted">This is a preview only. Nothing changes on the live site until its owner installs OpenFrame and approves a test.</p>
    </section>
  );
}

const OUTCOME: Record<Visitor["outcome"], [string, string]> = {
  succeeded: ["Got there", "bg-ok/15 text-ok"],
  gave_up: ["Gave up", "bg-bad/15 text-bad"],
  step_limit: ["Ran out of steps", "bg-bad/15 text-bad"],
  blocked: ["Couldn't continue", "bg-muted/15 text-muted"],
};

export function Journey({ id, v }: { id: string; v: Visitor }) {
  const [open, setOpen] = useState<number | null>(null);
  const [label, style] = OUTCOME[v.outcome] ?? [v.outcome, ""];
  const shown = v.steps.find((s) => s.n === open);
  return (
    <article className="rounded-2xl border border-line bg-panel p-4">
      <header className="flex flex-wrap items-center gap-2">
        <h3 className="font-medium">{v.persona}</h3>
        <span className="text-xs text-muted">{v.device}</span>
        <span className={`ml-auto rounded-full px-2 py-0.5 text-xs font-medium ${style}`}>{label}</span>
      </header>
      <p className="mt-1 text-sm text-muted">Task: {v.task}</p>
      {v.struggles.length > 0 && (
        <ul className="mt-2 list-disc space-y-0.5 pl-5 text-sm">
          {v.struggles.map((s, i) => (
            <li key={i}>{s}</li>
          ))}
        </ul>
      )}
      <details className="mt-3 text-sm">
        <summary className="cursor-pointer text-muted">Step by step ({v.steps.length})</summary>
        <ol className="mt-2 space-y-2">
          {v.steps.map((s) => (
            <li key={s.n} className={`border-l-2 pl-2 ${s.struggle ? "border-bad" : "border-line"}`}>
              <p>
                <span className="font-mono text-xs text-muted">{s.n}.</span> {s.thought || s.action}
              </p>
              <p className="text-xs text-muted">
                {s.action}
                {s.target ? ` "${s.target}"` : ""}
                {s.text ? ` → "${s.text}"` : ""}
                {s.result ? ` · ${s.result}` : ""}
              </p>
              {s.struggle && <p className="text-xs text-bad">Struggle: {s.struggle}</p>}
              {s.blocked.length > 0 && <p className="text-xs text-muted">Blocked for safety: {s.blocked.join("; ")}</p>}
              {s.screenshot && (
                <button type="button" onClick={() => setOpen(open === s.n ? null : s.n)} className="text-xs text-accent underline-offset-2 hover:underline">
                  {open === s.n ? "Hide screen" : "Show screen"}
                </button>
              )}
              {shown && shown.n === s.n && (
                <div className="mt-2">
                  <Shot src={visitStepUrl(id, v.id, s.n)} alt={`What ${v.persona} saw at step ${s.n}`} caption={s.url} />
                </div>
              )}
            </li>
          ))}
        </ol>
      </details>
    </article>
  );
}

export function VisitorJourneys({ id, visitors }: { id: string; visitors: Visitor[] }) {
  return (
    <section>
      <h2 className="mb-1 text-sm font-semibold">Simulated visitors</h2>
      <p className="mb-2 text-xs text-muted">
        AI visitors tried to use the site, read-only: they can browse and type, but forms are never submitted. Their
        struggles become evidence the Auditor can cite. They are a simulation, not real user data.
      </p>
      <div className="grid gap-3 md:grid-cols-3">
        {visitors.map((v) => (
          <Journey key={v.id} id={id} v={v} />
        ))}
      </div>
    </section>
  );
}

const AGENT_NAME: Record<string, string> = {
  api: "You",
  orchestrator: "Orchestrator",
  scout: "Scout",
  visitor: "Visitors",
  launcher: "Launcher",
  analyst: "Analyst",
  librarian: "Librarian",
  auditor: "Auditor",
  validator: "Validator",
  strategist: "Strategist",
  builder: "Builder",
  qa_guard: "QA Guard",
};

export function Feed({ lines }: { lines: FeedLine[] }) {
  const end = useRef<HTMLLIElement>(null);
  useEffect(() => {
    end.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [lines.length]);
  return (
    <ol className="max-h-[70vh] space-y-2 overflow-y-auto pr-1 text-sm" aria-live="polite">
      {lines.map((l, i) => (
        <li key={i} className={`border-l-2 pl-2 ${l.type.endsWith("rejected") || l.type === "qa.failed" || l.type === "task.failed" ? "border-bad" : l.type.endsWith("verified") || l.type === "qa.passed" ? "border-ok" : "border-line"}`}>
          <p className="text-xs text-muted">
            <span className="font-medium text-foreground">{AGENT_NAME[l.agent] ?? l.agent}</span> · {new Date(l.time).toLocaleTimeString()}
          </p>
          <p>{l.text}</p>
        </li>
      ))}
      <li ref={end} />
    </ol>
  );
}
