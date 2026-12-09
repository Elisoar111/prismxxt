"""Loopback DevTools-protocol client used by the Xuexitong automation engine.

Only a local (loopback) debugging endpoint is ever contacted: the browser is the
one started by :mod:`launcher` or by the user with an explicit remote-debugging
port. Remote hosts are rejected so a stored URL can never turn into an
outbound connection.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

DEFAULT_PORT = 9333
MAX_PORT = 65535
MIN_PORT = 1024

ERROR_UNAVAILABLE = "BROWSER_UNAVAILABLE"
ERROR_TIMEOUT = "BROWSER_TIMEOUT"
ERROR_CALL_FAILED = "BROWSER_CALL_FAILED"
ERROR_INVALID_PORT = "INVALID_REQUEST"


class CDPError(Exception):
    """Carries a short public code; never a URL, cookie or page body."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def endpoint(port: int = DEFAULT_PORT) -> str:
    if type(port) is not int or not MIN_PORT <= port <= MAX_PORT:
        raise CDPError(ERROR_INVALID_PORT)
    return "http://127.0.0.1:" + str(port)


def _http_json(url: str, timeout: float) -> Any:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - loopback only
            body = response.read(4 * 1024 * 1024)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise CDPError(ERROR_UNAVAILABLE) from exc
    try:
        return json.loads(body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise CDPError(ERROR_CALL_FAILED, "invalid json") from exc


def list_targets(port: int = DEFAULT_PORT, timeout: float = 2.0) -> list[dict[str, Any]]:
    """Every inspectable target, newest DevTools listing first."""
    payload = _http_json(endpoint(port) + "/json/list", timeout)
    if not isinstance(payload, list):
        raise CDPError(ERROR_CALL_FAILED, "invalid target list")
    return [item for item in payload if isinstance(item, dict)]


def browser_version(port: int = DEFAULT_PORT, timeout: float = 2.0) -> dict[str, Any]:
    payload = _http_json(endpoint(port) + "/json/version", timeout)
    if not isinstance(payload, dict):
        raise CDPError(ERROR_CALL_FAILED, "invalid version payload")
    return payload


def available(port: int = DEFAULT_PORT, timeout: float = 1.5) -> bool:
    try:
        browser_version(port, timeout)
    except CDPError:
        return False
    return True


def is_renderer_ready(connection: "Connection", timeout: float = 2.0) -> bool:
    """A committed document with a body whose readiness has settled.

    Client-side redirects (the login page replacing the visited host) keep a
    page at "interactive" for a moment, so readiness must not be judged on the
    first frame. A document that never commits stays "loading".
    """
    expression = ("(function(){var d=document;"
                  "return Boolean(d.body && d.readyState!=='loading' && d.URL && d.URL!=='about:blank');})()")
    try:
        result = connection.call("Runtime.evaluate",
                                 {"expression": expression, "returnByValue": True},
                                 timeout=max(0.05, timeout))
    except CDPError:
        return False
    if result.get("exceptionDetails"):
        return False
    value = result.get("result")
    return isinstance(value, dict) and value.get("value") is True


def wait_available(port: int = DEFAULT_PORT, timeout: float = 0.0) -> bool:
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        if available(port):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)


@dataclass(frozen=True)
class Target:
    target_id: str
    url: str
    title: str
    kind: str
    websocket_url: str


def _target_of(item: dict[str, Any]) -> Target | None:
    websocket_url = item.get("webSocketDebuggerUrl")
    if not isinstance(websocket_url, str) or not websocket_url.startswith("ws://127.0.0.1"):
        return None
    return Target(
        target_id=str(item.get("id") or ""),
        url=str(item.get("url") or ""),
        title=str(item.get("title") or ""),
        kind=str(item.get("type") or ""),
        websocket_url=websocket_url,
    )


def page_targets(port: int = DEFAULT_PORT) -> list[Target]:
    found: list[Target] = []
    for item in list_targets(port):
        if item.get("type") != "page":
            continue
        target = _target_of(item)
        if target is not None:
            found.append(target)
    return found


def find_page(port: int, predicate: Callable[[str], bool]) -> Target | None:
    for target in page_targets(port):
        if predicate(target.url):
            return target
    return None


class Connection:
    """One websocket DevTools session with request/response correlation."""

    def __init__(self, websocket_url: str, timeout: float = 30.0) -> None:
        if not isinstance(websocket_url, str) or not websocket_url.startswith("ws://127.0.0.1"):
            raise CDPError(ERROR_UNAVAILABLE)
        try:
            import websocket  # type: ignore[import-untyped]
        except ImportError as exc:  # pragma: no cover - dependency declared in pyproject
            raise CDPError(ERROR_UNAVAILABLE, "websocket-client missing") from exc
        self._websocket = websocket
        try:
            # suppress_origin keeps Chromium from rejecting the handshake.
            self._socket = websocket.create_connection(
                websocket_url, timeout=timeout, suppress_origin=True, enable_multithread=False
            )
        except Exception as exc:
            raise CDPError(ERROR_UNAVAILABLE) from exc
        self._next_id = 0
        self._timeout = timeout
        self.events: list[dict[str, Any]] = []

    def call(self, method: str, params: dict[str, Any] | None = None,
             timeout: float | None = None) -> dict[str, Any]:
        if not isinstance(method, str) or not method:
            raise CDPError(ERROR_INVALID_PORT)
        self._next_id += 1
        message_id = self._next_id
        payload: dict[str, Any] = {"id": message_id, "method": method}
        if params:
            payload["params"] = params
        try:
            self._socket.send(json.dumps(payload))
        except Exception as exc:
            raise CDPError(ERROR_UNAVAILABLE) from exc
        budget = self._timeout if timeout is None else timeout
        deadline = time.monotonic() + max(0.05, budget)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CDPError(ERROR_TIMEOUT, method)
            try:
                self._socket.settimeout(remaining)
                raw = self._socket.recv()
            except self._websocket.WebSocketTimeoutException as exc:
                raise CDPError(ERROR_TIMEOUT, method) from exc
            except Exception as exc:
                raise CDPError(ERROR_UNAVAILABLE) from exc
            if not raw:
                raise CDPError(ERROR_UNAVAILABLE)
            try:
                message = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            if message.get("id") != message_id:
                if "method" in message:
                    self.events.append(message)
                    if len(self.events) > 200:
                        del self.events[:100]
                continue
            error = message.get("error")
            if isinstance(error, dict):
                raise CDPError(ERROR_CALL_FAILED, str(error.get("message") or method))
            result = message.get("result")
            return result if isinstance(result, dict) else {}

    def close(self) -> None:
        try:
            self._socket.close()
        except Exception:
            pass

    def __enter__(self) -> "Connection":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


class Page:
    """Page-scoped helpers on top of one DevTools connection."""

    def __init__(self, connection: Connection) -> None:
        self.connection = connection
        for domain in ("Page", "Runtime", "DOM", "Network"):
            try:
                self.connection.call(domain + ".enable", timeout=10)
            except CDPError:
                # Network/DOM being unavailable is not fatal for evaluate-based work.
                continue

    def evaluate(self, expression: str, *, await_promise: bool = True,
                 timeout: float = 30.0) -> Any:
        result = self.connection.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": await_promise,
                "userGesture": True,
            },
            timeout=timeout,
        )
        if result.get("exceptionDetails"):
            detail = str((result.get("exceptionDetails") or {}).get("text") or "script error")
            raise CDPError(ERROR_CALL_FAILED, detail)
        remote = result.get("result") or {}
        return remote.get("value")

    def frame_id(self, url_fragment: str) -> str:
        """Id of the first frame whose committed url contains *url_fragment*."""
        try:
            tree = self.connection.call("Page.getFrameTree", timeout=10.0)
        except CDPError:
            return ""
        stack = [tree.get("frameTree") or {}]
        while stack:
            node = stack.pop()
            frame = node.get("frame") or {}
            if url_fragment in str(frame.get("url") or ""):
                return str(frame.get("id") or "")
            stack.extend(node.get("childFrames") or [])
        return ""

    def evaluate_in_frame(self, url_fragment: str, expression: str, *,
                          await_promise: bool = True, timeout: float = 30.0) -> Any:
        """Evaluate inside a frame's own DOM world, even when the parent cannot reach it.

        Chaoxing's catalog frame relaxes document.domain, which makes it cross-origin to
        the top document. An isolated world in that frame still shares its DOM, so a
        synthetic click there fires the page's own toOld handler.
        """
        frame_id = self.frame_id(url_fragment)
        if not frame_id:
            raise CDPError(ERROR_CALL_FAILED, "frame not found")
        world = self.connection.call(
            "Page.createIsolatedWorld",
            {"frameId": frame_id, "worldName": "studyflow"},
            timeout=10.0,
        )
        context_id = world.get("executionContextId")
        if not isinstance(context_id, int):
            raise CDPError(ERROR_CALL_FAILED, "frame context unavailable")
        result = self.connection.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "contextId": context_id,
                "returnByValue": True,
                "awaitPromise": await_promise,
                "userGesture": True,
            },
            timeout=timeout,
        )
        if result.get("exceptionDetails"):
            detail = str((result.get("exceptionDetails") or {}).get("text") or "script error")
            raise CDPError(ERROR_CALL_FAILED, detail)
        remote = result.get("result") or {}
        return remote.get("value")

    def wait_for(self, expression: str, *, timeout: float = 20.0,
                 interval: float = 0.4) -> bool:
        deadline = time.monotonic() + max(0.1, timeout)
        while time.monotonic() < deadline:
            try:
                if self.evaluate(expression, timeout=min(15.0, timeout)):
                    return True
            except CDPError:
                pass
            time.sleep(interval)
        return False

    def url(self) -> str:
        return str(self.evaluate("location.href") or "")

    def ready(self, timeout: float = 30.0) -> bool:
        return self.wait_for("document.readyState === 'complete'", timeout=timeout)

    def navigate(self, url: str, *, wait: bool = True, timeout: float = 45.0) -> None:
        if not isinstance(url, str) or not url.startswith(("https://", "http://")):
            raise CDPError(ERROR_INVALID_PORT, "invalid url")
        self.connection.call("Page.navigate", {"url": url}, timeout=timeout)
        if wait:
            self.ready(timeout)
            time.sleep(0.6)

    def click_selector(self, selector: str) -> bool:
        script = (
            "(function(){const el=document.querySelector(%s);"
            "if(!el){return false;}el.scrollIntoView({block:'center'});"
            "el.click();return true;})()" % json.dumps(selector)
        )
        return bool(self.evaluate(script))

    def mouse(self, kind: str, x: float, y: float, *, button: str = "left",
              clicks: int = 1, delta_y: float = 0.0) -> None:
        params: dict[str, Any] = {"type": kind, "x": float(x), "y": float(y)}
        if kind in ("mousePressed", "mouseReleased"):
            params.update({"button": button, "clickCount": int(clicks)})
        if kind == "mouseWheel":
            params.update({"deltaX": 0, "deltaY": float(delta_y)})
        self.connection.call("Input.dispatchMouseEvent", params, timeout=15)

    def drag(self, x: float, y_from: float, y_to: float, *, steps: int = 16,
             hold: float = 0.02) -> None:
        self.mouse("mouseMoved", x, y_from)
        self.mouse("mousePressed", x, y_from)
        for index in range(1, max(1, steps) + 1):
            self.mouse("mouseMoved", x, y_from + (y_to - y_from) * index / steps)
            time.sleep(hold)
        self.mouse("mouseReleased", x, y_to)

    def screenshot_jpeg(self, quality: int = 70, *,
                        clip: dict[str, Any] | None = None) -> bytes:
        """JPEG of the viewport, or of one page-space box when *clip* is given."""
        import base64

        params: dict[str, Any] = {"format": "jpeg", "quality": int(quality)}
        if clip:
            params["clip"] = dict(clip)
            # The quiz clip is in top-level page coordinates (scroll included),
            # so the card can be taller than the visible viewport. Cropping it
            # offscreen would otherwise turn into "no picture, no answer".
            params["captureBeyondViewport"] = True
        result = self.connection.call("Page.captureScreenshot", params, timeout=30)
        raw = result.get("data")
        if not isinstance(raw, str):
            raise CDPError(ERROR_CALL_FAILED, "no screenshot")
        return base64.b64decode(raw)

    def screenshot_jpeg_viewport(self, quality: int = 70, *,
                                 clip: dict[str, Any] | None = None) -> bytes:
        """JPEG crop in viewport coordinates, without a full-page raster.

        A quiz card inside a nested iframe can sit below the top-level page's
        layout bounds. Asking Chromium to capture it with page coordinates and
        captureBeyondViewport then times out; after the card is scrolled into
        view, a normal viewport crop is both reliable and much faster.
        """
        import base64

        params: dict[str, Any] = {
            "format": "jpeg",
            "quality": int(quality),
            "captureBeyondViewport": False,
        }
        if clip:
            params["clip"] = dict(clip)
        result = self.connection.call("Page.captureScreenshot", params, timeout=15)
        raw = result.get("data")
        if not isinstance(raw, str):
            raise CDPError(ERROR_CALL_FAILED, "no screenshot")
        return base64.b64decode(raw)

    def set_cookie(self, name: str, value: str, domain: str, *, path: str = "/",
                   secure: bool = True) -> None:
        self.connection.call(
            "Network.setCookie",
            {
                "name": name,
                "value": value,
                "domain": domain,
                "path": path,
                "secure": bool(secure),
                "httpOnly": False,
                "url": "https://" + domain + path,
            },
            timeout=15,
        )

    def close(self) -> None:
        self.connection.close()
