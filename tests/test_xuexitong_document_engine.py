"""Document task points: both measured scroll forms, and when to give up.

The fake page returns one probe payload and records every scroll/drag call, so the
tests pin the *decisions*: how many steps, which form, when "unsupported", when
"left".
"""
from __future__ import annotations

import pytest

from studyflow.platforms.xuexitong.browser.control import TaskAborted
from studyflow.platforms.xuexitong.browser.document import (
    DRAG_ROUNDS,
    DRAG_STEPS,
    MAX_SCROLL_STEPS,
    MIN_SCROLL_STEPS,
    handle_document,
)

CHAPTER_A = "https://mooc1.chaoxing.com/knowledge/cards?clazzid=1&courseid=2&chapterId=777"
CHAPTER_B = "https://mooc1.chaoxing.com/knowledge/cards?clazzid=1&courseid=2&chapterId=888"


class FakeControl:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []
        self.stopped = False
        self.paused = False

    def throw_if_stopped(self) -> None:
        if self.stopped:
            raise TaskAborted()

    def wait_while_paused(self) -> None:
        while self.paused:
            self.sleep(0.2)

    def sleep(self, seconds: float, *, slice_seconds: float = 0.2) -> None:
        self.now += float(seconds)
        self.sleeps.append(float(seconds))


class FakeDocPage:
    def __init__(self, payload, *, urls=None) -> None:
        self.payload = payload
        self.urls = list(urls or [CHAPTER_A])
        self.expressions: list[str] = []
        self.drags: list[tuple] = []

    def url(self) -> str:
        if len(self.urls) > 1:
            return self.urls.pop(0)
        return self.urls[0]

    def evaluate(self, expression, *, await_promise: bool = True, timeout: float = 30.0):
        self.expressions.append(expression)
        if "ch:doc:probe" in expression:
            if isinstance(self.payload, Exception):
                raise self.payload
            return self.payload
        if "ch:doc:scroll" in expression:
            return True
        return None

    def drag(self, x, y_from, y_to, *, steps: int = 16, hold: float = 0.02) -> None:
        self.drags.append((x, y_from, y_to, steps, hold))

    # --- helpers for assertions -----------------------------------------
    def scroll_calls(self) -> list[str]:
        return [e for e in self.expressions if "ch:doc:scroll" in e]


def container(idx=4, sh=3000.0, ch=600.0) -> dict:
    return {"idx": idx, "sh": sh, "ch": ch}


def doc(**kwargs) -> dict:
    # The probe payload is camelCase (it comes straight out of the page script);
    # allow snake_case keywords here because the tests read better that way.
    if "has_media" in kwargs:
        kwargs["hasMedia"] = kwargs.pop("has_media")
    if "win_scroll" in kwargs:
        kwargs["winScroll"] = kwargs.pop("win_scroll")
    base = {
        "path": "top",
        "x": 0.0,
        "y": 0.0,
        "width": 1200.0,
        "height": 800.0,
        "entries": [],
        "winScroll": False,
        "hasMedia": False,
    }
    base.update(kwargs)
    return base


def test_scroll_form_uses_at_least_twelve_steps():
    page = FakeDocPage({"docs": [doc(entries=[container(sh=3000.0, ch=600.0)])]})
    control = FakeControl()
    progress: list[int] = []
    assert handle_document(page, control, on_progress=progress.append) == "scrolled"
    # delta 2400 / 700 -> 4, raised to the measured minimum of 12.
    assert len(page.scroll_calls()) == MIN_SCROLL_STEPS
    # The last step is the bottom of the container.
    assert "T = 1.0" in page.scroll_calls()[-1]
    assert "ENTRIES = [4]" in page.scroll_calls()[-1]
    # Progress is reported about four times, never on every step.
    assert 3 <= len(progress) <= 5
    assert progress[-1] == 100
    # 1.5 s settle + 12 * 0.8 s + drag pass + 3 s final settle.
    assert control.now > 1.5 + 12 * 0.8 + 3.0


def test_scroll_step_count_scales_with_the_hidden_height_and_is_capped():
    page = FakeDocPage({"docs": [doc(entries=[container(sh=200000.0, ch=600.0)])]})
    assert handle_document(page, FakeControl()) == "scrolled"
    assert len(page.scroll_calls()) == MAX_SCROLL_STEPS


def test_window_scroll_document_still_gets_steps():
    page = FakeDocPage({"docs": [doc(winScroll=True)]})
    assert handle_document(page, FakeControl()) == "scrolled"
    assert len(page.scroll_calls()) == MIN_SCROLL_STEPS
    assert "WINSCROLL = true" in page.scroll_calls()[-1]


def test_drag_form_runs_for_an_image_document_and_uses_the_measured_geometry():
    page = FakeDocPage({"docs": [doc(has_media=True)]})
    assert handle_document(page, FakeControl()) == "scrolled"
    assert page.scroll_calls() == []
    assert len(page.drags) == DRAG_ROUNDS
    x, y_from, y_to, steps, hold = page.drags[0]
    assert x == 600.0                      # centre of the 1200 px frame
    assert y_from == pytest.approx(800 * 0.82)
    assert y_to == pytest.approx(800 * 0.18)
    assert steps == DRAG_STEPS
    assert hold == pytest.approx(0.02)
    # Three rounds are identical: each one is a fresh press-drag-release.
    assert page.drags[0] == page.drags[2]


def test_both_forms_run_when_a_container_can_scroll():
    page = FakeDocPage({"docs": [doc(entries=[container()], has_media=True)]})
    assert handle_document(page, FakeControl()) == "scrolled"
    assert page.scroll_calls()
    assert len(page.drags) == DRAG_ROUNDS


def test_unsupported_when_nothing_can_scroll_or_is_media():
    page = FakeDocPage({"docs": [doc()]})
    control = FakeControl()
    assert handle_document(page, control) == "unsupported"
    assert page.scroll_calls() == []
    assert page.drags == []
    # Only the initial lazy-image settle happened.
    assert control.sleeps == [1.5]


def test_unsupported_when_the_probe_cannot_run():
    page = FakeDocPage(RuntimeError("frame is gone"))
    assert handle_document(page, FakeControl()) == "unsupported"


def test_left_when_the_chapter_changes():
    page = FakeDocPage({"docs": [doc(entries=[container()])]}, urls=[CHAPTER_A, CHAPTER_B])
    assert handle_document(page, FakeControl()) == "left"
    assert page.scroll_calls() == []


def test_a_same_chapter_url_rewrite_is_not_left():
    rewritten = (
        "https://mooc1.chaoxing.com/knowledge/cards?clazzid=1&courseid=2&chapterId=777&num=2"
    )
    page = FakeDocPage({"docs": [doc(entries=[container()])]}, urls=[CHAPTER_A, rewritten])
    assert handle_document(page, FakeControl()) == "scrolled"


def test_drag_targets_prefer_the_media_document():
    media = doc(path="top>0", x=100.0, y=50.0, width=800.0, height=600.0, has_media=True)
    plain = doc(path="top>1", x=0.0, y=0.0, width=1200.0, height=800.0, entries=[container()])
    page = FakeDocPage({"docs": [plain, media]})
    assert handle_document(page, FakeControl()) == "scrolled"
    assert page.drags[0][0] == 100.0 + 800.0 / 2.0


def test_stop_is_honoured_promptly():
    page = FakeDocPage({"docs": [doc(entries=[container()])]})
    control = FakeControl()
    control.stopped = True
    with pytest.raises(TaskAborted):
        handle_document(page, control)
