"""Dismissing Chaoxing's own interruptions, and telling a real one from noise.

WHY this exists: a Chaoxing chapter is not a video with an ad in front of it.  Between
and during task points the platform inserts its own layers:

  * 我知道了 / 确定 notices ("请注意本课程的学习时长统计规则", autoplay hints)
  * 继续学习 / 继续下一节 after a 弹题 (in-video quiz) is answered
  * 评分 (rate-this-lesson) layers, normally a layui layer with its own close control
  * 扫码 / 验证码 / 人脸识别 / 安全验证 layers, which a *human* must clear
  * a whole-page antispider takeover, which shows no readable overlay at all

The last two must never be clicked away: doing so is exactly how a run reports
"skipped 11 chapters" and a false success.  So this module splits the two jobs -
dismiss what is clickable, and *report* (never handle) what needs a human.

WHY detection is so paranoid (all of it measured, not defensive style):

  * The course body itself contains the words 人脸识别 - an AI course's 1.4 document
    section does - so scanning a page's innerText once froze a whole run.  Only
    elements that look like a *layer* are inspected, and the keyword scan skips
    anything belonging to the in-video quiz (.ans-videoquiz / #videoquiz-submit),
    whose question text legitimately talks about 验证码.
  * cloneNode is never used: a detached node has no layout, so innerText degrades to
    textContent (measured 715 chars -> 99987 chars) and the length filter stops
    working.  It once deadlocked a video chapter for three minutes.
  * A whole-page take-over (antispider / ShowVerify / verify.ac) has no overlay to
    read, so the URL is checked before any DOM scan.

Nothing here ever returns dialogue text: only a short kind, because the body may
contain a one-time code or a phone number.
"""
from __future__ import annotations

import json
from typing import Any

from .cdp import Page

#: Short kinds.  Anything else is reported as no blocker at all.
BLOCK_VERIFY = "verify"
BLOCK_NOTICE = "notice"
BLOCK_LOGIN = "login"

#: Same-origin frames are where the player and its layers live.
MAX_FRAME_DEPTH = 4

#: A layer must be at least this big to be a layer and not a stray badge.
MIN_LAYER_W = 80
MIN_LAYER_H = 60

#: Never dispatch more than this many clicks in one call: a mis-targeted button that
#: re-opens its own layer would otherwise loop forever inside a single page turn.
MAX_CLICKS = 6

MARK_DISMISS = "/*ch:block:dismiss*/"
MARK_DETECT = "/*ch:block:detect*/"

_DISMISS_JS = r"""(() => {
  /*ch:block:dismiss*/
  // Continue/dismiss texts.  The first three come from the in-video quiz layer
  // (videoQuiz.ts CONTINUE_TEXTS): after a 弹题 the platform may either close the
  // layer itself or leave a button, and only the button moves the video on.
  const TEXTS = ['继续学习', '继续下一节', '继续', '我知道了', '知道了', '确定'];
  const IDS = ['videoquiz-continue', 'continueLearn', 'btnContinue', 'nextLearn', 'popok'];
  const CLICKABLE = 'a,button,input[type=submit],input[type=button],[onclick],[role=button],[class*=btn],[class*=Btn],[id*=btn],[id*=Btn]';
  // Autoplay hints: the same big-play selectors keepalive.wakeUp uses.  They are not
  // a layer at all - the platform draws its own poster button over the video.
  const PLAY = ['.play-btn', '.prism-big-play-btn', '.vjs-big-play-button', '[class*="big-play"]', '[class*="playBtn"]'];
  const LAYER = '.layui-layer,.layui-dialog,.popDiv,.maskDiv,.markPopup,#workpop,#divVideoQuestion,#divExamWork,[role="dialog"],.modal,.popup,.dialog';
  // A layui rating layer is closed by its own control; guessing Chinese wording for
  // "rate later" is how you end up clicking 评分 and opening another layer.
  const LAYER_CLOSE = '.layui-layer-close,.layui-layer-setwin a,[class*="close"],[class*="Close"]';
  const MINW = __MINW__, MINH = __MINH__, MAXCLICKS = __MAXCLICKS__;
  let clicks = 0;
  const seen = [];
  const visible = function (el) {
    let r = null;
    try { r = el.getBoundingClientRect(); } catch (e) { return false; }
    if (!r || r.width < 1 || r.height < 1) return false;
    let cs = null;
    try { cs = (el.ownerDocument.defaultView || window).getComputedStyle(el); } catch (e) { return true; }
    if (!cs) return true;
    if (cs.display === 'none' || cs.visibility === 'hidden') return false;
    if (cs.opacity !== '' && Number(cs.opacity) === 0) return false;
    return true;
  };
  const norm = function (t) {
    return String(t || '').replace(/[＞＜>\s]/g, '').trim();
  };
  const hit = function (el) {
    if (!el) return false;
    if (!visible(el)) return false;
    if (clicks >= MAXCLICKS) return false;
    for (let i = 0; i < seen.length; i++) if (seen[i] === el) return false;
    // A short label only: "继续学习" is a button, "继续学习下一章作业" is a body link.
    const t = norm(el.innerText || el.value || el.textContent);
    const ok = t.length > 0 && t.length <= 8;
    if (!ok) return false;
    let wanted = false;
    for (let i = 0; i < TEXTS.length; i++) if (t === TEXTS[i]) wanted = true;
    if (!wanted) return false;
    seen.push(el);
    try { el.scrollIntoView({ block: 'center' }); } catch (e) {}
    try { el.click(); } catch (e) {
      try { el.dispatchEvent(new (el.ownerDocument.defaultView || window).MouseEvent('click', { bubbles: true })); } catch (e2) {}
    }
    clicks++;
    return true;
  };
  const walk = function (win, depth) {
    if (depth > __MAX_DEPTH__) return;
    let doc = null;
    try { doc = win.document; } catch (e) { return; }
    if (!doc) return;
    // 1. explicit continue / dismiss ids first: they are unambiguous and the layer
    //    that owns them usually disappears on click.
    for (let i = 0; i < IDS.length; i++) {
      let el = null;
      try { el = doc.getElementById(IDS[i]); } catch (e) { el = null; }
      if (el) hit(el);
    }
    // 2. text buttons inside visible layers, then document-wide (a notice bar is not
    //    always wrapped in a layer element).
    let roots = [];
    try { roots = Array.prototype.slice.call(doc.querySelectorAll(LAYER)); } catch (e) { roots = []; }
    for (let i = 0; i < roots.length; i++) {
      let r = null;
      try { r = roots[i].getBoundingClientRect(); } catch (e) { r = null; }
      if (!r || r.width < MINW || r.height < MINH) continue;
      if (!visible(roots[i])) continue;
      let cands = null;
      try { cands = roots[i].querySelectorAll(CLICKABLE); } catch (e) { cands = null; }
      if (cands) for (let j = 0; j < cands.length; j++) hit(cands[j]);
      let closers = null;
      try { closers = roots[i].querySelectorAll(LAYER_CLOSE); } catch (e) { closers = null; }
      if (closers) for (let j = 0; j < closers.length; j++) {
        const c = closers[j];
        if (!visible(c)) continue;
        if (clicks >= MAXCLICKS) break;
        // Only the layer's own close control, and only when it is a real control
        // (an a/button/i), never an arbitrary element that merely matches a class
        // name containing "close".
        const tag = String(c.tagName || '').toUpperCase();
        if (tag !== 'A' && tag !== 'BUTTON' && tag !== 'I' && tag !== 'SPAN') continue;
        let dup = false;
        for (let k = 0; k < seen.length; k++) if (seen[k] === c) dup = true;
        if (dup) continue;
        seen.push(c);
        try { c.click(); } catch (e) {}
        clicks++;
      }
    }
    let all = null;
    try { all = doc.querySelectorAll(CLICKABLE); } catch (e) { all = null; }
    if (all) for (let i = 0; i < all.length; i++) hit(all[i]);
    // 3. autoplay poster button: only when a real video exists and is sitting paused,
    //    so an unrelated page's play-like control is never touched.
    let paused = false;
    try {
      const vs = doc.querySelectorAll('video');
      for (let i = 0; i < vs.length; i++) {
        let r = null;
        try { r = vs[i].getBoundingClientRect(); } catch (e) { r = null; }
        if (!r || r.width < 100 || r.height < 60) continue;
        if (vs[i].paused && !vs[i].ended) paused = true;
      }
    } catch (e) {}
    if (paused && clicks < MAXCLICKS) {
      for (let i = 0; i < PLAY.length; i++) {
        let el = null;
        try { el = doc.querySelector(PLAY[i]); } catch (e) { el = null; }
        if (!el || !visible(el)) continue;
        let dup = false;
        for (let k = 0; k < seen.length; k++) if (seen[k] === el) dup = true;
        if (dup) continue;
        seen.push(el);
        try { el.click(); } catch (e) {}
        clicks++;
        break;
      }
    }
    let ifr = null;
    try { ifr = doc.querySelectorAll('iframe'); } catch (e) { ifr = null; }
    if (ifr) for (let i = 0; i < ifr.length; i++) {
      try { if (ifr[i].contentWindow) walk(ifr[i].contentWindow, depth + 1); } catch (e) {}
    }
  };
  walk(window, 0);
  return clicks;
})()"""

_DETECT_JS = r"""(() => {
  /*ch:block:detect*/
  // 1. A whole-page take-over shows no overlay to read, so the URL decides first.
  //    This is NOT gated by autoPauseOnVerify in the reference: it always needs a
  //    human, and treating it as ignorable is what produced "skipped 11 chapters".
  const href = String(window.location.href || '');
  if (/antispider|ShowVerify|verify\.ac/i.test(href)) return { kind: 'verify' };
  if (/passport2|\/login/i.test(href)) return { kind: 'login' };
  // The keyword table is inlined (not hoisted) because a RegExp literal cannot cross
  // the evaluate boundary the way the reference engine shipped it.
  const VERIFY = [
    /扫码|扫描二维码|手机(.{0,4})确认|微信扫一扫/,
    /验证码|短信验证|图形验证|拖动滑块|请输入(.{0,6})码/,
    /人脸|活体|面部识别/,
    /安全验证|身份验证|重新验证/
  ];
  const LAYER = '.layui-layer,.layui-dialog,.layui-mask,.maskDiv,.popDiv,.markPopup,.qrcode-layer,[class*="scanCode"],[class*="qrcode"],[class*="verify"],[class*="captcha"],[class*="dialog"],.modal,.ant-modal,.el-dialog';
  const NOTICE = ['我知道了', '知道了', '确定', '继续学习', '继续下一节'];
  const MINW = __MINW__, MINH = __MINH__;
  const visible = function (el) {
    let r = null;
    try { r = el.getBoundingClientRect(); } catch (e) { return null; }
    if (!r || r.width < MINW || r.height < MINH) return null;
    let cs = null;
    try { cs = (el.ownerDocument.defaultView || window).getComputedStyle(el); } catch (e) { cs = null; }
    if (cs) {
      if (cs.display === 'none' || cs.visibility === 'hidden') return null;
      if (cs.opacity !== '' && Number(cs.opacity) === 0) return null;
    }
    return r;
  };
  const norm = function (t) { return String(t || '').replace(/[＞＜>\s]/g, ''); };
  const look = function (win, depth) {
    if (depth > __MAX_DEPTH__) return null;
    let doc = null;
    try { doc = win.document; } catch (e) { return null; }
    if (!doc) return null;
    let roots = null;
    try { roots = doc.querySelectorAll(LAYER); } catch (e) { roots = null; }
    if (roots) for (let i = 0; i < roots.length; i++) {
      const el = roots[i];
      if (!visible(el)) continue;
      // The in-video quiz is not a blocker, and its question text may contain the
      // very keywords below (a networking lesson asks about 验证码).  Skip it whole.
      let quiz = false;
      try {
        if (el.matches('.ans-videoquiz, #videoquiz-submit')) quiz = true;
        else if (el.querySelector('.ans-videoquiz, #videoquiz-submit')) quiz = true;
      } catch (e) {}
      if (quiz) continue;
      let text = '';
      try { text = String(el.innerText || ''); } catch (e) { text = ''; }
      if (text.length < 4) continue;
      if (text.length > 4000) continue;
      for (let k = 0; k < VERIFY.length; k++) {
        if (VERIFY[k].test(text)) return { kind: 'verify' };
      }
      // A layer with a dismiss-only button is a notice; anything longer is content.
      const t = norm(text);
      if (t.length <= 120) {
        for (let k = 0; k < NOTICE.length; k++) {
          if (t === NOTICE[k]) return { kind: 'notice' };
        }
      }
      let btns = null;
      try { btns = el.querySelectorAll('a,button,[role="button"]'); } catch (e) { btns = null; }
      if (btns) for (let j = 0; j < btns.length; j++) {
        const bt = norm(btns[j].innerText || btns[j].textContent);
        if (!bt || bt.length > 8) continue;
        for (let k = 0; k < NOTICE.length; k++) {
          if (bt === NOTICE[k]) return { kind: 'notice' };
        }
      }
    }
    // Fallback: a floating box (position fixed|absolute, real z-index) that carries a
    // dismiss button.  Same shape the reference uses for the "step 2" scan; a
    // detached clone is never used (innerText would degrade to textContent).
    let any = null;
    try { any = doc.querySelectorAll('div,section,aside,form,dialog'); } catch (e) { any = null; }
    if (any) for (let i = 0; i < any.length; i++) {
      const el = any[i];
      const r = visible(el);
      if (!r) continue;
      if (r.width < 120 || r.height < 50) continue;
      let cs = null;
      try { cs = (el.ownerDocument.defaultView || window).getComputedStyle(el); } catch (e) { cs = null; }
      if (!cs) continue;
      if (cs.position !== 'fixed' && cs.position !== 'absolute') continue;
      const z = Number(cs.zIndex);
      if (!isFinite(z) || z <= 0) continue;
      let text = '';
      try { text = String(el.innerText || ''); } catch (e) { continue; }
      if (text.length < 1 || text.length > 120) continue;
      let quiz = false;
      try {
        if (el.matches('.ans-videoquiz, #videoquiz-submit')) quiz = true;
        else if (el.querySelector('.ans-videoquiz, #videoquiz-submit')) quiz = true;
      } catch (e) {}
      if (quiz) continue;
      for (let k = 0; k < VERIFY.length; k++) {
        if (VERIFY[k].test(text)) return { kind: 'verify' };
      }
      const t = norm(text);
      for (let k = 0; k < NOTICE.length; k++) {
        if (t === NOTICE[k]) return { kind: 'notice' };
      }
    }
    let ifr = null;
    try { ifr = doc.querySelectorAll('iframe'); } catch (e) { ifr = null; }
    if (ifr) for (let i = 0; i < ifr.length; i++) {
      try {
        if (ifr[i].contentWindow) {
          const got = look(ifr[i].contentWindow, depth + 1);
          if (got) return got;
        }
      } catch (e) {}
    }
    return null;
  };
  return look(window, 0) || { kind: null };
})()"""

def _finish(script: str, **values: Any) -> str:
    """Substitute the numeric literals one script needs."""
    replacements = {
        "__MAX_DEPTH__": str(MAX_FRAME_DEPTH),
        "__MINW__": str(MIN_LAYER_W),
        "__MINH__": str(MIN_LAYER_H),
        "__MAXCLICKS__": str(MAX_CLICKS),
    }
    for key, value in values.items():
        replacements["__" + key.upper() + "__"] = json.dumps(value)
    text = script
    for key, value in replacements.items():
        text = text.replace(key, value)
    return text


def dismiss_blockers(page: Page) -> int:
    """Click away every dismissible overlay on this page; return how many clicks.

    Covers the continue button of an answered 弹题, 我知道了 / 确定 notices, the
    autoplay poster button, and the close control of a layui rating layer.  A
    verification layer is *not* touched here - use detect_blocking_dialog and hand
    the browser to the person instead.  A return of 0 means "nothing dismissible was
    found", not "the page is free of blockers".
    """
    try:
        raw = page.evaluate(_finish(_DISMISS_JS))
    except Exception:
        return 0
    try:
        return max(0, int(raw or 0))
    except (TypeError, ValueError):
        return 0


def detect_blocking_dialog(page: Page) -> str | None:
    """Report a blocker that needs a human, as one short kind, or None.

    Returns "verify" (scan code / captcha / face / safety challenge, including a
    whole-page antispider take-over), "notice" (a layer whose only real action is a
    dismiss button, i.e. dismiss_blockers has work to do) or "login" (the session
    dropped to the passport page).  The body of the dialog is never returned: it may
    contain a one-time code or a phone number.
    """
    try:
        raw = page.evaluate(_finish(_DETECT_JS))
    except Exception:
        return None
    kind = None
    if isinstance(raw, dict):
        kind = raw.get("kind")
    elif isinstance(raw, str):
        kind = raw
    if kind in (BLOCK_VERIFY, BLOCK_NOTICE, BLOCK_LOGIN):
        return str(kind)
    return None
