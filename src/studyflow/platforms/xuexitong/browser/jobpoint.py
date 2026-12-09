"""Task-point measurement for one Xuexitong chapter.

The platform offers several tempting numbers for "how much is left", and all of them are
wrong in a way that matters:

* `input[name="jobUnfinishCount"]` / `.jobUnfinishCount` do not exist on the studentstudy
  page any more, so reading them silently yields nothing at all.
* `window.getJobCount()` sums those missing inputs and therefore always reports 0.
* `input.knowledgeJobCount` is the *completed* count of one chapter, not its total: an
  unfinished chapter shows 1 while its own text says 11 task points, and the number in that
  text is the pending total of the whole course.
* the "已完成任务点: d/t" line is course-wide, not per chapter.

So nothing here reads an aggregate. A task point is enumerated from the chapter's own
structure - the `ul.prev_ul` tab row that paginates a chapter (one `li` per task point,
numbered by the first argument of `changeDisplayContent`) or, on old pages that do not
paginate, the `.ans-attach-ct` cards that carry an `.ans-job-icon`. Completion is then
counted over that list, and the platform counters are only ever read for diagnostics
(:func:`platform_counters`), never for a decision.

This module holds the measurement, not the driving: the orchestrator decides what to do
with a chapter, and the page layer (:mod:`.chaoxing`) knows how to move the page.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .chaoxing import KIND_UNKNOWN, XuexitongPage, XuexitongPageError

__all__ = [
    "JobPoint",
    "chapter_completion",
    "enumerate_task_points",
    "platform_counters",
    "unfinished_task_points",
]


@dataclass(frozen=True)
class JobPoint:
    """One task point of the open chapter, as the page states it.

    `uid` is stable for one page session and is what the caller stores in its progress
    record; `tab_index` is the `changeDisplayContent` index (1-based), or 0 when the
    chapter does not paginate and the task point is a card on the page itself.
    """

    uid: str
    label: str
    kind: str
    done: bool
    tab_index: int


def _as_page(subject: Any) -> XuexitongPage:
    """Accept a XuexitongPage or a bare page object and normalise to the former.

    Both are accepted because the orchestrator sometimes holds the raw page (right after
    the browser opened) and sometimes the page layer.
    """
    if isinstance(subject, XuexitongPage):
        return subject
    return XuexitongPage(subject)


def enumerate_task_points(subject: Any) -> list[JobPoint]:
    """Every task point of the open chapter, finished and unfinished, in page order.

    No tab is opened and nothing is clicked: the tab row already names every task point,
    including the quiz that is lazy-loaded and therefore absent from the DOM until its own
    tab is displayed (AGENTS.md 事实4). That is why the tab list, not the card list, is the
    primary source - the cards alone would report a two-task-point chapter as a
    one-task-point chapter and cheerfully call it finished.

    A chapter that does not paginate falls back to its cards, which are only what has been
    rendered so far: there the total is a lower bound, never an upper one.
    """
    rows = _as_page(subject).task_points()
    points: list[JobPoint] = []
    for row in rows:
        points.append(
            JobPoint(
                uid=str(row.get("uid") or ""),
                label=str(row.get("label") or ""),
                kind=str(row.get("kind") or KIND_UNKNOWN),
                done=bool(row.get("done")),
                tab_index=int(row.get("tab_index") or 0),
            )
        )
    return points


def unfinished_task_points(subject: Any) -> list[JobPoint]:
    """The task points that still have work, in page order.

    A point that reports itself undone is taken at its word even when every other point is
    finished: the platform writes the completion marker asynchronously, and a premature
    "all done" is exactly what skipped a 章节测验 for good in the reference.
    """
    return [point for point in enumerate_task_points(subject) if not point.done]


def chapter_completion(subject: Any) -> tuple[int, int]:
    """(finished, total) task points of the open chapter, measured from its own list.

    Returns (0, 0) when the page shows no task point at all. The caller must read that as
    "nothing measured", never as "chapter done" - an empty chapter is not a finished one.
    """
    points = enumerate_task_points(subject)
    finished = len([point for point in points if point.done])
    return finished, len(points)


# Top document only: the counters live on the studentstudy page itself, and the cards
# frame has no such inputs. Reading inside frames as well would only add ambiguity.
_AGGREGATES_JS = r"""(function () {
  /* @sf-aggregates */
  function num(v) {
    var n = parseInt(String(v == null ? "" : v).trim(), 10);
    return isFinite(n) ? n : null;
  }
  var box = document.querySelector('input[name="jobUnfinishCount"]');
  var span = document.querySelector(".jobUnfinishCount");
  var know = document.querySelector("input.knowledgeJobCount");
  var body = (document.body && (document.body.innerText || "")) || "";
  var m = /已完成任务点[:：]\s*(\d+)\s*\/\s*(\d+)/.exec(body);
  var counted = null;
  if (typeof window.getJobCount === "function") {
    try { counted = num(window.getJobCount()); } catch (e) { counted = null; }
  }
  return {
    jobUnfinishCount: box ? num(box.value) : (span ? num(span.textContent) : null),
    getJobCount: counted,
    knowledgeJobCount: know ? num(know.value) : null,
    catalogProgress: m ? [num(m[1]), num(m[2])] : null
  };
})()"""

_EMPTY_COUNTERS = {
    "jobUnfinishCount": None,
    "getJobCount": None,
    "knowledgeJobCount": None,
    "catalogProgress": None,
}


def platform_counters(subject: Any) -> dict:
    """The platform's own counters, for diagnostics only.

    Never use these to decide anything - see the module docstring for the measurement that
    disproves each of them. A value is None when the page does not publish it, which is a
    fact about the page rather than an error.
    """
    page = _as_page(subject)
    try:
        state = page._eval(_AGGREGATES_JS)
    except XuexitongPageError:
        return dict(_EMPTY_COUNTERS)
    if not isinstance(state, dict):
        return dict(_EMPTY_COUNTERS)
    out = dict(_EMPTY_COUNTERS)
    for key in out:
        if key in state:
            out[key] = state[key]
    return out
