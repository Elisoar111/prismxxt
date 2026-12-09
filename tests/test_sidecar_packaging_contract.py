"""Keep development-only packages out of the frozen Windows sidecar."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_windows_sidecar_excludes_test_only_dependencies():
    build = (ROOT / "scripts" / "build-sidecar.ps1").read_text(encoding="utf-8")
    # The installer runs its tests before freezing the app; test helpers must
    # not be bundled in the executable together with live credential backends.
    assert "'--exclude-module','keyring.testing'" in build
    assert "'--exclude-module','pytest'" in build
    assert "'--collect-all','keyring'" in build


def test_packaging_verifies_the_frozen_runtime_and_retired_operations():
    build = (ROOT / "scripts" / "build-sidecar.ps1").read_text(encoding="utf-8")
    # The frozen executable must prove its automation runtime works before it ships.
    assert "env-check" in build
    assert "$LASTEXITCODE -ne 0" in build
    # The packaging probe must also prove a retired platform IPC stays fail-closed,
    # so a removed platform cannot be silently restored by a future refactor.
    assert '"operation":"yuketang.settings.get"' in build
    assert "'UNKNOWN_OPERATION'" in build
