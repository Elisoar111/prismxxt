"""Local answer cache (题库) for questions that repeat across courses.

WHY this module exists
======================
The same question reappears in another chapter, course or term, worded identically
apart from its number and score ("1. 下列哪项..." vs "12、下列哪项...（2分）"). Asking the
answer channel again costs money, costs time, and returns the same text. Storing the
first answer makes the next encounter free.

WHY the key is a NORMALISED stem, not the page text: on the reference the two spellings
above are the same question and matched nothing when the raw text was the key, so every
encounter went to the paid channel again. normalize_stem strips what the page adds
(question number, score, punctuation, spacing, case); see its docstring.

WHY JSON and not SQLite: every other persisted state in this product (progress, resume
checkpoints, AI settings) is a small JSON document, and a few thousand entries fit in
memory. A new dependency is not worth it.

Storage rules (all deliberate):
  * fail-closed on read: a symlinked, oversized, unreadable or corrupt file is treated
    as an EMPTY cache. Losing the cache costs one extra channel call; crashing in the
    middle of a paper costs the user the paper.
  * atomic on write: a temporary file in the same directory, then os.replace, so a
    killed process never leaves half a JSON document behind.
  * bounded: at most capacity entries (20 000 by default); the least recently written
    entries are dropped first, so one absurdly large course cannot grow the file
    without limit.
  * no background timer: the reference debounced writes with setTimeout. There is no
    scheduler here and a timer thread would outlive the paper, so put() marks the cache
    dirty and flush() writes whatever has accumulated. Use the store as a context
    manager to flush on the way out.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from studyflow.core import paths as app_paths

ERROR_TIKU_INVALID = "TIKU_INVALID"
ERROR_TIKU_STORAGE_FAILED = "TIKU_STORAGE_FAILED"

# Versioned like the AI settings file, so a future format change can migrate instead
# of guessing what an unknown document means.
TIKU_FILENAME = "xuexitong-tiku-v1.json"

DEFAULT_CAPACITY = 20_000
MAX_CAPACITY = 200_000

# A 4 MiB ceiling is roughly 60 000 entries; anything larger is not a cache this
# product wrote, and reading it would burn memory before the bound applies.
MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_STEM_CHARS = 500
MAX_ANSWER_CHARS = 2000

_LEADING_NUMBER = re.compile(r"^\s*[(（]?\s*\d{1,3}\s*[.、．,)）:：]\s*")
_SCORE = re.compile(r"[(（【\[]?\s*\d+(?:\.\d+)?\s*分\s*[)）】\]]?")
_PUNCTUATION = re.compile(r"[,。.!?;:()\[\]\-_/\\|，、；：？！（）【】《》〈〉“”‘’…—·～]")
_WHITESPACE = re.compile(r"\s+")
_SAFE_FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")


class TikuError(Exception):
    """Cache failure carrying a short public code.

    detail is bounded diagnostic text for local logs; it never contains a stem, an
    answer or a filesystem path, because those are the user's course content.
    """

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def _now_ms() -> int:
    return int(time.time() * 1000)


def default_root() -> Path:
    """The product's local data directory, matching ai.py and progress.py."""
    return app_paths.data_root()


def normalize_stem(text: str) -> str:
    """Reduce a question stem to its match key.

    Removes, in order: non-breaking spaces, the question number ("1." / "12、" /
    "（4）"), the score ("(2分)" / "【5 分】" / "10.0分"), punctuation and all whitespace,
    then lowercases. Two spellings of one question land on the same key; two different
    questions do not -- the number and the score are the parts the page is known to
    vary.
    """
    if not isinstance(text, str):
        raise TikuError(ERROR_TIKU_INVALID, "stem")
    value = text.replace("\u00a0", " ")
    value = _LEADING_NUMBER.sub("", value)
    value = _SCORE.sub("", value)
    value = _PUNCTUATION.sub("", value)
    value = _WHITESPACE.sub("", value)
    return value.lower()


@dataclass(frozen=True)
class TikuEntry:
    """One remembered answer.

    stem is the ORIGINAL text (bounded), kept only so a human can inspect the cache;
    the stored key is its normalised form. updated is epoch milliseconds, so the
    eviction order survives a machine restart.
    """

    stem: str
    answer: str
    updated: int

    def __post_init__(self) -> None:
        if not isinstance(self.stem, str) or not isinstance(self.answer, str):
            raise TikuError(ERROR_TIKU_INVALID, "entry")
        if not self.answer or len(self.answer) > MAX_ANSWER_CHARS:
            raise TikuError(ERROR_TIKU_INVALID, "answer")
        if type(self.updated) is not int or self.updated < 0:
            raise TikuError(ERROR_TIKU_INVALID, "updated")

    def as_payload(self) -> dict[str, Any]:
        return {"stem": self.stem, "answer": self.answer, "updated": self.updated}


@dataclass(frozen=True)
class TikuStats:
    """Cache counters for one process lifetime.

    hits/misses are per instance and not persisted: a hit rate that survived a restart
    would describe the file rather than the run, and the run is what a user asks about.
    """

    size: int
    capacity: int
    hits: int
    misses: int

    @property
    def hit_rate(self) -> float:
        total = self.hits + self.misses
        return (self.hits / total) if total else 0.0

    def as_payload(self) -> dict[str, Any]:
        return {
            "size": self.size,
            "capacity": self.capacity,
            "hits": self.hits,
            "misses": self.misses,
            "hit_rate": round(self.hit_rate, 4),
        }


def _entry_from_row(key: Any, row: Any) -> TikuEntry | None:
    """One stored row, or None when it cannot be trusted.

    A corrupt row is dropped instead of failing the whole file: one bad entry must not
    cost the user every other cached answer.
    """
    if not isinstance(key, str) or not key:
        return None
    if not isinstance(row, dict):
        return None
    answer = row.get("answer")
    if not isinstance(answer, str):
        return None
    answer = answer.strip()
    if not answer or len(answer) > MAX_ANSWER_CHARS:
        return None
    stem = row.get("stem")
    if not isinstance(stem, str):
        stem = ""
    updated = row.get("updated")
    if type(updated) is not int or updated < 0:
        updated = 0
    try:
        return TikuEntry(stem=stem[:MAX_STEM_CHARS], answer=answer, updated=updated)
    except TikuError:
        return None


class TikuStore:
    """Bounded, atomically written JSON answer cache.

    The root is injectable so tests never touch the real profile: the file is
    root / filename, and root defaults to %LOCALAPPDATA%\\StudyFlow.
    """

    def __init__(
        self,
        root: str | Path | None = None,
        *,
        filename: str = TIKU_FILENAME,
        capacity: int = DEFAULT_CAPACITY,
        autosave: bool = False,
        now: Callable[[], int] | None = None,
    ) -> None:
        if type(capacity) is not int or not 1 <= capacity <= MAX_CAPACITY:
            raise TikuError(ERROR_TIKU_INVALID, "capacity")
        if not isinstance(filename, str) or not _SAFE_FILENAME.fullmatch(filename):
            # The filename is joined to the root, so anything with a separator or a
            # drive letter could escape it; only a plain name is accepted.
            raise TikuError(ERROR_TIKU_INVALID, "filename")
        if root is not None and not isinstance(root, (str, Path)):
            raise TikuError(ERROR_TIKU_INVALID, "root")
        if now is not None and not callable(now):
            raise TikuError(ERROR_TIKU_INVALID, "clock")
        base = Path(root) if root is not None else default_root()
        self._path = base / filename
        self._capacity = capacity
        self._autosave = bool(autosave)
        self._now = now or _now_ms
        self._entries: dict[str, TikuEntry] | None = None
        self._dirty = False
        self._hits = 0
        self._misses = 0
        self._read_failed = False

    # --- introspection ---------------------------------------------------
    @property
    def path(self) -> Path:
        return self._path

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def read_failed(self) -> bool:
        """True when the file existed but could not be trusted (treated as empty)."""
        return self._read_failed

    # --- storage ---------------------------------------------------------
    def _load(self) -> dict[str, TikuEntry]:
        if self._entries is not None:
            return self._entries
        entries: dict[str, TikuEntry] = {}
        self._entries = entries
        try:
            status = self._path.lstat()
        except FileNotFoundError:
            return entries
        except OSError:
            self._read_failed = True
            return entries
        if self._path.is_symlink() or status.st_size > MAX_FILE_BYTES:
            # Same rule as the AI settings file: a symlinked or oversized cache is
            # either an attack or a bad write, and an empty cache is always safe.
            self._read_failed = True
            return entries
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError):
            self._read_failed = True
            return entries
        if not isinstance(payload, dict):
            self._read_failed = True
            return entries
        for key, row in payload.items():
            entry = _entry_from_row(key, row)
            if entry is not None:
                entries[key] = entry
        self._evict(entries)
        return entries

    def _evict(self, entries: dict[str, TikuEntry]) -> None:
        overflow = len(entries) - self._capacity
        if overflow <= 0:
            return
        # Oldest first. The key breaks ties so the outcome does not depend on dict
        # insertion order, which a JSON round trip does not preserve anyway.
        victims = sorted(entries.items(), key=lambda item: (item[1].updated, item[0]))
        for key, _entry in victims[:overflow]:
            del entries[key]

    def get(self, stem: str) -> str | None:
        """The remembered answer for this stem, or None.

        A blank stem is not a question: it is not counted as a miss, so encrypted cards
        (whose stem the quiz layer clears on purpose) cannot distort the hit rate into
        looking as if the cache never works.
        """
        key = normalize_stem(stem)
        if not key:
            return None
        entry = self._load().get(key)
        if entry is None:
            self._misses += 1
            return None
        self._hits += 1
        return entry.answer

    def put(self, stem: str, answer: str) -> TikuEntry | None:
        """Remember one answer; returns the stored entry, or None when nothing is stored.

        Nothing is stored for a blank key, a blank answer, or an answer longer than
        MAX_ANSWER_CHARS: a model that wrote 2 000 characters produced prose, not an
        answer, and caching it would hand that prose back as if it were verified.
        """
        key = normalize_stem(stem)
        if not isinstance(answer, str):
            raise TikuError(ERROR_TIKU_INVALID, "answer")
        value = answer.strip()
        if not key or not value or len(value) > MAX_ANSWER_CHARS:
            return None
        entries = self._load()
        entry = TikuEntry(stem=stem[:MAX_STEM_CHARS], answer=value, updated=int(self._now()))
        entries[key] = entry
        self._evict(entries)
        self._dirty = True
        if self._autosave:
            self.flush()
        return entry

    def delete(self, stem: str) -> bool:
        """Drop one entry; True when it was there."""
        key = normalize_stem(stem)
        if not key:
            return False
        entries = self._load()
        if entries.pop(key, None) is None:
            return False
        self._dirty = True
        if self._autosave:
            self.flush()
        return True

    def clear(self) -> None:
        """Empty the cache in memory; the next flush writes the empty document."""
        self._entries = {}
        self._dirty = True
        if self._autosave:
            self.flush()

    def size(self) -> int:
        return len(self._load())

    def stats(self) -> TikuStats:
        return TikuStats(
            size=self.size(),
            capacity=self._capacity,
            hits=self._hits,
            misses=self._misses,
        )

    # --- persistence -----------------------------------------------------
    def flush(self) -> None:
        """Write the cache when it changed.

        Raises TikuError(ERROR_TIKU_STORAGE_FAILED) on an I/O failure: the caller is the
        only one that can decide whether an unwritable cache aborts the paper. Reads
        never raise -- they fail closed to an empty cache instead.
        """
        if not self._dirty or self._entries is None:
            return
        payload = {
            key: {"stem": entry.stem, "answer": entry.answer, "updated": entry.updated}
            for key, entry in self._entries.items()
        }
        tmp = self._path.parent / (self._path.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with tmp.open("x", encoding="utf-8") as handle:
                json.dump(
                    payload,
                    handle,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self._path)
        except OSError as exc:
            raise TikuError(ERROR_TIKU_STORAGE_FAILED) from exc
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        self._dirty = False

    # --- lifecycle -------------------------------------------------------
    def __enter__(self) -> TikuStore:
        return self

    def __exit__(self, exc_type: Any, _exc: Any, _tb: Any) -> None:
        if exc_type is not None:
            # A failure already on its way out must not be masked by a write error, so
            # the last batch is only a best-effort attempt.
            try:
                self.flush()
            except TikuError:
                pass
            return
        self.flush()
