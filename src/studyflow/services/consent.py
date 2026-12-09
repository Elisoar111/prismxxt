"""Local record of the user's acceptance of the terms and privacy policy.

WHY a plain local file: the acceptance gates the UI before any work starts, and it
concerns the user's own machine. Nothing here is sent anywhere, so a single timestamp
is all the state that exists. A missing or unreadable file means "not accepted" -
fail-closed, never "assume yes".
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

from studyflow.core import paths as app_paths

__all__ = ["accept", "status"]

_MAX_BYTES = 4096


def _base_dir() -> Path:
    return app_paths.data_root()


def _path() -> Path:
    return _base_dir() / "consent.json"


def status() -> dict[str, Any]:
    """Whether the terms were accepted, plus when; unreadable counts as not accepted."""
    try:
        path = _path()
        if path.is_symlink() or path.stat().st_size > _MAX_BYTES:
            return {"accepted": False, "accepted_at": ""}
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"accepted": False, "accepted_at": ""}
    if not isinstance(payload, dict):
        return {"accepted": False, "accepted_at": ""}
    accepted_at = payload.get("accepted_at")
    if payload.get("accepted") is not True:
        return {"accepted": False, "accepted_at": ""}
    return {"accepted": True,
            "accepted_at": accepted_at if isinstance(accepted_at, str) else ""}


def accept() -> dict[str, Any]:
    """Record acceptance once; repeating it keeps the first timestamp."""
    current = status()
    if current["accepted"]:
        return current
    accepted_at = time.strftime("%Y-%m-%dT%H:%M:%S%z") or ""
    payload = {"accepted": True, "accepted_at": accepted_at}
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / ("." + path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with tmp.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return payload
