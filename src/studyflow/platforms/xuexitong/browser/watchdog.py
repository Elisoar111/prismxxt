"""Per-step timeout watchdog (port of the reference watchdog.ts).

WHY this module exists
======================
Every browser step in this engine can hang: a frame never renders, a submit
never answers, a click target is covered by a banner. The reference wrapped such
a step in a watchdog so ONE step gives up and the run continues, instead of the
whole task blocking forever.

The reference rule, kept verbatim in behaviour
==============================================
A timeout aborts only the CURRENT step. It never stops the task: the caller
catches `WatchdogError`, records the step as failed and moves on. This module
has no global stop and never touches TaskControl.

Porting note: promises do not exist in Python
=============================================
watchdog.ts wrapped an already-running Promise. The Python port takes a
CALLABLE and runs it on one daemon thread, because there is nothing to wrap
otherwise. The observable contract is the same:
  * on success the caller gets the task's value;
  * on timeout the caller gets `WatchdogError` whose `ms` is the budget;
  * `on_timeout` runs exactly once, inside the timeout path only;
  * a result produced AFTER the deadline is discarded, not returned -- the
    function has already returned, and the worker writes through a lock that
    refuses late values.

No timer object is ever left armed: the wait is a single
`threading.Event.wait(timeout)` (monotonic under the hood), so a completed
step leaves no scheduled callback behind. The only thread a timeout can leave
alive is the worker itself, still running the hung step; it is a daemon thread,
so it can never keep the process alive, and it is not re-created per retry.

Chinese appears in this module only in `WatchdogError.user_message`, which is
meant for the user, and in no comment.
"""
from __future__ import annotations

import threading
from typing import Any, Callable, TypeVar

ERROR_WATCHDOG_TIMEOUT = "XUEXITONG_WATCHDOG_TIMEOUT"
ERROR_WATCHDOG_INVALID = "XUEXITONG_WATCHDOG_INVALID"

T = TypeVar("T")


class WatchdogError(Exception):
    """A step exceeded its budget. `code` is stable, `ms` is the budget."""

    def __init__(self, ms: float, *, code: str = ERROR_WATCHDOG_TIMEOUT) -> None:
        super().__init__(code)
        self.code = code
        self.ms = ms
        self.detail = "%s: %sms" % (code, ms)

    @property
    def user_message(self) -> str:
        """The only user-facing string in this module."""

        if self.code == ERROR_WATCHDOG_INVALID:
            return "看门狗参数无效，本步骤没有执行。"
        return "本步骤超过 %s 毫秒未完成，已跳过该步骤继续执行。" % (self.ms,)


class _Slot:
    """Shared hand-off between the worker and the caller, guarded by a lock."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._settled = False
        self._abandoned = False
        self._value: Any = None
        self._error: BaseException | None = None
        self._done = threading.Event()

    def push(self, *, value: Any = None, error: BaseException | None = None) -> bool:
        """Store a result. Returns False when it is too late and was dropped."""

        with self._lock:
            if self._abandoned or self._settled:
                return False
            self._value = value
            self._error = error
            self._settled = True
        self._done.set()
        return True

    def abandon(self) -> None:
        """Mark the slot dead: any later result is discarded by `push`."""

        with self._lock:
            self._abandoned = True

    def wait(self, seconds: float) -> bool:
        return self._done.wait(max(0.0, seconds))

    @property
    def settled(self) -> bool:
        with self._lock:
            return self._settled

    def take(self) -> Any:
        with self._lock:
            if self._error is not None:
                raise self._error
            return self._value


def _validate(ms: float, on_timeout: Callable[[], None] | None) -> float:
    if isinstance(ms, bool) or not isinstance(ms, (int, float)) or ms <= 0:
        raise WatchdogError(ms if isinstance(ms, (int, float)) and not isinstance(ms, bool) else 0,
                            code=ERROR_WATCHDOG_INVALID)
    if on_timeout is not None and not callable(on_timeout):
        raise WatchdogError(ms, code=ERROR_WATCHDOG_INVALID)
    return float(ms) / 1000.0


def with_timeout(
    task: Callable[[], T],
    ms: float,
    *,
    on_timeout: Callable[[], None] | None = None,
) -> T:
    """Run `task` with at most `ms` milliseconds, else raise `WatchdogError`.

    `on_timeout` is invoked exactly once, only on the timeout path, and its own
    exception is swallowed (the reference did the same) so the watchdog contract
    cannot be broken by a misbehaving callback. A task exception propagates
    unchanged and does not count as a timeout.
    """

    if not callable(task):
        raise WatchdogError(0, code=ERROR_WATCHDOG_INVALID)
    seconds = _validate(ms, on_timeout)

    slot = _Slot()

    def runner() -> None:
        try:
            value = task()
        except BaseException as exc:  # delivered unchanged; never swallowed
            slot.push(error=exc)
        else:
            slot.push(value=value)

    worker = threading.Thread(target=runner, name="studyflow-watchdog", daemon=True)
    worker.start()

    if not slot.wait(seconds) and not slot.settled:
        slot.abandon()
        if on_timeout is not None:
            try:
                on_timeout()
            except BaseException:
                # The callback must never replace the timeout it reports.
                pass
        raise WatchdogError(ms)
    return slot.take()
