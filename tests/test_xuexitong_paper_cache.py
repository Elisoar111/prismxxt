"""Temporary paper-cache status/clear, plus the IPC operation around it."""
from __future__ import annotations

import shutil
import uuid
from pathlib import Path

import pytest

from studyflow.platforms.xuexitong.browser import paper
from studyflow.services import bridge


@pytest.fixture()
def base_dir():
    root = Path(__file__).resolve().parent / (".tmp-cache-" + uuid.uuid4().hex)
    root.mkdir(parents=True)
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _seed(base: Path) -> Path:
    folder = base / paper.PAPER_DIR_NAME / "课程" / "章节"
    folder.mkdir(parents=True)
    (folder / "题目.md").write_text("题" * 10, encoding="utf-8")
    (folder / "q1.jpg").write_bytes(b"j" * 20)
    (folder / "q2.png").write_bytes(b"p" * 5)
    return folder


def test_status_counts_markdown_and_images(base_dir):
    _seed(base_dir)
    status = paper.cache_status(base_dir)
    assert status["exists"] is True
    assert status["files"] == 3
    assert status["markdown"] == 1
    assert status["images"] == 2
    assert status["bytes"] == 55  # 10 Chinese chars in UTF-8 = 30 bytes
    assert status["path"].endswith(paper.PAPER_DIR_NAME)


def test_clear_removes_files_and_empty_folders(base_dir):
    folder = _seed(base_dir)
    result = paper.clear_cache(base_dir)
    assert result["removed_files"] == 3
    assert result["removed_bytes"] == 55
    assert result["failed"] == 0
    assert not folder.exists()
    assert (base_dir / paper.PAPER_DIR_NAME).is_dir()
    assert paper.cache_status(base_dir)["files"] == 0


def test_clear_on_missing_cache_is_a_noop(base_dir):
    result = paper.clear_cache(base_dir)
    assert result["removed_files"] == 0
    assert result["removed_bytes"] == 0
    assert result["failed"] == 0


def test_bridge_cache_operations_round_trip(base_dir, monkeypatch):
    _seed(base_dir)
    monkeypatch.setattr(bridge.core_paths, "install_root", lambda: base_dir)

    got = bridge.dispatch({"id": "cache-1", "version": 1, "operation": "xuexitong.cache.get"})
    assert got["ok"] is True
    assert got["data"]["files"] == 3

    cleared = bridge.dispatch({"id": "cache-2", "version": 1, "operation": "xuexitong.cache.clear"})
    assert cleared["ok"] is True
    assert cleared["data"]["removed_files"] == 3

    after = bridge.dispatch({"id": "cache-3", "version": 1, "operation": "xuexitong.cache.get"})
    assert after["ok"] is True
    assert after["data"]["files"] == 0
