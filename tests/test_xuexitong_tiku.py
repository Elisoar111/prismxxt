"""TikuStore tests: real files in a temporary root, no network, no browser.

Every case injects the root, so the developer's real %LOCALAPPDATA% cache is never read
or written.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from studyflow.platforms.xuexitong.browser import tiku as tiku_module
from studyflow.platforms.xuexitong.browser.tiku import (
    DEFAULT_CAPACITY,
    ERROR_TIKU_INVALID,
    ERROR_TIKU_STORAGE_FAILED,
    TIKU_FILENAME,
    TikuEntry,
    TikuError,
    TikuStore,
    default_root,
    normalize_stem,
)


@pytest.fixture()
def store(tmp_path: Path) -> TikuStore:
    return TikuStore(root=tmp_path)


# --------------------------------------------------------------------------- #
# normalize_stem
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1. 下列哪项属于刑事责任", "下列哪项属于刑事责任"),
        ("12、下列哪项属于刑事责任", "下列哪项属于刑事责任"),
        ("（4）下列哪项属于刑事责任", "下列哪项属于刑事责任"),
        ("3) 下列哪项属于刑事责任", "下列哪项属于刑事责任"),
        ("下列哪项属于刑事责任（2分）", "下列哪项属于刑事责任"),
        ("【5 分】下列哪项属于刑事责任", "下列哪项属于刑事责任"),
        ("下列哪项属于刑事责任 10.0分", "下列哪项属于刑事责任"),
        ("  A   b   C  ", "abc"),
        ("矩阵\u00a0是什么？", "矩阵是什么"),
        ("", ""),
        ("   ", ""),
    ],
)
def test_normalize_stem_variants(raw: str, expected: str) -> None:
    assert normalize_stem(raw) == expected


def test_normalize_stem_matches_numbered_and_scored_spellings() -> None:
    assert normalize_stem("1. 下列哪项属于刑事责任（2分）") == normalize_stem(
        "12、下列哪项属于刑事责任 【5 分】"
    )


def test_normalize_stem_keeps_different_questions_apart() -> None:
    assert normalize_stem("下列哪项属于刑事责任") != normalize_stem("下列哪项属于民事责任")


def test_normalize_stem_rejects_non_text() -> None:
    with pytest.raises(TikuError) as caught:
        normalize_stem(None)  # type: ignore[arg-type]
    assert caught.value.code == ERROR_TIKU_INVALID


# --------------------------------------------------------------------------- #
# store basics
# --------------------------------------------------------------------------- #
def test_put_then_get_roundtrip(store: TikuStore) -> None:
    assert store.put("1. 题干（2分）", "A") is not None
    assert store.get("12、题干") == "A"
    assert store.size() == 1


def test_get_on_miss_returns_none_and_counts(store: TikuStore) -> None:
    assert store.get("从未见过的题目") is None
    stats = store.stats()
    assert (stats.hits, stats.misses) == (0, 1)
    assert stats.hit_rate == 0.0


def test_blank_stem_is_not_counted_as_miss(store: TikuStore) -> None:
    assert store.get("") is None
    assert store.get("   ") is None
    assert store.stats().misses == 0


def test_stats_count_hits_and_rate(store: TikuStore) -> None:
    store.put("题目一", "A")
    store.put("题目二", "B")
    assert store.get("1. 题目一") == "A"
    assert store.get("题目二") == "B"
    assert store.get("题目三") is None
    stats = store.stats()
    assert (stats.size, stats.hits, stats.misses) == (2, 2, 1)
    assert stats.hit_rate == pytest.approx(2 / 3)
    assert stats.as_payload()["hit_rate"] == pytest.approx(0.6667)


def test_blank_answer_is_not_stored(store: TikuStore) -> None:
    assert store.put("题目", "") is None
    assert store.put("题目", "   ") is None
    assert store.size() == 0


def test_blank_stem_is_not_stored(store: TikuStore) -> None:
    assert store.put("", "A") is None
    assert store.put("（2分）", "A") is None
    assert store.size() == 0


def test_overlong_answer_is_refused(store: TikuStore) -> None:
    assert store.put("题目", "答" * 2001) is None
    assert store.size() == 0


def test_put_requires_text_answer(store: TikuStore) -> None:
    with pytest.raises(TikuError) as caught:
        store.put("题目", None)  # type: ignore[arg-type]
    assert caught.value.code == ERROR_TIKU_INVALID


def test_delete(store: TikuStore) -> None:
    store.put("题目", "A")
    assert store.delete("1. 题目") is True
    assert store.delete("题目") is False
    assert store.size() == 0


def test_clear_empties(store: TikuStore) -> None:
    store.put("题目", "A")
    store.clear()
    assert store.size() == 0
    store.flush()
    assert json.loads(store.path.read_text(encoding="utf-8")) == {}


def test_capacity_must_be_sane(tmp_path: Path) -> None:
    for bad in (0, -1, 10**9):
        with pytest.raises(TikuError) as caught:
            TikuStore(root=tmp_path, capacity=bad)
        assert caught.value.code == ERROR_TIKU_INVALID


def test_filename_cannot_escape_root(tmp_path: Path) -> None:
    for bad in ("../evil.json", "a/b.json", "C:evil.json", ""):
        with pytest.raises(TikuError) as caught:
            TikuStore(root=tmp_path, filename=bad)
        assert caught.value.code == ERROR_TIKU_INVALID


def test_default_capacity() -> None:
    assert TikuStore(root="C:/definitely/not/read").capacity == DEFAULT_CAPACITY


# --------------------------------------------------------------------------- #
# eviction
# --------------------------------------------------------------------------- #
def test_capacity_evicts_oldest(tmp_path: Path) -> None:
    clock = {"now": 1000}
    store = TikuStore(root=tmp_path, capacity=2, now=lambda: clock["now"])
    store.put("第一题", "A")
    clock["now"] = 2000
    store.put("第二题", "B")
    clock["now"] = 3000
    store.put("第三题", "C")
    assert store.size() == 2
    assert store.get("第一题") is None
    assert store.get("第二题") == "B"
    assert store.get("第三题") == "C"


def test_capacity_keeps_newest_on_reinsert(tmp_path: Path) -> None:
    clock = {"now": 1000}
    store = TikuStore(root=tmp_path, capacity=2, now=lambda: clock["now"])
    store.put("甲题", "A")
    clock["now"] = 2000
    store.put("乙题", "B")
    clock["now"] = 3000
    store.put("甲题", "C")  # refreshed, so 乙题 is now the oldest
    clock["now"] = 4000
    store.put("丙题", "D")
    assert store.get("乙题") is None
    assert store.get("甲题") == "C"
    assert store.get("丙题") == "D"


def test_load_applies_capacity_to_oversized_file(tmp_path: Path) -> None:
    (tmp_path / TIKU_FILENAME).write_text(
        json.dumps(
            {
                "a": {"stem": "a", "answer": "A", "updated": 1},
                "b": {"stem": "b", "answer": "B", "updated": 2},
                "c": {"stem": "c", "answer": "C", "updated": 3},
            }
        ),
        encoding="utf-8",
    )
    store = TikuStore(root=tmp_path, capacity=2)
    assert store.size() == 2
    assert store.get("a") is None
    assert store.get("b") == "B"


# --------------------------------------------------------------------------- #
# persistence
# --------------------------------------------------------------------------- #
def test_flush_writes_and_reloads(store: TikuStore) -> None:
    store.put("1. 肾功能不全的分期（5分）", "C")
    store.flush()
    assert store.path.is_file()

    reopened = TikuStore(root=store.path.parent)
    assert reopened.get("肾功能不全的分期") == "C"
    assert reopened.stats().size == 1


def test_flush_without_changes_writes_nothing(tmp_path: Path) -> None:
    store = TikuStore(root=tmp_path)
    store.flush()
    assert not store.path.exists()
    store.get("题目")
    store.flush()
    assert not store.path.exists()


def test_flush_leaves_no_temporary_file(store: TikuStore) -> None:
    store.put("题目", "A")
    store.flush()
    leftovers = [p.name for p in store.path.parent.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_written_document_is_compact_and_sorted(store: TikuStore) -> None:
    store.put("乙题", "B")
    store.put("甲题", "A")
    store.flush()
    text = store.path.read_text(encoding="utf-8")
    assert ", " not in text
    assert ": " not in text
    assert "\n" not in text
    payload = json.loads(text)
    assert set(payload) == {"甲题", "乙题"}
    assert text.index("乙题") < text.index("甲题")
    assert payload["甲题"]["answer"] == "A"
    assert type(payload["甲题"]["updated"]) is int


def test_autosave_writes_immediately(tmp_path: Path) -> None:
    store = TikuStore(root=tmp_path, autosave=True)
    store.put("题目", "A")
    assert store.path.is_file()


def test_context_manager_flushes(tmp_path: Path) -> None:
    with TikuStore(root=tmp_path) as store:
        store.put("题目", "A")
    assert TikuStore(root=tmp_path).get("题目") == "A"


def test_context_manager_flushes_partial_state_on_error(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError):
        with TikuStore(root=tmp_path) as store:
            store.put("题目", "A")
            raise RuntimeError("paper aborted")
    assert TikuStore(root=tmp_path).get("题目") == "A"


# --------------------------------------------------------------------------- #
# fail-closed reads
# --------------------------------------------------------------------------- #
def test_corrupt_file_reads_as_empty(tmp_path: Path) -> None:
    path = tmp_path / TIKU_FILENAME
    path.write_text("{not json", encoding="utf-8")
    store = TikuStore(root=tmp_path)
    assert store.get("题目") is None
    assert store.size() == 0
    assert store.read_failed is True
    # A read never destroys evidence, and a put repairs the document on flush.
    assert path.read_text(encoding="utf-8") == "{not json"
    store.put("题目", "A")
    store.flush()
    assert TikuStore(root=tmp_path).get("题目") == "A"


def test_non_object_file_reads_as_empty(tmp_path: Path) -> None:
    (tmp_path / TIKU_FILENAME).write_text("[1, 2, 3]", encoding="utf-8")
    store = TikuStore(root=tmp_path)
    assert store.size() == 0
    assert store.read_failed is True


def test_oversized_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / TIKU_FILENAME
    path.write_text("{}", encoding="utf-8")
    with path.open("ab") as handle:
        handle.write(b" " * (tiku_module.MAX_FILE_BYTES + 1))
    store = TikuStore(root=tmp_path)
    assert store.size() == 0
    assert store.read_failed is True


def test_bad_rows_are_dropped_not_the_file(tmp_path: Path) -> None:
    (tmp_path / TIKU_FILENAME).write_text(
        json.dumps(
            {
                "good": {"stem": "g", "answer": "A", "updated": 1},
                "noanswer": {"stem": "x", "updated": 1},
                "blankanswer": {"stem": "x", "answer": "  ", "updated": 1},
                "notarow": "text",
                "badupdated": {"stem": "u", "answer": "U", "updated": "yesterday"},
            }
        ),
        encoding="utf-8",
    )
    store = TikuStore(root=tmp_path)
    assert store.get("good") == "A"
    # A non-integer timestamp is dropped to 0 rather than dropping the answer.
    assert store.get("badupdated") == "U"
    assert store.size() == 2


def test_symlinked_file_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real.json"
    real.write_text(
        json.dumps({"k": {"stem": "k", "answer": "A", "updated": 1}}), encoding="utf-8"
    )
    link = tmp_path / TIKU_FILENAME
    try:
        os.symlink(real, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not permitted for this account")
    store = TikuStore(root=tmp_path)
    assert store.size() == 0
    assert store.read_failed is True


def test_directory_in_place_of_file_reads_as_empty(tmp_path: Path) -> None:
    (tmp_path / TIKU_FILENAME).mkdir()
    store = TikuStore(root=tmp_path)
    assert store.size() == 0


# --------------------------------------------------------------------------- #
# write failures
# --------------------------------------------------------------------------- #
def test_write_failure_raises_storage_code(tmp_path: Path) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")
    store = TikuStore(root=blocked)
    store.put("题目", "A")
    with pytest.raises(TikuError) as caught:
        store.flush()
    assert caught.value.code == ERROR_TIKU_STORAGE_FAILED


def test_replace_failure_raises_and_cleans_tmp(tmp_path: Path, monkeypatch) -> None:
    real_replace = os.replace

    def refuse(source, destination):
        if str(destination).endswith(TIKU_FILENAME):
            raise OSError("locked")
        return real_replace(source, destination)

    monkeypatch.setattr(tiku_module.os, "replace", refuse)
    store = TikuStore(root=tmp_path)
    store.put("题目", "A")
    with pytest.raises(TikuError) as caught:
        store.flush()
    assert caught.value.code == ERROR_TIKU_STORAGE_FAILED
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


# --------------------------------------------------------------------------- #
# entry / root
# --------------------------------------------------------------------------- #
def test_entry_validates_fields() -> None:
    with pytest.raises(TikuError):
        TikuEntry(stem="s", answer="", updated=1)
    with pytest.raises(TikuError):
        TikuEntry(stem="s", answer="A", updated=True)  # bool is not a timestamp
    assert TikuEntry(stem="s", answer="A", updated=1).as_payload()["answer"] == "A"


def test_default_root_honours_localappdata(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert default_root() == tmp_path / "StudyFlow"
    assert TikuStore().path == tmp_path / "StudyFlow" / TIKU_FILENAME
