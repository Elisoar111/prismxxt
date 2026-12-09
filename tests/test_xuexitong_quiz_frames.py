"""Unit tests for the quiz frame helpers (fake page, no browser, no network)."""
from __future__ import annotations

import pytest

from studyflow.platforms.xuexitong.browser import quiz_frames as qf

SCAN = "@sf-quiz-find-frames"
POPUP = "@sf-quiz-popup"
PROBE = "@sf-quiz-probe-questions"
SCORE = "@sf-quiz-marked-score"


class FakePage:
    """Answers by marker substring; an Exception payload is raised."""

    def __init__(self, responses) -> None:
        self.responses = dict(responses)
        self.expressions: list[str] = []

    def evaluate(self, expression: str, *, timeout: float = 30.0):
        self.expressions.append(expression)
        for marker, payload in self.responses.items():
            if marker in expression:
                if isinstance(payload, BaseException):
                    raise payload
                return payload
        raise AssertionError("unexpected expression: " + expression[:80])


def _scan_payload(frames, *, documents=None, cross=0):
    return {
        "ok": True,
        "documents": len(frames) + 1 if documents is None else documents,
        "crossOrigin": cross,
        "frames": frames,
    }


def _frame(index, href, *, marked=False, quiz=True, reason="url", finished=False):
    return {
        "index": index,
        "href": href,
        "marked": marked,
        "quiz": quiz,
        "reason": reason,
        "finished": finished,
    }


def test_classify_frame_url_prefers_marked():
    assert qf.classify_frame_url(
        "https://mooc1.chaoxing.com/work/selectWorkQuestionYiPiYue?workAnswerId=9"
    ) == "marked"
    assert qf.classify_frame_url("https://x/work/selectWorkQuestion?id=1") == "quiz"
    assert qf.classify_frame_url("https://x/VideoQuestion?x=1") == "quiz"
    assert qf.classify_frame_url("https://x/mycourse/studentstudy?chapterId=1") == "nonquiz"
    assert qf.classify_frame_url("https://x/elsewhere") == "unknown"
    assert qf.classify_frame_url("") == "unknown"
    assert qf.classify_frame_url(None) == "unknown"  # type: ignore[arg-type]


def test_looks_like_quiz_text_is_a_heuristic():
    assert qf.looks_like_quiz_text("请作答以下题目：这是随堂练习的题干内容，请选择。") is True
    assert qf.looks_like_quiz_text("短") is False
    assert qf.looks_like_quiz_text("这是一段很长很长的课程介绍文字，没有任何题目词汇出现。") is False


def test_score_and_full_score_parsing():
    text = "本次成绩 85.5 分  满分：100"
    assert qf.score_from_text(text) == 85.5
    assert qf.full_score_from_text(text) == 100.0
    assert qf.score_from_text("没有分数") is None
    assert qf.full_score_from_text("没有满分", default=120.0) == 120.0
    assert qf.full_score_from_text("满分: 50") == 50.0


def test_per_question_scores_parse_and_default_to_zero():
    assert qf.parse_per_question_scores(["2 分", "0分", "", "abc"]) == (2.0, 0.0, 0.0, 0.0)
    assert qf.parse_per_question_scores("not a list") == tuple()


def test_normalise_text_collapses_whitespace():
    assert qf.normalise_text("  本次成绩\u00a0 90 \n 分 ") == "本次成绩 90 分"


def test_find_quiz_frames_skips_marked_and_finished():
    page = FakePage({SCAN: _scan_payload([
        _frame(0, "https://x/selectWorkQuestionYiPiYue?workAnswerId=1", marked=True),
        _frame(1, "https://x/work/selectWorkQuestion?id=1", finished=True),
        _frame(2, "https://x/VideoQuestion?id=2"),
    ])})
    scan = qf.find_quiz_frames(page)
    assert scan.ok is True
    assert [frame.index for frame in scan.frames] == [2]
    assert scan.documents == 4
    assert len(page.expressions) == 1


def test_find_quiz_frames_keeps_finished_frames_as_a_fallback():
    page = FakePage({SCAN: _scan_payload([
        _frame(0, "https://x/work/selectWorkQuestion?id=1", finished=True),
        _frame(1, "https://x/VideoQuestion?id=2", finished=True),
    ])})
    scan = qf.find_quiz_frames(page)
    assert [frame.index for frame in scan.frames] == [0, 1]


def test_find_quiz_frames_ignores_non_quiz_frames():
    page = FakePage({SCAN: _scan_payload([
        _frame(0, "https://x/mycourse/studentstudy?chapterId=1", quiz=False, reason="none"),
    ])})
    scan = qf.find_quiz_frames(page)
    assert scan.frames == ()
    assert scan.has_frames is False


def test_find_quiz_frames_reports_cross_origin_and_unknown():
    page = FakePage({SCAN: _scan_payload([], documents=3, cross=2)})
    scan = qf.find_quiz_frames(page)
    assert scan.ok is True
    assert scan.cross_origin == 2
    assert scan.frames == ()


def test_find_quiz_frames_survives_a_dead_page():
    page = FakePage({SCAN: RuntimeError("target closed")})
    scan = qf.find_quiz_frames(page)
    assert scan.ok is False
    assert scan.error == qf.ERROR_QUIZ_FRAMES_INVALID
    assert scan.frames == ()


def test_find_quiz_frames_rejects_a_garbage_payload():
    page = FakePage({SCAN: {"ok": False}})
    scan = qf.find_quiz_frames(page)
    assert scan.ok is False


def test_read_marked_quiz_score_reads_the_graded_page():
    page = FakePage({SCORE: {
        "ok": True,
        "marked": True,
        "frameIndex": 2,
        "text": "本次成绩 80 分 满分：100",
        "per": ["8 分", "0 分", "6分"],
    }})
    score = qf.read_marked_quiz_score(page)
    assert score == qf.MarkedScore(score=80.0, full=100.0, wrong=1, total=3, frame_index=2)


def test_read_marked_quiz_score_without_a_marked_frame():
    page = FakePage({SCORE: {"ok": True, "marked": False, "text": "", "per": []}})
    assert qf.read_marked_quiz_score(page) is None


def test_read_marked_quiz_score_without_score_text():
    page = FakePage({SCORE: {
        "ok": True, "marked": True, "frameIndex": 0, "text": "已批阅 无分数", "per": [],
    }})
    assert qf.read_marked_quiz_score(page) is None


def test_read_marked_quiz_score_none_when_page_is_dead():
    page = FakePage({SCORE: TimeoutError("slow")})
    assert qf.read_marked_quiz_score(page) is None


def test_find_quiz_popup_returns_a_selector():
    page = FakePage({POPUP: {
        "ok": True, "found": True, "frameIndex": 1,
        "selector": "#divVideoQuestion",
        "text": "请作答：以下哪一项属于随堂练习",
    }})
    popup = qf.find_quiz_popup(page)
    assert popup == qf.QuizPopup(
        frame_index=1,
        selector="#divVideoQuestion",
        text="请作答：以下哪一项属于随堂练习",
    )


def test_find_quiz_popup_absent_and_degenerate():
    assert qf.find_quiz_popup(FakePage({POPUP: {"ok": True, "found": False}})) is None
    assert qf.find_quiz_popup(FakePage({POPUP: {
        "ok": True, "found": True, "selector": "", "text": "题目",
    }})) is None


def test_probe_questions_marks_plausibility():
    probe = qf.probe_questions(FakePage({PROBE: {
        "ok": True, "matched": 3, "inputs": 5, "frameIndex": 1,
    }}))
    assert probe == qf.QuestionProbe(plausible=True, matched=3, inputs=5, frame_index=1)
    empty = qf.probe_questions(FakePage({PROBE: {
        "ok": True, "matched": 0, "inputs": 0, "frameIndex": -1,
    }}))
    assert empty is not None and empty.plausible is False


def test_is_quiz_page_uses_the_known_job_kind_without_touching_the_page():
    page = FakePage({})
    assert qf.is_quiz_page(page, active_job_kind="video") is False
    assert qf.is_quiz_page(page, active_job_kind="Document") is False
    assert qf.is_quiz_page(page, active_job_kind="quiz") is True
    assert page.expressions == []


def test_is_quiz_page_true_when_a_popup_is_present():
    page = FakePage({
        SCAN: _scan_payload([_frame(0, "https://x/mycourse/studentstudy", quiz=False,
                                   reason="none")]),
        POPUP: {"ok": True, "found": True, "frameIndex": 0,
                "selector": ".layui-layer", "text": "请作答：随堂练习开始"},
    })
    assert qf.is_quiz_page(page) is True


def test_is_quiz_page_falls_back_to_the_question_probe():
    page = FakePage({
        SCAN: _scan_payload([_frame(0, "https://x/work/selectWorkQuestion?id=1")]),
        POPUP: {"ok": True, "found": False},
        PROBE: {"ok": True, "matched": 2, "inputs": 5, "frameIndex": 0},
    })
    assert qf.is_quiz_page(page) is True


def test_is_quiz_page_false_when_nothing_looks_like_a_question():
    page = FakePage({
        SCAN: _scan_payload([]),
        POPUP: {"ok": True, "found": False},
        PROBE: {"ok": True, "matched": 0, "inputs": 0, "frameIndex": -1},
    })
    assert qf.is_quiz_page(page) is False


def test_is_quiz_page_returns_unknown_when_the_page_cannot_be_inspected():
    page = FakePage({SCAN: RuntimeError("detached")})
    assert qf.is_quiz_page(page) is None


def test_is_quiz_page_returns_unknown_when_the_probe_fails():
    page = FakePage({
        SCAN: _scan_payload([]),
        POPUP: {"ok": True, "found": False},
        PROBE: RuntimeError("detached"),
    })
    assert qf.is_quiz_page(page) is None


def test_js_expressions_are_wrapped_and_marked():
    page = FakePage({SCAN: _scan_payload([])})
    qf.find_quiz_frames(page)
    expression = page.expressions[0]
    assert expression.startswith("(function () {")
    assert "// @sf-quiz-find-frames" in expression
    assert "return { ok: true, documents:" in expression
    assert "SF_QF_QUIZ_URL" in expression


def test_frame_dataclass_defaults():
    frame = qf.QuizFrame(index=3, href="https://x")
    assert frame.reason == qf.REASON_NONE
    assert frame.marked is False and frame.quiz is False and frame.finished is False
