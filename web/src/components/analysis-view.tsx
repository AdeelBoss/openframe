"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";

import { FixStudio, OwnershipNote, ReportStrip, ScorePayoff } from "@/components/fix-studio";
import { ChevronIcon } from "@/components/icons";
import { LiveLogs } from "@/components/logs";
import { Card, Pill, Skeleton, TopBar, formatDuration, useNow, type Tone } from "@/components/investigation";
import { LiveStage, StepBar, TeamChat, TeamRoster, type PlainStep, type StepState } from "@/components/mission";
import { ApiError, getAnalysis, isDemoUrl, startAnalysis, type Agent, type Analysis } from "@/lib/api";

const STATUS: Record<string, [string, Tone]> = {
  STARTING: ["Starting", "accent"],
  CREATED: ["Starting", "accent"],
  SCANNING: ["Looking at the page", "accent"],
  VISITING: ["Shoppers browsing", "accent"],
  AUDITING: ["Finding problems", "accent"],
  VALIDATING_FINDINGS: ["Checking the proof", "accent"],
  STRATEGY: ["Choosing a fix", "accent"],
  BUILDING: ["Building a fix", "warn"],
  REVISION: ["Revising the fix", "warn"],
  QA: ["Checking the fix", "warn"],
  REPORT_READY: ["Your turn", "ok"],
  NOTHING_TO_TEST: ["Nothing to fix", "neutral"],
  FAILED: ["Stopped", "bad"],
  CANCELLED: ["Cancelled", "neutral"],
  COMPARING: ["Testing the fix", "warn"],
  SHIPPING: ["Applying the fix", "warn"],
  COMPLETED: ["Saving the lesson", "warn"],
  LEARNING_SAVED: ["Done", "ok"],
};

const NOW_DOING: Record<string, string> = {
  STARTING: "Starting the team",
  CREATED: "Starting the team",
  SCANNING: "The Scout is opening the page on desktop and phone",
  VISITING: "AI shoppers are trying to use the site",
  AUDITING: "The Auditor is looking for what may cost sales",
  VALIDATING_FINDINGS: "The Validator is checking every claim against the real page",
  STRATEGY: "The Strategist is choosing the fix most worth trying",
  BUILDING: "The Builder is writing the fix as safe page edits",
  REVISION: "QA sent the fix back; the Builder is revising it",
  QA: "QA Guard is checking the fix on desktop and phone",
};

const asStep = (a?: Agent): StepState =>
  !a
    ? "pending"
    : a.status === "done"
      ? "done"
      : a.status === "working"
        ? "active"
        : a.status === "failed"
          ? "failed"
          : a.status === "skipped"
            ? "skipped"
            : "pending";

function plainSteps(data: Analysis | null, studio: boolean): PlainStep[] {
  const agent = (k: string) => data?.agents.find((a) => a.key === k);
  const design = ["strategist", "builder", "qa_guard"].map((k) => asStep(agent(k)));
  const designState: StepState = studio
    ? data?.test
      ? "done"
      : "active"
    : design.includes("failed")
      ? "failed"
      : design.includes("active")
        ? "active"
        : design.every((s) => s === "done")
          ? "done"
          : "pending";
  return [
    { label: "Look at the page", state: asStep(agent("scout")) },
    { label: "Shoppers try it", state: asStep(agent("visitor")) },
    { label: "Find problems", state: asStep(agent("auditor")) },
    { label: "Check the proof", state: asStep(agent("validator")) },
    { label: studio ? "Choose the fix" : "Design a fix", state: designState },
    { label: "Test the fix", state: data?.test ? (data.test.done ? "done" : "active") : "pending" },
  ];
}

function siteName(url?: string): string {
  if (!url) return "Website";
  try {
    const host = new URL(url).hostname.replace(/^www\./, "");
    return isDemoUrl(url) ? "Northwind Coffee (demo store)" : host;
  } catch {
    return url;
  }
}

function failureHelp(reason?: string | null): string {
  const r = (reason ?? "").toLowerCase();
  if (r.startsWith("scan failed") && r.includes("blocked"))
    return "The Scout was not allowed to open this address (private or unsafe addresses are refused).";
  if (r.startsWith("scan failed") && (r.includes("timeout") || r.includes("took longer")))
    return "The page took too long to load in the Scout's browser.";
  if (r.startsWith("scan failed"))
    return "The Scout could not open the page. The site may block automated browsers, or it did not respond normally.";
  if (r.includes("budget")) return "The analysis reached its spending limit before it finished.";
  return "One of the agents could not finish its step. Nothing was changed anywhere.";
}

function Header({ data, meta }: { data: Analysis; meta: ReactNode }) {
  const [label, tone] = STATUS[data.state] ?? [data.state, "neutral" as Tone];
  return (
    <header className="of-fade-up flex flex-wrap items-center gap-x-4 gap-y-2">
      <div className="min-w-0">
        <h1 className="text-xl font-semibold tracking-tight sm:text-2xl">{siteName(data.url)}</h1>
        <p className="truncate text-sm text-muted">
          {data.url}
          {data.goal ? ` · Goal: ${data.goal}` : ""}
        </p>
      </div>
      <span className="flex-1" />
      <div className="flex flex-wrap items-center gap-3 text-xs text-muted">{meta}</div>
      <Pill tone={tone} live={!data.done}>
        {label}
      </Pill>
    </header>
  );
}

/** The live analysis screen: mission control while the team works, then the fix studio. */
export function AnalysisView({ id }: { id: string }) {
  const router = useRouter();
  const [data, setData] = useState<Analysis | null>(null);
  const [error, setError] = useState("");
  const [rerunning, setRerunning] = useState(false);
  const [tick, setTick] = useState(0); // bumping it restarts polling (after you ask for a fix)
  const now = useNow(!data?.done);

  useEffect(() => {
    let stop = false;
    let timer: ReturnType<typeof setTimeout>;
    let quiet = 0; // after an action, keep polling a little while even if the analysis still looks done
    async function poll() {
      try {
        const next = await getAnalysis(id);
        if (stop) return;
        setData(next);
        setError("");
        quiet = next.done ? quiet + 1 : 0;
        if (!next.done || (tick > 0 && quiet < 4)) timer = setTimeout(poll, 1500);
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
  }, [id, router, tick]);

  async function runAgain() {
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

  if (!data) {
    return (
      <main className="mx-auto w-full max-w-[1480px] flex-1 px-4 py-5">
        <TopBar back={{ href: "/", label: "OpenFrame" }} />
        {error ? (
          <p className="rounded-xl border border-bad/40 bg-bad/10 p-3 text-sm text-bad">{error}</p>
        ) : (
          <Skeleton className="h-[70vh] rounded-2xl" />
        )}
      </main>
    );
  }

  // After the first report the screen stays the fix studio, also while a fix you asked for is built.
  const reported =
    data.state === "REPORT_READY" ||
    data.feed.some((l) => l.type === "decision.recorded" && l.text.startsWith("Report ready"));
  const studio = reported && !data.test && !["FAILED", "CANCELLED"].includes(data.state);
  const feed = data.feed;
  const started = data.created_at ? new Date(data.created_at).getTime() : null;
  const ended = data.done && feed.length ? new Date(feed[feed.length - 1].time).getTime() : now;
  const working = data.agents.find((a) => a.status === "working");
  const meta = (
    <>
      {started && ended && <span className="font-mono tabular-nums">{formatDuration(ended - started)}</span>}
      {data.cost_usd !== undefined && <span className="font-mono tabular-nums">${data.cost_usd.toFixed(3)}</span>}
      <LiveLogs data={data} running={!data.done || ["BUILDING", "REVISION", "QA"].includes(data.state)} />
      {data.done && (
        <button type="button" onClick={runAgain} disabled={rerunning} className="text-accent hover:underline disabled:opacity-60">
          {rerunning ? "Starting…" : "Run again"}
        </button>
      )}
    </>
  );

  return (
    <main className="mx-auto w-full max-w-[1480px] flex-1 space-y-5 px-4 py-5">
      <TopBar back={{ href: "/", label: "OpenFrame" }} />
      <Header data={data} meta={meta} />
      {error && <p className="rounded-xl border border-bad/40 bg-bad/10 p-3 text-sm text-bad">{error}</p>}

      {studio ? (
        <>
          <StepBar
            steps={plainSteps(data, true)}
            now={
              ["BUILDING", "REVISION", "QA"].includes(data.state) ? (
                <>
                  <strong className="text-foreground">Working on the fix you asked for:</strong> {NOW_DOING[data.state]}
                </>
              ) : (
                <>
                  <strong className="text-foreground">Your turn:</strong> pick a fix, adjust it if you like, then approve it
                  for a test
                </>
              )
            }
          />
          <ScorePayoff data={data} />
          <OwnershipNote data={data} />
          <ReportStrip data={data} />
          <FixStudio data={data} onChange={() => setTick((t) => t + 1)} />
        </>
      ) : data.test ? (
        <>
          <StepBar
            steps={plainSteps(data, true)}
            now={
              <strong className="text-foreground">
                {data.test.done ? "The fix was tested with AI shoppers" : "The fix is being tested with AI shoppers"}
              </strong>
            }
          />
          <Card className="of-fade-up border-accent/40 bg-accent/5">
            <h2 className="text-base font-semibold">{data.test.done ? "The test is finished" : "The fix is being tested"}</h2>
            <p className="mt-1 text-sm text-muted">
              {data.test.shipped
                ? "It helped the AI shoppers and is now live on the demo store. Run the analysis again to see the new score."
                : data.test.done
                  ? "See what the shoppers did on each version and what was learned."
                  : "The same AI shoppers try the original page and the page with the fix."}
            </p>
            <Link
              href={`/a/${data.id}/test`}
              className="mt-3 inline-flex items-center gap-1 rounded-xl bg-accent px-4 py-2 text-sm font-semibold text-white hover:opacity-90"
            >
              {data.test.done ? "See the result" : "Watch the test"}
              <ChevronIcon />
            </Link>
          </Card>
          <ReportStrip data={data} />
        </>
      ) : data.state === "NOTHING_TO_TEST" ? (
        <>
          <StepBar
            steps={plainSteps(data, false)}
            now={<strong className="text-foreground">Done: no problem was strong enough to build a fix for</strong>}
          />
          <ScorePayoff data={data} />
          <ReportStrip data={data} startOpen />
        </>
      ) : (
        <>
          {data.state === "FAILED" && (
            <Card className="of-fade-up border-bad/40 bg-gradient-to-br from-bad/10 to-transparent">
              <h2 className="text-base font-semibold">The analysis stopped</h2>
              <p className="mt-1 text-sm text-muted">{failureHelp(data.failure_reason)}</p>
              {data.failure_reason && (
                <details className="group mt-2 text-xs text-muted">
                  <summary className="flex cursor-pointer list-none items-center gap-1 hover:text-foreground">
                    <ChevronIcon className="transition group-open:rotate-90" width={12} height={12} />
                    Technical reason
                  </summary>
                  <p className="mt-1 font-mono">{data.failure_reason}</p>
                </details>
              )}
              <button
                type="button"
                onClick={runAgain}
                disabled={rerunning}
                className="mt-3 rounded-xl bg-accent px-4 py-2 text-sm font-semibold text-white hover:opacity-90 disabled:opacity-60"
              >
                {rerunning ? "Starting…" : "Try again"}
              </button>
            </Card>
          )}
          <StepBar
            steps={plainSteps(data, false)}
            now={
              <>
                {data.previous_score?.change_applied && (
                  <span className="mr-2 rounded-full bg-ok/15 px-2 py-0.5 text-xs font-medium text-ok">Re-checking after your fix</span>
                )}
                <strong className="text-foreground">Now:</strong> {NOW_DOING[data.state] ?? STATUS[data.state]?.[0] ?? data.state}
              </>
            }
          />
          <div className="grid gap-5 lg:grid-cols-[230px_minmax(0,1fr)_360px]">
            <div className="order-2 lg:order-1">
              <TeamRoster agents={data.agents} />
            </div>
            <div className="order-1 min-w-0 lg:order-2">
              <LiveStage data={data} />
            </div>
            <div className="order-3">
              <div className="lg:sticky lg:top-4">
                <TeamChat
                  lines={feed}
                  typing={working ? `${working.name} is working…` : null}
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
