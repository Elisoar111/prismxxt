"""The automation browser must stay sandboxed in a source checkout and drop the
separate process sandbox only inside a frozen worker, where the bundle's own
integrity policy otherwise leaves the renderer unable to commit a page."""
from __future__ import annotations

import sys

from studyflow.platforms.xuexitong.browser import launcher


def test_a_source_checkout_keeps_the_browser_sandbox(monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert launcher.runtime_launch_args() == ()
    assert "--no-sandbox" not in launcher._LAUNCH_ARGS


def test_a_frozen_worker_runs_the_browser_without_its_sandbox(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert launcher.runtime_launch_args() == ("--no-sandbox",)


def test_extra_launch_args_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("STUDYFLOW_BROWSER_EXTRA_ARGS", "--foo --bar=1")
    assert launcher._extra_launch_args() == ("--foo", "--bar=1")
    monkeypatch.delenv("STUDYFLOW_BROWSER_EXTRA_ARGS", raising=False)
    assert launcher._extra_launch_args() == ()
