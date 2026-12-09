"""The scan-code view: what it claims to find, and what it refuses to claim."""
from __future__ import annotations

import base64
import json

import pytest

from studyflow.platforms.xuexitong.browser import cdp as browser_cdp
from studyflow.platforms.xuexitong.browser import login as browser_login
from studyflow.platforms.xuexitong.browser import qrlogin


class FakeConnection:
    def __init__(self, data: str = "", error: Exception | None = None) -> None:
        self.data = data
        self.error = error
        self.calls: list[tuple[str, dict]] = []

    def call(self, method: str, params: dict | None = None, timeout: float | None = None):
        self.calls.append((method, dict(params or {})))
        if self.error is not None:
            raise self.error
        return {"data": self.data}


class FakePage:
    def __init__(self, *, url: str = "", box: dict | None = None, switch: bool = False,
                 connection: FakeConnection | None = None) -> None:
        self._url = url
        self._box = box if box is not None else {"found": False}
        self._switch = switch
        self.connection = connection or FakeConnection()
        self.navigations: list[str] = []
        self.expressions: list[str] = []

    def url(self) -> str:
        return self._url

    def evaluate(self, expression: str, *, await_promise: bool = True) -> str:
        self.expressions.append(expression)
        if "qrLoginImg" in expression:
            return json.dumps(self._box)
        return "true" if self._switch else "false"

    def navigate(self, url: str, *, wait: bool = True, timeout: float = 45.0) -> None:
        self.navigations.append(url)
        self._url = url


def test_box_accepts_a_plausible_element():
    assert qrlogin._box('{"found": true, "x": 10, "y": 20, "w": 180, "h": 180}') == {
        "x": 10.0, "y": 20.0, "w": 180.0, "h": 180.0,
    }


@pytest.mark.parametrize("raw", [
    "",
    "not json",
    '{"found": false}',
    '{"found": true, "x": 0, "y": 0, "w": 10, "h": 10}',
    '{"found": true, "x": -5, "y": 0, "w": 180, "h": 180}',
    '{"found": true, "x": "a", "y": 0, "w": 180, "h": 180}',
    '{"found": true, "x": 0, "y": 0, "w": 2000, "h": 2000}',
])
def test_box_rejects_unusable_reports(raw):
    assert qrlogin._box(raw) == {}


def test_qr_png_clips_the_element_and_returns_a_data_url():
    raw = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()
    connection = FakeConnection(raw)
    page = FakePage(box={"found": True, "x": 12, "y": 34, "w": 180, "h": 180}, connection=connection)
    assert qrlogin.qr_png(page) == "data:image/png;base64," + raw
    method, params = connection.calls[0]
    assert method == "Page.captureScreenshot"
    assert params["format"] == "png"
    assert params["clip"] == {"x": 12.0, "y": 34.0, "width": 180.0, "height": 180.0, "scale": 1}


def test_qr_png_prefers_the_element_own_pixels():
    raw = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()
    inline = "data:image/png;base64," + raw
    connection = FakeConnection("unused")
    page = FakePage(box={"found": True, "image": inline, "w": 270, "h": 270},
                    connection=connection)
    assert qrlogin.qr_png(page) == inline
    assert connection.calls == []


def test_qr_png_refuses_an_inline_body_that_is_not_base64():
    page = FakePage(box={"found": True, "image": "data:image/png;base64,not base64 !!"})
    with pytest.raises(browser_cdp.CDPError) as caught:
        qrlogin.qr_png(page, settle=0.0)
    assert caught.value.code == qrlogin.ERROR_QR_UNAVAILABLE


def test_inline_image_accepts_a_real_png_body():
    raw = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()
    assert qrlogin._inline_image(json.dumps({"found": True, "image": "data:image/png;base64," + raw})) == (
        "data:image/png;base64," + raw
    )
    assert qrlogin._inline_image('{"found": true}') == ""
    assert qrlogin._inline_image("not json") == ""


def test_qr_png_reports_an_unavailable_code():
    page = FakePage(box={"found": False, "expired": True})
    with pytest.raises(browser_cdp.CDPError) as caught:
        qrlogin.qr_png(page, settle=0.0)
    assert caught.value.code == qrlogin.ERROR_QR_UNAVAILABLE
    assert page.connection.calls == []


def test_qr_png_refuses_a_body_that_is_not_base64():
    connection = FakeConnection("not base64 !!")
    page = FakePage(box={"found": True, "x": 1, "y": 1, "w": 180, "h": 180}, connection=connection)
    with pytest.raises(browser_cdp.CDPError) as caught:
        qrlogin.qr_png(page)
    assert caught.value.code == qrlogin.ERROR_QR_UNAVAILABLE


def test_open_qr_tab_navigates_only_when_the_tab_shows_another_page():
    page = FakePage(url="https://i.chaoxing.com/", switch=True)
    assert qrlogin.open_qr_tab(page) is True
    assert page.navigations == [browser_login.LOGIN_URL]
    already = FakePage(url=browser_login.LOGIN_URL, switch=True)
    assert qrlogin.open_qr_tab(already) is True
    assert already.navigations == []


def test_open_qr_tab_reports_when_the_page_has_no_scan_switch():
    page = FakePage(url=browser_login.LOGIN_URL, switch=False)
    assert qrlogin.open_qr_tab(page) is False


def test_signed_in_needs_a_header_name_off_the_sign_in_page(monkeypatch):
    sign_in_page = FakePage(url="https://passport2.chaoxing.com/login?fid=")
    assert qrlogin.signed_in(sign_in_page) is False

    home = FakePage(url="https://i.chaoxing.com/")
    monkeypatch.setattr(qrlogin.browser_login, "current_account", lambda page: "胡敏翔")
    assert qrlogin.signed_in(home) is True

    monkeypatch.setattr(qrlogin.browser_login, "current_account", lambda page: "  ")
    assert qrlogin.signed_in(home) is False
