"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { Journey } from "@/components/analysis";
import { MonitorIcon, SparkIcon } from "@/components/icons";
import {
  ActivityDock,
  Card,
  InvestigationHeader,
  Pill,
  SectionTitle,
  Skeleton,
  TopBar,
  formatDuration,
  useCountUp,
  useNow,
  type Step,
} from "@/components/investigation";
import { ApiError, DEMO_STORE_URL, getAnalysis, startAnalysis, type Analysis, type ArmResult, type Visitor } from "@/lib/api";

function Arm({ title, r, winner, delay }: { title: string; r: ArmResult | undefined; winner: boolean; delay: number }) {
  const ok = useCountUp(r?.succeeded ?? 0);
  const pct = r?.visitors ? (100 * (r.succeeded ?? 0)) / r.visitors : 0;
  return (
    <div
      className={`of-fade-up rounded-xl border p-4 transition ${winner ? "border-ok/50 bg-ok/5 shadow-[0_0_30px_-12px_var(--ok)]" : "border-line bg-panel"}`}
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
            <span className="ml-1 text-base font-normal text-muted">of {r.visitors} reached their goal</span>
          </p>
          <div className="mt-3 h-2 overflow-hidden rounded-full bg-panel-2">
            <div
              className={`h-full rounded-full ${winner ? "bg-ok" : "bg-accent"}`}
              style={{ width: `${pct}%`, transition: "width 900ms cubic-bezier(0.2,0.7,0.2,1)" }}
            />
          </div>
          <p className="mt-2 text-xs text-muted">
            {r.avg_steps !== null ? `${r.avg_steps} steps on average for those who did` : "Nobody reached the goal"} · {r.struggles}{" "}
            struggle{r.struggles === 1 ? "" : "s"}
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

/** The AI-visitor check after a demo analysis is approved. Polls until it is finished. */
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
  // The check's part of the conversation: from the approval on.
  const all = data?.feed ?? [];
  const from = all.findIndex((l) => l.text.startsWith("Approved for an AI comparison"));
  const feed = from >= 0 ? all.slice(from) : [];
  // A check that stopped sends the analysis back to its report, where it can be approved again.
  const stopped = !!data && !test && data.state === "REPORT_READY" && all.some((l) => l.text.includes("comparison stopped"));
  const steps: Step[] = (test?.steps ?? []).map((s) => ({ key: s.key, label: s.name, status: s.status, detail: s.detail, role: s.role }));
  const started = feed.length ? new Date(feed[0].time).getTime() : null;
  const ended = test?.done && feed.length ? new Date(feed[feed.length - 1].time).getTime() : now;
  const status = !test
    ? { label: stopped ? "Stopped" : "Not approved", tone: stopped ? ("bad" as const) : ("neutral" as const) }
    : !c
      ? { label: "AI visitors browsing", tone: "accent" as const }
      : c.outcome === "better"
        ? { label: test.shipped ? "Helped · applied" : "Helped", tone: "ok" as const }
        : { label: "Did not help", tone: "neutral" as const };

  return (
    <main className="mx-auto w-full max-w-[1400px] flex-1 px-4 py-5">
      <TopBar back={{ href: `/a/${id}`, label: "Report" }} />

      <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_380px]">
        <div className="min-w-0 space-y-5">
          {data ? (
            <InvestigationHeader
              kicker="OpenFrame / Change check"
              title="Does the change help?"
              subtitle={`${data.url} · the same AI visitors on the original and on the changed page`}
              status={status}
              steps={steps.length ? steps : [{ key: "visitor", label: "Visitors", status: "waiting" }]}
              progressNote={c ? c.reason : test ? "AI visitors are trying both versions…" : "Waiting for approval"}
              running={running}
              meta={started && ended ? <span className="font-mono tabular-nums">{formatDuration(ended - started)}</span> : null}
            />
          ) : (
            <Skeleton className="h-48 rounded-2xl" />
          )}

          {error && <p className="rounded-xl border border-bad/40 bg-bad/10 p-3 text-sm text-bad">{error}</p>}
          {stopped && (
            <p className="rounded-xl border border-bad/40 bg-bad/10 p-3 text-sm text-bad">
              The check stopped before it finished, and nothing was changed.{" "}
              <Link href={`/a/${id}`} className="underline">
                Back to the report
              </Link>{" "}
              to approve it again.
            </p>
          )}
          {data && !test && !stopped && (
            <p className="text-sm text-muted">
              This analysis has not been approved yet.{" "}
              <Link href={`/a/${id}`} className="underline">
                Back to the report
              </Link>
            </p>
          )}

          {test && (
            <>
              <Card>
                <SectionTitle hint="The same AI visitors and tasks on each version">Original against the change</SectionTitle>
                <div className="grid gap-3 sm:grid-cols-2">
                  <Arm title="Original page" r={c?.control} winner={false} delay={0} />
                  <Arm title="With the change" r={c?.variant} winner={c?.outcome === "better"} delay={120} />
                </div>
                <p className="mt-3 text-sm">{c ? c.reason : "The AI visitors are browsing both versions…"}</p>
                <p className="mt-2 rounded-lg bg-panel-2 px-3 py-2 text-xs text-muted">
                  <span className="text-foreground">The rule:</span> the change helps if more AI visitors reach their goal with
                  it, or as many do in at least one step fewer on average. AI visitors, small sample: a usability check, not a
                  statistical test of real people.
                </p>
              </Card>

              {test.done && (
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
                      <h2 className="text-base font-semibold">{test.shipped ? "The change is live on the demo store" : "Nothing was changed"}</h2>
                      <p className="mt-1 text-sm text-muted">
                        {test.shipped
                          ? "The Launcher published it through the snippet already on the store, so every visitor now gets it. The store's own files are unchanged."
                          : "Only a change that helps is applied."}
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
              )}

              <Card>
                <SectionTitle hint="Click a dot to see what a visitor saw at that step">What each AI visitor did</SectionTitle>
                <div className="grid gap-4 md:grid-cols-2">
                  <Journeys id={id} title="On the original page" list={test.journeys.control} />
                  <Journeys id={id} title="On the page with the change" list={test.journeys.variant} />
                </div>
              </Card>
            </>
          )}
        </div>

        <ActivityDock lines={feed} running={running} />
      </div>
    </main>
  );
}
