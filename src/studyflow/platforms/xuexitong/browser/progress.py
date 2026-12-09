"""Per-course resume checkpoints for the automation engine.

A checkpoint belongs to one account: if the stored fingerprint does not match the
connected account, the checkpoint is ignored instead of being trusted, because a
shared machine would otherwise skip chapters the current user never studied.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

from studyflow.core import paths as app_paths

_MAX_CHAPTERS = 4000
_SAFE_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,96}$")


def _base_dir() -> Path:
    return app_paths.data_root() / "xuexitong-progress"


def _course_file(course_id: str) -> Path:
    if not isinstance(course_id, str) or not _SAFE_ID.fullmatch(course_id):
        raise ValueError("INVALID_COURSE_ID")
    digest = hashlib.sha256(course_id.encode("utf-8")).hexdigest()[:32]
    return _base_dir() / (digest + ".json")


def account_fingerprint(cookie: dict[str, str] | None) -> str:
    """Stable, non-reversible marker for the signed-in account."""
    if not cookie:
        return ""
    identity = cookie.get("_uid") or cookie.get("UID") or ""
    if not identity:
        return ""
    return hashlib.sha256(("xuexitong:" + identity).encode("utf-8")).hexdigest()[:32]


class CourseProgress:
    def __init__(self, course_id: str, account: str = "") -> None:
        self.course_id = course_id
        self.account = account
        self.completed_chapters: list[str] = []
        self.last_chapter = ""
        self.updated_at = ""

    def as_payload(self) -> dict[str, Any]:
        return {
            "course_id": self.course_id,
            "account": self.account,
            "completed_chapters": list(self.completed_chapters),
            "last_chapter": self.last_chapter,
            "updated_at": self.updated_at,
        }

    def is_completed(self, chapter_id: str) -> bool:
        return chapter_id in self.completed_chapters

    def mark_completed(self, chapter_id: str) -> None:
        if chapter_id and chapter_id not in self.completed_chapters:
            if len(self.completed_chapters) >= _MAX_CHAPTERS:
                del self.completed_chapters[0]
            self.completed_chapters.append(chapter_id)
        self.last_chapter = chapter_id
        self.updated_at = time.strftime("%Y-%m-%dT%H:%M:%S%z")


class ProgressStore:
    """Loads and saves one course checkpoint, ignoring foreign accounts."""

    def __init__(self, account: str = "") -> None:
        self.account = account

    def load(self, course_id: str) -> CourseProgress:
        progress = CourseProgress(course_id, self.account)
        try:
            path = _course_file(course_id)
            if path.is_symlink() or path.stat().st_size > 512 * 1024:
                return progress
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return progress
        if not isinstance(payload, dict):
            return progress
        stored_account = payload.get("account")
        if isinstance(stored_account, str) and stored_account and stored_account != self.account:
            # Never resume another account's work.
            return progress
        chapters = payload.get("completed_chapters")
        if isinstance(chapters, list):
            for item in chapters:
                if isinstance(item, str) and 0 < len(item) <= 64 and item not in progress.completed_chapters:
                    progress.completed_chapters.append(item)
        last = payload.get("last_chapter")
        progress.last_chapter = last if isinstance(last, str) and len(last) <= 64 else ""
        updated = payload.get("updated_at")
        progress.updated_at = updated if isinstance(updated, str) and len(updated) <= 40 else ""
        return progress

    def save(self, progress: CourseProgress) -> None:
        path = _course_file(progress.course_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        progress.account = self.account
        tmp = path.parent / ("." + path.stem + "." + uuid.uuid4().hex + ".tmp")
        try:
            with tmp.open("x", encoding="utf-8") as handle:
                json.dump(progress.as_payload(), handle, ensure_ascii=False, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

    def clear(self, course_id: str) -> None:
        _course_file(course_id).unlink(missing_ok=True)
