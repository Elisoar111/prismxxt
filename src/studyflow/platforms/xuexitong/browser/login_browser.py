"""Own a short-lived headless Chromium instance for Xuexitong sign-in."""
from __future__ import annotations

import http.client
import json
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from threading import Lock

from studyflow.core import paths as app_paths
from studyflow.platforms.xuexitong.browser import cdp, launcher
from studyflow.platforms.xuexitong.browser.process_compat import spawn_browser

def _JSON_EXTRA_ARGS() -> tuple[str, ...]:
    """Optional extra switches for diagnosing/repairing a renderer start."""
    import os as _os

    raw = _os.environ.get("STUDYFLOW_BROWSER_EXTRA_ARGS", "")
    return tuple(part for part in raw.split() if part)


_START_TIMEOUT = 15.0
_POLL_INTERVAL = 0.05
_PROBE_TIMEOUT = 0.5
_CLOSE_TIMEOUT = 1.0
_MAX_PORT_FILE_BYTES = 256
_LOOPBACK = "127.0.0.1"
_PORT = re.compile(r"[1-9][0-9]{0,4}")
_BROWSER_PATH = re.compile(
    r"/devtools/browser/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)


def _read_endpoint(profile: Path) -> tuple[int, str] | None:
    """The child writes the chosen port and browser-specific path into its profile."""
    path = profile / "DevToolsActivePort"
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return None
        with path.open("rb") as handle:
            raw = handle.read(_MAX_PORT_FILE_BYTES + 1)
        if len(raw) > _MAX_PORT_FILE_BYTES:
            return None
        port_text, browser_path = raw.decode("ascii").splitlines()
    except (OSError, ValueError):
        return None
    if not _PORT.fullmatch(port_text) or not _BROWSER_PATH.fullmatch(browser_path):
        return None
    port = int(port_text)
    if not cdp.MIN_PORT <= port <= cdp.MAX_PORT:
        return None
    return port, f"ws://{_LOOPBACK}:{port}{browser_path}"


def _matches_endpoint(port: int, websocket_url: str, timeout: float) -> bool:
    # Unlike a generic URL opener, this connects directly to loopback, uses no
    # proxy, and never follows redirects. Do not trust a port alone or accept a
    # WebSocket URL supplied by whatever happens to be listening there.
    connection = http.client.HTTPConnection(_LOOPBACK, port, timeout=timeout)
    try:
        connection.request("GET", "/json/version", headers={"Accept": "application/json"})
        with connection.getresponse() as response:
            if response.status != 200:
                return False
            data = json.loads(response.read(65536))
        return isinstance(data, dict) and data.get("webSocketDebuggerUrl") == websocket_url
    except (OSError, http.client.HTTPException, ValueError):
        return False
    finally:
        connection.close()


def _wait_for_endpoint(process: subprocess.Popen, profile: Path) -> tuple[int, str]:
    deadline = time.monotonic() + _START_TIMEOUT
    while process.poll() is None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        endpoint = _read_endpoint(profile)
        if endpoint is not None and _matches_endpoint(*endpoint, min(remaining, _PROBE_TIMEOUT)):
            if process.poll() is None and time.monotonic() < deadline:
                return endpoint
            break
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(remaining, _POLL_INTERVAL))
    raise cdp.CDPError(launcher.ERROR_LAUNCH_FAILED)


def _wait_for_exit(process: subprocess.Popen) -> bool:
    try:
        process.wait(timeout=_CLOSE_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return process.poll() is not None
    return True


def _stop_process(process: subprocess.Popen) -> bool:
    # Retain the original Popen handle. Never kill by name, by port, or by a
    # PID read from disk; it could belong to an unrelated browser by then.
    for stop in (process.terminate, process.kill):
        if process.poll() is not None:
            return True
        try:
            stop()
        except OSError:
            pass
        if _wait_for_exit(process):
            return True
    return False


def _assign_windows_job(process: subprocess.Popen) -> Callable[[], None] | None:
    """Best effort: let Windows clean up the tree if this worker is killed."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("per_process_time", ctypes.c_int64), ("per_job_time", ctypes.c_int64),
            ("flags", wintypes.DWORD),
            ("min_working_set", ctypes.c_size_t), ("max_working_set", ctypes.c_size_t),
            ("active_process_limit", wintypes.DWORD), ("affinity", ctypes.c_size_t),
            ("priority_class", wintypes.DWORD), ("scheduling_class", wintypes.DWORD),
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("basic", BasicLimits), ("io_counters", ctypes.c_uint64 * 6),
            ("process_memory_limit", ctypes.c_size_t), ("job_memory_limit", ctypes.c_size_t),
            ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t),
        ]

    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateJobObjectW
        create.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        create.restype = wintypes.HANDLE
        set_info = kernel.SetInformationJobObject
        set_info.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        set_info.restype = wintypes.BOOL
        assign = kernel.AssignProcessToJobObject
        assign.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        assign.restype = wintypes.BOOL
        release = kernel.CloseHandle
        release.argtypes = [wintypes.HANDLE]
        release.restype = wintypes.BOOL
        process_handle = int(process._handle)  # Use the exact Popen handle, not a PID lookup.
        handle = create(None, None)  # Unnamed, non-inheritable handle held only by this worker.
    except (AttributeError, OSError):
        return None
    if not handle:
        return None

    def close_job() -> None:
        release(handle)

    limits = ExtendedLimits()
    limits.basic.flags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    try:
        if set_info(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):  # ExtendedLimitInformation
            if assign(handle, process_handle):
                return close_job
    except OSError:
        pass
    # Assignment can be denied (e.g. restrictions of a parent Job Object).
    close_job()
    return None


def _dispose(profile: Path, process: subprocess.Popen | None, close_job: Callable[[], None] | None) -> None:
    stopped = process is None
    try:
        if process is not None:
            stopped = _stop_process(process)
    finally:
        if close_job is not None:
            close_job()
            if not stopped and process is not None:
                stopped = _wait_for_exit(process)
        if stopped:
            # Terminated Chromium subprocesses may briefly hold profile files open.
            for attempt in range(3):
                try:
                    shutil.rmtree(profile)
                    break
                except FileNotFoundError:
                    break
                except OSError:
                    if attempt < 2:
                        time.sleep(_POLL_INTERVAL)


class LoginBrowser:
    """An owned login browser; callers must close it when sign-in ends."""

    def __init__(
        self, port: int, websocket_url: str, process: subprocess.Popen, profile: Path,
        close_job: Callable[[], None] | None,
    ) -> None:
        self._port = port
        self._websocket_url = websocket_url
        self._process = process
        self._profile = profile
        self._close_job = close_job
        self._lock = Lock()
        self._closed = False

    @property
    def port(self) -> int:
        return self._port

    def close(self) -> None:
        """Close only this instance and discard its profile, on a best-effort basis."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            process = self._process
            try:
                if (
                    process.poll() is None
                    and _matches_endpoint(self.port, self._websocket_url, _PROBE_TIMEOUT)
                    and process.poll() is None
                ):
                    try:
                        with cdp.Connection(self._websocket_url, timeout=_CLOSE_TIMEOUT) as connection:
                            connection.call("Browser.close", timeout=_CLOSE_TIMEOUT)
                    except cdp.CDPError:
                        # Chromium can disconnect instead of replying as it exits.
                        pass
                    _wait_for_exit(process)
            finally:
                _dispose(self._profile, process, self._close_job)


def start() -> LoginBrowser:
    """Start a new hidden login browser or raise a short public CDPError code."""
    found = launcher.find_browser()
    if found is None:
        raise cdp.CDPError(launcher.ERROR_NO_BROWSER)
    _, executable = found
    profile = None
    process = None
    close_job = None
    started = False
    try:
        data_dir = app_paths.data_root().resolve()
        data_dir.mkdir(parents=True, exist_ok=True)
        profile = Path(tempfile.mkdtemp(prefix="xuexitong-login-", dir=data_dir))
        process = spawn_browser(
            [
                executable,
                "--headless=new",
                f"--remote-debugging-address={_LOOPBACK}",
                "--remote-debugging-port=0",
                f"--user-data-dir={profile}",
                "--no-first-run",
                "--no-default-browser-check",
                # Keep the browser vendor’s profile sign-in dialog out of the
                # isolated session. It can block the only page on Windows.
                "--enable-automation",
                "--disable-sync",
                "--disable-features=msForceBrowserSignIn",
                *launcher.runtime_launch_args(),
                *_JSON_EXTRA_ARGS(),
                "about:blank",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        close_job = _assign_windows_job(process)
        port, websocket_url = _wait_for_endpoint(process, profile)
        browser = LoginBrowser(port, websocket_url, process, profile, close_job)
        started = True
        return browser
    except OSError as exc:
        raise cdp.CDPError(launcher.ERROR_LAUNCH_FAILED) from exc
    finally:
        if not started and profile is not None:
            _dispose(profile, process, close_job)
