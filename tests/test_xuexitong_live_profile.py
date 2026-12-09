"""Authenticated profile retrieval: in-memory sessions, fake HTTP/CDP, tmp-file cache."""
from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest

from studyflow.platforms.xuexitong.browser import login as browser
from studyflow.services import xuexitong_login as service


AVATAR = "https://photo.chaoxing.com/p/12_50"
COOKIE = {"_uid": "12", "session": "synthetic"}
HTML = """<meta charset="utf-8"><img class="icon-head" src="//photo.chaoxing.com/p/12_30">
<img class="head-img" data-src="http://photo.chaoxing.com/p/12_50?token=do-not-export">
<span id="headerUserName" hidden>隐藏名字</span><span class="nickname">测试 昵称</span>""".encode()


@pytest.fixture
def fake_session(tmp_path, monkeypatch):
    current = COOKIE.copy()
    monkeypatch.setattr(service, "remembered_login", lambda: None)
    monkeypatch.setattr(service, "_profile_path", lambda: tmp_path / "profile.json")
    monkeypatch.setattr(service.xuexitong_credentials, "load", lambda: current.copy())
    monkeypatch.setattr(service, "_reset_running_work", lambda: None)
    def save(header):
        current.clear()
        current.update(service.xuexitong_credentials.parse_cookie_header(header))
    monkeypatch.setattr(service.xuexitong_credentials, "save", save)
    return current


def fake_http(monkeypatch, *, status=200, body=HTML):
    accesses = []
    class Response:
        status_code = status

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def iter_content(self, *, chunk_size):
            yield body[:11]
            yield body[11:]

    class Session:
        trust_env = True

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def get(self, url, **options):
            assert self.trust_env is False
            accesses.append((url, options))
            return Response()
    monkeypatch.setattr(browser.requests, "Session", Session)
    return accesses


def test_existing_session_recovers_live_profile_without_a_browser(fake_session, monkeypatch):
    accesses = fake_http(monkeypatch)
    def no_tab(*_):
        pytest.fail("profile refresh must not use CDP")
    monkeypatch.setattr(service.browser_cdp, "page_targets", no_tab)
    assert service.profile_payload()["display_name"] == ""
    profile = service.profile_payload(refresh=True)
    assert profile["display_name"] == "测试 昵称"
    assert profile["avatar_url"] == AVATAR
    assert profile["uid"] == "12"
    assert service.profile_payload() == profile
    assert len(accesses) == 1
    url, options = accesses[0]
    assert url == browser.PROFILE_URL
    assert options["cookies"] == COOKIE
    assert options["allow_redirects"] is False
    assert "synthetic" not in str(profile)


@pytest.mark.parametrize("status,body", [
    (302, HTML),
    (200, HTML.replace(b"/12_30", b"/99_30")),
    (200, b'<input id="pwd">' + HTML),
    (200, b'<input type="hidden" name="_uid" value="99">' + HTML),
    (200, b'<span class="nickname">Anonymous</span><img class="head-img" src="https://evil.test/p/12_50">'),
])
def test_does_not_trust_redirects_login_forms_or_other_identities(monkeypatch, status, body):
    accesses = fake_http(monkeypatch, status=status, body=body)
    assert browser.fetch_profile(COOKIE, "12") == {}
    assert len(accesses) == 1


def test_missing_fields_and_fetch_failure_preserve_only_same_uid(fake_session, monkeypatch):
    service.save_profile("12", "Existing", AVATAR)
    fake_http(monkeypatch, body=b'<input type="hidden" name="_uid" value="12"><div class="nickname">New</div>')
    assert service.profile_payload(refresh=True)["avatar_url"] == AVATAR
    fake_http(monkeypatch, status=503)
    assert service.profile_payload(refresh=True)["display_name"] == "New"
    fake_session["_uid"] = "13"
    assert service.profile_payload()["display_name"] == ""
    assert service.profile_payload(refresh=True)["avatar_url"] == ""
    fake_session.clear()
    assert service.profile_payload(refresh=True)["connected"] is False


def test_in_flight_old_profile_cannot_replace_current_session(fake_session, monkeypatch):
    def switch_account(cookies, uid):
        assert cookies == COOKIE and uid == "12"
        fake_session["_uid"] = "13"
        service.save_profile("13", "Current", "https://photo.chaoxing.com/p/13_50")
        return {"name": "Old", "avatar": AVATAR}
    monkeypatch.setattr(browser, "fetch_profile", switch_account)
    profile = service.profile_payload(refresh=True)
    assert profile["display_name"] == "Current"
    assert profile["uid"] == "13"
    assert service.load_profile("12")["name"] == ""


def test_qr_polls_the_owned_target_after_redirect_and_retrieves_new_identity(fake_session, monkeypatch):
    fake_session.clear()
    service.save_profile("11", "Old", "")
    page = SimpleNamespace(current_url=browser.LOGIN_URL)
    page.url = lambda: page.current_url
    visits, closed = [], []
    port = 12345
    monkeypatch.setattr(service, "_qr_attempt", None)
    monkeypatch.setattr(service, "_login_target", lambda active_port: "owned-qr")
    runtime = SimpleNamespace(port=port, close=lambda: closed.append("owned-qr"))
    monkeypatch.setattr(service.login_browser, "start", lambda: runtime)
    monkeypatch.setattr(service.session_handoff, "capture", lambda *_: False)
    @contextlib.contextmanager
    def target_page(active_port, target_id):
        visits.append((active_port, target_id))
        yield page
    monkeypatch.setattr(service, "_target_page", target_page)
    monkeypatch.setattr(service.qrlogin, "open_qr_tab", lambda actual: None)
    monkeypatch.setattr(service.qrlogin, "qr_png", lambda actual, **opts: "synthetic-qr")
    monkeypatch.setattr(service, "_cookies", lambda actual: COOKIE.copy())
    accesses = fake_http(monkeypatch)
    assert service.qr_poll("0" * 32)["state"] == "expired"
    started = service.qr_start()
    assert started["state"] == "pending"
    attempt_id = started["attempt_id"]
    assert service.qr_poll(attempt_id)["state"] == "pending"
    page.current_url = browser.HOME_URL
    confirmed = service.qr_poll(attempt_id)
    assert confirmed["state"] == "confirmed"
    assert confirmed["account"]["display_name"] == "测试 昵称"
    assert confirmed["account"]["avatar_url"] == AVATAR
    assert visits == [(port, "owned-qr")] * 3
    assert closed == ["owned-qr"]
    assert len(accesses) == 1


def test_first_party_landing_must_not_be_blank_passport_or_lookalike():
    assert browser.is_signed_in_url(browser.HOME_URL)
    for url in ("about:blank", browser.LOGIN_URL, "https://fakechaoxing.com/",
                "https://chaoxing.com@evil.test/", "https://i.chaoxing.com:8181/"):
        assert not browser.is_signed_in_url(url)
