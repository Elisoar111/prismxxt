"""Getting a document task point credited, on a page that never really scrolls.

WHY two scroll forms instead of one: a Chaoxing document task point is not a page
you scroll.  It is an iframe that hosts a viewer, and the viewer takes credit from
*whatever it can observe* - so this module reproduces the two forms that were
measured to work, and runs both when it can:

  Form 1 - inner-container progressive scrollTop.  The scrollable node is not the
  document: it is some inner div whose scrollHeight exceeds its clientHeight, usually
  holding images.  The loop walks scrollTop from 0 to the bottom over
  max(12, min(60, ceil(delta / 700))) steps at 800 ms each and reports progress every
  quarter of the way.  It must not jump straight to the bottom: the counter follows
  the *movement* of the container, and an image that is never in the viewport is
  never loaded, so a single jump leaves the middle of the document uncounted.

  Form 2 - a real mouse drag inside the frame (x at the frame centre, y from 82% of
  its height down to 18%, 16 steps of 20 ms, three rounds).  Some viewers are a
  canvas with a custom pan handler and no scrollable node at all.  The drag has to be
  a genuine input event: a synthetic dispatchEvent carries isTrusted=false, which
  panning libraries ignore, so this goes through the page's mouse/drag helpers
  (Input.dispatchMouseEvent) instead of evaluate.

WHY the lazy-image fix comes first: images with loading="lazy" have no size before
they load, so a document of images reports scrollHeight == clientHeight and looks
like an unscrollable page.  Forcing loading="eager" on every such image lets the
container expand, and only then does the >120 px clientHeight / >30 px scrollHeight
heuristic find anything at all.

WHY the media test exists: if no container is scrollable but one image or canvas
covers more than a quarter of the viewport, the task point is an image document - a
scanned page or a single large picture.  There is nothing to scroll, so the drag form
is the only thing that can move it, and reporting "unsupported" there would be wrong.

Everything here is fail-closed: any scrolling at all counts as "scrolled", and a page
that shows neither a scrollable container nor a large media element is "unsupported",
which the caller turns into a task point it must handle some other way.
"""
from __future__ import annotations

import json
import math
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable

from .blocker import MAX_FRAME_DEPTH
from .cdp import Page
from .control import TaskControl

OUTCOME_SCROLLED = "scrolled"
OUTCOME_UNSUPPORTED = "unsupported"
OUTCOME_LEFT = "left"

#: Candidates per frame.  More than this was never a real document; it was a page
#: whose whole layout is made of nested overflowing boxes.
MAX_CONTAINERS = 8

#: clientHeight must beat this to be a viewer and not a collapsed box.
MIN_CONTAINER_HEIGHT = 120

#: scrollHeight must beat clientHeight by this much before a box counts as scrollable
#: (borders and rounding produce a few pixels of difference on their own).
SCROLL_MARGIN = 30

#: A single media element covering this share of the viewport makes the task point an
#: image document, which the drag form has to move.
MEDIA_AREA_FRACTION = 0.25

#: Pixels of hidden content per scroll step.  The step count is derived from this so a
#: 40-page document does not take a thousand steps and a one-page one still takes a
#: dozen (the platform wants to see repeated movement).
PIXELS_PER_STEP = 700
MIN_SCROLL_STEPS = 12
MAX_SCROLL_STEPS = 60

#: One step of the progressive scroll, and the settle after the whole run.
SCROLL_STEP_SECONDS = 0.8
INITIAL_SETTLE_SECONDS = 1.5
FINAL_SETTLE_SECONDS = 3.0

#: Extra delta charged to a document that scrolls the window itself; without it a
#: short page would take the minimum step count and barely move.
WINDOW_SCROLL_DELTA = 1200

#: Drag geometry (measured working values, see the module docstring).
DRAG_ROUNDS = 3
DRAG_STEPS = 16
DRAG_STEP_HOLD = 0.02
DRAG_ROUND_PAUSE = 0.35
MAX_DRAG_TARGETS = 3
MIN_DRAG_W = 80
MIN_DRAG_H = 80

#: Playwright reported no box for the main frame; the reference falls back to this.
DEFAULT_VIEWPORT_W = 1200
DEFAULT_VIEWPORT_H = 800

MARK_PROBE = "/*ch:doc:probe*/"
MARK_SCROLL = "/*ch:doc:scroll*/"


@dataclass
class _Container:
    """One scrollable element, addressed by its index in querySelectorAll('*')."""

    idx: int
    scroll_height: float
    client_height: float

    @property
    def delta(self) -> float:
        return max(0.0, self.scroll_height - self.client_height)


@dataclass
class _Doc:
    """One frame that carries (part of) the document."""

    path: str
    x: float = 0.0
    y: float = 0.0
    width: float = DEFAULT_VIEWPORT_W
    height: float = DEFAULT_VIEWPORT_H
    entries: list[_Container] = field(default_factory=list)
    window_scroll: bool = False
    has_media: bool = False


_PROBE_JS = r"""(() => {
  /*ch:doc:probe*/
  const MAXE = __MAX_CONTAINERS__, MINCH = __MIN_CONTAINER_HEIGHT__
  const MARGIN = __SCROLL_MARGIN__, FRAC = __MEDIA_FRACTION__, MAXD = __MAX_DEPTH__;
  const docs = [];
  const walk = function (win, depth, path, ox, oy) {
    if (depth > MAXD) return;
    let doc = null;
    try { doc = win.document; } catch (e) { return; }
    if (!doc) return;
    // Lazy images have no size before they load, so a document of images reports
    // scrollHeight == clientHeight and looks unscrollable.  Ask for them eagerly
    // first; only then can the container heuristic below see the hidden height.
    try {
      const lazy = doc.querySelectorAll('img[loading="lazy"]');
      for (let i = 0; i < lazy.length; i++) {
        try { lazy[i].loading = 'eager'; } catch (e) {}
      }
    } catch (e) {}
    let vw = 0, vh = 0;
    try { vw = win.innerWidth || 0; vh = win.innerHeight || 0; } catch (e) {}
    let winScroll = false;
    try { winScroll = doc.documentElement.scrollHeight > vh + MARGIN; } catch (e) {}
    let mediaArea = 0;
    try {
      const media = doc.querySelectorAll('img,canvas,svg,video');
      for (let i = 0; i < media.length; i++) {
        let r = null;
        try { r = media[i].getBoundingClientRect(); } catch (e) { r = null; }
        if (!r) continue;
        const a = Math.max(0, r.width) * Math.max(0, r.height);
        if (a > mediaArea) mediaArea = a;
      }
    } catch (e) {}
    const entries = [];
    try {
      // The index is an index into querySelectorAll('*') on this document: the
      // scroll step re-resolves the container by that index, exactly like the
      // reference engine did with its element handles.
      const all = doc.querySelectorAll('*');
      for (let i = 0; i < all.length && entries.length < MAXE; i++) {
        const el = all[i];
        let sh = 0, ch = 0;
        try { sh = el.scrollHeight || 0; ch = el.clientHeight || 0; } catch (e) { continue; }
        if (ch > MINCH && sh > ch + MARGIN) {
          entries.push({ idx: i, sh: sh, ch: ch });
        }
      }
    } catch (e) {}
    let x = ox, y = oy, w = vw, h = vh;
    if (depth > 0) {
      // The drag needs top-level viewport coordinates; frame boxes are composed as
      // the walk descends (Playwright reports the frame element's box directly).
      try {
        const fe = win.frameElement;
        if (fe) {
          const r = fe.getBoundingClientRect();
          x = ox + r.left; y = oy + r.top;
          w = r.width; h = r.height;
        }
      } catch (e) {}
    }
    docs.push({
      path: path,
      x: x, y: y, width: w, height: h,
      entries: entries,
      winScroll: winScroll,
      hasMedia: (mediaArea > (vw * vh) * FRAC) || (depth > 0 && mediaArea > 0 && entries.length === 0)
    });
    let ifr = null;
    try { ifr = doc.querySelectorAll('iframe'); } catch (e) { ifr = null; }
    if (ifr) for (let i = 0; i < ifr.length; i++) {
      try {
        if (!ifr[i].contentWindow) continue;
        let r = null;
        try { r = ifr[i].getBoundingClientRect(); } catch (e) { r = null; }
        if (!r) continue;
        walk(ifr[i].contentWindow, depth + 1, path + '>' + i, x + r.left, y + r.top);
      } catch (e) {}
    }
  };
  walk(window, 0, 'top', 0, 0);
  return { docs: docs };
})()"""

_SCROLL_JS = r"""(() => {
  /*ch:doc:scroll*/
  const PATH = __PATH__, T = __T__, WINSCROLL = __WINSCROLL__, ENTRIES = __ENTRIES__;
  let w = window;
  const parts = String(PATH).split('>');
  for (let i = 1; i < parts.length; i++) {
    const idx = parseInt(parts[i], 10);
    let doc = null;
    try { doc = w.document; } catch (e) { return false; }
    let fr = null;
    try { fr = doc.querySelectorAll('iframe'); } catch (e) { fr = null; }
    if (!fr || !fr[idx] || !fr[idx].contentWindow) return false;
    w = fr[idx].contentWindow;
  }
  let doc = null;
  try { doc = w.document; } catch (e) { return false; }
  if (!doc) return false;
  if (WINSCROLL) {
    let vh = 0;
    try { vh = w.innerHeight || 0; } catch (e) {}
    const max = Math.max(0, (doc.documentElement.scrollHeight || 0) - vh);
    try { w.scrollTo(0, max * T); } catch (e) {}
  }
  let all = null;
  try { all = doc.querySelectorAll('*'); } catch (e) { all = null; }
  if (all) for (let i = 0; i < ENTRIES.length; i++) {
    const el = all[ENTRIES[i]];
    if (!el) continue;
    const max = Math.max(0, (el.scrollHeight || 0) - (el.clientHeight || 0));
    try { el.scrollTop = max * T; } catch (e) {}
  }
  return true;
})()"""


def _finish(script: str, **values: Any) -> str:
    replacements = {
        "__MAX_DEPTH__": str(MAX_FRAME_DEPTH),
        "__MAX_CONTAINERS__": str(MAX_CONTAINERS),
        "__MIN_CONTAINER_HEIGHT__": str(MIN_CONTAINER_HEIGHT),
        "__SCROLL_MARGIN__": str(SCROLL_MARGIN),
        "__MEDIA_FRACTION__": repr(float(MEDIA_AREA_FRACTION)),
    }
    for key, value in values.items():
        replacements["__" + key.upper() + "__"] = json.dumps(value)
    text = script
    for key, value in replacements.items():
        text = text.replace(key, value)
    return text


def handle_document(
    page: Page,
    control: TaskControl,
    *,
    on_progress: Callable[[int], None] | None = None,
) -> str:
    """Scroll a document task point in full.  Returns scrolled / unsupported / left.

    on_progress receives an integer percent four times during the scroll, which is
    what the app shows instead of a fake per-page count.
    """
    started = _chapter_key(_page_url(page))
    # Lazy images need a moment to expand before the container heuristic is honest.
    control.sleep(INITIAL_SETTLE_SECONDS)
    control.throw_if_stopped()
    if _left(page, started):
        return OUTCOME_LEFT

    docs = _probe(page)
    scrollable = [d for d in docs if d.entries or d.window_scroll]
    media = [d for d in docs if d.has_media]
    if not scrollable and not media:
        return OUTCOME_UNSUPPORTED

    max_delta = 0.0
    for doc in scrollable:
        delta = max((entry.delta for entry in doc.entries), default=0.0)
        if doc.window_scroll:
            delta = max(delta, float(WINDOW_SCROLL_DELTA))
        max_delta = max(max_delta, delta)

    steps = 0
    if max_delta > 0:
        steps = max(
            MIN_SCROLL_STEPS,
            min(MAX_SCROLL_STEPS, int(math.ceil(max_delta / PIXELS_PER_STEP))),
        )
    if steps:
        report_every = max(1, int(math.ceil(steps / 4.0)))
        for index in range(1, steps + 1):
            control.throw_if_stopped()
            if _left(page, started):
                return OUTCOME_LEFT
            fraction = index / steps
            for doc in scrollable:
                _scroll(page, doc, fraction)
            if on_progress is not None and index % report_every == 0:
                on_progress(int(round(fraction * 100)))
            control.sleep(SCROLL_STEP_SECONDS)

    # The drag form runs as well, not instead: a viewer with a scrollable box still
    # needs the pointer to move for its "reading" counter, and with no scrollable box
    # it is the only form that works.
    targets = media or scrollable
    for doc in targets[:MAX_DRAG_TARGETS]:
        control.throw_if_stopped()
        if _left(page, started):
            return OUTCOME_LEFT
        _drag(page, control, doc)

    control.sleep(FINAL_SETTLE_SECONDS)
    control.throw_if_stopped()
    if _left(page, started):
        return OUTCOME_LEFT
    return OUTCOME_SCROLLED


def _probe(page: Page) -> list[_Doc]:
    try:
        raw = page.evaluate(_finish(_PROBE_JS))
    except Exception:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    if not isinstance(raw, dict):
        return []
    rows = raw.get("docs")
    if not isinstance(rows, list):
        return []
    docs: list[_Doc] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        entries: list[_Container] = []
        raw_entries = row.get("entries")
        if isinstance(raw_entries, list):
            for item in raw_entries:
                if not isinstance(item, dict):
                    continue
                try:
                    entries.append(
                        _Container(
                            idx=int(item.get("idx") or 0),
                            scroll_height=float(item.get("sh") or 0.0),
                            client_height=float(item.get("ch") or 0.0),
                        )
                    )
                except (TypeError, ValueError):
                    continue
        docs.append(
            _Doc(
                path=str(row.get("path") or "top"),
                x=_number(row.get("x"), 0.0),
                y=_number(row.get("y"), 0.0),
                width=_number(row.get("width"), DEFAULT_VIEWPORT_W),
                height=_number(row.get("height"), DEFAULT_VIEWPORT_H),
                entries=entries,
                window_scroll=bool(row.get("winScroll")),
                has_media=bool(row.get("hasMedia")),
            )
        )
    return docs


def _scroll(page: Page, doc: _Doc, fraction: float) -> bool:
    expression = _finish(
        _SCROLL_JS,
        path=doc.path,
        t=round(float(fraction), 4),
        winscroll=bool(doc.window_scroll),
        entries=[entry.idx for entry in doc.entries],
    )
    try:
        return bool(page.evaluate(expression))
    except Exception:
        return False


def _drag(page: Page, control: TaskControl, doc: _Doc) -> bool:
    """One measured drag pass: centre-x, 82% down to 18%, three rounds."""
    width = doc.width if doc.width > 0 else DEFAULT_VIEWPORT_W
    height = doc.height if doc.height > 0 else DEFAULT_VIEWPORT_H
    if width < MIN_DRAG_W or height < MIN_DRAG_H:
        # A box this small is a badge or a collapsed viewer; dragging it would press
        # on whatever is underneath.
        return False
    centre_x = doc.x + width / 2.0
    start_y = doc.y + height * 0.82
    end_y = doc.y + height * 0.18
    for _ in range(DRAG_ROUNDS):
        control.throw_if_stopped()
        page.drag(centre_x, start_y, end_y, steps=DRAG_STEPS, hold=DRAG_STEP_HOLD)
        control.sleep(DRAG_ROUND_PAUSE)
    return True


def _number(value: Any, fallback: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def _page_url(page: Page) -> str:
    try:
        return str(page.url() or "")
    except Exception:
        return ""


def _chapter_key(url: str) -> str:
    """The identity of the open chapter, ignoring fragments and unrelated params.

    A chapter keeps one chapterId for its whole life, while the platform rewrites
    other parts of the URL (task point anchors, object ids); comparing the whole URL
    would report "left" in the middle of a document.
    """
    clean = url.split("#", 1)[0]
    if not clean:
        return ""
    try:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(clean).query)
    except ValueError:
        return clean
    for name in ("chapterId", "chapterid", "knowledgeid"):
        found = query.get(name)
        if found and found[0]:
            return "chapter:" + str(found[0])
    return clean


def _left(page: Page, started: str) -> bool:
    if not started:
        return False
    current = _chapter_key(_page_url(page))
    return bool(current) and current != started
