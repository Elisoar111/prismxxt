"""Bounded quiz agent: screenshot, ask, click, verify; submits only when asked.

WHAT CHANGED FROM THE REFERENCE, AND WHY
=======================================
ref/coursehelper agent/loop.ts drives Playwright locators. There is no Playwright
on this side, so every DOM interaction is one evaluate() call that returns plain
JSON. The port therefore keeps the reference's strategy exactly - shoot each card
once, ask in batches, snap each model coordinate onto the nearest option element,
submit, then verify - and replaces only the element access layer.

Three consequences worth stating up front:

  * an agent budget is now HARD. The reference logs "over budget, skipping the
    rest" and returns a result, which is fine while a person is watching but is
    not a bound: a headed run could still spin on steps. Here max_steps,
    max_ms, max_bytes and max_tokens are checked before every unit of work and
    an overrun raises AgentBudgetError, a ReasoningBudgetError subclass, so a
    caller that catches the base type handles both channels. Passing
    on_budget="stop" restores the reference behaviour for interactive use: the
    run ends and reports the answers it already has.

  * coordinates are scaled, not trusted. A shot is shrunk to MAX_EDGE, so a
    model coordinate is an image pixel. Dividing it by the shot scale gives the
    CSS pixel inside the card; skipping that division is a silent offset that
    grows with the card size.

  * clicking resolves live geometry. Playwright's boundingBox() is called right
    before the click in the reference; the equivalent here is a single script
    that both measures the candidate options and computes the target point, so a
    layout shift caused by a preceding fill cannot leave a stale box behind.

Nothing here logs through print: the caller passes a log(level, message)
callback, and every message is Chinese because every message ends up in front of
the user.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, NoReturn, Protocol, Sequence

from ..vision_search import ReasoningBudgetError, judge_answer
from .llm import (
    BATCH_SIZE,
    QuizAnswer,
    QuizClient,
    QuizVisionError,
    ShotInput,
    VisionConfig,
    ask_quiz_by_vision,
)
from .shot import (
    FRAME_HELPERS,
    MAX_EDGE,
    QuizShot,
    Rect,
    ShotConnection,
    capture_quiz_shot,
    element_rect,
    to_element_point,
)

# --------------------------------------------------------------------------- #
# tool names (registry entries, not control flow)
# --------------------------------------------------------------------------- #
TOOL_CLICK = "click"
TOOL_TYPE = "type"
TOOL_DONE = "done"
TOOL_ABORT = "abort"

#: Hard budget codes. Distinct so a log line or a metric can name the limit that
#: actually stopped the run.
AGENT_BUDGET_STEPS = "AGENT_BUDGET_STEPS"
AGENT_BUDGET_TIME = "AGENT_BUDGET_TIME"
AGENT_BUDGET_BYTES = "AGENT_BUDGET_BYTES"
AGENT_BUDGET_TOKENS = "AGENT_BUDGET_TOKENS"

#: How far a model coordinate may be from the nearest option centre and still be
#: treated as "this option". Option circles are 32x32 and model coordinates miss
#: by 50-200px, so the snap is what makes clicking work at all.
SNAP_TOLERANCE = 80.0

#: A card measured taller than this is the submit area, not a question.
MAX_QUESTION_HEIGHT = 1200.0

#: Rough byte/token accounting for one request. ask() exposes neither usage nor
#: finish_reason, so the byte and token budgets are estimates rather than meter
#: readings; steps and wall clock are the exact bounds.
PROMPT_BYTES_ESTIMATE = 2400
REPLY_BYTES_ESTIMATE = 400
CHARS_PER_TOKEN = 3

CONTAINER_CANDIDATES = (
    ".TiMu",
    ".TiDu",
    '[class*="TiMu"]',
    '[class*="TiDu"]',
    '[class*="question"]',
    '[class*="TiMu_"]',
)

#: Superstar renders options as custom components, not native radios: the real
#: DOM is li[role=radio] plus a .num_option letter span, and input[type=radio]
#: is often absent entirely. Every observed shape is listed.
OPTION_SELECTORS = (
    'li[role="radio"]',
    'li[role="checkbox"]',
    '[role="radio"][aria-label]',
    '[role="checkbox"][aria-label]',
    ".num_option",
    ".before-after",
    'input[type="radio"]',
    'input[type="checkbox"]',
)

SUBMIT_TEXTS = ("提交", "交卷", "确定", "确认", "完成")
#: Draft-save labels are matched exactly; "保存并提交" and page settings saves
#: must never be hit while assist mode is supposed to keep the paper open.
SAVE_TEXTS = ("暂时保存", "暂存", "保存", "保存答案")

LogFn = Callable[[str, str], None]
SleepFn = Callable[[float], None]
ClockFn = Callable[[], float]
DoneFn = Callable[["AgentCtx"], bool]


def _noop_log(_level: str, _message: str) -> None:
    return None


def _noop_checkpoint() -> None:
    return None


def _always_done(_ctx: "AgentCtx") -> bool:
    return True


class AgentBudgetError(ReasoningBudgetError):
    """A hard budget was exhausted; the run must stop here.

    Subclasses ReasoningBudgetError so one except clause covers both this and the
    reasoning-budget failure of the vision channel: from the caller's side they
    are the same event - a limit, not a fault.
    """

    def __init__(self, code: str, detail: str = "",
                 answers: Sequence[QuizAnswer] = ()) -> None:
        super().__init__(code, detail)
        self.answers = tuple(answers)


# --------------------------------------------------------------------------- #
# structures
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class AgentBudget:
    """Hard limits for one run. Zero or less disables that individual limit."""

    max_steps: int = 40
    max_ms: float = 240_000.0
    max_bytes: int = 24_000_000
    max_tokens: int = 200_000


@dataclass(frozen=True)
class AgentTool:
    """One named action an agent may take (data, not control flow)."""

    name: str
    run: Callable[[Mapping[str, Any], "AgentCtx"], Any]


@dataclass(frozen=True)
class AgentCtx:
    """What a goal callback and a tool may touch during one step.

    box is the current card in page coordinates and shot is the image that was
    taken from it; both are overwritten per question, so a callback must read
    them at call time and never cache them.
    """

    page: "AgentPage"
    box: Rect | None
    shot: QuizShot | None
    log: LogFn = _noop_log
    checkpoint: Callable[[], None] = _noop_checkpoint
    sleep: SleepFn = time.sleep


@dataclass(frozen=True)
class AgentGoal:
    """A scope the agent drives to completion."""

    name: str
    describe: str = ""
    done: DoneFn = _always_done
    budget: AgentBudget = field(default_factory=AgentBudget)
    done_selector: str = ""
    question_selector: str = ""
    max_questions: int = 20
    submit: bool = True
    save_draft: bool = False


@dataclass(frozen=True)
class AgentResult:
    """Outcome of one run. reason is user-facing, so it is Chinese."""

    ok: bool
    answered: int = 0
    clicked: int = 0
    steps: int = 0
    ms: float = 0.0
    reason: str = ""


@dataclass(frozen=True)
class ClickOutcome:
    """Result of one snapped click, including how far it had to snap."""

    ok: bool
    snapped: bool = False
    dist: float = float("inf")


@dataclass(frozen=True)
class FillOutcome:
    """How many blank inputs were found in the card and how many were written."""

    found: int = 0
    typed: int = 0


class AgentPage(Protocol):
    """The CDP surface the loop drives."""

    connection: ShotConnection

    def evaluate(self, expression: str, *, await_promise: bool = True,
                 timeout: float = 30.0) -> Any:
        ...

    def mouse(self, kind: str, x: float, y: float, *, button: str = "left",
              clicks: int = 1, delta_y: float = 0.0) -> None:
        ...


# --------------------------------------------------------------------------- #
# budget gate
# --------------------------------------------------------------------------- #
class _BudgetStop(Exception):
    """Internal signal used when on_budget="stop" rather than raising outward."""

    def __init__(self, error: AgentBudgetError) -> None:
        super().__init__(error.code)
        self.error = error


@dataclass
class _Gate:
    """Tracks a run against its budget and raises the moment a limit is passed."""

    budget: AgentBudget
    clock: ClockFn
    started: float
    on_budget: str
    answers: list[QuizAnswer] = field(default_factory=list)
    steps: int = 0
    spent_bytes: int = 0
    spent_tokens: int = 0

    def elapsed_ms(self) -> float:
        return max(0.0, (self.clock() - self.started) * 1000.0)

    def left_ms(self) -> float:
        if self.budget.max_ms <= 0:
            return 0.0
        return max(0.0, self.budget.max_ms - self.elapsed_ms())

    def _fire(self, code: str, detail: str) -> NoReturn:
        error = AgentBudgetError(code, detail, self.answers)
        if self.on_budget == "stop":
            raise _BudgetStop(error)
        raise error

    def take_step(self) -> None:
        """Count one completed unit of work and check the step ceiling."""
        self.steps += 1
        if self.budget.max_steps > 0 and self.steps > self.budget.max_steps:
            self._fire(AGENT_BUDGET_STEPS,
                       "steps=" + str(self.steps) + " limit=" + str(self.budget.max_steps))

    def touch(self) -> None:
        """Check the wall clock before starting more work."""
        if self.budget.max_ms > 0 and self.elapsed_ms() > self.budget.max_ms:
            self._fire(AGENT_BUDGET_TIME,
                       "ms=" + str(int(self.elapsed_ms())) + " limit=" + str(int(self.budget.max_ms)))

    def charge(self, *, image_bytes: int = 0, requests: int = 0,
               replies: int = 0) -> None:
        """Account for bytes and estimated tokens consumed by one unit of work."""
        text_bytes = requests * PROMPT_BYTES_ESTIMATE + replies * REPLY_BYTES_ESTIMATE
        self.spent_bytes += max(0, image_bytes) + text_bytes
        self.spent_tokens += text_bytes // CHARS_PER_TOKEN
        if self.budget.max_bytes > 0 and self.spent_bytes > self.budget.max_bytes:
            self._fire(AGENT_BUDGET_BYTES,
                       "bytes=" + str(self.spent_bytes) + " limit=" + str(self.budget.max_bytes))
        if self.budget.max_tokens > 0 and self.spent_tokens > self.budget.max_tokens:
            self._fire(AGENT_BUDGET_TOKENS,
                       "tokens=" + str(self.spent_tokens) + " limit=" + str(self.budget.max_tokens))


# --------------------------------------------------------------------------- #
# page scripts
# --------------------------------------------------------------------------- #
def _wrap(body: str) -> str:
    return "(function(){" + FRAME_HELPERS + body + "})()"


def _arg_wrap(params: Mapping[str, Any], body: str) -> str:
    """Wrap a script that takes one JSON argument."""
    return "(function(p){" + FRAME_HELPERS + body + "})(" + json.dumps(dict(params)) + ")"


_FIND_CONTAINER_JS = _wrap(
    "var cands=" + json.dumps(list(CONTAINER_CANDIDATES)) + ";"
    "for(var i=0;i<cands.length;i++){if(__sfQueryAll(cands[i]).length>0)return cands[i];}"
    "return null;"
)


def find_quiz_container(page: AgentPage) -> str | None:
    """Return the first selector that matches a question card, or None.

    Measured on the real assignment page: each question is its own .TiMu block,
    and .TiDu / [class*=question] cover the other templates. One selector at a
    time is tested, in the reference's order, so the most specific wins.
    """
    try:
        value = page.evaluate(_FIND_CONTAINER_JS, timeout=20.0)
    except Exception:
        return None
    return value if isinstance(value, str) and value else None


#: The "开始练习/继续学习" gate that hides a paper until it is passed. Measured on the
#: real 练习 page, where the question cards do not exist until this button is clicked.
GATE_SELECTOR = ".TiMu, [class*=question]"
GATE_WORDS = ("开始练习", "开始答题", "继续学习", "继续答题", "开始考试")


def click_gate(page: AgentPage) -> str:
    """Click the paper's start button if one is on screen; return the word clicked.

    Returns "" when no gate is visible, so a caller can treat that as "nothing to
    open" rather than as a failure. An empty paper that is only a button is the
    most common reason a quiz engine reports 0 questions.
    """
    script = _wrap(
        "var words=" + json.dumps(list(GATE_WORDS), ensure_ascii=False) + ";"
        "var found=__sfQueryAll('button,a,[role=button],input[type=button],input[type=submit]');"
        "for(var w=0;w<words.length;w++){"
        "  for(var i=0;i<found.length;i++){"
        "    var el=found[i].el;"
        "    if(!__sfVisible(el))continue;"
        "    var text=String(el.innerText||el.value||'').replace(/\\s+/g,'');"
        "    if(text!==words[w])continue;"
        "    try{el.click();return words[w];}catch(e){return '';}"
        "  }"
        "}"
        "return '';"
    )
    try:
        value = page.evaluate(script, timeout=15.0)
    except Exception:
        return ""
    return value if isinstance(value, str) else ""


def count_elements(page: AgentPage, selector: str) -> int:
    """Number of visible matches of selector, across same-origin frames."""
    script = _wrap(
        "var found=__sfQueryAll(" + json.dumps(selector) + "),n=0;"
        "for(var i=0;i<found.length;i++){if(__sfVisible(found[i].el))n++;}return n;"
    )
    try:
        value = page.evaluate(script, timeout=15.0)
    except Exception:
        return 0
    return int(value) if isinstance(value, (int, float)) else 0


def element_visible(page: AgentPage, selector: str) -> bool:
    """True when at least one match of selector is laid out and visible.

    Visibility, not existence: a hidden dialog keeps count()==1, so a completion
    test built on existence would never fire.
    """
    return count_elements(page, selector) > 0


def capture_question_boxes(page: AgentPage, container: str,
                           max_count: int) -> dict[int, Rect]:
    """Map 1-based question number to its card box in page coordinates."""
    boxes: dict[int, Rect] = {}
    for index in range(max(0, int(max_count))):
        rect = element_rect(page, container, index)
        if rect is not None:
            boxes[index + 1] = rect
    return boxes


def shoot_each_question(page: AgentPage, container: str, max_count: int, *,
                        max_edge: int = MAX_EDGE,
                        max_height: float = MAX_QUESTION_HEIGHT
                        ) -> list[tuple[int, QuizShot]]:
    """Capture each card separately, one image per question.

    One long image of the whole assignment was measured to return zero answers:
    the aspect ratio is around 1:10 and the model cannot read it even scaled to
    240px wide. strict=True is mandatory here - a selector miss must yield None,
    not a full-viewport capture whose coordinates belong to another element.
    """
    total = count_elements(page, container)
    if total <= 0:
        return []
    out: list[tuple[int, QuizShot]] = []
    for index in range(min(total, max(0, int(max_count)))):
        shot = capture_quiz_shot(page, selector=container, index=index, strict=True,
                                 max_edge=max_edge)
        if shot is None:
            continue
        # The last match is usually the submit block, which is not a question.
        if shot.css_height > max_height:
            continue
        out.append((index + 1, shot))
    return out


def _click_at(page: AgentPage, x: float, y: float) -> bool:
    """Dispatch a real click at viewport coordinates."""
    try:
        page.mouse("mouseMoved", x, y)
        page.mouse("mousePressed", x, y)
        page.mouse("mouseReleased", x, y)
        return True
    except Exception:
        return False


def click_option_near_point(page: AgentPage, point: tuple[float, float], *,
                            container: str = "", index: int = 0,
                            scale: float = 1.0,
                            tolerance: float = SNAP_TOLERANCE) -> ClickOutcome:
    """Click the option whose centre is nearest the model coordinate.

    Clicking the raw coordinate does not work: an option row is one line tall and
    model coordinates miss its centre by tens of pixels, which lands on the gap
    between options and records no answer. The nearest option inside the card is
    therefore clicked instead, and the distance is returned so a wide snap shows
    up in the log instead of being invisible.
    """
    candidates = [{"x": float(point[0]), "y": float(point[1])}]
    raw = page.evaluate(
        _arg_wrap(
            {
                "container": container,
                "index": int(index),
                "points": candidates,
                "sels": list(OPTION_SELECTORS),
                "scale": float(scale),
                "tol": float(tolerance),
            },
            _SNAP_BODY,
        ),
        timeout=20.0,
    )
    if not isinstance(raw, Mapping):
        return ClickOutcome(ok=False, snapped=False, dist=float("inf"))
    try:
        x = float(raw.get("x") or 0.0)
        y = float(raw.get("y") or 0.0)
        dist = float(raw.get("dist") if raw.get("dist") is not None else float("inf"))
    except (TypeError, ValueError):
        return ClickOutcome(ok=False, snapped=False, dist=float("inf"))
    snapped = bool(raw.get("snapped")) and dist <= tolerance
    if not _click_at(page, x, y):
        return ClickOutcome(ok=False, snapped=snapped, dist=dist)
    return ClickOutcome(ok=True, snapped=snapped, dist=dist)


_JUDGE_JS = _arg_wrap(
    {"want": "right"},
    "var table={right:['\u6b63\u786e','\u5bf9','\u221a','T','TRUE'],"
    "wrong:['\u9519\u8bef','\u9519','\u00d7','F','FALSE']};"
    "var words=table[p.want]||table.right;"
    "var sels=['li[role=\"radio\"]','[role=\"radio\"][aria-label]','.num_option',"
    "'.before-after','label','[role=\"button\"]','button','a','span'];"
    "var found=__sfQueryAll(sels.join(','));"
    "for(var i=0;i<found.length;i++){var el=found[i].el;"
    "if(!__sfVisible(el))continue;"
    "var t=(el.textContent||'').replace(/\\s+/g,'').trim();"
    "if(!t||t.length>6)continue;"
    "for(var j=0;j<words.length;j++){if(t===words[j]){"
    "try{el.click();return true;}catch(e){}"
    "if(el.parentNode){try{el.parentNode.click();return true;}catch(e){}}}}"
    "}"
    "return false;"
)


def click_judge_by_text(page: AgentPage, answer: str) -> bool:
    """Click a true/false option by its visible text.

    Coordinates are unreliable for judge questions because the two options sit
    one line apart; text is not, so text wins whenever it matches.
    """
    want = judge_answer(answer)
    if want is None:
        return False
    try:
        return bool(page.evaluate(_JUDGE_JS.replace('"want": "right"',
                                                    '"want": ' + json.dumps(want),
                                                    ), timeout=20.0))
    except Exception:
        return False


_FILL_BODY = (
    "var list=p.container?__sfQueryAll(p.container):[];"
    "if(list.length<=p.index)return {found:0,typed:0};"
    "var scope=list[p.index];var el=scope.el;var doc=scope.doc;"
    "var win=doc.defaultView||window;var inputs=[];"
    "try{var q=el.querySelectorAll('input[type=\"text\"],input:not([type]),textarea,"
    "[contenteditable=\"true\"],[contenteditable=\"\"]');"
    "for(var i=0;i<q.length;i++)inputs.push(q[i]);}catch(e){}"
    "var typed=0;var limit=Math.min(p.fills.length,inputs.length);"
    "for(var i=0;i<limit;i++){var v=(''+(p.fills[i]||'')).trim();if(!v)continue;"
    "var node=inputs[i];"
    "try{if(node.isContentEditable){node.focus();node.textContent=v;}"
    "else{var proto=node.tagName==='TEXTAREA'?win.HTMLTextAreaElement.prototype"
    ":win.HTMLInputElement.prototype;var desc=Object.getOwnPropertyDescriptor(proto,'value');"
    "if(desc&&desc.set){desc.set.call(node,v);}else{node.value=v;}}"
    "node.dispatchEvent(new win.Event('input',{bubbles:true}));"
    "node.dispatchEvent(new win.Event('change',{bubbles:true}));"
    "node.dispatchEvent(new win.KeyboardEvent('keyup',{bubbles:true}));typed++;}"
    "catch(e){}}"
    "return {found:inputs.length,typed:typed};"
)


def fill_blanks(page: AgentPage, *, container: str, index: int,
                fills: Sequence[str]) -> FillOutcome:
    """Write each blank of one card, in left-to-right order.

    The value is set through the native setter and input/change/keyup are
    dispatched, because some Superstar components read those events instead of
    the value property; a plain assignment leaves the field visually filled but
    the answer empty on submit.
    """
    if not fills:
        return FillOutcome()
    params = {
        "container": container,
        "index": int(index),
        "fills": [str(item) for item in fills],
    }
    try:
        raw = page.evaluate(_arg_wrap(params, _FILL_BODY), timeout=25.0)
    except Exception:
        return FillOutcome()
    if not isinstance(raw, Mapping):
        return FillOutcome()
    found = raw.get("found")
    typed = raw.get("typed")
    return FillOutcome(
        found=int(found) if isinstance(found, (int, float)) else 0,
        typed=int(typed) if isinstance(typed, (int, float)) else 0,
    )


def click_submit(page: AgentPage) -> bool:
    """Click the submit control, preferring the last match.

    The last matching control is the one that actually commits: the first
    "确定" on the page is usually a dialog confirm or a nav item, and the
    reference iterated backwards for the same reason.
    """
    script = _arg_wrap({"texts": list(SUBMIT_TEXTS)}, _SUBMIT_LAST_BODY)
    try:
        return bool(page.evaluate(script, timeout=20.0))
    except Exception:
        return False


def click_save(page: AgentPage) -> bool:
    """Click 暂时保存, preferring the exact draft label over a generic 保存."""
    script = _arg_wrap({"texts": list(SAVE_TEXTS)}, _SAVE_LAST_BODY)
    try:
        return bool(page.evaluate(script, timeout=20.0))
    except Exception:
        return False


_SUBMIT_LAST_BODY = (
    "var sels=['button','a','[role=\"button\"]','input[type=\"submit\"]'];"
    "var found=__sfQueryAll(sels.join(','));var hit=null;"
    "for(var i=0;i<found.length;i++){var el=found[i].el;"
    "if(!__sfVisible(el))continue;"
    "var t=(el.textContent||el.value||'').replace(/\\s+/g,'').trim();"
    "if(!t||t.length>12)continue;"
    "for(var j=0;j<p.texts.length;j++){if(t.indexOf(p.texts[j])>=0){hit=el;break;}}"
    "}"
    "if(!hit)return false;"
    "try{hit.click();return true;}catch(e){return false;}"
)


_SAVE_LAST_BODY = (
    "var sels=['button','a','[role=\"button\"]','input[type=\"submit\"]'];"
    "var found=__sfQueryAll(sels.join(','));var hit=null;var draft=null;"
    "for(var i=0;i<found.length;i++){var el=found[i].el;"
    "if(!__sfVisible(el))continue;"
    "var t=(el.textContent||el.value||'').replace(/\\s+/g,'').trim();"
    "if(!t||t.length>8)continue;"
    "for(var j=0;j<p.texts.length;j++){if(t===p.texts[j]){"
    "if(t==='暂时保存'||t==='暂存'){draft=el;}else{hit=el;}break;}}"
    "}"
    "var target=draft||hit;if(!target)return false;"
    "try{target.click();return true;}catch(e){return false;}"
)


_SNAP_BODY = (
    "var found=[];var scope=null;"
    "if(p.container){var list=__sfQueryAll(p.container);if(list.length>p.index)scope=list[p.index];}"
    "var ox=0,oy=0;"
    "if(scope){var sb=__sfBox(scope.el,scope.doc);ox=sb.vx;oy=sb.vy;}"
    "var all=__sfQueryAll(p.sels.join(','));"
    "for(var i=0;i<all.length;i++){var el=all[i].el;"
    "if(scope&&!scope.el.contains(el))continue;"
    "if(!__sfVisible(el))continue;found.push(all[i]);}"
    "var best=null;var scale=p.scale>0?p.scale:1;"
    "for(var j=0;j<p.points.length;j++){"
    "var tx=ox+(p.points[j].x||0)/scale,ty=oy+(p.points[j].y||0)/scale;"
    "var target={x:tx,y:ty,dist:null};"
    "for(var k=0;k<found.length;k++){var b=__sfBox(found[k].el,found[k].doc);"
    "var cx=b.vx+b.width/2,cy=b.vy+b.height/2;"
    "var d=Math.sqrt((cx-tx)*(cx-tx)+(cy-ty)*(cy-ty));"
    "if(target.dist===null||d<target.dist){target.dist=d;target.x=cx;target.y=cy;}}"
    "if(best===null||(target.dist!==null&&target.dist<best.dist))best=target;}"
    "if(best===null||best.dist===null)return null;"
    "return {x:best.x,y:best.y,dist:best.dist,snapped:best.dist<=p.tol};"
)


# --------------------------------------------------------------------------- #
# goal
# --------------------------------------------------------------------------- #
def quiz_goal(done_selector: str = "", *, submit: bool = False,
              save_draft: bool = True) -> AgentGoal:
    """The quiz scope: fill answers only, done once the dialog is gone.

    done_selector is only the completion test. The question container is probed
    separately, because Superstar uses one element per question (.TiMu) and a
    container selector of that shape would be the wrong granularity here.
    Submitting is only requested by an explicit auto-mode goal. Assist mode
    presses the page's own 暂时保存 so the filled answers survive a reload.
    """
    def done(ctx: AgentCtx) -> bool:
        if not done_selector:
            return True
        try:
            return not element_visible(ctx.page, done_selector)
        except Exception:
            return True

    return AgentGoal(
        name="quiz",
        describe="回答测验（不提交）",
        done=done,
        budget=AgentBudget(),
        done_selector=done_selector,
        max_questions=20,
        submit=submit,
        save_draft=save_draft and not submit,
    )


# --------------------------------------------------------------------------- #
# run
# --------------------------------------------------------------------------- #
def run_agent(client: QuizClient, page: AgentPage, goal: AgentGoal, *,
              config: VisionConfig | None = None,
              budget: AgentBudget | None = None,
              on_budget: str = "raise",
              log: LogFn = _noop_log,
              checkpoint: Callable[[], None] = _noop_checkpoint,
              sleep: SleepFn = time.sleep,
              clock: ClockFn = time.monotonic) -> AgentResult:
    """Drive goal to completion under a hard budget.

    on_budget selects what an exhausted limit does: "raise" raises
    AgentBudgetError so no caller can accidentally spin forever, "stop" ends the
    run and reports what was collected, which is what an interactive session
    wants when the deadline is a human's patience.

    clock is a parameter so the budget is testable without sleeping: a test
    passes a counter that advances on every read.
    """
    gate = _Gate(
        budget=budget or goal.budget,
        clock=clock,
        started=clock(),
        on_budget="stop" if on_budget == "stop" else "raise",
    )
    ctx = AgentCtx(page=page, box=None, shot=None, log=log,
                   checkpoint=checkpoint, sleep=sleep)
    clicked = 0

    try:
        container = goal.question_selector or find_quiz_container(page)
        if not container:
            # A paper behind a 开始练习 button has no question cards yet; clicking the
            # gate is part of reaching the goal, not a separate feature.
            opened = click_gate(page)
            if opened:
                gate.take_step()
                log("info", "  点击「" + opened + "」打开练习")
                sleep(1.5)
                checkpoint()
                container = goal.question_selector or find_quiz_container(page)
        if not container:
            return AgentResult(ok=False, reason="未找到题目容器", ms=gate.elapsed_ms())

        per_question = shoot_each_question(page, container, goal.max_questions)
        gate.take_step()
        checkpoint()
        gate.charge(image_bytes=sum(len(shot.data) for _q, shot in per_question),
                    requests=0, replies=0)
        if not per_question:
            return AgentResult(ok=False, steps=gate.steps, reason="题目截图失败",
                               ms=gate.elapsed_ms())
        log("info", "  识别到 " + str(len(per_question)) + " 题（" + container + "）")

        answers: list[QuizAnswer] = []
        for start in range(0, len(per_question), BATCH_SIZE):
            checkpoint()
            gate.touch()
            batch = per_question[start:start + BATCH_SIZE]
            shots = [ShotInput.from_shot(shot, q=index) for index, shot in batch]
            began = gate.clock()
            try:
                got = ask_quiz_by_vision(client, shots, config=config,
                                        max_ms=gate.left_ms())
            except QuizVisionError as exc:
                gate.take_step()
                gate.charge(requests=len(shots), replies=1)
                log("warn", "  批次 Q" + str(batch[0][0]) + "-" + str(batch[-1][0])
                    + " 失败：" + exc.code)
                continue
            answers.extend(got)
            gate.answers = answers
            gate.take_step()
            gate.charge(requests=len(shots), replies=len(got))
            log("info", "  AI 批次 Q" + str(batch[0][0]) + "-" + str(batch[-1][0])
                + " → " + str(len(got)) + " 题（"
                + format((gate.clock() - began), ".1f") + "s）")

        if not answers:
            return AgentResult(ok=False, steps=gate.steps, ms=gate.elapsed_ms(),
                               reason="模型未给出任何答案")

        boxes = capture_question_boxes(page, container, len(per_question))
        for answer in answers:
            checkpoint()
            gate.touch()
            if answer.unsure:
                log("info", "    Q" + str(answer.q) + " 跳过（模型不确定）")
                continue
            box = boxes.get(answer.q)
            ctx = AgentCtx(page=page, box=box, shot=None, log=log,
                           checkpoint=checkpoint, sleep=sleep)
            if answer.fills:
                outcome = fill_blanks(page, container=container,
                                      index=max(0, answer.q - 1), fills=answer.fills)
                if outcome.typed > 0:
                    log("info", "    Q" + str(answer.q) + " 填空 "
                        + " / ".join(answer.fills[:outcome.typed]) + " ✓ ×"
                        + str(outcome.typed))
                elif outcome.found == 0:
                    log("warn", "    Q" + str(answer.q) + " 填空题但未找到输入框")
                else:
                    log("warn", "    Q" + str(answer.q) + " 找到 "
                        + str(outcome.found) + " 个输入框但未能写入")
                sleep(0.2)
                continue

            hits = 0
            last = ClickOutcome(ok=False)
            if judge_answer(answer.answer) is not None:
                if click_judge_by_text(page, answer.answer):
                    hits = 1
                elif answer.points:
                    last = click_option_near_point(
                        page, to_element_point(answer.points[0], box),
                        container=container, index=max(0, answer.q - 1))
                    hits = 1 if last.ok else 0
            else:
                for point in answer.points:
                    last = click_option_near_point(
                        page, to_element_point(point, box),
                        container=container, index=max(0, answer.q - 1))
                    if last.ok:
                        hits += 1
                    sleep(0.2)

            if hits > 0:
                clicked += hits
                snap = ""
                if last.snapped and last.dist > 25.0:
                    snap = "（吸附 " + str(int(round(last.dist))) + "px）"
                log("info", "    Q" + str(answer.q) + " " + answer.answer + " ✓"
                    + ((" ×" + str(hits)) if hits > 1 else "") + snap)
            else:
                log("warn", "    Q" + str(answer.q) + " " + answer.answer + " 点击失败")
            sleep(0.25)

        checkpoint()
        if goal.submit and click_submit(page):
            gate.take_step()
            log("ok", "  已提交")
            sleep(1.5)
        elif goal.submit:
            log("warn", "  未找到提交按钮")
        elif goal.save_draft and click_save(page):
            gate.take_step()
            log("ok", "  已点击暂时保存")
            sleep(1.0)
        elif goal.save_draft:
            log("warn", "  未找到暂时保存按钮")
        else:
            log("info", "  已保留答案，等待用户自行提交")

        done = bool(goal.done(ctx))
        if done:
            reason = "目标完成"
        elif clicked == 0:
            reason = "一题未点中"
        else:
            reason = "已点选但未确认完成"
        return AgentResult(ok=done, answered=len(answers), clicked=clicked,
                           steps=gate.steps, ms=gate.elapsed_ms(), reason=reason)
    except _BudgetStop as stop:
        error = stop.error
        log("warn", "  预算用尽（" + error.code + "），收手并保留已作答内容")
        return AgentResult(ok=False, answered=len(gate.answers), clicked=clicked,
                           steps=gate.steps, ms=gate.elapsed_ms(),
                           reason="预算用尽：" + error.code)
