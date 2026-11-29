"""The demo store and its experiment.

The experiment matches the evidence example in the blueprint: the hero has three equally loud
buttons, and the variant keeps one primary action and adds a reassurance line. Later the agents
create experiments like this one themselves.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from openframe.store import Store

DEMO_EXPERIMENT: dict = {
    "id": "hero_single_cta",
    "name": "Hero: one primary action instead of three",
    "mode": "real",
    "status": "live",
    "pages": ["/demo/"],
    "finding_id": "f_012",
    "variants": [
        {"id": "control", "weight": 50, "ops": []},
        {
            "id": "single_cta",
            "weight": 50,
            "ops": [
                {
                    "op": "setStyle",
                    "selector": ".hero .cta-secondary",
                    "styles": {
                        "background-color": "transparent",
                        "color": "#3b2414",
                        "border": "0",
                        "box-shadow": "none",
                        "text-decoration": "underline",
                        "padding": "10px 6px",
                    },
                },
                {"op": "setStyle", "selector": "#cta-shop", "styles": {"padding": "16px 34px", "font-size": "1.1rem"}},
                {"op": "setText", "selector": "#cta-shop", "text": "Shop this month's beans"},
                {
                    "op": "createElement",
                    "selector": ".hero .actions",
                    "position": "afterend",
                    "tag": "p",
                    "text": "Free shipping over $30 · Roasted to order",
                    "attrs": {"class": "of-reassurance"},
                    "styles": {"font-size": "0.95rem", "color": "#6b3b1f"},
                },
            ],
        },
    ],
    "goals": [
        {"id": "shop_click", "type": "click", "selector": "#cta-shop"},
        {"id": "checkout_view", "type": "pageview", "path": "/demo/checkout.html"},
    ],
    "primary_goal": "shop_click",
}


def seed_demo(store: Store, public_url: str) -> None:
    port = urlsplit(public_url).port or 80
    store.save_site(
        site_id="demo",
        name="Northwind Coffee (demo)",
        # The API's own /demo/ pages, and the separate demo-site container (another origin, like a customer's site).
        origins=[
            public_url.rstrip("/"),
            f"http://localhost:{port}",
            f"http://127.0.0.1:{port}",
            "http://localhost:4300",
            # Where the demo store is hosted in production (e.g. https://openframe-demo.vercel.app).
            *(o.strip() for o in os.environ.get("OPENFRAME_DEMO_ORIGINS", "").split(",") if o.strip()),
        ],
    )
    store.save_experiment("demo", DEMO_EXPERIMENT)
