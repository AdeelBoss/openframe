"""Scan one page: Scout -> Auditor -> validator. Prints the agent room and the verified findings.

    uv run python -m openframe.tools.scan https://example.com
    uv run python -m openframe.tools.scan http://localhost:4000/demo/ --allow-host localhost:4000

Needs ANTHROPIC_API_KEY for the Auditor, and Postgres (docker compose up -d postgres).
By default the crawl runs in a local browser (set OPENFRAME_BROWSER_CHANNEL=msedge on Windows);
--browser-url sends it to the isolated browser container instead.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from openframe import llm
from openframe.agents.auditor import ClaudeAuditor
from openframe.browser.crawler import Crawler
from openframe.browser.service import HttpCrawler
from openframe.db import make_engine, make_sessionmaker
from openframe.pipeline.scan import ScanFailed, ScanReport, run_scan
from openframe.security.urls import UrlPolicy
from openframe.settings import Settings
from openframe.store import ScanStore


def print_report(report: ScanReport) -> None:
    print(
        f"\nSnapshot {report.snapshot_id}: {report.crawl.final_url} ({report.crawl.duration_ms} ms, "
        f"{report.crawl.request_count} requests, {len(report.crawl.blocked)} blocked)"
    )
    print("\nAgent room")
    for m in report.messages:
        subject = (
            m.payload.get("finding_id") or m.payload.get("finding", {}).get("id") or m.payload.get("snapshot_id", "")
        )
        print(f"  {m.producer:>10} -> {m.to or '*':<12} {m.type:<18} {subject}")
    print(f"\nVerified findings: {len(report.verified)} ({report.revised} after revision)")
    for v in report.verified:
        f, c = v.finding, v.confidence
        print(f"\n  [{f.priority}] {f.id} {f.category} / {f.heuristic}")
        print(f"    Verified fact:     {f.observation}")
        print(f"    AI interpretation: {f.inference}  (support: {c.interpretation})")
        print(f"    Proposed change:   {f.proposed_change}")
        print(
            f"    Hypothesis:        {c.hypothesis.status}; should move {f.predicted_effect.metric} {f.predicted_effect.direction}"
        )
        for check in v.checks:
            if check.evidence_index is not None:
                print(f"      evidence: {check.detail}")
    if report.dropped:
        print(f"\nDropped findings: {len(report.dropped)}")
        for finding, reasons in report.dropped:
            print(f"  {finding.get('id')}: {'; '.join(reasons)[:200]}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("url")
    parser.add_argument("--site", help="site ID to attach the snapshot to")
    parser.add_argument(
        "--allow-host", action="append", default=[], help="host:port allowed to be private (development)"
    )
    parser.add_argument("--browser-url", help="crawl through the browser container at this URL")
    args = parser.parse_args()

    settings = Settings()
    sessions = make_sessionmaker(make_engine(settings.database_url))
    llm.configure(sessions)
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("openframe.llm").setLevel(logging.INFO)
    logging.getLogger("openframe.auditor").setLevel(logging.INFO)
    store = ScanStore(sessions, settings.data_dir)
    if args.browser_url:
        crawler: Crawler | HttpCrawler = HttpCrawler(args.browser_url)
    else:
        policy = UrlPolicy(allow_hosts=frozenset(h.lower() for h in args.allow_host) | UrlPolicy().allow_hosts)
        crawler = Crawler(policy, channel=settings.browser_channel)
    try:
        report = asyncio.run(
            run_scan(args.url, crawler=crawler, auditor=ClaudeAuditor(), store=store, site_id=args.site)
        )
    except ScanFailed as exc:
        print(f"Scan failed ({exc.kind}): {exc.detail}", file=sys.stderr)
        return 1
    print_report(report)
    spent = llm.project_spend(sessions, report.project_id)
    print()
    print(f"Model cost (estimate at list prices): ${spent:.4f} using {llm.model_for('auditor')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
