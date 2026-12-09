"""Page-side anti-pause / anti-idle defences for a playing Chaoxing video.

WHY this exists: the Chaoxing player does not stop because a person pressed pause.
It stops because an *environment* counter moved:

  * document.visibilityState / document.hasFocus()
      The study-time counter only accumulates while the page is visible and the
      window has focus.  A minimised, covered or merely unfocused window keeps
      decoding media while the platform stops counting minutes, and the platform
      also uses the pair as an "is a human watching" hint.
  * mouseleave / mouseout on the player container
      The player pauses itself when the pointer leaves the video box.  This is the
      platform's own "you walked away" heuristic, not our code.  Dispatching
      mousemove / mouseover / mouseenter back into the document is what revives it.
  * focus / focusin / visibilitychange window events
      The player's handlers re-check the two counters above on these events, so they
      must be re-fired at least as often as the platform re-evaluates them.
  * the media element's own paused flag
      Whatever the cause, the element ends up paused with duration > 0 and
      ended === false; re-issuing play() is the only way to continue.

Every defence below addresses exactly one of those counters; none of them touches
playbackRate.  Rate is owned by the video module because the platform clamps and
watches it (see video.prepare) - a keepalive that silently re-applied a rate would
fight that rule every 300 ms.

WHY no background thread: cdp.Page speaks one DevTools websocket with
request/response correlation, so a second thread calling evaluate would interleave
frames on that socket.  The fast (300 ms) defence therefore lives *inside the page*
as a setInterval - the same shape the reference engine injects - and the host-side
Keepalive.tick only tops it up from the engine's own loop.

WHY the page-side ticker must be silenceable: the platform decides whether to
refresh a login QR code by watching for "environment changed".  While a QR / captcha
/ face-verification overlay is up, our own keepalive events are what keep refreshing
the code and make it impossible to scan (measured: two rounds 26 s apart declared
"dialog handled" while the user had not scanned at all).  set_manual_block sets
window.__kaBlocked so every defence here goes quiet until it is cleared.
"""
from __future__ import annotations

import json
from typing import Any

from .cdp import Page
from .control import TaskControl

#: Markers let a fake page (tests) identify which injected script arrived.
MARK_INSTALL = "/*ch:keep:install*/"
MARK_TICK = "/*ch:keep:tick*/"
MARK_BLOCK = "/*ch:keep:block*/"

#: The platform re-evaluates visibility/focus on a ~300 ms cadence.
TICKER_INTERVAL_MS = 300

#: The player itself lives one or two same-origin frames deep (top > if0 > if0).
MAX_FRAME_DEPTH = 4

_INSTALL_JS = r"""(() => {
  /*ch:keep:install*/
  // The reference engine had to avoid named functions inside evaluate because it
  // serialised a TypeScript function and esbuild injected __name(...) into the body,
  // which the browser does not define -> ReferenceError -> the whole script died
  // inside a catch.  This port sends source text instead, so plain function
  // declarations are safe and are used for the frame walk.
  const install = function (win, depth) {
    if (depth > __MAX_DEPTH__) return 0;
    let doc = null;
    try { doc = win.document; } catch (e) { doc = null; }
    if (!doc) return 0;
    let done = 0;
    try {
      if (!win.__sfKaOn) {
        win.__sfKaOn = true;
        if (win.__kaBlocked === undefined) win.__kaBlocked = false;
        win.__pauses = [];
        win.__plays = 0;
        // Pause diagnostics: who called pause() and from where.  The only way to
        // tell "the platform paused us" from "we paused ourselves" is the stack of
        // the pause() caller.
        const origPause = win.HTMLMediaElement.prototype.pause;
        win.HTMLMediaElement.prototype.pause = function () {
          try {
            const stack = String(new Error().stack || '').split('\n').slice(1, 4).join(' >> ');
            win.__pauses.push({ kind: 'call', stack: stack });
            if (win.__pauses.length > 8) win.__pauses.shift();
          } catch (e) {}
          return origPause.apply(this, arguments);
        };
        const origPlay = win.HTMLMediaElement.prototype.play;
        win.HTMLMediaElement.prototype.play = function () {
          try { win.__plays = win.__plays + 1; } catch (e) {}
          return origPlay.apply(this, arguments);
        };
        try {
          doc.addEventListener('pause', function (e) {
            try {
              const el = e.target;
              if (el && (el.tagName === 'VIDEO' || el.tagName === 'AUDIO')) {
                win.__pauses.push({ kind: 'evt', trusted: e.isTrusted });
                if (win.__pauses.length > 8) win.__pauses.shift();
              }
            } catch (err) {}
          }, true);
        } catch (e) {}
        win.setInterval(function () {
          try {
            if (win.__kaBlocked) return;
            const d = win.document;
            if (!d) return;
            // Drive ONLY the locked target.  Lifting every video on the page was
            // measured to run two task points at once ("the chapter's two videos
            // take turns on screen").
            let target = d.querySelector('video[data-ch-target="1"]');
            if (!target) {
              const cands = d.querySelectorAll('video');
              for (let i = 0; i < cands.length; i++) {
                const c = cands[i];
                let cr = null;
                try { cr = c.getBoundingClientRect(); } catch (e) { cr = null; }
                if (!cr || cr.width < 100 || cr.height < 60) continue;
                if (c.ended) continue;
                target = c;
                break;
              }
            }
            const vs = d.querySelectorAll('video');
            for (let i = 0; i < vs.length; i++) {
              const v = vs[i];
              try {
                if (target && v !== target) {
                  if (!v.paused) v.pause();
                  continue;
                }
                if (v.duration > 0 && !v.ended && v.paused) {
                  const p = v.play();
                  if (p && typeof p.catch === 'function') p.catch(function () {});
                }
                // NOTE: playbackRate is deliberately NOT maintained here.  The
                // platform clamps a raised rate back to 1x; video.prepare decides
                // once per call whether a rate should be applied at all.
              } catch (e) {}
            }
            const ev = ['mousemove', 'mouseover', 'mouseenter'];
            for (let i = 0; i < ev.length; i++) {
              try { d.dispatchEvent(new win.MouseEvent(ev[i], { bubbles: true, clientX: 420, clientY: 300 })); } catch (e) {}
            }
            try { win.dispatchEvent(new win.Event('focus')); win.dispatchEvent(new win.Event('focusin')); } catch (e) {}
          } catch (e) {}
        }, __INTERVAL__);
        done++;
      }
    } catch (e) {}
    let ifr = null;
    try { ifr = doc.querySelectorAll('iframe'); } catch (e) { ifr = null; }
    if (ifr) {
      for (let i = 0; i < ifr.length; i++) {
        try {
          if (ifr[i].contentWindow) done += install(ifr[i].contentWindow, depth + 1);
        } catch (e) {}
      }
    }
    return done;
  };
  return install(window, 0);
})()"""

_TICK_JS = r"""(() => {
  /*ch:keep:tick*/
  // One host-side top-up of the same counters the page-side ticker defends.
  // Deliberately DOM-level instead of Input.dispatchMouseEvent: this browser window
  // is shared with the person using the app, so moving the real pointer would take
  // their cursor away.  The player listens to DOM events, and those are what the
  // reference engine's own page ticker dispatches too.
  const poke = function (win, depth) {
    if (depth > __MAX_DEPTH__) return 0;
    let doc = null;
    try { doc = win.document; } catch (e) { doc = null; }
    if (!doc) return 0;
    let spent = 0;
    try {
      if (win.__kaBlocked) return 0;
    } catch (e) {}
    try {
      const ev = ['mousemove', 'mouseover', 'mouseenter'];
      for (let i = 0; i < ev.length; i++) {
        doc.dispatchEvent(new win.MouseEvent(ev[i], { bubbles: true, clientX: 420, clientY: 300 }));
      }
      spent++;
    } catch (e) {}
    try {
      win.dispatchEvent(new win.Event('focus'));
      win.dispatchEvent(new win.Event('focusin'));
      doc.dispatchEvent(new win.Event('visibilitychange'));
      spent++;
    } catch (e) {}
    try {
      let target = doc.querySelector('video[data-ch-target="1"]');
      if (!target) {
        const cands = doc.querySelectorAll('video');
        for (let i = 0; i < cands.length; i++) {
          const c = cands[i];
          let cr = null;
          try { cr = c.getBoundingClientRect(); } catch (e) { cr = null; }
          if (!cr || cr.width < 100 || cr.height < 60) continue;
          if (c.ended) continue;
          target = c;
          break;
        }
      }
      if (target && target.paused && target.duration > 0 && !target.ended) {
        const p = target.play();
        if (p && typeof p.catch === 'function') p.catch(function () {});
        spent++;
      }
    } catch (e) {}
    let ifr = null;
    try { ifr = doc.querySelectorAll('iframe'); } catch (e) { ifr = null; }
    if (ifr) {
      for (let i = 0; i < ifr.length; i++) {
        try {
          if (ifr[i].contentWindow) spent += poke(ifr[i].contentWindow, depth + 1);
        } catch (e) {}
      }
    }
    return spent;
  };
  return poke(window, 0);
})()"""

_BLOCK_JS = r"""(() => {
  /*ch:keep:block*/
  const set = function (win, depth, blocked) {
    if (depth > __MAX_DEPTH__) return 0;
    let doc = null;
    try { doc = win.document; } catch (e) { doc = null; }
    if (!doc) return 0;
    let n = 0;
    try { win.__kaBlocked = blocked; n++; } catch (e) {}
    let ifr = null;
    try { ifr = doc.querySelectorAll('iframe'); } catch (e) { ifr = null; }
    if (ifr) {
      for (let i = 0; i < ifr.length; i++) {
        try {
          if (ifr[i].contentWindow) n += set(ifr[i].contentWindow, depth + 1, blocked);
        } catch (e) {}
      }
    }
    return n;
  };
  return set(window, 0, __BLOCKED__);
})()"""


def _finish(script: str, **values: Any) -> str:
    """Substitute the numeric / boolean literals one script needs."""
    replacements = {
        "__MAX_DEPTH__": str(MAX_FRAME_DEPTH),
        "__INTERVAL__": str(TICKER_INTERVAL_MS),
    }
    for key, value in values.items():
        replacements["__" + key.upper() + "__"] = json.dumps(value)
    text = script
    for key, value in replacements.items():
        text = text.replace(key, value)
    return text


class Keepalive:
    """Cooperative keepalive for one page: install once, then top up per loop turn.

    tick() is called from the engine's own polling loop instead of a thread (see the
    module docstring).  It returns True when at least one defence was delivered to
    the page, so a caller can tell "page accepted the nudge" from "page refused or
    is parked behind a manual-intervention overlay"; both of the latter report False.
    """

    def __init__(self, page: Page) -> None:
        self.page = page
        self._control: TaskControl | None = None
        self._installed = False
        self._ticks = 0

    # --- lifecycle -------------------------------------------------------
    def start(self, control: TaskControl | None = None) -> None:
        """Remember the control gate, release a parked ticker, make sure it exists.

        stop() parks the page-side ticker behind __kaBlocked; starting the next task
        point must release it, otherwise that video would play with every defence
        still silent.
        """
        self._control = control
        set_manual_block(self.page, False)
        self._install()

    def stop(self) -> None:
        """Silence every defence, on the page as well as on the host side.

        The page-side interval cannot be removed (a re-mounted iframe would keep a
        stale handle), so it is parked behind __kaBlocked - the same flag the
        reference engine uses, which is also why clearing it resumes the ticker.
        """
        self._control = None
        set_manual_block(self.page, True)

    # --- per-loop defence ------------------------------------------------
    def tick(self) -> bool:
        """Deliver one round of anti-pause / anti-idle events.  True if sent."""
        control = self._control
        if control is not None:
            control.throw_if_stopped()
            if getattr(control, "paused", False):
                # Paused by the user: hands off the page entirely, exactly like the
                # QR-code case, or the platform reads the motion as a change of
                # environment.
                return False
        if not self._installed and not self._install():
            return False
        self._ticks += 1
        try:
            spent = self.page.evaluate(_finish(_TICK_JS))
        except Exception:
            return False
        return bool(spent)

    @property
    def ticks(self) -> int:
        return self._ticks

    def _install(self) -> bool:
        try:
            self.page.evaluate(_finish(_INSTALL_JS))
        except Exception:
            return False
        self._installed = True
        return True


def set_manual_block(page: Page, blocked: bool) -> bool:
    """Park (or release) every keepalive defence while a human must intervene.

    The platform refreshes a scan-code / captcha overlay whenever the environment
    changes, so our own keepalive events are what make the code unscannable.
    Callers must re-assert this on every polling turn: the platform re-mounts the
    player iframe, and a fresh document does not carry the flag.
    """
    try:
        page.evaluate(_finish(_BLOCK_JS, blocked=bool(blocked)))
    except Exception:
        return False
    return True
