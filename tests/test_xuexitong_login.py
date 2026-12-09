"""Phone and password sign-in: bounds, fill verification, and what gets stored.

The fake page answers the real injected scripts by marker, so these tests assert the
contract the service depends on: both fields read back, the terms box gets clicked,
a refusal is reported as a short code, and the password never reaches the payload.
"""
from __future__ import annotations

import json

import pytest

from studyflow.platforms.xuexitong.browser import login as browser_login
from studyflow.services import xuexitong_login as service


class FakeConnection:
    def __init__(self, cookies: list[dict] | None = None) -> None:
        self.cookies = cookies if cookies is not None else []
        self.calls: list[str] = []

    def call(self, method, params=None, *, timeout=None):
        self.calls.append(method)
        if method == "Network.getCookies":
            assert browser_login.LOGIN_URL in params["urls"]
            assert all(".chaoxing.com/" in url and url.startswith("https://") for url in params["urls"])
            return {"cookies": self.cookies}
        return {}


class FakePage:
    def __init__(self, urls, *, evaluate=None, click=True, wait=True, cookies=None) -> None:
        self.urls = list(urls)
        self.evaluate_reply = evaluate
        self.click_reply = click
        self.wait_reply = wait
        self.connection = FakeConnection(cookies)
        self.navigations: list[str] = []
        self.scripts: list[str] = []
        self.clicks: list[str] = []

    def url(self):
        return self.urls.pop(0) if len(self.urls) > 1 else self.urls[0]

    def navigate(self, url, *, wait=True, timeout=30.0):
        self.navigations.append(url)
        return True

    def wait_for(self, expression, *, timeout=30.0):
        return self.wait_reply

    def click_selector(self, selector, *, timeout=10.0):
        self.clicks.append(selector)
        return self.click_reply

    def evaluate(self, expression, *, await_promise=True, timeout=30.0):
        self.scripts.append(expression)
        if self.evaluate_reply is not None:
            return self.evaluate_reply(expression)
        if "dispatchEvent('input'" in expression:
            return True
        if "hasPhone" in expression:
            return {"phone": "16656080152", "pwd": "secret", "url": "x", "hasPhone": True, "captcha": False}
        if "box.click()" in expression:
            return "clicked"
        if "#headerUserName" in expression:
            return "张三"
        if "innerText" in expression:
            return "账号或密码不正确"
        return None


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(browser_login.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(browser_login, "SUBMIT_TIMEOUT", 0.2)


def test_username_bounds_and_line_breaks():
    assert browser_login.validate_username("  16656080152  ") == "16656080152"
    for bad in ("", "1234", "x" * 65, "16656\n080152", None, 12345678):
        with pytest.raises(ValueError, match="INVALID_XUEXITONG_LOGIN"):
            browser_login.validate_username(bad)


def test_password_bounds_and_line_breaks():
    assert browser_login.validate_password("a") == "a"
    assert browser_login.validate_password("p" * 128) == "p" * 128
    for bad in ("", "p" * 129, "a\rb", None, ["x"]):
        with pytest.raises(ValueError, match="INVALID_XUEXITONG_LOGIN"):
            browser_login.validate_password(bad)


def test_is_login_url_recognises_the_passport_pages():
    assert browser_login.is_login_url("https://passport2.chaoxing.com/login?fid=")
    assert browser_login.is_login_url("https://i.chaoxing.com/login")
    assert not browser_login.is_login_url("https://mooc1.chaoxing.com/mycourse/studentstudy")
    assert not browser_login.is_login_url(None)


def test_fill_pair_retries_until_both_fields_read_back():
    reads = {"n": 0}

    def evaluate(expression):
        if "dispatchEvent('input'" in expression:
            return True
        if "hasPhone" in expression:
            reads["n"] += 1
            if reads["n"] < 2:
                return {"phone": "", "pwd": ""}
            return {"phone": "16656080152", "pwd": "secret"}
        return None

    page = FakePage([browser_login.HOME_URL], evaluate=evaluate)
    assert browser_login._fill_pair(page, "16656080152", "secret") is True
    assert reads["n"] == 2


def test_fill_pair_gives_up_after_three_attempts():
    def evaluate(expression):
        if "dispatchEvent('input'" in expression:
            return True
        if "hasPhone" in expression:
            return {"phone": "", "pwd": ""}
        return None

    page = FakePage([browser_login.HOME_URL], evaluate=evaluate)
    assert browser_login._fill_pair(page, "16656080152", "secret") is False


def test_login_returns_already_when_the_session_is_valid():
    page = FakePage([browser_login.HOME_URL, browser_login.HOME_URL])
    result = browser_login.login(page, "16656080152", "secret")
    assert result == {"ok": True, "already": True, "account": "张三"}
    assert page.clicks == []


def test_login_fills_agrees_submits_and_waits_for_the_redirect():
    page = FakePage([browser_login.LOGIN_URL, browser_login.LOGIN_URL, browser_login.HOME_URL])
    result = browser_login.login(page, "16656080152", "secret")
    assert result == {"ok": True, "already": False, "account": "张三"}
    assert page.navigations[0] == browser_login.HOME_URL
    assert page.clicks and page.clicks[-1] == ".btn-big-blue"
    assert any("box.click()" in script for script in page.scripts)


def test_login_reports_a_refusal_with_the_page_tip():
    with pytest.raises(browser_login.LoginError) as caught:
        browser_login.login(FakePage([browser_login.LOGIN_URL]), "16656080152", "wrong")
    assert caught.value.code == browser_login.ERROR_LOGIN_REJECTED
    assert caught.value.detail == "账号或密码不正确"
    assert "wrong" not in caught.value.detail


def test_login_flags_a_captcha_without_leaking_anything_else():
    def evaluate(expression):
        if "dispatchEvent('input'" in expression:
            return True
        if "hasPhone" in expression:
            return {"phone": "16656080152", "pwd": "secret", "captcha": True}
        if "box.click()" in expression:
            return "on"
        return ""

    page = FakePage([browser_login.LOGIN_URL], evaluate=evaluate)
    with pytest.raises(browser_login.LoginError) as caught:
        browser_login.login(page, "16656080152", "secret")
    assert caught.value.code == browser_login.ERROR_LOGIN_CAPTCHA
    assert caught.value.detail == "captcha"


def test_login_treats_a_missing_form_as_a_page_problem():
    page = FakePage([browser_login.LOGIN_URL], wait=False)
    with pytest.raises(browser_login.LoginError) as caught:
        browser_login.login(page, "16656080152", "secret")
    assert caught.value.code == browser_login.ERROR_LOGIN_PAGE


def test_clear_session_asks_the_browser_to_drop_cookies():
    page = FakePage([browser_login.HOME_URL])
    browser_login.clear_session(page)
    assert "Network.clearBrowserCookies" in page.connection.calls


def test_mask_account_keeps_at_most_the_edges():
    assert service.mask_account("1234") == "****"
    assert service.mask_account("123456") == "1****6"
    assert service.mask_account("16656080152") == "166****0152"
    assert service.mask_account("") == ""


def test_cookies_keep_only_platform_domains_and_skip_oversized_values():
    page = FakePage([browser_login.HOME_URL], cookies=[
        {"domain": ".chaoxing.com", "name": "_uid", "value": "405236802"},
        {"domain": "mooc1.chaoxing.com", "name": "vc3", "value": "abc"},
        {"domain": "example.com", "name": "other", "value": "nope"},
        {"domain": "fakechaoxing.com", "name": "_uid", "value": "999"},
        {"domain": ".chaoxing.com", "name": "", "value": "nameless"},
        {"domain": ".chaoxing.com", "name": "big", "value": "v" * 4097},
    ])
    assert service._cookies(page) == {"_uid": "405236802", "vc3": "abc"}


class _NullStore:
    """A store that forgets: used where a fake page would otherwise persist for real."""

    def save(self, value):
        return None

    def load(self, *, validate=None):
        return None

    def clear(self):
        return None


def _patch_page(monkeypatch, page):
    import contextlib

    @contextlib.contextmanager
    def fake_page():
        yield page

    monkeypatch.setattr(service, "_page", fake_page)
    monkeypatch.setattr(service.session_handoff, "capture", lambda *_: False)
    monkeypatch.setattr(service, "_profile_store", lambda: _NullStore())
    monkeypatch.setattr(service, "remembered_login", lambda: None)
    saved = {}
    monkeypatch.setattr(service.xuexitong_credentials, "save", lambda header: saved.update(header=header))
    monkeypatch.setattr(service.xuexitong_credentials, "load", lambda: (
        service.xuexitong_credentials.parse_cookie_header(saved["header"]) if saved else None
    ))
    monkeypatch.setattr(browser_login, "fetch_profile", lambda cookies, uid: {
        "name": "个人空间昵称", "avatar": f"https://photo.chaoxing.com/p/{uid}_80",
    })
    monkeypatch.setattr(service, "_reset_running_work", lambda: None)
    return saved


def test_sign_in_saves_the_session_header_and_masks_the_account(monkeypatch):
    page = FakePage([browser_login.HOME_URL, browser_login.HOME_URL], cookies=[
        {"domain": ".chaoxing.com", "name": "_uid", "value": "405236802"},
        {"domain": ".chaoxing.com", "name": "fid", "value": "119"},
    ])
    saved = _patch_page(monkeypatch, page)
    result = service.sign_in("16656080152", "secret")
    assert saved["header"] == "_uid=405236802; fid=119"
    assert result["connected"] is True
    assert result["uid"] == "405236802"
    assert result["account"] == "166****0152"
    assert result["display_name"] == "个人空间昵称"
    assert result["avatar_url"] == "https://photo.chaoxing.com/p/405236802_80"
    assert "secret" not in json.dumps(result, ensure_ascii=False)


def test_sign_in_fails_when_no_session_cookie_arrives(monkeypatch):
    page = FakePage([browser_login.HOME_URL, browser_login.HOME_URL], cookies=[
        {"domain": ".chaoxing.com", "name": "fid", "value": "119"},
    ])
    _patch_page(monkeypatch, page)
    with pytest.raises(browser_login.LoginError) as caught:
        service.sign_in("16656080152", "secret")
    assert caught.value.code == service.ERROR_LOGIN_NO_SESSION


def test_sign_in_refuses_a_second_concurrent_attempt(monkeypatch):
    saved = _patch_page(monkeypatch, FakePage([browser_login.HOME_URL]))
    service._LOCK.acquire()
    try:
        with pytest.raises(browser_login.LoginError) as caught:
            service.sign_in("16656080152", "secret")
        assert caught.value.code == service.ERROR_LOGIN_BUSY
    finally:
        service._LOCK.release()
    assert "header" not in saved


def test_remembered_password_round_trips_only_valid_payloads(monkeypatch):
    store: dict[str, str] = {}

    class FakeStore:
        def load(self, validate=None):
            raw = store.get("value")
            if raw is None:
                return None
            return validate(raw) if validate else raw

        def save(self, value):
            store["value"] = value

        def clear(self):
            store.pop("value", None)

    monkeypatch.setattr(service, "_remember_store", lambda: FakeStore())
    service.save_remembered("16656080152", "secret")
    assert service.remembered_login() == {"phone": "16656080152", "password": "secret"}
    store["value"] = json.dumps({"phone": "12", "password": "secret"})
    assert service.remembered_login() is None
    service.forget_remembered()
    assert service.remembered_login() is None


def test_account_payload_never_exposes_the_password(monkeypatch):
    monkeypatch.setattr(service, "remembered_login", lambda: {"phone": "16656080152", "password": "secret"})
    monkeypatch.setattr(service.xuexitong_credentials, "load", lambda: {"_uid": "405236802"})
    # The portrait cache is a real file on a real install; a test must not read the user's.
    monkeypatch.setattr(service, "load_profile", lambda uid: {"name": "", "avatar": ""})
    payload = service.account_payload()
    assert payload == {
        "remembered": True,
        "phone": "166****0152",
        "connected": True,
        "uid": "405236802",
        "display_name": "",
        "avatar_url": "",
    }


def test_account_payload_carries_the_cached_portrait(monkeypatch):
    monkeypatch.setattr(service, "remembered_login", lambda: None)
    monkeypatch.setattr(service.xuexitong_credentials, "load", lambda: {"_uid": "405236802"})
    monkeypatch.setattr(service, "load_profile",
                        lambda uid: {"name": "测试昵称", "avatar": "https://photo.chaoxing.com/p/405236802_80"})
    payload = service.account_payload()

    assert payload["display_name"] == "测试昵称"
    assert payload["avatar_url"] == "https://photo.chaoxing.com/p/405236802_80"
