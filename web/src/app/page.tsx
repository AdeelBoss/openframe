"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { ApiError, DEMO_STORE_URL, getCode, getDemo, resetDemo, setCode, startAnalysis } from "@/lib/api";

const DEMO_URL = "http://demo/";

export default function Home() {
  const router = useRouter();
  const [url, setUrl] = useState("");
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
      // The demo store always gets a new run, so you see the team work on it from the start.
      const { id } = await startAnalysis(target, "", target === DEMO_URL);
      router.push(`/a/${id}`);
    } catch (e) {
      const err = e as ApiError;
      setBusy(false);
      if (err.status === 401) {
        setAsking(target);
        setError(getCode() ? "That access code is not valid." : "");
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
    // No code upfront: the server may be open. If it wants one, start() opens the code dialog.
    start(target.trim());
  }

  return (
    <main className="flex flex-1 flex-col items-center justify-center px-4 py-16">
      <div className="w-full max-w-2xl text-center">
        <p className="of-fade-up font-mono text-sm font-semibold tracking-[0.3em] text-accent">OPENFRAME</p>
        <h1
          className="of-fade-up mt-5 text-4xl font-semibold leading-[1.05] tracking-tight sm:text-6xl"
          style={{ textWrap: "balance", animationDelay: "80ms" }}
        >
          Make any website{" "}
          <span className="bg-gradient-to-r from-accent to-[#d4c8ff] bg-clip-text text-transparent">improve itself.</span>
        </h1>
        <p className="of-fade-up mt-5 text-lg text-muted" style={{ animationDelay: "160ms" }}>
          Understand visitors. Improve experiences. Increase conversions.
        </p>

        <form
          className="of-fade-up mt-10 flex items-center gap-2 rounded-2xl border border-line bg-panel p-2 text-left shadow-lg shadow-black/20 focus-within:border-accent"
          style={{ animationDelay: "240ms" }}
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
            placeholder="https://your-site.com"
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

        {error && asking === null && (
          <p role="alert" className="mt-3 text-sm text-bad">
            {error}
          </p>
        )}

        <div className="of-fade-up mt-6 text-sm text-muted" style={{ animationDelay: "360ms" }}>
          <p>Any website can be analyzed. Only our demo store can be changed.</p>
          <div className="mt-3 flex flex-wrap items-center justify-center gap-2">
            <button
              type="button"
              onClick={() => {
                setUrl(DEMO_URL);
                analyze(DEMO_URL);
              }}
              disabled={busy}
              className="rounded-xl border border-accent/50 bg-accent/10 px-4 py-2 font-medium text-foreground transition hover:border-accent hover:bg-accent/20 disabled:opacity-60"
            >
              Try the demo store →
            </button>
            <a
              href={DEMO_STORE_URL}
              target="_blank"
              rel="noreferrer"
              className="rounded-xl border border-line px-4 py-2 text-foreground/90 transition hover:border-accent hover:text-foreground"
            >
              Open the demo store ↗
            </a>
          </div>
        </div>

        {demoChanged.length > 0 && (
          <p className="mt-2 text-xs text-muted">
            The demo store has an approved change live.{" "}
            <button
              type="button"
              onClick={() => resetDemo().then(refreshDemo, (e: ApiError) => setError(e.message))}
              className="underline underline-offset-2 hover:text-foreground"
            >
              Reset it
            </button>
          </p>
        )}
      </div>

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
