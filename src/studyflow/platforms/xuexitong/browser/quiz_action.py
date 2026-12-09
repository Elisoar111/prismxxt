"""Answer the quiz that is already on screen, for the one-shot button.

The automation engine drives a whole course and brings its own browser window;
this path is for the paper the user has open right now. It attaches to whichever
chaoxing page is showing and never navigates, so pressing the button cannot move
the user somewhere else, cannot resume a run, and reports nothing as progress.
"""
from __future__ import annotations

import time
from typing import Any

from studyflow.platforms.xuexitong.browser import cdp as browser_cdp
from studyflow.platforms.xuexitong.browser import launcher
from studyflow.platforms.xuexitong.browser.ai import (
    ERROR_AI_DISABLED,
    AIClient,
    AIError,
    load_settings,
)
from studyflow.platforms.xuexitong.browser.control import TaskControl
from studyflow.platforms.xuexitong.browser.quiz import (
    MODE_ASSIST,
    MODE_AUTO,
    MODES,
    answer_chapter_quiz,
)

ERROR_NO_PAGE = "XUEXITONG_QUIZ_PAGE_UNAVAILABLE"
ATTACH_SECONDS = 8.0


class QuizActionError(Exception):
    """No page was reached at all, so nothing was read and nothing was answered."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = str(code)


# Long enough not to match a host name: "mooc1.chaoxing.com/work/..." and
# "mooc2-ans.chaoxing.com/mooc2-ans/visit/courselistdata" must not both hit.
PAPER_HINTS = ("dowork", "dohomework", "selectworkquestion", "work/index", "/exam/",
               "exam-test", "examtopic", "practice", "mooc2-ans/work", "/quiz")


def _pick_target(targets: list[Any]) -> Any:
    """The most likely paper tab among the open chaoxing tabs.

    A run or the user usually has several tabs open; answering the course list
    reports "no questions" and looks like a broken button. Paper URLs are tried
    first, then whatever is left.
    """
    if not targets:
        return None
    for target in targets:
        url = str(getattr(target, "url", "") or "").lower()
        if any(hint in url for hint in PAPER_HINTS):
            return target
    return targets[0]


def attach_page(*, port: int = browser_cdp.DEFAULT_PORT,
                wait: float = ATTACH_SECONDS) -> browser_cdp.Page:
    """The chaoxing page the user is looking at.

    The browser is never started from here: answering a page the user did not
    open would answer the wrong paper. Several tabs may be open, so the paper
    tab is preferred over the course list.
    """
    deadline = time.monotonic() + max(0.0, float(wait))
    while True:
        try:
            targets = [t for t in launcher.automation_targets(port)
                       if launcher.is_learning_page(t.url)]
        except browser_cdp.CDPError:
            targets = []
        target = _pick_target(targets)
        if target is not None:
            connection = browser_cdp.Connection(target.websocket_url)
            return browser_cdp.Page(connection)
        if time.monotonic() >= deadline:
            raise QuizActionError(ERROR_NO_PAGE, "没有正在打开的学习通页面")
        time.sleep(0.5)


def answer_current(*, mode: str = MODE_ASSIST, page: Any = None,
                   control: Any = None, settings: Any = None,
                   port: int = browser_cdp.DEFAULT_PORT) -> dict[str, Any]:
    """Answer the open paper and report what the engine actually did."""
    if mode not in MODES:
        raise ValueError("INVALID_XUEXITONG_QUIZ_MODE")
    prepared = settings if settings is not None else load_settings()
    if not prepared.usable:
        raise AIError(ERROR_AI_DISABLED)
    target = page if page is not None else attach_page(port=port)
    owner = control if control is not None else TaskControl()
    result = answer_chapter_quiz(target, owner, AIClient(prepared), mode=mode)
    return {
        "mode": mode,
        "status": str(result.get("status") or ""),
        "answered": int(result.get("answered") or 0),
        "total": int(result.get("total") or 0),
        "reason": str(result.get("reason") or "")[:120],
    }


#: Reasons that mean "the selector-driven engine found nothing here". Only these fall
#: through to the vision agent: a paper it DID read is never re-clicked by a model.
_FALLBACK_REASONS = ("no_questions", "answer_failed", "no_confident_answer", "ai_unavailable")


def answer_with_agent(*, mode: str = MODE_ASSIST, page: Any = None,
                      control: Any = None, settings: Any = None,
                      port: int = browser_cdp.DEFAULT_PORT,
                      done_selector: str = "") -> dict[str, Any]:
    """Work the page the way a person would: look at it, decide, click once, repeat.

    This is the fallback for the pages the selector engine does not recognise (an
    unfamiliar 弹题, a layout change, a gate that needs one click first). It is
    bounded by the agent budget, stops the moment the goal looks finished, and
    never navigates: it drives the page the user already has open.
    """
    from studyflow.platforms.xuexitong.browser.agent import (
        AgentBudgetError,
        quiz_goal,
        run_agent,
    )

    if mode not in MODES:
        raise ValueError("INVALID_XUEXITONG_QUIZ_MODE")
    prepared = settings if settings is not None else load_settings()
    if not prepared.usable:
        raise AIError(ERROR_AI_DISABLED)
    target = page if page is not None else attach_page(port=port)
    owner = control if control is not None else TaskControl()
    client = AIClient(prepared)
    try:
        result = run_agent(client, target,
                           quiz_goal(done_selector, submit=mode == MODE_AUTO),
                           on_budget="stop", checkpoint=owner.throw_if_stopped)
    except AgentBudgetError as exc:
        return {"status": "unsupported", "answered": 0, "total": 0, "reason": exc.code}
    return {
        "status": "answered" if result.answered else "unsupported",
        "answered": int(result.answered),
        "total": int(result.answered + result.clicked),
        "reason": str(result.reason or "")[:120],
    }


def answer_or_operate(*, mode: str = MODE_ASSIST, page: Any = None,
                      control: Any = None, settings: Any = None,
                      port: int = browser_cdp.DEFAULT_PORT) -> dict[str, Any]:
    """The button's single entry: read the paper, and only if it is unreadable, operate.

    Keeping the two paths behind one entry is what makes the button predictable:
    the fast, cheap, exact path always gets the first try, and the model-driven
    path is only paid for on a page that would otherwise have ended in
    "无法答题".
    """
    result = answer_current(mode=mode, page=page, control=control,
                            settings=settings, port=port)
    if result.get("answered"):
        return result
    if str(result.get("reason") or "") not in _FALLBACK_REASONS:
        return result
    try:
        operated = answer_with_agent(mode=mode, page=page, control=control,
                                     settings=settings, port=port)
    except AIError as exc:
        result["reason"] = "ai_disabled" if exc.code == ERROR_AI_DISABLED else "ai_unavailable"
        return result
    except Exception:
        return result
    if operated.get("answered"):
        operated["fallback"] = "agent"
        return operated
    result["agent"] = str(operated.get("reason") or "")
    return result
