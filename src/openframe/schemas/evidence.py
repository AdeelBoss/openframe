"""Evidence chain: Evidence -> Finding -> Hypothesis -> Variant -> Experiment -> Result -> Lesson.

The Auditor proposes a Finding. Before any other agent sees it, ``validate_finding`` checks every
piece of evidence against the PageSnapshot the Scout captured with code. A finding whose evidence
doesn't check out is rejected. Confidence is assigned here by rules, per layer, never by the model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Annotated, Literal
from urllib.parse import urlsplit, urlunsplit
from weakref import WeakKeyDictionary

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from selectolax.lexbor import LexborHTMLParser

Level = Literal["high", "medium", "low"]

#: How well established each heuristic is in CRO practice. A rule table that people review and edit,
#: not model output. A heuristic missing from this table counts as "low".
HEURISTIC_STRENGTH: dict[str, Level] = {
    "value_prop_clarity": "high",
    "cta_visibility": "high",
    "form_field_reduction": "high",
    "mobile_tap_targets": "high",
    "page_speed": "high",
    "single_primary_action": "medium",
    "cta_contrast": "medium",
    "social_proof_near_cta": "medium",
    "trust_signals": "medium",
    "above_fold_content": "medium",
    "pricing_clarity": "medium",
    "objection_handling": "low",
}

FindingCategory = Literal["conversion", "clarity", "trust", "friction", "mobile", "performance", "accessibility"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DomEvidence(_Strict):
    type: Literal["dom"]
    selector: Annotated[str, Field(min_length=1, max_length=300)]
    expected_count: Annotated[int, Field(ge=0)]


class ScreenshotEvidence(_Strict):
    type: Literal["screenshot"]
    screenshot_id: Annotated[str, Field(min_length=1)]
    #: [x, y, width, height] in screenshot pixels.
    bbox: tuple[
        Annotated[float, Field(ge=0)],
        Annotated[float, Field(ge=0)],
        Annotated[float, Field(gt=0)],
        Annotated[float, Field(gt=0)],
    ]


class MetricEvidence(_Strict):
    type: Literal["metric"]
    name: Annotated[str, Field(min_length=1)]
    value: float


class SessionEvidence(_Strict):
    """A step a simulated visitor recorded (an AI usability walkthrough, not a real person)."""

    type: Literal["session"]
    session_id: Annotated[str, Field(min_length=1, max_length=64)]
    step: Annotated[int, Field(ge=0, le=20)]


Evidence = Annotated[DomEvidence | ScreenshotEvidence | MetricEvidence | SessionEvidence, Field(discriminator="type")]


class PredictedEffect(_Strict):
    metric: Annotated[str, Field(min_length=1, max_length=64)]
    direction: Literal["up", "down"]


class Finding(_Strict):
    id: Annotated[str, Field(min_length=1, max_length=64)]
    category: FindingCategory
    priority: Level
    page_url: Annotated[str, Field(min_length=1, max_length=2000)]
    #: Facts only. Interpretation goes in ``inference``.
    observation: Annotated[str, Field(min_length=10, max_length=500)]
    evidence: Annotated[list[Evidence], Field(min_length=1, max_length=10)]
    inference: Annotated[str, Field(min_length=10, max_length=500)]
    heuristic: Annotated[str, Field(min_length=1, max_length=64)]
    proposed_change: Annotated[str, Field(min_length=10, max_length=500)]
    #: What the experiment should move, so a test can prove the finding wrong.
    predicted_effect: PredictedEffect


@dataclass(eq=False)
class Screenshot:
    id: str
    viewport: Literal["desktop", "mobile"]
    width: int
    height: int


@dataclass(eq=False)
class PageSnapshot:
    """What the Scout captured with code (Playwright). Never written by an LLM."""

    url: str
    html: str
    screenshots: list[Screenshot]
    #: Measured values, e.g. cta_size_ratio, min_contrast_ratio, form_field_count.
    metrics: dict[str, float] = field(default_factory=dict)
    #: Simulated visitors' sessions for this page: session id -> number of recorded steps.
    sessions: dict[str, int] = field(default_factory=dict)


class HypothesisPrior(_Strict):
    similar_tests: Annotated[int, Field(ge=0)]
    wins: Annotated[int, Field(ge=0)]


class Untested(_Strict):
    status: Literal["untested"] = "untested"


class Prior(_Strict):
    status: Literal["prior"] = "prior"
    similar_tests: int
    wins: int


class ConfidenceProfile(_Strict):
    """Confidence kept separate per layer, so an AI assumption is never shown as a verified fact.

    observation:    the facts were checked against the snapshot by code.
    interpretation: how strongly CRO practice supports the explanation. A level, not a probability.
    hypothesis:     untested until there is data: a prior from past experiments (Librarian). The only
                    real percentage comes later, from this experiment's results (Analyst).
    """

    observation: Literal["verified"] = "verified"
    interpretation: Level
    hypothesis: Untested | Prior


@dataclass
class Check:
    #: Index into finding.evidence, or None for checks on the finding as a whole.
    evidence_index: int | None
    ok: bool
    detail: str


@dataclass
class Verified:
    finding: Finding
    confidence: ConfidenceProfile
    checks: list[Check]
    status: Literal["verified"] = "verified"


@dataclass
class Rejected:
    reasons: list[str]
    checks: list[Check]
    status: Literal["rejected"] = "rejected"


ValidationResult = Verified | Rejected

#: Words that signal interpretation leaking into the observation field.
SPECULATIVE = re.compile(
    r"\b(may|might|could|likely|unlikely|probably|perhaps|possibly|seems?|appears? to|"
    r"users? (feel|think|want|prefer)|visitors? (feel|think|want|prefer)|confus\w*|frustrat\w*|overwhelm\w*)\b",
    re.IGNORECASE,
)

_DOWNGRADE: dict[Level, Level] = {"high": "medium", "medium": "low", "low": "low"}
_parsed: WeakKeyDictionary[PageSnapshot, LexborHTMLParser] = WeakKeyDictionary()


def _tree(snapshot: PageSnapshot) -> LexborHTMLParser:
    tree = _parsed.get(snapshot)
    if tree is None:
        tree = LexborHTMLParser(snapshot.html)
        _parsed[snapshot] = tree
    return tree


def _normalize_url(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, "")).rstrip("/")


def _check_evidence(
    ev: DomEvidence | ScreenshotEvidence | MetricEvidence | SessionEvidence,
    snapshot: PageSnapshot,
    rel_tol: float,
    abs_tol: float,
) -> tuple[bool, str]:
    if isinstance(ev, SessionEvidence):
        steps = snapshot.sessions.get(ev.session_id)
        if steps is None:
            return False, f'visitor session "{ev.session_id}" does not exist for this page'
        if ev.step > steps:
            return False, f'visitor session "{ev.session_id}" has {steps} step(s), not step {ev.step}'
        return True, f'step {ev.step} of simulated visitor session "{ev.session_id}" exists'
    if isinstance(ev, DomEvidence):
        try:
            count = len(_tree(snapshot).css(ev.selector))
        except Exception:  # noqa: BLE001 - any selector an agent writes must be a rejection, never a crash
            return False, f'invalid CSS selector "{ev.selector}"'
        if count == ev.expected_count:
            return True, f'selector "{ev.selector}" matches {count} element(s)'
        return False, f'selector "{ev.selector}" matches {count} element(s), finding claims {ev.expected_count}'

    if isinstance(ev, ScreenshotEvidence):
        shot = next((s for s in snapshot.screenshots if s.id == ev.screenshot_id), None)
        if shot is None:
            return False, f'screenshot "{ev.screenshot_id}" does not exist in the snapshot'
        x, y, w, h = ev.bbox
        if x + w > shot.width or y + h > shot.height:
            box = ", ".join(f"{n:g}" for n in ev.bbox)
            return False, f'box [{box}] falls outside screenshot "{shot.id}" ({shot.width}x{shot.height})'
        return True, f'box lies inside {shot.viewport} screenshot "{shot.id}"'

    measured = snapshot.metrics.get(ev.name)
    if measured is None:
        return False, f'metric "{ev.name}" was not measured by the Scout, so it can\'t be verified'
    tolerance = max(abs(measured) * rel_tol, abs_tol)
    if abs(ev.value - measured) <= tolerance:
        return True, f'metric "{ev.name}" = {measured:g} (claimed {ev.value:g})'
    return False, f'metric "{ev.name}" measured {measured:g}, finding claims {ev.value:g}'


def confidence_profile(finding: Finding, prior: HypothesisPrior | None = None) -> ConfidenceProfile:
    interpretation = HEURISTIC_STRENGTH.get(finding.heuristic, "low")
    # An interpretation resting on one kind of evidence is weaker than one checked two ways.
    if len({e.type for e in finding.evidence}) < 2:
        interpretation = _DOWNGRADE[interpretation]
    hypothesis: Untested | Prior = Untested()
    if prior is not None and prior.similar_tests > 0:
        hypothesis = Prior(similar_tests=prior.similar_tests, wins=min(prior.wins, prior.similar_tests))
    return ConfidenceProfile(interpretation=interpretation, hypothesis=hypothesis)


def validate_finding(
    data: object,
    snapshot: PageSnapshot,
    *,
    prior: HypothesisPrior | None = None,
    metric_rel_tolerance: float = 0.05,
    metric_abs_tolerance: float = 0.01,
) -> ValidationResult:
    try:
        finding = Finding.model_validate(data)
    except ValidationError as exc:
        reasons = [f"{'.'.join(str(p) for p in e['loc']) or 'finding'}: {e['msg']}" for e in exc.errors()]
        return Rejected(reasons=reasons, checks=[])

    checks: list[Check] = []
    same_url = _normalize_url(finding.page_url) == _normalize_url(snapshot.url)
    checks.append(
        Check(
            None,
            same_url,
            "page_url matches the snapshot"
            if same_url
            else f"page_url {finding.page_url} is not the snapshot page {snapshot.url}",
        )
    )

    speculative = SPECULATIVE.search(finding.observation)
    checks.append(
        Check(
            None,
            speculative is None,
            "observation states facts only"
            if speculative is None
            else f'observation contains interpretation ("{speculative.group(0)}"); move it to inference',
        )
    )

    for i, ev in enumerate(finding.evidence):
        ok, detail = _check_evidence(ev, snapshot, metric_rel_tolerance, metric_abs_tolerance)
        checks.append(Check(i, ok, detail))

    failed = [c for c in checks if not c.ok]
    if failed:
        return Rejected(
            reasons=[
                c.detail if c.evidence_index is None else f"evidence[{c.evidence_index}]: {c.detail}" for c in failed
            ],
            checks=checks,
        )
    return Verified(finding=finding, confidence=confidence_profile(finding, prior), checks=checks)
