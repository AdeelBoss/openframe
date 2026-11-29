"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { AgentPipeline, Feed, FindingCard, Ideas, ScoreCard, Screenshots, VariantPreview, VisitorJourneys } from "@/components/analysis";
import { ApiError, approveAnalysis, getAnalysis, startAnalysis, type Analysis } from "@/lib/api";

const STATE_TEXT: Record<string, string> = {
  STARTING: "Starting the agents…",
  CREATED: "Starting the agents…",
  SCANNING: "The Scout is capturing the page",
  VISITING: "Simulated visitors are trying to use the site",
  AUDITING: "The Auditor is reviewing the page",
  VALIDATING_FINDINGS: "The Validator is checking the evidence",
  STRATEGY: "The Strategist is ranking test ideas",
  BUILDING: "The Builder is writing the change",
  REVISION: "QA sent the change back; the Builder is revising it",
  QA: "QA Guard is previewing the change on desktop and mobile",
  REPORT_READY: "Report ready",
  NOTHING_TO_TEST: "Done: nothing worth testing was confirmed",
  FAILED: "The analysis stopped",
  CANCELLED: "Cancelled",
  COMPARING: "AI visitors are trying both versions",
  SHIPPING: "Applying the change to the demo store",
  COMPLETED: "Saving the lesson",
  LEARNING_SAVED: "Test finished",
};

/** What can happen after the report: approve (demo store), follow the test, or why neither applies. */
function NextStep({ data }: { data: Analysis }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  if (data.test) {
    return (
      <section className="rounded-2xl border border-accent/40 bg-accent/5 p-5 text-sm">
        <h2 className="font-semibold">{data.test.done ? "The change was tested" : "The change is being tested"}</h2>
        <p className="mt-1 text-muted">
          {data.test.shipped
            ? "It helped the AI visitors and is now live on the demo store. Run the analysis again to see the new score."
            : data.test.done
              ? "See the result and what was learned."
              : "AI visitors are trying the same tasks on the original page and on the page with the change."}
        </p>
        <Link href={`/a/${data.id}/test`} className="mt-3 inline-block rounded-xl bg-accent px-4 py-2 font-medium text-white hover:opacity-90">
          {data.test.done ? "See the test result" : "Follow the test"}
        </Link>
      </section>
    );
  }
  if (data.state !== "REPORT_READY" || !data.approval) return null;
  if (!data.approval.allowed) {
    return (
      <section className="rounded-2xl border border-line bg-panel p-5 text-sm">
        <h2 className="font-semibold">Analysis only</h2>
        <p className="mt-1 text-muted">{data.approval.reason}</p>
      </section>
    );
  }
  async function approve() {
    setBusy(true);
    setError("");
    try {
      await approveAnalysis(data.id);
      router.push(`/a/${data.id}/test`);
    } catch (e) {
      setError((e as ApiError).message);
      setBusy(false);
    }
  }
  return (
    <section className="rounded-2xl border border-accent/40 bg-accent/5 p-5 text-sm">
      <h2 className="font-semibold">Approve this change?</h2>
      <p className="mt-1 text-muted">
        OpenFrame checks it first: AI visitors try the same tasks on the original page and on the page with the change. If
        the change helps them, it is applied to the demo store, and a new analysis shows whether the page scores better.
        Only the demo store can be changed.
      </p>
      <button
        type="button"
        onClick={approve}
        disabled={busy}
        className="mt-3 rounded-xl bg-accent px-4 py-2 font-medium text-white hover:opacity-90 disabled:opacity-60"
      >
        {busy ? "Approving…" : "Approve and test"}
      </button>
      {error && <p className="mt-2 text-bad">{error}</p>}
    </section>
  );
}

/** The live analysis screen. Polls the API until the analysis is done. */
export function AnalysisView({ id }: { id: string }) {
  const router = useRouter();
  const [data, setData] = useState<Analysis | null>(null);
  const [error, setError] = useState("");
  const started = useRef<number | null>(null);
  const [elapsed, setElapsed] = useState(0);
  const [rerunning, setRerunning] = useState(false);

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

  useEffect(() => {
    let stop = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const next = await getAnalysis(id);
        if (stop) return;
        setData(next);
        setError("");
        if (!next.done) timer = setTimeout(poll, 1500);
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

  useEffect(() => {
    if (data?.done) return;
    const t = setInterval(() => {
      started.current ??= Date.now();
      setElapsed(Math.round((Date.now() - started.current) / 1000));
    }, 1000);
    return () => clearInterval(t);
  }, [data?.done]);

  const findings = data?.findings ?? [];
  const verified = findings.filter((f) => f.status === "verified");
  const others = findings.filter((f) => f.status !== "verified");

  return (
    <main className="mx-auto w-full max-w-7xl flex-1 px-4 py-6">
      <header className="flex flex-wrap items-center gap-3">
        <Link href="/" className="font-mono text-xs uppercase tracking-widest text-muted hover:text-foreground">
          ← OpenFrame
        </Link>
        <h1 className="min-w-0 truncate text-lg font-semibold">{data?.url ?? "Analysis"}</h1>
        <span
          className={`rounded-full px-3 py-1 text-xs font-medium ${
            data?.state === "FAILED" ? "bg-bad/15 text-bad" : data?.done ? "bg-ok/15 text-ok" : "bg-accent/15 text-accent"
          }`}
        >
          {STATE_TEXT[data?.state ?? "STARTING"] ?? data?.state}
        </span>
        {!data?.done && <span className="font-mono text-xs text-muted">{elapsed}s</span>}
        {data?.done && data.created_at && (
          <span className="text-xs text-muted">Analyzed {new Date(data.created_at).toLocaleString()}</span>
        )}
        {data?.cost_usd !== undefined && <span className="ml-auto text-xs text-muted">Model cost ≈ ${data.cost_usd.toFixed(4)}</span>}
        {data?.done && data.url && (
          <button
            type="button"
            onClick={runAgain}
            disabled={rerunning}
            title="Start a new analysis of this page. Uses another run from your hourly limit."
            className="rounded-full border border-line px-3 py-1 text-xs hover:border-accent hover:text-foreground disabled:opacity-60"
          >
            {rerunning ? "Starting…" : "Run again"}
          </button>
        )}
      </header>

      {error && <p className="mt-3 rounded-lg border border-bad/40 bg-bad/10 p-3 text-sm text-bad">{error}</p>}
      {data?.failure_reason && (
        <p className="mt-3 rounded-lg border border-bad/40 bg-bad/10 p-3 text-sm text-bad">Reason: {data.failure_reason}</p>
      )}

      <section className="mt-5">{data && <AgentPipeline agents={data.agents} />}</section>

      <div className="mt-6 grid gap-6 lg:grid-cols-[minmax(0,1fr)_340px]">
        <div className="min-w-0 space-y-6">
          {data && data.screenshots.length > 0 && (
            <section>
              <h2 className="mb-2 text-sm font-semibold">What the Scout saw</h2>
              <Screenshots analysis={data} />
            </section>
          )}

          {data?.visitors && data.visitors.length > 0 && <VisitorJourneys id={id} visitors={data.visitors} />}

          {data?.score && <ScoreCard score={data.score} previous={data.done ? data.previous_score : null} />}

          {findings.length > 0 && (
            <section>
              <h2 className="mb-2 text-sm font-semibold">
                Findings <span className="font-normal text-muted">({verified.length} verified of {findings.length})</span>
              </h2>
              <div className="space-y-3">
                {verified.map((f) => (
                  <FindingCard key={f.id} f={f} />
                ))}
                {others.length > 0 && (
                  <details className="rounded-xl border border-dashed border-line p-3" open={!data?.done}>
                    <summary className="cursor-pointer text-sm text-muted">Not verified ({others.length}): shown so you can see what the Validator caught</summary>
                    <div className="mt-3 space-y-3">
                      {others.map((f) => (
                        <FindingCard key={f.id} f={f} />
                      ))}
                    </div>
                  </details>
                )}
              </div>
            </section>
          )}

          {data?.hypotheses && data.hypotheses.length > 0 && (
            <section>
              <h2 className="mb-2 text-sm font-semibold">Test ideas, ranked</h2>
              <Ideas ideas={data.hypotheses} />
            </section>
          )}

          {data?.variants && data.variants.length > 0 && <VariantPreview id={id} variants={data.variants} />}

          {data && <NextStep data={data} />}
        </div>

        <aside className="min-w-0 lg:sticky lg:top-4 lg:self-start">
          <h2 className="mb-2 text-sm font-semibold">Live from the agents</h2>
          <div className="rounded-2xl border border-line bg-panel p-4">
            {data?.feed.length ? <Feed lines={data.feed} /> : <p className="text-sm text-muted">Waiting for the first message…</p>}
          </div>
        </aside>
      </div>
    </main>
  );
}
