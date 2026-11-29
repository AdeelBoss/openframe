"""Page health score for the analysis report.

A heuristic summary of the *verified* findings, not a prediction of conversion rate. It starts at 100
and subtracts a penalty for every verified finding: more for high-priority findings, and less when the
CRO reasoning behind a finding is only weakly supported. Rejected or dropped findings never count.
"""

from __future__ import annotations

from collections.abc import Iterable

PRIORITY_PENALTY = {"high": 12.0, "medium": 7.0, "low": 3.0}
#: How much a finding counts, by how well CRO practice supports its interpretation.
SUPPORT_WEIGHT = {"high": 1.0, "medium": 0.75, "low": 0.5}
CATEGORIES = ("conversion", "clarity", "trust", "friction", "mobile", "performance", "accessibility")
#: A category's own score falls faster: there are fewer findings per category.
CATEGORY_MULTIPLIER = 2.5

EXPLANATION = (
    "A heuristic summary of the verified findings: 100 minus a penalty per verified finding, larger for "
    "high-priority findings and smaller when the reasoning is only weakly supported. It is not a "
    "prediction of conversion rate; only an A/B test with real visitors shows what actually works."
)


def page_health(findings: Iterable[dict]) -> dict:
    """``findings``: verified findings as {"category", "priority", "confidence": {"interpretation"}}."""
    overall = 100.0
    per_category = {c: 100.0 for c in CATEGORIES}
    counted = 0
    for f in findings:
        penalty = PRIORITY_PENALTY.get(f.get("priority", "low"), 3.0)
        penalty *= SUPPORT_WEIGHT.get((f.get("confidence") or {}).get("interpretation", "low"), 0.5)
        overall -= penalty
        category = f.get("category")
        if category in per_category:
            per_category[category] -= penalty * CATEGORY_MULTIPLIER
        counted += 1
    return {
        "overall": round(max(overall, 0.0)),
        "categories": {c: round(max(v, 0.0)) for c, v in per_category.items()},
        "verified_findings": counted,
        "kind": "heuristic",
        "explanation": EXPLANATION,
    }
