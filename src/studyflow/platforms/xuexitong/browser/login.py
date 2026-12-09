"""Sign in to Xuexitong with a phone number and password.

Ported from the reference engine's chaoxing login. The platform's sign-in page
silently discards values that look autofilled, so the form is filled through the
page's own input events and every value is read back before submission. Nothing
here writes the password to disk or to a log: the caller decides what to keep.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

from studyflow.platforms.xuexitong.browser import cdp

HOME_URL = "https://i.chaoxing.com/"
PROFILE_URL = "https://i.chaoxing.com/base?ws=1"
_MAX_PROFILE_BYTES = 1024 * 1024
_PORTRAIT_PATH = re.compile(r"/p/([0-9]{1,32})(?:_[0-9]+)?(?:\.(?:png|jpe?g|webp))?", re.I)
LOGIN_URL = "https://passport2.chaoxing.com/login?fid=&refer=https%3A%2F%2Fi.chaoxing.com%2F"

ERROR_LOGIN_REJECTED = "XUEXITONG_LOGIN_REJECTED"
ERROR_LOGIN_CAPTCHA = "XUEXITONG_LOGIN_CAPTCHA_REQUIRED"
ERROR_LOGIN_PAGE = "XUEXITONG_LOGIN_PAGE_UNAVAILABLE"
ERROR_LOGIN_FORM = "XUEXITONG_LOGIN_FORM_UNAVAILABLE"
ERROR_LOGIN_INPUT = "XUEXITONG_LOGIN_INPUT_REJECTED"

MIN_USERNAME = 5
MAX_USERNAME = 64
MAX_PASSWORD = 128
SUBMIT_TIMEOUT = 25.0

_FILL_JS = """(function(){
  const el = document.querySelector(%s);
  if (!el) { return false; }
  const proto = el instanceof HTMLTextAreaElement
    ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, 'value');
  if (setter && setter.set) { setter.set.call(el, %s); } else { el.value = %s; }
  el.dispatchEvent(new Event('input', {bubbles: true}));
  el.dispatchEvent(new Event('change', {bubbles: true}));
  el.dispatchEvent(new Event('blur', {bubbles: true}));
  return String(el.value || '') === %s;
})()"""

_READ_JS = """(function(){
  const read = function(selector){
    const el = document.querySelector(selector);
    return el ? String(el.value || '').trim() : '';
  };
  return {
    phone: read('#phone'),
    pwd: read('#pwd'),
    url: location.href,
    hasPhone: !!document.querySelector('#phone'),
    captcha: Array.from(document.querySelectorAll('#captcha, [class*="captcha" i], [id*="captcha" i]'))
      .some(el => el.getClientRects().length > 0 && getComputedStyle(el).visibility === 'visible')
  };
})()"""

_AGREE_JS = """(function(){
  const box = document.querySelector('.check-input, .checkbox, [class*="check-input"]');
  if (!box) { return 'absent'; }
  const state = String(box.className || '') + ' ' + String(box.getAttribute('aria-checked') || '');
  if (/checked|active|selected|true/.test(state)) { return 'on'; }
  box.click();
  return 'clicked';
})()"""

_TIP_JS = """(function(){
  const el = document.querySelector('[class*="tip" i], [class*="error" i], [class*="msg" i]');
  return el ? String(el.innerText || '').trim().slice(0, 60) : '';
})()"""

_ACCOUNT_JS = """(function(){
  const selectors = ['#headerUserName', '.userName', '[class*="userName"]', '.user-name',
                     '.user-info .name', '[class*="userInfo"] [class*="name"]'];
  for (const selector of selectors) {
    const el = document.querySelector(selector);
    const text = el ? String(el.innerText || el.textContent || '').trim() : '';
    if (text) { return text.slice(0, 40); }
  }
  return '';
})()"""

class LoginError(Exception):
    """Public sign-in failure; the detail is short and never carries a password."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def validate_username(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("INVALID_XUEXITONG_LOGIN")
    text = value.strip()
    if not MIN_USERNAME <= len(text) <= MAX_USERNAME:
        raise ValueError("INVALID_XUEXITONG_LOGIN")
    if any(char in text for char in ("\r", "\n", "\x00")):
        raise ValueError("INVALID_XUEXITONG_LOGIN")
    return text


def validate_password(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("INVALID_XUEXITONG_LOGIN")
    if not 1 <= len(value) <= MAX_PASSWORD:
        raise ValueError("INVALID_XUEXITONG_LOGIN")
    if any(char in value for char in ("\r", "\n", "\x00")):
        raise ValueError("INVALID_XUEXITONG_LOGIN")
    return value


def is_login_url(url: Any) -> bool:
    """True while the page still asks for credentials."""
    text = url if isinstance(url, str) else ""
    lower = text.lower()
    return "passport2.chaoxing.com" in lower or "/login" in lower or "passport.chaoxing" in lower


def _fill(page: cdp.Page, selector: str, value: str) -> bool:
    literal = json.dumps(value)
    script = _FILL_JS % (json.dumps(selector), literal, literal, literal)
    try:
        return bool(page.evaluate(script))
    except cdp.CDPError:
        return False


def _read_form(page: cdp.Page) -> dict[str, Any]:
    try:
        value = page.evaluate(_READ_JS)
    except cdp.CDPError:
        return {}
    return value if isinstance(value, dict) else {}


def _fill_pair(page: cdp.Page, username: str, password: str) -> bool:
    """Fill and verify both fields; the page may clear them after each attempt."""
    for attempt in range(3):
        if attempt:
            time.sleep(0.6)
        _fill(page, "#phone", username)
        _fill(page, "#pwd", password)
        values = _read_form(page)
        if values.get("phone") and values.get("pwd"):
            return True
    return False


def _agree_terms(page: cdp.Page) -> str:
    try:
        state = page.evaluate(_AGREE_JS)
    except cdp.CDPError:
        return "unknown"
    if state == "clicked":
        time.sleep(0.5)
    return str(state or "unknown")


def _submit(page: cdp.Page) -> bool:
    for selector in (".btn-big-blue", "#loginBtn", "input[type=submit]", "button[type=submit]"):
        try:
            if page.click_selector(selector):
                return True
        except cdp.CDPError:
            continue
    return False


def _error_tip(page: cdp.Page) -> str:
    try:
        text = page.evaluate(_TIP_JS)
    except cdp.CDPError:
        return ""
    return str(text or "")[:60]


def current_account(page: cdp.Page) -> str:
    """The signed-in display name, or "" when the page does not show one."""
    try:
        value = page.evaluate(_ACCOUNT_JS)
    except cdp.CDPError:
        return ""
    return str(value or "")[:40]


def is_signed_in_url(url: Any) -> bool:
    """Require a first-party HTTPS destination, not merely a URL off Passport."""
    try:
        destination = urlsplit(url if isinstance(url, str) else "")
        host = destination.hostname or ""
        return (destination.scheme == "https" and destination.username is None
                and destination.port in (None, 443)
                and (host == "chaoxing.com" or host.endswith(".chaoxing.com"))
                and not host.startswith("passport") and not is_login_url(url))
    except ValueError:
        return False


def profile_portrait(value: Any) -> tuple[str, str]:
    """Normalize the personal-space portrait without propagating query data."""
    text = value.strip() if isinstance(value, str) else ""
    try:
        url = urlsplit("https:" + text if text.startswith("//") else text)
        if url.scheme not in ("http", "https") or url.netloc.lower() != "photo.chaoxing.com":
            return "", ""
        match = _PORTRAIT_PATH.fullmatch(url.path)
    except ValueError:
        return "", ""
    return (match[1], "https://photo.chaoxing.com" + url.path) if match else ("", "")


def _parse_profile_html(body: bytes, uid: str) -> dict[str, str]:
    """Read self-profile fields only when the page corroborates the expected UID."""
    document = BeautifulSoup(body.decode("utf-8", errors="replace"), "html.parser")
    if document.select_one("#phone, #pwd, form[action*='passport2.chaoxing.com']"):
        return {}
    explicit_ids = {
        str(node.get("value") or "").strip()
        for node in document.select('input[type="hidden"][name="_uid"], input[type="hidden"][id="puid"]')
        if node.get("value")
    }
    if explicit_ids - {uid}:
        return {}

    avatar = ""
    for selector in ("img.head-img", "img.icon-head", "#headerUserHead img", ".user-head img", ".user-photo img"):
        for node in document.select(selector):
            for attr in ("data-original", "data-src", "src"):
                portrait_uid, url = profile_portrait(node.get(attr))
                if portrait_uid and portrait_uid != uid:
                    return {}
                if url and not avatar:
                    avatar = url
    if not (avatar or uid in explicit_ids):
        return {}

    for selector in ("#headerUserName", "#nickname", ".nickname", ".nick-name", ".nickName",
                     ".personal-name", ".personalName", ".head-name", ".user-name", ".userName",
                     ".user-info .name", ".userInfo .name", ".personal-info .name"):
        for node in document.select(selector):
            if node.has_attr("hidden") or node.get("aria-hidden") == "true":
                continue
            text = " ".join((node.get_text(" ", strip=True) or str(node.get("title") or "")).split())
            if text and text not in {"登录", "未登录", "请登录", "个人空间"}:
                return {"name": text[:40], "avatar": avatar}
    return {"name": "", "avatar": avatar}


def verified_profile_view(view: Any, uid: str) -> dict[str, str]:
    """A bounded DOM projection from the application-owned official personal page."""
    if not isinstance(view, dict) or not re.fullmatch(r"[0-9]{1,32}", uid):
        return {}
    url, body = view.get("url"), view.get("html")
    if not isinstance(url, str) or len(url) > 2048 or not isinstance(body, str) or len(body) > 16384:
        return {}
    try:
        page = urlsplit(url)
        if (page.scheme != "https" or page.hostname != "i.chaoxing.com" or page.port not in (None, 443)
                or page.username is not None or page.path not in ("/", "/base", "/space/index")):
            return {}
    except ValueError:
        return {}
    return _parse_profile_html(body.encode("utf-8"), uid)


def fetch_profile(cookies: dict[str, str], uid: str) -> dict[str, str]:
    """Read the saved session at the HTTPS personal space, without using a browser tab."""
    if not uid or uid != (cookies.get("_uid") or cookies.get("UID")):
        return {}
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.get(PROFILE_URL, cookies=cookies, allow_redirects=False, stream=True,
                             headers={"Accept": "text/html", "User-Agent": "Mozilla/5.0"},
                             timeout=(4, 6)) as response:
                if response.status_code != 200:
                    return {}
                body = bytearray()
                for chunk in response.iter_content(chunk_size=16384):
                    body.extend(chunk)
                    if len(body) > _MAX_PROFILE_BYTES:
                        return {}
        return _parse_profile_html(bytes(body), uid)
    except requests.RequestException:
        return {}


def clear_session(page: cdp.Page) -> None:
    """Drop every cookie in the automation profile (used when switching accounts)."""
    try:
        page.connection.call("Network.clearBrowserCookies", timeout=10)
    except cdp.CDPError:
        pass


def login(page: cdp.Page, username: Any, password: Any, *,
          force: bool = False, timeout: float = 45.0) -> dict[str, Any]:
    """Sign in and return {"ok": bool, "already": bool, "account": str}.

    Raises LoginError with a short code when the platform refuses the attempt.
    """
    account = validate_username(username)
    secret = validate_password(password)
    if force:
        clear_session(page)
    page.navigate(HOME_URL if not force else LOGIN_URL, wait=False, timeout=timeout)
    if not page.wait_for("document.readyState === 'complete'", timeout=timeout):
        raise LoginError(ERROR_LOGIN_PAGE)
    time.sleep(2.5)

    if is_signed_in_url(page.url()):
        # An existing session keeps its identity even when another account was
        # asked for, so a switch has to drop the cookies and start over.
        if force:
            clear_session(page)
            page.navigate(LOGIN_URL, wait=True, timeout=timeout)
            time.sleep(2.0)
        if is_signed_in_url(page.url()):
            return {"ok": True, "already": True, "account": current_account(page)}

    if not page.wait_for("!!document.querySelector('#phone')", timeout=15.0):
        raise LoginError(ERROR_LOGIN_PAGE)

    if not _fill_pair(page, account, secret):
        raise LoginError(ERROR_LOGIN_INPUT)
    _agree_terms(page)
    if not _submit(page):
        raise LoginError(ERROR_LOGIN_FORM)

    deadline = time.monotonic() + SUBMIT_TIMEOUT
    while time.monotonic() < deadline:
        if is_signed_in_url(page.url()):
            return {"ok": True, "already": False, "account": current_account(page)}
        time.sleep(1.0)

    tip = _error_tip(page)
    captcha = bool(_read_form(page).get("captcha"))
    if captcha:
        raise LoginError(ERROR_LOGIN_CAPTCHA, "captcha")
    raise LoginError(ERROR_LOGIN_REJECTED, tip)
