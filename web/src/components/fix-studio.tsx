"use client";

/** After the run: pick a fix, adjust it, approve it for a test. Also the full report, folded. */

import { useRouter } from "next/navigation";
import { useState } from "react";

import { CompareSlider, FindingCard, JourneyGrid, QaHistory, Screenshots } from "@/components/analysis";
import { AlertIcon, ChevronIcon, MonitorIcon, PhoneIcon, ShieldIcon } from "@/components/icons";
import { Card, Pill, Skeleton, useCountUp } from "@/components/investigation";
import { TeamChat } from "@/components/mission";
import {
  ApiError,
  DEMO_ANALYZE_URL,
  approveAnalysis,
  isDemoUrl,
  headline,
  plain,
  requestFix,
  startAnalysis,
  variantShotUrl,
  type Analysis,
  type Hypothesis,
  type Variant,
} from "@/lib/api";

const BUSY = ["BUILDING", "REVISION", "QA"];

function fixState(data: Analysis, h: Hypothesis) {
  // Older API versions don't say which fix a variant belongs to: then it is the chosen one's.
  const chosen = data.hypotheses?.find((x) => x.status === "chosen")?.id;
  const all = (data.variants ?? []).filter((v) => (v.hypothesis_id ?? chosen) === h.id);
  const latest = all[all.length - 1];
  const passed = [...all].reverse().find((v) => v.status === "passed");
  const busy = BUSY.includes(data.state) && h.status === "chosen";
  return { all, latest, passed, busy };
}

/** The designs to pick from: the latest round the Builder made, then earlier ones that passed (max 4). */
function designsOf(all: Variant[]): { v: Variant; label: string }[] {
  if (!all.length) return [];
  const top = Math.max(...all.map((v) => v.revision));
  const latest = all.filter((v) => v.revision === top);
  const earlier = all.filter((v) => v.revision !== top && v.status === "passed").reverse();
  const letters = "ABCD";
  const named = latest.map((v, i) => ({
    v,
    label: latest.length > 1 ? `Design ${letters[i]}` : top > 0 ? "Your adjusted version" : "Design A",
  }));
  return [...named, ...earlier.map((v) => ({ v, label: `Earlier version ${v.revision + 1}` }))].slice(0, 4);
}

function defaultDesign(designs: { v: Variant }[]): Variant | undefined {
  return (designs.find((d) => d.v.status === "passed") ?? designs[0])?.v;
}

function DesignPicker({
  data,
  designs,
  selected,
  onPick,
}: {
  data: Analysis;
  designs: { v: Variant; label: string }[];
  selected: string;
  onPick: (id: string) => void;
}) {
  if (designs.length < 2) return null;
  return (
    <div>
      <p className="mb-2 text-xs text-muted">Pick a design. It shows in the preview below, and it is the one you adjust or approve.</p>
      <div className="grid gap-3" style={{ gridTemplateColumns: `repeat(${designs.length}, minmax(0, 1fr))` }}>
        {designs.map(({ v, label }, i) => {
          const on = v.id === selected;
          const tone = v.status === "passed" ? "ok" : v.status === "failed" ? "bad" : "accent";
          return (
            <button
              key={v.id}
              type="button"
              onClick={() => onPick(v.id)}
              aria-pressed={on}
              className={`of-fade-up group flex min-w-0 flex-col overflow-hidden rounded-2xl border text-left transition hover:-translate-y-0.5 ${
                on ? "border-accent ring-2 ring-accent/40" : "border-line hover:border-accent/50"
              } ${v.status === "failed" ? "opacity-75" : ""}`}
              style={{ animationDelay: `${i * 80}ms` }}
            >
              <span className="relative block h-32 overflow-hidden bg-white">
                {v.screenshots.includes("desktop_after") ? (
                  // eslint-disable-next-line @next/next/no-img-element -- API screenshots
                  <img
                    src={variantShotUrl(data.id, v.id, "desktop_after")}
                    alt={`${label}, desktop`}
                    loading="lazy"
                    className="h-full w-full object-cover object-top transition duration-500 group-hover:scale-[1.03]"
                  />
                ) : (
                  <Skeleton className="h-full rounded-none" />
                )}
                {on && (
                  <span className="of-pop absolute right-2 top-2 grid h-6 w-6 place-items-center rounded-full bg-accent text-xs font-bold text-white">
                    ✓
                  </span>
                )}
              </span>
              <span className={`flex flex-1 flex-col gap-1.5 p-3 ${on ? "bg-accent/10" : "bg-panel"}`}>
                <span className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold">{label}</span>
                  <Pill tone={tone}>{v.status === "passed" ? "Passed QA" : v.status === "failed" ? "Rejected" : "Checking"}</Pill>
                </span>
                <span className="line-clamp-2 text-xs text-muted">{plain(v.summary || v.changes[0] || "")}</span>
              </span>
            </button>
          );
        })}
      </div>
    </div>
  );
}

/** After a fix went live: the new score against the one before, as the first thing you see. */
export function ScorePayoff({ data }: { data: Analysis }) {
  const prev = data.previous_score;
  const now = data.score?.overall ?? 0;
  const shown = useCountUp(now, 1400);
  if (!prev?.change_applied || !data.score) return null;
  const delta = now - prev.overall;
  const better = delta > 0;
  return (
    <section
      className={`of-fade-up flex flex-wrap items-center gap-6 rounded-2xl border p-6 ${
        better ? "border-ok/40 bg-gradient-to-r from-ok/15 via-panel to-panel" : "border-line bg-panel"
      }`}
    >
      <div className="flex items-baseline gap-3 font-mono tabular-nums">
        <span className="text-4xl font-semibold text-foreground/50 line-through decoration-2">{prev.overall}</span>
        <span className={`of-pop text-3xl ${better ? "text-ok" : "text-muted"}`} aria-hidden style={{ animationDelay: "400ms" }}>
          →
        </span>
        <span className={`text-6xl font-semibold ${better ? "text-ok" : ""}`}>{shown}</span>
        <span className={`text-lg font-semibold ${better ? "text-ok" : delta < 0 ? "text-bad" : "text-muted"}`}>
          {delta > 0 ? "+" : ""}
          {delta}
        </span>
      </div>
      <div className="min-w-[240px] flex-1">
        <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-muted">Page health after your fix</p>
        <p className="mt-1 text-lg font-semibold">
          {better
            ? "Your fix worked: the page scores higher than before."
            : delta === 0
              ? "The score is the same as before the fix."
              : "The score is lower than before the fix."}
        </p>
        <p className="mt-1 text-sm text-muted">
          {better
            ? "The agents analyzed the page again with the fix live. Below: what is left to improve."
            : "The fix helped the AI shoppers, but this audit found other problems. They are below, ready to fix."}
        </p>
      </div>
    </section>
  );
}

// ---- the report, folded -----------------------------------------------------------------------------

/** For a site the person doesn't own: what they can do here, and where to see the whole loop. */
export function OwnershipNote({ data }: { data: Analysis }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  let host = "";
  try {
    host = new URL(data.url ?? "").hostname;
  } catch {
    host = "";
  }
  if (!host || isDemoUrl(data.url)) return null;
  async function tryDemo() {
    setBusy(true);
    setError("");
    try {
      const next = await startAnalysis(DEMO_ANALYZE_URL, "", true);
      router.push(`/a/${next.id}`);
    } catch (e) {
      setError((e as ApiError).message);
      setBusy(false);
    }
  }
  return (
    <section className="of-fade-up flex flex-wrap items-center gap-4 rounded-2xl border border-warn/40 bg-warn/5 px-5 py-4">
      <div className="min-w-0 flex-1">
        <p className="text-sm font-semibold">Preview only: {host.replace(/^www\./, "")} isn&apos;t your website</p>
        <p className="mt-1 text-sm leading-relaxed text-muted">
          You can build, adjust and compare fixes here, but OpenFrame never changes a site without its owner, who would
          install our snippet first. To see a fix tested by AI shoppers and applied for real, run the same flow on our demo
          store.
        </p>
        {error && <p className="mt-1 text-sm text-bad">{error}</p>}
      </div>
      <button
        type="button"
        onClick={tryDemo}
        disabled={busy}
        className="rounded-xl bg-accent px-4 py-2.5 text-sm font-semibold text-white transition hover:-translate-y-0.5 disabled:opacity-60"
      >
        {busy ? "Starting…" : "Try it on the demo store"}
      </button>
    </section>
  );
}

export function ReportStrip({ data, startOpen = false }: { data: Analysis; startOpen?: boolean }) {
  const [open, setOpen] = useState(startOpen);
  const score = useCountUp(data.score?.overall ?? 0);
  const verified = data.findings.filter((f) => f.status === "verified");
  const visitors = data.visitors ?? [];
  const reached = visitors.filter((v) => v.outcome === "succeeded").length;
  const prev = data.previous_score;
  const delta = prev && data.score ? data.score.overall - prev.overall : null;
  return (
    <section className="of-fade-up rounded-2xl border border-line bg-panel">
      <div className="flex flex-wrap items-center gap-x-6 gap-y-3 px-5 py-4">
        {data.score && (
          <div className="flex items-center gap-3">
            <svg width="52" height="52" viewBox="0 0 52 52" aria-hidden>
              <circle cx="26" cy="26" r="21" fill="none" stroke="var(--line)" strokeWidth="5" />
              <circle
                cx="26"
                cy="26"
                r="21"
                fill="none"
                stroke={data.score.overall >= 80 ? "var(--ok)" : data.score.overall >= 60 ? "var(--warn)" : "var(--bad)"}
                strokeWidth="5"
                strokeLinecap="round"
                strokeDasharray={`${(score / 100) * 132} 132`}
                transform="rotate(-90 26 26)"
              />
            </svg>
            <div>
              <p className="text-2xl font-semibold leading-none tabular-nums">
                {score}
                <span className="text-sm font-normal text-muted"> / 100</span>
              </p>
              <p className="text-xs text-muted">page health</p>
            </div>
            {delta !== null && !prev?.change_applied && (
              <Pill tone={delta > 0 ? "ok" : delta < 0 ? "bad" : "neutral"}>
                {delta > 0 ? "+" : ""}
                {delta} since the last analysis
              </Pill>
            )}
          </div>
        )}
        <p className="text-sm">
          <span className="font-semibold">{verified.length}</span> <span className="text-muted">problems proven on the page</span>
        </p>
        {visitors.length > 0 && (
          <p className="text-sm">
            <span className="font-semibold">
              {reached} of {visitors.length}
            </span>{" "}
            <span className="text-muted">shoppers reached their goal</span>
          </p>
        )}
        <button
          type="button"
          onClick={() => setOpen(!open)}
          aria-expanded={open}
          className="ml-auto inline-flex items-center gap-1 rounded-xl border border-line px-3 py-2 text-sm hover:border-accent"
        >
          <ChevronIcon className={`transition ${open ? "rotate-90" : ""}`} />
          {open ? "Hide the full report" : "See the full report"}
        </button>
      </div>
      {open && (
        <div className="of-fade-up space-y-5 border-t border-line px-5 py-5">
          <div>
            <h3 className="mb-2 text-sm font-semibold">Problems the team proved</h3>
            <div className="grid gap-3 lg:grid-cols-2">
              {verified.map((f, i) => (
                <FindingCard key={f.id} f={f} index={i} />
              ))}
            </div>
            {data.findings.length > verified.length && (
              <p className="mt-2 text-xs text-muted">
                {data.findings.length - verified.length} more claim(s) were thrown out because the page did not back them up.
              </p>
            )}
          </div>
          {visitors.length > 0 && (
            <div>
              <h3 className="mb-2 text-sm font-semibold">What the AI shoppers did</h3>
              <JourneyGrid id={data.id} visitors={visitors} />
            </div>
          )}
          {data.screenshots.length > 0 && (
            <div>
              <h3 className="mb-2 text-sm font-semibold">The page as captured</h3>
              <Screenshots analysis={data} />
            </div>
          )}
        </div>
      )}
    </section>
  );
}

// ---- the fix list -----------------------------------------------------------------------------------

function FixList({ data, selected, onPick }: { data: Analysis; selected: string; onPick: (id: string) => void }) {
  const ideas = data.hypotheses ?? [];
  return (
    <aside className="space-y-2" aria-label="Suggested fixes">
      <p className="px-1 text-[11px] font-semibold uppercase tracking-[0.14em] text-muted">Suggested fixes, best first</p>
      {ideas.map((h, i) => {
        const { latest, passed, busy } = fixState(data, h);
        const on = h.id === selected;
        const finding = data.findings.find((f) => h.finding_ids.includes(f.id));
        const status = busy
          ? (["Building…", "accent"] as const)
          : passed
            ? (["Ready · passed QA", "ok"] as const)
            : latest?.status === "failed"
              ? (["QA rejected it", "bad"] as const)
              : (["Not built yet", "neutral"] as const);
        return (
          <button
            key={h.id}
            type="button"
            onClick={() => onPick(h.id)}
            aria-pressed={on}
            className={`of-fade-up flex w-full flex-col gap-2 rounded-2xl border p-4 text-left transition hover:-translate-y-0.5 ${
              on ? "border-accent bg-accent/10" : "border-line bg-panel hover:border-accent/50"
            }`}
            style={{ animationDelay: `${i * 70}ms` }}
          >
            <span className="flex items-center justify-between gap-2 text-xs">
              <span className={on ? "font-semibold text-accent" : "font-semibold text-muted"}>
                {i + 1}
                {i === 0 ? " · Recommended" : ""}
              </span>
              <Pill tone={status[1]} live={busy}>
                {status[0]}
              </Pill>
            </span>
            <span className="line-clamp-3 text-sm font-semibold leading-snug">{headline(h.statement).title}</span>
            {finding && <span className="line-clamp-2 text-xs text-muted">Fixes: {plain(finding.observation)}</span>}
            <span className="flex flex-wrap gap-1.5 text-[11px]">
              <span className="rounded-md bg-panel-2 px-2 py-0.5 text-foreground/80">Impact {h.ice.impact}/10</span>
              <span className="rounded-md bg-panel-2 px-2 py-0.5 text-foreground/80">Ease {h.ice.ease}/10</span>
            </span>
          </button>
        );
      })}
    </aside>
  );
}

// ---- the selected fix -------------------------------------------------------------------------------

function Preview({ data, v }: { data: Analysis; v: Variant }) {
  const [view, setView] = useState<"desktop" | "mobile">("desktop");
  const has = (n: string) => v.screenshots.includes(n);
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs text-muted">
          {v.summary ? `${plain(v.summary)} · ` : ""}
          {v.status === "passed" ? "passed QA on desktop and phone" : v.status === "failed" ? "rejected by QA" : "being checked"}
        </span>
        <span className="inline-flex rounded-lg border border-line bg-panel p-1 text-xs">
          {(["desktop", "mobile"] as const).map((d) => (
            <button
              key={d}
              type="button"
              onClick={() => setView(d)}
              className={`flex items-center gap-1.5 rounded-md px-2.5 py-1 ${view === d ? "bg-panel-2 text-foreground" : "text-muted"}`}
            >
              {d === "desktop" ? <MonitorIcon width={13} height={13} /> : <PhoneIcon width={13} height={13} />}
              {d === "desktop" ? "Desktop" : "Phone"}
            </button>
          ))}
        </span>
      </div>
      <div key={`${v.id}-${view}`} className={`of-fade-up ${view === "mobile" ? "mx-auto max-w-[320px]" : ""}`}>
        {has(`${view}_before`) && has(`${view}_after`) ? (
          <CompareSlider
            before={variantShotUrl(data.id, v.id, `${view}_before`)}
            after={variantShotUrl(data.id, v.id, `${view}_after`)}
            label={view === "desktop" ? "Desktop" : "Phone"}
          />
        ) : (
          <p className="rounded-xl border border-dashed border-line p-6 text-center text-sm text-muted">No preview for this version.</p>
        )}
      </div>
    </div>
  );
}

function Adjust({ data, h, base, onDone }: { data: Analysis; h: Hypothesis; base: Variant; onDone: () => void }) {
  const fields = base.editable ?? [];
  const [texts, setTexts] = useState<Record<number, string>>({});
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const edits = fields.filter((f) => texts[f.index] !== undefined && texts[f.index].trim() && texts[f.index] !== f.text);
  const changed = edits.length > 0 || note.trim().length > 0;
  async function submit() {
    setBusy(true);
    setError("");
    try {
      await requestFix(data.id, h.id, {
        instructions: note.trim(),
        edits: edits.map((f) => ({ index: f.index, text: texts[f.index].trim() })),
        variant_id: base.id,
      });
      setTexts({});
      setNote("");
      onDone();
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Card>
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h2 className="text-sm font-semibold">Adjust the fix</h2>
        <p className="text-xs text-muted">Your changes are built, previewed and re-checked by QA before you can approve them</p>
      </div>
      <div className="mt-4 grid gap-3 sm:grid-cols-[180px_minmax(0,1fr)] sm:items-center">
        {fields.map((f) => (
          <div key={f.index} className="contents">
            <label htmlFor={`edit-${f.index}`} className="text-sm text-foreground/80">
              {f.label.startsWith("Text of") ? "Text on the page" : f.label}
            </label>
            <input
              id={`edit-${f.index}`}
              value={texts[f.index] ?? f.text}
              maxLength={300}
              onChange={(e) => setTexts({ ...texts, [f.index]: e.target.value })}
              className="rounded-xl border border-line bg-background px-3 py-2.5 text-sm outline-none transition focus:border-accent"
            />
          </div>
        ))}
        <label htmlFor="builder-note" className="text-sm text-foreground/80">
          Or tell the Builder
        </label>
        <textarea
          id="builder-note"
          rows={2}
          value={note}
          maxLength={1000}
          onChange={(e) => setNote(e.target.value)}
          placeholder="e.g. keep the subscription button visible on phones"
          className="resize-none rounded-xl border border-line bg-background px-3 py-2.5 text-sm outline-none transition placeholder:text-muted focus:border-accent"
        />
      </div>
      {error && <p className="mt-2 text-sm text-bad">{error}</p>}
      <div className="mt-4 flex flex-wrap justify-end gap-2">
        <button
          type="button"
          disabled={!changed || busy}
          onClick={() => {
            setTexts({});
            setNote("");
          }}
          className="rounded-xl border border-line px-4 py-2 text-sm text-muted hover:text-foreground disabled:opacity-40"
        >
          Reset to the suggestion
        </button>
        <button
          type="button"
          disabled={!changed || busy}
          onClick={submit}
          className="rounded-xl border border-accent px-4 py-2 text-sm font-semibold text-accent transition hover:bg-accent/10 disabled:opacity-40"
        >
          {busy ? "Sending…" : "Preview my changes"}
        </button>
      </div>
    </Card>
  );
}

function Building({ data }: { data: Analysis }) {
  const steps = [
    { label: "The Builder writes the fix as safe page edits", on: data.state === "BUILDING" || data.state === "REVISION", done: data.state === "QA" },
    { label: "QA Guard checks it on desktop and phone", on: data.state === "QA", done: false },
  ];
  return (
    <Card className="of-fade-up border-accent/40">
      <p className="text-sm font-semibold">Working on this fix…</p>
      <ol className="mt-3 space-y-2">
        {steps.map((s) => (
          <li key={s.label} className="flex items-center gap-2 text-sm">
            <span className={`h-2 w-2 rounded-full ${s.done ? "bg-ok" : s.on ? "of-pulse-dot bg-accent" : "bg-line"}`} />
            <span className={s.on ? "" : "text-muted"}>{s.label}</span>
          </li>
        ))}
      </ol>
      <Skeleton className="mt-4 h-72" />
    </Card>
  );
}

function SelectedFix({
  data,
  h,
  design,
  designs,
  onPickDesign,
  onChange,
}: {
  data: Analysis;
  h: Hypothesis;
  design: Variant | undefined;
  designs: { v: Variant; label: string }[];
  onPickDesign: (id: string) => void;
  onChange: () => void;
}) {
  const { latest, busy } = fixState(data, h);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const anyBusy = BUSY.includes(data.state);
  async function build() {
    setSending(true);
    setError("");
    try {
      await requestFix(data.id, h.id);
      onChange();
    } catch (e) {
      setError((e as ApiError).message);
    } finally {
      setSending(false);
    }
  }
  const idea = headline(h.statement);
  return (
    <div className="min-w-0 space-y-4">
      <div>
        <h1 className="text-xl font-semibold leading-snug tracking-tight sm:text-2xl">{idea.title}</h1>
        {idea.rest && <p className="mt-1.5 text-sm leading-relaxed text-muted">{idea.rest}</p>}
      </div>
      {busy ? (
        <Building data={data} />
      ) : !latest ? (
        <Card className="of-fade-up">
          <p className="text-sm font-semibold">This fix has not been built yet</p>
          <p className="mt-1 text-sm text-muted">
            The Builder writes it as safe page edits and QA Guard previews it on desktop and phone, in about a minute. Nothing goes
            live.
          </p>
          {error && <p className="mt-2 text-sm text-bad">{error}</p>}
          <button
            type="button"
            onClick={build}
            disabled={sending || anyBusy}
            className="mt-4 rounded-xl bg-accent px-4 py-2.5 text-sm font-semibold text-white transition hover:-translate-y-0.5 disabled:opacity-50"
          >
            {sending ? "Starting…" : anyBusy ? "Another fix is being built…" : "Build and preview this fix"}
          </button>
        </Card>
      ) : (
        <>
          <DesignPicker data={data} designs={designs} selected={design?.id ?? ""} onPick={onPickDesign} />
          {design?.status === "failed" && (
            <p className="of-fade-up flex gap-2 rounded-xl border border-bad/40 bg-bad/10 px-4 py-3 text-sm">
              <AlertIcon className="mt-0.5 shrink-0 text-bad" />
              <span>QA rejected this design: {plain(design.qa_reasons[0] ?? "see the checks")}. Pick another one, or adjust it.</span>
            </p>
          )}
          {design && <Preview data={data} v={design} />}
          {!anyBusy && design && <Adjust key={design.id} data={data} h={h} base={design} onDone={onChange} />}
        </>
      )}
    </div>
  );
}

// ---- the right column -------------------------------------------------------------------------------

function Approve({ data, design }: { data: Analysis; design: Variant | undefined }) {
  const router = useRouter();
  const passed = design?.status === "passed" ? design : undefined;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const approval = data.approval;
  const allowed = !!approval?.allowed && !!passed && approval.variant_ids.includes(passed.id) && !BUSY.includes(data.state);
  const reason = !approval?.allowed
    ? approval?.reason
    : !passed
      ? "Pick a design that passed QA to approve it."
      : BUSY.includes(data.state)
        ? "Wait until the fix being built is checked."
        : "";
  async function go() {
    if (!passed) return;
    setBusy(true);
    setError("");
    try {
      await approveAnalysis(data.id, passed.id);
      router.push(`/a/${data.id}/test`);
    } catch (e) {
      setError((e as ApiError).message);
      setBusy(false);
    }
  }
  return (
    <div className="space-y-2">
      <button
        type="button"
        onClick={go}
        disabled={!allowed || busy}
        className="w-full rounded-xl bg-accent px-4 py-3.5 text-sm font-semibold text-white shadow-lg shadow-accent/20 transition enabled:hover:-translate-y-0.5 disabled:opacity-40"
      >
        {busy ? "Approving…" : "Approve this design and test it"}
      </button>
      <p className="text-center text-xs text-muted">
        {allowed ? "AI shoppers try both versions; it goes live on the demo store only if it helps." : reason}
      </p>
      {error && <p className="text-center text-xs text-bad">{error}</p>}
    </div>
  );
}

function Why({ data, h }: { data: Analysis; h: Hypothesis }) {
  const backing = data.findings.filter((f) => h.finding_ids.includes(f.id) && f.status === "verified");
  return (
    <Card className="p-4">
      <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-muted">Why this fix</p>
      <p className="mt-2 text-xs text-muted">The problems it addresses, each proven on the page:</p>
      <ul className="mt-2 space-y-1.5">
        {backing.map((f) => (
          <li key={f.id} className="flex gap-2 text-xs text-foreground/80">
            <ShieldIcon width={13} height={13} className="mt-0.5 shrink-0 text-ok" />
            {plain(f.observation)}
          </li>
        ))}
      </ul>
      <p className="mt-2 text-xs text-muted">
        Impact {h.ice.impact}/10 · confidence {h.ice.confidence}/10 · ease {h.ice.ease}/10
      </p>
    </Card>
  );
}

// ---- the studio -------------------------------------------------------------------------------------

export function FixStudio({ data, onChange }: { data: Analysis; onChange: () => void }) {
  const ideas = data.hypotheses ?? [];
  const chosen = ideas.find((h) => h.status === "chosen");
  const [picked, setPicked] = useState<string | null>(null);
  const [designPick, setDesignPick] = useState<Record<string, string>>({});
  const selected = ideas.find((h) => h.id === picked) ?? chosen ?? ideas[0];
  if (!selected) return null;
  const variants = fixState(data, selected).all;
  const designs = designsOf(variants);
  const design = designs.find((d) => d.v.id === designPick[selected.id])?.v ?? defaultDesign(designs);
  return (
    <div className="grid gap-5 xl:grid-cols-[300px_minmax(0,1fr)_340px]">
      <FixList data={data} selected={selected.id} onPick={setPicked} />
      <SelectedFix
        key={selected.id}
        data={data}
        h={selected}
        design={design}
        designs={designs}
        onPickDesign={(id) => setDesignPick({ ...designPick, [selected.id]: id })}
        onChange={onChange}
      />
      <div className="space-y-4">
        <Why data={data} h={selected} />
        {variants.length > 0 && (
          <QaHistory variants={designs.map((d) => d.v)} labels={Object.fromEntries(designs.map((d) => [d.v.id, d.label]))} />
        )}
        <Approve data={data} design={design} />
        <TeamChat lines={data.feed} typing={BUSY.includes(data.state) ? "The Builder and QA Guard are working…" : null} className="h-[360px]" />
      </div>
    </div>
  );
}
