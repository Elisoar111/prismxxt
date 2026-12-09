"""In-video popup quiz (弹题) handler.

WHY this module exists
======================
While a chapter video plays, Chaoxing injects a 弹题 overlay that PAUSES the
playback and waits for an answer. It is not the quiz page: different DOM, no
frame of its own, and it is identified by its controls, never by its text
(measured: the overlay text of the 基础英语读写 3.2 quiz was mostly other
people's prompts and a counter sentence).

Two measured traps drive the code:
  1. present is NOT submit-visible. After an answer is submitted Chaoxing sets
     #videoquiz-submit to display:none and shows #videoquiz-continue, leaving the
     overlay up and blocking clicks. A detector that only looks at the submit
     button reports "no popup" while the page is frozen.
  2. The 答对 marker only exists as a class on some skins (videojs-ext.min.js
     injects <span class="spanHas fr"> with an #InteractiveQuizTip child), so
     both the id and the class form are accepted; the plain tip text still says
     "共 3 题，已答对 1 题", which must be stripped before looking for 答对/恭喜.

Playback is never resumed here: the page object has no <video> control API, and
clicking 继续学习 is exactly what resumes the player.
"""
from __future__ import annotations

import json
import time
from typing import Any

from .ai import AIError, AIClient

ERROR_VIDEO_QUIZ_INVALID_MODE = "XUEXITONG_VIDEO_QUIZ_INVALID_MODE"

MODE_ASSIST = "assist"
MODE_AUTO = "auto"
MODES = (MODE_ASSIST, MODE_AUTO)

#: The overlay appears a moment after the popup setting fires, so a single
#: empty probe is followed by one short confirmation before giving up. Kept
#: short on purpose: the caller re-enters this function while the video plays.
POPUP_GRACE_SECONDS = 0.8
POLL_INTERVAL = 0.4
#: Reference default: the platform usually auto-dismisses a correct answer.
SUBMIT_TIMEOUT = 20.0
MAX_OPTIONS = 8
MAX_STEM_CHARS = 300

_JS_LIB = r"""
var VQ_OPT = 'li.ans-videoquiz-opt';
var VQ_SUBMIT = '#videoquiz-submit';
var VQ_HAS = '#spanHas, .spanHas';
var VQ_NOT = '#spanNot, #spanNotBack, #spanNotBackPoint, .spanNotBack, .spanNotBackPoint';
var VQ_CONT = '#videoquiz-continue, #continueLearn, #btnContinue, #nextLearn';
var VQ_SUBMITTING = '#videoquiz-submitting';
var VQ_TIP = /共\s*\d+\s*题[，,]?\s*已答对\s*\d+\s*题/g;

function vqText(el) {
  try { return String(el.innerText || el.textContent || ''); } catch (e) { return ''; }
}

function vqAll(root, sel) {
  try { return Array.prototype.slice.call(root.querySelectorAll(sel)); } catch (e) { return []; }
}

function vqVisible(el) {
  if (!el) return false;
  try {
    var style = window.getComputedStyle(el);
    if (style && (style.display === 'none' || style.visibility === 'hidden')) return false;
  } catch (e) {}
  var rect = null;
  try { rect = el.getBoundingClientRect(); } catch (e) { return false; }
  if (!rect) return false;
  if (rect.width > 0 && rect.height > 0) return true;
  try { return el.offsetParent !== null; } catch (e) { return false; }
}

function vqRows(root) {
  var rows = vqAll(root, VQ_OPT);
  var out = [];
  for (var i = 0; i < rows.length; i++) if (vqVisible(rows[i])) out.push(rows[i]);
  return out;
}

function vqRoots() {
  var roots = [];
  function add(el) { if (el && roots.indexOf(el) < 0) roots.push(el); }
  var subs = vqAll(document, VQ_SUBMIT);
  for (var i = 0; i < subs.length; i++) {
    try { add(subs[i].closest('.tkTopic')); } catch (e) {}
  }
  var conts = vqAll(document, VQ_CONT);
  for (i = 0; i < conts.length; i++) {
    try { add(conts[i].closest('.tkTopic')); } catch (e) {}
  }
  var all = vqAll(document, '.tkTopic');
  for (i = 0; i < all.length; i++) add(all[i]);
  return roots;
}

function vqHasControl(root) {
  return vqAll(root, VQ_SUBMIT + ', ' + VQ_CONT + ', ' + VQ_SUBMITTING + ', ' + VQ_NOT).length > 0;
}

function vqStem(root, rows) {
  var raw = vqText(root);
  for (var i = 0; i < rows.length; i++) {
    var text = vqText(rows[i]).replace(/\s+/g, ' ').trim();
    if (text) raw = raw.split(text).join(' ');
  }
  raw = raw.replace(/共\s*\d+\s*题[，,]?\s*已答对\s*\d+\s*题/g, ' ');
  raw = raw.replace(/恭喜你[，,]?\s*答对了[！!]?/g, ' ');
  raw = raw.replace(/(提交中|回答正确|回答错误|继续学习|继续下一节|继续|回看|提交)+/g, ' ');
  raw = raw.replace(/\d{1,2}:\d{2}(\s*\/\s*\d{1,2}:\d{2})?/g, ' ');
  raw = raw.replace(/[\[\]【】()（）]/g, ' ');
  raw = raw.replace(/\s+/g, ' ').trim();
  return raw.slice(0, 300);
}

function vqRead() {
  var stale = vqAll(document, '[data-sfv-opt]');
  for (var s = 0; s < stale.length; s++) stale[s].removeAttribute('data-sfv-opt');

  var roots = vqRoots();
  var root = null;
  for (var i = 0; i < roots.length; i++) {
    var cand = roots[i];
    if (!vqVisible(cand)) continue;
    if (vqRows(cand).length < 2) continue;
    if (!vqHasControl(cand)) continue;
    root = cand;
    break;
  }
  if (!root) return { present: false };

  var rows = vqRows(root);
  var submit = null;
  var submits = vqAll(root, VQ_SUBMIT);
  if (!submits.length) submits = vqAll(document, VQ_SUBMIT);
  if (submits.length) submit = submits[0];
  var submitVisible = vqVisible(submit);

  var feedback = '';
  var nots = vqAll(document, VQ_NOT);
  for (i = 0; i < nots.length; i++) {
    if (vqVisible(nots[i])) { feedback = 'incorrect'; break; }
  }
  if (!feedback) {
    var conts = vqAll(root, VQ_CONT);
    for (i = 0; i < conts.length; i++) {
      if (vqVisible(conts[i])) { feedback = 'continue'; break; }
    }
  }
  if (!feedback) {
    var submitting = vqAll(document, VQ_SUBMITTING);
    for (i = 0; i < submitting.length; i++) {
      if (vqVisible(submitting[i])) { feedback = 'submitting'; break; }
    }
  }
  if (!feedback) {
    var hasEl = null;
    var hass = vqAll(document, VQ_HAS);
    for (i = 0; i < hass.length; i++) {
      if (vqVisible(hass[i])) { hasEl = hass[i]; break; }
    }
    if (hasEl) {
      var tip = vqText(root).replace(VQ_TIP, ' ');
      if (/答对|恭喜|回答正确/.test(tip)) feedback = 'correct';
    }
  }
  if (!feedback && !submitVisible) feedback = 'correct';

  var options = [];
  var checked = 0;
  var checkboxes = 0;
  var radios = 0;
  for (var r = 0; r < rows.length && options.length < 8; r++) {
    var row = rows[r];
    var input = null;
    try { input = row.querySelector('input'); } catch (e) { input = null; }
    var type = input ? String(input.type || '').toLowerCase() : '';
    if (type === 'checkbox') checkboxes++;
    if (type === 'radio') radios++;
    try { if (input && input.checked) checked++; } catch (e) {}
    var labelText = '';
    try {
      var label = row.querySelector('label');
      labelText = label ? vqText(label) : vqText(row);
    } catch (e) { labelText = ''; }
    var cleaned = labelText.replace(/\s+/g, ' ').trim();
    var mark = cleaned.match(/^([A-Ha-h])\s*[\.、．,)）:：]\s*/);
    var letter = mark ? String(mark[1]).toUpperCase() : String.fromCharCode(65 + options.length);
    if (mark) cleaned = cleaned.replace(mark[0], '').trim();
    row.setAttribute('data-sfv-opt', letter);
    options.push({ L: letter, text: cleaned.slice(0, 160), type: type });
  }

  var kind = 'single';
  if (checkboxes >= 2) kind = 'multi';
  else if (radios > 0) kind = 'single';
  else if (checked > 0) kind = 'multi';
  if (kind !== 'multi' && options.length === 2) {
    var judgeHits = 0;
    for (i = 0; i < options.length; i++) {
      if (/对|错|正确|错误|是否/.test(options[i].text)) judgeHits++;
    }
    if (judgeHits >= 2) kind = 'judge';
  }

  return {
    present: true,
    submitVisible: submitVisible,
    feedback: feedback,
    kind: kind,
    stem: vqStem(root, rows),
    options: options
  };
}

function vqClickOption(letter) {
  var rows = vqAll(document, '[data-sfv-opt="' + letter + '"]');
  if (!rows.length) return false;
  var row = rows[0];
  var label = null;
  try { label = row.querySelector('label'); } catch (e) { label = null; }
  try { row.scrollIntoView({ block: 'center' }); } catch (e) {}
  try { (label || row).click(); return true; } catch (e) { return false; }
}

function vqClickSubmit() {
  var subs = vqAll(document, VQ_SUBMIT);
  for (var i = 0; i < subs.length; i++) {
    if (!vqVisible(subs[i])) continue;
    try { subs[i].click(); return true; } catch (e) { return false; }
  }
  return false;
}

function vqSettle() {
  var conts = vqAll(document, VQ_CONT);
  for (var i = 0; i < conts.length; i++) {
    if (!vqVisible(conts[i])) continue;
    try { conts[i].click(); return 'clicked'; } catch (e) {}
  }
  var containers = '.tkTopic,.ans-videoquiz,.layui-layer,.layui-dialog,#workpop,#divVideoQuestion,#divExamWork,[role="dialog"],.modal,.popup,.dialog,.popDiv,.maskDiv';
  var boxes = vqAll(document, containers);
  var clickable = 'a,button,input[type=submit],input[type=button],[onclick],[role=button],[class*=btn],[class*=Btn],[id*=btn],[id*=Btn]';
  for (var b = 0; b < boxes.length; b++) {
    if (!vqVisible(boxes[b])) continue;
    var cands = vqAll(boxes[b], clickable);
    for (var c = 0; c < cands.length; c++) {
      var text = vqText(cands[c]).replace(/\s+/g, '').trim();
      if (!text || text.length > 8) continue;
      if (!/^(继续学习|继续下一节|继续)$/.test(text)) continue;
      try { cands[c].click(); return 'clicked'; } catch (e) {}
    }
  }
  return 'none';
}
"""


def _now() -> float:
    """Monotonic clock seam: tests drive the polling loop without waiting."""
    return time.monotonic()


def _expr(body: str) -> str:
    return "(function(){" + _JS_LIB + "\n" + body + "\n})()"


def _read(page: Any) -> dict[str, Any]:
    try:
        raw = page.evaluate(_expr("return JSON.stringify(vqRead());"))
    except Exception:
        return {"present": False}
    if not isinstance(raw, str) or not raw:
        return {"present": False}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {"present": False}
    return parsed if isinstance(parsed, dict) else {"present": False}


def _call_bool(page: Any, body: str) -> bool:
    try:
        return bool(page.evaluate(_expr(body)))
    except Exception:
        return False


def _settle(page: Any, control: Any) -> None:
    try:
        page.evaluate(_expr("return vqSettle();"))
    except Exception:
        pass
    control.throw_if_stopped()


def _options(state: dict[str, Any]) -> list[dict[str, str]]:
    rows = state.get("options")
    out: list[dict[str, str]] = []
    for item in rows if isinstance(rows, list) else []:
        if not isinstance(item, dict):
            continue
        letter = str(item.get("L") or "").strip().upper()[:1]
        text = str(item.get("text") or "").strip()
        if letter and "A" <= letter <= "H":
            out.append({"L": letter, "text": text[:160]})
    return out[:MAX_OPTIONS]


def _result(handled: bool, answered: bool, reason: str) -> dict[str, Any]:
    return {"handled": handled, "answered": answered, "reason": reason}


def _wait_feedback(page: Any, control: Any, timeout: float) -> str:
    """Poll until the platform dismisses the overlay or reports a verdict."""
    deadline = _now() + max(0.0, timeout)
    while True:
        control.throw_if_stopped()
        state = _read(page)
        if not state.get("present"):
            # 超星 often auto-dismisses a correct answer: a vanished overlay is a
            # success, not a missing result.
            return "closed"
        feedback = str(state.get("feedback") or "")
        if feedback in ("incorrect", "correct", "continue"):
            return feedback
        if _now() >= deadline:
            return "timeout"
        control.sleep(POLL_INTERVAL)


def _click_multi(page: Any, control: Any, options: list[dict[str, str]],
                  picked: list[int]) -> dict[str, Any]:
    """Click every chosen option of a 多选题 and submit it.

    The overlay is a modal during playback: leaving it open for the user means
    the video stays paused until they notice, so a multi-select answer is
    clicked option by option here. One option failing aborts the whole answer --
    a partial selection is scored wrong.
    """
    letters = [options[i]["L"] for i in picked]
    for letter in letters:
        if not _call_bool(page, "return vqClickOption(" + json.dumps(letter) + ");"):
            return _result(True, False, "click_failed")
    if not _call_bool(page, "return vqClickSubmit();"):
        return _result(True, True, "submit_unavailable")
    verdict = _wait_feedback(page, control, SUBMIT_TIMEOUT)
    _settle(page, control)
    if verdict in ("closed", "correct", "continue"):
        return _result(True, True, "correct")
    if verdict == "incorrect":
        # Never retry a multi-select: swapping letters is a guess.
        return _result(True, True, "incorrect")
    return _result(True, True, "unconfirmed")


def handle_popup_quiz(page: Any, control: Any, client: AIClient, *,
                      mode: str = MODE_ASSIST, timeout: float = 25.0) -> dict[str, Any]:
    """Answer one 弹题 if it is on screen; return promptly when it is not."""
    if mode not in MODES:
        raise ValueError(ERROR_VIDEO_QUIZ_INVALID_MODE)
    control.throw_if_stopped()

    state = _read(page)
    if not state.get("present"):
        control.sleep(POPUP_GRACE_SECONDS)
        state = _read(page)
    if not state.get("present"):
        return _result(False, False, "no_popup")

    feedback = str(state.get("feedback") or "")
    if feedback in ("correct", "continue"):
        _settle(page, control)
        return _result(True, False, "already_answered")
    if not state.get("submitVisible"):
        # The overlay stays up with #videoquiz-submit hidden after submission;
        # that is "answered and waiting", not "no popup".
        _settle(page, control)
        return _result(True, False, "already_answered")

    options = _options(state)
    if len(options) < 2:
        return _result(True, False, "no_options")
    texts = [item["text"] for item in options]
    stem = str(state.get("stem") or "")[:MAX_STEM_CHARS]
    multi = str(state.get("kind") or "") == "multi"
    try:
        if multi:
            picked = client.answer_multi(stem, texts)
        else:
            index = client.answer_choice(stem, texts)
            picked = [index] if isinstance(index, int) and not isinstance(index, bool) else []
    except AIError as exc:
        return _result(True, False, "ai_" + ("disabled" if "DISABLED" in exc.code else "unavailable"))
    except Exception:
        return _result(True, False, "answer_failed")
    if not picked or any(not 0 <= i < len(options) for i in picked):
        # No confident answer: never click at random (reference: 不乱点).
        return _result(True, False, "no_confident_answer")
    if multi:
        return _click_multi(page, control, options, picked)
    index = picked[0]

    letter = options[index]["L"]
    if not _call_bool(page, "return vqClickOption(" + json.dumps(letter) + ");"):
        return _result(True, False, "click_failed")

    if mode != MODE_AUTO:
        # Assist: the option is chosen but the submit button is the user's call,
        # exactly like the chapter quiz in assist mode.
        return _result(True, True, "assist_ready")

    if not _call_bool(page, "return vqClickSubmit();"):
        return _result(True, True, "submit_unavailable")

    verdict = _wait_feedback(page, control, min(SUBMIT_TIMEOUT, max(1.0, timeout)))
    if verdict in ("closed", "correct", "continue"):
        _settle(page, control)
        return _result(True, True, "correct")
    if verdict == "incorrect" and len(options) == 2:
        # Measured: a 判断题 only has 2 options, so the other one is the answer.
        # More than 2 options are never retried -- that is a guess.
        other = options[1]["L"] if options[0]["L"] == letter else options[0]["L"]
        if not _call_bool(page, "return vqClickOption(" + json.dumps(other) + ");"):
            return _result(True, True, "incorrect")
        if not _call_bool(page, "return vqClickSubmit();"):
            return _result(True, True, "incorrect")
        retry = _wait_feedback(page, control, min(SUBMIT_TIMEOUT, max(1.0, timeout)))
        if retry in ("closed", "correct", "continue"):
            _settle(page, control)
            return _result(True, True, "correct_retry")
        _settle(page, control)
        return _result(True, True, "incorrect")
    if verdict == "incorrect":
        _settle(page, control)
        return _result(True, True, "incorrect")
    _settle(page, control)
    return _result(True, True, "unconfirmed")
