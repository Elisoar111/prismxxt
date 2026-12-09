"""Unit tests for the capture port (no browser, no network)."""
from __future__ import annotations

import base64
import json

import pytest

from studyflow.platforms.xuexitong.browser import capture as cap

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


class FakeConnection:
    def __init__(self, *, data: bytes = PNG) -> None:
        self.calls: list[tuple[str, dict, object]] = []
        self.data = data

    def call(self, method, params=None, timeout=None):
        self.calls.append((method, dict(params or {}), timeout))
        return {"data": _b64(self.data)}


class FakePage:
    def __init__(self, payload, *, connection=None) -> None:
        self.payload = payload
        self.connection = connection if connection is not None else FakeConnection()
        self.expressions: list[str] = []

    def evaluate(self, expression: str, *, timeout: float = 30.0):
        self.expressions.append(expression)
        if isinstance(self.payload, BaseException):
            raise self.payload
        return self.payload


class EvalOnlyPage(FakePage):
    """An XuexitongPage-like wrapper: no evaluate(), only _eval()."""

    evaluate = None  # type: ignore[assignment]

    def _eval(self, expression: str, *, timeout: float = 30.0):
        return self.evaluate_proxy(expression, timeout=timeout)

    def evaluate_proxy(self, expression: str, *, timeout: float = 30.0):
        self.expressions.append(expression)
        return self.payload


def _measured(x=100.0, y=100.0, w=200.0, h=50.0, vw=1280.0, vh=720.0, depth=0):
    return {
        "ok": True,
        "x": x,
        "y": y,
        "width": w,
        "height": h,
        "viewport": {"width": vw, "height": vh},
        "frameDepth": depth,
    }


def test_measure_expression_embeds_selector_and_depth():
    expression = cap.measure_expression("#card .TiMu", max_frame_depth=3)
    assert expression.startswith("(function () {")
    assert "SF_CAP_MAX_DEPTH = 3;" in expression
    assert json.dumps("#card .TiMu") in expression
    assert "// @sf-capture-measure" in expression


@pytest.mark.parametrize("selector", ["", "   ", None])
def test_measure_expression_rejects_empty_selector(selector):
    with pytest.raises(cap.CaptureError) as excinfo:
        cap.measure_expression(selector)  # type: ignore[arg-type]
    assert excinfo.value.code == cap.ERROR_CAPTURE_INVALID


def test_compute_clip_pads_and_rounds():
    clip = cap.compute_clip(
        cap.CaptureRect(100, 100, 200, 50), cap.Viewport(1280, 720)
    )
    assert (clip.x, clip.y, clip.width, clip.height) == (92.0, 92.0, 216.0, 66.0)


def test_compute_clip_clamps_to_viewport_bottom():
    clip = cap.compute_clip(
        cap.CaptureRect(10, 700, 100, 100), cap.Viewport(1280, 720)
    )
    assert clip.y == 692.0
    assert clip.height == 28.0


def test_compute_clip_clamps_to_viewport_right():
    clip = cap.compute_clip(
        cap.CaptureRect(1270, 10, 100, 20), cap.Viewport(1280, 720)
    )
    assert clip.x == 1262.0
    assert clip.width == 18.0


def test_compute_clip_respects_max_height():
    options = cap.CaptureOptions(max_height=120.0)
    clip = cap.compute_clip(
        cap.CaptureRect(10, 10, 100, 400), cap.Viewport(1280, 720), options=options
    )
    assert clip.height == 120.0


def test_compute_clip_grows_tiny_rect_to_minimum_side():
    clip = cap.compute_clip(
        cap.CaptureRect(10, 10, 1, 300), cap.Viewport(1280, 720)
    )
    assert clip.width == 17.0  # round(1 + 2 * 8)
    assert clip.width >= cap.MIN_SIDE


def test_compute_clip_rejects_offscreen_element():
    with pytest.raises(cap.CaptureError) as excinfo:
        cap.compute_clip(
            cap.CaptureRect(2000, 10, 100, 20), cap.Viewport(1280, 720)
        )
    assert excinfo.value.code == cap.ERROR_CAPTURE_OFFSCREEN


def test_compute_clip_rejects_empty_viewport():
    with pytest.raises(cap.CaptureError) as excinfo:
        cap.compute_clip(cap.CaptureRect(1, 1, 10, 10), cap.Viewport(0, 0))
    assert excinfo.value.code == cap.ERROR_CAPTURE_OFFSCREEN


def test_capture_options_validate():
    with pytest.raises(cap.CaptureError):
        cap.CaptureOptions(pad=-1.0)
    with pytest.raises(cap.CaptureError):
        cap.CaptureOptions(max_bytes=0)
    with pytest.raises(cap.CaptureError):
        cap.CaptureOptions(max_frame_depth=0)


def test_assert_png_data_url_accepts_png_only():
    url = cap.DATA_URL_PREFIX + _b64(PNG)
    assert cap.assert_png_data_url(url) == url
    with pytest.raises(cap.CaptureError) as excinfo:
        cap.assert_png_data_url("data:image/jpeg;base64,AAAA")
    assert excinfo.value.code == cap.ERROR_CAPTURE_INVALID


def test_decode_png_data_url_round_trip():
    url = cap.DATA_URL_PREFIX + _b64(PNG)
    assert cap.decode_png_data_url(url) == PNG


def test_decode_rejects_bad_magic():
    bad = base64.b64encode(b"JFIF" + b"\x00" * 20).decode("ascii")
    with pytest.raises(cap.CaptureError) as excinfo:
        cap.decode_png_base64(bad)
    assert excinfo.value.code == cap.ERROR_CAPTURE_INVALID


def test_decode_rejects_empty_payload():
    with pytest.raises(cap.CaptureError) as excinfo:
        cap.decode_png_base64("")
    assert excinfo.value.code == cap.ERROR_CAPTURE_EMPTY


def test_decode_rejects_invalid_base64():
    with pytest.raises(cap.CaptureError) as excinfo:
        cap.decode_png_base64("not base64!!")
    assert excinfo.value.code == cap.ERROR_CAPTURE_INVALID


def test_decode_rejects_oversized_png():
    big = PNG + b"\x00" * 64
    with pytest.raises(cap.CaptureError) as excinfo:
        cap.decode_png_base64(_b64(big), max_bytes=len(PNG))
    assert excinfo.value.code == cap.ERROR_CAPTURE_TOO_LARGE


def test_capture_element_returns_bytes_and_one_clip_call():
    page = FakePage(_measured(depth=1))
    shot = cap.capture_element(page, ".TiMu")
    assert isinstance(shot.data, bytes)
    assert shot.data.startswith(cap.PNG_MAGIC)
    assert shot.frame_depth == 1
    assert shot.rect == cap.compute_clip(
        cap.CaptureRect(100, 100, 200, 50), cap.Viewport(1280, 720)
    )
    assert len(page.connection.calls) == 1
    method, params, _timeout = page.connection.calls[0]
    assert method == "Page.captureScreenshot"
    assert params["format"] == "png"
    assert params["captureBeyondViewport"] is False
    assert params["clip"] == shot.rect.as_clip()
    assert len(page.expressions) == 1


def test_capture_element_enforces_byte_ceiling():
    page = FakePage(_measured())
    options = cap.CaptureOptions(max_bytes=len(PNG) - 1)
    with pytest.raises(cap.CaptureError) as excinfo:
        cap.capture_element(page, ".TiMu", options=options)
    assert excinfo.value.code == cap.ERROR_CAPTURE_TOO_LARGE


def test_capture_element_missing_element():
    page = FakePage({"ok": False, "error": "not-found"})
    with pytest.raises(cap.CaptureError) as excinfo:
        cap.capture_element(page, ".TiMu")
    assert excinfo.value.code == cap.ERROR_CAPTURE_NOT_FOUND
    assert page.connection.calls == []


def test_capture_element_unmeasurable_element():
    page = FakePage({"ok": False, "error": "not-measured"})
    with pytest.raises(cap.CaptureError) as excinfo:
        cap.capture_element(page, ".TiMu")
    assert excinfo.value.code == cap.ERROR_CAPTURE_OFFSCREEN


def test_capture_element_accepts_wrapper_eval_fallback():
    page = EvalOnlyPage(_measured())
    shot = cap.capture_element(page, ".TiMu")
    assert isinstance(shot.data, bytes)


def test_capture_element_requires_a_connection():
    page = FakePage(_measured())
    page.connection = None
    with pytest.raises(cap.CaptureError) as excinfo:
        cap.capture_element(page, ".TiMu")
    assert excinfo.value.code == cap.ERROR_CAPTURE_INVALID


def test_capture_element_rejects_bogus_payload():
    page = FakePage({"ok": True, "x": "nope"})
    with pytest.raises(cap.CaptureError) as excinfo:
        cap.capture_element(page, ".TiMu")
    assert excinfo.value.code == cap.ERROR_CAPTURE_INVALID


def test_captured_shot_data_url_is_valid():
    shot = cap.capture_element(FakePage(_measured()), ".TiMu")
    cap.assert_png_data_url(shot.data_url())
    assert shot.data_url() == cap.DATA_URL_PREFIX + _b64(PNG)


def test_capture_page_without_evaluate_is_rejected():
    class Blank:
        pass

    with pytest.raises(cap.CaptureError) as excinfo:
        cap.capture_element(Blank(), ".TiMu")
    assert excinfo.value.code == cap.ERROR_CAPTURE_INVALID
