"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { AgentPipeline, Feed, Journey } from "@/components/analysis";
import { ApiError, DEMO_STORE_URL, getAnalysis, startAnalysis, type Analysis, type ArmResult, type Visitor } from "@/lib/api";

function Arm({ title, r, best }: { title: string; r: ArmResult | undefined; best: boolean }) {
  return (
    <div className={`rounded-xl border p-4 ${best ? "border-ok/50 bg-ok/5" : "border-line"}`}>
      <p className="text-xs text-muted">{title}</p>
      {r ? (
        <>
          <p className="mt-1 text-2xl font-semibold tabular-nums">
            {r.succeeded} <span className="text-base font-normal text-muted">of {r.visitors} reached their goal</span>
          </p>
          <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-line">
            <span className="block h-full rounded-full bg-accent" style={{ width: `${r.visitors ? (100 * r.succeeded) / r.visitors : 0}%` }} />
          </div>
          <p className="mt-2 text-xs text-muted">
            {r.avg_steps !== null ? `${r.avg_steps} steps on average for those who did` : "Nobody reached the goal"} ·{" "}
            {r.struggles} struggle{r.struggles === 1 ? "" : "s"} noted
          </p>
        </>
      ) : (
        <p className="mt-1 text-sm text-muted">Visitors are browsing…</p>
      )}
    </div>
  );
}

function Journeys({ id, title, list }: { id: string; title: string; list: Visitor[] }) {
  if (!list.length) return null;
  return (
    <div className="min-w-0">
      <h3 className="mb-2 text-sm font-medium">{title}</h3>
      <div className="space-y-3">
        {list.map((v) => (
          <Journey key={v.id} id={id} v={v} />
        ))}
      </div>
    </div>
  );
}

/** The AI-visitor comparison after a demo analysis is approved. Polls until it is finished. */
export function TestView({ id }: { id: string }) {
  const router = useRouter();
  const [data, setData] = useState<Analysis | null>(null);
  const [error, setError] = useState("");
  const [rerunning, setRerunning] = useState(false);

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

  const test = data?.test;
  const c = test?.comparison;
  // The test's part of the conversation: from the approval on.
  const all = data?.feed ?? [];
  const from = all.findIndex((l) => l.text.startsWith("Approved for an AI comparison"));
  const feed = from >= 0 ? all.slice(from) : [];
  // A comparison that stopped sends the project back to its report, where it can be approved again.
  const stopped = data && !test && data.state === "REPORT_READY" && feed.some((l) => l.text.includes("comparison stopped"));

  return (
    <main className="mx-auto w-full max-w-7xl flex-1 px-4 py-6">
      <header className="flex flex-wrap items-center gap-3">
        <Link href={`/a/${id}`} className="font-mono text-xs uppercase tracking-widest text-muted hover:text-foreground">
          ← Report
        </Link>
        <h1 className="min-w-0 truncate text-lg font-semibold">Checking the change on {data?.url ?? "…"}</h1>
        {test && (
          <span
            className={`rounded-full px-3 py-1 text-xs font-medium ${
              !c ? "bg-accent/15 text-accent" : c.outcome === "better" ? "bg-ok/15 text-ok" : "bg-muted/15 text-muted"
            }`}
          >
            {!c ? "Running" : c.outcome === "better" ? "The change helped" : "The change did not help"}
          </span>
        )}
      </header>

      {error && <p className="mt-3 rounded-lg border border-bad/40 bg-bad/10 p-3 text-sm text-bad">{error}</p>}
      {stopped && (
        <p className="mt-4 rounded-lg border border-bad/40 bg-bad/10 p-3 text-sm text-bad">
          The AI comparison stopped before it finished, and nothing was changed.{" "}
          <Link href={`/a/${id}`} className="underline">
            Back to the report
          </Link>{" "}
          to approve it again.
        </p>
      )}
      {data && !test && !stopped && (
        <p className="mt-4 text-sm text-muted">
          This analysis has not been approved yet.{" "}
          <Link href={`/a/${id}`} className="underline">
            Back to the report
          </Link>
        </p>
      )}

      {test && (
        <>
          <section className="mt-5">
            <AgentPipeline agents={test.steps} />
          </section>

          <div className="mt-6 grid gap-6 lg:grid-cols-[minmax(0,1fr)_340px]">
            <div className="min-w-0 space-y-6">
              <p className="rounded-xl border border-dashed border-line p-3 text-sm text-muted">
                <strong className="text-foreground">AI walkthrough, small sample.</strong> The same AI visitors, with the same
                tasks, browse the original page and the page with the change. They are AI, not real people, and a few of
                them prove nothing statistically: this is a usability check. On a real site, an A/B test with real visitors
                decides.
              </p>

              <section className="rounded-2xl border border-line bg-panel p-5">
                <h2 className="text-sm font-semibold">Original against the change</h2>
                <div className="mt-3 grid gap-3 sm:grid-cols-2">
                  <Arm title="Original page" r={c?.control} best={false} />
                  <Arm title="With the change" r={c?.variant} best={c?.outcome === "better"} />
                </div>
                <p className="mt-3 text-sm">{c ? c.reason : "The AI visitors are browsing both versions…"}</p>
                <p className="mt-1 text-xs text-muted">
                  The rule: the change helps if more AI visitors reach their goal with it, or as many do in at least one
                  step fewer on average.
                </p>
              </section>

              {test.done && (
                <section className={`rounded-2xl border p-5 text-sm ${test.shipped ? "border-ok/40 bg-ok/5" : "border-line bg-panel"}`}>
                  <h2 className="font-semibold">{test.shipped ? "The change is live on the demo store" : "Nothing was changed"}</h2>
                  <p className="mt-1 text-muted">
                    {test.shipped
                      ? "The Launcher published it through the snippet already on the demo store, so every visitor now gets it; the store's own files are unchanged. Analyze the page again to see whether it now scores better."
                      : "Only a change that helps is applied."}
                  </p>
                  {test.lesson && <p className="mt-2">Lesson: {test.lesson}</p>}
                  <div className="mt-3 flex flex-wrap gap-2">
                    <button
                      type="button"
                      onClick={analyzeAgain}
                      disabled={rerunning}
                      className="rounded-xl bg-accent px-4 py-2 font-medium text-white hover:opacity-90 disabled:opacity-60"
                    >
                      {rerunning ? "Starting…" : "Analyze the page again"}
                    </button>
                    {test.shipped && (
                      <a href={DEMO_STORE_URL} target="_blank" rel="noreferrer" className="rounded-xl border border-line px-4 py-2 hover:border-accent">
                        Open the demo store
                      </a>
                    )}
                  </div>
                </section>
              )}

              {(test.journeys.control.length > 0 || test.journeys.variant.length > 0) && (
                <section>
                  <h2 className="mb-2 text-sm font-semibold">What each AI visitor did</h2>
                  <div className="grid gap-4 md:grid-cols-2">
                    <Journeys id={id} title="On the original page" list={test.journeys.control} />
                    <Journeys id={id} title="On the page with the change" list={test.journeys.variant} />
                  </div>
                </section>
              )}
            </div>

            <aside className="min-w-0 lg:sticky lg:top-4 lg:self-start">
              <h2 className="mb-2 text-sm font-semibold">Live from the agents</h2>
              <div className="rounded-2xl border border-line bg-panel p-4">
                {feed.length ? <Feed lines={feed} /> : <p className="text-sm text-muted">Waiting for the first message…</p>}
              </div>
            </aside>
          </div>
        </>
      )}
    </main>
  );
}
