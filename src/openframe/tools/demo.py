"""Start the competition demo: a project on the demo coffee store, then watch it in the agent room.

    docker compose up -d --build      # with ANTHROPIC_API_KEY set, so the worker runs every agent
    uv run python -m openframe.tools.demo                 # simulation: generated visitors, minutes
    uv run python -m openframe.tools.demo --mode real     # real: visit http://localhost:4300 yourself

The Scout audits http://demo/ (the store container). After QA, approve the variant in the agent
room. In simulation mode the Analyst then runs generated traffic with known conversion rates,
labeled SIMULATED everywhere; in real mode the experiment waits for real visitors.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--api", default=os.environ.get("OPENFRAME_PUBLIC_URL", "http://localhost:4000"))
    parser.add_argument("--token", default=os.environ.get("OPENFRAME_ADMIN_TOKEN", "dev-token"))
    parser.add_argument("--mode", choices=["simulation", "real"], default="simulation")
    parser.add_argument("--url", default="http://demo/", help="page to optimize (as the Scout reaches it)")
    parser.add_argument("--lift", type=float, default=0.15, help="simulation only: the variant's true relative lift")
    args = parser.parse_args()

    body: dict = {
        "site_id": "demo",
        "start_url": args.url,
        "goal_metric": "shop_clicks",
        "goal": {"id": "shop_click", "type": "click", "selector": "#cta-shop"},
        "mode": args.mode,
        "constraints": [
            "Keep the brand's brown and cream colors.",
            "Do not mention prices, discounts or shipping terms.",
        ],
    }
    if args.mode == "simulation":
        body["simulation"] = {"baseline_rate": 0.08, "lifts": [args.lift], "visitors_per_tick": 300, "drift": 0.3}
    req = urllib.request.Request(
        f"{args.api}/v1/projects",
        data=json.dumps(body).encode(),
        method="POST",
        headers={"Authorization": f"Bearer {args.token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req) as res:
            project = json.loads(res.read())
    except urllib.error.HTTPError as err:
        print(f"Could not start the project: {err.code} {err.read().decode()}", file=sys.stderr)
        return 1
    except urllib.error.URLError as err:
        print(
            f"The API is not reachable at {args.api}: {err.reason}. Run: docker compose up -d --build", file=sys.stderr
        )
        return 1
    print(f"Project {project['id']} started ({args.mode}).")
    print(f"Agent room: {args.api}/room/#{project['id']}  (admin token: {args.token})")
    if args.mode == "real":
        print("Once it is approved and live, visit http://localhost:4300 to be a real visitor.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
