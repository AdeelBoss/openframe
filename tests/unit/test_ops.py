from typing import get_args

import pytest
from pydantic import TypeAdapter, ValidationError

from openframe.schemas import ops
from openframe.schemas.ops import DomOp, Experiment

op_adapter = TypeAdapter(DomOp)

ALLOWED = [
    {"op": "setStyle", "selector": ".btn", "styles": {"display": "block", "width": "100%", "min-height": "48px"}},
    {"op": "setStyle", "selector": ".actions", "styles": {"display": "flex", "gap": "0.75rem"}},
    {"op": "setText", "selector": "h1", "text": "Hello"},
    {"op": "setAttr", "selector": "a", "name": "href", "value": "/pricing"},
    {"op": "setAttr", "selector": "a", "name": "href", "value": "https://example.com/plans?x=1#top"},
    {"op": "setAttr", "selector": "img", "name": "alt", "value": "Coffee beans"},
    {
        "op": "setStyle",
        "selector": ".btn",
        "styles": {"background-color": "#000", "box-shadow": "0 2px 0 rgba(0, 0, 0, 0.3)"},
    },
    {"op": "hide", "selector": ".popup"},
    {"op": "createElement", "selector": ".hero", "position": "beforeend", "tag": "p", "text": "4.9 from 2,000 reviews"},
    {
        "op": "createElement",
        "selector": ".hero",
        "position": "beforeend",
        "tag": "a",
        "text": "See plans",
        "attrs": {"href": "/plans", "class": "btn"},
    },
]

BLOCKED = [
    # layout properties take only specific values
    {"op": "setStyle", "selector": "a", "styles": {"display": "contents"}},
    {"op": "setStyle", "selector": "a", "styles": {"display": "grid"}},
    {"op": "setStyle", "selector": "a", "styles": {"width": "calc(100% - 2px)"}},
    {"op": "setStyle", "selector": "a", "styles": {"min-height": "48"}},
    # V1 has no HTML insertion and no move
    {"op": "insertHTML", "selector": "body", "position": "beforeend", "html": "<p>hi</p>"},
    {"op": "move", "selector": ".a", "target": ".b", "position": "beforeend"},
    # attributes outside the allowlist, or unsafe values
    {"op": "setAttr", "selector": "a", "name": "onclick", "value": "steal()"},
    {"op": "setAttr", "selector": "a", "name": "style", "value": "color:red"},
    {"op": "setAttr", "selector": "img", "name": "src", "value": "https://tracker.example/pixel.gif"},
    {"op": "setAttr", "selector": "a", "name": "href", "value": "javascript:steal()"},
    {"op": "setAttr", "selector": "a", "name": "href", "value": " javascript:steal()"},
    {"op": "setAttr", "selector": "a", "name": "href", "value": "jav&#x61;script:steal()"},
    {"op": "setAttr", "selector": "a", "name": "href", "value": "//evil.example"},
    {"op": "setAttr", "selector": "a", "name": "href", "value": "http://insecure.example"},
    {"op": "setAttr", "selector": "a", "name": "href", "value": "data:text/html,hi"},
    {"op": "setAttr", "selector": "a", "name": "href", "value": "/ok\n"},
    {"op": "setAttr", "selector": "a", "name": "class", "value": 'x" onmouseover="y'},
    # styles outside the allowlist, or unsafe values
    {"op": "setStyle", "selector": "a", "styles": {"position": "fixed"}},
    {"op": "setStyle", "selector": "a", "styles": {"z-index": "9999"}},
    {"op": "setStyle", "selector": "a", "styles": {"background-image": "url(https://tracker.example/t)"}},
    {"op": "setStyle", "selector": "a", "styles": {"color": "red !important"}},
    {"op": "setStyle", "selector": "a", "styles": {"color": "var(--x)"}},
    {"op": "setStyle", "selector": "a", "styles": {"color": "expression(alert(1))"}},
    {"op": "setStyle", "selector": "a", "styles": {}},
    # elements outside the allowlist
    {"op": "createElement", "selector": "body", "position": "beforeend", "tag": "script", "text": "steal()"},
    {"op": "createElement", "selector": "body", "position": "beforeend", "tag": "iframe", "text": ""},
    {"op": "createElement", "selector": "body", "position": "beforeend", "tag": "form", "text": ""},
    {
        "op": "createElement",
        "selector": "body",
        "position": "beforeend",
        "tag": "img",
        "text": "",
        "attrs": {"alt": "x"},
    },
    {
        "op": "createElement",
        "selector": "body",
        "position": "beforeend",
        "tag": "a",
        "text": "x",
        "attrs": {"onclick": "steal()"},
    },
    {
        "op": "createElement",
        "selector": "body",
        "position": "beforeend",
        "tag": "a",
        "text": "x",
        "attrs": {"href": "javascript:x"},
    },
    {"op": "eval", "selector": "a", "code": "steal()"},
]


@pytest.mark.parametrize("op", ALLOWED, ids=lambda o: o["op"])
def test_accepts_v1_operations(op: dict) -> None:
    op_adapter.validate_python(op)


@pytest.mark.parametrize("op", BLOCKED, ids=lambda o: f"{o['op']}:{o.get('name') or o.get('tag') or ''}")
def test_blocks_code_external_content_and_page_faking(op: dict) -> None:
    with pytest.raises(ValidationError):
        op_adapter.validate_python(op)


def test_literal_types_match_the_allowlists() -> None:
    assert get_args(ops.AttrName) == ops.ALLOWED_ATTRS
    assert get_args(ops.StyleProp) == ops.ALLOWED_STYLE_PROPS
    assert get_args(ops.Tag) == ops.ALLOWED_TAGS


VALID = {
    "id": "exp_1",
    "name": "Test",
    "mode": "real",
    "status": "live",
    "pages": ["/"],
    "variants": [
        {"id": "control", "weight": 50, "ops": []},
        {"id": "b", "weight": 50, "ops": [{"op": "setText", "selector": "h1", "text": "Hi"}]},
    ],
    "goals": [{"id": "buy", "type": "click", "selector": "#buy"}],
    "primary_goal": "buy",
}


def test_accepts_a_well_formed_experiment() -> None:
    Experiment.model_validate(VALID)


@pytest.mark.parametrize(
    "change",
    [
        {"mode": None},
        {"mode": "demo"},
        {"variants": [VALID["variants"][1], VALID["variants"][0]]},
        {"variants": [VALID["variants"][0], {**VALID["variants"][1], "id": "control"}]},
        {"primary_goal": "nope"},
        {"extra_field": 1},
    ],
    ids=["no-mode", "bad-mode", "control-not-first", "duplicate-ids", "unknown-goal", "extra-field"],
)
def test_rejects_inconsistent_experiments(change: dict) -> None:
    data = {**VALID, **change}
    if change.get("mode", "x") is None:
        del data["mode"]
    with pytest.raises(ValidationError):
        Experiment.model_validate(data)
