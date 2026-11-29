"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { Journey } from "@/components/analysis";
import { MonitorIcon, SparkIcon } from "@/components/icons";
import { LiveLogs } from "@/components/logs";
import { Card, Pill, Skeleton, TopBar, formatDuration, useCountUp, useNow } from "@/components/investigation";
import { LiveStage, StepBar, TeamChat, type PlainStep } from "@/components/mission";
import { ApiError, DEMO_STORE_URL, getAnalysis, startAnalysis, type Analysis, type ArmResult, type Visitor } from "@/lib/api";

function Arm({ title, r, winner, delay }: { title: string; r: ArmResult | undefined; winner: boolean; delay: number }) {
  const ok = useCountUp(r?.succeeded ?? 0);
  const pct = r?.visitors ? (100 * (r.succeeded ?? 0)) / r.visitors : 0;
  return (
    <div
      className={`of-fade-up rounded-2xl border p-4 transition ${winner ? "border-ok/50 bg-ok/5 shadow-[0_0_30px_-12px_var(--ok)]" : "border-line bg-panel"}`}
      style={{ animationDelay: `${delay}ms` }}
    >
      <div className="flex items-center gap-2">
        <p className="text-xs text-muted">{title}</p>
        {winner && <Pill tone="ok">Helped</Pill>}
      </div>
      {r ? (
        <>
          <p className="mt-1 text-3xl font-semibold tabular-nums">
            {ok}
            <span className="ml-1 text-sm font-normal text-muted">of {r.visitors} reached their goal</span>
          </p>
          <div className="mt-3 h-2 overflow-hidden rounded-full bg-panel-2">
            <div
              className={`h-full rounded-full ${winner ? "bg-ok" : "bg-accent"}`}
              style={{ width: `${pct}%`, transition: "width 900ms cubic-bezier(0.2,0.7,0.2,1)" }}
            />
          </div>
          <p className="mt-2 text-xs text-muted">
            {r.avg_steps !== null ? `${r.avg_steps} steps on average for those who did` : "Nobody reached the goal"} ·{" "}
            {r.struggles} struggle{r.struggles === 1 ? "" : "s"}
          </p>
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

function Journeys({ id, title, list }: { id: string; title: string; list: Visitor[] }) {
  return (
    <div className="min-w-0">
      <h3 className="mb-2 text-sm font-medium">{title}</h3>
      <div className="space-y-3">
        {list.length ? list.map((v, i) => <Journey key={v.id} id={id} v={v} index={i} />) : <Skeleton className="h-28" />}
      </div>
    </div>
  );
}

const DONE_STEPS = ["Look at the page", "Shoppers try it", "Find problems", "Check the proof", "Choose the fix"];

/** The AI-shopper check after a demo fix is approved: mission control for the test. */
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
        ? { label: test.shipped ? "Helped · live on the store" : "Helped", tone: "ok" as const }
        : { label: "Did not help", tone: "neutral" as const };

  return (
    <main className="mx-auto w-full max-w-[1480px] flex-1 space-y-5 px-4 py-5">
      <TopBar back={{ href: `/a/${id}`, label: "Back to the fixes" }} />
      <header className="of-fade-up flex flex-wrap items-center gap-x-4 gap-y-2">
        <div className="min-w-0">
          <h1 className="text-xl font-semibold tracking-tight sm:text-2xl">Does the fix help?</h1>
          <p className="truncate text-sm text-muted">{data?.url ?? "…"} · the same AI shoppers on the original and on the fixed page</p>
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
              <>
                <strong className="text-foreground">{test.done ? "Done:" : "Now:"}</strong>{" "}
                {c ? c.reason : "the same AI shoppers try the original page and the page with the fix"}
              </>
            }
          />
          <div className="grid gap-5 lg:grid-cols-[300px_minmax(0,1fr)_360px]">
            <div className="order-2 space-y-3 lg:order-1">
              <Arm title="Original page" r={c?.control} winner={false} delay={0} />
              <Arm title="With the fix" r={c?.variant} winner={c?.outcome === "better"} delay={120} />
              <p className="rounded-xl border border-line bg-panel px-3 py-2.5 text-xs leading-relaxed text-muted">
                <span className="text-foreground">The rule:</span> the fix helps if more AI shoppers reach their goal with it, or
                as many do in at least one step fewer. A few AI shoppers are a usability check, not a statistical test of real
                people.
              </p>
            </div>

            <div className="order-1 min-w-0 space-y-5 lg:order-2">
              {test.done ? (
                <Card className={`of-fade-up ${test.shipped ? "border-ok/40 bg-gradient-to-br from-ok/10 to-transparent" : ""}`}>
                  <div className="flex items-start gap-3">
                    <span
                      className={`of-pop grid h-10 w-10 shrink-0 place-items-center rounded-xl border ${
                        test.shipped ? "border-ok/40 bg-ok/15 text-ok" : "border-line bg-panel-2 text-muted"
                      }`}
                    >
                      <SparkIcon />
                    </span>
                    <div className="min-w-0">
                      <h2 className="text-lg font-semibold">{test.shipped ? "The fix is live on the demo store" : "Nothing was changed"}</h2>
                      <p className="mt-1 text-sm text-muted">
                        {test.shipped
                          ? "The Launcher published it through the snippet already on the store, so every visitor now gets it. The store's own files are unchanged."
                          : "Only a fix that helps is applied."}
                      </p>
                      {test.lesson && <p className="mt-2 text-sm">Lesson: {test.lesson}</p>}
                      <div className="mt-4 flex flex-wrap gap-2">
                        <button
                          type="button"
                          onClick={analyzeAgain}
                          disabled={rerunning}
                          className="rounded-xl bg-accent px-4 py-2 text-sm font-semibold text-white shadow-lg shadow-accent/20 transition hover:-translate-y-0.5 disabled:opacity-60"
                        >
                          {rerunning ? "Starting…" : "Analyze the page again"}
                        </button>
                        {test.shipped && (
                          <a
                            href={DEMO_STORE_URL}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex items-center gap-1.5 rounded-xl border border-line px-4 py-2 text-sm hover:border-accent"
                          >
                            <MonitorIcon />
                            Open the demo store
                          </a>
                        )}
                      </div>
                    </div>
                  </div>
                </Card>
              ) : (
                <LiveStage data={data} comparison />
              )}
              {test.done && (
                <Card>
                  <p className="mb-3 text-[11px] font-semibold uppercase tracking-[0.14em] text-muted">What each AI shopper did</p>
                  <div className="grid gap-4 md:grid-cols-2">
                    <Journeys id={id} title="On the original page" list={test.journeys.control} />
                    <Journeys id={id} title="On the page with the fix" list={test.journeys.variant} />
                  </div>
                </Card>
              )}
            </div>

            <div className="order-3">
              <div className="lg:sticky lg:top-4">
                <TeamChat
                  lines={feed}
                  typing={running ? `${working?.name ?? "The team"} is working…` : null}
                  className="h-[560px] lg:h-[calc(100vh-2rem)] lg:max-h-[720px]"
                />
              </div>
            </div>
          </div>
        </>
      )}
    </main>
  );
}
