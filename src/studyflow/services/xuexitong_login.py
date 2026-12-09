"""Sign in with the platform's own form and persist the resulting session.

The password is only ever held in memory for one attempt. What gets stored is
either the encrypted session cookie alone, or (when the user asks) the phone and
password in the same Windows-protected store, so the next launch can sign in
without asking again.
"""
from __future__ import annotations

import atexit
import contextlib
import json
import os
import re
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from studyflow.core import paths as app_paths
from studyflow.platforms.xuexitong import credentials as xuexitong_credentials
from studyflow.platforms.xuexitong.browser import cdp as browser_cdp
from studyflow.platforms.xuexitong.browser import login_browser
from studyflow.platforms.xuexitong.browser import login as browser_login
from studyflow.platforms.xuexitong.browser import qrlogin, session_handoff
from studyflow.services.session_storage import SessionStore

ERROR_LOGIN_BUSY = "XUEXITONG_LOGIN_BUSY"
ERROR_LOGIN_NO_SESSION = "XUEXITONG_LOGIN_NO_SESSION"
ERROR_STORAGE = "XUEXITONG_CREDENTIAL_STORAGE_FAILED"
ERROR_INVALID = "INVALID_XUEXITONG_LOGIN"

COOKIE_DOMAIN = "chaoxing.com"
REMEMBER_SERVICE = "StudyFlow.Xuexitong"
REMEMBER_ACCOUNT = "local-login"
PROFILE_ACCOUNT = "local-profile"
_REMEMBER_LIMIT = 4096
_PROFILE_LIMIT = 1024
_NAME_LIMIT = 40
_AVATAR_LIMIT = 512

_LOCK = threading.Lock()
_QR_LOCK = threading.Lock()
_QR_TTL = 180.0


@dataclass
class _QrAttempt:
    attempt_id: str
    runtime: login_browser.LoginBrowser
    target_id: str
    expires: float
    timer: threading.Timer


_qr_attempt: _QrAttempt | None = None
_EMPTY_PROFILE = {"name": "", "avatar": ""}


def _remember_store() -> SessionStore:
    return SessionStore("xuexitong", REMEMBER_SERVICE, REMEMBER_ACCOUNT)


def _parse_remembered(value: str) -> str:
    """Validate the stored payload; anything unexpected is treated as absent."""
    if not isinstance(value, str) or not 1 <= len(value) <= _REMEMBER_LIMIT:
        raise ValueError(ERROR_INVALID)
    payload = json.loads(value)
    if not isinstance(payload, dict):
        raise ValueError(ERROR_INVALID)
    phone = payload.get("phone")
    password = payload.get("password")
    if not isinstance(phone, str) or not isinstance(password, str):
        raise ValueError(ERROR_INVALID)
    if browser_login.validate_username(phone) != phone:
        raise ValueError(ERROR_INVALID)
    if browser_login.validate_password(password) != password:
        raise ValueError(ERROR_INVALID)
    return value


def mask_account(value: str) -> str:
    text = value.strip()
    if len(text) <= 4:
        return "*" * len(text)
    if len(text) <= 7:
        return text[:1] + "*" * (len(text) - 2) + text[-1:]
    return text[:3] + "*" * (len(text) - 7) + text[-4:]


def remembered_login() -> dict[str, str] | None:
    """Return the saved phone and password, or None when nothing is stored."""
    try:
        raw = _remember_store().load(validate=_parse_remembered)
    except Exception:  # noqa: BLE001 - a missing or unreadable store means "not saved"
        return None
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    phone, password = payload.get("phone"), payload.get("password")
    if not isinstance(phone, str) or not isinstance(password, str):
        return None
    return {"phone": phone, "password": password}


def save_remembered(phone: str, password: str) -> None:
    payload = json.dumps({"phone": phone, "password": password}, ensure_ascii=False)
    _parse_remembered(payload)
    try:
        _remember_store().save(payload)
    except Exception as exc:  # noqa: BLE001 - storage failure must be reported, not swallowed
        raise browser_login.LoginError(ERROR_STORAGE) from exc


def forget_remembered() -> None:
    try:
        _remember_store().clear()
    except Exception:  # noqa: BLE001 - clearing an absent store is fine
        return


class _JsonStore:
    """One small UTF-8 JSON file: atomic write, tolerant read, same shape as SessionStore.

    Used for the non-secret caches. SessionStore encrypts and keys by platform, which is
    right for a cookie and wrong for a portrait: two accounts shared one file.
    """

    def __init__(self, path: Path, *, validate: Any = None) -> None:
        self.path = path
        self._validate = validate

    def save(self, value: str) -> None:
        if not isinstance(value, str) or not value:
            raise ValueError("INVALID_SESSION")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                         prefix=self.path.name + ".", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            try:
                handle.write(value)
                handle.close()
                os.replace(temporary, self.path)
            finally:
                handle.close()
                temporary.unlink(missing_ok=True)

    def load(self, *, validate: Any = None) -> str | None:
        check = validate or self._validate
        try:
            raw = self.path.read_text(encoding="utf-8")
        except (FileNotFoundError, OSError):
            return None
        if check is not None:
            try:
                check(raw)
            except (ValueError, TypeError, KeyError):
                return None
        return raw

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            return


def _profile_path() -> Path:
    """The portrait cache lives in its own file, NOT in the DPAPI session store.

    SessionStore keys its file by platform alone, so a profile written through it
    overwrote the session cookie of the same platform -- a refresh of the header name
    silently signed the user out. The name and portrait are not secrets (the URL is
    public and the name is on screen), so a small JSON file is the honest home.
    """
    return app_paths.data_root() / "xuexitong-profile.json"


def _profile_store() -> Any:
    """A tiny write-through store with the same save/load/clear shape as SessionStore."""
    return _JsonStore(_profile_path(), validate=_parse_profile)


def _parse_profile(value: str) -> str:
    """Validate identity binding as well as the display fields."""
    if not isinstance(value, str) or not 1 <= len(value) <= _PROFILE_LIMIT:
        raise ValueError(ERROR_INVALID)
    payload = json.loads(value)
    if not isinstance(payload, dict):
        raise ValueError(ERROR_INVALID)
    uid, name, avatar = (payload.get(key) for key in ("uid", "name", "avatar"))
    if not isinstance(uid, str) or not re.fullmatch(r"[0-9]{1,32}", uid):
        raise ValueError(ERROR_INVALID)
    if not isinstance(name, str) or len(name) > _NAME_LIMIT:
        raise ValueError(ERROR_INVALID)
    if not isinstance(avatar, str) or len(avatar) > _AVATAR_LIMIT:
        raise ValueError(ERROR_INVALID)
    if avatar and browser_login.profile_portrait(avatar) != (uid, avatar):
        raise ValueError(ERROR_INVALID)
    return value


def load_profile(uid: str) -> dict[str, str]:
    """Never show an unbound legacy cache or a different account's profile."""
    if not uid:
        return _EMPTY_PROFILE.copy()
    try:
        raw = _profile_store().load(validate=_parse_profile)
        payload = json.loads(raw) if raw else {}
    except (OSError, ValueError, TypeError):
        return _EMPTY_PROFILE.copy()
    if payload.get("uid") != uid:
        return _EMPTY_PROFILE.copy()
    return {key: payload[key] for key in _EMPTY_PROFILE}


def save_profile(uid: str, name: str, avatar: str) -> None:
    """Persist only verified data, preserving missing fields for the same UID."""
    previous = load_profile(uid)
    profile = {"uid": uid, "name": name.strip()[:_NAME_LIMIT] or previous["name"],
               "avatar": avatar or previous["avatar"]}
    try:
        _profile_store().save(_parse_profile(json.dumps(profile, ensure_ascii=False)))
    except (OSError, ValueError, TypeError):
        pass  # This cache must not fail a sign-in.


def forget_profile() -> None:
    try:
        _profile_store().clear()
    except OSError:
        pass


def _session() -> dict[str, str]:
    try:
        return xuexitong_credentials.load() or {}
    except Exception:  # noqa: BLE001 - an unreadable store is reported as no session
        return {}


def _uid(cookies: dict[str, str]) -> str:
    uid = cookies.get("_uid") or cookies.get("UID") or ""
    return uid if re.fullmatch(r"[0-9]{1,32}", uid) else ""


def account_payload() -> dict[str, Any]:
    """Public settings view, scoped to the currently persisted session."""
    saved = remembered_login()
    uid = _uid(_session())
    profile = load_profile(uid)
    return {
        "remembered": saved is not None,
        "phone": mask_account(saved["phone"]) if saved else "",
        "connected": bool(uid),
        "uid": uid,
        "display_name": profile["name"],
        "avatar_url": profile["avatar"],
    }


def _refresh_profile(cookies: dict[str, str]) -> dict[str, str]:
    uid = _uid(cookies)
    if not uid or _session() != cookies:
        return _EMPTY_PROFILE.copy()
    fresh = browser_login.fetch_profile(cookies, uid)
    if _session() != cookies:
        return _EMPTY_PROFILE.copy()
    if fresh.get("name") or fresh.get("avatar"):
        save_profile(uid, fresh.get("name", ""), fresh.get("avatar", ""))
    return {key: fresh.get(key) or value for key, value in load_profile(uid).items()}


def _cookies(page: browser_cdp.Page) -> dict[str, str]:
    # Do not collect cookies unrelated to the first-party sign-in or course surfaces.
    urls = [browser_login.LOGIN_URL, browser_login.PROFILE_URL,
            "https://mooc2-ans.chaoxing.com/mooc2-ans/visit/interaction",
            "https://mooc1.chaoxing.com/mooc-ans/mycourse/studentstudy",
            "https://mooc1.chaoxing.com/visit/courses"]
    payload = page.connection.call("Network.getCookies", {"urls": urls}, timeout=15)
    collected: dict[str, str] = {}
    items = payload.get("cookies") if isinstance(payload, dict) else None
    for item in items or []:
        if not isinstance(item, dict):
            continue
        domain = str(item.get("domain") or "")
        name = str(item.get("name") or "")
        value = str(item.get("value") or "")
        domain = domain.lower().lstrip(".")
        if not (domain == COOKIE_DOMAIN or domain.endswith("." + COOKIE_DOMAIN)) or not name or not value:
            continue
        if len(name) > 100 or len(value) > 4096:
            continue
        collected[name] = value
    return collected


def _login_target(port: int) -> str:
    targets = browser_cdp.page_targets(port)
    if len(targets) != 1 or targets[0].url != "about:blank":
        raise browser_cdp.CDPError(browser_cdp.ERROR_UNAVAILABLE, "isolated login target unavailable")
    return targets[0].target_id


@contextlib.contextmanager
def _target_page(port: int, target_id: str) -> Iterator[browser_cdp.Page]:
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        target = next((item for item in browser_cdp.page_targets(port) if item.target_id == target_id), None)
        if target:
            with browser_cdp.Connection(target.websocket_url, timeout=60) as connection:
                yield browser_cdp.Page(connection)
            return
        time.sleep(0.1)
    raise browser_cdp.CDPError(browser_cdp.ERROR_UNAVAILABLE, "sign-in target is closed")


@contextlib.contextmanager
def _page() -> Iterator[browser_cdp.Page]:
    """Run phone login in a fresh browser without opening a visible window."""
    runtime = login_browser.start()
    try:
        with _target_page(runtime.port, _login_target(runtime.port)) as page:
            yield page
    finally:
        runtime.close()


def _reset_running_work() -> None:
    """A new sign-in must not inherit the previous account's in-flight tasks."""
    try:
        from studyflow.services import xuexitong_heartbeat_bridge
    except Exception:  # noqa: BLE001 - the bridge is optional at import time
        return
    try:
        xuexitong_heartbeat_bridge.reset_for_credentials_change()
    except Exception:  # noqa: BLE001 - a stopped run is not a login failure
        return


def _refreshed_account(cookies: dict[str, str]) -> dict[str, Any]:
    profile = _refresh_profile(cookies)
    account = account_payload()
    if account["uid"] and account["uid"] == _uid(cookies):
        account["display_name"] = profile["name"] or account["display_name"]
        account["avatar_url"] = profile["avatar"] or account["avatar_url"]
    return account


def profile_payload(*, refresh: bool = False,
                    port: int = browser_cdp.DEFAULT_PORT) -> dict[str, Any]:
    """Read through to the authenticated personal page, not an automation tab."""
    return _refreshed_account(_session()) if refresh else account_payload()


def _save_session(cookies: dict[str, str]) -> None:
    header = "; ".join(f"{name}={value}" for name, value in cookies.items())
    try:
        xuexitong_credentials.save(header)
    except Exception as exc:  # noqa: BLE001 - report a short error without the cookie
        raise browser_login.LoginError(ERROR_STORAGE) from exc


def accept_native_session(items: Any, *, view: Any = None) -> dict[str, Any]:
    """Verify then keep a session obtained by the official, app-owned WebView."""
    uid, cookies, scoped = session_handoff.personal_cookies(items)
    if not uid:
        raise browser_login.LoginError("XUEXITONG_NATIVE_COOKIES_UNAVAILABLE")
    # The live WebView does not prove that the exported session works. Verify
    # the exported session itself; the visible profile only supplies display fields.
    profile = browser_login.fetch_profile(cookies, uid)
    if not profile:
        raise browser_login.LoginError("XUEXITONG_NATIVE_VERIFY_FAILED")
    visible = browser_login.verified_profile_view(view, uid)
    profile = {field: profile.get(field) or visible.get(field, "") for field in ("name", "avatar")}
    cancel_pending_qr()
    with _LOCK:
        from studyflow.services import xuexitong_heartbeat_bridge

        if not xuexitong_heartbeat_bridge.reset_for_credentials_change():
            raise browser_login.LoginError("XUEXITONG_TASK_STOP_TIMEOUT")
        _save_session(cookies)
        session_handoff.capture_records(scoped, uid)
        if profile.get("name") or profile.get("avatar"):
            save_profile(uid, profile["name"], profile["avatar"])
        return account_payload()


def valid_attempt_id(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) is not None


def _close_qr_locked() -> bool:
    global _qr_attempt
    attempt, _qr_attempt = _qr_attempt, None
    if attempt is None:
        return False
    attempt.timer.cancel()
    attempt.runtime.close()
    return True


def cancel_pending_qr() -> None:
    """Discard any pending attempt when switching login methods or exiting."""
    with _QR_LOCK:
        _close_qr_locked()


atexit.register(cancel_pending_qr)


def qr_cancel(attempt_id: str) -> dict[str, bool]:
    with _QR_LOCK:
        return {"cancelled": bool(_qr_attempt and _qr_attempt.attempt_id == attempt_id
                                  and _close_qr_locked())}


def qr_start() -> dict[str, Any]:
    """Return a QR image and retain its exact hidden browser until the attempt ends."""
    global _qr_attempt
    with _QR_LOCK:
        _close_qr_locked()
        runtime = login_browser.start()
        try:
            target_id = _login_target(runtime.port)
            with _target_page(runtime.port, target_id) as page:
                qrlogin.open_qr_tab(page)
                image = qrlogin.qr_png(page)
            attempt_id = uuid.uuid4().hex
            timer = threading.Timer(_QR_TTL, qr_cancel, (attempt_id,))
            timer.daemon = True
            _qr_attempt = _QrAttempt(attempt_id, runtime, target_id, time.monotonic() + _QR_TTL, timer)
            timer.start()
        except BaseException:
            _qr_attempt = None
            runtime.close()
            raise
    return {"state": "pending", "image": image, "attempt_id": attempt_id}


def qr_poll(attempt_id: str) -> dict[str, Any]:
    """Poll only the requested login attempt, even after its redirect."""
    expired = {"state": "expired", "image": "", "attempt_id": attempt_id}
    with _QR_LOCK:
        attempt = _qr_attempt
        if attempt is None or attempt_id != attempt.attempt_id:
            return expired
        if time.monotonic() >= attempt.expires:
            _close_qr_locked()
            return expired
        pending = False
        confirmed = False
        try:
            with _target_page(attempt.runtime.port, attempt.target_id) as page:
                if browser_login.is_signed_in_url(page.url()):
                    cookies = _cookies(page)
                    if _uid(cookies):
                        with _LOCK:
                            _save_session(cookies)
                            session_handoff.capture(page, _uid(cookies))
                            _reset_running_work()
                        confirmed = True
                else:
                    image = qrlogin.qr_png(page, settle=1.5)
                    pending = True
                    return {"state": "pending", "image": image, "attempt_id": attempt_id}
        except browser_cdp.CDPError:
            return expired
        finally:
            if not pending:
                _close_qr_locked()
    if confirmed:
        return {"state": "confirmed", "image": "", "attempt_id": attempt_id,
                "account": _refreshed_account(cookies)}
    return expired


def sign_in(phone: Any, password: Any, *, remember: bool = False,
            force: bool = False) -> dict[str, Any]:
    """Sign in through the platform form, save the cookie, and report the account."""
    account = browser_login.validate_username(phone)
    secret = browser_login.validate_password(password)
    cancel_pending_qr()
    if not _LOCK.acquire(blocking=False):
        raise browser_login.LoginError(ERROR_LOGIN_BUSY)
    try:
        with _page() as page:
            result = browser_login.login(page, account, secret, force=bool(force))
            cookies = _cookies(page)
            uid = _uid(cookies)
            if not uid:
                raise browser_login.LoginError(ERROR_LOGIN_NO_SESSION)
            _save_session(cookies)
            session_handoff.capture(page, uid)
        if remember:
            save_remembered(account, secret)
        _reset_running_work()
        profile = _refresh_profile(cookies)
        return {
            "connected": True,
            "already": bool(result.get("already")),
            "account": mask_account(account),
            "display_name": profile["name"],
            "avatar_url": profile["avatar"],
            "uid": uid,
            "remembered": bool(remember),
        }
    finally:
        _LOCK.release()


def sign_in_saved() -> dict[str, Any]:
    """Sign in again with the remembered phone and password."""
    saved = remembered_login()
    if saved is None:
        raise browser_login.LoginError(ERROR_INVALID)
    return sign_in(saved["phone"], saved["password"], remember=True)
