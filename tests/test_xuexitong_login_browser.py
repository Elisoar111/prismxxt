"""Exercise the login browser lifecycle without starting a real browser."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from studyflow.platforms.xuexitong.browser import login_browser as runtime

PORT = 49123
BROWSER_PATH = "/devtools/browser/3ecc4d82-ad04-4a15-ac01-ad3888daccc2"
WS = f"ws://127.0.0.1:{PORT}{BROWSER_PATH}"


class FakeProcess:
    def __init__(self) -> None:
        self.returncode = None
        self.stops: list[str] = []
        self.terminate_exits = True

    def poll(self):
        return self.returncode

    def wait(self, timeout):
        assert 0 < timeout <= 1.0
        if self.returncode is None:
            raise subprocess.TimeoutExpired("fake Chromium", timeout)
        return self.returncode

    def terminate(self):
        self.stops.append("terminate")
        if self.terminate_exits:
            self.returncode = 0

    def kill(self):
        self.stops.append("kill")
        self.returncode = 0


@pytest.fixture
def environment(monkeypatch, tmp_path):
    data_root = tmp_path / "StudyFlow data"
    settings = SimpleNamespace(
        data_root=data_root,
        clock=0.0,
        launches=[],
        probes=[],
        commands=[],
        closed_jobs=[],
        marker=f"{PORT}\n{BROWSER_PATH}\n".encode("ascii"),
        version=WS,
        version_status=200,
        spawn_fails=False,
        exits_on_launch=False,
        exits_on_probe=False,
        graceful=True,
    )

    def sleep(seconds):
        assert 0 < seconds <= runtime._POLL_INTERVAL
        settings.clock += seconds
        callback = getattr(settings, "on_sleep", None)
        if callback is not None:
            callback()

    def popen(arguments, **kwargs):
        profile = Path(next(arg.removeprefix("--user-data-dir=") for arg in arguments
                            if arg.startswith("--user-data-dir=")))
        assert profile.parent == data_root
        assert list(profile.iterdir()) == []
        process = FakeProcess()
        settings.launches.append(SimpleNamespace(
            arguments=arguments, kwargs=kwargs, profile=profile, process=process,
        ))
        if settings.spawn_fails:
            raise OSError("cannot create process")
        if settings.exits_on_launch:
            process.returncode = 7
        if settings.marker is not None:
            (profile / "DevToolsActivePort").write_bytes(settings.marker)
        return process

    class Response:
        @property
        def status(self):
            return settings.version_status

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            pass

        def read(self, limit):
            assert 0 < limit <= 65536
            return json.dumps({"webSocketDebuggerUrl": settings.version}).encode()

    class HTTPConnection:
        def __init__(self, host, port, timeout):
            assert 0 < timeout <= runtime._PROBE_TIMEOUT
            settings.probes.append((host, port))

        def request(self, method, path, *, headers):
            assert (method, path) == ("GET", "/json/version")
            assert headers == {"Accept": "application/json"}

        def getresponse(self):
            if settings.exits_on_probe:
                settings.launches[-1].process.returncode = 7
            return Response()

        def close(self):
            pass

    class DevToolsConnection:
        def __init__(self, url, timeout):
            assert url == settings.version == WS
            assert 0 < timeout <= 1.0

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            pass

        def call(self, method, *, timeout):
            settings.commands.append(method)
            assert 0 < timeout <= 1.0
            if settings.graceful:
                settings.launches[0].process.returncode = 0
            raise runtime.cdp.CDPError(runtime.cdp.ERROR_UNAVAILABLE)

    def fail_on_regular_browser(*_args, **_kwargs):
        pytest.fail("login runtime must not inspect or use the regular browser")

    monkeypatch.setattr(runtime.app_paths, "data_root", lambda: data_root)
    monkeypatch.setattr(runtime.launcher, "find_browser", lambda: ("chrome", "chrome.exe"))
    for method in ("launch", "close", "status", "open_url", "profile_dir"):
        monkeypatch.setattr(runtime.launcher, method, fail_on_regular_browser)
    monkeypatch.setattr(runtime.subprocess, "Popen", popen)
    monkeypatch.setattr(runtime, "_assign_windows_job",
                        lambda process: lambda: settings.closed_jobs.append(process))
    monkeypatch.setattr(runtime.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(runtime.http.client, "HTTPConnection", HTTPConnection)
    monkeypatch.setattr(runtime.cdp, "Connection", DevToolsConnection)
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: settings.clock, sleep=sleep))
    monkeypatch.setattr(runtime, "_START_TIMEOUT", 0.2)
    return settings


def test_start_uses_fresh_profile_and_headless_loopback_flags(environment):
    env = environment
    regular_profile = env.data_root / "regular-browser-profile"
    regular_profile.mkdir(parents=True)
    regular_marker = regular_profile / "DevToolsActivePort"
    regular_marker.write_text("do not touch", encoding="ascii")

    first = runtime.start()
    launch = env.launches[0]
    assert first.port == PORT
    assert launch.arguments == [
        "chrome.exe", "--headless=new", "--remote-debugging-address=127.0.0.1",
        "--remote-debugging-port=0", f"--user-data-dir={launch.profile}",
        "--no-first-run", "--no-default-browser-check", "--enable-automation",
        "--disable-sync", "--disable-features=msForceBrowserSignIn", "about:blank",
    ]
    assert launch.kwargs == {
        "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
        "close_fds": True, "creationflags": 0x08000000,
    }
    first.close()
    first.close()
    assert not launch.profile.exists()
    assert launch.process.stops == []
    assert env.commands == ["Browser.close"]
    assert env.closed_jobs == [launch.process]
    assert env.probes == [("127.0.0.1", PORT)] * 2
    assert regular_marker.read_text(encoding="ascii") == "do not touch"

    second = runtime.start()
    second_launch = env.launches[1]
    assert second_launch.profile != launch.profile
    # The second owner's process, not any previously started browser, is stopped.
    env.graceful = False
    second.close()
    assert second_launch.process.stops == ["terminate"]
    assert launch.process.stops == []
    assert not second_launch.profile.exists()


def test_close_falls_back_to_exact_process_then_kill(environment):
    env = environment
    instance = runtime.start()
    launch = env.launches[0]
    env.graceful = False
    launch.process.terminate_exits = False
    instance.close()
    assert env.commands == ["Browser.close"]
    assert launch.process.stops == ["terminate", "kill"]
    assert not launch.profile.exists()


def test_close_does_not_command_replaced_endpoint(environment):
    env = environment
    instance = runtime.start()
    env.version = f"ws://127.0.0.1:{PORT}/devtools/browser/77777777-7777-4777-8777-777777777777"
    instance.close()
    assert env.commands == []
    assert env.launches[0].process.stops == ["terminate"]
    assert not env.launches[0].profile.exists()


@pytest.mark.parametrize("marker", [
    None,
    f"0\n{BROWSER_PATH}\n".encode(),
    f"80\n{BROWSER_PATH}\n".encode(),
    f"65536\n{BROWSER_PATH}\n".encode(),
    f"{PORT}+1\n{BROWSER_PATH}\n".encode(),
    f"{PORT}\nws://192.0.2.1:{PORT}{BROWSER_PATH}\n".encode(),
    f"{PORT}\n{BROWSER_PATH}?another-target\n".encode(),
    f"{PORT}\n{BROWSER_PATH}\nextra\n".encode(),
    b"\xff",
    b"7" * 300,
])
def test_timeout_rejects_missing_or_malformed_port_file(environment, marker):
    env = environment
    env.marker = marker
    with pytest.raises(runtime.cdp.CDPError, match="^BROWSER_LAUNCH_FAILED$"):
        runtime.start()
    assert env.clock == pytest.approx(runtime._START_TIMEOUT)
    assert env.probes == env.commands == []
    assert env.closed_jobs == [env.launches[0].process]
    assert env.launches[0].process.stops == ["terminate"]
    assert not env.launches[0].profile.exists()


def test_start_retries_when_port_file_is_still_being_written(environment):
    env = environment
    env.marker = f"{PORT}\n".encode()

    def complete_file():
        marker = env.launches[0].profile / "DevToolsActivePort"
        marker.write_bytes(f"{PORT}\r\n{BROWSER_PATH}\r\n".encode())

    env.on_sleep = complete_file
    instance = runtime.start()
    assert instance.port == PORT
    assert env.clock == runtime._POLL_INTERVAL
    instance.close()


@pytest.mark.parametrize(("status", "version"), [
    (302, WS),
    (200, WS.replace("127.0.0.1", "localhost")),
    (200, WS.replace("127.0.0.1", "127.0.0.1.example.com")),
    (200, WS.replace(str(PORT), str(PORT + 1))),
    (200, WS + "?another-target"),
])
def test_start_rejects_redirect_or_unmatched_websocket(environment, status, version):
    env = environment
    env.version_status = status
    env.version = version
    with pytest.raises(runtime.cdp.CDPError, match="^BROWSER_LAUNCH_FAILED$"):
        runtime.start()
    assert env.probes and set(env.probes) == {("127.0.0.1", PORT)}
    assert not env.commands
    assert env.launches[0].process.stops == ["terminate"]
    assert not env.launches[0].profile.exists()


@pytest.mark.parametrize("exits_on_probe", [False, True])
def test_never_returns_endpoint_when_spawned_process_exits(environment, exits_on_probe):
    env = environment
    env.exits_on_launch = not exits_on_probe
    env.exits_on_probe = exits_on_probe
    with pytest.raises(runtime.cdp.CDPError, match="^BROWSER_LAUNCH_FAILED$"):
        runtime.start()
    assert env.clock == 0.0
    assert len(env.probes) == int(exits_on_probe)
    assert not env.commands
    assert env.launches[0].process.stops == []
    assert not env.launches[0].profile.exists()


def test_start_reports_missing_browser_without_creating_profile(environment, monkeypatch):
    monkeypatch.setattr(runtime.launcher, "find_browser", lambda: None)
    with pytest.raises(runtime.cdp.CDPError, match="^BROWSER_NOT_INSTALLED$"):
        runtime.start()
    assert not environment.launches
    assert not environment.data_root.exists()


def test_spawn_failure_removes_the_created_profile(environment):
    env = environment
    env.spawn_fails = True
    with pytest.raises(runtime.cdp.CDPError, match="^BROWSER_LAUNCH_FAILED$"):
        runtime.start()
    assert not env.probes
    assert not env.closed_jobs
    assert not env.launches[0].profile.exists()


@pytest.mark.parametrize("assign_succeeds", [True, False])
def test_windows_job_uses_original_handle_and_closes_failed_assignment(monkeypatch, assign_succeeds):
    import ctypes
    from ctypes import wintypes

    calls = []

    class Function:
        def __init__(self, callback):
            self.callback = callback

        def __call__(self, *args):
            return self.callback(*args)

    def create(attributes, name):
        assert attributes is None and name is None
        return 100

    def set_info(handle, information_type, pointer, size):
        assert (handle, information_type) == (100, 9)
        native_limits = pointer._obj
        assert size == ctypes.sizeof(native_limits)
        assert native_limits.basic.flags == 0x00002000
        assert kernel.SetInformationJobObject.argtypes[0] is wintypes.HANDLE
        calls.append("set_limit")
        return True

    def assign(job_handle, process_handle):
        assert (job_handle, process_handle) == (100, 99)
        calls.append("assign")
        return assign_succeeds

    def release(handle):
        assert handle == 100
        calls.append("release")
        return True

    kernel = SimpleNamespace(CreateJobObjectW=Function(create), SetInformationJobObject=Function(set_info),
                             AssignProcessToJobObject=Function(assign), CloseHandle=Function(release))
    monkeypatch.setattr(runtime, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_args, **_kwargs: kernel, raising=False)
    close = runtime._assign_windows_job(SimpleNamespace(_handle=99))
    if assign_succeeds:
        assert calls == ["set_limit", "assign"]
        assert close is not None
        close()
    else:
        assert close is None
    assert calls == ["set_limit", "assign", "release"]
