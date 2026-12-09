from unittest.mock import Mock

import pytest

from studyflow.platforms.xuexitong.browser import session_handoff
from studyflow.services import xuexitong_heartbeat_bridge, xuexitong_login as login


def scoped(name, value, domain=".chaoxing.com", path="/"):
    return {"name": name, "value": value, "domain": domain, "path": path,
            "session": True, "secure": True, "httpOnly": True}


def test_native_import_verifies_exact_user_before_replacing_session(monkeypatch):
    items = [scoped("_uid", "101"), scoped("vc3", "fixture-value"),
             scoped("unrelated", "not-forwarded", "passport2.chaoxing.com")]
    log = []

    def verify(cookies, uid):
        assert cookies == {"_uid": "101", "vc3": "fixture-value"} and uid == "101"
        log.append("verified")
        return {"name": "Example", "avatar": ""}

    monkeypatch.setattr(login.browser_login, "fetch_profile", verify)
    monkeypatch.setattr(login, "cancel_pending_qr", lambda: None)
    monkeypatch.setattr(xuexitong_heartbeat_bridge, "reset_for_credentials_change", lambda: log.append("reset") or True)
    monkeypatch.setattr(login, "_save_session", lambda _: log.append("saved"))
    monkeypatch.setattr(session_handoff, "capture_records", lambda raw, uid: log.append((raw, uid)))
    monkeypatch.setattr(login, "save_profile", lambda *args: log.append(args))
    monkeypatch.setattr(login, "account_payload", lambda: {"connected": True, "uid": "101"})
    assert login.accept_native_session(items) == {"connected": True, "uid": "101"}
    assert log == ["verified", "reset", "saved", (items, "101"), ("101", "Example", "")]


def test_unverified_native_session_never_overwrites_existing_login(monkeypatch):
    save = Mock()
    monkeypatch.setattr(login.browser_login, "fetch_profile", lambda *_: {})
    monkeypatch.setattr(login, "_save_session", save)
    with pytest.raises(login.browser_login.LoginError, match="XUEXITONG_NATIVE_VERIFY_FAILED"):
        login.accept_native_session([scoped("_uid", "101")])
    save.assert_not_called()


@pytest.mark.parametrize("items", [
    [scoped("_uid", "101", "example.org")],
    [scoped("_uid", "101", path="/not-base")],
    [scoped("_uid", "101"), scoped("UID", "102")],
    [scoped("_uid", "101"), scoped("vc3", "one"), scoped("vc3", "two", ".chaoxing.com")],
    [scoped("_uid", "101"), scoped("vc3", "x; wrong=y")],
])
def test_native_cookie_selection_rejects_ambiguous_or_foreign_identity(items):
    assert session_handoff.personal_cookies(items) == ("", {}, [])


def test_visible_official_profile_enriches_verified_exported_session(monkeypatch):
    items = [scoped("_uid", "101"), scoped("vc3", "official-test-fixture")]
    view = {"url": "https://i.chaoxing.com/base",
            "html": '<img class="head-img" src="//photo.chaoxing.com/p/101_80"><span class="nickname">Example</span>'}
    fallback = Mock(return_value={"name": "", "avatar": ""})
    monkeypatch.setattr(login.browser_login, "fetch_profile", fallback)
    monkeypatch.setattr(login, "cancel_pending_qr", lambda: None)
    monkeypatch.setattr(xuexitong_heartbeat_bridge, "reset_for_credentials_change", lambda: True)
    save = Mock()
    monkeypatch.setattr(login, "_save_session", save)
    monkeypatch.setattr(session_handoff, "capture_records", lambda *_: False)
    monkeypatch.setattr(login, "save_profile", lambda *_: None)
    monkeypatch.setattr(login, "account_payload", lambda: {"connected": True, "uid": "101"})
    assert login.accept_native_session(items, view=view)["connected"]
    save.assert_called_once_with({"_uid": "101", "vc3": "official-test-fixture"})
    fallback.assert_called_once_with({"_uid": "101", "vc3": "official-test-fixture"}, "101")


def test_official_dom_does_not_replace_an_unverified_exported_session(monkeypatch):
    monkeypatch.setattr(login.browser_login, "fetch_profile", lambda *_: {})
    save = Mock()
    monkeypatch.setattr(login, "_save_session", save)
    with pytest.raises(login.browser_login.LoginError, match="XUEXITONG_NATIVE_VERIFY_FAILED"):
        login.accept_native_session([scoped("_uid", "101")], view={
            "url": "https://i.chaoxing.com/base",
            "html": '<input type="hidden" name="_uid" value="101">',
        })
    save.assert_not_called()


@pytest.mark.parametrize("url,body", [
    ("https://example.test/base", '<input type="hidden" name="_uid" value="101">'),
    ("https://i.chaoxing.com/arbitrary", '<input type="hidden" name="_uid" value="101">'),
    ("https://i.chaoxing.com/base", '<input type="hidden" name="_uid" value="102">'),
    ("https://i.chaoxing.com/base", '<input type="hidden" name="_uid" value="101"><input id="phone">'),
])
def test_native_view_still_requires_exact_uid_and_official_page(url, body):
    assert login.browser_login.verified_profile_view({"url": url, "html": body}, "101") == {}


def test_personal_cookie_precedence_and_optional_scope_never_veto_login():
    items = [scoped("_uid", "101"), scoped("UID", "102", "passport2.chaoxing.com"),
             scoped("JSESSIONID", "domain"), scoped("JSESSIONID", "site", "i.chaoxing.com"),
             scoped("JSESSIONID", "base", ".chaoxing.com", "/base")]
    assert session_handoff.personal_cookies(items)[:2] == ("101", {"_uid": "101", "JSESSIONID": "base"})
    assert session_handoff._select(items, "101") == ()


def test_no_native_cookie_is_reported_before_web_proof(monkeypatch):
    proof = Mock()
    monkeypatch.setattr(login.browser_login, "verified_profile_view", proof)
    with pytest.raises(login.browser_login.LoginError, match="XUEXITONG_NATIVE_COOKIES_UNAVAILABLE"):
        login.accept_native_session([])
    proof.assert_not_called()
