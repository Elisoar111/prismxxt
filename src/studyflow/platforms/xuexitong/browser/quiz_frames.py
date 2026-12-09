"""Frame-level quiz detection (port of the frame parts of quiz.ts).

WHY this module exists
======================
A Xuexitong chapter is a page of TABS, and a tab holds an iframe. The same
chapter can show a video, a document and a quiz at the same time, so "a quiz
iframe exists in the DOM" is NOT the question -- only the tab the user actually
activated holds the live job. The reference answered four separate questions
about those frames and this module ports exactly them:

  * `find_quiz_frames`  -- which iframes carry a quiz right now;
  * `read_marked_quiz_score` -- what the already-graded page says (read only,
    never answered again);
  * `find_quiz_popup`  -- a question dialog rendered outside any frame;
  * `is_quiz_page`     -- whether the page the engine is looking at is a quiz.

Everything here is a HEURISTIC over page text and URLs. The reference called all
of it heuristic too; nothing below proves a frame is answerable, and quiz.py
still does the real parsing and the answering.

Cross-origin frames
===================
A frame from another origin cannot be inspected: `contentWindow` access throws.
That is treated as UNKNOWN and never raised -- the frame is counted and skipped.
A failed page-level evaluate makes `is_quiz_page` return None (unknown) rather
than a guessed True/False.

Not ported from quiz.ts, with reason
====================================
`hasUnfinishedVideoJob()` -- the reference's gate "an unfinished video job
means this is not a quiz yet" reads the job list of the chapter page. The Python
port has no such helper (jobpoint.py enumerates task points but does not expose
video-job state), and inventing one here would duplicate the job model. Callers
must pass `active_job_kind` when they know it; otherwise the answer relies on
the popup / question-DOM probe, which is what the reference did in the same
situation.

The JS below follows the same shape as chaoxing.py and quiz.py: one expression
per decision, an object literal starting with `ok`, and the shared `_JS_LIB`
helpers (`sfText` / `sfAll` / `sfVisible`) imported from quiz.py instead of
being copied.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Mapping

from .quiz import _JS_LIB

ERROR_QUIZ_FRAMES_INVALID = "XUEXITONG_QUIZ_FRAMES_INVALID"

QUIZ_WORDS = "随堂练习|章节测验|单元测验|作业|待完成|请作答|限时答题|回答下列|选择题|判断题|单选题|多选题"
SUBMIT_WORDS = "提交|确定|确认|交卷|完成"

QUIZ_WORDS_RE = re.compile(QUIZ_WORDS)
SUBMIT_WORDS_RE = re.compile(SUBMIT_WORDS)

QUIZ_FRAME_URL = re.compile(
    r"selectWorkQuestion|work/work|VideoQuestion|ExamWork|/(work|exam)/(start|answer|question)",
    re.I,
)
MARKED_FRAME_URL = re.compile(r"selectWorkQuestionYiPiYue|selectWorkQuestion.*workAnswerId", re.I)
NON_QUIZ_FRAME_URL = re.compile(
    r"/mycourse/studentstudy|/mycourse/studentPage|/studentstudy|/mycourse/(?!.*studentstudy)",
    re.I,
)

#: The reference deliberately omits #workpop / #hintPop / .popDiv: those exist on
#: every chapter page, so matching them would report a popup on a video page.
POPUP_SELECTORS: tuple[str, ...] = (
    "#divVideoQuestion",
    "#divExamWork",
    ".layui-layer",
    ".layui-dialog",
    '[role="dialog"]',
    ".van-popup",
    ".modal",
    ".popup",
    ".dialog",
    ".mask",
)

QUIZ_TEXT_MIN = 20
POPUP_TEXT_MIN = 8
POPUP_TEXT_MAX = 6000
SCORE_TEXT_MAX = 60000
QUESTION_SELECTORS = ".TiMu, .newTiMu, .Zi_mu, [id^=\"question\"], .mark_letter, .TiMuList li, .Zy_TItle"

SCORE_RE = re.compile(r"本次成绩\s*([\d.]+)\s*分")
FULL_SCORE_RE = re.compile(r"满分[:：]\s*([\d.]+)")
PER_QUESTION_RE = re.compile(r"([\d.]+)\s*分")
WHITESPACE_RE = re.compile(r"\s+")

REASON_URL = "url"
REASON_TEXT = "text"
REASON_NONE = "none"


class QuizFramesError(Exception):
    """Carries a short public code; thrown only for invalid arguments."""

    def __init__(self, code: str = ERROR_QUIZ_FRAMES_INVALID, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class QuizFrame:
    """One iframe the scan looked at, with the flags the caller needs."""

    index: int
    href: str
    marked: bool = False
    quiz: bool = False
    reason: str = REASON_NONE
    finished: bool = False


@dataclass(frozen=True)
class QuizFrameScan:
    """Result of one frame scan. `ok=False` means "could not look", not "none"."""

    frames: tuple[QuizFrame, ...] = ()
    documents: int = 0
    cross_origin: int = 0
    ok: bool = True
    error: str = ""

    @property
    def has_frames(self) -> bool:
        return bool(self.frames)


@dataclass(frozen=True)
class MarkedScore:
    """The graded page's own numbers. `wrong` counts per-question 0 scores."""

    score: float
    full: float
    wrong: int
    total: int
    frame_index: int = -1


@dataclass(frozen=True)
class QuizPopup:
    """A question dialog and a selector that finds it again."""

    frame_index: int
    selector: str
    text: str


@dataclass(frozen=True)
class QuestionProbe:
    """Heuristic answer to "does this frame contain questions at all"."""

    plausible: bool
    matched: int
    inputs: int
    frame_index: int = -1


def _js_str(value: str) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def _regex_source(pattern: re.Pattern[str]) -> str:
    return _js_str(pattern.pattern)


def _js(body: str) -> str:
    """Wrap a body with the shared quiz helpers and the URL/word constants."""

    preamble = "\n".join(
        (
            "var SF_QF_QUIZ_URL = new RegExp(" + _regex_source(QUIZ_FRAME_URL) + ", 'i');",
            "var SF_QF_MARKED_URL = new RegExp(" + _regex_source(MARKED_FRAME_URL) + ", 'i');",
            "var SF_QF_NONQUIZ_URL = new RegExp(" + _regex_source(NON_QUIZ_FRAME_URL) + ", 'i');",
            "var SF_QF_QUIZ_WORDS = new RegExp(" + _js_str(QUIZ_WORDS) + ");",
            "var SF_QF_POPUP_SELECTORS = " + json.dumps(list(POPUP_SELECTORS), ensure_ascii=False) + ";",
            "var SF_QF_QUESTION_SELECTORS = " + _js_str(QUESTION_SELECTORS) + ";",
            "var SF_QF_TEXT_MIN = %d;" % (QUIZ_TEXT_MIN,),
            "var SF_QF_POPUP_MIN = %d;" % (POPUP_TEXT_MIN,),
            "var SF_QF_POPUP_MAX = %d;" % (POPUP_TEXT_MAX,),
            "var SF_QF_SCORE_MAX = %d;" % (SCORE_TEXT_MAX,),
        )
    )
    return "(function () {\n" + _JS_LIB + "\n" + preamble + "\n" + body + "\n})()"


_JS_WALK = r"""
function sfQfHref(doc) {
  try { return String(doc.location.href || ''); } catch (e) { return ''; }
}

function sfQfFinished(fe) {
  try {
    var node = fe;
    var guard = 0;
    while (node && guard < 6) {
      guard++;
      try {
        if (node.getAttribute && node.getAttribute('data-ch-finished') === '1') return true;
        var cls = String((node.className && node.className.baseVal !== undefined ? node.className.baseVal : node.className) || '');
        if (cls.indexOf('ans-job-finished') >= 0) return true;
      } catch (e) {}
      try { node = node.parentElement; } catch (e) { node = null; }
    }
  } catch (e) {}
  return false;
}

function sfQfWalk() {
  var out = [];
  var crossOrigin = 0;
  function visit(win, chain, depth) {
    if (!win || depth > 8) return;
    var doc = null;
    try { doc = win.document; } catch (e) { crossOrigin++; return; }
    if (!doc) return;
    out.push({ doc: doc, fe: chain.length ? chain[chain.length - 1] : null, depth: depth });
    var frames = [];
    try { frames = doc.querySelectorAll('iframe,frame'); } catch (e) { frames = []; }
    for (var i = 0; i < frames.length; i++) {
      var child = null;
      try { child = frames[i].contentWindow; } catch (e) { crossOrigin++; continue; }
      if (!child) { crossOrigin++; continue; }
      visit(child, chain.concat([frames[i]]), depth + 1);
    }
  }
  visit(window, [], 0);
  return { docs: out, crossOrigin: crossOrigin };
}
"""

_JS_FIND = r"""
// @sf-quiz-find-frames
var walk = sfQfWalk();
var frames = [];
for (var i = 1; i < walk.docs.length; i++) {
  var doc = walk.docs[i].doc;
  var href = sfQfHref(doc);
  var marked = SF_QF_MARKED_URL.test(href);
  var quiz = false;
  var reason = 'none';
  if (marked) { quiz = true; reason = 'url'; }
  else if (SF_QF_QUIZ_URL.test(href)) { quiz = true; reason = 'url'; }
  else if (!SF_QF_NONQUIZ_URL.test(href)) {
    var text = sfText(doc.body || doc.documentElement || {});
    if (text.length > SF_QF_TEXT_MIN && SF_QF_QUIZ_WORDS.test(text)) { quiz = true; reason = 'text'; }
  }
  frames.push({
    index: i - 1,
    href: href,
    marked: marked,
    quiz: quiz,
    reason: reason,
    finished: sfQfFinished(walk.docs[i].fe)
  });
}
return { ok: true, documents: walk.docs.length, crossOrigin: walk.crossOrigin, frames: frames };
"""

_JS_MARKED_SCORE = r"""
// @sf-quiz-marked-score
var walk = sfQfWalk();
for (var i = 1; i < walk.docs.length; i++) {
  var doc = walk.docs[i].doc;
  var href = sfQfHref(doc);
  if (!SF_QF_MARKED_URL.test(href)) continue;
  var text = sfText(doc.body || doc.documentElement || {});
  var per = [];
  var nodes = sfAll(doc, '.answerScore');
  for (var j = 0; j < nodes.length; j++) per.push(sfText(nodes[j]));
  return { ok: true, marked: true, frameIndex: i - 1, text: text.slice(0, SF_QF_SCORE_MAX), per: per };
}
return { ok: true, marked: false, frameIndex: -1, text: '', per: [] };
"""

_JS_POPUP = r"""
// @sf-quiz-popup
var walk = sfQfWalk();
for (var i = 1; i < walk.docs.length; i++) {
  var doc = walk.docs[i].doc;
  var win = null;
  try { win = doc.defaultView; } catch (e) { win = null; }
  for (var s = 0; s < SF_QF_POPUP_SELECTORS.length; s++) {
    var sel = SF_QF_POPUP_SELECTORS[s];
    var nodes = [];
    try { nodes = sfAll(doc, sel); } catch (e) { nodes = []; }
    for (var n = 0; n < nodes.length; n++) {
      var el = nodes[n];
      if (!sfVisible(el)) continue;
      var style = null;
      try { style = win ? win.getComputedStyle(el) : null; } catch (e) { style = null; }
      var fixed = !!(style && (style.position === 'fixed' || style.position === 'sticky'));
      if (!el.offsetParent && !fixed) continue;
      var hasInput = false;
      try {
        hasInput = !!el.querySelector('input[type=radio],input[type=password],input[type=text],textarea');
      } catch (e) { hasInput = false; }
      if (!hasInput) continue;
      var text = sfText(el).replace(/\u00a0/g, ' ').replace(/\s+/g, ' ').trim();
      if (text.length < SF_QF_POPUP_MIN || text.length > SF_QF_POPUP_MAX) continue;
      if (!SF_QF_QUIZ_WORDS.test(text)) continue;
      var selector = sel;
      if (el.id) {
        var candidate = '#' + el.id;
        var back = null;
        try { back = doc.querySelector(candidate); } catch (e) { back = null; }
        if (back === el) selector = candidate;
      }
      return { ok: true, found: true, frameIndex: i - 1, selector: selector, text: text };
    }
  }
}
return { ok: true, found: false, frameIndex: -1, selector: '', text: '' };
"""

_JS_QUESTIONS = r"""
// @sf-quiz-probe-questions
var walk = sfQfWalk();
var best = { matched: 0, inputs: 0, frameIndex: -1 };
for (var i = 1; i < walk.docs.length; i++) {
  var doc = walk.docs[i].doc;
  var href = sfQfHref(doc);
  if (SF_QF_MARKED_URL.test(href)) continue;
  if (!SF_QF_QUIZ_URL.test(href) && SF_QF_NONQUIZ_URL.test(href)) continue;
  var nodes = [];
  try { nodes = sfAll(doc, SF_QF_QUESTION_SELECTORS); } catch (e) { nodes = []; }
  var matched = 0;
  for (var n = 0; n < nodes.length; n++) if (sfVisible(nodes[n])) matched++;
  var inputs = 0;
  try {
    inputs = doc.querySelectorAll('input[type=radio],input[type=password],textarea,input[type=text]').length;
  } catch (e) { inputs = 0; }
  if (matched > best.matched) best = { matched: matched, inputs: inputs, frameIndex: i - 1 };
}
return { ok: true, matched: best.matched, inputs: best.inputs, frameIndex: best.frameIndex };
"""


def normalise_text(text: str) -> str:
    """Collapse whitespace the way the reference did (nbsp, tabs, newlines)."""

    if not isinstance(text, str):
        return ""
    return WHITESPACE_RE.sub(" ", text.replace("\u00a0", " ")).strip()


def classify_frame_url(href: str) -> str:
    """Return `marked` / `quiz` / `nonquiz` / `unknown` for one frame URL.

    A `marked` frame is the GRADED page (`...YiPiYue`): it looks like a quiz,
    has no usable inputs and must never be answered again.
    """

    if not isinstance(href, str) or not href:
        return "unknown"
    if MARKED_FRAME_URL.search(href):
        return "marked"
    if QUIZ_FRAME_URL.search(href):
        return "quiz"
    if NON_QUIZ_FRAME_URL.search(href):
        return "nonquiz"
    return "unknown"


def looks_like_quiz_text(text: str) -> bool:
    """Reference heuristic: longer than 20 chars and mentions a quiz word."""

    if not isinstance(text, str):
        return False
    body = text.strip()
    return len(body) > QUIZ_TEXT_MIN and QUIZ_WORDS_RE.search(body) is not None


def score_from_text(text: str) -> float | None:
    """`本次成绩 N 分` or None when the page does not state a score."""

    match = SCORE_RE.search(normalise_text(text))
    if match is None:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def full_score_from_text(text: str, *, default: float = 100.0) -> float:
    """`满分: N` or the reference default of 100."""

    match = FULL_SCORE_RE.search(normalise_text(text))
    if match is None:
        return float(default)
    try:
        return float(match.group(1))
    except ValueError:
        return float(default)


def parse_per_question_scores(texts: Any) -> tuple[float, ...]:
    """Pick one number out of each `.answerScore` text; unparsable ones are 0."""

    out: list[float] = []
    if not isinstance(texts, (list, tuple)):
        return tuple()
    for item in texts:
        if not isinstance(item, str):
            out.append(0.0)
            continue
        match = PER_QUESTION_RE.search(normalise_text(item))
        if match is None:
            out.append(0.0)
            continue
        try:
            out.append(float(match.group(1)))
        except ValueError:
            out.append(0.0)
    return tuple(out)


def _evaluate(page: Any, expression: str, *, timeout: float) -> Any:
    evaluate = getattr(page, "evaluate", None)
    if callable(evaluate):
        return evaluate(expression, timeout=timeout)
    fallback = getattr(page, "_eval", None)
    if callable(fallback):
        return fallback(expression, timeout=timeout)
    raise QuizFramesError(ERROR_QUIZ_FRAMES_INVALID, "no-evaluate")


def _payload(page: Any, expression: str, *, timeout: float) -> Mapping[str, Any] | None:
    """Evaluate and tolerate a dead page: None means "could not look"."""

    try:
        raw = _evaluate(page, expression, timeout=timeout)
    except QuizFramesError:
        raise
    except Exception:
        return None
    if not isinstance(raw, Mapping) or not raw.get("ok"):
        return None
    return raw


def find_quiz_frames(page: Any, *, timeout: float = 30.0) -> QuizFrameScan:
    """List the iframes that carry a quiz, in document order.

    Heuristic: a frame qualifies when its URL matches the quiz pattern, or when
    its text mentions a quiz word and is longer than `QUIZ_TEXT_MIN`. Marked
    (graded) frames are reported but never returned as candidates. Frames whose
    parent container already says "finished" are dropped, and the reference's
    fallback is kept: when EVERY candidate is finished, the candidates are
    returned anyway so the caller can report the state instead of "no quiz".
    """

    raw = _payload(page, _js(_JS_WALK + _JS_FIND), timeout=timeout)
    if raw is None:
        return QuizFrameScan(ok=False, error=ERROR_QUIZ_FRAMES_INVALID)
    frames: list[QuizFrame] = []
    items = raw.get("frames")
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, Mapping):
                continue
            try:
                index = int(item.get("index", -1))
            except (TypeError, ValueError):
                continue
            frames.append(
                QuizFrame(
                    index=index,
                    href=str(item.get("href") or ""),
                    marked=bool(item.get("marked")),
                    quiz=bool(item.get("quiz")),
                    reason=str(item.get("reason") or REASON_NONE),
                    finished=bool(item.get("finished")),
                )
            )
    candidates = [frame for frame in frames if frame.quiz and not frame.marked]
    alive = [frame for frame in candidates if not frame.finished]
    kept = alive if alive else candidates
    documents = raw.get("documents")
    cross = raw.get("crossOrigin")
    return QuizFrameScan(
        frames=tuple(kept),
        documents=documents if type(documents) is int else 0,
        cross_origin=cross if type(cross) is int else 0,
        ok=True,
    )


def read_marked_quiz_score(page: Any, *, timeout: float = 30.0) -> MarkedScore | None:
    """Read `本次成绩 N 分` off the graded frame; None when it states nothing.

    None never means "zero marks": it means the page carries no score text.
    """

    raw = _payload(page, _js(_JS_WALK + _JS_MARKED_SCORE), timeout=timeout)
    if raw is None or not raw.get("marked"):
        return None
    text = raw.get("text")
    if not isinstance(text, str):
        return None
    score = score_from_text(text)
    if score is None:
        return None
    per = parse_per_question_scores(raw.get("per"))
    frame_index = raw.get("frameIndex")
    return MarkedScore(
        score=score,
        full=full_score_from_text(text),
        wrong=sum(1 for value in per if value <= 0),
        total=len(per),
        frame_index=frame_index if type(frame_index) is int else -1,
    )


def find_quiz_popup(page: Any, *, timeout: float = 30.0) -> QuizPopup | None:
    """Find a question dialog rendered over the page, with a re-finding selector.

    Heuristic: the FIRST match in selector order wins (the reference kept the
    SHORTEST match; the selector list is ordered so the specific ids come first,
    and each hit is a separate element, so the two agree in practice). A dialog
    must be visible, must contain an input, must be 8..6000 characters and must
    mention a quiz word.
    """

    raw = _payload(page, _js(_JS_WALK + _JS_POPUP), timeout=timeout)
    if raw is None or not raw.get("found"):
        return None
    selector = raw.get("selector")
    text = raw.get("text")
    if not isinstance(selector, str) or not selector:
        return None
    if not isinstance(text, str) or not text:
        return None
    frame_index = raw.get("frameIndex")
    return QuizPopup(
        frame_index=frame_index if type(frame_index) is int else -1,
        selector=selector,
        text=text,
    )


def probe_questions(page: Any, *, timeout: float = 30.0) -> QuestionProbe | None:
    """Count question-ish elements in the best non-marked candidate frame."""

    raw = _payload(page, _js(_JS_WALK + _JS_QUESTIONS), timeout=timeout)
    if raw is None:
        return None
    matched = raw.get("matched")
    inputs = raw.get("inputs")
    frame_index = raw.get("frameIndex")
    matched_count = matched if type(matched) is int else 0
    input_count = inputs if type(inputs) is int else 0
    return QuestionProbe(
        plausible=matched_count > 0,
        matched=matched_count,
        inputs=input_count,
        frame_index=frame_index if type(frame_index) is int else -1,
    )


def is_quiz_page(
    page: Any,
    *,
    active_job_kind: str | None = None,
    timeout: float = 30.0,
) -> bool | None:
    """Is the page the engine is looking at a quiz? None means UNKNOWN.

    Order ported from the reference: an active video/document job is not a quiz,
    an active quiz job is; otherwise a popup wins, then the question-DOM probe.
    The reference also consulted `hasUnfinishedVideoJob`; that helper does not
    exist in this port (see the module docstring), so with an unknown job kind the
    answer rests on the popup and the DOM probe -- and a page whose frames cannot
    be inspected returns None instead of a guess.
    """

    kind = (active_job_kind or "").strip().lower()
    if kind in ("video", "document"):
        return False
    if kind == "quiz":
        return True

    scan = find_quiz_frames(page, timeout=timeout)
    if not scan.ok:
        return None
    if find_quiz_popup(page, timeout=timeout) is not None:
        return True
    probe = probe_questions(page, timeout=timeout)
    if probe is None:
        return None
    return probe.plausible
