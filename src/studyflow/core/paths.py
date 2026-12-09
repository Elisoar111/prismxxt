"""Where StudyFlow keeps its local data — one answer for the whole product.

Every module used to compute %LOCALAPPDATA%\\StudyFlow on its own. That worked
until machines appeared where an unsigned program may not write under the
user's profile at all (measured: "拒绝访问 (os error 5)" from an unsigned exe
into %TEMP% and %LOCALAPPDATA%). The desktop shell already falls back to a data
folder beside the executable for the same reason, and it publishes the folder it
picked through STUDYFLOW_DATA_DIR so the Python sidecar stores settings, the
browser profile and progress in the same place the window uses. Without that,
settings written by one side were invisible to the other and the run looked
like it had lost its configuration.

Resolution order: STUDYFLOW_DATA_DIR (set by the desktop shell), then
%LOCALAPPDATA%\\StudyFlow, then ~/.local/share/StudyFlow. Nothing here touches
the disk; creating the folder is the caller's job.
"""
from __future__ import annotations

import os
from pathlib import Path

DATA_ENV = "STUDYFLOW_DATA_DIR"


def data_root() -> Path:
    """The StudyFlow data directory for this process."""
    override = os.environ.get(DATA_ENV, "").strip()
    if override:
        try:
            return Path(override).expanduser()
        except (OSError, ValueError):
            pass
    base = os.environ.get("LOCALAPPDATA") or (Path.home() / ".local" / "share")
    return Path(base) / "StudyFlow"


def install_root() -> Path:
    """The folder the StudyFlow program itself runs from.

    The user asked for captured papers to be written beside the installed
    program ("放在软件安装的目录"), which is the frozen executable's own folder --
    not the per-user data directory. When the program is frozen the executable
    sits in that folder; running from source it is the repository root.
    """
    import sys

    if getattr(sys, "frozen", False):
        try:
            return Path(sys.executable).resolve().parent
        except (OSError, ValueError):
            pass
    return Path(__file__).resolve().parents[3]
