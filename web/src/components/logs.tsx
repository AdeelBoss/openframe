"use client";

/** Live logs: every message between the agents, on demand, in a panel from the right. */

import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { ArrowDownIcon, XIcon } from "@/components/icons";
import { AGENT_NAME } from "@/components/investigation";
import { AGENT_COLOR } from "@/components/mission";
import type { Analysis, LogLine } from "@/lib/api";

function fromFeed(data: Analysis): LogLine[] {
  // Older API versions have no full log: fall back to the readable feed.
  return data.feed.map((l) => ({ time: l.time, agent: l.agent, to: "", type: l.type, text: l.text }));
}

const TYPE_TONE = (type: string) =>
  type.endsWith("rejected") || type === "qa.failed" || type === "task.failed"
    ? "text-bad"
    : type.endsWith("verified") || type === "qa.passed" || type === "change.shipped"
      ? "text-ok"
      : type.startsWith("task.")
        ? "text-muted"
        : "text-accent";

function LogsPanel({ lines, running, onClose }: { lines: LogLine[]; running: boolean; onClose: () => void }) {
  const [query, setQuery] = useState("");
  const [pinned, setPinned] = useState(true);
  const [copied, setCopied] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return lines;
    return lines.filter((l) => `${l.agent} ${l.to} ${l.type} ${l.text}`.toLowerCase().includes(q));
  }, [lines, query]);

  useEffect(() => {
    const el = box.current;
    if (el && pinned) el.scrollTo({ top: el.scrollHeight });
  }, [shown.length, pinned]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, [onClose]);

  async function copy() {
    const text = shown
      .map((l) => `${new Date(l.time).toLocaleTimeString()} ${l.agent}${l.to ? ` -> ${l.to}` : ""} ${l.type}: ${l.text}`)
      .join("\n");
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* clipboard refused: nothing to do */
    }
  }

  return (
    <div className="fixed inset-0 z-40 flex justify-end bg-black/50" onClick={onClose}>
      <aside
        role="dialog"
        aria-modal="true"
        aria-label="Live logs"
        className="of-slide-in flex h-full w-full max-w-[640px] flex-col border-l border-line bg-background shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="flex items-center gap-3 border-b border-line px-5 py-4">
          <h2 className="text-base font-semibold">Live logs</h2>
          <span className="font-mono text-xs text-muted">{lines.length} messages</span>
          {running && (
            <span className="inline-flex items-center gap-1.5 rounded-full bg-ok/15 px-2 py-0.5 text-xs text-ok">
              <span className="of-pulse-dot h-1.5 w-1.5 rounded-full bg-ok" />
              Live
            </span>
          )}
          <span className="flex-1" />
          <button type="button" onClick={copy} className="rounded-lg border border-line px-2.5 py-1 text-xs text-muted hover:text-foreground">
            {copied ? "Copied" : "Copy"}
          </button>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close the logs"
            className="grid h-8 w-8 place-items-center rounded-lg text-muted hover:bg-panel hover:text-foreground"
          >
            <XIcon />
          </button>
        </header>
        <div className="border-b border-line px-5 py-3">
          <label htmlFor="log-search" className="sr-only">
            Search the logs
          </label>
          <input
            id="log-search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search: an agent, an event, a word…"
            className="w-full rounded-lg border border-line bg-panel px-3 py-2 text-sm outline-none placeholder:text-muted focus:border-accent"
          />
        </div>
        <div className="relative min-h-0 flex-1">
          <div
            ref={box}
            onScroll={(e) => {
              const el = e.currentTarget;
              setPinned(el.scrollHeight - el.scrollTop - el.clientHeight < 40);
            }}
            className="absolute inset-0 overflow-y-auto px-5 py-3 font-mono text-[12px] leading-relaxed"
          >
            {shown.length ? (
              <ol className="space-y-1.5">
                {shown.map((l, i) => (
                  <li key={`${l.time}-${i}`} className="of-fade-up grid grid-cols-[64px_minmax(0,1fr)] gap-x-3">
                    <span className="text-muted">{new Date(l.time).toLocaleTimeString([], { hour12: false })}</span>
                    <span className="min-w-0">
                      <span style={{ color: AGENT_COLOR[l.agent] ?? "#a3a9bd" }}>{AGENT_NAME[l.agent] ?? l.agent}</span>
                      {l.to && <span className="text-muted"> → {AGENT_NAME[l.to] ?? l.to}</span>}{" "}
                      <span className={TYPE_TONE(l.type)}>{l.type}</span>
                      <span className="block break-words text-foreground/80">{l.text}</span>
                    </span>
                  </li>
                ))}
              </ol>
            ) : (
              <p className="py-6 text-center text-muted">{lines.length ? "Nothing matches the search." : "No messages yet."}</p>
            )}
          </div>
          {!pinned && (
            <button
              type="button"
              onClick={() => setPinned(true)}
              aria-label="Jump to the latest message"
              className="absolute bottom-4 left-1/2 grid h-9 w-9 -translate-x-1/2 place-items-center rounded-full border border-line bg-panel shadow-lg hover:border-accent"
            >
              <ArrowDownIcon />
            </button>
          )}
        </div>
      </aside>
    </div>
  );
}

/** The "Live logs" button and its panel. ``from`` limits the logs to messages at or after that time. */
export function LiveLogs({ data, running, from }: { data: Analysis; running: boolean; from?: string }) {
  const [open, setOpen] = useState(false);
  const all = data.log?.length ? data.log : fromFeed(data);
  const lines = from ? all.filter((l) => l.time >= from) : all;
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="inline-flex items-center gap-1.5 rounded-lg border border-line px-2.5 py-1 text-xs text-muted transition hover:border-accent hover:text-foreground"
      >
        {running && <span className="of-pulse-dot h-1.5 w-1.5 rounded-full bg-ok" aria-hidden />}
        Live logs
      </button>
      {/* Rendered at the page root: an animated ancestor would otherwise trap the fixed panel. */}
      {open && createPortal(<LogsPanel lines={lines} running={running} onClose={() => setOpen(false)} />, document.body)}
    </>
  );
}
