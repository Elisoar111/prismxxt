"""Unit tests for the agent package: shot, llm and the bounded loop.

Every collaborator is a stub: no CDP socket is opened, no model is called, and
time is injected so the budget tests never sleep.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

import pytest

from studyflow.platforms.xuexitong.browser import vision_search as vs
from studyflow.platforms.xuexitong.browser.agent import llm, loop, shot
from studyflow.platforms.xuexitong.browser.ai import AIError, AISettings


# --------------------------------------------------------------------------- #
# stubs
# --------------------------------------------------------------------------- #
def jpeg_bytes(size: int = 32) -> bytes:
    return b"\xff\xd8\xff" + b"\x00" * max(0, size - 5) + b"\xff\xd9"


def png_bytes(size: int = 32) -> bytes:
    head = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR"
    return head + b"\x00" * max(0, size - len(head) - 8) + b"IEND\xaeB\x60\x82"


class FakeConnection:
    """Returns a captured image and records the CDP parameters."""

    def __init__(self, data: bytes | None = None) -> None:
        self.data = jpeg_bytes() if data is None else data
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def call(self, method: str, params: dict[str, Any] | None = None,
             timeout: float | None = None) -> dict[str, Any]:
        self.calls.append((method, dict(params or {})))
        return {"data": base64.b64encode(self.data).decode("ascii")}


@dataclass
class FakePage:
    """One stub for every script this package evaluates.

    Dispatch is by a distinctive substring of each script, so the tests exercise
    the real script strings rather than a parallel mock protocol.
    """

    connection: FakeConnection = field(default_factory=FakeConnection)
    container: str | None = ".TiMu"
    element_count: int = 1
    rects: list[dict[str, float]] = field(default_factory=lambda: [
        {"x": 20.0, "y": 40.0, "width": 1000.0, "height": 500.0}])
    viewport: dict[str, float] = field(default_factory=lambda: {
        "x": 0.0, "y": 0.0, "width": 800.0, "height": 600.0})
    snap: dict[str, Any] | None = field(default_factory=lambda: {
        "x": 60.0, "y": 80.0, "dist": 12.0, "snapped": True})
    judge: bool = True
    fill: dict[str, int] = field(default_factory=lambda: {"found": 2, "typed": 2})
    submit: bool = True
    save: bool = True
    redactions: list[dict[str, float]] = field(default_factory=lambda: [
        {"x": 1.0, "y": 2.0, "width": 3.0, "height": 4.0}])
    scripts: list[str] = field(default_factory=list)
    mouse_calls: list[tuple[str, float, float]] = field(default_factory=list)
    gate: str = ""

    def evaluate(self, expression: str, *, await_promise: bool = True,
                 timeout: float = 30.0) -> Any:
        self.scripts.append(expression)
        if "words=table[p.want]" in expression:
            return self.judge
        if "var words=" in expression:
            return self.gate
        if "var cands=" in expression:
            return self.container
        if "window.innerWidth" in expression:
            return self.viewport
        if "seen<" in expression:
            match = expression.rsplit("seen<", 1)[1]
            index = int(match.split(")")[0]) if match[:1].isdigit() else 0
            return self.rects[index] if index < len(self.rects) else None
        if "__sfVisible(found[i].el))n++" in expression:
            return self.element_count
        if "return {x:best.x" in expression:
            return self.snap
        if "words=table[p.want]" in expression:
            return self.judge
        if "return {found:inputs.length,typed:typed};" in expression:
            return self.fill
        if "var target=draft||hit" in expression:
            return self.save
        if "hit.click();return true;" in expression:
            return self.submit
        if "layer.appendChild" in expression:
            return self.redactions
        if "old.parentNode.removeChild(old);return true;" in expression:
            return True
        return None

    def mouse(self, kind: str, x: float, y: float, *, button: str = "left",
              clicks: int = 1, delta_y: float = 0.0) -> None:
        self.mouse_calls.append((kind, x, y))


@dataclass
class FakeQuizClient:
    """Stands in for ai.AIClient on the agent's vision path."""

    replies: list[Any] = field(default_factory=list)
    calls: list[tuple[str, bytes | None, float]] = field(default_factory=list)

    def ask(self, prompt: str, *, image_jpeg: bytes | None = None,
            timeout: float = 40.0) -> str:
        self.calls.append((prompt, image_jpeg, timeout))
        if not self.replies:
            return ""
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


def ticking_clock(step: float = 0.0) -> Callable[[], float]:
    """A clock that advances by step on every read, so budgets expire on cue."""
    state = {"now": 0.0}

    def clock() -> float:
        state["now"] += step
        return state["now"]

    return clock


# --------------------------------------------------------------------------- #
# shot: geometry
# --------------------------------------------------------------------------- #
def test_click_gate_returns_the_word_it_pressed() -> None:
    page = FakePage(gate="开始练习")

    assert loop.click_gate(page) == "开始练习"
    assert any("var words=" in script for script in page.scripts)


def test_click_gate_reports_nothing_when_no_button_is_shown() -> None:
    assert loop.click_gate(FakePage(gate="")) == ""


def test_a_paper_behind_a_gate_is_opened_before_answering() -> None:
    """An empty page that is only a start button must not end the run as "no container"."""
    page = FakePage(container=None, gate="开始练习")
    loop.run_agent(FakeQuizClient(), page, loop.quiz_goal(), on_budget="stop")

    # The gate is pressed, and only then does the loop give up on the container.
    gate_at = [i for i, s in enumerate(page.scripts) if "var words=" in s]
    container_at = [i for i, s in enumerate(page.scripts) if "var cands=" in s]
    assert gate_at, "the start button must be pressed"
    assert container_at and gate_at[0] < container_at[-1]


def test_rect_center_and_contains() -> None:
    rect = shot.Rect(x=10.0, y=20.0, width=100.0, height=50.0)
    assert rect.center == (60.0, 45.0)
    assert rect.contains((60.0, 45.0)) is True
    assert rect.contains((0.0, 0.0)) is False


def test_rect_from_js_rejects_an_empty_box() -> None:
    assert shot.Rect.from_js(None) is None
    assert shot.Rect.from_js({"x": 0, "y": 0, "width": 0, "height": 5}) is None
    assert shot.Rect.from_js({"x": 1, "y": 2, "width": 3, "height": 4}) == shot.Rect(
        x=1.0, y=2.0, width=3.0, height=4.0)


def test_to_element_point_clamps_without_translating() -> None:
    box = shot.Rect(x=100.0, y=100.0, width=200.0, height=80.0)
    assert shot.to_element_point((10.0, 20.0), box) == (10.0, 20.0)
    assert shot.to_element_point((900.0, 900.0), box) == (200.0, 80.0)
    assert shot.to_element_point((-5.0, -5.0), box) == (0.0, 0.0)


def test_to_element_point_without_a_box_only_keeps_it_positive() -> None:
    assert shot.to_element_point((-3.0, 7.0), None) == (0.0, 7.0)


# --------------------------------------------------------------------------- #
# shot: image validation
# --------------------------------------------------------------------------- #
def test_validate_image_reads_jpeg_and_png() -> None:
    assert shot.validate_image(jpeg_bytes()) == shot.MIME_JPEG
    assert shot.validate_image(png_bytes()) == shot.MIME_PNG


def test_validate_image_rejects_an_empty_buffer() -> None:
    with pytest.raises(shot.ShotError) as excinfo:
        shot.validate_image(b"")
    assert excinfo.value.code == shot.ERROR_SHOT_EMPTY


def test_validate_image_rejects_unknown_magic() -> None:
    with pytest.raises(shot.ShotError) as excinfo:
        shot.validate_image(b"not an image at all")
    assert excinfo.value.code == shot.ERROR_SHOT_INVALID
    assert excinfo.value.detail == "magic"


def test_validate_image_rejects_a_truncated_jpeg() -> None:
    with pytest.raises(shot.ShotError) as excinfo:
        shot.validate_image(b"\xff\xd8\xff" + b"\x00" * 20)
    assert excinfo.value.detail == "jpeg_truncated"


def test_validate_image_rejects_a_truncated_png() -> None:
    with pytest.raises(shot.ShotError) as excinfo:
        shot.validate_image(b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + b"\x00")
    assert excinfo.value.detail == "png_truncated"


def test_validate_image_enforces_the_byte_cap() -> None:
    oversized = b"\xff\xd8\xff" + b"\x00" * (shot.MAX_SHOT_BYTES + 1) + b"\xff\xd9"
    with pytest.raises(shot.ShotError) as excinfo:
        shot.validate_image(oversized)
    assert excinfo.value.code == shot.ERROR_SHOT_INVALID
    assert excinfo.value.detail.startswith("too_large")


def test_validate_image_checks_the_expected_mime() -> None:
    with pytest.raises(shot.ShotError) as excinfo:
        shot.validate_image(jpeg_bytes(), expect=shot.MIME_PNG)
    assert excinfo.value.detail == "expect:image/png"


# --------------------------------------------------------------------------- #
# shot: capture
# --------------------------------------------------------------------------- #
def test_capture_crops_the_card_and_records_the_scale() -> None:
    page = FakePage()
    taken = shot.capture_quiz_shot(page, selector=".TiMu")
    assert taken is not None
    method, params = page.connection.calls[0]
    assert method == "Page.captureScreenshot"
    assert params["format"] == "jpeg"
    assert params["captureBeyondViewport"] is True
    clip = params["clip"]
    assert (clip["x"], clip["y"], clip["width"], clip["height"]) == (
        20.0, 40.0, 1000.0, 500.0)
    assert clip["scale"] == pytest.approx(shot.MAX_EDGE / 1000.0, rel=1e-3)
    assert taken.scale == pytest.approx(clip["scale"], rel=1e-3)
    assert (taken.width, taken.height) == (shot.MAX_EDGE, 384)
    assert taken.cropped is True
    assert taken.selector == ".TiMu"
    assert taken.mime == shot.MIME_JPEG
    assert (taken.css_width, taken.css_height) == (1000.0, 500.0)


def test_capture_never_upscales_a_small_card() -> None:
    page = FakePage(rects=[{"x": 0.0, "y": 0.0, "width": 300.0, "height": 120.0}])
    taken = shot.capture_quiz_shot(page, selector=".TiMu")
    assert taken is not None
    assert taken.scale == 1.0
    assert (taken.width, taken.height) == (300, 120)


def test_capture_strict_returns_none_instead_of_the_viewport() -> None:
    page = FakePage(rects=[])
    assert shot.capture_quiz_shot(page, selector=".TiMu", strict=True) is None
    assert page.connection.calls == []


def test_capture_falls_back_to_the_viewport_in_lenient_mode() -> None:
    page = FakePage(rects=[])
    taken = shot.capture_quiz_shot(page, selector=".TiMu")
    assert taken is not None
    assert taken.cropped is False
    assert taken.selector == ""


def test_capture_returns_none_when_the_bytes_are_not_an_image() -> None:
    page = FakePage(connection=FakeConnection(data=b"garbage"))
    assert shot.capture_quiz_shot(page, selector=".TiMu") is None


def test_capture_retries_a_failing_first_attempt() -> None:
    class FlakyConnection(FakeConnection):
        def __init__(self) -> None:
            super().__init__()
            self.tries = 0

        def call(self, method: str, params: dict[str, Any] | None = None,
                 timeout: float | None = None) -> dict[str, Any]:
            self.tries += 1
            if self.tries == 1:
                raise RuntimeError("compositor not ready")
            return super().call(method, params, timeout)

    page = FakePage(connection=FlakyConnection())
    assert shot.capture_quiz_shot(page, selector=".TiMu") is not None
    assert page.connection.tries == 2


def test_capture_draws_and_clears_the_redaction_layer() -> None:
    page = FakePage()
    taken = shot.capture_quiz_shot(page, selector=".TiMu", redact=True)
    assert taken is not None
    assert len(taken.redacted) == 1
    assert any("layer.appendChild" in script for script in page.scripts)
    assert any("removeChild(old);return true;" in script for script in page.scripts)


def test_quiz_shot_exposes_a_data_url_and_converts_coordinates() -> None:
    page = FakePage()
    taken = shot.capture_quiz_shot(page, selector=".TiMu")
    assert taken is not None
    assert taken.data_url.startswith("data:image/jpeg;base64,")
    assert taken.to_css((100.0, 100.0))[0] == pytest.approx(
        100.0 / taken.scale, rel=1e-6)
    assert taken.fits((10.0, 10.0)) is True
    assert taken.fits((taken.width + 1.0, 10.0)) is False


# --------------------------------------------------------------------------- #
# llm
# --------------------------------------------------------------------------- #
def test_vision_config_from_settings_keeps_the_endpoint_and_batch() -> None:
    settings = AISettings(enabled=True, base_url="http://127.0.0.1", model="m",
                          api_key="k")
    config = llm.VisionConfig.from_settings(settings)
    assert (config.base_url, config.model, config.effort) == (
        "http://127.0.0.1", "m", "low")
    assert config.batch_size == llm.BATCH_SIZE


def test_normalize_answer_reads_points_and_fills() -> None:
    answer = llm.normalize_answer({"q": 2, "answer": "AC",
                                   "points": [{"x": 1, "y": 2}, {"x": 3, "y": 4}],
                                   "fills": ["one", "two"]})
    assert answer is not None
    assert answer.q == 2
    assert answer.points == ((1.0, 2.0), (3.0, 4.0))
    assert answer.fills == ("one", "two")
    assert answer.unsure is False


def test_normalize_answer_accepts_a_bare_xy_pair() -> None:
    answer = llm.normalize_answer({"q": 1, "answer": "A", "x": 5, "y": 6})
    assert answer is not None
    assert answer.points == ((5.0, 6.0),)


def test_normalize_answer_splits_bar_separated_fills() -> None:
    answer = llm.normalize_answer({"q": 3, "answer": "one|two"})
    assert answer is not None
    assert answer.fills == ("one", "two")


def test_normalize_answer_marks_the_unsure_token() -> None:
    answer = llm.normalize_answer({"q": 1, "answer": "?"})
    assert answer is not None and answer.unsure is True


def test_normalize_answer_rejects_an_object_without_a_number() -> None:
    assert llm.normalize_answer({"answer": "A"}) is None
    assert llm.normalize_answer("not a mapping") is None


def test_extract_answers_repairs_a_trailing_comma() -> None:
    raw = '[{"q":1,"answer":"A","points":[{"x":1,"y":2},]},]'
    answers = llm.extract_answers(raw)
    assert [a.q for a in answers] == [1]


def test_extract_answers_reads_objects_one_by_one_when_the_array_is_broken() -> None:
    raw = 'a {"q":1,"answer":"A"}, b {"q":2,"answer":"B"} c'
    answers = llm.extract_answers(raw)
    assert [(a.q, a.answer) for a in answers] == [(1, "A"), (2, "B")]


def test_extract_answers_on_garbage_is_empty() -> None:
    assert llm.extract_answers("抱歉，我无法识别") == []


def test_shot_input_adapts_a_quiz_shot() -> None:
    page = FakePage()
    taken = shot.capture_quiz_shot(page, selector=".TiMu")
    assert taken is not None
    item = llm.ShotInput.from_shot(taken, q=4)
    assert item.q == 4
    assert item.image == taken.data
    assert (item.width, item.height) == (taken.width, taken.height)
    assert item.cropped is True


def test_ask_requires_a_shot() -> None:
    with pytest.raises(llm.QuizVisionError) as excinfo:
        llm.ask_quiz_by_vision(FakeQuizClient(), [])
    assert excinfo.value.code == llm.ERROR_LLM_INVALID


def test_ask_rejects_an_empty_image() -> None:
    empty = llm.ShotInput(image=b"", width=1, height=1, q=1)
    with pytest.raises(llm.QuizVisionError) as excinfo:
        llm.ask_quiz_by_vision(FakeQuizClient(), [empty])
    assert excinfo.value.code == llm.ERROR_LLM_INVALID


def test_ask_retries_once_then_reports_no_answers() -> None:
    client = FakeQuizClient(replies=["", "still no json"])
    item = llm.ShotInput(image=jpeg_bytes(), width=10, height=10, q=1)
    with pytest.raises(llm.QuizVisionError) as excinfo:
        llm.ask_quiz_by_vision(client, [item])
    assert excinfo.value.code == llm.ERROR_LLM_EMPTY
    assert len(client.calls) == 2


def test_ask_retries_and_then_parses() -> None:
    client = FakeQuizClient(replies=["", '[{"q":1,"answer":"A"}]'])
    item = llm.ShotInput(image=jpeg_bytes(), width=10, height=10, q=1)
    answers = llm.ask_quiz_by_vision(client, [item])
    assert [(a.q, a.answer) for a in answers] == [(1, "A")]
    assert len(client.calls) == 2


def test_ask_wraps_an_ai_error_as_unavailable() -> None:
    client = FakeQuizClient(replies=[AIError("XUEXITONG_AI_UNAVAILABLE")])
    item = llm.ShotInput(image=jpeg_bytes(), width=10, height=10, q=1)
    with pytest.raises(llm.QuizVisionError) as excinfo:
        llm.ask_quiz_by_vision(client, [item])
    assert excinfo.value.code == llm.ERROR_LLM_UNAVAILABLE
    assert excinfo.value.detail == "XUEXITONG_AI_UNAVAILABLE"


def test_ask_sends_one_image_per_request_and_caps_the_timeout() -> None:
    client = FakeQuizClient(replies=['[{"q":1,"answer":"A"}]',
                                     '[{"q":2,"answer":"B"}]'])
    items = [llm.ShotInput(image=jpeg_bytes(), width=10, height=10, q=n)
             for n in (1, 2)]
    answers = llm.ask_quiz_by_vision(client, items, max_ms=30000.0)
    assert [a.answer for a in answers] == ["A", "B"]
    assert len(client.calls) == 2
    assert all(call[2] == pytest.approx(30.0) for call in client.calls)


# --------------------------------------------------------------------------- #
# loop: budget types
# --------------------------------------------------------------------------- #
def test_agent_budget_defaults_are_finite() -> None:
    budget = loop.AgentBudget()
    assert budget.max_steps == 40
    assert budget.max_ms == 240000.0
    assert budget.max_bytes > 0
    assert budget.max_tokens > 0


def test_budget_error_is_a_reasoning_budget_error() -> None:
    error = loop.AgentBudgetError(loop.AGENT_BUDGET_STEPS, "steps", [])
    assert isinstance(error, vs.ReasoningBudgetError)
    assert error.code == loop.AGENT_BUDGET_STEPS


# --------------------------------------------------------------------------- #
# loop: page helpers
# --------------------------------------------------------------------------- #
def test_find_quiz_container_returns_the_matching_selector() -> None:
    assert loop.find_quiz_container(FakePage()) == ".TiMu"
    assert loop.find_quiz_container(FakePage(container=None)) is None


def test_find_quiz_container_survives_a_broken_page() -> None:
    class Broken(FakePage):
        def evaluate(self, expression: str, *, await_promise: bool = True,
                     timeout: float = 30.0) -> Any:
            raise RuntimeError("detached frame")

    assert loop.find_quiz_container(Broken()) is None


def test_count_elements_and_visibility() -> None:
    assert loop.count_elements(FakePage(element_count=3), ".TiMu") == 3
    assert loop.element_visible(FakePage(element_count=1), ".TiMu") is True
    assert loop.element_visible(FakePage(element_count=0), ".TiMu") is False


def test_capture_question_boxes_maps_one_based_numbers() -> None:
    page = FakePage(rects=[{"x": 0.0, "y": 0.0, "width": 10.0, "height": 10.0},
                           {"x": 0.0, "y": 20.0, "width": 10.0, "height": 10.0}])
    boxes = loop.capture_question_boxes(page, ".TiMu", 3)
    assert sorted(boxes) == [1, 2]
    assert boxes[2].y == 20.0


def test_shoot_each_question_skips_the_tall_submit_card() -> None:
    page = FakePage(element_count=2,
                    rects=[{"x": 0.0, "y": 0.0, "width": 300.0, "height": 200.0},
                           {"x": 0.0, "y": 300.0, "width": 300.0, "height": 1400.0}])
    shots = loop.shoot_each_question(page, ".TiMu", 5)
    assert [q for q, _taken in shots] == [1]


def test_click_option_near_point_reports_the_snap() -> None:
    page = FakePage()
    outcome = loop.click_option_near_point(page, (100.0, 120.0),
                                           container=".TiMu", index=0)
    assert outcome.ok is True
    assert outcome.snapped is True
    assert outcome.dist == pytest.approx(12.0)
    assert [kind for kind, _x, _y in page.mouse_calls] == [
        "mouseMoved", "mousePressed", "mouseReleased"]


def test_click_option_near_point_without_a_match_fails_softly() -> None:
    page = FakePage(snap=None)
    outcome = loop.click_option_near_point(page, (10.0, 10.0))
    assert outcome.ok is False
    assert outcome.dist == float("inf")
    assert page.mouse_calls == []


def test_click_judge_by_text_ignores_an_unclear_answer() -> None:
    page = FakePage()
    assert loop.click_judge_by_text(page, "不确定") is False
    assert page.scripts == []


def test_click_judge_by_text_asks_for_the_canonical_token() -> None:
    page = FakePage()
    assert loop.click_judge_by_text(page, "正确") is True
    assert any('"want": "right"' in script for script in page.scripts)


def test_fill_blanks_reports_what_was_written() -> None:
    page = FakePage(fill={"found": 2, "typed": 2})
    outcome = loop.fill_blanks(page, container=".TiMu", index=0,
                               fills=["one", "two"])
    assert (outcome.found, outcome.typed) == (2, 2)
    assert loop.fill_blanks(page, container=".TiMu", index=0, fills=[]) == loop.FillOutcome()


def test_click_submit_reports_success_and_failure() -> None:
    assert loop.click_submit(FakePage(submit=True)) is True
    assert loop.click_submit(FakePage(submit=False)) is False


def test_click_save_reports_success_and_failure() -> None:
    assert loop.click_save(FakePage(save=True)) is True
    assert loop.click_save(FakePage(save=False)) is False


def test_quiz_goal_is_bounded_and_done_when_the_dialog_is_gone() -> None:
    goal = loop.quiz_goal(".TiMu")
    assert goal.max_questions == 20
    assert goal.budget.max_steps == 40
    assert goal.submit is False
    assert goal.save_draft is True
    ctx = loop.AgentCtx(page=FakePage(element_count=0), box=None, shot=None)
    assert goal.done(ctx) is True
    still_open = loop.AgentCtx(page=FakePage(element_count=1), box=None, shot=None)
    assert goal.done(still_open) is False


# --------------------------------------------------------------------------- #
# loop: run_agent
# --------------------------------------------------------------------------- #
def test_run_agent_reports_a_missing_container() -> None:
    result = loop.run_agent(FakeQuizClient(), FakePage(container=None),
                            loop.AgentGoal(name="quiz"))
    assert result.ok is False
    assert result.reason == "未找到题目容器"
    assert result.steps == 0


def test_run_agent_answers_clicks_submits_and_finishes() -> None:
    client = FakeQuizClient(replies=['[{"q":1,"answer":"A","points":[{"x":100,"y":120}]}]'])
    page = FakePage()
    result = loop.run_agent(client, page, loop.AgentGoal(name="quiz"))
    assert result.ok is True
    assert result.answered == 1
    assert result.clicked == 1
    assert result.reason == "目标完成"
    assert any("hit.click();return true;" in script for script in page.scripts)


def test_quiz_goal_answers_without_submitting(monkeypatch) -> None:
    submitted: list[Any] = []
    saved: list[Any] = []
    monkeypatch.setattr(loop, "click_submit", lambda page: submitted.append(page) or True)
    monkeypatch.setattr(loop, "click_save", lambda page: saved.append(page) or True)
    client = FakeQuizClient(replies=['[{"q":1,"answer":"A","points":[{"x":100,"y":120}]}]'])
    result = loop.run_agent(client, FakePage(), loop.quiz_goal())
    assert result.answered == 1
    assert result.reason == "目标完成"
    assert submitted == []
    assert saved != []


def test_run_agent_can_finish_without_completing_the_goal() -> None:
    client = FakeQuizClient(replies=['[{"q":1,"answer":"A","points":[{"x":1,"y":1}]}]'])
    goal = loop.AgentGoal(name="quiz", done=lambda _ctx: False)
    result = loop.run_agent(client, FakePage(), goal)
    assert result.ok is False
    assert result.reason == "已点选但未确认完成"


def test_run_agent_skips_an_unsure_answer() -> None:
    client = FakeQuizClient(replies=['[{"q":1,"answer":"?"}]'])
    result = loop.run_agent(client, FakePage(), loop.AgentGoal(name="quiz"))
    assert result.answered == 1
    assert result.clicked == 0


def test_run_agent_run_out_of_steps_raises_a_budget_error() -> None:
    client = FakeQuizClient(replies=['[{"q":1,"answer":"A"}]'])
    budget = loop.AgentBudget(max_steps=1)
    with pytest.raises(loop.AgentBudgetError) as excinfo:
        loop.run_agent(client, FakePage(), loop.AgentGoal(name="quiz"),
                       budget=budget)
    assert excinfo.value.code == loop.AGENT_BUDGET_STEPS


def test_run_agent_run_out_of_time_raises_a_budget_error() -> None:
    client = FakeQuizClient(replies=['[{"q":1,"answer":"A"}]'])
    budget = loop.AgentBudget(max_steps=99, max_ms=1000.0)
    with pytest.raises(loop.AgentBudgetError) as excinfo:
        loop.run_agent(client, FakePage(), loop.AgentGoal(name="quiz"),
                       budget=budget, clock=ticking_clock(5000.0))
    assert excinfo.value.code == loop.AGENT_BUDGET_TIME


def test_run_agent_run_out_of_tokens_raises_a_budget_error() -> None:
    client = FakeQuizClient(replies=['[{"q":1,"answer":"A"}]'])
    budget = loop.AgentBudget(max_steps=99, max_ms=0.0, max_bytes=0,
                              max_tokens=10)
    with pytest.raises(loop.AgentBudgetError) as excinfo:
        loop.run_agent(client, FakePage(), loop.AgentGoal(name="quiz"),
                       budget=budget)
    assert excinfo.value.code == loop.AGENT_BUDGET_TOKENS


def test_run_agent_can_stop_instead_of_raising() -> None:
    client = FakeQuizClient(replies=['[{"q":1,"answer":"A"}]'])
    budget = loop.AgentBudget(max_steps=99, max_ms=1000.0)
    result = loop.run_agent(client, FakePage(), loop.AgentGoal(name="quiz"),
                            budget=budget, clock=ticking_clock(5000.0),
                            on_budget="stop")
    assert result.ok is False
    assert result.reason.startswith("预算用尽：")
    assert loop.AGENT_BUDGET_TIME in result.reason


def test_run_agent_reports_a_batch_failure_and_continues() -> None:
    client = FakeQuizClient(replies=[AIError("XUEXITONG_AI_UNAVAILABLE")])
    result = loop.run_agent(client, FakePage(), loop.AgentGoal(name="quiz"))
    assert result.ok is False
    assert result.reason == "模型未给出任何答案"


def test_run_agent_reports_a_failed_capture() -> None:
    page = FakePage(element_count=0)
    result = loop.run_agent(FakeQuizClient(), page, loop.AgentGoal(name="quiz"))
    assert result.ok is False
    assert result.reason == "题目截图失败"
