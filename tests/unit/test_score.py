from openframe.score import page_health


def finding(priority: str, support: str, category: str = "conversion") -> dict:
    return {"priority": priority, "category": category, "confidence": {"interpretation": support}}


def test_a_page_with_no_verified_findings_scores_100() -> None:
    result = page_health([])
    assert result["overall"] == 100 and result["kind"] == "heuristic"
    assert "not a prediction" in result["explanation"]


def test_high_priority_well_supported_findings_cost_the_most() -> None:
    assert page_health([finding("high", "high")])["overall"] == 88
    assert page_health([finding("high", "low")])["overall"] == 94
    assert page_health([finding("low", "medium")])["overall"] == 98


def test_categories_fall_faster_and_never_below_zero() -> None:
    result = page_health([finding("high", "high", "mobile")] * 5)
    assert result["categories"]["mobile"] == 0
    assert result["categories"]["trust"] == 100
    assert result["overall"] == 40
