"use client";

/** The content of an investigation: what the Scout saw, the visitors' journeys, findings, ideas, and
 * the variant with its QA history. */

import { useState } from "react";

import { AlertIcon, ChevronIcon, MonitorIcon, PhoneIcon, ShieldIcon } from "@/components/icons";
import { Card, Pill, SectionTitle, useCountUp, type Tone } from "@/components/investigation";
import type { Analysis, Finding, Hypothesis, Score, Variant, Visitor } from "@/lib/api";
import { plain, screenshotUrl, variantShotUrl, visitStepUrl } from "@/lib/api";

// ---- screenshots --------------------------------------------------------------------------------

export function Shot({ src, alt, caption, tall }: { src: string; alt: string; caption?: string; tall?: boolean }) {
  return (
    <figure className="min-w-0">
      {/* eslint-disable-next-line @next/next/no-img-element -- screenshots come from the API, per analysis */}
      <img
        src={src}
        alt={alt}
        loading="lazy"
        className={`w-full rounded-lg border border-line bg-white object-cover object-top ${tall ? "max-h-[520px]" : "max-h-[360px]"}`}
      />
      {caption && <figcaption className="mt-1.5 truncate text-xs text-muted">{caption}</figcaption>}
    </figure>
  );
}

export function Screenshots({ analysis }: { analysis: Analysis }) {
  if (!analysis.screenshots.length) return null;
  return (
    <div className="grid grid-cols-[3fr_1fr] gap-3">
      {analysis.screenshots.map((s) => (
        <Shot
          key={s.viewport}
          src={screenshotUrl(analysis.id, s.viewport)}
          alt={`${s.viewport} screenshot of the page`}
          caption={`${s.viewport === "desktop" ? "Desktop" : "Mobile"}, ${s.width}px wide`}
          tall
        />
      ))}
    </div>
  );
}

/** Original and changed page in one frame: drag the handle to compare. */
export function CompareSlider({ before, after, label }: { before: string; after: string; label: string }) {
  const [pos, setPos] = useState(50);
  return (
    <figure className="min-w-0">
      <div className="relative overflow-hidden rounded-lg border border-line bg-white">
        {/* eslint-disable-next-line @next/next/no-img-element -- API screenshots */}
        <img src={after} alt={`${label}, with the change`} className="block max-h-[520px] w-full object-cover object-top" />
        <div className="absolute inset-0 overflow-hidden" style={{ clipPath: `inset(0 ${100 - pos}% 0 0)` }}>
          {/* eslint-disable-next-line @next/next/no-img-element -- API screenshots */}
          <img src={before} alt={`${label}, original`} className="block max-h-[520px] w-full object-cover object-top" />
        </div>
        <div className="pointer-events-none absolute inset-y-0 w-0.5 bg-accent shadow-[0_0_0_1px_rgba(0,0,0,0.25)]" style={{ left: `${pos}%` }}>
          <span className="absolute top-1/2 left-1/2 grid h-7 w-7 -translate-x-1/2 -translate-y-1/2 place-items-center rounded-full bg-accent text-[10px] font-bold text-white shadow-lg">
            ⇆
          </span>
        </div>
        <span className="absolute left-2 top-2 rounded bg-black/60 px-1.5 py-0.5 text-[11px] text-white">Original</span>
        <span className="absolute right-2 top-2 rounded bg-accent/90 px-1.5 py-0.5 text-[11px] text-white">With the change</span>
        <input
          type="range"
          min={0}
          max={100}
          value={pos}
          onChange={(e) => setPos(Number(e.target.value))}
          aria-label={`Compare the original and the changed page, ${label}`}
          className="absolute inset-0 h-full w-full cursor-ew-resize opacity-0"
        />
      </div>
      <figcaption className="mt-1.5 text-xs text-muted">{label}: drag to compare</figcaption>
    </figure>
  );
}

// ---- page health ----------------------------------------------------------------------------------

const healthColor = (v: number) => (v >= 80 ? "var(--ok)" : v >= 60 ? "var(--warn)" : "var(--bad)");

export function ScoreCard({ score, previous }: { score: Score; previous?: Analysis["previous_score"] }) {
  const shown = useCountUp(score.overall);
  const r = 46;
  const circ = 2 * Math.PI * r;
  const delta = previous ? score.overall - previous.overall : 0;
  return (
    <Card>
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-sm font-semibold">Page health</h2>
        {previous && (
          <Pill tone={delta > 0 ? "ok" : delta < 0 ? "bad" : "neutral"}>
            {previous.overall} → {score.overall} ({delta > 0 ? "+" : ""}
            {delta})
          </Pill>
        )}
      </div>
      {previous && (
        <p className="mt-1 text-xs text-muted">
          Compared with the analysis of {new Date(previous.created_at).toLocaleString()}
          {previous.change_applied ? ", before its change was applied" : ""}.
        </p>
      )}
      <div className="mt-3 flex flex-wrap items-center gap-6">
        <svg width="128" height="128" viewBox="0 0 120 120" role="img" aria-label={`Page health ${score.overall} out of 100`}>
          <circle cx="60" cy="60" r={r} fill="none" stroke="var(--line)" strokeWidth="10" />
          <circle
            cx="60"
            cy="60"
            r={r}
            fill="none"
            stroke={healthColor(score.overall)}
            strokeWidth="10"
            strokeLinecap="round"
            strokeDasharray={`${(shown / 100) * circ} ${circ}`}
            transform="rotate(-90 60 60)"
          />
          <text x="60" y="64" textAnchor="middle" fontSize="30" fontWeight="650" fill="var(--foreground)">
            {shown}
          </text>
          <text x="60" y="82" textAnchor="middle" fontSize="10" fill="var(--muted)">
            of 100
          </text>
        </svg>
        <div className="min-w-[200px] flex-1 space-y-2">
          {Object.entries(score.categories).map(([cat, value], i) => (
            <div key={cat} className="flex items-center gap-2 text-xs">
              <span className="w-24 shrink-0 capitalize text-muted">{cat}</span>
              <span className="h-1.5 flex-1 overflow-hidden rounded-full bg-panel-2">
                <span
                  className="block h-full rounded-full"
                  style={{
                    width: `${value}%`,
                    background: healthColor(value),
                    transition: `width 800ms cubic-bezier(0.2,0.7,0.2,1) ${i * 60}ms`,
                  }}
                />
              </span>
              <span className="w-7 text-right font-mono tabular-nums">{value}</span>
            </div>
          ))}
        </div>
      </div>
      <p className="mt-3 text-xs leading-relaxed text-muted">
        A heuristic from {score.verified_findings} verified finding(s), not a conversion rate.
      </p>
    </Card>
  );
}

// ---- findings and ideas ---------------------------------------------------------------------------

const FINDING_BADGE: Record<string, [string, Tone]> = {
  verified: ["Verified", "ok"],
  proposed: ["Checking…", "accent"],
  rejected: ["Rejected", "bad"],
  dropped: ["Rejected", "bad"],
};
const PRIORITY_DOT: Record<string, string> = { high: "bg-bad", medium: "bg-warn", low: "bg-muted" };

export function FindingCard({ f, index = 0 }: { f: Finding; index?: number }) {
  const [label, tone] = FINDING_BADGE[f.status] ?? ["?", "neutral"];
  const verified = f.status === "verified";
  return (
    <article
      className={`of-fade-up rounded-xl border bg-panel p-4 transition hover:border-accent/40 ${verified ? "border-line" : "border-line/60 opacity-80"}`}
      style={{ animationDelay: `${Math.min(index, 8) * 60}ms` }}
    >
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <Pill tone={tone}>{label}</Pill>
        <span className="inline-flex items-center gap-1.5 capitalize text-muted">
          <span className={`h-1.5 w-1.5 rounded-full ${PRIORITY_DOT[f.priority] ?? "bg-muted"}`} aria-hidden />
          {f.priority} priority
        </span>
        <span className="capitalize text-muted">· {f.category}</span>
        <span className="ml-auto font-mono text-muted">{f.id}</span>
      </div>
      <p className="mt-2.5 text-sm font-medium leading-snug">{plain(f.observation)}</p>
      <p className="mt-1.5 text-sm text-muted">
        <span className="text-foreground/80">Why it matters{f.confidence ? ` (${f.confidence.interpretation} support)` : ""}: </span>
        {plain(f.inference)}
      </p>
      {verified && (
        <p className="mt-2 rounded-lg bg-panel-2 px-3 py-2 text-sm">
          <span className="text-accent">Suggested change: </span>
          {f.proposed_change}
        </p>
      )}
      {f.reasons.length > 0 && <p className="mt-2 text-xs text-bad">Rejected: {f.reasons[0]}</p>}
      {f.checks.length > 0 && (
        <details className="group mt-2 text-xs text-muted">
          <summary className="flex cursor-pointer list-none items-center gap-1 hover:text-foreground">
            <ChevronIcon className="transition group-open:rotate-90" width={12} height={12} />
            <ShieldIcon width={12} height={12} />
            Evidence checks ({f.checks.length})
          </summary>
          <ul className="mt-1.5 space-y-1 pl-5">
            {f.checks.map((c, i) => (
              <li key={i} className={f.status === "verified" ? "text-ok/90" : ""}>
                {plain(c)}
              </li>
            ))}
          </ul>
        </details>
      )}
    </article>
  );
}

function IceBar({ label, value }: { label: string; value: number }) {
  return (
    <span className="flex items-center gap-1.5">
      <span className="w-16 text-muted">{label}</span>
      <span className="h-1 w-14 overflow-hidden rounded-full bg-panel-2">
        <span className="block h-full rounded-full bg-accent" style={{ width: `${value * 10}%`, transition: "width 600ms ease" }} />
      </span>
      <span className="font-mono tabular-nums">{value}</span>
    </span>
  );
}

export function Ideas({ ideas }: { ideas: Hypothesis[] }) {
  return (
    <ol className="space-y-2">
      {ideas.map((h, i) => (
        <li
          key={h.id}
          className={`of-fade-up rounded-xl border p-3 text-sm ${h.status === "chosen" ? "border-accent/50 bg-accent/5" : "border-line bg-panel"}`}
          style={{ animationDelay: `${i * 70}ms` }}
        >
          <div className="flex items-center gap-2 text-xs">
            <span className="font-mono text-muted">#{i + 1}</span>
            <span className="font-mono text-muted">score {h.score}</span>
            {h.status === "chosen" && <Pill tone="accent">Chosen to build</Pill>}
            {h.status === "dropped" && <Pill tone="bad">Dropped</Pill>}
          </div>
          <p className="mt-1.5">{h.statement}</p>
          <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[11px]">
            <IceBar label="Impact" value={h.ice.impact} />
            <IceBar label="Confidence" value={h.ice.confidence} />
            <IceBar label="Ease" value={h.ice.ease} />
          </div>
        </li>
      ))}
    </ol>
  );
}

// ---- the variant and QA ---------------------------------------------------------------------------

export function VariantPreview({ id, variants }: { id: string; variants: Variant[] }) {
  const passed = [...variants].reverse().find((v) => v.status === "passed");
  const shown = passed ?? variants[variants.length - 1];
  const [view, setView] = useState<"desktop" | "mobile">("desktop");
  if (!shown) return null;
  const has = (n: string) => shown.screenshots.includes(n);
  const canCompare = has(`${view}_before`) && has(`${view}_after`);
  return (
    <Card>
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-sm font-semibold">Original vs. variant</h2>
        <Pill tone={shown.status === "passed" ? "ok" : shown.status === "failed" ? "bad" : "accent"} live={shown.status === "built"}>
          {shown.status === "passed" ? "Passed QA on desktop and mobile" : shown.status === "failed" ? "Rejected by QA" : "QA checking…"}
        </Pill>
        <span className="text-xs text-muted">
          revision {shown.revision} · for {shown.finding_ids.join(", ")}
        </span>
      </div>
      <p className="mt-3 text-base font-medium">{shown.summary || shown.changes[0]}</p>

      {(has("desktop_before") || has("mobile_before")) && (
        <div className="mt-4">
          <div className="mb-2 inline-flex rounded-lg bg-panel-2 p-1 text-xs">
            {(["desktop", "mobile"] as const).map((v) => (
              <button
                key={v}
                type="button"
                onClick={() => setView(v)}
                className={`flex items-center gap-1.5 rounded-md px-2.5 py-1 transition ${view === v ? "bg-panel text-foreground shadow" : "text-muted"}`}
              >
                {v === "desktop" ? <MonitorIcon width={13} height={13} /> : <PhoneIcon width={13} height={13} />}
                {v === "desktop" ? "Desktop" : "Mobile"}
              </button>
            ))}
          </div>
          <div key={view} className={`of-fade-up ${view === "mobile" ? "mx-auto max-w-[300px]" : ""}`}>
            {canCompare ? (
              <CompareSlider
                before={variantShotUrl(id, shown.id, `${view}_before`)}
                after={variantShotUrl(id, shown.id, `${view}_after`)}
                label={view === "desktop" ? "Desktop" : "Mobile"}
              />
            ) : (
              <p className="text-xs text-muted">No {view} preview yet.</p>
            )}
          </div>
        </div>
      )}

      <details className="group mt-4 text-sm">
        <summary className="flex cursor-pointer list-none items-center gap-1 text-xs text-muted hover:text-foreground">
          <ChevronIcon className="transition group-open:rotate-90" width={12} height={12} />
          Exact changes ({shown.changes.length}) and the Builder&apos;s reasoning
        </summary>
        <ul className="mt-2 space-y-1 pl-5 text-xs">
          {shown.changes.map((c, i) => (
            <li key={i} className="list-disc">
              {c}
            </li>
          ))}
        </ul>
        {shown.rationale && <p className="mt-2 pl-5 text-xs text-muted">{shown.rationale}</p>}
      </details>
      <p className="mt-3 text-xs text-muted">A preview only: nothing changes on the live site unless it is approved.</p>
    </Card>
  );
}

/** QA Guard's verdicts in order: rejections with their reasons, then the pass. */
export function QaHistory({ variants, labels = {} }: { variants: Variant[]; labels?: Record<string, string> }) {
  if (!variants.length) return null;
  return (
    <Card>
      <SectionTitle hint="Every revision and why QA Guard sent it back">QA challenges and validates</SectionTitle>
      <ol className="relative space-y-3 border-l border-line pl-5">
        {variants.map((v, i) => {
          const tone = v.status === "passed" ? "bg-ok" : v.status === "failed" ? "bg-bad" : "bg-accent";
          return (
            <li key={v.id} className="of-fade-up relative" style={{ animationDelay: `${i * 80}ms` }}>
              <span className={`absolute -left-[26px] top-1 h-3 w-3 rounded-full border-2 border-panel ${tone}`} aria-hidden />
              <p className="text-sm font-medium">
                {labels[v.id] ?? `Version ${v.revision + 1}`}:{" "}
                {v.status === "passed" ? (
                  <span className="text-ok">passed on desktop and mobile</span>
                ) : v.status === "failed" ? (
                  <span className="text-bad">sent back</span>
                ) : (
                  <span className="text-accent">being checked</span>
                )}
              </p>
              {v.qa_reasons.map((r, j) => (
                <p key={j} className="mt-0.5 flex gap-1.5 text-xs text-muted">
                  <AlertIcon width={12} height={12} className="mt-0.5 shrink-0 text-warn" />
                  {r}
                </p>
              ))}
            </li>
          );
        })}
      </ol>
    </Card>
  );
}

// ---- simulated visitors ---------------------------------------------------------------------------

const OUTCOME: Record<Visitor["outcome"], [string, Tone]> = {
  succeeded: ["Reached the goal", "ok"],
  gave_up: ["Gave up", "bad"],
  step_limit: ["Ran out of steps", "bad"],
  blocked: ["Could not continue", "neutral"],
};

export function Journey({ id, v, index = 0 }: { id: string; v: Visitor; index?: number }) {
  const [open, setOpen] = useState<number | null>(null);
  const [label, tone] = OUTCOME[v.outcome] ?? [v.outcome, "neutral"];
  const shown = v.steps.find((s) => s.n === open);
  return (
    <article className="of-fade-up rounded-xl border border-line bg-panel p-4" style={{ animationDelay: `${index * 90}ms` }}>
      <header className="flex items-start gap-2.5">
        <span className="mt-0.5 grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-line bg-panel-2 text-muted">
          {v.device === "mobile" ? <PhoneIcon /> : <MonitorIcon />}
        </span>
        <div className="min-w-0 flex-1">
          <h3 className="text-sm font-semibold leading-snug">{v.persona}</h3>
          <p className="mt-0.5 text-xs text-muted">Task: {v.task}</p>
          <div className="mt-2">
            <Pill tone={tone}>{label}</Pill>
          </div>
        </div>
      </header>

      {/* The path at a glance: one dot per step, red where the visitor struggled. */}
      <ol className="mt-3 flex flex-wrap items-center gap-1" aria-label="Steps">
        {v.steps.map((s) => (
          <li key={s.n}>
            <button
              type="button"
              disabled={!s.screenshot}
              onClick={() => setOpen(open === s.n ? null : s.n)}
              title={`${s.n}. ${s.thought || s.action}${s.struggle ? ` (struggle: ${s.struggle})` : ""}`}
              className={`h-2.5 rounded-full transition-all ${open === s.n ? "w-6" : "w-2.5"} ${
                s.struggle ? "bg-bad" : s.action === "done" ? "bg-ok" : "bg-accent/60"
              } enabled:hover:scale-125`}
              aria-label={`Step ${s.n}`}
            />
          </li>
        ))}
        <li className="ml-1 text-[11px] text-muted">{v.steps.length} steps</li>
      </ol>

      {v.struggles.length > 0 && (
        <ul className="mt-3 space-y-1">
          {v.struggles.map((s, i) => (
            <li key={i} className="flex gap-1.5 text-xs">
              <AlertIcon width={12} height={12} className="mt-0.5 shrink-0 text-bad" />
              <span>{s}</span>
            </li>
          ))}
        </ul>
      )}

      {shown && (
        <div className="of-fade-up mt-3">
          <p className="mb-1.5 text-xs">
            <span className="font-mono text-muted">{shown.n}.</span> {shown.thought || shown.action}
          </p>
          <Shot src={visitStepUrl(id, v.id, shown.n)} alt={`What ${v.persona} saw at step ${shown.n}`} caption={shown.url} />
        </div>
      )}

      <details className="group mt-3 text-sm">
        <summary className="flex cursor-pointer list-none items-center gap-1 text-xs text-muted hover:text-foreground">
          <ChevronIcon className="transition group-open:rotate-90" width={12} height={12} />
          Step by step
        </summary>
        <ol className="mt-2 space-y-2">
          {v.steps.map((s) => (
            <li key={s.n} className={`border-l-2 pl-2.5 ${s.struggle ? "border-bad" : "border-line"}`}>
              <p className="text-xs">
                <span className="font-mono text-muted">{s.n}.</span> {s.thought || s.action}
              </p>
              <p className="text-[11px] text-muted">
                {s.action}
                {s.target ? ` "${s.target}"` : ""}
                {s.text ? ` → "${s.text}"` : ""}
                {s.result ? ` · ${s.result}` : ""}
              </p>
              {s.blocked.length > 0 && <p className="text-[11px] text-muted">Blocked for safety: {s.blocked.join("; ")}</p>}
              {s.screenshot && (
                <button type="button" onClick={() => setOpen(open === s.n ? null : s.n)} className="text-[11px] text-accent hover:underline">
                  {open === s.n ? "Hide screen" : "Show screen"}
                </button>
              )}
            </li>
          ))}
        </ol>
      </details>
    </article>
  );
}

export function JourneyGrid({ id, visitors }: { id: string; visitors: Visitor[] }) {
  return (
    <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
      {visitors.map((v, i) => (
        <Journey key={v.id} id={id} v={v} index={i} />
      ))}
    </div>
  );
}
