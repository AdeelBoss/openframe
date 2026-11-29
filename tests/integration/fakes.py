"""Stand-in agents with scripted behavior. They emit real catalog events through the real runtime,
so everything around them (bus, Orchestrator, validator) is the production code."""

from __future__ import annotations

import asyncio
import secrets
from dataclasses import dataclass, field

from openframe.agents.auditor import AuditInput, Rejection
from openframe.agents.runtime import AgentError, TaskContext
from openframe.agents.strategist import Question, StrategyInput, StrategyResult
from openframe.browser.crawler import CrawlResult, ScreenshotData
from openframe.schemas.events import Envelope

PNG = bytes.fromhex("89504e470d0a1a0a0000000d494844520000000100000001080600000000")
HTML = """<html><body><section class="hero"><h1 id="headline">Coffee</h1>
<a class="btn" id="a">Shop</a><a class="btn" id="b">Subscribe</a><a class="btn" id="c">Cafés</a></section></body></html>"""


def crawl_result(url: str = "https://shop.example.com/") -> CrawlResult:
    return CrawlResult(
        url=url,
        final_url=url,
        status=200,
        html=HTML,
        text="Coffee Shop Subscribe Cafés",
        metrics={"cta_size_ratio": 1.08, "above_fold_cta_count": 3},
        elements={"desktop": [], "mobile": []},
        screenshots=[
            ScreenshotData("desktop", "desktop", 1440, 900, PNG),
            ScreenshotData("mobile", "mobile", 390, 844, PNG),
        ],
        blocked=[],
        request_count=3,
        duration_ms=500,
    )


def finding(fid: str, *, invented: bool = False) -> dict:
    return {
        "id": fid,
        "category": "conversion",
        "priority": "high",
        "page_url": "https://shop.example.com/",
        "observation": "Hero contains 3 buttons with similar visual weight",
        "evidence": (
            [{"type": "dom", "selector": "#hero-video", "expected_count": 1}]
            if invented
            else [
                {"type": "dom", "selector": "section.hero a.btn", "expected_count": 3},
                {"type": "metric", "name": "cta_size_ratio", "value": 1.08},
            ]
        ),
        "inference": "Visitors face competing choices before the value is clear",
        "heuristic": "single_primary_action",
        "proposed_change": "Keep one primary button and style the others as links",
        "predicted_effect": {"metric": "primary_cta_ctr", "direction": "up"},
    }


class FakeCrawler:
    """Fails ``failures`` times (retryable unless ``blocked``), then returns a fixed page."""

    def __init__(self, failures: int = 0, blocked: bool = False) -> None:
        self.failures = failures
        self.blocked = blocked
        self.calls = 0

    async def crawl(self, url: str) -> CrawlResult:
        from openframe.browser.crawler import CrawlError

        self.calls += 1
        if self.calls <= self.failures:
            raise CrawlError("blocked" if self.blocked else "navigation", "scripted failure")
        return crawl_result(url)


@dataclass
class FakeAuditor:
    first: list[dict] = field(default_factory=lambda: [finding("f_1"), finding("f_2", invented=True)])
    revised: list[dict] = field(default_factory=list)
    answers: list[str] = field(default_factory=list)
    revise_calls: int = 0
    questions: list[str] = field(default_factory=list)

    async def propose(self, audit: AuditInput) -> list[dict]:
        return self.first

    async def revise(self, audit: AuditInput, rejections: list[Rejection]) -> list[dict]:
        self.revise_calls += 1
        return self.revised

    async def answer(self, audit: AuditInput, question: str, findings: list[dict]) -> str:
        self.questions.append(question)
        return (
            self.answers.pop(0) if self.answers else "The selector section.hero a.btn matches 3 elements of equal size."
        )


class FakeStrategist:
    """Returns scripted results in order; afterwards, one hypothesis per verified finding."""

    def __init__(self, script: list[StrategyResult] | None = None) -> None:
        self.script = list(script or [])
        self.inputs: list[StrategyInput] = []

    async def plan(self, data: StrategyInput) -> StrategyResult:
        self.inputs.append(data)
        if self.script:
            return self.script.pop(0)
        ids = [f["finding"]["id"] for f in data.findings]
        return StrategyResult(
            hypotheses=[
                {
                    "finding_ids": ids[:1],
                    "statement": "One primary button lifts clicks on it",
                    "predicted_effect": {"metric": "primary_cta_ctr", "direction": "up"},
                    "ice": {"impact": 8, "confidence": 6, "ease": 9},
                },
                {
                    "finding_ids": ids[:1],
                    "statement": "Shorter headline lifts clicks",
                    "predicted_effect": {"metric": "primary_cta_ctr", "direction": "up"},
                    "ice": {"impact": 4, "confidence": 4, "ease": 9},
                },
            ]
        )


def ask(question: str = "Does f_1 still hold on mobile?", thread_id: str | None = None) -> StrategyResult:
    return StrategyResult(
        question=Question(kind="challenge_finding", ask="auditor", question=question, refs=["f_1"], thread_id=thread_id)
    )


@dataclass
class ScriptedAgent:
    """A generic agent for the roles not built yet. ``failures``: AgentErrors to raise first."""

    actor: str
    failures: list[AgentError] = field(default_factory=list)
    hang_seconds: float = 0
    qa_failures: int = 0
    invalid_output: int = 0
    calls: int = 0

    async def perform(self, ctx: TaskContext) -> list[Envelope]:
        self.calls += 1
        if self.hang_seconds:
            await asyncio.sleep(self.hang_seconds)
        if self.failures:
            raise self.failures.pop(0)
        if self.invalid_output > 0:
            self.invalid_output -= 1
            return [
                ctx.emit(
                    "variant.built",
                    {"variant_id": "v", "hypothesis_id": "h", "finding_ids": ["f_1"], "revision": 0, "ops": []},
                )
            ]  # ops can't be empty
        if self.actor == "builder":
            (hid,) = ctx.input_refs
            vid = f"var_{secrets.token_hex(3)}"
            ctx.result_refs = [vid]
            op = {"op": "setText", "selector": "#a", "text": "Shop this month's beans"}
            return [
                ctx.emit(
                    "variant.built",
                    {"variant_id": vid, "hypothesis_id": hid, "finding_ids": ["f_1"], "revision": 0, "ops": [op]},
                    correlation=hid,
                )
            ]
        if self.actor == "qa_guard":
            screens = {"desktop": "shot_d", "mobile": "shot_m"}
            out = []
            for vid in ctx.input_refs:
                if self.qa_failures > 0:
                    out.append(
                        ctx.emit(
                            "qa.failed",
                            {
                                "variant_id": vid,
                                "screenshots": screens,
                                "checks": [],
                                "reasons": ["Button overlaps the price at 390px"],
                            },
                            correlation=vid,
                        )
                    )
                else:
                    out.append(
                        ctx.emit(
                            "qa.passed", {"variant_id": vid, "screenshots": screens, "checks": []}, correlation=vid
                        )
                    )
            self.qa_failures -= 1
            return out
        if self.actor == "launcher":
            return [
                ctx.emit(
                    "experiment.published",
                    {"experiment_id": "exp_hero", "mode": "real", "config_version": 1, "epoch": 1},
                )
            ]
        if self.actor == "analyst":
            return [
                ctx.emit(
                    "experiment.concluded",
                    {
                        "experiment_id": "exp_hero",
                        "mode": "real",
                        "outcome": "winner",
                        "stop_rule": "p_beat_control",
                        "summary": "B beat control.",
                    },
                )
            ]
        if self.actor == "librarian":
            return [
                ctx.emit(
                    "learning.saved",
                    {
                        "lesson_id": "les_1",
                        "mode": "real",
                        "heuristic": "single_primary_action",
                        "page_type": "home",
                        "effect": "+8% clicks",
                        "experiment_id": "exp_hero",
                    },
                )
            ]
        raise AgentError("tool_error", f"no script for {self.actor}", retryable=False)


def downstream(**overrides: ScriptedAgent) -> list[ScriptedAgent]:
    agents = {name: ScriptedAgent(name) for name in ("builder", "qa_guard", "launcher", "analyst", "librarian")}
    agents.update(overrides)
    return list(agents.values())


# ---- Milestones 4 to 6 --------------------------------------------------------------------------------

from openframe.agents.builder import BuildInput, BuildOutput
from openframe.browser.crawler import PreviewResult, ViewportPreview


class ScriptedBuilder:
    """A BuilderModel returning scripted variants in order (the last one repeats). Records its inputs."""

    def __init__(self, *variants: list[dict]) -> None:
        self.variants = list(variants) or [
            [{"op": "setText", "selector": "#headline", "text": "Fresh beans, roasted Monday"}]
        ]
        self.inputs: list[BuildInput] = []

    async def build(self, data: BuildInput) -> BuildOutput:
        self.inputs.append(data)
        ops = self.variants.pop(0) if len(self.variants) > 1 else self.variants[0]
        return BuildOutput(ops=ops, rationale="Scripted for the test.")


class CleanPreviewer:
    """A previewer reporting a clean change on both viewports (for tests without a browser)."""

    async def preview(self, url: str, ops: list[dict]) -> PreviewResult:
        shot = ScreenshotData("x", "desktop", 10, 10, PNG)
        qa = {
            "overflow": False,
            "page_width": 390,
            "viewport_width": 390,
            "overlaps": [],
            "offscreen": [],
            "low_contrast": [],
        }
        views = [
            ViewportPreview(
                v, shot, shot, [{"index": i, "ok": True, "changed": 1} for i in range(len(ops))], qa, qa, []
            )  # type: ignore[arg-type]
            for v in ("desktop", "mobile")
        ]
        return PreviewResult(url, url, views, [], 5)


# ---- Simulated visitors ----------------------------------------------------------------------------

from openframe.agents.visitor import Decision, Persona
from openframe.browser.visit import PageState


def page_state(url: str = "https://shop.example.com/", note: str = "opened the page") -> PageState:
    return PageState(
        url=url,
        title="Shop",
        screenshot=PNG,
        elements=[{"ref": 1, "tag": "a", "kind": "link", "text": "Shop", "href": "/shop", "on_screen": True}],
        text="Coffee Shop Subscribe",
        scroll_y=0,
        page_height=1200,
        viewport_height=800,
        note=note,
    )


class FakeVisit:
    def __init__(self) -> None:
        self.actions: list[dict] = []
        self.closed = False

    async def act(self, action: dict) -> PageState:
        self.actions.append(action)
        return page_state("https://shop.example.com/shop", f"did {action['action']}")

    async def close(self) -> None:
        self.closed = True


class FakeVisits:
    """A Visits browser without a browser. ``fail_open``: devices whose page won't open."""

    def __init__(self, fail_open: frozenset[str] = frozenset()) -> None:
        self.fail_open = fail_open
        self.visits: list[FakeVisit] = []
        self.ops: list[list[dict] | None] = []

    async def open(self, url: str, device: str, ops: list[dict] | None = None) -> tuple[FakeVisit, PageState]:
        from openframe.browser.crawler import CrawlError

        if device in self.fail_open:
            raise CrawlError("navigation", "scripted failure")
        visit = FakeVisit()
        self.visits.append(visit)
        self.ops.append(ops)
        state = page_state(url)
        if ops:  # the change makes the price visible
            state.text += " Price: 12 EUR"
        return visit, state


class FakeVisitorModel:
    """Each persona clicks once, notes a struggle, and finishes. ``broken_personas`` falls back to defaults."""

    def __init__(self, broken_personas: bool = False, fail_decide: AgentError | None = None) -> None:
        self.broken_personas = broken_personas
        self.fail_decide = fail_decide
        self.goals: list[str | None] = []

    async def personas(self, url: str, page_text: str, goal: str | None, count: int) -> list[Persona]:
        self.goals.append(goal)
        if self.broken_personas:
            raise AgentError("invalid_output", "scripted", retryable=True)
        return [Persona(f"Visitor {i}", "mobile" if i % 2 else "desktop", goal or "Buy coffee") for i in range(count)]

    async def decide(self, persona: Persona, state: PageState, history: list[dict], step: int) -> Decision:
        if self.fail_decide:
            raise self.fail_decide
        if step == 1:
            return Decision("click", "The shop link looks right", ref=1, struggle="The price is not shown anywhere")
        return Decision("done", "I found the shop", success=True)


@dataclass
class SessionCitingAuditor(FakeAuditor):
    """Cites the first simulated visitor's step 1, plus one made-up session that must be rejected."""

    seen_sessions: list[dict] = field(default_factory=list)

    async def propose(self, audit: AuditInput) -> list[dict]:
        self.seen_sessions = audit.sessions
        real = audit.sessions[0]["session_id"] if audit.sessions else "ses_none"
        cited = finding("f_s")
        cited["evidence"] = [
            {"type": "session", "session_id": real, "step": 1},
            {"type": "dom", "selector": "section.hero a.btn", "expected_count": 3},
        ]
        cited["observation"] = "A simulated visitor reported that no price is shown"
        invented = finding("f_x")
        invented["evidence"] = [{"type": "session", "session_id": "ses_madeup", "step": 1}]
        return [finding("f_1"), cited, invented]


class PriceSeekingVisitor(FakeVisitorModel):
    """Finds the price at once when the page shows it; otherwise scrolls, then gives up."""

    async def decide(self, persona: Persona, state: PageState, history: list[dict], step: int) -> Decision:
        if "Price" in state.text:
            return Decision("done", "There is the price", success=True)
        if step == 1:
            return Decision("scroll", "No price here yet", struggle="The price is not shown")
        return Decision("give_up", "I can't find the price")
