"""Page changes (DOM operations) and experiments.

Agents never write HTML or JavaScript for a customer's site. They fill in structured data, and the
snippet's own code builds the change.

V1 operations: setText, setAttr, setStyle, hide, createElement.
Not in V1: insertHTML (sanitizing HTML with patterns is not reliable) and move (layout risk).

The browser snippet (snippet/of.js) enforces the same rules again. ``snippet_rules()`` is copied into
it by ``python -m openframe.tools.sync_snippet_rules``, and tests/unit/test_snippet_sync.py checks
that the two never drift apart. The regex patterns below are written to mean the same thing in
Python (used with ``re.fullmatch``) and in JavaScript.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ALLOWED_ATTRS = ("href", "title", "aria-label", "alt", "class")
ALLOWED_STYLE_PROPS = (
    "color",
    "background-color",
    "font-size",
    "font-weight",
    "font-style",
    "line-height",
    "letter-spacing",
    "text-align",
    "text-decoration",
    "text-transform",
    "padding",
    "padding-top",
    "padding-right",
    "padding-bottom",
    "padding-left",
    "margin",
    "margin-top",
    "margin-right",
    "margin-bottom",
    "margin-left",
    "border",
    "border-color",
    "border-width",
    "border-style",
    "border-radius",
    "box-shadow",
    "max-width",
    "display",
    "width",
    "min-width",
    "min-height",
    "gap",
)
ALLOWED_TAGS = ("span", "p", "strong", "em", "small", "b", "i", "a", "button", "div", "li", "h2", "h3", "h4")

#: Relative URLs (/path, #anchor, ?query) or absolute https URLs. Nothing else.
SAFE_HREF = r"^(\/(?!\/)|#|\?|https:\/\/)[^\s\u0000-\u001f]*$"
SAFE_CLASS = r"^[a-zA-Z0-9_ -]{0,200}$"
#: Plain CSS values: no url(), no functions except rgb/rgba/hsl/hsla, no !important.
SAFE_CSS = r"^(?!.*!)(?:[#a-zA-Z0-9.,%\s-]|(?:rgba?|hsla?)\([0-9.,%\s]+\))+$"

_SAFE_HREF = re.compile(SAFE_HREF)
_SAFE_CLASS = re.compile(SAFE_CLASS)
_SAFE_CSS = re.compile(SAFE_CSS)

#: Layout properties take only these values (on top of SAFE_CSS). display never allows anything that
#: could lift an element out of the flow; position and z-index stay off the list entirely.
LENGTH = r"^(auto|0|\d+(\.\d+)?(px|%|rem|em|vw|vh))$"
STYLE_VALUES: dict[str, str] = {
    "display": r"^(block|inline-block|flex|inline-flex|none)$",
    "width": LENGTH,
    "min-width": LENGTH,
    "min-height": LENGTH,
    "gap": LENGTH,
}
_STYLE_VALUES = {k: re.compile(v) for k, v in STYLE_VALUES.items()}
_CONTROL_CHARS = re.compile(r"[\u0000-\u001f]")

AttrName = Literal["href", "title", "aria-label", "alt", "class"]
StyleProp = Literal[
    "color",
    "background-color",
    "font-size",
    "font-weight",
    "font-style",
    "line-height",
    "letter-spacing",
    "text-align",
    "text-decoration",
    "text-transform",
    "padding",
    "padding-top",
    "padding-right",
    "padding-bottom",
    "padding-left",
    "margin",
    "margin-top",
    "margin-right",
    "margin-bottom",
    "margin-left",
    "border",
    "border-color",
    "border-width",
    "border-style",
    "border-radius",
    "box-shadow",
    "max-width",
    "display",
    "width",
    "min-width",
    "min-height",
    "gap",
]
Tag = Literal["span", "p", "strong", "em", "small", "b", "i", "a", "button", "div", "li", "h2", "h3", "h4"]
Position = Literal["beforebegin", "afterbegin", "beforeend", "afterend"]
Selector = Annotated[str, Field(min_length=1, max_length=300)]
Id = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]
PagePath = Annotated[str, Field(pattern=r"^/", max_length=500)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def attr_value_ok(name: str, value: str) -> bool:
    if name == "href":
        return _SAFE_HREF.fullmatch(value) is not None
    if name == "class":
        return _SAFE_CLASS.fullmatch(value) is not None
    return len(value) <= 300 and not _CONTROL_CHARS.search(value)


def _check_styles(styles: dict[str, str]) -> dict[str, str]:
    if not styles:
        raise ValueError("styles is empty")
    for prop, value in styles.items():
        if len(value) > 100 or _SAFE_CSS.fullmatch(value) is None:
            raise ValueError(f"unsafe CSS value for {prop}")
        rule = _STYLE_VALUES.get(prop)
        if rule is not None and rule.fullmatch(value.strip()) is None:
            raise ValueError(f"{prop} does not allow the value {value!r}")
    return styles


class SetText(Strict):
    op: Literal["setText"]
    selector: Selector
    text: Annotated[str, Field(max_length=2000)]


class SetAttr(Strict):
    op: Literal["setAttr"]
    selector: Selector
    name: AttrName
    value: Annotated[str, Field(max_length=2000)]

    @model_validator(mode="after")
    def _safe_value(self) -> SetAttr:
        if not attr_value_ok(self.name, self.value):
            raise ValueError(f"unsafe value for {self.name}")
        return self


class SetStyle(Strict):
    op: Literal["setStyle"]
    selector: Selector
    styles: dict[StyleProp, str]

    @field_validator("styles")
    @classmethod
    def _safe_styles(cls, v: dict[str, str]) -> dict[str, str]:
        return _check_styles(v)


class Hide(Strict):
    op: Literal["hide"]
    selector: Selector


class CreateElement(Strict):
    op: Literal["createElement"]
    #: The existing element the new one is placed relative to.
    selector: Selector
    position: Position
    tag: Tag
    text: Annotated[str, Field(max_length=500)]
    attrs: dict[AttrName, Annotated[str, Field(max_length=2000)]] = Field(default_factory=dict)
    styles: dict[StyleProp, str] | None = None

    @field_validator("attrs")
    @classmethod
    def _safe_attrs(cls, v: dict[str, str]) -> dict[str, str]:
        for name, value in v.items():
            if not attr_value_ok(name, value):
                raise ValueError(f"unsafe value for {name}")
        return v

    @field_validator("styles")
    @classmethod
    def _safe_styles(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        return None if v is None else _check_styles(v)


DomOp = Annotated[SetText | SetAttr | SetStyle | Hide | CreateElement, Field(discriminator="op")]


class ClickGoal(Strict):
    id: Id
    type: Literal["click"]
    selector: Selector


class SubmitGoal(Strict):
    id: Id
    type: Literal["submit"]
    selector: Selector


class PageviewGoal(Strict):
    id: Id
    type: Literal["pageview"]
    path: PagePath


Goal = Annotated[ClickGoal | SubmitGoal | PageviewGoal, Field(discriminator="type")]


class Variant(Strict):
    id: Id
    weight: Annotated[float, Field(gt=0, le=100)]
    ops: Annotated[list[DomOp], Field(max_length=30)]


ExperimentMode = Literal["real", "simulation"]
ExperimentStatus = Literal["draft", "live", "paused", "concluded"]


class Experiment(Strict):
    """real: a real website with real visitors, through the snippet.
    simulation: generated visitors for demos. Never served to the snippet, never accepts snippet
    events, never mixed into real statistics. The mode is set at creation and can't change.
    """

    id: Id
    name: Annotated[str, Field(min_length=1, max_length=200)]
    mode: ExperimentMode
    status: ExperimentStatus
    #: Exact paths, or prefixes ending in "*". The variant is applied only on these pages.
    pages: Annotated[list[PagePath], Field(min_length=1, max_length=20)]
    variants: Annotated[list[Variant], Field(min_length=2, max_length=5)]
    goals: Annotated[list[Goal], Field(min_length=1, max_length=10)]
    primary_goal: Id
    #: The finding this experiment tests, so results flow back into the evidence chain.
    finding_id: Annotated[str, Field(min_length=1)] | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Experiment:
        control = self.variants[0]
        if control.id != "control" or control.ops:
            raise ValueError('the first variant must be "control" with no ops')
        variant_ids = [v.id for v in self.variants]
        if len(set(variant_ids)) != len(variant_ids):
            raise ValueError("variant IDs must be unique")
        goal_ids = [g.id for g in self.goals]
        if len(set(goal_ids)) != len(goal_ids):
            raise ValueError("goal IDs must be unique")
        if self.primary_goal not in goal_ids:
            raise ValueError("primary_goal must name one of the goals")
        return self

    def weights(self) -> dict[str, float]:
        return {v.id: v.weight for v in self.variants}


def snippet_rules() -> dict[str, object]:
    """The subset of these rules the browser snippet enforces again at runtime."""
    return {
        "attrs": list(ALLOWED_ATTRS),
        "styleProps": list(ALLOWED_STYLE_PROPS),
        "tags": list(ALLOWED_TAGS),
        "safeHref": SAFE_HREF,
        "safeClass": SAFE_CLASS,
        "safeCss": SAFE_CSS,
        "styleValues": STYLE_VALUES,
    }
