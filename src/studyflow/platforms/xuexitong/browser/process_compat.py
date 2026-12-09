"""Keep bundled Windows libraries out of separate system browser processes."""
from __future__ import annotations

import os
import subprocess
import sys
from threading import Lock
from typing import Any

_SPAWN = Lock()


def _windows_bundle() -> str | None:
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return None
    return getattr(sys, "_MEIPASS", None)


def _dll_directory() -> Any:
    import ctypes
    from ctypes import wintypes

    setter = ctypes.WinDLL("kernel32", use_last_error=True).SetDllDirectoryW
    setter.argtypes = [wintypes.LPCWSTR]
    setter.restype = wintypes.BOOL
    return setter


def _inside(path: str, root: str) -> bool:
    try:
        path = os.path.normcase(os.path.abspath(os.path.expandvars(path.strip('"'))))
        return os.path.commonpath((path, root)) == root
    except ValueError:
        return False


def spawn_browser(arguments: list[str], **kwargs: Any) -> subprocess.Popen:
    bundle = _windows_bundle()
    if not bundle:
        return subprocess.Popen(arguments, **kwargs)
    # PyInstaller sets a DLL directory that is inherited by child processes.
    # Reset it only while launching the independently installed Edge/Chrome;
    # restore it for later dynamic imports in this worker, even if spawn fails.
    with _SPAWN:
        setter = _dll_directory()
        env = dict(os.environ)
        root = os.path.normcase(os.path.abspath(bundle))
        env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep)
                                     if p and not _inside(p, root))
        # A frozen child that inherits the bootloader's own variables makes the
        # system browser start but never finish its renderer commit, so the page
        # stays at about:blank and CDP evaluation times out. Drop the ones that
        # only PyInstaller sets; Windows itself reads none of them.
        for name in ("_MEIPASS", "_MEIPASS2", "_PYI_APPLICATION_HOME_DIR",
                     "_PYI_ARCHIVE_FILE", "_PYI_PARENT_PROCESS_LEVEL",
                     "PYINSTALLER_RESET_ENVIRONMENT", "PYTHONHOME", "PYTHONPATH",
                     "PYTHONEXECUTABLE", "PYTHONSTARTUP", "PYTHONWARNINGS",
                     "PYTHONLEGACYWINDOWSPATH", "PYTHONIOENCODING"):
            env.pop(name, None)
        if not setter(None):
            raise OSError("Could not prepare the system browser environment")
        try:
            return subprocess.Popen(arguments, env=env, **kwargs)
        finally:
            setter(bundle)
