"""Offline runtime checks for the packaged sidecar.

WHY this module still exists: the frozen bridge EXE is built by PyInstaller, whose
static analysis cannot see anything a module imports behind a string or a runtime
decision. Importing the Xuexitong automation stack here - explicitly, at module import
time - guarantees the browser, cookie and JSONL dependencies are collected into the
frozen binary, and gives the build scripts one command that proves it.

Only Xuexitong remains a platform, so this probe covers exactly that stack.
"""
from __future__ import annotations

import websocket  # noqa: F401 - collected for studyflow.platforms.xuexitong.browser.cdp

__all__ = ["check_xuexitong_runtime"]


def check_xuexitong_runtime() -> int:
    """Import the automation stack without opening a browser or touching a session."""
    try:
        from studyflow.platforms.xuexitong.browser import (  # noqa: F401
            ai, blocker, cdp, chaoxing, document, engine, jobpoint, keepalive,
            launcher, progress, quiz, video,
        )
        if not callable(getattr(websocket, "create_connection", None)):
            return 5
        if not callable(getattr(cdp, "Connection", None)):
            return 5
        if not callable(getattr(engine, "AutomationEngine", None)):
            return 5
        return 0
    except (ImportError, AttributeError):
        return 5
