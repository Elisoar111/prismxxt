"""Playing one Chaoxing video task point to the end, in a page that resists it.

WHY a dedicated module: "just call play()" fails on Chaoxing for five separate
reasons, each of which cost a real run:

1. There is more than one <video> on a page.  A chapter's two task points load two
   players, and an old engine that picked by "first visible" or "first playing" ran
   both of them ("the chapter's two videos take turns on screen").  So exactly ONE
   definition of "the video being worked on" exists: the DOM attribute
   data-ch-target="1" (TARGET_ATTR).  Selection, the keepalive ticker and every
   resume path all read that attribute and nothing else.

2. The player pauses itself.  Losing focus, a background tab, the pointer leaving
   the video box, or the platform's own idle check all end in "element paused with
   duration > 0".  The host loop resumes it, and keepalive keeps the page-level
   counters moving.  Both are needed: events alone do not restart a paused element,
   and play() alone does not stop the player from pausing again.

3. Completion cannot be inferred from the clock.  The platform's authority is the
   task-point frame's own ans-job-finished class, which is more reliable than either
   the duration or the src (src carries a session token that changes on every
   reload).  Duration is therefore only a *candidate* signal: it has to be confirmed
   by the platform's flag, retried a few polls, before "completed" is reported.
   Reporting completion early is the worst possible failure - it makes the run skip
   task points and look successful.

4. A raised playbackRate is detected.  The settings default is 1x, and rate is only
   written when the caller explicitly asks for more than 1x; a keepalive never
   re-applies it, and a clamped rate is accepted instead of fought.

5. A stalled player is not a finished one.  currentTime frozen for a long time means
   a stuck buffer or a 弹题 waiting, so the loop re-seeks to the last good position
   and re-issues play(); only after too many fruitless nudges does it fail closed
   with ERROR_VIDEO_STALLED.

VIDEO_DONE_TOLERANCE_SEC is shared by "is it finished" and "is this target already
played" on purpose.  A historic bug used 5 s in one place and 1 s in the other: a
477 s video was judged done at 472 s but "already played" at 476 s, so a 475.5 s
video was never considered finished and every reload replayed it - one chapter, two
videos, the first replaying forever, the second never reached.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from .blocker import MAX_FRAME_DEPTH
from .cdp import Page
from .control import TaskControl
from .keepalive import Keepalive

ERROR_VIDEO_UNSUPPORTED = "XUEXITONG_VIDEO_UNSUPPORTED"
ERROR_VIDEO_STALLED = "XUEXITONG_VIDEO_STALLED"
ERROR_VIDEO_INCOMPLETE = "XUEXITONG_VIDEO_INCOMPLETE"

OUTCOME_COMPLETED = "completed"
OUTCOME_LEFT = "left"
OUTCOME_UNSUPPORTED = "unsupported"

#: A video counts as played out at duration - this many seconds.  MUST be one value:
#: see the module docstring for the 477 s / 475.5 s replay loop this prevents.
VIDEO_DONE_TOLERANCE_SEC = 5.0

#: A mixed video + document chapter creates the <video> before it has a duration.
VIDEO_META_TIMEOUT_SEC = 8.0

#: The single definition of "which video is playing" (see reason 1).
TARGET_ATTR = "data-ch-target"

#: Where the platform records "this task point is finished" for us to read back.
FINISHED_MARK_ATTR = "data-ch-finished"

#: The task-point wrapper.  The class on it turns into ans-job-finished when the
#: platform counts the point - the authoritative completion signal (reason 3).
JOB_HOST_SELECTOR = '[class*="ans-attach-ct"], [class*="ans-job-wrap"], [class*="ans-job"]'
JOB_FINISHED_CLASS = "ans-job-finished"

#: A player smaller than this is a thumbnail or an off-screen duplicate, not the one.
MIN_VIDEO_W = 100
MIN_VIDEO_H = 60

#: The reference polls every 3000 ms because its page-side ticker does the real work.
#: This port polls every 500 ms so a pause is resumed within a few hundred ms; the
#: page-side ticker (keepalive, 300 ms) still does the fast work, and the extra cost
#: is one Runtime.evaluate per second.
POLL_SECONDS = 0.5

#: Consecutive near-the-end polls required before "completed" without the platform
#: flag.  A player that seeks back to the start resets this counter.
END_CONFIRM_POLLS = 3

#: currentTime must advance by more than this to count as progress.
POSITION_EPSILON = 0.25

#: Hard ceiling for one video.  The reference loops forever and relies on the person
#: pressing Stop; a fail-closed ceiling keeps a wedged player from holding a run open.
MAX_VIDEO_SECONDS = 4 * 3600.0

MARK_READ = "/*ch:video:read*/"
MARK_PREPARE = "/*ch:video:prepare*/"
MARK_NUDGE = "/*ch:video:nudge*/"


class VideoError(Exception):
    """A video task point could not be driven to a trustworthy conclusion."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code if not detail else code + ": " + detail)
        self.code = code
        self.detail = detail


@dataclass
class VideoSession:
    """One snapshot of the targeted player.  All values come from the element."""

    found: bool = False
    paused: bool = False
    current: float = 0.0
    duration: float = 0.0
    rate: float = 1.0
    muted: bool = False
    finished: bool = False


@dataclass
class _Probe:
    """Read plus the platform signals that are not part of the media element."""

    session: VideoSession = field(default_factory=VideoSession)
    job_finished: bool = False
    src: str = ""


# One script serves both reading and preparing so that the selection rules cannot
# drift apart (reason 1).  Tokens are substituted by _finish.
_SCAN_JS = r"""(() => {
  __MARKER__
  const MINW = __MINW__, MINH = __MINH__, TOL = __TOL__;
  // WANT === 0 means "never touch playbackRate".  The player watches the rate, and
  // 2x playback is a known detection signal (reason 4), so the default is to leave
  // the element at 1x and only write a rate when the caller asked for more.
  const WANT = __WANT__;
  const MUTE = __MUTE__, PLAY = __PLAY__, MARK = __MARK__;
  const TARGET_SEL = '[__TARGET__="1"]';
  const JOBHOST = '__JOBHOST__';
  const JOBFLAG = '__JOBFLAG__';
  const FINATTR = '__FINATTR__';
  const num = function (x) {
    if (typeof x === 'number' && isFinite(x)) return x;
    return 0;
  };
  const out = {
    found: false, paused: false, current: 0, duration: 0, rate: 1,
    muted: false, finished: false, src: '', jobFinished: false
  };
  // Pass A - the platform's own completion flag (the ans-job-finished class on the
  // task-point wrapper).  Scoped to ONE frame on purpose: a chapter may host two
  // videos, and the finished wrapper of the other task point must not end this one.
  const jobsIn = function (win) {
    let hit = false;
    let doc = null;
    try { doc = win.document; } catch (e) { doc = null; }
    if (!doc) return false;
    try {
      // Same call the reference makes: the iframe's own wrapper carries the class.
      const fe = win.frameElement;
      if (fe && fe.closest) {
        const host = fe.closest(JOBHOST);
        if (host && String(host.className || '').indexOf(JOBFLAG) >= 0) {
          hit = true;
          // Tag it so a later poll can read the flag even if the class changed
          // underneath a re-rendered frame.
          try { host.setAttribute(FINATTR, '1'); } catch (e) {}
        }
      }
    } catch (e) {}
    let hosts = null;
    try { hosts = doc.querySelectorAll(JOBHOST); } catch (e) { hosts = null; }
    if (hosts) for (let i = 0; i < hosts.length; i++) {
      const h = hosts[i];
      if (String(h.className || '').indexOf(JOBFLAG) >= 0) {
        hit = true;
        try { h.setAttribute(FINATTR, '1'); } catch (e) {}
      } else if (h.getAttribute && h.getAttribute(FINATTR) === '1') {
        hit = true;
      }
    }
    return hit;
  };
  // With no player left at all, the flag can only come from the chapter as a whole:
  // that is the state where the platform has torn the player down after finishing.
  const jobsAnywhere = function (win, depth) {
    if (depth > __MAX_DEPTH__) return false;
    let hit = jobsIn(win);
    let doc = null;
    try { doc = win.document; } catch (e) { return hit; }
    let ifr = null;
    try { ifr = doc.querySelectorAll('iframe'); } catch (e) { ifr = null; }
    if (ifr) for (let i = 0; i < ifr.length; i++) {
      try {
        if (ifr[i].contentWindow && jobsAnywhere(ifr[i].contentWindow, depth + 1)) hit = true;
      } catch (e) {}
    }
    return hit;
  };
  // Pass B - pick the player.  A stale target (ended, or within the tolerance of its
  // own end) is dropped so the next task point can be picked up; a live target is
  // reused, never re-picked, because re-picking would move the position back to the
  // start of the new element and lose the minutes already watched.
  const pick = function (win, depth) {
    if (depth > __MAX_DEPTH__) return null;
    let doc = null;
    try { doc = win.document; } catch (e) { return null; }
    if (!doc) return null;
    let vids = null;
    try { vids = doc.querySelectorAll('video'); } catch (e) { vids = null; }
    if (vids) {
      let marked = null, first = null;
      for (let i = 0; i < vids.length; i++) {
        const v = vids[i];
        let r = null;
        try { r = v.getBoundingClientRect(); } catch (e) { r = null; }
        if (!r || r.width < MINW || r.height < MINH) continue;
        const d = num(v.duration);
        const ct = num(v.currentTime);
        const stale = v.ended || (d > 0 && ct >= d - TOL);
        if (stale) continue;
        if (v.getAttribute && v.getAttribute('__TARGET__') === '1') {
          if (!marked) marked = v;
          continue;
        }
        if (!first) first = v;
      }
      const chosen = marked || first;
      if (chosen) return { v: chosen, doc: doc, win: win, fresh: !marked };
    }
    let ifr = null;
    try { ifr = doc.querySelectorAll('iframe'); } catch (e) { ifr = null; }
    if (ifr) for (let i = 0; i < ifr.length; i++) {
      try {
        if (!ifr[i].contentWindow) continue;
        const got = pick(ifr[i].contentWindow, depth + 1);
        if (got) return got;
      } catch (e) {}
    }
    return null;
  };
  const target = pick(window, 0);
  out.jobFinished = target ? jobsIn(target.win) : jobsAnywhere(window, 0);
  if (target) {
    const v = target.v;
    out.found = true;
    if (MARK) {
      // Exactly one element may carry the attribute: pause everything else first,
      // or a second task point keeps decoding in the background.
      try {
        const all = target.doc.querySelectorAll('video');
        for (let i = 0; i < all.length; i++) {
          if (all[i] === v) continue;
          try { if (!all[i].paused) all[i].pause(); } catch (e) {}
        }
      } catch (e) {}
      try { v.setAttribute('__TARGET__', '1'); } catch (e) {}
    }
    if (MUTE) {
      // Re-applied on every prepare, not once: the platform resets muted/volume when
      // it switches audio track or quality, which happens right after a resume.
      try { v.muted = true; v.volume = 0; } catch (e) {}
    }
    if (WANT > 1) {
      try {
        if (Math.abs(num(v.playbackRate) - WANT) > 0.01) v.playbackRate = WANT;
      } catch (e) {}
    }
    if (PLAY) {
      try {
        if (v.paused) {
          const p = v.play();
          if (p && typeof p.catch === 'function') p.catch(function () {});
        }
      } catch (e) {}
    }
    out.paused = !!v.paused;
    out.current = num(v.currentTime);
    out.duration = num(v.duration);
    out.rate = num(v.playbackRate) || 1;
    out.muted = !!v.muted;
    out.finished = !!v.ended;
    try { out.src = String(v.currentSrc || v.src || '').slice(0, 120); } catch (e) {}
  }
  return out;
})()"""

_PAUSE_JS = r"""(() => {
  /*ch:video:pause*/
  // Pause the task-point player the engine marked with __TARGET__; used when the
  // user presses 暂停任务 so the study-time counter really stops.
  const pick = function (win, depth) {
    if (depth > __MAX_DEPTH__) return null;
    let doc = null;
    try { doc = win.document; } catch (e) { return null; }
    if (!doc) return null;
    let v = null;
    try { v = doc.querySelector('[__TARGET__="1"]'); } catch (e) { v = null; }
    if (v) return v;
    let frames = [];
    try { frames = doc.querySelectorAll('iframe,frame'); } catch (e) { frames = []; }
    for (let i = 0; i < frames.length; i++) {
      try {
        if (!frames[i].contentWindow) continue;
        const got = pick(frames[i].contentWindow, depth + 1);
        if (got) return got;
      } catch (e) {}
    }
    return null;
  };
  const v = pick(window, 0);
  if (v) {
    try { if (!v.paused) v.pause(); } catch (e) {}
  }
  return true;
})()"""

_NUDGE_JS = r"""(() => {
  /*ch:video:nudge*/
  // A frozen currentTime means a stuck buffer, a lost seek, or a layer that paused the
  // player and never resumed it.  Re-seek to the last trustworthy position (never to
  // the start: that discards everything already counted) and re-issue play().  The
  // rate is NOT touched here - a nudge must not look like a speed change.
  const POS = __POSITION__;
  const num = function (x) { return (typeof x === 'number' && isFinite(x)) ? x : 0; };
  const pick = function (win, depth) {
    if (depth > __MAX_DEPTH__) return null;
    let doc = null;
    try { doc = win.document; } catch (e) { return null; }
    if (!doc) return null;
    let v = null;
    try { v = doc.querySelector('[__TARGET__="1"]'); } catch (e) { v = null; }
    if (v) return v;
    let vids = null;
    try { vids = doc.querySelectorAll('video'); } catch (e) { vids = null; }
    if (vids) for (let i = 0; i < vids.length; i++) {
      let r = null;
      try { r = vids[i].getBoundingClientRect(); } catch (e) { r = null; }
      if (!r || r.width < __MINW__ || r.height < __MINH__) continue;
      if (vids[i].ended) continue;
      return vids[i];
    }
    let ifr = null;
    try { ifr = doc.querySelectorAll('iframe'); } catch (e) { ifr = null; }
    if (ifr) for (let i = 0; i < ifr.length; i++) {
      try {
        if (!ifr[i].contentWindow) continue;
        const got = pick(ifr[i].contentWindow, depth + 1);
        if (got) return got;
      } catch (e) {}
    }
    return null;
  };
  const v = pick(window, 0);
  if (!v) return false;
  const d = num(v.duration);
  try {
    if (POS >= 0 && d > 0 && POS < d - 0.5) v.currentTime = POS;
  } catch (e) {}
  try { v.muted = true; v.volume = 0; } catch (e) {}
  try {
    if (v.paused) {
      const p = v.play();
      if (p && typeof p.catch === 'function') p.catch(function () {});
    }
  } catch (e) {}
  return true;
})()"""


def _finish(script: str, marker: str, **values: Any) -> str:
    """Substitute tokens.  Names are raw, values are JSON literals."""
    replacements = {
        "__MARKER__": marker,
        "__MAX_DEPTH__": str(MAX_FRAME_DEPTH),
        "__MINW__": str(MIN_VIDEO_W),
        "__MINH__": str(MIN_VIDEO_H),
        "__TOL__": repr(float(VIDEO_DONE_TOLERANCE_SEC)),
        "__TARGET__": TARGET_ATTR,
        "__FINATTR__": FINISHED_MARK_ATTR,
        "__JOBHOST__": JOB_HOST_SELECTOR.replace("'", ""),
        "__JOBFLAG__": JOB_FINISHED_CLASS,
    }
    for key, value in values.items():
        replacements["__" + key.upper() + "__"] = json.dumps(value)
    text = script
    for key, value in replacements.items():
        text = text.replace(key, value)
    return text


def _desired_rate(speed: float) -> float:
    """The rate to write, or 0.0 for "leave playbackRate alone".

    The reference clamps to [1, 2] and treats anything at or below 1x as "no rate":
    a slower rate is not a thing this engine does, and 1x is the default precisely
    because a raised rate is detected.
    """
    try:
        value = float(speed)
    except (TypeError, ValueError):
        return 0.0
    if value <= 1.0:
        return 0.0
    return min(2.0, value)


def _probe(
    page: Page,
    *,
    speed: float = 1.0,
    muted: bool = True,
    prepare: bool = False,
) -> _Probe:
    want = _desired_rate(speed) if prepare else 0.0
    expression = _finish(
        _SCAN_JS,
        MARK_PREPARE if prepare else MARK_READ,
        want=want,
        mute=1 if (prepare and muted) else 0,
        play=1 if prepare else 0,
        mark=1 if prepare else 0,
    )
    try:
        raw = page.evaluate(expression)
    except Exception:
        return _Probe()
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return _Probe()
    if not isinstance(raw, dict):
        return _Probe()

    def number(name: str) -> float:
        try:
            return float(raw.get(name) or 0.0)
        except (TypeError, ValueError):
            return 0.0

    session = VideoSession(
        found=bool(raw.get("found")),
        paused=bool(raw.get("paused")),
        current=number("current"),
        duration=number("duration"),
        rate=number("rate") or 1.0,
        muted=bool(raw.get("muted")),
        finished=bool(raw.get("finished")),
    )
    return _Probe(
        session=session,
        job_finished=bool(raw.get("jobFinished")),
        src=str(raw.get("src") or ""),
    )


def read_video(page: Page) -> VideoSession:
    """Snapshot the currently targeted player, without changing anything.

    The player may live in a same-origin iframe, so the page and its frames (to
    MAX_FRAME_DEPTH) are searched.  found is False when there is no usable <video> at
    all - a document task point looks exactly like that.
    """
    return _probe(page).session


def prepare(page: Page, *, speed: float = 1.0, muted: bool = True) -> VideoSession:
    """Make the page ready for playback: mark the target, mute it, start it.

    The target attribute is written here (exactly one element gets it, every other
    video is paused), muted is re-applied because the platform resets it on an audio
    track / quality switch, and play() is issued with its rejection swallowed (an
    autoplay refusal is recovered by the keepalive and by the next prepare, not
    raised).

    playbackRate is written ONLY when the requested speed is above 1x; at the default
    1x the element keeps whatever rate the platform chose.
    """
    return _probe(page, speed=speed, muted=muted, prepare=True).session


def play_to_end(
    page: Page,
    control: TaskControl,
    *,
    speed: float = 1.0,
    muted: bool = True,
    on_tick: Callable[[dict], None] | None = None,
    stall_seconds: float = 180.0,
    max_nudges: int = 40,
    max_seconds: float = MAX_VIDEO_SECONDS,
) -> str:
    """Play the targeted video until the platform says the task point is over.

    Returns "completed", "left" (the page moved to another chapter) or "unsupported"
    (there is no video here - it is a document task point).

    Raises VideoError(ERROR_VIDEO_STALLED) when the position has not advanced through
    max_nudges consecutive nudge attempts, and VideoError(ERROR_VIDEO_INCOMPLETE) when
    the target vanished before the platform flagged it, or after max_seconds.  Failing
    closed matters more than finishing: a false "completed" skips the remaining task
    points of the chapter and reports success.
    """
    started_url = _strip_fragment(_page_url(page))
    keepalive = Keepalive(page)
    keepalive.start(control)
    elapsed = 0.0
    nudges = 0
    stalled = 0.0
    since_tick = 0.0
    end_confirms = 0
    try:
        first = prepare(page, speed=speed, muted=muted)
        if not first.found:
            return OUTCOME_UNSUPPORTED
        last_position = first.current
        while True:
            control.throw_if_stopped()
            if control.paused:
                # 用户点「暂停任务」时真正停住播放器，恢复后再交给 prepare 重新拉起。
                try:
                    page.evaluate(_finish(_PAUSE_JS, MARK_PREPARE))
                except Exception:  # noqa: BLE001 - a pause that cannot be sent still waits below
                    pass
                control.wait_while_paused()
                first = prepare(page, speed=speed, muted=muted)
                keepalive.tick()
                continue
            current_url = _strip_fragment(_page_url(page))
            if started_url and current_url and current_url != started_url:
                return OUTCOME_LEFT
            keepalive.tick()
            probe = _probe(page)
            session = probe.session
            if not session.found:
                # The task point may have closed by itself and moved the page on.  The
                # reference returns "completed" when the platform re-picks a different
                # source; here the platform's own flag is the equivalent evidence.
                if probe.job_finished:
                    return OUTCOME_COMPLETED
                if last_position > 0.0:
                    raise VideoError(
                        ERROR_VIDEO_INCOMPLETE,
                        "the player disappeared before the platform marked the point finished",
                    )
                return OUTCOME_UNSUPPORTED
            if probe.job_finished:
                # The platform has already counted this task point - a resumed run, or
                # a point finished in an earlier session.  Replaying the whole video
                # would waste it, and the flag is scoped to the frame hosting THIS
                # player, so it cannot belong to the chapter's other task point.
                return OUTCOME_COMPLETED
            if session.paused:
                # Resume immediately instead of waiting for the stall path: the platform
                # pauses on its own schedule, and every second stopped is a second the
                # study-time counter does not move.
                session = prepare(page, speed=speed, muted=muted)
                probe = _Probe(
                    session=session,
                    job_finished=probe.job_finished,
                    src=probe.src,
                )
            if session.finished:
                return OUTCOME_COMPLETED
            position = session.current
            duration = session.duration
            if duration > 0 and position >= duration - VIDEO_DONE_TOLERANCE_SEC:
                # Near the end is a candidate, not a conclusion (reason 3): require the
                # platform's own flag, or several confirmations in a row.
                if probe.job_finished:
                    return OUTCOME_COMPLETED
                end_confirms += 1
                if end_confirms >= END_CONFIRM_POLLS:
                    return OUTCOME_COMPLETED
            else:
                end_confirms = 0
            if position > last_position + POSITION_EPSILON:
                last_position = position
                stalled = 0.0
            else:
                stalled += POLL_SECONDS
                if stalled >= stall_seconds:
                    nudges += 1
                    if nudges > max_nudges:
                        raise VideoError(
                            ERROR_VIDEO_STALLED,
                            "no progress through " + str(max_nudges) + " nudge attempts",
                        )
                    _nudge(page, last_position)
                    stalled = 0.0
                    keepalive.tick()
            if on_tick is not None:
                since_tick += POLL_SECONDS
                if since_tick >= 1.0:
                    since_tick = 0.0
                    on_tick(
                        {
                            "position": position,
                            "duration": duration,
                            "paused": session.paused,
                            "rate": session.rate,
                        }
                    )
            elapsed += POLL_SECONDS
            if elapsed > max_seconds:
                raise VideoError(
                    ERROR_VIDEO_INCOMPLETE,
                    "the video did not finish within " + str(int(max_seconds)) + " seconds",
                )
            control.sleep(POLL_SECONDS)
    finally:
        keepalive.stop()


def _nudge(page: Page, position: float) -> bool:
    """Re-seek to the last good position and re-issue play().  Never touches rate."""
    try:
        return bool(
            page.evaluate(
                _finish(_NUDGE_JS, MARK_NUDGE, position=round(float(position), 2))
            )
        )
    except Exception:
        return False


def _page_url(page: Page) -> str:
    try:
        return str(page.url() or "")
    except Exception:
        return ""


def _strip_fragment(url: str) -> str:
    return url.split("#", 1)[0]
