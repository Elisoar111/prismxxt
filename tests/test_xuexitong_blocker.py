"""Blocker dismissal and blocker *detection* must stay two different jobs.

The fake page returns canned results, so what is asserted here is the contract the
rest of the engine depends on: a click count, and a short kind that never carries
dialog text.
"""
from __future__ import annotations

import pytest

from studyflow.platforms.xuexitong.browser.blocker import (
    BLOCK_LOGIN,
    BLOCK_NOTICE,
    BLOCK_VERIFY,
    detect_blocking_dialog,
    dismiss_blockers,
)


class FakeBlockPage:
    def __init__(self, *, dismiss=None, detect=None) -> None:
        self.dismiss_results = list(dismiss or [])
        self.detect_result = detect
        self.expressions: list[str] = []

    def evaluate(self, expression, *, await_promise: bool = True, timeout: float = 30.0):
        self.expressions.append(expression)
        if "ch:block:dismiss" in expression:
            if isinstance(self.dismiss_results, Exception):
                raise self.dismiss_results
            if self.dismiss_results:
                value = self.dismiss_results.pop(0)
                if isinstance(value, Exception):
                    raise value
                return value
            return 0
        if "ch:block:detect" in expression:
            if isinstance(self.detect_result, Exception):
                raise self.detect_result
            return self.detect_result
        return None


def test_dismiss_blockers_returns_the_number_of_clicks():
    page = FakeBlockPage(dismiss=[2, 0])
    assert dismiss_blockers(page) == 2
    assert dismiss_blockers(page) == 0
    assert len(page.expressions) == 2


def test_dismiss_blockers_tolerates_a_page_that_throws():
    page = FakeBlockPage()
    page.dismiss_results = RuntimeError("frame detached")
    assert dismiss_blockers(page) == 0


def test_dismiss_blockers_never_returns_a_negative_or_garbage_count():
    for value in (None, "many", -3):
        page = FakeBlockPage(dismiss=[value])
        assert dismiss_blockers(page) == 0


def test_dismiss_script_covers_the_measured_buttons_and_never_the_confirm_submit_flow():
    page = FakeBlockPage(dismiss=[0])
    dismiss_blockers(page)
    expression = page.expressions[-1]
    for text in ("继续学习", "继续下一节", "我知道了", "确定"):
        assert text in expression
    # The in-video quiz layer's own continue button, not the quiz submit button.
    assert "videoquiz-continue" in expression
    assert "videoquiz-submit" not in expression
    # The autoplay poster button the platform draws over the player.
    assert "prism-big-play-btn" in expression


def test_detect_returns_the_short_kind_for_each_blocker():
    for kind in (BLOCK_VERIFY, BLOCK_NOTICE, BLOCK_LOGIN):
        page = FakeBlockPage(detect={"kind": kind})
        assert detect_blocking_dialog(page) == kind


def test_detect_returns_none_when_the_page_is_clean():
    assert detect_blocking_dialog(FakeBlockPage(detect={"kind": None})) is None
    assert detect_blocking_dialog(FakeBlockPage(detect=None)) is None


def test_detect_rejects_unknown_kinds_and_raw_text():
    # A body string is never a valid answer, and an unknown kind is not a blocker.
    assert detect_blocking_dialog(FakeBlockPage(detect={"kind": "layui-layer"})) is None
    assert detect_blocking_dialog(FakeBlockPage(detect="请输入验证码")) is None


def test_detect_never_leaks_dialog_text_or_a_code():
    page = FakeBlockPage(detect={"kind": "verify", "matched": "扫码 13800138000", "hint": "..."})
    result = detect_blocking_dialog(page)
    assert result == "verify"
    assert "13800138000" not in str(result)
    assert result in (BLOCK_VERIFY, BLOCK_NOTICE, BLOCK_LOGIN)


def test_detect_tolerates_a_page_that_throws():
    page = FakeBlockPage()
    page.detect_result = RuntimeError("navigated away")
    assert detect_blocking_dialog(page) is None


def test_detect_script_checks_the_whole_page_verify_url_first():
    page = FakeBlockPage(detect={"kind": None})
    detect_blocking_dialog(page)
    expression = page.expressions[-1]
    assert "antispider|ShowVerify" in expression
    assert "passport2" in expression
    # The in-video quiz is excluded from the keyword scan on purpose: its question
    # text may contains 验证码 without being a blocker.
    assert ".ans-videoquiz" in expression
