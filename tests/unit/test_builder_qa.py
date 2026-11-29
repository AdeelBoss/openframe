import pytest

from openframe.agents.builder import OpOut, StyleOut, check_ops, to_op
from openframe.agents.qa import qa_problems
from openframe.browser.crawler import PreviewResult, ScreenshotData, ViewportPreview

HTML = '<section class="hero"><h1 id="headline">Coffee</h1><a id="buy" class="btn" href="/buy">Buy</a></section>'
PNG = b"\x89PNG"


def flat(**o: object) -> OpOut:
    base: dict = {
        "op": "setText",
        "selector": "#headline",
        "text": "",
        "attr_name": "",
        "attr_value": "",
        "styles": [],
        "position": "afterend",
        "tag": "",
        "attrs": [],
    }
    return OpOut.model_validate({**base, **o})


def test_flat_model_output_becomes_v1_operations() -> None:
    assert to_op(flat(text="Fresh beans")) == {"op": "setText", "selector": "#headline", "text": "Fresh beans"}
    assert to_op(flat(op="setStyle", selector="#buy", styles=[StyleOut(prop="color", value="#fff")])) == {
        "op": "setStyle",
        "selector": "#buy",
        "styles": {"color": "#fff"},
    }
    created = to_op(
        flat(
            op="createElement",
            selector="#buy",
            tag="p",
            text="Roasted Monday",
            attrs=[StyleOut(prop="class", value="note")],
        )
    )
    assert created == {
        "op": "createElement",
        "selector": "#buy",
        "position": "afterend",
        "tag": "p",
        "text": "Roasted Monday",
        "attrs": {"class": "note"},
    }


def test_builder_output_is_checked_before_it_leaves_the_agent() -> None:
    assert check_ops([{"op": "setText", "selector": "#headline", "text": "Hi"}], HTML) == []
    assert check_ops([], HTML) == ["the variant changes nothing"]
    unsafe = check_ops([{"op": "setAttr", "selector": "#buy", "name": "href", "value": "javascript:x"}], HTML)
    assert unsafe and "unsafe" in unsafe[0]
    missing = check_ops([{"op": "setText", "selector": "#hero-video", "text": "Hi"}], HTML)
    assert missing == ['op 0: selector "#hero-video" is not on the page']


def view(
    viewport: str, before: dict, after: dict, ops: list[dict] | None = None, errors: list[str] | None = None
) -> ViewportPreview:
    shot = ScreenshotData(viewport, viewport, 10, 10, PNG)  # type: ignore[arg-type]
    base = {
        "overflow": False,
        "page_width": 390,
        "viewport_width": 390,
        "overlaps": [],
        "offscreen": [],
        "low_contrast": [],
    }
    return ViewportPreview(
        viewport,
        shot,
        shot,
        ops or [{"index": 0, "ok": True, "changed": 1}],
        {**base, **before},
        {**base, **after},
        errors or [],
    )  # type: ignore[arg-type]


def preview(*views: ViewportPreview) -> PreviewResult:
    return PreviewResult("https://x.example/", "https://x.example/", list(views), [], 10)


def test_qa_passes_a_clean_change_on_both_viewports() -> None:
    reasons, checks = qa_problems(preview(view("desktop", {}, {}), view("mobile", {}, {})))
    assert reasons == []
    assert {c["detail"].split(":")[0] for c in checks} == {"desktop", "mobile"}


def test_qa_reports_only_problems_the_change_introduced() -> None:
    old_overlap = "a#x overlaps a#y"
    reasons, _ = qa_problems(
        preview(
            view("desktop", {"overlaps": [old_overlap]}, {"overlaps": [old_overlap]}),  # was already there
            view(
                "mobile",
                {},
                {"overflow": True, "page_width": 722, "low_contrast": ['p "Hi" has contrast 1.2:1 (needs 4.5:1)']},
            ),
        )
    )
    assert reasons == [
        "mobile: the page is now 722px wide on a 390px screen",
        'mobile: p "Hi" has contrast 1.2:1 (needs 4.5:1)',
    ]


def test_qa_rejects_unapplied_changes_and_new_errors() -> None:
    reasons, _ = qa_problems(
        preview(
            view(
                "desktop",
                {},
                {},
                ops=[{"index": 0, "ok": False, "reason": "selector matched nothing"}],
                errors=["TypeError: x is undefined"],
            )
        )
    )
    assert reasons == [
        "desktop: change 0 not applied (selector matched nothing)",
        "desktop: new JavaScript error: TypeError: x is undefined",
    ]


def test_one_malformed_finding_does_not_sink_the_audit() -> None:
    import json

    from openframe.agents.auditor import parse_findings

    good = {
        "id": "f_1",
        "category": "conversion",
        "priority": "high",
        "observation": "Three buttons share one style",
        "inference": "Competing choices",
        "heuristic": "single_primary_action",
        "proposed_change": "One primary button",
        "dom_evidence": [],
        "screenshot_evidence": [],
        "metric_evidence": [],
        "predicted_metric": "ctr",
        "predicted_direction": "up",
    }
    bad = {**good, "id": "f_2", "category": "navigation"}  # not an allowed category
    assert [f.id for f in parse_findings(json.dumps({"findings": [good, bad]}))] == ["f_1"]


def test_findings_wrapped_in_prose_or_a_code_fence_are_still_read() -> None:
    """A gateway may not enforce the JSON schema, and the model then wraps its JSON."""
    import json

    import pytest

    from openframe.agents.auditor import AuditorError, parse_findings

    body = json.dumps({"findings": []})
    assert parse_findings(f"```json\n{body}\n```") == []
    assert parse_findings(f"I dropped f_5: the page doesn't support it.\n\n{body}") == []
    with pytest.raises(AuditorError):
        parse_findings("I could not find any problems.")


def test_the_builder_output_is_parsed_leniently_but_checked() -> None:
    import json

    from openframe.agents.builder import parse_variant, split_ops

    raw = {
        "summary": "Make one button the main one",
        "rationale": "Fewer choices",
        "ops": [
            {"op": "setText", "selector": "#a", "text": "Shop"},  # unused fields left out: still fine
            {"op": "explode", "selector": "#a"},  # not an operation: dropped
            {"op": "hide", "selector": "#missing"},  # valid, but not on the page: dropped later
        ],
    }
    out = parse_variant(json.dumps(raw))
    assert [o["op"] for o in out.ops] == ["setText", "hide"] and out.summary == "Make one button the main one"
    good, problems = split_ops(out.ops, '<a id="a">Buy</a>')
    assert good == [{"op": "setText", "selector": "#a", "text": "Shop"}]
    assert problems == ['op 1: selector "#missing" is not on the page']


@pytest.mark.parametrize("text", ["not json", '{"ops": "x"}', '{"ops": [{"op": "explode"}]}'])
def test_a_builder_output_without_any_usable_change_is_retried(text: str) -> None:
    from openframe.agents.builder import parse_variant
    from openframe.agents.runtime import AgentError

    with pytest.raises(AgentError) as err:
        parse_variant(text)
    assert err.value.kind == "invalid_output" and err.value.retryable
