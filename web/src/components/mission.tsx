"use client";

/** Mission control: watch the agents work. The plain-words step bar, the team, the live view of what
 * an agent or simulated shopper sees right now, and the team chat. */

import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { CompareSlider } from "@/components/analysis";
import { ArrowDownIcon } from "@/components/icons";
import { AGENT_NAME, Pill, Skeleton, toItems, type ActivityItem } from "@/components/investigation";
import type { Agent, Analysis, FeedLine, LiveVisit } from "@/lib/api";
import { plain, screenshotUrl, variantShotUrl, visitStepUrl } from "@/lib/api";

// ---- the step bar ---------------------------------------------------------------------------------

export type StepState = "done" | "active" | "pending" | "failed" | "skipped";
export interface PlainStep {
  label: string;
  state: StepState;
}

const SEGMENT: Record<StepState, string> = {
  done: "bg-ok",
  active: "bg-accent of-progress-live",
  pending: "bg-line",
  failed: "bg-bad",
  skipped: "bg-line",
};

export function StepBar({ now, steps, aside }: { now: ReactNode; steps: PlainStep[]; aside?: ReactNode }) {
  const current = steps.findIndex((s) => s.state === "active" || s.state === "failed");
  const position = current >= 0 ? current + 1 : steps.filter((s) => s.state === "done").length;
  return (
    <section className="of-fade-up rounded-2xl border border-line bg-panel px-5 py-4">
      <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
        <p className="min-w-0 text-muted">{now}</p>
        <span className="text-xs text-muted">
          {aside ?? `Step ${Math.max(position, 1)} of ${steps.length}`}
        </span>
      </div>
      <ol className="mt-3 grid gap-1.5" style={{ gridTemplateColumns: `repeat(${steps.length}, minmax(0, 1fr))` }}>
        {steps.map((s) => (
          <li key={s.label} className="min-w-0">
            <div className={`h-1.5 rounded-full transition-colors duration-500 ${SEGMENT[s.state]}`} />
            <p
              className={`mt-1.5 truncate text-[11px] sm:text-xs ${
                s.state === "active" ? "font-semibold text-foreground" : s.state === "done" ? "text-foreground/80" : "text-muted"
              }`}
            >
              {s.label}
            </p>
          </li>
        ))}
      </ol>
    </section>
  );
}

// ---- the team -------------------------------------------------------------------------------------

export const AGENT_COLOR: Record<string, string> = {
  api: "#e9ebf4",
  orchestrator: "#a3a9bd",
  scout: "#6fc3df",
  visitor: "#a9aafb",
  auditor: "#f0a25c",
  validator: "#5fd39b",
  strategist: "#d59cf5",
  builder: "#f2c66d",
  qa_guard: "#7fd1c7",
  launcher: "#f2c66d",
  analyst: "#6fc3df",
  librarian: "#c3c7d6",
};
const INITIALS: Record<string, string> = {
  scout: "SC",
  visitor: "VI",
  auditor: "AU",
  validator: "VA",
  strategist: "ST",
  builder: "BU",
  qa_guard: "QA",
};
const PLAIN_ROLE: Record<string, string> = {
  scout: "Opens the page safely and measures it",
  visitor: "AI shoppers try to use the site",
  auditor: "Spots what may cost sales",
  validator: "Checks every claim against the page",
  strategist: "Picks the fix most worth trying",
  builder: "Writes the fix as safe page edits",
  qa_guard: "Checks the fix on desktop and phone",
};

function statusLine(a: Agent): [string, string] {
  switch (a.status) {
    case "done":
      return [a.detail || "Done", "text-ok"];
    case "working":
      return [a.detail && a.detail !== "Working" ? a.detail : "Working…", "text-accent"];
    case "failed":
      return ["Stopped", "text-bad"];
    case "skipped":
      return [a.detail || "Skipped", "text-muted"];
    default:
      return ["Waiting", "text-muted"];
  }
}

export function TeamRoster({ agents }: { agents: Agent[] }) {
  return (
    <section className="rounded-2xl border border-line bg-panel p-3" aria-label="The team">
      <p className="px-2 pb-2 pt-1 text-[11px] font-semibold uppercase tracking-[0.14em] text-muted">The team</p>
      <ul className="space-y-1">
        {agents.map((a) => {
          const [line, tone] = statusLine(a);
          const on = a.status === "working";
          const color = AGENT_COLOR[a.key] ?? "#a3a9bd";
          return (
            <li
              key={a.key}
              title={PLAIN_ROLE[a.key] ?? a.role}
              className={`flex items-center gap-2.5 rounded-xl px-2 py-2 transition ${on ? "of-breathe border border-accent/50 bg-accent/10" : "border border-transparent"}`}
            >
              <span
                className={`grid h-8 w-8 shrink-0 place-items-center rounded-lg text-[11px] font-bold ${on ? "of-pulse-dot" : ""}`}
                style={{
                  color: a.status === "waiting" || a.status === "skipped" ? "#8d93a8" : color,
                  background: a.status === "waiting" || a.status === "skipped" ? "var(--panel-2)" : `color-mix(in oklab, ${color} 16%, transparent)`,
                }}
              >
                {INITIALS[a.key] ?? a.name.slice(0, 2).toUpperCase()}
              </span>
              <span className="min-w-0">
                <span className={`block text-sm ${a.status === "waiting" ? "text-foreground/70" : ""}`}>{a.name}</span>
                <span key={line} className={`of-fade-up block truncate text-xs ${tone}`}>
                  {line}
                </span>
              </span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

// ---- the live view --------------------------------------------------------------------------------

export function BrowserFrame({ label, children, badge }: { label: string; children: ReactNode; badge?: ReactNode }) {
  return (
    <figure className="m-0 overflow-hidden rounded-2xl border border-line bg-panel">
      <div className="flex items-center gap-2 border-b border-line px-4 py-2.5">
        <span className="h-2.5 w-2.5 rounded-full bg-line" />
        <span className="h-2.5 w-2.5 rounded-full bg-line" />
        <span className="h-2.5 w-2.5 rounded-full bg-line" />
        <span className="ml-2 min-w-0 truncate rounded-md bg-panel-2 px-3 py-1 text-xs text-muted">{label}</span>
        <span className="ml-auto">{badge}</span>
      </div>
      <div className="relative">{children}</div>
    </figure>
  );
}

function Caption({ kicker, tone, children }: { kicker: string; tone: "bad" | "accent" | "ok"; children: ReactNode }) {
  const color = tone === "bad" ? "text-bad" : tone === "ok" ? "text-ok" : "text-accent";
  return (
    <div className="of-fade-up absolute bottom-4 left-4 right-4 max-w-xl rounded-xl border border-line bg-background/90 px-4 py-3 text-sm leading-relaxed shadow-2xl backdrop-blur sm:right-auto">
      <span className={`mb-0.5 block text-[11px] font-semibold uppercase tracking-[0.1em] ${color}`}>{kicker}</span>
      {children}
    </div>
  );
}

/** An overlay list on top of the page: findings or ideas appearing as the agents produce them. */
function Overlay({ title, items }: { title: string; items: { key: string; text: string; tone: "ok" | "bad" | "accent" }[] }) {
  if (!items.length) return null;
  return (
    <div className="absolute right-4 top-4 w-[min(360px,calc(100%-2rem))] space-y-2">
      <p className="rounded-lg bg-background/85 px-3 py-1.5 text-xs font-semibold backdrop-blur">{title}</p>
      {items.map((i, n) => (
        <p
          key={i.key}
          className="of-slide-in rounded-xl border border-line bg-background/90 px-3 py-2 text-xs leading-snug shadow-xl backdrop-blur"
          style={{ animationDelay: `${n * 80}ms` }}
        >
          <span className={`mr-1.5 inline-block h-1.5 w-1.5 rounded-full align-middle ${i.tone === "ok" ? "bg-ok" : i.tone === "bad" ? "bg-bad" : "bg-accent"}`} />
          {i.text}
        </p>
      ))}
    </div>
  );
}

function PageShot({ id, viewport = "desktop" }: { id: string; viewport?: string }) {
  return (
    // eslint-disable-next-line @next/next/no-img-element -- API screenshots
    <img src={screenshotUrl(id, viewport)} alt="The page as the Scout captured it" className="block max-h-[560px] w-full bg-white object-cover object-top" />
  );
}

/** Tabs for the visitors browsing right now, and what the chosen one sees. */
function VisitorsStage({ id, visits, finished }: { id: string; visits: LiveVisit[]; finished: Analysis["visitors"] }) {
  const [picked, setPicked] = useState<string | null>(null);
  const chosen = visits.find((v) => v.session_id === picked) ?? visits.find((v) => !v.done) ?? visits[visits.length - 1];
  if (!chosen) return null;
  const done = finished?.find((f) => f.id === chosen.session_id);
  const armLabel = (v: LiveVisit) => (v.arm === "variant" ? " · with the change" : v.arm === "control" ? " · original" : "");
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2" role="tablist" aria-label="Simulated shoppers">
        {visits.map((v) => {
          const on = v.session_id === chosen.session_id;
          return (
            <button
              key={v.session_id}
              type="button"
              role="tab"
              aria-selected={on}
              onClick={() => setPicked(v.session_id)}
              className={`flex items-center gap-2 rounded-xl border px-3 py-2 text-xs transition ${
                on ? "border-accent bg-accent text-background" : "border-line bg-panel text-muted hover:text-foreground"
              }`}
            >
              {!v.done && <span className={`h-1.5 w-1.5 rounded-full ${on ? "bg-background" : "of-pulse-dot bg-accent"}`} />}
              {v.done && <span className={`h-1.5 w-1.5 rounded-full ${v.outcome === "succeeded" ? "bg-ok" : "bg-bad"}`} />}
              {v.persona}
              {armLabel(v)}
            </button>
          );
        })}
      </div>
      <BrowserFrame
        label={`What the ${chosen.persona.toLowerCase()} sees right now · ${chosen.device === "mobile" ? "phone" : "laptop"}`}
        badge={
          chosen.done ? (
            <Pill tone={chosen.outcome === "succeeded" ? "ok" : "bad"}>{chosen.outcome === "succeeded" ? "Reached the goal" : "Did not get there"}</Pill>
          ) : (
            <Pill tone="accent" live>
              Step {chosen.step}
            </Pill>
          )
        }
      >
        {chosen.step > 0 ? (
          // eslint-disable-next-line @next/next/no-img-element -- live screenshots from the API
          <img
            key={`${chosen.session_id}-${chosen.step}`}
            src={`${visitStepUrl(id, chosen.session_id, chosen.step)}&v=${chosen.step}`}
            alt={`What ${chosen.persona} sees at step ${chosen.step}`}
            className={`of-fade-up block w-full bg-white object-cover object-top ${chosen.device === "mobile" ? "mx-auto max-h-[560px] max-w-[320px]" : "max-h-[560px]"}`}
          />
        ) : (
          <Skeleton className="h-[420px] rounded-none" />
        )}
        {chosen.struggle ? (
          <Caption kicker={`Struggle · step ${chosen.step}`} tone="bad">
            {chosen.thought ? `"${chosen.thought}" ` : ""}
            <span className="text-bad">{chosen.struggle}</span>
          </Caption>
        ) : chosen.status === "thinking" ? (
          <Caption kicker={`Step ${chosen.step}`} tone="accent">
            Looking at the page…
          </Caption>
        ) : chosen.thought ? (
          <Caption kicker={chosen.done ? "Last step" : `Step ${chosen.step}`} tone={chosen.done && chosen.outcome === "succeeded" ? "ok" : "accent"}>
            &ldquo;{chosen.thought}&rdquo;
          </Caption>
        ) : null}
      </BrowserFrame>
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
        <span className="w-24">Task</span>
        <span className="text-foreground/90">{chosen.task}</span>
      </div>
      <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted">
        <span className="w-24">Path so far</span>
        {(done ? done.steps : Array.from({ length: chosen.step }, (_, i) => ({ n: i + 1, struggle: i + 1 === chosen.step ? chosen.struggle ?? "" : "" }))).map((s) => (
          <span key={s.n} className={`h-2.5 w-2.5 rounded-full ${s.struggle ? "bg-bad" : "bg-accent/70"}`} title={`Step ${s.n}`} />
        ))}
        <span className="ml-1">
          {chosen.step} step{chosen.step === 1 ? "" : "s"} · {chosen.struggles ?? 0} struggle{chosen.struggles === 1 ? "" : "s"}
        </span>
      </div>
    </div>
  );
}

/** What to show in the middle of mission control, depending on what the team is doing. */
export function LiveStage({ data, comparison = false }: { data: Analysis; comparison?: boolean }) {
  const visits = (data.live ?? []).filter((v) => (comparison ? v.arm : !v.arm));
  const s = data.state;
  const url = data.url ?? "";
  if (visits.length && (comparison || s === "VISITING")) {
    return <VisitorsStage id={data.id} visits={visits} finished={comparison ? [...(data.test?.journeys.control ?? []), ...(data.test?.journeys.variant ?? [])] : data.visitors} />;
  }
  if (!data.screenshots.length && (s === "FAILED" || s === "CANCELLED")) {
    return (
      <BrowserFrame label={url} badge={<Pill tone="bad">Stopped</Pill>}>
        <div className="grid h-[420px] place-items-center px-6 text-center">
          <div>
            <p className="text-base font-semibold">The page could not be opened</p>
            <p className="mt-1 max-w-md text-sm text-muted">Nothing else ran. The team chat shows each attempt and why it failed.</p>
          </div>
        </div>
      </BrowserFrame>
    );
  }
  if (!data.screenshots.length) {
    return (
      <BrowserFrame label={url} badge={<Pill tone="accent" live>Scout</Pill>}>
        <Skeleton className="h-[460px] rounded-none" />
        <Caption kicker="Scout" tone="accent">
          Opening the page in a safe, isolated browser and measuring it on desktop and phone…
        </Caption>
      </BrowserFrame>
    );
  }
  if (["AUDITING", "VALIDATING_FINDINGS"].includes(s)) {
    const items = data.findings.slice(-5).map((f) => ({
      key: f.id,
      text: plain(f.observation),
      tone: (f.status === "verified" ? "ok" : f.status === "proposed" ? "accent" : "bad") as "ok" | "bad" | "accent",
    }));
    return (
      <BrowserFrame label={`${url} · what the Auditor and Validator are looking at`} badge={<Pill tone="accent" live>{s === "AUDITING" ? "Auditor" : "Validator"}</Pill>}>
        <PageShot id={data.id} />
        <Overlay title={s === "AUDITING" ? "Possible problems" : "Checking each claim against the page"} items={items} />
        {!items.length && (
          <Caption kicker="Auditor" tone="accent">
            Reading the page and the shoppers&apos; journeys for what may cost sales…
          </Caption>
        )}
      </BrowserFrame>
    );
  }
  if (s === "STRATEGY") {
    const items = (data.hypotheses ?? []).map((h) => ({ key: h.id, text: h.statement, tone: "accent" as const }));
    return (
      <BrowserFrame label={`${url} · choosing what to fix first`} badge={<Pill tone="accent" live>Strategist</Pill>}>
        <PageShot id={data.id} />
        <Overlay title="Fix ideas, ranked" items={items} />
      </BrowserFrame>
    );
  }
  const variants = data.variants ?? [];
  const last = variants[variants.length - 1];
  if (["BUILDING", "REVISION", "QA"].includes(s)) {
    const ready = last && last.screenshots.includes("desktop_before") && last.screenshots.includes("desktop_after");
    return (
      <BrowserFrame
        label={`${url} · ${s === "QA" ? "QA Guard checks the fix on desktop and phone" : "the Builder writes the fix"}`}
        badge={<Pill tone="warn" live>{s === "QA" ? "QA Guard" : "Builder"}</Pill>}
      >
        {ready && s !== "BUILDING" ? (
          <div className="p-3">
            <CompareSlider before={variantShotUrl(data.id, last.id, "desktop_before")} after={variantShotUrl(data.id, last.id, "desktop_after")} label="Desktop" />
          </div>
        ) : (
          <>
            <PageShot id={data.id} />
            <Caption kicker={s === "QA" ? "QA Guard" : s === "REVISION" ? "Builder · revising" : "Builder"} tone="accent">
              {s === "QA"
                ? "Previewing the fix on desktop and phone: does it apply, fit, stay readable, and break nothing?"
                : s === "REVISION"
                  ? `QA sent it back: ${last?.qa_reasons[0] ?? "see the chat"}. Fixing that now.`
                  : last?.summary
                    ? `Writing: ${last.summary}`
                    : "Writing the chosen fix as safe page edits…"}
            </Caption>
          </>
        )}
      </BrowserFrame>
    );
  }
  return (
    <BrowserFrame label={url}>
      <PageShot id={data.id} />
    </BrowserFrame>
  );
}

// ---- the team chat --------------------------------------------------------------------------------

const BUBBLE: Record<ActivityItem["tone"], string> = {
  ok: "bg-ok/10 border-ok/20",
  bad: "bg-bad/10 border-bad/25",
  warn: "bg-warn/10 border-warn/25",
  neutral: "bg-panel-2 border-line",
};

function ChatBubble({ item }: { item: ActivityItem }) {
  const [open, setOpen] = useState(false);
  const [expanded, setExpanded] = useState(false); // the detail shows one line until clicked
  const many = item.children.length > 1;
  return (
    <li className="of-slide-in">
      <p className="mb-1 text-[11px]">
        <span className="font-semibold" style={{ color: AGENT_COLOR[item.agent] ?? "#a3a9bd" }}>
          {AGENT_NAME[item.agent] ?? item.agent}
        </span>
        <span className="text-muted"> · {new Date(item.time).toLocaleTimeString([], { hour: "numeric", minute: "2-digit", second: "2-digit" })}</span>
      </p>
      <div className={`rounded-xl rounded-tl-sm border px-3 py-2 ${BUBBLE[item.tone]}`}>
        <p className="text-[13px] font-medium leading-snug">{item.title}</p>
        {item.detail && (
          <button
            type="button"
            onClick={() => setExpanded(!expanded)}
            aria-expanded={expanded}
            className={`mt-0.5 block w-full text-left text-xs leading-relaxed text-foreground/70 hover:text-foreground/90 ${expanded ? "" : "line-clamp-1"}`}
          >
            {plain(item.detail)}
          </button>
        )}
        {many && (
          <button type="button" onClick={() => setOpen(!open)} className="mt-1 text-[11px] text-accent hover:underline">
            {open ? "Hide" : `Show all ${item.children.length}`}
          </button>
        )}
        {many && open && (
          <ul className="mt-1.5 space-y-1 border-l border-line pl-2.5">
            {item.children.map((c, i) => (
              <li key={i} className="text-[11px] text-muted">
                {c.detail ?? c.text}
              </li>
            ))}
          </ul>
        )}
      </div>
    </li>
  );
}

export function TeamChat({
  lines,
  typing,
  className = "",
}: {
  lines: FeedLine[];
  /** Who is working right now, shown as "… is working". */
  typing?: string | null;
  className?: string;
}) {
  const items = useMemo(() => toItems(lines), [lines]);
  const [pinned, setPinned] = useState(true);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = box.current;
    if (el && pinned) el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
  }, [items.length, typing, pinned]);
  return (
    <section className={`flex min-h-0 flex-col overflow-hidden rounded-2xl border border-line bg-panel ${className}`} aria-label="Team chat">
      <div className="flex items-center justify-between px-4 pt-4">
        <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-muted">Team chat</p>
        {typing ? <Pill tone="ok" live>Live</Pill> : <span className="text-xs text-muted">{items.length} messages</span>}
      </div>
      <div className="relative min-h-0 flex-1">
        <div
          ref={box}
          onScroll={(e) => {
            const el = e.currentTarget;
            setPinned(el.scrollHeight - el.scrollTop - el.clientHeight < 40);
          }}
          className="absolute inset-0 overflow-y-auto px-4 pb-4 pt-3 [mask-image:linear-gradient(to_bottom,transparent,black_18px)]"
          aria-live="polite"
        >
          {items.length ? (
            <ol className="space-y-3">
              {items.map((i) => (
                <ChatBubble key={i.id + i.children.length} item={i} />
              ))}
            </ol>
          ) : (
            <div className="space-y-3">
              <Skeleton className="h-12" />
              <Skeleton className="h-12 opacity-70" />
            </div>
          )}
          {typing && (
            <p className="of-fade-up mt-3 flex items-center gap-2 rounded-xl border border-dashed border-line px-3 py-2 text-xs text-muted">
              <span className="flex gap-1" aria-hidden>
                <span className="of-blink h-1.5 w-1.5 rounded-full bg-accent" />
                <span className="of-blink h-1.5 w-1.5 rounded-full bg-accent [animation-delay:200ms]" />
                <span className="of-blink h-1.5 w-1.5 rounded-full bg-accent [animation-delay:400ms]" />
              </span>
              {typing}
            </p>
          )}
        </div>
        {!pinned && (
          <button
            type="button"
            onClick={() => setPinned(true)}
            className="absolute bottom-3 left-1/2 grid h-8 w-8 -translate-x-1/2 place-items-center rounded-full border border-line bg-panel-2 shadow-lg hover:border-accent"
            aria-label="Jump to the latest message"
          >
            <ArrowDownIcon />
          </button>
        )}
      </div>
    </section>
  );
}
