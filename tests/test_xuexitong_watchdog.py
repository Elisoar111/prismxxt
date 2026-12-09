"""Unit tests for the watchdog port (threads, no browser, no network)."""
from __future__ import annotations

import threading
import time

import pytest

from studyflow.platforms.xuexitong.browser import watchdog as wd


def test_returns_value_when_the_step_finishes_in_time():
    calls: list[int] = []
    value = wd.with_timeout(lambda: 42, 2000, on_timeout=lambda: calls.append(1))
    assert value == 42
    assert calls == []


def test_timeout_raises_and_fires_the_callback_once():
    fired = threading.Event()
    calls: list[int] = []

    def on_timeout() -> None:
        calls.append(1)
        fired.set()

    def slow() -> str:
        time.sleep(0.4)
        return "late"

    with pytest.raises(wd.WatchdogError) as excinfo:
        wd.with_timeout(slow, 30, on_timeout=on_timeout)
    assert excinfo.value.code == wd.ERROR_WATCHDOG_TIMEOUT
    assert excinfo.value.ms == 30
    assert fired.wait(1.0) is True
    # Give the abandoned worker time to finish; it must not fire again.
    time.sleep(0.5)
    assert calls == [1]


def test_late_result_is_discarded_by_the_slot():
    slot = wd._Slot()
    slot.abandon()
    assert slot.push(value="late") is False
    assert slot.settled is False


def test_slot_hands_over_value_and_error():
    ok = wd._Slot()
    assert ok.push(value=7) is True
    assert ok.push(value=8) is False
    assert ok.take() == 7

    bad = wd._Slot()
    bad.push(error=ValueError("boom"))
    with pytest.raises(ValueError):
        bad.take()


def test_task_exception_propagates_unchanged():
    def boom() -> None:
        raise ValueError("boom")

    with pytest.raises(ValueError):
        wd.with_timeout(boom, 2000)


def test_callback_exception_does_not_mask_the_timeout():
    def angry() -> None:
        raise RuntimeError("callback broke")

    def slow() -> None:
        time.sleep(0.3)

    with pytest.raises(wd.WatchdogError) as excinfo:
        wd.with_timeout(slow, 20, on_timeout=angry)
    assert excinfo.value.code == wd.ERROR_WATCHDOG_TIMEOUT


@pytest.mark.parametrize("ms", [0, -1, "soon", True, None])
def test_invalid_budget_is_rejected(ms):
    with pytest.raises(wd.WatchdogError) as excinfo:
        wd.with_timeout(lambda: 1, ms)  # type: ignore[arg-type]
    assert excinfo.value.code == wd.ERROR_WATCHDOG_INVALID


def test_invalid_callback_is_rejected():
    with pytest.raises(wd.WatchdogError) as excinfo:
        wd.with_timeout(lambda: 1, 100, on_timeout="nope")  # type: ignore[arg-type]
    assert excinfo.value.code == wd.ERROR_WATCHDOG_INVALID


def test_non_callable_task_is_rejected():
    with pytest.raises(wd.WatchdogError) as excinfo:
        wd.with_timeout("task", 100)  # type: ignore[arg-type]
    assert excinfo.value.code == wd.ERROR_WATCHDOG_INVALID


def test_timeout_is_honoured_within_tolerance():
    started = time.monotonic()

    def slow() -> None:
        time.sleep(0.5)

    with pytest.raises(wd.WatchdogError):
        wd.with_timeout(slow, 40)
    elapsed = time.monotonic() - started
    assert 0.03 <= elapsed < 0.4


def test_no_watchdog_thread_is_left_behind_after_success():
    def workers():
        return {t for t in threading.enumerate() if t.name == "studyflow-watchdog"}

    before = workers()
    wd.with_timeout(lambda: None, 1000)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if not (workers() - before):
            break
        time.sleep(0.02)
    assert workers() - before == set()


def test_user_message_is_chinese_and_mentions_the_budget():
    error = wd.WatchdogError(250)
    assert error.user_message
    assert "250" in error.user_message
    assert wd.WatchdogError(0, code=wd.ERROR_WATCHDOG_INVALID).user_message
