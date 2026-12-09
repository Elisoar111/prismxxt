"""Scan-to-login: show the platform's own 扫码登录 code and watch for the scan.

The QR is never decoded here. The page draws it, and this module hands back that
one element's own pixels, so the picture always keeps whatever validity window the
platform gives it; re-opening the dialog simply reads the newest one.

An <img> code is read through a canvas, which returns exactly the element's pixels.
A code drawn on a canvas is cut out of a CDP screenshot instead, because the clip is
the only thing that still works when the page paints it in the renderer.
"""
from __future__ import annotations

import base64
import json
import time
from typing import Any

from studyflow.platforms.xuexitong.browser import cdp
from studyflow.platforms.xuexitong.browser import login as browser_login

ERROR_QR_UNAVAILABLE = "XUEXITONG_QR_UNAVAILABLE"

MIN_QR_PX = 80
MAX_QR_PX = 900
MAX_PNG_CHARS = 400_000
QR_SETTLE = 8.0

_SWITCH_JS = """(function(){
  const words = ['扫码登录', '二维码登录', '扫码'];
  let best = null;
  for (const el of document.querySelectorAll('a, button, span, div, li, p')) {
    const text = String(el.innerText || el.textContent || '').trim();
    if (!text || text.length > 12) { continue; }
    if (!words.some(word => text === word || text.indexOf(word) === 0)) { continue; }
    const rect = el.getBoundingClientRect();
    if (rect.width < 8 || rect.height < 8) { continue; }
    if (!best || text.length < best.text.length) { best = {el: el, text: text}; }
  }
  if (!best) { return false; }
  best.el.click();
  return true;
})()"""

_QR_JS = """(function(){
  // #quickCode is the real element on passport2.chaoxing.com: an <img> whose
  // src is /createqr?uuid=..., with no class at all to select it by.
  const selectors = ['#quickCode', 'img[src*="createqr"]',
                     '#qrLoginImg', 'img[class*="qr" i]', 'canvas[class*="qr" i]',
                     '[class*="qrcode" i] img', '[class*="qrCode" i] img',
                     '[class*="qr" i] canvas', '[class*="qrcode" i] canvas',
                     '#qrCode', '.qr-code', 'canvas'];
  for (const selector of selectors) {
    for (const el of document.querySelectorAll(selector)) {
      const rect = el.getBoundingClientRect();
      if (rect.width < 80 || rect.height < 80) { continue; }
      if (rect.width > 900 || rect.height > 900) { continue; }
      if (rect.width <= 0 || rect.height <= 0 || rect.bottom <= 0 || rect.right <= 0) { continue; }
      // An <img> is read through a canvas: that returns exactly the element's
      // own pixels, while a screenshot clip drifts whenever the page scrolls.
      if (el.tagName === 'IMG') {
        try {
          const canvas = document.createElement('canvas');
          canvas.width = el.naturalWidth || Math.round(rect.width);
          canvas.height = el.naturalHeight || Math.round(rect.height);
          if (canvas.width < 80 || canvas.height < 80) { continue; }
          canvas.getContext('2d').drawImage(el, 0, 0, canvas.width, canvas.height);
          const url = canvas.toDataURL('image/png');
          if (url && url.length > 200) {
            return JSON.stringify({found: true, image: url, w: canvas.width, h: canvas.height});
          }
        } catch (error) {
          /* a tainted canvas falls through to the screenshot path */
        }
      }
      return JSON.stringify({found: true, x: rect.left, y: rect.top, w: rect.width, h: rect.height});
    }
  }
  const body = String(document.body ? document.body.innerText : '');
  const expired = /失效|过期|重新获取|刷新二维码/.test(body);
  return JSON.stringify({found: false, expired: expired});
})()"""


def _box(value: Any) -> dict[str, float]:
    """Validate the element box the page reported, or {} when there is none."""
    if not isinstance(value, str) or not value:
        return {}
    try:
        payload = json.loads(value)
    except ValueError:
        return {}
    if not isinstance(payload, dict) or payload.get("found") is not True:
        return {}
    numbers: dict[str, float] = {}
    for key in ("x", "y", "w", "h"):
        try:
            numbers[key] = float(payload.get(key))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return {}
    if not (MIN_QR_PX <= numbers["w"] <= MAX_QR_PX):
        return {}
    if not (MIN_QR_PX <= numbers["h"] <= MAX_QR_PX):
        return {}
    if numbers["x"] < 0 or numbers["y"] < 0:
        return {}
    return numbers


def _inline_image(value: Any) -> str:
    """The element's own PNG data URL the page produced, or "" when it has none."""
    if not isinstance(value, str) or not value:
        return ""
    try:
        payload = json.loads(value)
    except ValueError:
        return ""
    if not isinstance(payload, dict):
        return ""
    url = payload.get("image")
    if not isinstance(url, str) or not url.startswith("data:image/png;base64,"):
        return ""
    if len(url) > MAX_PNG_CHARS:
        return ""
    try:
        base64.b64decode(url.split(",", 1)[1], validate=True)
    except Exception:  # noqa: BLE001 - a body that is not base64 is not a picture
        return ""
    return url


def _url(page: Any) -> str:
    """The tab's address; cdp.Page exposes it as a method, test doubles as a value."""
    value = getattr(page, "url", "")
    if callable(value):
        try:
            value = value()
        except Exception:  # noqa: BLE001 - an unreadable address is simply unknown
            return ""
    return value if isinstance(value, str) else ""


def _truthy(value: Any) -> bool:
    """CDP hands back real booleans, but a JSON string "false" must not read as true."""
    if isinstance(value, str):
        return value.strip().lower() not in ("", "false", "0", "null", "undefined")
    return bool(value)


def open_qr_tab(page: cdp.Page) -> bool:
    """Open the sign-in page in this tab and switch it to the scan-code view."""
    if browser_login.LOGIN_URL.split("?", 1)[0] not in _url(page):
        page.navigate(browser_login.LOGIN_URL, wait=True, timeout=45)
    try:
        return _truthy(page.evaluate(_SWITCH_JS))
    except Exception:  # noqa: BLE001 - the扫码 tab is a convenience, the default tab also works
        return False


def qr_png(page: cdp.Page, *, settle: float = QR_SETTLE) -> str:
    """A data URL of the QR element the page is currently showing."""
    deadline = time.monotonic() + settle
    box: dict[str, float] = {}
    while time.monotonic() < deadline:
        try:
            value = page.evaluate(_QR_JS)
        except Exception:  # noqa: BLE001 - a page still loading reports no code yet
            value = None
        inline = _inline_image(value)
        if inline:
            return inline
        box = _box(value)
        if box:
            break
        time.sleep(0.3)
    if not box:
        raise cdp.CDPError(ERROR_QR_UNAVAILABLE, "qr not found")
    clip = {"x": box["x"], "y": box["y"], "width": box["w"], "height": box["h"], "scale": 1}
    result = page.connection.call(
        "Page.captureScreenshot", {"format": "png", "clip": clip}, timeout=30
    )
    raw = result.get("data") if isinstance(result, dict) else None
    if not isinstance(raw, str) or not raw or len(raw) > MAX_PNG_CHARS:
        raise cdp.CDPError(ERROR_QR_UNAVAILABLE, "no screenshot")
    try:
        base64.b64decode(raw, validate=True)
    except Exception as exc:  # noqa: BLE001 - a body CDP cannot decode is not a QR
        raise cdp.CDPError(ERROR_QR_UNAVAILABLE, "bad screenshot") from exc
    return "data:image/png;base64," + raw


def signed_in(page: cdp.Page) -> bool:
    """True once the tab has left the sign-in page with a header account name."""
    if "passport2.chaoxing.com" in _url(page):
        return False
    try:
        name = browser_login.current_account(page)
    except Exception:  # noqa: BLE001 - a page without a header is simply not signed in
        return False
    return bool(str(name or "").strip())
