"""Check hidden login ownership; no real endpoint, credentials, or browser."""
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from studyflow.services import bridge, xuexitong_login as login


@pytest.fixture
def hidden(monkeypatch):
    workers = []
    clock = [100.0]
    timers = []

    class FakeTimer:
        def __init__(self, interval, callback, args):
            self.interval = interval
            self.callback = callback
            self.args = args
            self.cancelled = False
            timers.append(self)

        def start(self):
            pass

        def cancel(self):
            self.cancelled = True

    def start():
        child = SimpleNamespace(port=18000 + len(workers), closed=0)
        def close():
            child.closed += 1
        child.close = close
        workers.append(child)
        return child

    @contextmanager
    def target_page(port, target):
        assert target == str(port)
        yield SimpleNamespace(url=lambda: login.browser_login.LOGIN_URL)

    monkeypatch.setattr(login, "_qr_attempt", None)
    monkeypatch.setattr(login.login_browser, "start", start)
    monkeypatch.setattr(login, "_login_target", str)
    monkeypatch.setattr(login, "_target_page", target_page)
    monkeypatch.setattr(login.qrlogin, "open_qr_tab", lambda page: None)
    monkeypatch.setattr(login.qrlogin, "qr_png", lambda page, **kwargs: "fixture-image")
    monkeypatch.setattr(login, "threading", SimpleNamespace(Timer=FakeTimer))
    monkeypatch.setattr(login, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    yield SimpleNamespace(workers=workers, clock=clock, timers=timers)
    login.cancel_pending_qr()


def test_restarting_qr_retires_previous_runtime_and_old_messages_cannot_close_new(hidden):
    first = login.qr_start()
    second = login.qr_start()
    assert first["attempt_id"] != second["attempt_id"]
    assert login.valid_attempt_id(second["attempt_id"])
    assert hidden.workers[0].closed == 1 and hidden.timers[0].cancelled
    stale = hidden.timers[0]
    stale.callback(*stale.args)  # Timer cancellation can race a callback already queued.
    assert login.qr_poll(first["attempt_id"])["state"] == "expired"
    assert login.qr_cancel(first["attempt_id"]) == {"cancelled": False}
    assert hidden.workers[1].closed == 0
    assert login.qr_cancel(second["attempt_id"]) == {"cancelled": True}
    assert hidden.workers[1].closed == 1


def test_owned_qr_expires_without_a_poll(hidden):
    reply = login.qr_start()
    timer = hidden.timers[0]
    assert timer.interval == 180.0
    timer.callback(*timer.args)
    assert hidden.workers[0].closed == 1
    assert login.qr_poll(reply["attempt_id"])["state"] == "expired"


def test_qr_start_failure_closes_runtime(hidden, monkeypatch):
    def fail(page, **kwargs):
        raise login.browser_cdp.CDPError(login.browser_cdp.ERROR_UNAVAILABLE)
    monkeypatch.setattr(login.qrlogin, "qr_png", fail)
    with pytest.raises(login.browser_cdp.CDPError):
        login.qr_start()
    assert hidden.workers[0].closed == 1
    assert login._qr_attempt is None


def test_phone_runtime_always_closes_on_form_failure(hidden):
    with pytest.raises(RuntimeError, match="sign-in failed"):
        with login._page():
            raise RuntimeError("sign-in failed")
    assert hidden.workers[0].closed == 1


def test_bridge_rejects_unscoped_qr_poll_and_cancel(hidden):
    for name in ("poll", "cancel"):
        for attempt_id in (None, "truncated", "F" * 32):
            reply = bridge.dispatch({"id": "fixture", "version": 1,
                                     "operation": "xuexitong.session.qr." + name,
                                     "attempt_id": attempt_id})
            assert reply["ok"] is False
            assert reply["error"] == "INVALID_REQUEST"
    assert hidden.workers == []
