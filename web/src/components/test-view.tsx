"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { CompareSlider, Journey } from "@/components/analysis";
import { CheckIcon, ChevronIcon, MonitorIcon, PhoneIcon, XIcon } from "@/components/icons";
import { Card, Pill, Skeleton, TopBar, formatDuration, useCountUp, useNow } from "@/components/investigation";
import { LiveLogs } from "@/components/logs";
import { LiveStage, StepBar, TeamChat, type PlainStep } from "@/components/mission";
import {
  ApiError,
  DEMO_STORE_URL,
  getAnalysis,
  startAnalysis,
  variantShotUrl,
  type Analysis,
  type ArmResult,
  type TestView as Test,
  type Visitor,
} from "@/lib/api";

// ---- while the test runs ------------------------------------------------------------------------------

function Arm({ title, r, winner, delay }: { title: string; r: ArmResult | undefined; winner: boolean; delay: number }) {
  const ok = useCountUp(r?.succeeded ?? 0);
  const pct = r?.visitors ? (100 * (r.succeeded ?? 0)) / r.visitors : 0;
  return (
    <div
      className={`of-fade-up rounded-2xl border p-4 transition ${winner ? "border-ok/50 bg-ok/5" : "border-line bg-panel"}`}
      style={{ animationDelay: `${delay}ms` }}
    >
      <p className="text-xs text-muted">{title}</p>
      {r ? (
        <>
          <p className="mt-1 text-3xl font-semibold tabular-nums">
            {ok}
            <span className="ml-1 text-sm font-normal text-muted">of {r.visitors} got there</span>
          </p>
          <div className="mt-3 h-2 overflow-hidden rounded-full bg-panel-2">
            <div className={`h-full rounded-full ${winner ? "bg-ok" : "bg-accent"}`} style={{ width: `${pct}%`, transition: "width 900ms ease" }} />
          </div>
        </>
      ) : (
        <div className="mt-3 space-y-2">
          <Skeleton className="h-8 w-2/3" />
          <Skeleton className="h-2" />
        </div>
      )}
    </div>
  );
}

// ---- the result ---------------------------------------------------------------------------------------

function RuleInfo() {
  const [open, setOpen] = useState(false);
  return (
    <span className="relative inline-block">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        aria-label="How OpenFrame decides"
        className="grid h-6 w-6 place-items-center rounded-full border border-line text-xs text-muted hover:border-accent hover:text-foreground"
      >
        i
      </button>
      {open && (
        <span className="of-fade-up absolute right-0 top-8 z-10 block w-72 rounded-xl border border-line bg-background p-3 text-left text-xs leading-relaxed text-muted shadow-2xl">
          <span className="text-foreground">How it decides:</span> the fix helps if more AI shoppers reach their goal with it, or
          as many do in at least one step fewer. A few AI shoppers are a usability check, not a statistical test of real people.
        </span>
      )}
    </span>
  );
}

function BigNumber({ value, of, tone }: { value: number; of: number; tone: "ok" | "muted" }) {
  const shown = useCountUp(value, 1100);
  return (
    <span className={`font-mono text-5xl font-semibold tabular-nums sm:text-6xl ${tone === "ok" ? "text-ok" : "text-foreground/70"}`}>
      {shown}
      <span className="text-2xl text-muted">/{of}</span>
    </span>
  );
}

function ResultHero({ data, test }: { data: Analysis; test: Test }) {
  const c = test.comparison;
  const helped = c?.outcome === "better";
  const variants = data.variants ?? [];
  const shipped = variants.find((v) => v.id === test.shipped?.variant_id) ?? [...variants].reverse().find((v) => v.status === "passed");
  const [view, setView] = useState<"desktop" | "mobile">("desktop");
  const lesson = test.lesson?.split(":")[0]?.replace(/_/g, " ");
  return (
    <section
      className={`of-fade-up overflow-hidden rounded-2xl border ${helped ? "border-ok/40 bg-gradient-to-br from-ok/10 via-panel to-panel" : "border-line bg-panel"}`}
    >
      <div className="flex flex-wrap items-center gap-6 p-6">
        <div className="flex items-center gap-4">
          <div className="text-center">
            <BigNumber value={c?.control.succeeded ?? 0} of={c?.control.visitors ?? 0} tone="muted" />
            <p className="mt-1 text-xs text-muted">reached the goal before</p>
          </div>
          <span className={`of-pop text-3xl ${helped ? "text-ok" : "text-muted"}`} aria-hidden style={{ animationDelay: "500ms" }}>
            →
          </span>
          <div className="text-center">
            <BigNumber value={c?.variant.succeeded ?? 0} of={c?.variant.visitors ?? 0} tone={helped ? "ok" : "muted"} />
            <p className="mt-1 text-xs text-muted">with the fix</p>
          </div>
        </div>
        <div className="min-w-[220px] flex-1">
          <div className="flex flex-wrap items-center gap-2">
            {test.shipped ? (
              <span className="of-pop inline-flex items-center gap-1.5 rounded-full bg-ok px-3 py-1 text-sm font-semibold text-background">
                <CheckIcon width={14} height={14} /> Live on the demo store
              </span>
            ) : (
              <Pill tone="neutral">Not applied</Pill>
            )}
            {lesson && <Pill tone="accent">Lesson saved · {lesson}</Pill>}
            <span className="ml-auto">
              <RuleInfo />
            </span>
          </div>
          <h2 className="mt-3 text-xl font-semibold leading-snug">
            {test.shipped ? "The fix helped, and it is now live." : helped ? "The fix helped." : "The fix did not help, so nothing changed."}
          </h2>
          {c && <p className="mt-1 text-sm text-muted">{c.reason}</p>}
        </div>
      </div>
      {shipped && shipped.screenshots.includes(`${view}_before`) && (
        <div className="border-t border-line/70 p-5">
          <div className="mb-2 flex items-center justify-between">
            <p className="text-xs text-muted">{test.shipped ? "What changed on the store" : "The fix that was tested"}</p>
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
          <div key={view} className={`of-fade-up ${view === "mobile" ? "mx-auto max-w-[300px]" : ""}`}>
            <CompareSlider
              before={variantShotUrl(data.id, shipped.id, `${view}_before`)}
              after={variantShotUrl(data.id, shipped.id, `${view}_after`)}
              label={view === "desktop" ? "Desktop" : "Phone"}
            />
          </div>
        </div>
      )}
    </section>
  );
}

function NextSteps({ id, shipped, onRerun, rerunning }: { id: string; shipped: boolean; onRerun: () => void; rerunning: boolean }) {
  const steps = shipped
    ? [
        { label: "Fix applied to the store", done: true },
        { label: "Run the analysis again", done: false, current: true },
        { label: "See the new score", done: false },
      ]
    : [
        { label: "Fix tested, not applied", done: true },
        { label: "Pick another design or fix", done: false, current: true },
      ];
  return (
    <section className="of-fade-up rounded-2xl border border-accent/40 bg-accent/5 p-5" style={{ animationDelay: "200ms" }}>
      <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-accent">What&apos;s next</p>
      <ol className="mt-3 flex flex-wrap items-center gap-2">
        {steps.map((s, i) => (
          <li key={s.label} className="flex items-center gap-2">
            <span
              className={`flex items-center gap-2 rounded-xl border px-3 py-2 text-sm ${
                s.done ? "border-ok/30 bg-ok/10" : s.current ? "of-breathe border-accent/60 bg-accent/10 font-medium" : "border-line text-muted"
              }`}
            >
              <span
                className={`grid h-5 w-5 place-items-center rounded-full text-[11px] font-bold ${
                  s.done ? "bg-ok text-background" : s.current ? "bg-accent text-white" : "bg-panel-2 text-muted"
                }`}
              >
                {s.done ? <CheckIcon width={12} height={12} /> : i + 1}
              </span>
              {s.label}
            </span>
            {i < steps.length - 1 && <ChevronIcon className="text-muted" />}
          </li>
        ))}
      </ol>
      <div className="mt-4 flex flex-wrap gap-2">
        {shipped ? (
          <>
            <button
              type="button"
              onClick={onRerun}
              disabled={rerunning}
              className="rounded-xl bg-accent px-5 py-2.5 text-sm font-semibold text-white shadow-lg shadow-accent/25 transition hover:-translate-y-0.5 disabled:opacity-60"
            >
              {rerunning ? "Starting…" : "Run the analysis again →"}
            </button>
            <a
              href={DEMO_STORE_URL}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1.5 rounded-xl border border-line px-4 py-2.5 text-sm hover:border-accent"
            >
              <MonitorIcon /> See it live on the store ↗
            </a>
          </>
        ) : (
          <Link href={`/a/${id}`} className="rounded-xl bg-accent px-5 py-2.5 text-sm font-semibold text-white hover:opacity-90">
            Back to the fixes →
          </Link>
        )}
      </div>
    </section>
  );
}

// ---- the shoppers, side by side ---------------------------------------------------------------------------

function Path({ v }: { v?: Visitor }) {
  if (!v) return <span className="text-xs text-muted">–</span>;
  const ok = v.outcome === "succeeded";
  return (
    <span className="flex items-center gap-2">
      <span className={`grid h-6 w-6 shrink-0 place-items-center rounded-full ${ok ? "bg-ok/15 text-ok" : "bg-bad/15 text-bad"}`}>
        {ok ? <CheckIcon width={13} height={13} /> : <XIcon width={13} height={13} />}
      </span>
      <span className="flex flex-wrap items-center gap-1">
        {v.steps.map((s) => (
          <span key={s.n} className={`h-2 w-2 rounded-full ${s.struggle ? "bg-bad" : s.action === "done" ? "bg-ok" : "bg-accent/60"}`} />
        ))}
      </span>
      <span className="text-xs text-muted">{v.steps.length} steps</span>
    </span>
  );
}

function ShopperCompare({ id, control, variant }: { id: string; control: Visitor[]; variant: Visitor[] }) {
  const [open, setOpen] = useState<string | null>(null);
  const rows = control.map((c, i) => ({ c, v: variant.find((x) => x.persona === c.persona) ?? variant[i] }));
  if (!rows.length) return null;
  return (
    <Card className="of-fade-up" >
      <div className="mb-3 grid grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)_minmax(0,1fr)] gap-3 text-[11px] font-semibold uppercase tracking-[0.12em] text-muted">
        <span>AI shopper</span>
        <span>Original page</span>
        <span>With the fix</span>
      </div>
      <ul className="divide-y divide-line/70">
        {rows.map(({ c, v }) => {
          const on = open === c.id;
          return (
            <li key={c.id}>
              <button
                type="button"
                onClick={() => setOpen(on ? null : c.id)}
                aria-expanded={on}
                className="grid w-full grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)_minmax(0,1fr)] items-center gap-3 py-3 text-left transition hover:bg-panel-2/40"
              >
                <span className="flex min-w-0 items-center gap-2">
                  <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-line bg-panel-2 text-muted">
                    {c.device === "mobile" ? <PhoneIcon /> : <MonitorIcon />}
                  </span>
                  <span className="min-w-0">
                    <span className="block truncate text-sm font-medium">{c.persona}</span>
                    <span className="block truncate text-xs text-muted" title={c.task}>
                      {c.task}
                    </span>
                  </span>
                </span>
                <Path v={c} />
                <span className="flex items-center justify-between gap-2">
                  <Path v={v} />
                  <ChevronIcon className={`shrink-0 text-muted transition ${on ? "rotate-90" : ""}`} />
                </span>
              </button>
              {on && (
                <div className="of-fade-up grid gap-3 pb-4 md:grid-cols-2">
                  <Journey id={id} v={c} />
                  {v && <Journey id={id} v={v} />}
                </div>
              )}
            </li>
          );
        })}
      </ul>
      <p className="mt-2 text-xs text-muted">Click a shopper to see each step and what they saw.</p>
    </Card>
  );
}

// ---- the page ---------------------------------------------------------------------------------------------

const DONE_STEPS = ["Look at the page", "Shoppers try it", "Find problems", "Check the proof", "Choose the fix"];

/** The AI-shopper check after a demo fix is approved. */
export function TestView({ id }: { id: string }) {
  const router = useRouter();
  const [data, setData] = useState<Analysis | null>(null);
  const [error, setError] = useState("");
  const [rerunning, setRerunning] = useState(false);
  const test = data?.test;
  const running = !!test && !test.done;
  const now = useNow(running);

  useEffect(() => {
    let stop = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const next = await getAnalysis(id);
        if (stop) return;
        setData(next);
        setError("");
        if (!next.test?.done) timer = setTimeout(poll, 1500);
      } catch (e) {
        const err = e as ApiError;
        if (err.status === 401) {
          router.replace("/");
          return;
        }
        setError(err.message);
        timer = setTimeout(poll, 4000);
      }
    }
    poll();
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [id, router]);

  async function analyzeAgain() {
    if (!data?.url) return;
    setRerunning(true);
    try {
      const next = await startAnalysis(data.url, data.goal ?? "", true);
      router.push(`/a/${next.id}`);
    } catch (e) {
      setError((e as ApiError).message);
      setRerunning(false);
    }
  }

  const c = test?.comparison;
  // The test's part of the conversation: from the approval on.
  const all = data?.feed ?? [];
  const from = all.findIndex((l) => l.text.startsWith("Approved for an AI comparison"));
  const feed = from >= 0 ? all.slice(from) : [];
  const stopped = !!data && !test && data.state === "REPORT_READY" && all.some((l) => l.text.includes("comparison stopped"));
  const started = feed.length ? new Date(feed[0].time).getTime() : null;
  const ended = test?.done && feed.length ? new Date(feed[feed.length - 1].time).getTime() : now;
  const steps: PlainStep[] = [
    ...DONE_STEPS.map((label) => ({ label, state: "done" as const })),
    { label: "Test the fix", state: !test ? "pending" : test.done ? "done" : "active" },
  ];
  const working = test?.steps.find((s) => s.status === "working");
  const status = !test
    ? { label: stopped ? "Stopped" : "Not approved", tone: stopped ? ("bad" as const) : ("neutral" as const) }
    : !c
      ? { label: "Shoppers testing", tone: "warn" as const }
      : c.outcome === "better"
        ? { label: test.shipped ? "Live on the store" : "Helped", tone: "ok" as const }
        : { label: "Did not help", tone: "neutral" as const };

  return (
    <main className="mx-auto w-full max-w-[1480px] flex-1 space-y-5 px-4 py-5">
      <TopBar back={{ href: `/a/${id}`, label: "Back to the fixes" }} />
      <header className="of-fade-up flex flex-wrap items-center gap-x-4 gap-y-2">
        <div className="min-w-0">
          <h1 className="text-xl font-semibold tracking-tight sm:text-2xl">Does the fix help?</h1>
          <p className="truncate text-sm text-muted">{data?.url ?? "…"} · the same AI shoppers, before and after</p>
        </div>
        <span className="flex-1" />
        {started && ended && <span className="font-mono text-xs tabular-nums text-muted">{formatDuration(ended - started)}</span>}
        {data && <LiveLogs data={data} running={running} from={feed[0]?.time} />}
        <Pill tone={status.tone} live={running}>
          {status.label}
        </Pill>
      </header>

      {error && <p className="rounded-xl border border-bad/40 bg-bad/10 p-3 text-sm text-bad">{error}</p>}
      {stopped && (
        <p className="rounded-xl border border-bad/40 bg-bad/10 p-3 text-sm text-bad">
          The test stopped before it finished, and nothing was changed.{" "}
          <Link href={`/a/${id}`} className="underline">
            Back to the fixes
          </Link>{" "}
          to approve it again.
        </p>
      )}
      {data && !test && !stopped && (
        <p className="text-sm text-muted">
          No fix has been approved yet.{" "}
          <Link href={`/a/${id}`} className="underline">
            Back to the fixes
          </Link>
        </p>
      )}

      {test && data && (
        <>
          <StepBar
            steps={steps}
            now={
              test.done ? (
                <>
                  <strong className="text-foreground">Done.</strong> {test.shipped ? "The fix is live on the demo store." : "Nothing was changed."}
                </>
              ) : (
                <>
                  <strong className="text-foreground">Now:</strong> the same AI shoppers try the original page and the page with the fix
                </>
              )
            }
          />
          {test.done ? (
            <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_360px]">
              <div className="min-w-0 space-y-5">
                <ResultHero data={data} test={test} />
                <NextSteps id={id} shipped={!!test.shipped} onRerun={analyzeAgain} rerunning={rerunning} />
                <ShopperCompare id={id} control={test.journeys.control} variant={test.journeys.variant} />
              </div>
              <div className="lg:sticky lg:top-4 lg:self-start">
                <TeamChat lines={feed} className="h-[560px] lg:h-[calc(100vh-2rem)] lg:max-h-[720px]" />
              </div>
            </div>
          ) : (
            <div className="grid gap-5 lg:grid-cols-[280px_minmax(0,1fr)_360px]">
              <div className="order-2 space-y-3 lg:order-1">
                <Arm title="Original page" r={c?.control} winner={false} delay={0} />
                <Arm title="With the fix" r={c?.variant} winner={false} delay={120} />
              </div>
              <div className="order-1 min-w-0 lg:order-2">
                <LiveStage data={data} comparison />
              </div>
              <div className="order-3">
                <div className="lg:sticky lg:top-4">
                  <TeamChat
                    lines={feed}
                    typing={`${working?.name ?? "The team"} is working…`}
                    className="h-[560px] lg:h-[calc(100vh-2rem)] lg:max-h-[720px]"
                  />
                </div>
              </div>
            </div>
          )}
        </>
      )}
    </main>
  );
}
