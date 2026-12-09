"""The one-shot answer path: no browser of its own, and no invented success."""
from __future__ import annotations

import pytest

from studyflow.platforms.xuexitong.browser import ai as browser_ai
from studyflow.platforms.xuexitong.browser import cdp as browser_cdp
from studyflow.platforms.xuexitong.browser import quiz_action
from studyflow.services import bridge


class FakeSettings:
    """AISettings exposes usable as a property; a method here would read as truthy."""

    def __init__(self, usable: bool = True) -> None:
        self._usable = usable

    @property
    def usable(self) -> bool:
        return self._usable


class FakePage:
    def __init__(self) -> None:
        self.connection = object()


def test_attach_page_reports_no_page_instead_of_starting_a_browser(monkeypatch):
    monkeypatch.setattr(quiz_action.launcher, "automation_targets", lambda port: [])
    with pytest.raises(quiz_action.QuizActionError) as caught:
        quiz_action.attach_page(port=9222, wait=0.0)
    assert caught.value.code == quiz_action.ERROR_NO_PAGE


def test_attach_page_uses_the_chaoxing_tab(monkeypatch):
    target = type("Target", (), {"url": "https://mooc1.chaoxing.com/x", "websocket_url": "ws://127.0.0.1:9222/devtools/page/1"})()
    opened: list[str] = []

    class FakeConnection:
        def __init__(self, websocket_url: str) -> None:
            opened.append(websocket_url)

        def call(self, method, params=None, timeout=None):
            return {}

    monkeypatch.setattr(quiz_action.launcher, "automation_targets", lambda port: [target])
    monkeypatch.setattr(browser_cdp, "Connection", FakeConnection)
    page = quiz_action.attach_page(port=9222, wait=0.0)
    assert isinstance(page, browser_cdp.Page)
    assert opened == ["ws://127.0.0.1:9222/devtools/page/1"]


def test_attach_page_prefers_the_paper_tab_over_the_course_list(monkeypatch):
    def target(url: str, ws: str):
        return type("Target", (), {"url": url, "websocket_url": ws})()

    tabs = [target("https://mooc2-ans.chaoxing.com/mooc2-ans/visit/courselistdata", "ws://127.0.0.1:9222/devtools/page/1"),
            target("https://mooc1.chaoxing.com/mooc-ans/work/doHomeWorkNew?workId=9", "ws://127.0.0.1:9222/devtools/page/2")]
    opened: list[str] = []

    class FakeConnection:
        def __init__(self, websocket_url: str) -> None:
            opened.append(websocket_url)

        def call(self, method, params=None, timeout=None):
            return {}

    monkeypatch.setattr(quiz_action.launcher, "automation_targets", lambda port: tabs)
    monkeypatch.setattr(browser_cdp, "Connection", FakeConnection)
    quiz_action.attach_page(port=9222, wait=0.0)
    assert opened == ["ws://127.0.0.1:9222/devtools/page/2"]


def test_answer_current_refuses_an_unknown_mode():
    with pytest.raises(ValueError):
        quiz_action.answer_current(mode="yolo", settings=FakeSettings())


def test_answer_current_reports_the_disabled_channel():
    # The channel is checked before the page: with no answer channel there is nothing to
    # attach for, and the error must name the setting rather than a missing page.
    with pytest.raises(browser_ai.AIError) as caught:
        quiz_action.answer_current(settings=FakeSettings(usable=False))
    assert str(caught.value) == browser_ai.ERROR_AI_DISABLED


def test_answer_current_answers_the_given_page_and_normalises_the_result(monkeypatch):
    seen: dict = {}

    def fake_answer(page, control, client, *, mode):
        seen["page"] = page
        seen["mode"] = mode
        return {"status": "answered", "answered": 3, "total": 4, "reason": "coverage_low"}

    monkeypatch.setattr(quiz_action, "answer_chapter_quiz", fake_answer)
    page = FakePage()
    result = quiz_action.answer_current(mode="assist", page=page,
                                        settings=FakeSettings())
    assert seen["page"] is page and seen["mode"] == "assist"
    assert result == {"mode": "assist", "status": "answered", "answered": 3,
                      "total": 4, "reason": "coverage_low"}


def test_bridge_routes_the_one_shot_answer(monkeypatch):
    monkeypatch.setattr(quiz_action, "answer_or_operate",
                        lambda mode: {"mode": mode, "status": "answered", "answered": 1,
                                      "total": 1, "reason": "assist_ready"})
    reply = bridge.dispatch({"id": "q1", "version": 1,
                             "operation": "xuexitong.quiz.answer", "mode": "assist"})
    assert reply["ok"] is True
    assert reply["data"]["status"] == "answered"


def test_bridge_rejects_an_unknown_mode():
    reply = bridge.dispatch({"id": "q2", "version": 1,
                             "operation": "xuexitong.quiz.answer", "mode": "auto2"})
    assert reply["ok"] is False
    assert reply["error"] == "INVALID_REQUEST"


def test_bridge_reports_an_unreachable_page(monkeypatch):
    def fail(mode):
        raise quiz_action.QuizActionError(quiz_action.ERROR_NO_PAGE, "no page")

    monkeypatch.setattr(quiz_action, "answer_or_operate", fail)
    reply = bridge.dispatch({"id": "q3", "version": 1,
                             "operation": "xuexitong.quiz.answer"})
    assert reply["ok"] is False
    assert reply["error"] == quiz_action.ERROR_NO_PAGE

def test_a_readable_paper_never_reaches_the_agent(monkeypatch):
    calls = []
    monkeypatch.setattr(quiz_action, "answer_current",
                        lambda **kwargs: {"mode": "assist", "status": "answered",
                                          "answered": 2, "total": 3, "reason": ""})
    monkeypatch.setattr(quiz_action, "answer_with_agent",
                        lambda **kwargs: calls.append(kwargs) or {"answered": 9})
    result = quiz_action.answer_or_operate(mode="assist")

    assert result["answered"] == 2
    assert calls == []


def test_an_unreadable_page_is_handed_to_the_agent(monkeypatch):
    monkeypatch.setattr(quiz_action, "answer_current",
                        lambda **kwargs: {"mode": "assist", "status": "unsupported",
                                          "answered": 0, "total": 0, "reason": "no_questions"})
    monkeypatch.setattr(quiz_action, "answer_with_agent",
                        lambda **kwargs: {"status": "answered", "answered": 2,
                                          "total": 2, "reason": ""})
    result = quiz_action.answer_or_operate(mode="assist")

    assert result["answered"] == 2
    assert result["fallback"] == "agent"


def test_a_page_with_no_questions_still_reports_the_agent_reason(monkeypatch):
    monkeypatch.setattr(quiz_action, "answer_current",
                        lambda **kwargs: {"mode": "assist", "status": "unsupported",
                                          "answered": 0, "total": 0, "reason": "no_questions"})
    monkeypatch.setattr(quiz_action, "answer_with_agent",
                        lambda **kwargs: {"status": "unsupported", "answered": 0,
                                          "total": 0, "reason": "未找到题目容器"})
    result = quiz_action.answer_or_operate(mode="assist")

    assert result["answered"] == 0
    assert result["reason"] == "no_questions"
    assert result["agent"] == "未找到题目容器"


def test_a_marked_paper_is_never_reworked(monkeypatch):
    calls = []
    monkeypatch.setattr(quiz_action, "answer_current",
                        lambda **kwargs: {"mode": "assist", "status": "unsupported",
                                          "answered": 0, "total": 0, "reason": "marked_attempt"})
    monkeypatch.setattr(quiz_action, "answer_with_agent",
                        lambda **kwargs: calls.append(kwargs) or {"answered": 9})
    result = quiz_action.answer_or_operate(mode="assist")

    assert result["reason"] == "marked_attempt"
    assert calls == []

