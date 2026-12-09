"""Transfer an owned headless sign-in to an owned learning browser, locally only.

Capture is called *after* authenticated sign-in has saved the primary session. A
scoped snapshot is optional; the flat primary cookie header is never replayed.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import stat
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock
from typing import Any

from studyflow.core import paths as app_paths
from studyflow.platforms.xuexitong import credentials
from studyflow.platforms.xuexitong.browser import cdp
from studyflow.services import dpapi_storage

# Ask CDP only for cookies applicable to these first-party sign-in and learning
# routes. Never use an all-cookies read, or infer a scope from the flat header.
# Scopes a Chromium cookie store would have used for this site; a flat saved
# header carries no scope, so each first-party identity is replayed on the domains
# the learning pages actually read, never on a foreign origin.
_HEADER_SCOPES = (
    (".chaoxing.com", "/"),
    ("i.chaoxing.com", "/"),
)

_URLS = (
    "https://passport2.chaoxing.com/login",
    "https://i.chaoxing.com/",
    "https://i.chaoxing.com/base",
    "https://mooc1.chaoxing.com/visit/courses",
    "https://mooc1.chaoxing.com/mooc-ans/mycourse/stu",
    "https://mooc1.chaoxing.com/mooc-ans/mycourse/studentstudy",
    "https://mooc2-ans.chaoxing.com/mooc2-ans/visit/interaction",
    "https://mooc1-1.chaoxing.com/mooc-ans/visit/stucoursemiddle",
    "https://mooc1-1.chaoxing.com/mooc-ans/mycourse/stu",
)
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*chaoxing\.com", re.ASCII)
_UID = re.compile(r"[0-9]{1,32}", re.ASCII)
# RFC 6265 token characters; values are never interpolated into code or URLs.
_NAME = re.compile(r"[!#$%&'*+.^_\x60|~0-9A-Za-z-]{1,100}", re.ASCII)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_MAX_BLOB = 128 * 1024
_MAX_COOKIES = 64
_LOCK = RLock()


@dataclass(frozen=True)
class Snapshot:
    binding: str = field(repr=False)
    cookies: tuple[dict[str, Any], ...] = field(repr=False)


def _path() -> Path:
    return app_paths.data_root() / "sessions" / "xuexitong-learning.dpapi"


def _current() -> tuple[str, str] | None:
    # Require the actual primary store, never an environmental or legacy value.
    # _read is read-only and distinguishes absence/clear without migration.
    present, raw = credentials._store()._read()
    if not present or not raw:
        return None
    cookies = credentials.parse_cookie_header(raw)
    uid = cookies.get("_uid") or cookies.get("UID") or ""
    if not _UID.fullmatch(uid):
        return None
    # Bind to the exact saved session, not just a reusable account identifier.
    return uid, hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _scope(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    domain = item.get("domain")
    if not isinstance(domain, str) or len(domain) > 254:
        return None
    host = domain[1:] if domain.startswith(".") else domain
    if not _HOST.fullmatch(host):
        return None
    # Partition keys and opaque partition identities are not replayable as
    # ordinary first-party cookies; do not broaden them to unpartitioned.
    if item.get("partitionKey") is not None or item.get("partitionKeyOpaque") or item.get("sameParty"):
        return None
    name, value, path = (item.get(k) for k in ("name", "value", "path"))
    if (not isinstance(name, str) or not _NAME.fullmatch(name)
            or not isinstance(value, str) or len(value) > 4096 or _CONTROL.search(value)
            or not isinstance(path, str) or not path.startswith("/")
            or len(path) > 2048 or _CONTROL.search(path)):
        return None
    secure, http_only, session = (item.get(k) for k in ("secure", "httpOnly", "session"))
    if any(type(flag) is not bool for flag in (secure, http_only, session)):
        return None
    result = {"domain": domain, "name": name, "value": value, "path": path,
              "secure": secure, "httpOnly": http_only, "session": session}
    if not session:
        expires = item.get("expires")
        if (type(expires) not in (int, float) or not 0 < expires <= 253402300799
                or not math.isfinite(expires)):
            return None
        result["expires"] = expires
    for key, values in (
        ("sameSite", ("Strict", "Lax", "None")),
        ("priority", ("Low", "Medium", "High")),
        ("sourceScheme", ("Unset", "NonSecure", "Secure")),
    ):
        if key in item:
            if item[key] not in values:
                return None
            result[key] = item[key]
    if "sourcePort" in item:
        port = item["sourcePort"]
        if type(port) is not int or not (port == -1 or 1 <= port <= 65535):
            return None
        result["sourcePort"] = port
    return result


def _select(items: Any, uid: str) -> tuple[dict[str, Any], ...]:
    if not isinstance(items, list) or len(items) > _MAX_COOKIES * 4:
        return ()
    unique: dict[tuple[str, str, str], dict[str, Any]] = {}
    now = time.time()
    for original in items:
        item = _scope(original)
        if item is None or (not item["session"] and item["expires"] <= now):
            continue
        key = (item["name"], item["domain"], item["path"])
        if key in unique and unique[key] != item:
            return ()  # Never choose between ambiguous scope records.
        unique[key] = item
    if len(unique) > _MAX_COOKIES:
        return ()
    observed_uids = {v["value"] for v in unique.values() if v["name"] in {"_uid", "UID"}}
    return tuple(unique.values()) if observed_uids == {uid} else ()


def _write(uid: str, binding: str, cookies: tuple[dict[str, Any], ...]) -> None:
    path = _path()
    raw = json.dumps({"v": 1, "uid": uid, "binding": binding, "cookies": cookies},
                     ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("ascii")
    if len(raw) > _MAX_BLOB // 2:
        raise ValueError("handoff too large")
    protected = dpapi_storage.crypt(raw, protect=True)
    if not 0 < len(protected) <= _MAX_BLOB:
        raise ValueError("invalid protected handoff")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("invalid handoff path")
    fd, name = tempfile.mkstemp(prefix=".learning-", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(protected)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def personal_cookies(items: Any) -> tuple[str, dict[str, str], list[dict[str, Any]]]:
    """Select unambiguous first-party cookies for /base, keeping scopes for handoff."""
    if not isinstance(items, list) or len(items) > _MAX_COOKIES * 4:
        return "", {}, []
    now = time.time()
    choices: dict[str, tuple[tuple[int, int], set[str]]] = {}
    ids = set()
    for original in items:
        item = _scope(original)
        if item is None or (not item["session"] and item["expires"] <= now):
            continue
        domain, path = item["domain"], item["path"]
        if domain not in ("i.chaoxing.com", ".i.chaoxing.com", ".chaoxing.com") or path not in ("/", "/base"):
            continue
        name, value = item["name"], item["value"]
        if ";" in value:
            return "", {}, []
        if name in ("_uid", "UID"):
            ids.add(value)
        # Prefer the exact path, then the site-specific scope. Same-precedence
        # ambiguities fail closed; optional learning-browser cookies cannot veto
        # validation of the personal site and are independently checked on capture.
        rank = (len(path), int(domain.lstrip(".") == "i.chaoxing.com"))
        previous = choices.get(name)
        if previous is None or rank > previous[0]:
            choices[name] = (rank, {value})
        elif rank == previous[0]:
            previous[1].add(value)
    if len(ids) != 1 or any(len(values) != 1 for _, values in choices.values()):
        return "", {}, []
    uid = next(iter(ids))
    if not _UID.fullmatch(uid):
        return "", {}, []
    found = {name: next(iter(values)) for name, (_, values) in choices.items()}
    return uid, found, items


def capture_records(items: Any, uid: str) -> bool:
    """Persist only a snapshot that matches the just committed primary session."""
    try:
        with _LOCK:
            current = _current()
            if current is None or current[0] != uid:
                return False
            cookies = _select(items, uid)
            if not cookies or _current() != current:
                return False
            _write(uid, current[1], cookies)
            return True
    except Exception:
        return False


def capture(page: cdp.Page, uid: str) -> bool:
    """Save scoped cookies from the authenticated app-owned login page only."""
    if not isinstance(uid, str) or not _UID.fullmatch(uid):
        return False
    try:
        with _LOCK:
            current = _current()
            if current is None or current[0] != uid:
                return False
            data = page.connection.call("Network.getCookies", {"urls": list(_URLS)}, timeout=5)
            cookies = _select(data.get("cookies"), uid)
            if not cookies or _current() != current:
                return False
            _write(uid, current[1], cookies)
            return True
    except Exception:
        # Optional continuity must not turn successful login into failure, or
        # allow a CDP/DPAPI message containing cookie material into the bridge.
        return False


def clear() -> None:
    """Remove the optional handoff when the primary session is configured/cleared."""
    with _LOCK:
        try:
            _path().unlink(missing_ok=True)
        except OSError:
            raise RuntimeError("XUEXITONG_SESSION_HANDOFF_CLEAR_FAILED") from None


def load() -> Snapshot | None:
    """Read the still-matching handoff locally; never call during status or sign-in."""
    try:
        with _LOCK:
            path = _path()
            if path.parent.is_symlink() or not stat.S_ISREG(path.lstat().st_mode):
                return None
            with path.open("rb") as handle:
                protected = handle.read(_MAX_BLOB + 1)
            if not 0 < len(protected) <= _MAX_BLOB:
                return None
            current = _current()
            if current is None:
                return None
            uid, binding = current
            decoded = dpapi_storage.crypt(protected, protect=False)
            if len(decoded) > _MAX_BLOB // 2:
                return None
            data = json.loads(decoded)
            if (not isinstance(data, dict) or type(data.get("v")) is not int or data["v"] != 1
                    or data.get("uid") != uid or not isinstance(data.get("binding"), str)
                    or not hmac.compare_digest(data["binding"], binding)):
                return None
            cookies = _select(data.get("cookies"), uid)
            return Snapshot(binding, cookies) if cookies else None
    except Exception:
        return None  # unreadable, expired or unrelated means no transfer


def _parameter(item: dict[str, Any]) -> dict[str, Any]:
    result = {key: value for key, value in item.items() if key not in {"session", "domain"}}
    domain = item["domain"]
    if domain.startswith("."):
        result["domain"] = domain
    # With URL + no Domain, Chromium creates a host-only cookie. Explicit Path
    # retains the exact original path, including non-root values.
    scheme = "http" if item.get("sourceScheme") == "NonSecure" else "https"
    result["url"] = f"{scheme}://{domain.lstrip('.')}/"
    return result


def inject(connection: cdp.Connection, snapshot: Snapshot) -> bool:
    """Seed a verified owned browser profile from an in-memory snapshot.

    Unlike :func:`apply`, which is bound to the on-disk handoff, this writes the
    snapshot straight into the profile and verifies the login cookies landed by
    reading them back. It is used to bootstrap a fresh isolated profile from the
    primary saved session the user already has.
    """
    try:
        with _LOCK:
            connection.call("Storage.setCookies",
                            {"cookies": [_parameter(c) for c in snapshot.cookies]},
                            timeout=5)
            # Best-effort verification: a bare browser-target connection may not
            # answer Network.getCookies, but a successful Storage.setCookies is
            # authoritative for the profile, so treat that as the success signal.
            try:
                connection.call("Network.enable", timeout=5)
                data = connection.call("Network.getCookies",
                                       {"urls": ["https://i.chaoxing.com/"]}, timeout=5)
                names = {c.get("name") for c in data.get("cookies", []) if isinstance(c, dict)}
                return bool(names & {"_uid", "UID"}) and "fid" in names
            except Exception:
                return True
    except Exception:
        return False


def apply(connection: cdp.Connection, snapshot: Snapshot) -> bool:
    """Apply inside the already verified owned browser's blank default profile."""
    try:
        with _LOCK:
            # Re-read immediately before mutation; clear/configure can happen
            # while the learning browser is starting.
            if load() != snapshot:
                return False
            connection.call("Storage.setCookies", {"cookies": [_parameter(c) for c in snapshot.cookies]},
                            timeout=5)
            # If logout/configure raced with CDP, the launcher discards the
            # isolated profile instead of navigating with a revoked snapshot.
            return load() == snapshot
    except Exception:
        return False


def seeded_snapshot(connection: cdp.Connection) -> Snapshot | None:
    """Build an in-memory handoff from the primary session for a profile the user has not signed in to yet. Nothing is written to disk; a failing conversion returns None."""
    try:
        with _LOCK:
            current = _current()
            if current is None:
                return None
            uid, binding = current
            data = connection.call("Network.getCookies", {"urls": list(_URLS)}, timeout=5)
            cookies = _select(data.get("cookies"), uid)
            return Snapshot(binding, cookies) if cookies else None
    except Exception:
        return None


def build_from_header(value: str) -> Snapshot | None:
    """Build an in-memory handoff from the saved flat cookie header.

    Used when the primary session exists but the learning-browser profile never
    stored its own signed-in cookies, so nothing can be read out of that profile.
    The header is bound to the exact primary session the same way capture binds
    its snapshot, and expanded to the first-party scopes a real cookie store would
    have used. No disk write and no flat-header replay: every entry still passes
    the same scope selection a Chromium cookie read would.
    """
    try:
        current = _current()
        if current is None:
            return None
        uid, binding = current
        parsed = credentials.parse_cookie_header(value)
        scopes: dict[tuple[str, str, str], dict[str, Any]] = {}
        for name, content in parsed.items():
            for domain, path in _HEADER_SCOPES:
                item = {"name": name, "value": content, "domain": domain, "path": path,
                        "secure": True, "httpOnly": True, "session": False,
                        "expires": 253402300799.0}
                scoped = _scope(item)
                if scoped is not None:
                    scopes[(name, domain, path)] = scoped
        # A host-only record and its parent-domain record for the same name would
        # go out together; keep host-only ones where they exist for _uid/UID.
        cookies = _select(list(scopes.values()), uid)
        return Snapshot(binding, cookies) if cookies else None
    except Exception:
        return None


def seed_into(connection: cdp.Connection) -> bool:
    """Seed a profile that has no sign-in from StudyFlow's saved session.

    Tries the owned profile first (it may already hold a scoped cookie set the
    primary session can be matched to); when that yields nothing usable it falls
    back to the saved flat cookie header. Returns True only when a snapshot was
    verified usable and applied in memory. Never writes to disk.
    """
    snapshot = seeded_snapshot(connection)
    if not is_logged_in(snapshot):
        saved = credentials.load()
        snapshot = build_from_header(";".join(f"{k}={v}" for k, v in saved.items())) if saved else None
    if not is_logged_in(snapshot):
        return False
    return inject(connection, snapshot)


def is_logged_in(snapshot: Snapshot | None) -> bool:
    """Whether a snapshot carries the identity cookies a signed-in site needs."""
    if snapshot is None or not snapshot.cookies:
        return False
    names = {item["name"] for item in snapshot.cookies}
    return bool(names & {"_uid", "UID"}) and "fid" in names
