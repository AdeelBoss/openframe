"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { ApiError, getCode, setCode, startAnalysis } from "@/lib/api";

const DEMO_URL = "http://demo/";

export default function Home() {
  const router = useRouter();
  const [url, setUrl] = useState("");
  const [code, setCodeState] = useState("");
  const [needCode, setNeedCode] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function analyze(target: string) {
    setError("");
    if (!target.trim()) {
      setError("Paste the address of a page to analyze.");
      return;
    }
    // A code typed here wins; otherwise the one remembered from last time.
    const useCode = code.trim() || getCode();
    if (!useCode) {
      setNeedCode(true);
      setError("Enter your access code first.");
      return;
    }
    setCode(useCode);
    setBusy(true);
    try {
      const { id } = await startAnalysis(target.trim());
      router.push(`/a/${id}`);
    } catch (e) {
      const err = e as ApiError;
      if (err.status === 401) setNeedCode(true);
      setError(err.message);
      setBusy(false);
    }
  }

  return (
    <main className="flex flex-1 flex-col items-center justify-center px-4 py-16">
      <div className="w-full max-w-2xl">
        <p className="mb-3 text-center font-mono text-xs uppercase tracking-widest text-muted">OpenFrame</p>
        <h1 className="text-center text-3xl font-semibold tracking-tight sm:text-4xl" style={{ textWrap: "balance" }}>
          What is costing this page conversions?
        </h1>
        <p className="mx-auto mt-3 max-w-xl text-center text-muted">
          A team of AI agents audits the page, checks every piece of its own evidence, and previews the change most worth
          testing. It takes about a minute.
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

        {needCode && (
          <div className="mt-3 flex flex-wrap items-center gap-2 text-sm">
            <label htmlFor="code" className="text-muted">
              Access code
            </label>
            <input
              id="code"
              type="password"
              value={code}
              onChange={(e) => setCodeState(e.target.value)}
              placeholder="from the organizers"
              className="rounded-lg border border-line bg-panel px-3 py-2 outline-none focus:border-accent"
            />
          </div>
        )}

        {error && (
          <p role="alert" className="mt-3 text-sm text-bad">
            {error}
          </p>
        )}

        <div className="mt-6 flex flex-wrap items-center justify-center gap-2 text-sm text-muted">
          <span>No site handy?</span>
          <button
            type="button"
            onClick={() => {
              setUrl(DEMO_URL);
              analyze(DEMO_URL);
            }}
            className="rounded-full border border-line px-3 py-1 hover:border-accent hover:text-foreground"
          >
            Analyze the demo coffee store
          </button>
          {!needCode && (
            <button type="button" onClick={() => setNeedCode(true)} className="underline-offset-2 hover:underline">
              Enter access code
            </button>
          )}
        </div>

        <ul className="mx-auto mt-12 grid max-w-xl gap-3 text-sm text-muted sm:grid-cols-3">
          <li>
            <strong className="block text-foreground">Evidence, not guesses</strong>
            Every finding is checked against the real page before anyone sees it.
          </li>
          <li>
            <strong className="block text-foreground">Nothing goes live</strong>
            The analysis only previews changes. Publishing needs your approval.
          </li>
          <li>
            <strong className="block text-foreground">Safe by design</strong>
            The agents&apos; browser runs isolated and refuses private addresses.
          </li>
        </ul>
      </div>
    </main>
  );
}
