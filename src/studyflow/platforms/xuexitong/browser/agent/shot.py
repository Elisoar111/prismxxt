"""Question-card screenshots over raw CDP, without Playwright or Electron.

WHY THIS IS NOT A LINE-BY-LINE PORT
===================================
The reference implementation (ref/coursehelper src/main/engine/agent/shot.ts)
builds its shots with Playwright locators: locator.screenshot() gives a clip of
one element for free. The Python side only owns a DevTools connection
(src/studyflow/platforms/xuexitong/browser/cdp.py Page), so an element screenshot
has to be assembled by hand: resolve the element box in JavaScript, then ask
Page.captureScreenshot for a clip in page coordinates. That single change is why
this module returns bytes plus the geometry that produced them instead of a
base64 string, and why it carries the scale factor explicitly.

WHAT THE ELEMENT BOX MUST MEASURE
=================================
Two coordinate spaces are in play and mixing them is the classic bug here:

  * a clip is in top-level page coordinates (CSS px, scroll included), because
    captureBeyondViewport renders off-screen content;
  * a mouse event is in viewport coordinates (CSS px, scroll excluded).

Rect keeps the page coordinates used for the clip. Loop-time clicking resolves
live viewport coordinates in JavaScript instead of reusing a cached box, because
filling a blank moves the layout and a stale box then excludes the right option.

EVERYTHING IS SHRUNK ON PURPOSE
===============================
Measured on the real gateway: a 1280px-wide screenshot took 29s and came back
with truncated output (incomplete answers), 748px took 21s, 560px 12.5s. The
model has to return coordinates relative to what it sees, so the shot carries
scale and the caller divides by it when mapping coordinates back. A shot that is
too large is slow and gets truncated; a shot that is too small cannot be read.
MAX_EDGE plus the byte cap is the "minimal usable" window.

Superseded by nothing: this replaced the whole-viewport double capture that
quiz.py still uses for its own diagnostics.
"""
from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass
from typing import Any, Mapping, Protocol, Sequence

ERROR_SHOT_INVALID = "AGENT_SHOT_INVALID"
ERROR_SHOT_EMPTY = "AGENT_SHOT_EMPTY"

#: Longest edge handed to the model, in pixels. See the measurement above.
MAX_EDGE = 768

#: JPEG quality. 55 keeps a question card near 30-60 KB, which is enough for
#: text and option circles but not enough to waste the request budget.
JPEG_QUALITY = 55

#: Hard cap on one encoded shot. A question card is 30-200 KB; anything past
#: this is not a question card (a stray full-page capture, usually).
MAX_SHOT_BYTES = 2_000_000

MIME_JPEG = "image/jpeg"
MIME_PNG = "image/png"

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_PNG_TAIL = b"IEND\xaeB\x60\x82"
_JPEG_MAGIC = b"\xff\xd8\xff"

#: Id of the redaction layer drawn into the page while a shot is taken.
REDACT_LAYER_ID = "__sf_redact_layer"

_CAPTURE_TIMEOUT = 30.0
_SHOT_ATTEMPTS = 3
_SHOT_RETRY_DELAY = 0.4


class ShotError(Exception):
    """Screenshot failure carrying a short public code."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


# --------------------------------------------------------------------------- #
# CDP surface
# --------------------------------------------------------------------------- #
class ShotConnection(Protocol):
    """The one DevTools call this module needs."""

    def call(self, method: str, params: dict[str, Any] | None = None,
             timeout: float | None = None) -> dict[str, Any]:
        ...


class ShotPage(Protocol):
    """Anything that can evaluate script and reach a DevTools connection."""

    connection: ShotConnection

    def evaluate(self, expression: str, *, await_promise: bool = True,
                 timeout: float = 30.0) -> Any:
        ...


# --------------------------------------------------------------------------- #
# geometry
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Rect:
    """A box in top-level page coordinates (CSS px, scroll included)."""

    x: float
    y: float
    width: float
    height: float

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.width / 2.0, self.y + self.height / 2.0)

    def contains(self, point: tuple[float, float], *, slack: float = 0.0) -> bool:
        px, py = point
        return (self.x - slack <= px <= self.x + self.width + slack
                and self.y - slack <= py <= self.y + self.height + slack)

    @classmethod
    def from_js(cls, raw: Any) -> "Rect | None":
        """Build a Rect from the JSON of the resolver script; None when absent."""
        if not isinstance(raw, Mapping):
            return None
        try:
            x = float(raw.get("x") or 0.0)
            y = float(raw.get("y") or 0.0)
            width = float(raw.get("width") or 0.0)
            height = float(raw.get("height") or 0.0)
        except (TypeError, ValueError):
            return None
        if width <= 0.0 or height <= 0.0:
            return None
        return cls(x=x, y=y, width=width, height=height)


@dataclass(frozen=True)
class QuizShot:
    """One encoded question card plus the geometry needed to map coordinates.

    width/height are the pixels the model actually sees. css_width/css_height are
    the element box it was cut from, and scale is the divisor that converts a
    model coordinate back into a CSS pixel inside that box.
    """

    data: bytes
    width: int
    height: int
    cropped: bool
    selector: str = ""
    redacted: tuple[Rect, ...] = ()
    mime: str = MIME_JPEG
    scale: float = 1.0
    css_width: float = 0.0
    css_height: float = 0.0

    @property
    def base64(self) -> str:
        """The bytes as base64 with no data: prefix (wire form)."""
        return base64.b64encode(self.data).decode("ascii")

    @property
    def data_url(self) -> str:
        return "data:" + self.mime + ";base64," + self.base64

    def to_css(self, point: tuple[float, float]) -> tuple[float, float]:
        """Convert a model coordinate (image px) into the element box (CSS px)."""
        factor = self.scale if self.scale > 0 else 1.0
        return (point[0] / factor, point[1] / factor)

    def fits(self, point: tuple[float, float]) -> bool:
        """True when a model coordinate lands inside the image."""
        return 0.0 <= point[0] <= self.width and 0.0 <= point[1] <= self.height


def to_element_point(point: tuple[float, float],
                     box: Rect | None) -> tuple[float, float]:
    """Clamp a model coordinate to the element box it was measured against.

    No translation happens here. A cropped shot already speaks the box's own
    coordinate system, and the whole-viewport fallback already speaks page
    coordinates; shifting anything at this point would apply the offset twice.
    """
    x = float(point[0])
    y = float(point[1])
    if box is None:
        return (max(0.0, x), max(0.0, y))
    return (min(box.width, max(0.0, x)), min(box.height, max(0.0, y)))


def validate_image(data: bytes, *, expect: str | None = None) -> str:
    """Return the detected MIME type, or raise ShotError.

    A screenshot that is not a decodable image is worse than no screenshot: it
    burns a full vision request and the model answers about nothing. The PNG path
    also checks the trailing IEND chunk, so an empty buffer with a valid header
    (a clipped capture that produced no rows) is rejected rather than sent.
    """
    if not data:
        raise ShotError(ERROR_SHOT_EMPTY)
    if len(data) > MAX_SHOT_BYTES:
        raise ShotError(ERROR_SHOT_INVALID, "too_large:" + str(len(data)))
    if data.startswith(_PNG_MAGIC):
        if b"IHDR" not in data[:40] or not data.rstrip(b"\x00").endswith(_PNG_TAIL):
            raise ShotError(ERROR_SHOT_INVALID, "png_truncated")
        kind = MIME_PNG
    elif data.startswith(_JPEG_MAGIC):
        if not data.rstrip(b"\x00").endswith(b"\xff\xd9"):
            raise ShotError(ERROR_SHOT_INVALID, "jpeg_truncated")
        kind = MIME_JPEG
    else:
        raise ShotError(ERROR_SHOT_INVALID, "magic")
    if expect is not None and kind != expect:
        raise ShotError(ERROR_SHOT_INVALID, "expect:" + str(expect))
    return kind


# --------------------------------------------------------------------------- #
# shared in-page support code
# --------------------------------------------------------------------------- #
#: Helpers injected into every script in this package. Superstar renders the
#: question card inside a same-origin iframe on some pages, and a plain
#: document.querySelector then finds nothing while the card is plainly visible.
#: Frames are therefore walked recursively and each ancestor iframe offset is
#: added, so both the clip and the click stay in the top document space.
FRAME_HELPERS = (
    "function __sfDocs(){var out=[document],i=0;while(i<out.length){"
    "try{var fr=out[i].querySelectorAll('iframe,frame');"
    "for(var k=0;k<fr.length;k++){try{var d=fr[k].contentDocument;if(d)out.push(d);}catch(e){}}}"
    "catch(e){}i++;}return out;}"
    "function __sfOffset(doc){var dx=0,dy=0,w=doc.defaultView,n=0;"
    "while(w&&w!==window&&n<8){var fe=null;"
    "try{fe=w.frameElement;}catch(e){fe=null;}"
    "if(!fe)break;var r=fe.getBoundingClientRect();dx+=r.left;dy+=r.top;w=w.parent;n++;}"
    "return {x:dx,y:dy};}"
    "function __sfQueryAll(sel){var docs=__sfDocs(),out=[],i,j;"
    "for(i=0;i<docs.length;i++){var list;"
    "try{list=docs[i].querySelectorAll(sel);}catch(e){list=null;}"
    "if(!list)continue;for(j=0;j<list.length;j++)out.push({el:list[j],doc:docs[i]});}"
    "return out;}"
    "function __sfBox(el,doc){var r=el.getBoundingClientRect();var o=__sfOffset(doc);"
    "var sx=window.scrollX||0,sy=window.scrollY||0;"
    "return {x:r.left+o.x+sx,y:r.top+o.y+sy,vx:r.left+o.x,vy:r.top+o.y,"
    "width:r.width,height:r.height};}"
    "function __sfVisible(el){if(!el)return false;var r=el.getBoundingClientRect();"
    "if(r.width<=0||r.height<=0)return false;var st=null;"
    "try{st=el.ownerDocument.defaultView.getComputedStyle(el);}catch(e){return true;}"
    "if(!st)return true;return !(st.visibility==='hidden'||st.display==='none');}"
)


def _wrap(body: str) -> str:
    """Wrap a script body in an IIFE with the shared helpers available."""
    return "(function(){" + FRAME_HELPERS + body + "})()"


def element_rect(page: ShotPage, selector: str, index: int = 0) -> Rect | None:
    """Resolve the index-th visible match of selector to a page-coordinate Rect.

    index replaces the reference's selector >> nth=N locator form, which plain
    querySelectorAll cannot express.
    """
    try:
        raw = page.evaluate(_rect_script(selector, index), timeout=15.0)
    except Exception:
        return None
    return Rect.from_js(raw)


def _rect_script(selector: str, index: int = 0) -> str:
    """Resolve the index-th match of selector to a page-coordinate Rect."""
    return _wrap(
        "var found=__sfQueryAll(" + json.dumps(selector) + "),seen=0;"
        "for(var i=0;i<found.length;i++){var el=found[i].el;"
        "if(!__sfVisible(el))continue;"
        "if(seen<" + str(int(index)) + "){seen++;continue;}"
        "var b=__sfBox(el,found[i].doc);return b;}"
        "return null;"
    )


_VIEWPORT_SCRIPT = _wrap(
    "return {x:window.scrollX||0,y:window.scrollY||0,"
    "width:window.innerWidth||1280,height:window.innerHeight||900};"
)


# --------------------------------------------------------------------------- #
# capture
# --------------------------------------------------------------------------- #
def _viewport(page: ShotPage) -> Rect | None:
    raw = page.evaluate(_VIEWPORT_SCRIPT, timeout=15.0)
    return Rect.from_js(raw)


def _clip_of(rect: Rect, max_edge: int) -> tuple[dict[str, float], float]:
    """Build the CDP clip and the scale factor it implies."""
    limit = max(1, int(max_edge))
    scale = min(1.0, float(limit) / max(1.0, rect.width, rect.height))
    clip = {
        "x": round(rect.x, 2),
        "y": round(rect.y, 2),
        "width": round(rect.width, 2),
        "height": round(rect.height, 2),
        "scale": round(scale, 4),
    }
    return (clip, scale)


def _capture(page: ShotPage, rect: Rect, *, fmt: str, quality: int,
             max_edge: int) -> bytes:
    """One Page.captureScreenshot call for the given box."""
    clip, _scale = _clip_of(rect, max_edge)
    image_format = "png" if str(fmt).lower() == "png" else "jpeg"
    params: dict[str, Any] = {
        "format": image_format,
        "captureBeyondViewport": True,
        "clip": clip,
    }
    if image_format == "jpeg":
        params["quality"] = max(1, min(100, int(quality)))
    result = page.connection.call("Page.captureScreenshot", params,
                                  timeout=_CAPTURE_TIMEOUT)
    raw = result.get("data") if isinstance(result, Mapping) else None
    if not isinstance(raw, str) or not raw:
        raise ShotError(ERROR_SHOT_EMPTY)
    return base64.b64decode(raw)


def _shoot(produce: Any, attempts: int = _SHOT_ATTEMPTS) -> bytes | None:
    """Retry a capture a few times, returning None when every attempt failed.

    The compositor under an embedded view is occasionally not ready and one call
    out of two adjacent ones fails on a page that is otherwise fine, so a single
    attempt turns into a false "no question here".
    """
    for attempt in range(max(1, int(attempts))):
        try:
            return produce()
        except Exception:
            if attempt < attempts - 1:
                time.sleep(_SHOT_RETRY_DELAY)
    return None


# --------------------------------------------------------------------------- #
# redaction
# --------------------------------------------------------------------------- #
_REDACT_JS = _wrap(
    "var id=" + json.dumps(REDACT_LAYER_ID) + ";"
    "var old=document.getElementById(id);if(old&&old.parentNode)old.parentNode.removeChild(old);"
    "var layer=document.createElement('div');layer.id=id;"
    "layer.style.cssText='position:fixed;inset:0;z-index:2147483647;pointer-events:none';"
    "var rects=[];"
    "function box(r){var d=document.createElement('div');"
    "d.style.cssText='position:fixed;left:'+r.x+'px;top:'+r.y+'px;width:'+r.width+'px;"
    "height:'+r.height+'px;background:#000;opacity:0.96';"
    "layer.appendChild(d);"
    "rects.push([Math.round(r.x),Math.round(r.y),Math.round(r.width),Math.round(r.height)]);}"
    "function nameHit(t){if(t.length<2||t.length>24)return false;"
    "if(/^[\\u4e00-\\u9fa5A-Za-z\\s\u00b7]{2,12}\\s*\\d{4,}$/.test(t))return true;"
    "if(/^(\u6b22\u8fce|\u4f60\u597d|Hi|Hello|\u6635\u79f0|\u540c\u5b66|\u5b66\u53f7)/.test(t))return true;"
    "return false;}"
    "var anchors=[];var imgs=document.querySelectorAll('img,[class*=\"avatar\" i]');"
    "for(var i=0;i<imgs.length;i++){var ar=imgs[i].getBoundingClientRect();"
    "if(ar.width>=24&&ar.width<=140&&ar.height>=24&&ar.height<=140&&ar.width<ar.height*2.5)anchors.push(ar);}"
    "function nearAnchor(r){for(var i=0;i<anchors.length;i++){var a=anchors[i];"
    "if(!(r.right<a.left-40||r.left>a.right+40||r.bottom<a.top-60||r.top>a.bottom+60))return true;}"
    "return false;}"
    "var hits=0;var all=document.querySelectorAll('*');"
    "for(var i=0;i<all.length&&hits<4;i++){var el=all[i];if(el.children.length>0)continue;"
    "var t=(el.textContent||'').trim();if(!t)continue;var r=el.getBoundingClientRect();"
    "if(r.width<=0||r.height<=0||r.height>48)continue;"
    "if(nameHit(t)){box(r);hits++;continue;}"
    "if(/^[\\u4e00-\\u9fa5\u00b7]{2,4}$/.test(t)&&nearAnchor(r)&&r.left<300){box(r);hits++;}}"
    "var small=document.querySelectorAll('img,[class*=\"avatar\" i],[class*=\"head\" i]');"
    "for(var i=0;i<small.length&&i<60;i++){var r=small[i].getBoundingClientRect();"
    "if(r.width<24||r.width>120||r.height<24||r.height>120)continue;"
    "if(r.width>r.height*2.5)continue;"
    "if(r.top<200||r.left<240)box(r);}"
    "var qr=document.querySelectorAll('img,canvas,[class*=\"qrcode\" i],[class*=\"qr\" i]');"
    "for(var i=0;i<qr.length&&i<60;i++){var r=qr[i].getBoundingClientRect();"
    "if(r.width>=60&&Math.abs(r.width-r.height)<12)box(r);}"
    "document.body.appendChild(layer);"
    "var out=[];for(var i=0;i<rects.length;i++){var q=rects[i];"
    "out.push({x:q[0],y:q[1],width:q[2],height:q[3]});}"
    "return out;"
)


def _draw_redactions(page: ShotPage) -> tuple[Rect, ...]:
    """Cover the name strip, avatar and QR code; return what was covered.

    The covered list is returned rather than discarded: a black bar over the
    question itself would silently hide the stem, and the only way to notice is
    to record the boxes.
    """
    try:
        raw = page.evaluate(_REDACT_JS, timeout=15.0)
    except Exception:
        return ()
    out: list[Rect] = []
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        for item in raw:
            rect = Rect.from_js(item)
            if rect is not None:
                out.append(rect)
    return tuple(out)


def _clear_redactions(page: ShotPage) -> None:
    script = _wrap(
        "var old=document.getElementById(" + json.dumps(REDACT_LAYER_ID) + ");"
        "if(old&&old.parentNode)old.parentNode.removeChild(old);return true;"
    )
    try:
        page.evaluate(script, timeout=10.0)
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# public entry
# --------------------------------------------------------------------------- #
def capture_quiz_shot(page: ShotPage, *, selector: str | None = None,
                      index: int = 0, redact: bool = False, strict: bool = False,
                      fmt: str = "jpeg", quality: int = JPEG_QUALITY,
                      max_edge: int = MAX_EDGE) -> QuizShot | None:
    """Capture one question card, or the viewport when no selector resolves.

    selector plus index replaces the Playwright locator of the reference (its
    selector >> nth= form). strict must be used when shooting question by
    question: without it a selector that misses degrades into a full-viewport
    capture, which is both expensive and misaligned with the card's own
    coordinates.
    """
    rect: Rect | None = None
    if selector:
        try:
            rect = Rect.from_js(page.evaluate(_rect_script(selector, index), timeout=15.0))
        except Exception:
            rect = None

    cropped = rect is not None
    if rect is None:
        if strict and selector:
            return None
        rect = _viewport(page)
    if rect is None:
        return None

    covered: tuple[Rect, ...] = ()
    if redact:
        covered = _draw_redactions(page)
    try:
        data = _shoot(lambda: _capture(page, rect, fmt=fmt, quality=quality,
                                       max_edge=max_edge))
    finally:
        if redact:
            _clear_redactions(page)
    if data is None:
        return None

    expect = MIME_PNG if str(fmt).lower() == "png" else MIME_JPEG
    try:
        mime = validate_image(data, expect=expect)
    except ShotError:
        return None

    _clip, scale = _clip_of(rect, max_edge)
    return QuizShot(
        data=data,
        width=max(1, int(round(rect.width * scale))),
        height=max(1, int(round(rect.height * scale))),
        cropped=cropped,
        selector=(selector or "") if cropped else "",
        redacted=covered,
        mime=mime,
        scale=scale,
        css_width=rect.width,
        css_height=rect.height,
    )
