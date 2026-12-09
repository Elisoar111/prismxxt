"""Element-clipped PNG capture for one quiz card (port of the reference capture.ts).

WHY this module exists
======================
The quiz engine can hand an image question to the vision model, but only if it
can show the model ONE question and nothing else around it. The reference
captured a single DOM element by scrolling it into view and asking the browser
for a clipped screenshot; that is the capability ported here.

What a clip has to survive
==========================
A Xuexitong quiz normally lives in a nested iframe (chapter page -> task frame
-> quiz frame), so a rect measured inside the quiz frame is NOT a rect the
browser can clip. The frame walk therefore happens inside the page, in JS
(`_JS_COMMON` / `_JS_MEASURE`), and the clip handed to
`Page.captureScreenshot` is already expressed in top-viewport coordinates:
the element rect plus every ancestor frame element's border offset.

Deliberate deviations from the reference (documented, not accidental)
=====================================================================
* The reference called page.screenshot({clip, animations: 'disabled'}) on an
  Electron WebContents. CDP `Page.captureScreenshot` has no animations option,
  so animations are not frozen; measuring right after an INSTANT scrollIntoView
  keeps the drift small.
* CDP defaults `captureBeyondViewport` to true on current builds. It is passed
  explicitly as false, so a clip can never silently capture page area the user
  cannot see.
* The reference waited 120 ms between scroll levels. Here scrollIntoView is
  forced to behaviour auto/instant and every rect is re-read afterwards, which is
  synchronous in the browser, so no sleep is needed.
* Nothing in capture.ts is left unported. The Electron Frame API was never used
  by the reference either (all its work happened in one JS context), so no
  capability is missing -- only the screenshot transport differs.

Contract for a page
===================
Any object exposing `evaluate(expression, *, timeout)` and a `connection.call(method,
params, timeout)` pair -- i.e. cdp.Page, or an XuexitongPage wrapper (its
private `_eval` is accepted as a fallback). This module never makes a network
request of its own: one evaluate and one CDP screenshot call, nothing else.

Style note: the module-level `_DATA_URL_PATTERN` is compiled once; nothing here
prints, and every failure is a CaptureError carrying one short code.
"""
from __future__ import annotations

import base64
import binascii
import json
import math
import re
from dataclasses import dataclass
from typing import Any, Mapping, Protocol

ERROR_CAPTURE_NOT_FOUND = "XUEXITONG_CAPTURE_NOT_FOUND"
ERROR_CAPTURE_OFFSCREEN = "XUEXITONG_CAPTURE_OFFSCREEN"
ERROR_CAPTURE_EMPTY = "XUEXITONG_CAPTURE_EMPTY"
ERROR_CAPTURE_INVALID = "XUEXITONG_CAPTURE_INVALID"
ERROR_CAPTURE_TOO_LARGE = "XUEXITONG_CAPTURE_TOO_LARGE"

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
DATA_URL_PREFIX = "data:image/png;base64,"
DEFAULT_MAX_BYTES = 2 * 1024 * 1024
DEFAULT_PAD = 8.0
DEFAULT_MAX_HEIGHT = 1400.0
MIN_SIDE = 8.0
MAX_FRAME_DEPTH = 8

_DATA_URL_PATTERN = re.compile(r"^data:image/png;base64,[A-Za-z0-9+/=]+$")


class CaptureError(Exception):
    """Carries a short public code; never a URL, cookie or page body."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class SupportsEvaluate(Protocol):
    """The only page capability capture needs on the JS side."""

    def evaluate(self, expression: str, *, timeout: float = ...) -> Any: ...


@dataclass(frozen=True)
class CaptureRect:
    """A rectangle in CSS pixels, in top-viewport coordinates."""

    x: float
    y: float
    width: float
    height: float

    def as_clip(self, *, scale: float = 1.0) -> dict[str, Any]:
        """CDP `Page.captureScreenshot` clip object."""

        return {
            "x": float(self.x),
            "y": float(self.y),
            "width": float(self.width),
            "height": float(self.height),
            "scale": float(scale),
        }

    def is_usable(self, *, min_side: float = MIN_SIDE) -> bool:
        return self.width >= min_side and self.height >= min_side


@dataclass(frozen=True)
class Viewport:
    """The top-level document viewport, in CSS pixels."""

    width: float
    height: float


@dataclass(frozen=True)
class CaptureOptions:
    """Port of the reference `{pad, maxHeight}` options plus a size guard."""

    pad: float = DEFAULT_PAD
    max_height: float = DEFAULT_MAX_HEIGHT
    max_bytes: int = DEFAULT_MAX_BYTES
    min_side: float = MIN_SIDE
    max_frame_depth: int = MAX_FRAME_DEPTH

    def __post_init__(self) -> None:
        if not isinstance(self.pad, (int, float)) or isinstance(self.pad, bool) or self.pad < 0:
            raise CaptureError(ERROR_CAPTURE_INVALID, "pad")
        if not isinstance(self.max_height, (int, float)) or self.max_height <= 0:
            raise CaptureError(ERROR_CAPTURE_INVALID, "max_height")
        if type(self.max_bytes) is not int or self.max_bytes <= 0:
            raise CaptureError(ERROR_CAPTURE_INVALID, "max_bytes")
        if not isinstance(self.min_side, (int, float)) or self.min_side <= 0:
            raise CaptureError(ERROR_CAPTURE_INVALID, "min_side")
        if type(self.max_frame_depth) is not int or self.max_frame_depth < 1:
            raise CaptureError(ERROR_CAPTURE_INVALID, "max_frame_depth")


@dataclass(frozen=True)
class CapturedShot:
    """One decoded PNG plus the geometry it was taken from."""

    data: bytes
    rect: CaptureRect
    selector: str
    viewport: Viewport
    frame_depth: int = 0

    def data_url(self) -> str:
        return DATA_URL_PREFIX + base64.b64encode(self.data).decode("ascii")


_JS_COMMON = r"""
var SF_CAP_MAX_DEPTH = __MAX_DEPTH__;

function sfCapFind(sel) {
  var hit = null;
  function visit(win, chain, depth) {
    if (hit || !win || depth > SF_CAP_MAX_DEPTH) return;
    var doc = null;
    try { doc = win.document; } catch (e) { return; }
    if (!doc) return;
    var el = null;
    try { el = doc.querySelector(sel); } catch (e) { el = null; }
    if (el) { hit = { el: el, chain: chain }; return; }
    var frames = [];
    try { frames = doc.querySelectorAll('iframe,frame'); } catch (e) { frames = []; }
    for (var i = 0; i < frames.length; i++) {
      var child = null;
      try { child = frames[i].contentWindow; } catch (e) { child = null; }
      if (!child) continue;
      visit(child, chain.concat([frames[i]]), depth + 1);
    }
  }
  visit(window, [], 0);
  return hit;
}

function sfCapScrollInto(el) {
  try { el.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'auto' }); return true; } catch (e) {}
  try { el.scrollIntoView(); return true; } catch (e2) { return false; }
}

function sfCapCentreFrames(chain) {
  for (var i = chain.length - 1; i >= 0; i--) {
    var fe = chain[i];
    var fr = null;
    try { fr = fe.getBoundingClientRect(); } catch (e) { fr = null; }
    if (!fr) continue;
    var win = null;
    try { win = fe.ownerDocument.defaultView; } catch (e) { win = null; }
    if (!win) continue;
    var dx = (fr.left + fr.width / 2) - (win.innerWidth / 2);
    var dy = (fr.top + fr.height / 2) - (win.innerHeight / 2);
    if (Math.abs(dx) < 1 && Math.abs(dy) < 1) continue;
    try { win.scrollBy(dx, dy); } catch (e2) {}
  }
}

function sfCapTopRect(hit) {
  var rect = null;
  try { rect = hit.el.getBoundingClientRect(); } catch (e) { return null; }
  if (!rect) return null;
  var x = rect.left, y = rect.top;
  for (var i = hit.chain.length - 1; i >= 0; i--) {
    var fe = hit.chain[i];
    var fr = null;
    try { fr = fe.getBoundingClientRect(); } catch (e) { fr = null; }
    if (!fr) return null;
    x += fr.left + (fe.clientLeft || 0);
    y += fr.top + (fe.clientTop || 0);
  }
  return { x: x, y: y, width: rect.width, height: rect.height };
}
"""

_JS_MEASURE = r"""
// @sf-capture-measure
var sel = __SELECTOR__;
var hit = sfCapFind(sel);
if (!hit) { return { ok: false, error: 'not-found' }; }
sfCapScrollInto(hit.el);
sfCapCentreFrames(hit.chain);
var r = sfCapTopRect(hit);
if (!r) { return { ok: false, error: 'not-measured' }; }
return {
  ok: true,
  x: r.x, y: r.y, width: r.width, height: r.height,
  viewport: { width: window.innerWidth, height: window.innerHeight },
  frameDepth: hit.chain.length
};
"""


def measure_expression(selector: str, *, max_frame_depth: int = MAX_FRAME_DEPTH) -> str:
    """Build the JS that locates, scrolls and measures one element.

    Heuristic note: the first match in document order wins and the search stops
    at the first document that contains a match, so a selector is expected to be
    specific to the card the caller wants. Cross-origin frames are skipped
    silently -- they are not inspectable, which matches the reference, where
    `contentWindow` access simply threw and the frame was ignored.
    """

    if not isinstance(selector, str) or not selector.strip():
        raise CaptureError(ERROR_CAPTURE_INVALID, "empty selector")
    depth = int(max_frame_depth)
    if depth < 1:
        raise CaptureError(ERROR_CAPTURE_INVALID, "max_frame_depth")
    lib = _JS_COMMON.replace("__MAX_DEPTH__", str(depth))
    body = _JS_MEASURE.replace("__SELECTOR__", json.dumps(selector, ensure_ascii=False))
    return "(function () {\n" + lib + "\n" + body + "\n})()"


def _round(value: float) -> float:
    """TS `Math.round` (half up), not Python's banker's rounding."""

    return float(math.floor(float(value) + 0.5))


def compute_clip(
    rect: CaptureRect,
    viewport: Viewport,
    *,
    options: CaptureOptions | None = None,
) -> CaptureRect:
    """Port of the reference geometry clamp, as pure arithmetic.

    Raises `ERROR_CAPTURE_OFFSCREEN` when no usable clip can be produced, which
    is the reference's "element not visible in viewport" throw.
    """

    opts = options or CaptureOptions()
    if not isinstance(viewport, Viewport):
        raise CaptureError(ERROR_CAPTURE_INVALID, "viewport")
    if viewport.width <= 0 or viewport.height <= 0:
        raise CaptureError(ERROR_CAPTURE_OFFSCREEN, "empty-viewport")
    pad = float(opts.pad)
    min_side = float(opts.min_side)

    height = min(float(rect.height) + pad * 2, float(opts.max_height))
    x = max(0.0, _round(float(rect.x) - pad))
    y = max(0.0, _round(float(rect.y) - pad))
    width = min(_round(float(rect.width) + pad * 2), float(viewport.width) - x)
    if width < min_side:
        width = min(_round(float(rect.width) + 2 * min_side), float(viewport.width))
    if height < min_side or y + height > float(viewport.height):
        height = max(min_side, min(height, float(viewport.height) - y))
    if x + width > float(viewport.width):
        width = float(viewport.width) - x

    clip = CaptureRect(x=x, y=y, width=width, height=height)
    if not clip.is_usable(min_side=min_side):
        raise CaptureError(ERROR_CAPTURE_OFFSCREEN, "not-visible")
    return clip


def assert_png_data_url(url: str) -> str:
    """Port of `assertPngDataUrl`: returns the url or raises."""

    if not isinstance(url, str) or not _DATA_URL_PATTERN.match(url):
        raise CaptureError(ERROR_CAPTURE_INVALID, "data-url")
    return url


def _check_png(data: bytes, *, max_bytes: int) -> bytes:
    if not isinstance(data, (bytes, bytearray)):
        raise CaptureError(ERROR_CAPTURE_INVALID, "not-bytes")
    blob = bytes(data)
    if not blob:
        raise CaptureError(ERROR_CAPTURE_EMPTY, "empty")
    if not blob.startswith(PNG_MAGIC):
        raise CaptureError(ERROR_CAPTURE_INVALID, "png-magic")
    if len(blob) > int(max_bytes):
        raise CaptureError(ERROR_CAPTURE_TOO_LARGE, str(len(blob)))
    return blob


def decode_png_base64(text: str, *, max_bytes: int = DEFAULT_MAX_BYTES) -> bytes:
    """Decode the raw base64 CDP returns and validate it as a PNG."""

    if not isinstance(text, str) or not text:
        raise CaptureError(ERROR_CAPTURE_EMPTY, "no-data")
    try:
        blob = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise CaptureError(ERROR_CAPTURE_INVALID, "base64") from exc
    return _check_png(blob, max_bytes=max_bytes)


def decode_png_data_url(url: str, *, max_bytes: int = DEFAULT_MAX_BYTES) -> bytes:
    """Decode a `data:image/png;base64,...` url and validate it as a PNG."""

    assert_png_data_url(url)
    return decode_png_base64(url[len(DATA_URL_PREFIX):], max_bytes=max_bytes)


def _evaluate(page: Any, expression: str, *, timeout: float) -> Any:
    evaluate = getattr(page, "evaluate", None)
    if callable(evaluate):
        return evaluate(expression, timeout=timeout)
    fallback = getattr(page, "_eval", None)
    if callable(fallback):
        return fallback(expression, timeout=timeout)
    raise CaptureError(ERROR_CAPTURE_INVALID, "no-evaluate")


def _rect_of(payload: Mapping[str, Any]) -> CaptureRect:
    try:
        return CaptureRect(
            x=float(payload["x"]),
            y=float(payload["y"]),
            width=float(payload["width"]),
            height=float(payload["height"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise CaptureError(ERROR_CAPTURE_INVALID, "rect") from exc


def _viewport_of(payload: Mapping[str, Any]) -> Viewport:
    raw = payload.get("viewport")
    if not isinstance(raw, Mapping):
        raise CaptureError(ERROR_CAPTURE_INVALID, "viewport")
    try:
        return Viewport(width=float(raw["width"]), height=float(raw["height"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise CaptureError(ERROR_CAPTURE_INVALID, "viewport") from exc


def _capture_png(page: Any, clip: CaptureRect, *, timeout: float, max_bytes: int) -> bytes:
    connection = getattr(page, "connection", None)
    call = getattr(connection, "call", None)
    if not callable(call):
        raise CaptureError(ERROR_CAPTURE_INVALID, "no-connection")
    result = call(
        "Page.captureScreenshot",
        {
            "format": "png",
            "clip": clip.as_clip(),
            "captureBeyondViewport": False,
            "fromSurface": True,
        },
        timeout=timeout,
    )
    if not isinstance(result, Mapping):
        raise CaptureError(ERROR_CAPTURE_INVALID, "screenshot")
    return decode_png_base64(result.get("data") or "", max_bytes=max_bytes)


def capture_element(
    page: Any,
    selector: str,
    *,
    options: CaptureOptions | None = None,
    timeout: float = 30.0,
) -> CapturedShot:
    """Measure one element (inside any same-origin frame) and clip a PNG of it.

    Returns decoded bytes -- never a data url -- after validating the PNG magic
    and the `max_bytes` ceiling. Raises `ERROR_CAPTURE_NOT_FOUND` when the
    selector matches nothing and `ERROR_CAPTURE_OFFSCREEN` when the reference's
    clamp cannot produce a usable rect.
    """

    opts = options or CaptureOptions()
    expression = measure_expression(selector, max_frame_depth=opts.max_frame_depth)
    payload = _evaluate(page, expression, timeout=timeout)
    if not isinstance(payload, Mapping):
        raise CaptureError(ERROR_CAPTURE_INVALID, "measure")
    if not payload.get("ok"):
        reason = str(payload.get("error") or "")
        if reason == "not-found":
            raise CaptureError(ERROR_CAPTURE_NOT_FOUND, selector)
        raise CaptureError(ERROR_CAPTURE_OFFSCREEN, reason or "not-measured")
    rect = _rect_of(payload)
    viewport = _viewport_of(payload)
    clip = compute_clip(rect, viewport, options=opts)
    data = _capture_png(page, clip, timeout=timeout, max_bytes=opts.max_bytes)
    depth = payload.get("frameDepth")
    return CapturedShot(
        data=data,
        rect=clip,
        selector=selector,
        viewport=viewport,
        frame_depth=depth if type(depth) is int else 0,
    )
