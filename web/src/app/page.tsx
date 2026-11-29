"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { ApiError, getCode, getDemo, resetDemo, setCode, startAnalysis } from "@/lib/api";

const DEMO_URL = "http://demo/";

export default function Home() {
  const router = useRouter();
  const [url, setUrl] = useState("");
  const [goal, setGoal] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  // The access-code dialog: open with the address to analyze once a code is entered ("" = just save it).
  const [asking, setAsking] = useState<string | null>(null);
  const [demoChanged, setDemoChanged] = useState<string[]>([]);

  function refreshDemo() {
    getDemo()
      .then((d) => setDemoChanged(d.changed_pages))
      .catch(() => setDemoChanged([])); // no code yet, or the server has no demo store
  }
  useEffect(refreshDemo, []);

  async function start(target: string) {
    setBusy(true);
    try {
      const { id } = await startAnalysis(target, goal.trim());
      router.push(`/a/${id}`);
    } catch (e) {
      const err = e as ApiError;
      setBusy(false);
      if (err.status === 401) {
        setAsking(target);
        setError("That access code is not valid.");
      } else {
        setError(err.message);
      }
    }
  }

  function analyze(target: string) {
    setError("");
    if (!target.trim()) {
      setError("Paste the address of a page to analyze.");
      return;
    }
    if (!getCode()) {
      setAsking(target.trim());
      return;
    }
    start(target.trim());
  }

  return (
    <main className="flex flex-1 flex-col items-center px-4 py-14 sm:py-20">
      <div className="w-full max-w-2xl">
        <p className="mb-4 text-center font-mono text-xs uppercase tracking-[0.2em] text-accent">OpenFrame · an AI team for your website</p>
        <h1 className="text-center text-3xl font-semibold leading-tight tracking-tight sm:text-5xl" style={{ textWrap: "balance" }}>
          Find out why your website loses customers, and get a fix that&apos;s been checked.
        </h1>
        <p className="mx-auto mt-4 max-w-xl text-center text-base leading-relaxed text-muted" style={{ textWrap: "pretty" }}>
          Paste any web page. Seven AI agents open it, send AI shoppers through it, prove each problem on the real page, and
          build a fix you can preview, adjust and approve. It takes 2 to 4 minutes.
        </p>

        <form
          className="mt-8 flex items-center gap-2 rounded-2xl border border-line bg-panel p-2 shadow-sm focus-within:border-accent"
          onSubmit={(e) => {
            e.preventDefault();
            analyze(url);
          }}
        >
          <label htmlFor="url" className="sr-only">
            Website address
          </label>
          <input
            id="url"
            type="text"
            inputMode="url"
            autoComplete="url"
            placeholder="https://your-site.com/pricing"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            className="min-w-0 flex-1 bg-transparent px-3 py-3 text-base outline-none placeholder:text-muted"
          />
          <button
            type="submit"
            disabled={busy}
            className="rounded-xl bg-accent px-5 py-3 font-medium text-white transition hover:opacity-90 disabled:opacity-60"
          >
            {busy ? "Starting…" : "Analyze"}
          </button>
        </form>

        <div className="mt-3 text-sm">
          <label htmlFor="goal" className="sr-only">
            What should visitors try to do? (optional)
          </label>
          <input
            id="goal"
            type="text"
            maxLength={300}
            placeholder="Optional: a task for the AI shoppers, e.g. find the price of a bag"
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
            className="w-full rounded-xl border border-line bg-panel px-3 py-2 outline-none placeholder:text-muted focus:border-accent"
          />
        </div>

        <div className="mt-4 rounded-2xl border border-line bg-panel/70 p-4 text-sm">
          <p className="font-medium">Any website can be analyzed. Only the demo store can be changed.</p>
          <p className="mt-1 leading-relaxed text-muted">
            On a site you don&apos;t own, the agents find what costs sales and preview fixes, but nothing on that site is ever
            touched: changing a website takes its owner&apos;s permission. To see the whole loop, with a fix tested by AI
            shoppers and applied for real, use our demo coffee store.
          </p>
          <button
            type="button"
            onClick={() => {
              setUrl(DEMO_URL);
              analyze(DEMO_URL);
            }}
            className="mt-3 rounded-xl border border-accent/50 bg-accent/10 px-3.5 py-2 font-medium hover:border-accent hover:bg-accent/20"
          >
            Try the full loop on the demo store
          </button>
        </div>

        {error && asking === null && (
          <p role="alert" className="mt-3 text-sm text-bad">
            {error}
          </p>
        )}

        {demoChanged.length > 0 && (
          <p className="mt-3 text-center text-xs text-muted">
            The demo store&apos;s snippet applies an approved change on {demoChanged.join(", ")}.{" "}
            <button
              type="button"
              onClick={() => resetDemo().then(refreshDemo, (e: ApiError) => setError(e.message))}
              className="underline underline-offset-2 hover:text-foreground"
            >
              Reset it to the original
            </button>
          </p>
        )}

      </div>

      <section className="mt-12 w-full max-w-5xl" aria-label="What we promise">
        <ul className="grid gap-6 text-sm sm:grid-cols-3">
          <li>
            <strong className="block text-foreground">Proof for every problem</strong>
            <span className="text-muted">
              Each finding cites what was measured on the page or what a shopper did, and is checked against the real page before
              you see it. Claims that don&apos;t hold up are thrown out.
            </span>
          </li>
          <li>
            <strong className="block text-foreground">Your website is never touched</strong>
            <span className="text-muted">
              Sites you don&apos;t own are only analyzed. Changes happen only on the demo store, only after you approve them,
              through one OpenFrame script tag.
            </span>
          </li>
          <li>
            <strong className="block text-foreground">Safe, read-only browsing</strong>
            <span className="text-muted">
              The agents&apos; browser runs isolated. It never submits forms or buys anything, and refuses private addresses.
            </span>
          </li>
        </ul>
        <p className="mt-8 text-center text-xs text-muted">
          Good to know: the AI shoppers are a simulation, not real people, and the page health score is a heuristic, not a
          conversion rate. They show where a page is likely to lose visitors; a test with real visitors shows what actually
          sells.
        </p>
      </section>

      {asking !== null && (
        <CodeDialog
          error={error}
          starts={asking !== ""}
          onCancel={() => {
            setAsking(null);
            setError("");
          }}
          onSubmit={(code) => {
            setCode(code);
            const target = asking;
            setAsking(null);
            setError("");
            refreshDemo();
            if (target) start(target);
          }}
        />
      )}
    </main>
  );
}

function CodeDialog({
  error,
  starts,
  onCancel,
  onSubmit,
}: {
  error: string;
  starts: boolean;
  onCancel: () => void;
  onSubmit: (code: string) => void;
}) {
  const [value, setValue] = useState("");
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => input.current?.focus(), []);
  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="code-title"
      className="fixed inset-0 z-10 flex items-center justify-center bg-black/40 p-4"
      onKeyDown={(e) => e.key === "Escape" && onCancel()}
    >
      <form
        className="w-full max-w-sm rounded-2xl border border-line bg-panel p-5 shadow-lg"
        onSubmit={(e) => {
          e.preventDefault();
          if (value.trim()) onSubmit(value.trim());
        }}
      >
        <h2 id="code-title" className="font-semibold">
          Enter your access code
        </h2>
        <p className="mt-1 text-sm text-muted">From the organizers. It is remembered in this browser.</p>
        <input
          ref={input}
          type="password"
          value={value}
          onChange={(e) => setValue(e.target.value)}
          aria-label="Access code"
          className="mt-3 w-full rounded-lg border border-line bg-background px-3 py-2 outline-none focus:border-accent"
        />
        {error && (
          <p role="alert" className="mt-2 text-sm text-bad">
            {error}
          </p>
        )}
        <div className="mt-4 flex justify-end gap-2">
          <button type="button" onClick={onCancel} className="rounded-xl px-4 py-2 text-sm text-muted hover:text-foreground">
            Cancel
          </button>
          <button type="submit" className="rounded-xl bg-accent px-4 py-2 text-sm font-medium text-white hover:opacity-90">
            {starts ? "Start the analysis" : "Save"}
          </button>
        </div>
      </form>
    </div>
  );
}
