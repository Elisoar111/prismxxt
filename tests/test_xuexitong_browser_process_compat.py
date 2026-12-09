import os
from pathlib import Path

import pytest

from studyflow.platforms.xuexitong.browser import process_compat as compat


@pytest.mark.parametrize("spawn_fails", [False, True])
def test_frozen_spawn_hides_bundle_dll_paths_and_restores_them(monkeypatch, tmp_path, spawn_fails):
    bundle = str(tmp_path / "_internal")
    normal = str(tmp_path / "System32")
    original = os.pathsep.join((str(Path(bundle) / "hook"), normal, bundle))
    monkeypatch.setenv("PATH", original)
    monkeypatch.setattr(compat, "_windows_bundle", lambda: bundle)
    operations = []

    def set_directory(directory):
        operations.append(directory)
        return True

    def popen(arguments, **kwargs):
        assert arguments == ["browser.exe"] and kwargs["env"]["PATH"] == normal
        assert os.environ["PATH"] == original
        operations.append("spawn")
        if spawn_fails:
            raise OSError("spawn failed")
        return "child"

    monkeypatch.setattr(compat, "_dll_directory", lambda: set_directory)
    monkeypatch.setattr(compat.subprocess, "Popen", popen)
    if spawn_fails:
        with pytest.raises(OSError, match="spawn failed"):
            compat.spawn_browser(["browser.exe"])
    else:
        assert compat.spawn_browser(["browser.exe"]) == "child"
    assert operations == [None, "spawn", bundle]
