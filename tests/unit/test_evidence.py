import pytest

from openframe.schemas.evidence import (
    Finding,
    HypothesisPrior,
    PageSnapshot,
    Prior,
    Rejected,
    Screenshot,
    Untested,
    Verified,
    confidence_profile,
    validate_finding,
)

SNAPSHOT = PageSnapshot(
    url="https://shop.example.com/",
    html="""<html><body><section class="hero">
      <a class="btn" id="a">Shop</a><a class="btn" id="b">Subscribe</a><a class="btn" id="c">Cafés</a>
    </section></body></html>""",
    screenshots=[Screenshot("shot_desktop_01", "desktop", 1440, 900), Screenshot("shot_mobile_01", "mobile", 390, 844)],
    metrics={"cta_size_ratio": 1.08, "min_contrast_ratio": 4.8},
)


def finding(**overrides: object) -> dict:
    base = {
        "id": "f_012",
        "category": "conversion",
        "priority": "high",
        "page_url": "https://shop.example.com/",
        "observation": "Hero contains 3 CTAs with similar visual weight",
        "evidence": [
            {"type": "dom", "selector": "section.hero a.btn", "expected_count": 3},
            {"type": "screenshot", "screenshot_id": "shot_desktop_01", "bbox": [120, 340, 860, 80]},
            {"type": "metric", "name": "cta_size_ratio", "value": 1.08},
        ],
        "inference": "Visitors face competing choices before the value is clear",
        "heuristic": "single_primary_action",
        "proposed_change": "Keep one primary CTA and style the others as links",
        "predicted_effect": {"metric": "primary_cta_ctr", "direction": "up"},
    }
    return {**base, **overrides}


def reasons(result: object) -> str:
    assert isinstance(result, Rejected), result
    return " | ".join(result.reasons)


def test_verifies_a_finding_whose_evidence_matches() -> None:
    result = validate_finding(finding(), SNAPSHOT)
    assert isinstance(result, Verified)
    assert result.confidence.observation == "verified"
    assert result.confidence.interpretation == "medium"  # single_primary_action is a medium heuristic
    assert isinstance(result.confidence.hypothesis, Untested)


def test_rejects_a_wrong_dom_count() -> None:
    r = validate_finding(
        finding(evidence=[{"type": "dom", "selector": "section.hero a.btn", "expected_count": 2}]), SNAPSHOT
    )
    assert "matches 3 element(s), finding claims 2" in reasons(r)


def test_rejects_a_hallucinated_element() -> None:
    r = validate_finding(finding(evidence=[{"type": "dom", "selector": "#hero-video", "expected_count": 1}]), SNAPSHOT)
    assert "matches 0 element(s)" in reasons(r)


def test_rejects_an_invalid_selector_without_crashing() -> None:
    r = validate_finding(finding(evidence=[{"type": "dom", "selector": "a[[", "expected_count": 1}]), SNAPSHOT)
    assert "invalid CSS selector" in reasons(r)


@pytest.mark.parametrize(
    "ev",
    [
        {"type": "screenshot", "screenshot_id": "nope", "bbox": [0, 0, 10, 10]},
        {"type": "screenshot", "screenshot_id": "shot_mobile_01", "bbox": [300, 0, 200, 50]},
    ],
    ids=["missing", "outside"],
)
def test_rejects_bad_screenshot_evidence(ev: dict) -> None:
    assert isinstance(validate_finding(finding(evidence=[ev]), SNAPSHOT), Rejected)


def test_checks_metrics_against_what_the_scout_measured() -> None:
    assert isinstance(
        validate_finding(finding(evidence=[{"type": "metric", "name": "cta_size_ratio", "value": 1.1}]), SNAPSHOT),
        Verified,
    )
    assert isinstance(
        validate_finding(finding(evidence=[{"type": "metric", "name": "cta_size_ratio", "value": 2.5}]), SNAPSHOT),
        Rejected,
    )
    r = validate_finding(finding(evidence=[{"type": "metric", "name": "bounce_rate", "value": 0.6}]), SNAPSHOT)
    assert "was not measured by the Scout" in reasons(r)


def test_rejects_interpretation_in_the_observation() -> None:
    r = validate_finding(finding(observation="Three CTAs may confuse visitors in the hero"), SNAPSHOT)
    assert "move it to inference" in reasons(r)


def test_rejects_a_finding_about_another_page() -> None:
    assert isinstance(validate_finding(finding(page_url="https://shop.example.com/pricing"), SNAPSHOT), Rejected)


def test_rejects_malformed_input_and_model_supplied_confidence() -> None:
    assert isinstance(validate_finding({"id": "x"}, SNAPSHOT), Rejected)
    assert isinstance(validate_finding({**finding(), "confidence": 0.87}, SNAPSHOT), Rejected)


def test_confidence_is_separate_per_layer_and_rule_based() -> None:
    def interp(**o: object) -> str:
        return confidence_profile(Finding.model_validate(finding(**o))).interpretation

    # Verified facts don't make the interpretation strong; the heuristic table does.
    assert interp(heuristic="form_field_reduction") == "high"
    assert interp() == "medium"
    assert interp(heuristic="made_up_rule") == "low"
    # One kind of evidence lowers the interpretation by one level.
    assert (
        interp(heuristic="form_field_reduction", evidence=[{"type": "dom", "selector": "a", "expected_count": 3}])
        == "medium"
    )


def test_hypothesis_stays_untested_until_there_is_data() -> None:
    f = Finding.model_validate(finding())
    assert isinstance(confidence_profile(f).hypothesis, Untested)
    p = confidence_profile(f, HypothesisPrior(similar_tests=5, wins=3)).hypothesis
    assert isinstance(p, Prior) and (p.similar_tests, p.wins) == (5, 3)
    r = validate_finding(finding(), SNAPSHOT, prior=HypothesisPrior(similar_tests=4, wins=1))
    assert isinstance(r, Verified) and isinstance(r.confidence.hypothesis, Prior)


# ---- simulated visitor sessions ---------------------------------------------------------------------

WITH_SESSIONS = PageSnapshot(
    url=SNAPSHOT.url, html=SNAPSHOT.html, screenshots=SNAPSHOT.screenshots, sessions={"ses_abc": 4}
)


def session_finding(session_id: str, step: int) -> dict:
    return finding(
        evidence=[
            {"type": "session", "session_id": session_id, "step": step},
            {"type": "dom", "selector": "section.hero a.btn", "expected_count": 3},
        ]
    )


def test_a_cited_visitor_step_that_exists_is_verified() -> None:
    r = validate_finding(session_finding("ses_abc", 4), WITH_SESSIONS)
    assert isinstance(r, Verified)
    assert any("simulated visitor" in c.detail for c in r.checks)
    # Session plus DOM evidence: two kinds, so the heuristic's level is kept.
    assert r.confidence.interpretation == "medium"


@pytest.mark.parametrize(
    ("session_id", "step", "why"),
    [("ses_madeup", 1, "does not exist"), ("ses_abc", 5, "has 4 step(s)")],
)
def test_made_up_sessions_and_steps_are_rejected(session_id: str, step: int, why: str) -> None:
    assert why in reasons(validate_finding(session_finding(session_id, step), WITH_SESSIONS))


def test_session_evidence_alone_downgrades_the_interpretation() -> None:
    only = finding(evidence=[{"type": "session", "session_id": "ses_abc", "step": 1}])
    r = validate_finding(only, WITH_SESSIONS)
    assert isinstance(r, Verified) and r.confidence.interpretation == "low"


def test_session_evidence_is_strict() -> None:
    bad = finding(evidence=[{"type": "session", "session_id": "ses_abc", "step": 99}])
    assert "step" in reasons(validate_finding(bad, WITH_SESSIONS))
