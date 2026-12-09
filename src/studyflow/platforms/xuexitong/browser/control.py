"""Cooperative pause/stop control for a running automation loop.

Every long step sleeps through :meth:`TaskControl.sleep`, which slices the wait
into short intervals so a Stop request is honoured within a fraction of a second
instead of after the whole video or document finishes.
"""
from __future__ import annotations

import threading
import time

ERROR_STOPPED = "AUTOMATION_STOPPED"


class TaskAborted(Exception):
    """Raised inside the engine when stop was requested."""

    def __init__(self) -> None:
        super().__init__(ERROR_STOPPED)


class TaskControl:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._paused = threading.Event()
        self._stopped = threading.Event()

    # --- state -----------------------------------------------------------
    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    @property
    def stopped(self) -> bool:
        return self._stopped.is_set()

    def pause(self) -> None:
        self._paused.set()

    def resume(self) -> None:
        self._paused.clear()

    def stop(self) -> None:
        self._stopped.set()
        # A stopped task must never stay blocked on the pause gate.
        self._paused.clear()

    def throw_if_stopped(self) -> None:
        if self._stopped.is_set():
            raise TaskAborted()

    # --- waiting ---------------------------------------------------------
    def sleep(self, seconds: float, *, slice_seconds: float = 0.2) -> None:
        """Sleep while remaining responsive to pause and stop."""
        remaining = max(0.0, float(seconds))
        while remaining > 0:
            self.throw_if_stopped()
            if self.paused:
                # A paused task waits without consuming its budget.
                time.sleep(slice_seconds)
                continue
            step = min(slice_seconds, remaining)
            time.sleep(step)
            remaining -= step
        self.throw_if_stopped()

    def wait_while_paused(self) -> None:
        while self.paused and not self.stopped:
            time.sleep(0.2)
        self.throw_if_stopped()
