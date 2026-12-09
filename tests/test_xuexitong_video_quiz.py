"""In-video popup quiz tests: fake page, no browser, no network."""
from __future__ import annotations

import json

import pytest

from studyflow.platforms.xuexitong.browser.ai import AIClient, AISettings
from studyflow.platforms.xuexitong.browser.video_quiz import handle_popup_quiz

CALL_READ = "JSON.stringify(vqRead"
CALL_OPTION = "return vqClickOption("
CALL_SUBMIT = "return vqClickSubmit("
CALL_SETTLE = "return vqSettle()"


class FakeControl:
    def __init__(self) -> None:
        self.slept: list[float] = []
        self.paused = False

    def throw_if_stopped(self) -> None:
        return None

    def wait_while_paused(self) -> None:
        while self.paused:
            self.sleep(0.2)

    def sleep(self, seconds: float, *, slice_seconds: float = 0.2) -> None:
        self.slept.append(seconds)


class FakeClient:
    def __init__(self, choice: int | None = 0, multi: list[int] | None = None):
        self.choice = choice
        self.multi = list(multi or [])
        self.calls: list[tuple[str, tuple[str, ...]]] = []
        self.multi_calls: list[tuple[str, tuple[str, ...]]] = []

    def answer_choice(self, question, options, *, image_jpeg=None):
        self.calls.append((question, tuple(options)))
        return self.choice

    def answer_multi(self, question, options, *, image_jpeg=None):
        self.multi_calls.append((question, tuple(options)))
        return self.multi


class PopupPage:
    """Returns the queued popup states in order, the last one repeating."""

    def __init__(self, states) -> None:
        self.states = states
        self.calls: list[str] = []
        self.clicks: list[str] = []
        self.reads = 0
        self.settled = 0

    def evaluate(self, expression, *, await_promise=True, timeout=30.0):
        self.calls.append(expression)
        if CALL_READ in expression:
            index = min(self.reads, len(self.states) - 1)
            self.reads += 1
            return json.dumps(self.states[index], ensure_ascii=False)
        if CALL_OPTION in expression:
            self.clicks.append(expression.rsplit("vqClickOption(", 1)[1].split(")", 1)[0].strip('"'))
            return True
        if CALL_SUBMIT in expression:
            self.clicks.append("SUBMIT")
            return True
        if CALL_SETTLE in expression:
            self.settled += 1
            return "clicked"
        raise AssertionError("unexpected expression: " + expression[:80])


def popup_state(options=(("A", "正确"), ("B", "错误")), kind: str = "judge",
                submit: bool = True, feedback: str = "", stem: str = "1+1=2 对吗？") -> dict:
    return {
        "present": True,
        "submitVisible": submit,
        "feedback": feedback,
        "kind": kind,
        "stem": stem,
        "options": [{"L": letter, "text": text, "type": "radio"} for letter, text in options],
    }


def test_no_overlay_returns_promptly():
    page = PopupPage([{"present": False}])
    result = handle_popup_quiz(page, FakeControl(), FakeClient())
    assert result == {"handled": False, "answered": False, "reason": "no_popup"}
    assert page.reads == 2, "one probe plus one short confirmation"
    assert page.clicks == []


def test_single_choice_is_clicked_and_not_submitted_in_assist_mode():
    page = PopupPage([popup_state()])
    client = FakeClient(choice=1)
    result = handle_popup_quiz(page, FakeControl(), client)
    assert result == {"handled": True, "answered": True, "reason": "assist_ready"}
    assert page.clicks == ["B"]
    assert client.calls[0][0] == "1+1=2 对吗？"
    assert client.calls[0][1] == ("正确", "错误")


def test_auto_mode_submits_and_a_vanished_overlay_counts_as_correct():
    page = PopupPage([popup_state(), {"present": False}])
    result = handle_popup_quiz(page, FakeControl(), FakeClient(choice=0), mode="auto")
    assert result == {"handled": True, "answered": True, "reason": "correct"}
    assert page.clicks == ["A", "SUBMIT"]


class StubChannel(AIClient):
    """A real AIClient whose network call is replaced by a fixed reply."""

    def __init__(self, reply: str) -> None:
        super().__init__(AISettings())
        self.reply = reply

    def ask(self, prompt, *, image_jpeg=None, timeout=30.0):
        return self.reply


def test_a_one_letter_multi_reply_is_not_clicked():
    # parse_multi refuses a single letter: a multi-select needs at least two.
    page = PopupPage([popup_state(options=(("A", "甲"), ("B", "乙"), ("C", "丙")), kind="multi"),
                      {"present": False}])
    result = handle_popup_quiz(page, FakeControl(), StubChannel("B"), mode="auto")
    assert result == {"handled": True, "answered": False, "reason": "no_confident_answer"}
    assert page.clicks == []


def test_a_two_letter_multi_reply_clicks_both_options():
    page = PopupPage([popup_state(options=(("A", "甲"), ("B", "乙"), ("C", "丙")), kind="multi"),
                      {"present": False}])
    result = handle_popup_quiz(page, FakeControl(), StubChannel("AC"), mode="auto")
    assert result == {"handled": True, "answered": True, "reason": "correct"}
    assert page.clicks == ["A", "C", "SUBMIT"]


def test_multi_choice_overlay_clicks_every_letter_and_submits():
    page = PopupPage([popup_state(options=(("A", "甲"), ("B", "乙"), ("C", "丙")), kind="multi"),
                      {"present": False}])
    client = FakeClient(multi=[0, 2])
    result = handle_popup_quiz(page, FakeControl(), client, mode="auto")
    assert result == {"handled": True, "answered": True, "reason": "correct"}
    assert page.clicks == ["A", "C", "SUBMIT"]
    assert client.calls == [], "a multi-select never asks for a single index"
    assert client.multi_calls[0][1] == ("甲", "乙", "丙")


def test_multi_choice_in_assist_mode_still_submits_inside_the_overlay():
    # The overlay is modal during playback: leaving it open would keep the video
    # paused, so assist clicks and submits the same way auto does.
    page = PopupPage([popup_state(options=(("A", "甲"), ("B", "乙")), kind="multi"),
                      {"present": False}])
    result = handle_popup_quiz(page, FakeControl(), FakeClient(multi=[0, 1]), mode="assist")
    assert result["reason"] == "correct"
    assert page.clicks == ["A", "B", "SUBMIT"]


def test_unparsable_answer_is_never_clicked():
    page = PopupPage([popup_state()])
    result = handle_popup_quiz(page, FakeControl(), FakeClient(choice=None), mode="auto")
    assert result == {"handled": True, "answered": False, "reason": "no_confident_answer"}
    assert page.clicks == []


def test_hidden_submit_button_means_already_answered():
    page = PopupPage([popup_state(submit=False)])
    result = handle_popup_quiz(page, FakeControl(), FakeClient())
    assert result == {"handled": True, "answered": False, "reason": "already_answered"}
    assert page.settled == 1
    assert page.clicks == []


def test_wrong_judge_answer_is_retried_once():
    states = [popup_state(), popup_state(feedback="incorrect"), {"present": False}]
    page = PopupPage(states)
    result = handle_popup_quiz(page, FakeControl(), FakeClient(choice=0), mode="auto")
    assert result["reason"] == "correct_retry"
    assert page.clicks == ["A", "SUBMIT", "B", "SUBMIT"]


def test_wrong_multi_option_answer_is_not_retried():
    three = (("A", "甲"), ("B", "乙"), ("C", "丙"))
    states = [popup_state(options=three, kind="single"),
              popup_state(options=three, feedback="incorrect")]
    page = PopupPage(states)
    result = handle_popup_quiz(page, FakeControl(), FakeClient(choice=0), mode="auto")
    assert result["reason"] == "incorrect"
    assert page.clicks == ["A", "SUBMIT"]


def test_invalid_mode_is_rejected():
    with pytest.raises(ValueError):
        handle_popup_quiz(PopupPage([{"present": False}]), FakeControl(), FakeClient(), mode="auto2")
