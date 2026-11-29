"use client";

/** The building blocks of an investigation screen: header with progress and the step pipeline,
 * the story so far, the three areas, and the live activity panel. */

import Link from "next/link";
import { useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";

import {
  ActivityIcon,
  AlertIcon,
  ArrowDownIcon,
  BookIcon,
  BrainIcon,
  CheckCircleIcon,
  CheckIcon,
  ChevronIcon,
  FlaskIcon,
  GlobeIcon,
  SearchIcon,
  ShieldIcon,
  SparkIcon,
  UsersIcon,
  WandIcon,
  XIcon,
} from "@/components/icons";
import type { AgentStatus, FeedLine } from "@/lib/api";

// ---- time --------------------------------------------------------------------------------------

/** The current time, ticking every second while ``active`` (so render stays pure). */
export function useNow(active: boolean): number | null {
  const [now, setNow] = useState<number | null>(null);
  useEffect(() => {
    const tick = () => setNow(Date.now());
    const first = setTimeout(tick, 0);
    const timer = active ? setInterval(tick, 1000) : undefined;
    return () => {
      clearTimeout(first);
      if (timer) clearInterval(timer);
    };
  }, [active]);
  return now;
}

export function formatDuration(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${String(s % 60).padStart(2, "0")}s`;
  const h = Math.floor(m / 60);
  return h < 48 ? `${h}h ${String(m % 60).padStart(2, "0")}m` : `${Math.floor(h / 24)} days`;
}

/** Animates a number from its previous value to ``target``. */
export function useCountUp(target: number, ms = 900): number {
  const [value, setValue] = useState(0);
  const from = useRef(0);
  useEffect(() => {
    const start = performance.now();
    const begin = from.current;
    let frame = 0;
    const step = (t: number) => {
      const k = Math.min(1, (t - start) / ms);
      const eased = 1 - Math.pow(1 - k, 3);
      const v = Math.round(begin + (target - begin) * eased);
      setValue(v);
      from.current = v;
      if (k < 1) frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frame);
  }, [target, ms]);
  return value;
}

// ---- small pieces ------------------------------------------------------------------------------

/** The bar above every investigation screen: back to a place, and a new analysis. */
export function TopBar({ back }: { back: { href: string; label: string } }) {
  return (
    <nav className="mb-4 flex items-center justify-between gap-3">
      <Link href={back.href} className="font-mono text-xs uppercase tracking-widest text-muted hover:text-foreground">
        ← {back.label}
      </Link>
      <Link
        href="/"
        className="inline-flex items-center gap-1.5 rounded-xl border border-accent/40 bg-accent/10 px-3.5 py-2 text-sm font-medium text-foreground transition hover:-translate-y-0.5 hover:border-accent hover:bg-accent/20"
      >
        <span className="text-base leading-none text-accent" aria-hidden>
          +
        </span>
        New analysis
      </Link>
    </nav>
  );
}

export type Tone = "ok" | "bad" | "warn" | "neutral" | "accent";

const PILL: Record<Tone, string> = {
  ok: "bg-ok/15 text-ok border-ok/30",
  bad: "bg-bad/15 text-bad border-bad/30",
  warn: "bg-warn/15 text-warn border-warn/30",
  neutral: "bg-panel-2 text-muted border-line",
  accent: "bg-accent/15 text-accent border-accent/30",
};

export function Pill({ tone, children, live }: { tone: Tone; children: ReactNode; live?: boolean }) {
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium ${PILL[tone]}`}>
      {live && <span className="of-pulse-dot h-1.5 w-1.5 rounded-full bg-current" aria-hidden />}
      {children}
    </span>
  );
}

export function Skeleton({ className = "" }: { className?: string }) {
  return <div className={`of-skeleton rounded-lg ${className}`} aria-hidden />;
}

export function Card({ children, className = "" }: { children: ReactNode; className?: string }) {
  return <section className={`rounded-2xl border border-line bg-panel p-5 ${className}`}>{children}</section>;
}

export function SectionTitle({ children, hint }: { children: ReactNode; hint?: ReactNode }) {
  return (
    <div className="mb-3 flex flex-wrap items-baseline gap-x-3 gap-y-1">
      <h2 className="text-sm font-semibold tracking-tight">{children}</h2>
      {hint && <p className="text-xs text-muted">{hint}</p>}
    </div>
  );
}

// ---- header with progress and the step pipeline -------------------------------------------------

export interface Step {
  key: string;
  label: string;
  status: AgentStatus;
  detail?: string;
  role?: string;
}

const CHIP: Record<AgentStatus, string> = {
  done: "border-ok/25 bg-ok/10 text-foreground",
  working: "of-breathe border-accent/60 bg-accent/15 text-foreground",
  waiting: "border-line bg-panel-2/60 text-muted",
  skipped: "border-line bg-panel-2/40 text-muted opacity-60",
  failed: "border-bad/40 bg-bad/10 text-foreground",
};

function ChipMark({ status }: { status: AgentStatus }) {
  if (status === "done") return <CheckIcon key="done" className="of-pop text-ok" width={14} height={14} />;
  if (status === "failed") return <XIcon className="of-pop text-bad" width={14} height={14} />;
  if (status === "working") return <span className="of-pulse-dot mx-[3px] h-2 w-2 rounded-full bg-accent" aria-hidden />;
  if (status === "skipped") return <span className="mx-[3px] text-xs leading-none text-muted">–</span>;
  return <span className="mx-[3px] h-2 w-2 rounded-full border border-muted/70" aria-hidden />;
}

export function StepChips({ steps, onPick }: { steps: Step[]; onPick?: (key: string) => void }) {
  return (
    <ol
      className="grid gap-1.5 [grid-template-columns:var(--cols-sm)] sm:[grid-template-columns:var(--cols)]"
      style={
        {
          "--cols": `repeat(${steps.length}, minmax(0, 1fr))`,
          "--cols-sm": `repeat(${Math.min(steps.length, 4)}, minmax(0, 1fr))`,
        } as CSSProperties
      }
      aria-label="Agent pipeline"
    >
      {steps.map((s, i) => (
        <li key={s.key} className="min-w-0">
          <button
            type="button"
            onClick={() => onPick?.(s.key)}
            title={[s.role, s.detail].filter(Boolean).join(" · ") || s.label}
            className={`group flex h-full w-full min-w-0 flex-col items-start gap-1.5 rounded-lg border px-2.5 py-2 text-left transition hover:-translate-y-0.5 hover:border-accent/60 ${CHIP[s.status]}`}
          >
            <span className="flex w-full items-center justify-between">
              <ChipMark status={s.status} />
              <span className="font-mono text-[10px] text-muted">{i + 1}</span>
            </span>
            <span className="w-full truncate text-xs font-medium sm:text-[13px]">{s.label}</span>
          </button>
        </li>
      ))}
    </ol>
  );
}

export function InvestigationHeader({
  kicker,
  title,
  subtitle,
  status,
  steps,
  progressNote,
  running,
  onStep,
  meta,
  actions,
  stopped = false,
}: {
  kicker: string;
  title: string;
  subtitle: ReactNode;
  status: { label: string; tone: Tone };
  steps: Step[];
  progressNote: string;
  running: boolean;
  onStep?: (key: string) => void;
  meta?: ReactNode;
  actions?: ReactNode;
  /** The run stopped early: steps it never reached don't count as done, and the bar turns red. */
  stopped?: boolean;
}) {
  const finished = steps.filter((s) => s.status === "done" || (!stopped && s.status === "skipped")).length;
  const working = steps.some((s) => s.status === "working");
  // A working step counts as half done, so the bar moves while an agent is busy.
  const pct = Math.round(((finished + (working ? 0.5 : 0)) / Math.max(steps.length, 1)) * 100);
  return (
    <header className="of-fade-up rounded-2xl border border-line bg-panel/90 p-5 shadow-[0_1px_0_0_rgba(255,255,255,0.03)_inset] backdrop-blur">
      <div className="flex flex-wrap items-start gap-3">
        <div className="min-w-0 flex-1">
          <p className="font-mono text-[11px] font-semibold uppercase tracking-[0.18em] text-accent">{kicker}</p>
          <h1 className="mt-1 text-xl font-semibold leading-tight tracking-tight [overflow-wrap:anywhere] sm:truncate sm:text-2xl">{title}</h1>
          <p className="mt-0.5 truncate text-sm text-muted">{subtitle}</p>
        </div>
        <div className="flex flex-col items-end gap-2">
          <Pill tone={status.tone} live={running}>
            {status.label}
          </Pill>
          {meta && <div className="flex flex-wrap justify-end gap-x-3 gap-y-1 text-xs text-muted">{meta}</div>}
        </div>
      </div>

      <div className="mt-4 border-t border-line pt-4">
        <div className="flex items-end justify-between gap-3">
          <div className="min-w-0">
            <p className="text-sm font-semibold">Investigation progress</p>
            <p className="truncate text-xs text-muted">{progressNote}</p>
          </div>
          <p className="font-mono text-lg font-semibold tabular-nums">
            {finished}/{steps.length}
          </p>
        </div>
        <div
          className="mt-2 h-2 overflow-hidden rounded-full bg-panel-2"
          role="progressbar"
          aria-valuenow={pct}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-label="Investigation progress"
        >
          <div
            className={`h-full rounded-full ${stopped ? "bg-bad" : "bg-accent"} ${running ? "of-progress-live" : ""}`}
            style={{ width: `${pct}%`, transition: "width 700ms cubic-bezier(0.2, 0.7, 0.2, 1)" }}
          />
        </div>
        <div className="mt-3">
          <StepChips steps={steps} onPick={onStep} />
        </div>
      </div>
      {actions && <div className="mt-4 flex flex-wrap gap-2">{actions}</div>}
    </header>
  );
}

// ---- the story so far ---------------------------------------------------------------------------

export interface Milestone {
  key: string;
  title: string;
  detail: string;
  state: "done" | "active" | "pending" | "failed";
  icon: ReactNode;
  area?: string;
}

export function Storyline({ items, onPick }: { items: Milestone[]; onPick?: (area: string) => void }) {
  return (
    <Card className="p-2">
      <ol>
        {items.map((m, i) => {
          const reached = m.state !== "pending";
          const tone =
            m.state === "done"
              ? "border-ok/30 bg-ok/10 text-ok"
              : m.state === "active"
                ? "of-breathe border-accent/50 bg-accent/15 text-accent"
                : m.state === "failed"
                  ? "border-bad/40 bg-bad/10 text-bad"
                  : "border-line bg-panel-2 text-muted";
          return (
            <li key={m.key} className={i ? "border-t border-line/70" : ""}>
              <button
                type="button"
                disabled={!reached || !m.area}
                onClick={() => m.area && onPick?.(m.area)}
                className="group flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left transition enabled:hover:bg-panel-2/70"
              >
                <span key={m.state} className={`of-pop grid h-9 w-9 shrink-0 place-items-center rounded-lg border ${tone}`}>
                  {m.icon}
                </span>
                <span className="min-w-0 flex-1">
                  <span className={`block text-sm font-medium ${reached ? "" : "text-muted"}`}>{m.title}</span>
                  <span key={m.detail} className={`block truncate text-xs text-muted ${reached ? "of-fade-up" : ""}`}>
                    {m.detail}
                  </span>
                </span>
                {m.state === "active" && <span className="of-blink text-[11px] font-medium text-accent">working</span>}
                {reached && m.area && (
                  <ChevronIcon className="shrink-0 text-muted transition group-hover:translate-x-0.5 group-hover:text-foreground" />
                )}
              </button>
            </li>
          );
        })}
      </ol>
    </Card>
  );
}

// ---- the three areas ----------------------------------------------------------------------------

export interface Area {
  key: string;
  number: string;
  title: string;
  blurb: string;
  badge?: string;
  live?: boolean;
}

export function AreaTabs({ areas, active, onPick }: { areas: Area[]; active: string; onPick: (key: string) => void }) {
  return (
    <div role="tablist" aria-label="Investigation areas" className="grid gap-2 sm:grid-cols-3">
      {areas.map((a) => {
        const on = a.key === active;
        return (
          <button
            key={a.key}
            role="tab"
            type="button"
            aria-selected={on}
            onClick={() => onPick(a.key)}
            className={`relative overflow-hidden rounded-xl border p-3 text-left transition ${
              on ? "border-accent/60 bg-accent/10" : "border-line bg-panel hover:border-accent/40 hover:bg-panel-2"
            }`}
          >
            <span className="flex items-center gap-2">
              <span className="font-mono text-xs text-muted">{a.number}</span>
              <span className="text-sm font-semibold">{a.title}</span>
              {a.live && <span className="of-pulse-dot ml-1 h-1.5 w-1.5 rounded-full bg-accent" aria-label="in progress" />}
              {a.badge && <span className="ml-auto rounded-full bg-panel-2 px-2 py-0.5 text-[11px] text-muted">{a.badge}</span>}
            </span>
            <span className="mt-1 block text-xs leading-snug text-muted">{a.blurb}</span>
            {on && <span className="absolute inset-x-3 bottom-0 h-0.5 rounded-full bg-accent" aria-hidden />}
          </button>
        );
      })}
    </div>
  );
}

// ---- live activity ------------------------------------------------------------------------------

export const AGENT_NAME: Record<string, string> = {
  api: "You",
  orchestrator: "Orchestrator",
  scout: "Scout",
  visitor: "Visitors",
  auditor: "Auditor",
  validator: "Validator",
  strategist: "Strategist",
  builder: "Builder",
  qa_guard: "QA Guard",
  launcher: "Launcher",
  analyst: "Analyst",
  librarian: "Librarian",
};

export const ICON_BY_TYPE: Record<string, (p: { className?: string }) => ReactNode> = {
  "project.created": SparkIcon,
  "site.crawled": GlobeIcon,
  "session.recorded": UsersIcon,
  "finding.proposed": SearchIcon,
  "finding.verified": ShieldIcon,
  "finding.rejected": ShieldIcon,
  "hypothesis.proposed": BrainIcon,
  "variant.built": WandIcon,
  "qa.passed": CheckCircleIcon,
  "qa.failed": AlertIcon,
  "comparison.recorded": FlaskIcon,
  "change.shipped": SparkIcon,
  "learning.saved": BookIcon,
  "task.failed": AlertIcon,
};

/** Several events of one kind in a row read as one: "Validator verified 5 findings". */
const GROUP_TITLE: Record<string, (n: number) => string> = {
  "finding.proposed": (n) => `Auditor proposed ${n} findings`,
  "finding.verified": (n) => `Validator verified ${n} findings`,
  "finding.rejected": (n) => `Validator rejected ${n} findings`,
  "hypothesis.proposed": (n) => `Strategist proposed ${n} test ideas`,
  "session.recorded": (n) => `${n} visitors finished exploring`,
};

export interface ActivityItem {
  id: string;
  type: string;
  agent: string;
  time: string;
  title: string;
  detail: string;
  category: "agents" | "browser" | "qa";
  tone: "ok" | "bad" | "warn" | "neutral";
  children: FeedLine[];
}

export function toItems(lines: FeedLine[]): ActivityItem[] {
  const out: ActivityItem[] = [];
  lines.forEach((l, i) => {
    const prev = out[out.length - 1];
    if (prev && GROUP_TITLE[l.type] && prev.type === l.type) {
      prev.children.push(l);
      const n = prev.children.length;
      prev.title = GROUP_TITLE[l.type](n);
      prev.time = l.time;
      if (l.type === "session.recorded") {
        const ok = prev.children.filter((c) => c.tone === "ok").length;
        prev.detail = `${ok} reached their goal, ${n - ok} ran into friction`;
        prev.tone = ok === n ? "ok" : ok === 0 ? "bad" : "neutral";
      } else {
        prev.detail = `Latest: ${l.detail ?? l.text}`;
      }
      return;
    }
    out.push({
      id: `${l.time}-${i}`,
      type: l.type,
      agent: l.agent,
      time: l.time,
      title: l.title ?? `${AGENT_NAME[l.agent] ?? l.agent}`,
      detail: l.detail ?? l.text,
      category: l.category ?? "agents",
      tone: l.tone ?? "neutral",
      children: [l],
    });
  });
  return out;
}

const TONE_ICON: Record<ActivityItem["tone"], string> = {
  ok: "text-ok bg-ok/10 border-ok/25",
  bad: "text-bad bg-bad/10 border-bad/25",
  warn: "text-warn bg-warn/10 border-warn/25",
  neutral: "text-accent bg-accent/10 border-accent/25",
};

function ActivityRow({ item }: { item: ActivityItem }) {
  const [open, setOpen] = useState(false);
  const Icon = ICON_BY_TYPE[item.type] ?? ActivityIcon;
  const many = item.children.length > 1;
  return (
    <li className="of-slide-in border-t border-line/70 py-3 first:border-t-0">
      <div className="flex gap-3">
        <span className={`mt-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-lg border ${TONE_ICON[item.tone]}`}>
          <Icon className="h-[15px] w-[15px]" />
        </span>
        <div className="min-w-0 flex-1">
          <p className="text-sm font-medium leading-snug">{item.title}</p>
          <p className="mt-0.5 text-[11px] text-muted">
            {AGENT_NAME[item.agent] ?? item.agent} · {new Date(item.time).toLocaleTimeString()}
          </p>
          <p className="mt-1 text-xs leading-relaxed text-foreground/80">{item.detail}</p>
          {many && (
            <button type="button" onClick={() => setOpen(!open)} className="mt-1 text-[11px] text-accent hover:underline">
              {open ? "Hide" : `Show all ${item.children.length}`}
            </button>
          )}
          {many && open && (
            <ul className="mt-1.5 space-y-1 border-l border-line pl-2.5">
              {item.children.map((c, i) => (
                <li key={i} className="of-fade-up text-xs text-muted">
                  {c.detail ?? c.text}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </li>
  );
}

const FILTERS = [
  { key: "all", label: "All" },
  { key: "agents", label: "Agents" },
  { key: "browser", label: "Browser" },
  { key: "qa", label: "QA" },
] as const;

export function LiveActivity({ lines, running, className = "" }: { lines: FeedLine[]; running: boolean; className?: string }) {
  const [filter, setFilter] = useState<(typeof FILTERS)[number]["key"]>("all");
  const [pinned, setPinned] = useState(true); // follow new events until the reader scrolls up
  const box = useRef<HTMLDivElement>(null);
  const all = useMemo(() => toItems(lines), [lines]);
  const items = filter === "all" ? all : all.filter((i) => i.category === filter);
  const counts = useMemo(() => {
    const c: Record<string, number> = { all: all.length, agents: 0, browser: 0, qa: 0 };
    all.forEach((i) => (c[i.category] += 1));
    return c;
  }, [all]);

  useEffect(() => {
    const el = box.current;
    if (el && pinned) el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
  }, [items.length, pinned]);

  return (
    <section className={`flex min-h-0 flex-col rounded-2xl border border-line bg-panel ${className}`} aria-label="Live activity">
      <div className="flex items-center justify-between px-4 pt-4">
        <h2 className="text-sm font-semibold">Live activity</h2>
        {running ? <Pill tone="ok" live>Live</Pill> : <Pill tone="neutral">Finished</Pill>}
      </div>
      <div className="mx-4 mt-3 grid grid-cols-4 gap-1 rounded-lg bg-panel-2 p-1" role="tablist" aria-label="Filter activity">
        {FILTERS.map((f) => (
          <button
            key={f.key}
            type="button"
            role="tab"
            aria-selected={filter === f.key}
            onClick={() => setFilter(f.key)}
            className={`rounded-md px-2 py-1 text-xs transition ${
              filter === f.key ? "bg-panel text-foreground shadow" : "text-muted hover:text-foreground"
            }`}
          >
            {f.label}
            <span className="ml-1 font-mono text-[10px] text-muted">{counts[f.key]}</span>
          </button>
        ))}
      </div>
      <div className="relative min-h-0 flex-1">
        <div
          ref={box}
          onScroll={(e) => {
            const el = e.currentTarget;
            setPinned(el.scrollHeight - el.scrollTop - el.clientHeight < 40);
          }}
          className="h-full overflow-y-auto px-4 pb-3"
          aria-live="polite"
        >
          {items.length ? (
            <ol>
              {items.map((i) => (
                <ActivityRow key={i.id + i.children.length} item={i} />
              ))}
            </ol>
          ) : (
            <div className="space-y-3 py-4">
              <Skeleton className="h-10" />
              <Skeleton className="h-10 opacity-70" />
              <p className="text-center text-xs text-muted">{lines.length ? "Nothing in this filter yet" : "Waiting for the first message…"}</p>
            </div>
          )}
        </div>
        {!pinned && (
          <button
            type="button"
            onClick={() => setPinned(true)}
            className="of-fade-up absolute bottom-3 left-1/2 grid h-8 w-8 -translate-x-1/2 place-items-center rounded-full border border-line bg-panel-2 text-foreground shadow-lg hover:border-accent"
            aria-label="Jump to the latest activity"
          >
            <ArrowDownIcon />
          </button>
        )}
      </div>
    </section>
  );
}

/** Desktop: a sticky side panel. Mobile: a button that opens the same panel as a bottom drawer. */
export function ActivityDock({ lines, running }: { lines: FeedLine[]; running: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <aside className="hidden min-w-0 lg:block">
        <div className="sticky top-4 h-[calc(100vh-2rem)]">
          <LiveActivity lines={lines} running={running} className="h-full" />
        </div>
      </aside>
      <div className="lg:hidden">
        <button
          type="button"
          onClick={() => setOpen(true)}
          className="fixed bottom-4 right-4 z-20 flex items-center gap-2 rounded-full border border-line bg-panel px-4 py-2.5 text-sm font-medium shadow-xl"
        >
          {running && <span className="of-pulse-dot h-2 w-2 rounded-full bg-ok" aria-hidden />}
          Live activity
          <span className="font-mono text-xs text-muted">{lines.length}</span>
        </button>
        {open && (
          <div className="fixed inset-0 z-30 flex flex-col justify-end bg-black/50" onClick={() => setOpen(false)}>
            <div className="of-fade-up h-[75vh] p-2" onClick={(e) => e.stopPropagation()}>
              <div className="relative h-full">
                <LiveActivity lines={lines} running={running} className="h-full" />
                <button
                  type="button"
                  onClick={() => setOpen(false)}
                  className="absolute -top-10 right-1 grid h-8 w-8 place-items-center rounded-full border border-line bg-panel text-muted hover:text-foreground"
                  aria-label="Close live activity"
                >
                  <XIcon />
                </button>
              </div>
            </div>
          </div>
        )}
      </div>
    </>
  );
}
