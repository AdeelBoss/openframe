"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";

import {
  FindingCard,
  Ideas,
  JourneyGrid,
  QaHistory,
  ScoreCard,
  Screenshots,
  VariantPreview,
} from "@/components/analysis";
import { BrainIcon, ChevronIcon, GlobeIcon, SearchIcon, ShieldIcon, UsersIcon, WandIcon } from "@/components/icons";
import {
  ActivityDock,
  AreaTabs,
  Card,
  InvestigationHeader,
  Pill,
  SectionTitle,
  Skeleton,
  Storyline,
  TopBar,
  formatDuration,
  useNow,
  type Area,
  type Milestone,
  type Step,
  type Tone,
} from "@/components/investigation";
import { ApiError, approveAnalysis, getAnalysis, startAnalysis, type Agent, type Analysis } from "@/lib/api";

const STATUS: Record<string, [string, Tone]> = {
  STARTING: ["Starting", "accent"],
  CREATED: ["Starting", "accent"],
  SCANNING: ["Scanning the page", "accent"],
  VISITING: ["Visitors browsing", "accent"],
  AUDITING: ["Auditing", "accent"],
  VALIDATING_FINDINGS: ["Verifying evidence", "accent"],
  STRATEGY: ["Choosing the experiment", "accent"],
  BUILDING: ["Building variant", "warn"],
  REVISION: ["Revising variant", "warn"],
  QA: ["QA check", "warn"],
  REPORT_READY: ["Report ready", "ok"],
  NOTHING_TO_TEST: ["Nothing to test", "neutral"],
  FAILED: ["Stopped", "bad"],
  CANCELLED: ["Cancelled", "neutral"],
  COMPARING: ["Checking the change", "warn"],
  SHIPPING: ["Applying the change", "warn"],
  COMPLETED: ["Saving the lesson", "warn"],
  LEARNING_SAVED: ["Change checked", "ok"],
};

const NOW_DOING: Record<string, string> = {
  STARTING: "Starting the agents",
  CREATED: "Starting the agents",
  SCANNING: "The Scout is capturing the page on desktop and mobile",
  VISITING: "Simulated visitors are trying to use the site",
  AUDITING: "The Auditor is looking for what costs conversions",
  VALIDATING_FINDINGS: "The Validator is checking every piece of evidence",
  STRATEGY: "The Strategist is ranking test ideas",
  BUILDING: "The Builder is writing the change as safe page edits",
  REVISION: "QA sent the change back; the Builder is revising it",
  QA: "QA Guard is previewing the change on desktop and mobile",
  COMPARING: "AI visitors are trying the original and the change",
  SHIPPING: "The Launcher is applying the change to the demo store",
  COMPLETED: "The Librarian is saving what was learned",
};

/** Short names for the step chips, in pipeline order. */
const STEP_LABEL: Record<string, string> = {
  scout: "Scout",
  visitor: "Visitors",
  auditor: "Audit",
  validator: "Verify",
  strategist: "Strategy",
  builder: "Build",
  qa_guard: "QA",
};
const AREA_OF_STEP: Record<string, AreaKey> = {
  scout: "journey",
  visitor: "journey",
  auditor: "findings",
  validator: "findings",
  strategist: "findings",
  builder: "experiment",
  qa_guard: "experiment",
};

type AreaKey = "journey" | "findings" | "experiment";

function autoArea(data: Analysis | null): AreaKey {
  const s = data?.state ?? "STARTING";
  if (["STARTING", "CREATED", "SCANNING", "VISITING"].includes(s)) return "journey";
  if (["AUDITING", "VALIDATING_FINDINGS", "STRATEGY", "NOTHING_TO_TEST"].includes(s)) return "findings";
  if (s === "FAILED") return data?.variants?.length ? "experiment" : data?.findings.length ? "findings" : "journey";
  return "experiment";
}

/** A failure reason in plain words, for the most common causes. */
function failureHelp(reason?: string | null): string {
  const r = (reason ?? "").toLowerCase();
  if (r.startsWith("scan failed") && r.includes("blocked")) return "The Scout was not allowed to open this address (private or unsafe addresses are refused).";
  if (r.startsWith("scan failed") && (r.includes("timeout") || r.includes("took longer"))) return "The page took too long to load in the Scout's browser.";
  if (r.startsWith("scan failed")) return "The Scout could not open the page. The site may block automated browsers, or it did not respond normally.";
  if (r.includes("budget")) return "The analysis reached its spending limit before it finished.";
  return "One of the agents could not finish its step. Nothing was changed anywhere.";
}

function siteName(url?: string): string {
  if (!url) return "Website";
  try {
    const host = new URL(url).hostname.replace(/^www\./, "");
    return host === "demo" ? "Northwind Coffee (demo store)" : host;
  } catch {
    return url;
  }
}

function milestoneState(a: Agent | undefined, stopped: boolean): Milestone["state"] {
  if (!a) return "pending";
  if (a.status === "skipped") return stopped ? "pending" : "done"; // never reached is not done
  return a.status === "done" ? "done" : a.status === "working" ? "active" : a.status === "failed" ? "failed" : "pending";
}

function storyFor(data: Analysis | null): Milestone[] {
  const stopped = data?.state === "FAILED" || data?.state === "CANCELLED";
  const agent = (k: string) => data?.agents.find((a) => a.key === k);
  const state = (k: string) => milestoneState(agent(k), stopped);
  const visitors = data?.visitors ?? [];
  const reached = visitors.filter((v) => v.outcome === "succeeded").length;
  const struggles = visitors.reduce((n, v) => n + v.struggles.length, 0);
  const findings = data?.findings ?? [];
  const verified = findings.filter((f) => f.status === "verified").length;
  const chosen = data?.hypotheses?.find((h) => h.status === "chosen") ?? data?.hypotheses?.[0];
  const variants = data?.variants ?? [];
  const last = variants[variants.length - 1];
  const passed = variants.find((v) => v.status === "passed");
  const revisions = variants.filter((v) => v.status === "failed").length;
  const visitorAgent = agent("visitor");
  const findingState = ((): Milestone["state"] => {
    const a = state("auditor");
    const v = state("validator");
    if (a === "failed" || v === "failed") return "failed";
    if (a === "active" || v === "active") return "active";
    if (a === "done" && v === "done") return "done";
    return a === "done" && !stopped ? "active" : "pending";
  })();
  return [
    {
      key: "scan",
      title: "Website analyzed",
      detail: data?.screenshots.length ? "The Scout captured the page on desktop and mobile" : "The Scout opens the page in an isolated browser",
      state: state("scout"),
      icon: <GlobeIcon />,
      area: "journey",
    },
    {
      key: "visit",
      title: "Visitors tried to achieve their goals",
      detail:
        visitorAgent?.status === "skipped" && !stopped
          ? "Skipped for this analysis"
          : visitors.length
            ? `${visitors.length} visitors: ${reached} reached their goal, ${struggles} struggle${struggles === 1 ? "" : "s"} noted`
            : "AI visitors browse the site with real tasks, read-only",
      state: visitorAgent?.status === "skipped" && !stopped ? "done" : state("visitor"),
      icon: <UsersIcon />,
      area: "journey",
    },
    {
      key: "find",
      title: "Problems discovered",
      detail: findings.length ? `${verified} verified of ${findings.length} proposed; each checked against the page` : "Evidence-backed conversion findings",
      state: findingState,
      icon: <SearchIcon />,
      area: "findings",
    },
    {
      key: "plan",
      title: "Best experiment selected",
      detail: chosen ? chosen.statement : "The Strategist ranks ideas by impact, confidence and ease",
      state: state("strategist"),
      icon: <BrainIcon />,
      area: "findings",
    },
    {
      key: "build",
      title: "Website change created",
      detail: last ? last.summary || `${last.changes.length} change(s)` : "Original and AI variant, side by side",
      state: state("builder"),
      icon: <WandIcon />,
      area: "experiment",
    },
    {
      key: "qa",
      title: "QA challenges and validates the change",
      detail: passed
        ? `Passed on desktop and mobile${revisions ? ` after ${revisions} revision${revisions === 1 ? "" : "s"}` : ""}`
        : last?.status === "failed"
          ? `Sent back: ${last.qa_reasons[0] ?? "see the QA history"}`
          : "Revisions are visible and explained",
      state: state("qa_guard"),
      icon: <ShieldIcon />,
      area: "experiment",
    },
  ];
}

// ---- the experiment's next step -----------------------------------------------------------------

function NextStep({ data }: { data: Analysis }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  if (data.test) {
    return (
      <Card className="of-fade-up border-accent/40 bg-accent/5">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-sm font-semibold">{data.test.done ? "The change was checked" : "The change is being checked"}</h2>
          <Pill tone={data.test.shipped ? "ok" : data.test.done ? "neutral" : "accent"} live={!data.test.done}>
            {data.test.shipped ? "Live on the demo store" : data.test.done ? "Not applied" : "In progress"}
          </Pill>
        </div>
        <p className="mt-1 text-sm text-muted">
          {data.test.shipped
            ? "It helped the AI visitors and now reaches every visitor through the snippet. Analyze the page again to see the new score."
            : data.test.done
              ? "See what the AI visitors did and what was learned."
              : "AI visitors are trying the same tasks on the original page and on the page with the change."}
        </p>
        <Link href={`/a/${data.id}/test`} className="mt-3 inline-flex items-center gap-1 rounded-xl bg-accent px-4 py-2 text-sm font-medium text-white hover:opacity-90">
          {data.test.done ? "See the result" : "Follow the check"}
          <ChevronIcon />
        </Link>
      </Card>
    );
  }
  if (data.state !== "REPORT_READY" || !data.approval) return null;
  if (!data.approval.allowed) {
    return (
      <Card>
        <h2 className="text-sm font-semibold">Analysis only</h2>
        <p className="mt-1 text-sm text-muted">{data.approval.reason}</p>
      </Card>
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
    <Card className="of-fade-up relative overflow-hidden border-accent/50 bg-gradient-to-br from-accent/15 to-transparent">
      <h2 className="text-base font-semibold">Approve this change?</h2>
      <p className="mt-1 max-w-2xl text-sm text-muted">
        AI visitors first try the same tasks on the original page and on the page with the change. If it helps them, it is
        applied to the demo store through its snippet, and a new analysis shows whether the page scores better. Only the
        demo store can be changed.
      </p>
      <button
        type="button"
        onClick={approve}
        disabled={busy}
        className="mt-4 rounded-xl bg-accent px-5 py-2.5 text-sm font-semibold text-white shadow-lg shadow-accent/20 transition hover:-translate-y-0.5 hover:opacity-95 disabled:opacity-60"
      >
        {busy ? "Approving…" : "Approve and check it"}
      </button>
      {error && <p className="mt-2 text-sm text-bad">{error}</p>}
    </Card>
  );
}

function Waiting({ title, children, rows = 2 }: { title: string; children: ReactNode; rows?: number }) {
  return (
    <Card>
      <SectionTitle>{title}</SectionTitle>
      <p className="text-sm text-muted">{children}</p>
      <div className="mt-4 space-y-2">
        {Array.from({ length: rows }, (_, i) => (
          <Skeleton key={i} className="h-16" />
        ))}
      </div>
    </Card>
  );
}

// ---- the three areas ------------------------------------------------------------------------------

function JourneyArea({ data }: { data: Analysis }) {
  const agent = (k: string) => data.agents.find((a) => a.key === k);
  const visitors = data.visitors ?? [];
  const reached = visitors.filter((v) => v.outcome === "succeeded").length;
  const struggles = visitors.reduce((n, v) => n + v.struggles.length, 0);
  return (
    <div className="space-y-4">
      {data.screenshots.length ? (
        <Card>
          <SectionTitle hint="Captured in an isolated browser that refuses private addresses">What the Scout saw</SectionTitle>
          <Screenshots analysis={data} />
        </Card>
      ) : (
        <Waiting title="What the Scout saw">The Scout is opening the page on desktop and mobile…</Waiting>
      )}
      {visitors.length ? (
        <Card>
          <SectionTitle hint="AI visitors, read-only: they browse and type, but never submit a form">Visitor journeys</SectionTitle>
          <div className="mb-3 flex flex-wrap gap-2">
            <Pill tone="neutral">{visitors.length} visitors</Pill>
            <Pill tone={reached ? "ok" : "bad"}>{reached} reached their goal</Pill>
            <Pill tone={struggles ? "bad" : "ok"}>
              {struggles} struggle{struggles === 1 ? "" : "s"}
            </Pill>
          </div>
          <JourneyGrid id={data.id} visitors={visitors} />
          <p className="mt-3 text-xs text-muted">Struggles become evidence the Auditor can cite. A simulation, not real user data.</p>
        </Card>
      ) : agent("visitor")?.status === "skipped" ? (
        <Card>
          <SectionTitle>Visitor journeys</SectionTitle>
          <p className="text-sm text-muted">Simulated visitors were not part of this analysis.</p>
        </Card>
      ) : (
        <Waiting title="Visitor journeys" rows={3}>
          Three AI visitors with different goals will try to use the site, one step at a time.
        </Waiting>
      )}
    </div>
  );
}

function FindingsArea({ data }: { data: Analysis }) {
  const findings = data.findings;
  const verified = findings.filter((f) => f.status === "verified");
  const others = findings.filter((f) => f.status !== "verified");
  return (
    <div className="space-y-4">
      {data.score ? <ScoreCard score={data.score} previous={data.done ? data.previous_score : null} /> : null}
      {findings.length ? (
        <Card>
          <SectionTitle hint={`${verified.length} verified of ${findings.length}: the Validator checks each against the page`}>Verified findings</SectionTitle>
          <div className="space-y-3">
            {verified.map((f, i) => (
              <FindingCard key={f.id} f={f} index={i} />
            ))}
            {!verified.length && <p className="text-sm text-muted">No finding is verified yet.</p>}
            {others.length > 0 && (
              <details className="group rounded-xl border border-dashed border-line p-3" open={!data.done}>
                <summary className="flex cursor-pointer list-none items-center gap-1 text-sm text-muted hover:text-foreground">
                  <ChevronIcon className="transition group-open:rotate-90" />
                  Not verified ({others.length}): what the Validator caught
                </summary>
                <div className="mt-3 space-y-3">
                  {others.map((f, i) => (
                    <FindingCard key={f.id} f={f} index={i} />
                  ))}
                </div>
              </details>
            )}
          </div>
        </Card>
      ) : (
        <Waiting title="Findings" rows={3}>
          The Auditor will propose what may cost conversions; the Validator checks every claim against the page.
        </Waiting>
      )}
      {data.hypotheses && data.hypotheses.length > 0 && (
        <Card>
          <SectionTitle hint="Ranked by impact × confidence × ease">Test ideas</SectionTitle>
          <Ideas ideas={data.hypotheses} />
        </Card>
      )}
    </div>
  );
}

function ExperimentArea({ data }: { data: Analysis }) {
  const chosen = data.hypotheses?.find((h) => h.status === "chosen");
  const variants = data.variants ?? [];
  const builder = data.agents.find((a) => a.key === "builder");
  const backing = data.findings.filter((f) => chosen?.finding_ids.includes(f.id));
  return (
    <div className="space-y-4">
      {chosen && (
        <Card className="of-fade-up">
          <SectionTitle hint="Why the Strategist picked it">The experiment</SectionTitle>
          <p className="text-base font-medium">{chosen.statement}</p>
          <div className="mt-2 flex flex-wrap gap-2 text-xs">
            <Pill tone="accent">Impact {chosen.ice.impact}/10</Pill>
            <Pill tone="accent">Confidence {chosen.ice.confidence}/10</Pill>
            <Pill tone="accent">Ease {chosen.ice.ease}/10</Pill>
          </div>
          {backing.length > 0 && (
            <ul className="mt-3 space-y-1">
              {backing.map((f) => (
                <li key={f.id} className="flex gap-2 text-xs text-muted">
                  <ShieldIcon width={13} height={13} className="mt-0.5 shrink-0 text-ok" />
                  <span>
                    <span className="font-mono">{f.id}</span> {f.observation}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Card>
      )}
      {variants.length ? (
        <>
          <VariantPreview id={data.id} variants={variants} />
          <QaHistory variants={variants} />
        </>
      ) : builder?.status === "working" ? (
        <Waiting title="Original vs. variant">The Builder is writing the change as safe, validated page edits…</Waiting>
      ) : (
        <Card>
          <SectionTitle>Original vs. variant</SectionTitle>
          <p className="text-sm text-muted">
            {data.done
              ? "No variant was built for this analysis."
              : "Once an idea is chosen, the Builder writes it and QA Guard previews it on desktop and mobile."}
          </p>
        </Card>
      )}
      <NextStep data={data} />
    </div>
  );
}

// ---- the page -----------------------------------------------------------------------------------

/** The live analysis screen. Polls the API until the analysis is done. */
export function AnalysisView({ id }: { id: string }) {
  const router = useRouter();
  const [data, setData] = useState<Analysis | null>(null);
  const [error, setError] = useState("");
  const [picked, setPicked] = useState<AreaKey | null>(null);
  const [rerunning, setRerunning] = useState(false);
  const running = !data?.done;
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

  const area: AreaKey = picked ?? autoArea(data);
  const stopped = data?.state === "FAILED" || data?.state === "CANCELLED";
  const [statusLabel, statusTone] = STATUS[data?.state ?? "STARTING"] ?? [data?.state ?? "", "neutral"];
  const steps: Step[] = (data?.agents ?? []).map((a) => ({
    key: a.key,
    label: STEP_LABEL[a.key] ?? a.name,
    status: a.status,
    detail: a.detail,
    role: a.role,
  }));
  const feed = data?.feed ?? [];
  const startedAt = data?.created_at ? new Date(data.created_at) : null;
  const endedAt = data?.done && feed.length ? new Date(feed[feed.length - 1].time).getTime() : now;
  const duration = startedAt && endedAt ? formatDuration(endedAt - startedAt.getTime()) : null;
  const verified = (data?.findings ?? []).filter((f) => f.status === "verified").length;
  const doneNote =
    data?.state === "FAILED"
      ? `Stopped: ${data.failure_reason ?? "see the activity"}`
      : `Analysis completed · ${verified} verified finding${verified === 1 ? "" : "s"}` +
        (data?.test ? (data.test.done ? " · change checked" : " · 1 change check in progress") : "");
  const progressNote = data?.done ? doneNote : NOW_DOING[data?.state ?? "STARTING"] ?? statusLabel;

  const visitors = data?.visitors ?? [];
  const areas: Area[] = [
    {
      key: "journey",
      number: "01",
      title: "Journey",
      blurb: "What visitors did and where they struggled",
      badge: visitors.length ? `${visitors.length} visitors` : undefined,
      live: ["SCANNING", "VISITING"].includes(data?.state ?? ""),
    },
    {
      key: "findings",
      number: "02",
      title: "Findings",
      blurb: "What AI discovered and why",
      badge: data?.findings.length ? `${verified} verified` : undefined,
      live: ["AUDITING", "VALIDATING_FINDINGS", "STRATEGY"].includes(data?.state ?? ""),
    },
    {
      key: "experiment",
      number: "03",
      title: "Experiment",
      blurb: "What AI changed and QA checked",
      badge: data?.variants?.length ? `rev ${data.variants[data.variants.length - 1].revision}` : undefined,
      live: ["BUILDING", "REVISION", "QA", "COMPARING", "SHIPPING"].includes(data?.state ?? ""),
    },
  ];

  return (
    <main className="mx-auto w-full max-w-[1400px] flex-1 px-4 py-5">
      <TopBar back={{ href: "/", label: "OpenFrame" }} />

      <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_380px]">
        <div className="min-w-0 space-y-5">
          {data ? (
            <InvestigationHeader
              kicker="OpenFrame / Investigation"
              title={`${siteName(data.url)} — Website audit`}
              subtitle={
                <>
                  {data.url}
                  {startedAt ? ` · Started ${startedAt.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}` : ""}
                  {data.goal ? ` · Goal: ${data.goal}` : ""}
                </>
              }
              status={{ label: statusLabel, tone: statusTone }}
              steps={steps}
              progressNote={progressNote}
              running={running}
              stopped={stopped}
              onStep={(k) => AREA_OF_STEP[k] && setPicked(AREA_OF_STEP[k])}
              meta={
                <>
                  {duration && <span className="font-mono tabular-nums">{duration}</span>}
                  {data.cost_usd !== undefined && <span className="font-mono tabular-nums">${data.cost_usd.toFixed(4)}</span>}
                  {data.done && data.url && (
                    <button type="button" onClick={runAgain} disabled={rerunning} className="text-accent hover:underline disabled:opacity-60">
                      {rerunning ? "Starting…" : "Run again"}
                    </button>
                  )}
                </>
              }
            />
          ) : (
            <Skeleton className="h-56 rounded-2xl" />
          )}

          {error && <p className="rounded-xl border border-bad/40 bg-bad/10 p-3 text-sm text-bad">{error}</p>}

          {data?.state === "FAILED" && (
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

          {data && <Storyline items={storyFor(data)} onPick={(a) => setPicked(a as AreaKey)} />}

          <AreaTabs areas={areas} active={area} onPick={(k) => setPicked(k as AreaKey)} />

          {data && (
            <div key={area} className="of-fade-up">
              {area === "journey" && <JourneyArea data={data} />}
              {area === "findings" && <FindingsArea data={data} />}
              {area === "experiment" && <ExperimentArea data={data} />}
            </div>
          )}

          {data && (
            <details className="group rounded-2xl border border-line bg-panel p-4">
              <summary className="flex cursor-pointer list-none items-center gap-1 text-sm font-medium text-muted hover:text-foreground">
                <ChevronIcon className="transition group-open:rotate-90" />
                Technical details
              </summary>
              <div className="mt-3 grid gap-4 text-xs md:grid-cols-2">
                <div>
                  <p className="mb-1 font-medium text-foreground">Agents</p>
                  <ul className="space-y-1">
                    {data.agents.map((a) => (
                      <li key={a.key} className="text-muted">
                        <span className="text-foreground">{a.name}</span> · {a.status}
                        {a.detail ? ` · ${a.detail}` : ""} · <span className="italic">{a.role}</span>
                      </li>
                    ))}
                  </ul>
                  {data.metrics && Object.keys(data.metrics).length > 0 && (
                    <>
                      <p className="mb-1 mt-3 font-medium text-foreground">Measured by the Scout</p>
                      <ul className="grid grid-cols-2 gap-x-3 gap-y-0.5 font-mono text-muted">
                        {Object.entries(data.metrics).map(([k, v]) => (
                          <li key={k} className="truncate">
                            {k}: {v}
                          </li>
                        ))}
                      </ul>
                    </>
                  )}
                </div>
                <div>
                  <p className="mb-1 font-medium text-foreground">Message log ({feed.length})</p>
                  <ol className="max-h-72 space-y-1 overflow-y-auto font-mono text-[11px] text-muted">
                    {feed.map((l, i) => (
                      <li key={i}>
                        {new Date(l.time).toLocaleTimeString()} {l.agent} {l.type}: {l.text}
                      </li>
                    ))}
                  </ol>
                </div>
              </div>
            </details>
          )}
        </div>

        <ActivityDock lines={feed} running={running} />
      </div>
    </main>
  );
}
