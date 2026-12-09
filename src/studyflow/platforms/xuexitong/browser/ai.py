"""OpenAI-compatible answer channel for the Xuexitong quiz layers.

WHY this module exists
======================
Every question the browser engine answers goes through exactly one
OpenAI-compatible endpoint (POST {base_url}/chat/completions). One channel, on
purpose: the reference build once shipped a second, hard-coded DeepSeek fallback
and the measured outcome was the worst support case in the product -- a user
with a perfectly good key kept seeing "no answer" because the two paths
disagreed about which configuration was live, and nothing on screen said which
one ran. That fallback was deleted in the reference v2.1.1; this port never had
a second path to begin with.

WHY the rules below look paranoid
=================================
* A wrong answer is worse than no answer. AIClient.answer_choice returns None the
  moment the reply is not one unambiguous option letter. It never falls back to
  "A" and never turns prose into a guess: a wrong pick is scored against the
  student, while a blank is caught by the caller's coverage gate.
* Reasoning models spend the output budget on reasoning_content first, so
  content can come back empty with HTTP 200 and finish_reason=length. The
  reference measured max_tokens=800 and 3200 both being eaten before producing
  a single content character. Here the first request carries a moderate budget
  and is escalated once when the finish reason proves it was eaten -- the same
  fix, without paying the large budget on every call.
* Some OpenAI-compatible gateways reject temperature/max_tokens with HTTP 400.
  The reference retries such a 400 with the core fields only instead of making
  the user guess which model or parameter their endpoint supports. Ported here.
* The API key lives in a local JSON file, is never returned in a payload, never
  rendered into repr() of the settings object, and never written into the
  message of an error. HTTP status detail is kept in AIError.detail for local
  diagnosis; the quiz layer reports only the short code.
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from studyflow.core import paths as app_paths

import requests

ERROR_AI_DISABLED = "XUEXITONG_AI_DISABLED"
ERROR_AI_UNAVAILABLE = "XUEXITONG_AI_UNAVAILABLE"
ERROR_AI_INVALID = "XUEXITONG_AI_INVALID"
ERROR_AI_STORAGE = "XUEXITONG_AI_STORAGE_FAILED"
ERROR_AI_KEY_REQUIRED = "XUEXITONG_AI_KEY_REQUIRED"
ERROR_MODELS_AUTH = "XUEXITONG_AI_MODELS_AUTH"
ERROR_MODELS_UNSUPPORTED = "XUEXITONG_AI_MODELS_UNSUPPORTED"
ERROR_MODELS_UNAVAILABLE = "XUEXITONG_AI_MODELS_UNAVAILABLE"
ERROR_TEST_AUTH = "XUEXITONG_AI_TEST_AUTH"
ERROR_TEST_MODEL = "XUEXITONG_AI_TEST_MODEL"
ERROR_TEST_UNAVAILABLE = "XUEXITONG_AI_TEST_UNAVAILABLE"
MAX_DISCOVERED_MODELS = 200
MODEL_RESPONSE_LIMIT = 2_000_000

SETTINGS_FILENAME = "xuexitong-ai-v1.json"
SETTINGS_LIMIT_BYTES = 32768
MAX_MODEL_CHARS = 120
MAX_KEY_CHARS = 400
MAX_REPLY_CHARS = 8000
MAX_OPTIONS = 8
MAX_FILL_CHARS = 200

DEFAULT_TIMEOUT = 40.0
FIRST_MAX_TOKENS = 4096
ESCALATED_MAX_TOKENS = 16000

#: Bounded transport backoff between the two network attempts. This is not
#: engine pacing (that goes through TaskControl.sleep) -- it only spaces a retry
#: that already failed, and it is short enough to stay inside a task deadline.
RETRY_PAUSE_SECONDS = 0.6

SYSTEM_PROMPT = (
    "\u4f60\u662f\u8d85\u661f\u5b66\u4e60\u901a\u6d4b\u9a8c\u7b54\u9898\u52a9\u624b\uff0c"
    "\u64c5\u957f\u533b\u5b66\u3001\u9a6c\u514b\u601d\u4e3b\u4e49\u3001\u62a4\u7406\u3001"
    "\u8ba1\u7b97\u673a\u7b49\u8bfe\u7a0b\u77e5\u8bc6\u70b9\u3002"
    "\u53ea\u8f93\u51fa\u7b54\u6848\u672c\u8eab\uff0c\u4e0d\u8981\u89e3\u91ca\uff0c"
    "\u4e0d\u8981\u8f93\u51fa\u63a8\u7406\u8fc7\u7a0b\u3002"
)


class AIError(Exception):
    """Answer channel failure carrying a short public code.

    detail is sanitised, bounded diagnostic text for local logs. Callers must
    not forward it to the UI, and it is never built from the API key or the
    endpoint URL.
    """

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail



# --------------------------------------------------------------------------- #
# providers
# --------------------------------------------------------------------------- #
#: Persisted id for a configuration that predates providers. Keeping the
#: migration to one fixed id means an upgraded install never loses its key or
#: has to be re-entered after the patch.
DEFAULT_PROVIDER_ID = "custom"
MAX_PROVIDERS = 12
MAX_PROVIDER_MODELS = 20
MAX_LABEL_CHARS = 40
PROTOCOL_OPENAI = "openai"
PROTOCOLS = (PROTOCOL_OPENAI,)
PROVIDER_ID_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")

#: Read-only built-ins the UI offers. base_url and model ids follow the
#: provider's public documentation; a preset only becomes a stored provider
#: once the user adds it, so nothing here costs a request.
PRESETS: tuple["ProviderPreset", ...] = ()


@dataclass(frozen=True)
class ProviderPreset:
    """A built-in provider template shown in the UI, never a live config."""

    id: str
    label: str
    base_url: str
    models: tuple[str, ...]
    protocol: str = PROTOCOL_OPENAI

    def as_payload(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "base_url": self.base_url,
            "protocol": self.protocol,
            "models": list(self.models),
        }


PRESETS = (
    ProviderPreset(
        id="deepseek",
        label="DeepSeek",
        base_url="https://api.deepseek.com",
        # deepseek-flash is the documented default and the only one able to read
        # images, which is what the quiz layers send; the others stay as one-click
        # alternatives. deepseek-v4-flash is a legacy alias still served.
        models=("deepseek-flash", "deepseek-v4-pro", "deepseek-v4-flash"),
    ),
)


@dataclass(frozen=True)
class Provider:
    """One OpenAI-compatible endpoint the user configured."""

    id: str
    label: str = ""
    base_url: str = ""
    protocol: str = PROTOCOL_OPENAI
    models: tuple[str, ...] = ()
    api_key: str = field(default="", repr=False)

    @property
    def usable(self) -> bool:
        return bool(self.base_url and self.api_key and self.models)

    def default_model(self) -> str:
        return self.models[0] if self.models else ""

    def as_payload(self) -> dict[str, Any]:
        # The key itself never leaves the process, only its presence.
        return {
            "id": self.id,
            "label": self.label or self.id,
            "base_url": self.base_url,
            "protocol": self.protocol,
            "models": list(self.models),
            "has_api_key": bool(self.api_key),
        }


@dataclass(frozen=True)
class AISettings:
    """Validated answer-channel configuration.

    api_key values are excluded from repr() so an accidentally logged settings
    object cannot leak a secret, and as_payload() reports only whether a key is
    present -- the UI must never receive a key back.
    """

    enabled: bool = False
    provider_id: str = ""
    model: str = ""
    providers: tuple[Provider, ...] = ()
    #: Legacy single-endpoint fields. They exist so `AISettings(enabled=...,
    #: base_url=..., model=..., api_key=...)` keeps working for callers written
    #: before providers existed; __post_init__ folds them into one provider.
    base_url: str = ""
    api_key: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        if self.providers or not self.base_url:
            return
        provider_id = self.provider_id or DEFAULT_PROVIDER_ID
        object.__setattr__(self, "provider_id", provider_id)
        object.__setattr__(self, "providers", (Provider(
            id=provider_id,
            label="\u81ea\u5b9a\u4e49",
            base_url=self.base_url,
            models=(self.model,) if self.model else (),
            api_key=self.api_key,
        ),))

    @property
    def active(self) -> Provider | None:
        for provider in self.providers:
            if provider.id == self.provider_id:
                return provider
        # A settings value whose provider_id is empty still means "the only
        # provider": never make the UI's first render look disconnected.
        return self.providers[0] if self.providers else None

    @property
    def usable(self) -> bool:
        """True only when a call can actually be made."""
        provider = self.active
        return bool(self.enabled and provider and provider.base_url
                    and provider.api_key
                    and (self.model or provider.default_model()))

    def as_payload(self) -> dict[str, Any]:
        provider = self.active
        return {
            "enabled": self.enabled,
            "provider_id": self.provider_id,
            "model": self.model,
            "has_api_key": bool(provider.api_key) if provider else False,
            "providers": [p.as_payload() for p in self.providers],
            "presets": [p.as_payload() for p in PRESETS],
        }


# --------------------------------------------------------------------------- #
# storage
# --------------------------------------------------------------------------- #
def _settings_path() -> Path:
    return app_paths.data_root() / SETTINGS_FILENAME


def _restrict(path: Path) -> None:
    """Best-effort 0600. On Windows chmod only moves the read-only bit, but the
    attempt is free and correct on every other platform."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _normalise_base_url(value: Any) -> str:
    """Strip what real users paste and refuse anything that is not https.

    Measured in the reference: users paste the whole endpoint
    (https://host/v1/chat/completions), a trailing slash, or a stray quote. All
    three used to be saved verbatim and then produced a 404 nobody could
    explain. Normalisation runs on save and on call, so an old config heals
    without asking the user to save again.
    """
    if not isinstance(value, str):
        raise AIError(ERROR_AI_INVALID)
    text = value.strip().strip('"').strip("'").strip()
    text = text.rstrip("/")
    if not text:
        return ""
    if len(text) > 2048 or any(ch.isspace() or ord(ch) < 32 for ch in text) or "\\" in text:
        raise AIError(ERROR_AI_INVALID)
    try:
        parsed = urlsplit(text)
        hostname = parsed.hostname
        parsed.port  # Reject malformed ports before passing the URL to requests.
    except ValueError:
        raise AIError(ERROR_AI_INVALID) from None
    if (parsed.scheme != "https" or not hostname or parsed.username is not None
            or "?" in text or "#" in text):
        raise AIError(ERROR_AI_INVALID)
    path = parsed.path.rstrip("/")
    for suffix in ("/chat/completions", "/models"):
        if path.endswith(suffix):
            path = path[:-len(suffix)].rstrip("/")
            break
    return parsed._replace(path=path).geturl()


def _clean_model(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise AIError(ERROR_AI_INVALID)
    text = value.strip()
    if len(text) > MAX_MODEL_CHARS:
        raise AIError(ERROR_AI_INVALID)
    return text


def _clean_models(value: Any) -> tuple[str, ...]:
    """Models are an ordered, de-duplicated list of short ids."""
    if value is None:
        return ()
    if not isinstance(value, list) or len(value) > MAX_PROVIDER_MODELS:
        raise AIError(ERROR_AI_INVALID)
    seen: list[str] = []
    for item in value:
        name = _clean_model(item)
        if not name:
            raise AIError(ERROR_AI_INVALID)
        if name not in seen:
            seen.append(name)
    return tuple(seen)


def _clean_provider_id(value: Any) -> str:
    if not isinstance(value, str):
        raise AIError(ERROR_AI_INVALID)
    text = value.strip()
    if not text or not PROVIDER_ID_RE.fullmatch(text):
        raise AIError(ERROR_AI_INVALID)
    return text


def _clean_label(value: Any, fallback: str) -> str:
    if value is None:
        return fallback
    if not isinstance(value, str):
        raise AIError(ERROR_AI_INVALID)
    text = re.sub(r"\s+", " ", value).strip()
    if len(text) > MAX_LABEL_CHARS:
        raise AIError(ERROR_AI_INVALID)
    return text or fallback


def _clean_protocol(value: Any) -> str:
    if value is None:
        return PROTOCOL_OPENAI
    if not isinstance(value, str) or value.strip() not in PROTOCOLS:
        raise AIError(ERROR_AI_INVALID)
    return value.strip()


def _clean_key(value: Any, keep: str) -> str:
    """An empty or omitted key keeps the stored secret.

    The UI is never given a key back, so an empty field cannot mean "clear it"
    without destroying the user's working configuration on every form save.
    """
    if value is None:
        return keep
    if (not isinstance(value, str) or len(value) > MAX_KEY_CHARS
            or any(not 32 <= ord(ch) <= 126 for ch in value.strip())):
        raise AIError(ERROR_AI_INVALID)
    text = value.strip()
    return text or keep


def _validate_provider(raw: Any, *, keep_key: str = "") -> Provider:
    if not isinstance(raw, dict):
        raise AIError(ERROR_AI_INVALID)
    allowed = {"id", "label", "base_url", "protocol", "models", "api_key", "has_api_key"}
    if set(raw) - allowed:
        raise AIError(ERROR_AI_INVALID)
    provider_id = _clean_provider_id(raw.get("id"))
    base_url = _normalise_base_url(raw.get("base_url", ""))
    if not base_url:
        raise AIError(ERROR_AI_INVALID)
    return Provider(
        id=provider_id,
        label=_clean_label(raw.get("label"), provider_id),
        base_url=base_url,
        protocol=_clean_protocol(raw.get("protocol")),
        models=_clean_models(raw.get("models")),
        api_key=_clean_key(raw.get("api_key"), keep_key),
    )


def _validate(raw: Any, *, previous: dict[str, Provider] | None = None) -> AISettings:
    """Turn an untrusted payload into settings, or raise ERROR_AI_INVALID."""
    if not isinstance(raw, dict):
        raise AIError(ERROR_AI_INVALID)
    allowed = {"enabled", "provider_id", "model", "has_api_key",
               "providers", "base_url", "api_key"}
    if set(raw) - allowed:
        raise AIError(ERROR_AI_INVALID)

    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise AIError(ERROR_AI_INVALID)

    kept = previous or {}
    providers: list[Provider] = []

    if raw.get("providers") is None:
        # Pre-provider payload (base_url + model + api_key) or a save from an
        # older UI. Migrate it into one provider instead of refusing it: an
        # upgrade must not look like "my key vanished".
        legacy_url = _normalise_base_url(raw.get("base_url", ""))
        legacy_model = _clean_model(raw.get("model", ""))
        old = kept.get(DEFAULT_PROVIDER_ID)
        legacy_key = _clean_key(raw.get("api_key"), old.api_key if old and old.base_url == legacy_url else "")
        if legacy_url:
            providers.append(Provider(
                id=DEFAULT_PROVIDER_ID,
                label="\u81ea\u5b9a\u4e49",
                base_url=legacy_url,
                models=(legacy_model,) if legacy_model else (),
                api_key=legacy_key,
            ))
    else:
        items = raw.get("providers")
        if not isinstance(items, list) or len(items) > MAX_PROVIDERS:
            raise AIError(ERROR_AI_INVALID)
        seen: set[str] = set()
        for item in items:
            keep = ""
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                old = kept.get(item["id"].strip())
                if (old and old.base_url == _normalise_base_url(item.get("base_url", ""))
                        and old.protocol == _clean_protocol(item.get("protocol"))):
                    keep = old.api_key
            provider = _validate_provider(item, keep_key=keep)
            if provider.id in seen:
                raise AIError(ERROR_AI_INVALID)
            seen.add(provider.id)
            providers.append(provider)

    provider_id = raw.get("provider_id", "")
    if provider_id is None:
        provider_id = ""
    if not isinstance(provider_id, str):
        raise AIError(ERROR_AI_INVALID)
    provider_id = provider_id.strip()
    if not provider_id and providers:
        provider_id = providers[0].id
    if provider_id and not any(p.id == provider_id for p in providers):
        raise AIError(ERROR_AI_INVALID)

    model = _clean_model(raw.get("model", ""))
    active = next((p for p in providers if p.id == provider_id), None)
    if active is not None and not model:
        model = active.default_model()
    # A model outside the saved catalogue is allowed on purpose: the UI says so,
    # and gateways commonly accept ids a provider page does not list.

    # Enabled needs a destination and a model. A missing key is allowed: the user
    # may have saved the form before pasting the key, and every call then fails
    # closed with ERROR_AI_DISABLED instead of silently doing nothing.
    if enabled and (active is None or not active.base_url or not model):
        raise AIError(ERROR_AI_INVALID)

    return AISettings(
        enabled=enabled,
        provider_id=provider_id,
        model=model,
        providers=tuple(providers),
    )


def load_settings() -> AISettings:
    """Read the stored settings; a missing file simply means "disabled"."""
    path = _settings_path()
    try:
        status = path.lstat()
    except FileNotFoundError:
        return AISettings()
    except OSError as exc:
        raise AIError(ERROR_AI_UNAVAILABLE) from exc
    if path.is_symlink() or status.st_size > SETTINGS_LIMIT_BYTES:
        # A symlinked or oversized settings file is never trusted: it is either
        # an attack or a corrupted write, and both are safer to refuse.
        raise AIError(ERROR_AI_UNAVAILABLE)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AIError(ERROR_AI_UNAVAILABLE) from exc
    if not isinstance(payload, dict):
        raise AIError(ERROR_AI_UNAVAILABLE)
    try:
        return _validate(payload)
    except AIError as exc:
        raise AIError(ERROR_AI_UNAVAILABLE) from exc


def save_settings(raw: dict[str, Any]) -> AISettings:
    """Validate and atomically store the settings.

    api_key may be omitted (or sent empty) per provider to keep that provider's
    stored secret: the UI never receives a key back, so it cannot echo it.
    """
    previous: dict[str, Provider] = {}
    try:
        previous = {provider.id: provider for provider in load_settings().providers}
    except AIError:
        # A corrupt file is replaced only by an explicit save -- never silently.
        previous = {}
    settings = _validate(raw, previous=previous)

    path = _settings_path()
    tmp = path.parent / (".xuexitong-ai-" + uuid.uuid4().hex + ".tmp")
    payload = {
        "enabled": settings.enabled,
        "provider_id": settings.provider_id,
        "model": settings.model,
        "providers": [
            {
                "id": p.id,
                "label": p.label,
                "base_url": p.base_url,
                "protocol": p.protocol,
                "models": list(p.models),
                "api_key": p.api_key,
            }
            for p in settings.providers
        ],
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    if len(encoded) > SETTINGS_LIMIT_BYTES:
        raise AIError(ERROR_AI_INVALID)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except OSError:
        raise AIError(ERROR_AI_STORAGE) from None
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    _restrict(path)
    return settings


def discover_models(raw: dict[str, Any]) -> list[str]:
    """Fetch an OpenAI-compatible catalogue without saving or returning a key."""
    provider = _validate_provider(raw)
    key = provider.api_key
    if not key:
        stored = next((p for p in load_settings().providers if p.id == provider.id
                       and p.base_url == provider.base_url and p.protocol == provider.protocol), None)
        key = stored.api_key if stored else ""
    if not key:
        raise AIError(ERROR_AI_KEY_REQUIRED)

    try:
        with requests.get(provider.base_url + "/models", headers={
            "Authorization": "Bearer " + key, "Accept": "application/json",
        }, timeout=(5, 10), allow_redirects=False, stream=True) as response:
            if response.status_code in (401, 403):
                raise AIError(ERROR_MODELS_AUTH)
            if response.status_code in (404, 405, 501):
                raise AIError(ERROR_MODELS_UNSUPPORTED)
            if response.status_code != 200:
                raise AIError(ERROR_MODELS_UNAVAILABLE)
            body = bytearray()
            deadline = time.monotonic() + 15
            for chunk in response.iter_content(chunk_size=8192):
                if time.monotonic() > deadline or len(body) + len(chunk) > MODEL_RESPONSE_LIMIT:
                    raise AIError(ERROR_MODELS_UNAVAILABLE)
                body.extend(chunk)
            data = json.loads(body)
    except (requests.RequestException, ValueError):
        raise AIError(ERROR_MODELS_UNAVAILABLE) from None

    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise AIError(ERROR_MODELS_UNSUPPORTED)
    models: set[str] = set()
    for item in items:
        model = item.get("id") if isinstance(item, dict) else None
        if (isinstance(model, str) and 0 < len(model) <= MAX_MODEL_CHARS
                and not any(ch.isspace() or ord(ch) < 32 for ch in model)
                and model != key):
            models.add(model)
            if len(models) >= MAX_DISCOVERED_MODELS:
                break
    return sorted(models, key=lambda v: (v.casefold(), v))


def test_connection(raw: dict[str, Any]) -> dict[str, Any]:
    """Make one minimal chat call to prove endpoint, key and model work.

    Accepts the same provider draft as discover_models plus an optional
    ``model``. A blank key reuses the stored secret for the same endpoint, so
    the result page never has to resend a key it cannot read back.
    """
    if not isinstance(raw, dict):
        raise AIError(ERROR_AI_INVALID)
    allowed = {"id", "label", "base_url", "protocol", "models", "api_key",
               "has_api_key", "model"}
    if set(raw) - allowed:
        raise AIError(ERROR_AI_INVALID)
    provider = _validate_provider({key: value for key, value in raw.items()
                                   if key != "model"})
    key = provider.api_key
    if not key:
        try:
            stored = next((item for item in load_settings().providers
                           if item.id == provider.id
                           and item.base_url == provider.base_url
                           and item.protocol == provider.protocol), None)
        except AIError:
            stored = None
        key = stored.api_key if stored else ""
    if not key:
        raise AIError(ERROR_AI_KEY_REQUIRED)

    model = _clean_model(raw.get("model")) if raw.get("model") else provider.default_model()
    if not model:
        raise AIError(ERROR_AI_INVALID)

    started = time.monotonic()
    try:
        response = requests.post(
            provider.base_url + "/chat/completions",
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + key,
                     "Accept": "application/json"},
            json={
                "model": model,
                "messages": [{"role": "user",
                              "content": "\u8fde\u901a\u6027\u6d4b\u8bd5\uff0c\u53ea\u56de\u590d OK"}],
                "max_tokens": 8,
                "stream": False,
            },
            timeout=(6, 20),
            allow_redirects=False,
        )
    except requests.RequestException:
        raise AIError(ERROR_TEST_UNAVAILABLE, "transport") from None
    latency_ms = int((time.monotonic() - started) * 1000)

    if response.status_code in (401, 403):
        raise AIError(ERROR_TEST_AUTH)
    if response.status_code == 404:
        raise AIError(ERROR_TEST_MODEL)
    if response.status_code != 200:
        raise AIError(ERROR_TEST_UNAVAILABLE, str(response.status_code))
    try:
        payload = response.json()
    except ValueError:
        raise AIError(ERROR_TEST_UNAVAILABLE, "non_json") from None
    choices = payload.get("choices") if isinstance(payload, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise AIError(ERROR_TEST_UNAVAILABLE, "no_choice")
    message = choices[0].get("message")
    content = message.get("content") if isinstance(message, dict) else ""
    if isinstance(content, list):
        content = "".join(str(part.get("text") if isinstance(part, dict) else part or "")
                          for part in content)
    return {
        "model": model,
        "latency_ms": max(0, latency_ms),
        "reply": _sanitise(content, 80),
    }
# --------------------------------------------------------------------------- #
# reply parsing
# --------------------------------------------------------------------------- #
def _sanitise(value: object, limit: int = 140) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit]


def parse_choice(reply: str, option_count: int) -> int | None:
    """Return the chosen option index, or None when the reply is not exact.

    Only one unambiguous marker is accepted:
      * exactly one distinct capital letter in A-H that exists in the options;
      * otherwise a single standalone number 1..option_count.
    Two different letters ("AB"), a dash, a hedge or an empty reply all return
    None. Guessing here is how a "helpful" answer becomes a wrong one.
    """
    if type(option_count) is not int or option_count <= 0 or option_count > MAX_OPTIONS:
        return None
    text = str(reply or "").strip()
    if not text:
        return None
    letters = sorted(set(ch.upper() for ch in re.findall(r"[A-Ha-h]", text)))
    if len(letters) == 1:
        index = ord(letters[0]) - 65
        return index if 0 <= index < option_count else None
    if len(letters) > 1:
        # Never pick "the first one mentioned" out of several.
        return None
    numbers = re.findall(r"(?<![0-9])([0-9]{1,2})(?![0-9])", text)
    if len(numbers) == 1:
        number = int(numbers[0])
        if 1 <= number <= option_count:
            return number - 1
    return None


def parse_multi(reply: str, option_count: int) -> list[int]:
    """Return the option indexes of a multi-select answer, or [] when unsure.

    WHY this refuses a single letter: a multi-select question is scored as a
    whole, so "A" alone is a guaranteed wrong answer when the key is A+B. Fewer
    than two distinct letters therefore means "no confident answer" and the
    question is left to the caller's coverage gate instead of being half-filled.
    Bare numbers are also refused: in a multi-select reply "1" is far more likely
    a list marker than a chosen option.
    """
    if type(option_count) is not int or option_count <= 0 or option_count > MAX_OPTIONS:
        return []
    text = str(reply or "").strip()
    if not text:
        return []
    # Prefer an explicit cluster ("ABD"), then isolated letters ("B, D"); a
    # letter inside a word ("answer", "and") is prose, not a choice.
    letters: list[str] = []
    for cluster in re.findall(r"[A-H]{2,}", text):
        letters.extend(cluster)
    if len(set(letters)) < 2:
        letters = re.findall(r"(?<![A-Za-z])([A-Ha-h])(?![A-Za-z])", text)
    picked = sorted({ord(ch.upper()) - 65 for ch in letters})
    picked = [index for index in picked if 0 <= index < option_count]
    return picked if len(picked) >= 2 else []


def _choice_prompt(question: str, options: list[str], *, with_image: bool) -> str:
    labels = [chr(65 + i) for i in range(len(options))]
    lines: list[str] = []
    if with_image:
        lines.append("\u622a\u56fe\u5c31\u662f\u8fd9\u9053\u9898\uff1a"
                     "\u9898\u5e72\u6216\u9009\u9879\u663e\u793a\u4e3a\u56fe\u7247\u65f6\uff0c"
                     "\u4e00\u5f8b\u4ee5\u622a\u56fe\u4e3a\u51c6\u3002")
    lines.append("\u9898\u76ee\uff1a")
    lines.append(str(question or "").strip()[:800] or "\uff08\u9898\u5e72\u89c1\u622a\u56fe\uff09")
    lines.append("")
    lines.append("\u9009\u9879\uff1a")
    for label, text in zip(labels, options):
        lines.append("  " + label + ". " + str(text or "").strip()[:300])
    lines.append("")
    lines.append(
        "\u8bf7\u53ea\u56de\u7b54\u4e00\u4e2a\u9009\u9879\u5b57\u6bcd\uff08"
        + "/".join(labels)
        + "\uff09\u3002\u4e0d\u8981\u89e3\u91ca\uff0c\u4e0d\u8981\u8f93\u51fa\u5176\u5b83\u5b57\u7b26\u3002"
    )
    return "\n".join(lines)


def _multi_prompt(question: str, options: list[str], *, with_image: bool) -> str:
    labels = [chr(65 + i) for i in range(len(options))]
    lines: list[str] = []
    if with_image:
        lines.append("截图就是这道题：题干或选项显示为图片时，一律以截图为准。")
    lines.append("题目（多选题）：")
    lines.append(str(question or "").strip()[:800] or "（题干见截图）")
    lines.append("")
    lines.append("选项：")
    for label, text in zip(labels, options):
        lines.append("  " + label + ". " + str(text or "").strip()[:300])
    lines.append("")
    lines.append(
        "这道题可能有多个正确选项。请只回答选项字母，多个字母连写（例如 ABD），"
        "不要解释，不要输出其它字符。"
    )
    return "\n".join(lines)


def _fill_prompt(question: str, *, with_image: bool) -> str:
    lines: list[str] = []
    if with_image:
        lines.append("\u622a\u56fe\u5c31\u662f\u8fd9\u9053\u9898\uff0c\u4ee5\u622a\u56fe\u4e3a\u51c6\u3002")
    lines.append("\u9898\u76ee\uff1a")
    lines.append(str(question or "").strip()[:800])
    lines.append("")
    lines.append(
        "\u8bf7\u76f4\u63a5\u5199\u51fa\u8981\u586b\u5165\u7684\u5185\u5bb9\uff1a"
        "\u591a\u4e2a\u7a7a\u7528\u7ad6\u7ebf | \u5206\u9694\uff0c"
        "\u4e0d\u8981\u89e3\u91ca\u3002\u5b8c\u5168\u65e0\u6cd5\u786e\u5b9a\u65f6\u53ea\u8f93\u51fa ?\u3002"
    )
    return "\n".join(lines)


def parse_fill(reply: str) -> str:
    """Clean a fill-in reply; "?", empty or oversized means "no answer"."""
    text = str(reply or "").strip()
    if not text:
        return ""
    text = text.strip("\u0060").strip()
    first = text.splitlines()[0].strip() if text else ""
    first = re.sub(r"^\s*(\u7b54\u6848|\u586b\u5199|\u5185\u5bb9)\s*[:\uff1a]\s*", "", first)
    first = first.strip(" \t\"'\u201c\u201d")
    if not first or first in ("?", "\uff1f", "\u65e0", "none", "None", "N/A"):
        return ""
    if len(first) > MAX_FILL_CHARS:
        return ""
    return first


def _image_mime(data: bytes) -> str:
    """Media type from the image's magic bytes (the source may be PNG, not JPEG)."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"BM"):
        return "image/bmp"
    return "image/jpeg"


# --------------------------------------------------------------------------- #
# client
# --------------------------------------------------------------------------- #
class AIClient:
    """One OpenAI-compatible channel; safe to reuse for a whole chapter."""

    def __init__(self, settings: AISettings) -> None:
        self._settings = settings

    @property
    def settings(self) -> AISettings:
        return self._settings

    # -- transport ---------------------------------------------------------
    def _provider(self) -> Provider:
        provider = self._settings.active
        if provider is None:
            raise AIError(ERROR_AI_DISABLED)
        return provider

    def _url(self) -> str:
        return _normalise_base_url(self._provider().base_url) + "/chat/completions"

    def _post(self, payload: dict[str, Any], *, timeout: float) -> requests.Response:
        headers = {
            "Content-Type": "application/json",
            "Authorization": "Bearer " + self._provider().api_key,
        }
        try:
            return requests.post(self._url(), headers=headers, json=payload,
                                 timeout=max(1.0, float(timeout)))
        except requests.RequestException:
            # The requests exception text carries the endpoint URL, so it is not
            # chained into the public error: only the short code travels.
            raise AIError(ERROR_AI_UNAVAILABLE, "transport") from None

    @staticmethod
    def _content(response: requests.Response) -> tuple[str, str]:
        """Return (content text, finish reason) from a 2xx response."""
        try:
            payload = response.json()
        except ValueError as exc:
            raise AIError(ERROR_AI_UNAVAILABLE, "non_json") from exc
        if not isinstance(payload, dict):
            raise AIError(ERROR_AI_UNAVAILABLE, "non_json")
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise AIError(ERROR_AI_UNAVAILABLE, "no_choice")
        choice = choices[0]
        message = choice.get("message")
        if not isinstance(message, dict):
            message = {}
        content = message.get("content")
        text = ""
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            # Some gateways return the segmented form [{"type":"text","text":...}];
            # treating it as a string used to crash the parser downstream.
            parts: list[str] = []
            for part in content:
                if isinstance(part, str):
                    parts.append(part)
                elif isinstance(part, dict):
                    parts.append(str(part.get("text") or ""))
            text = "".join(parts)
        elif content is not None:
            text = str(content)
        return text[:MAX_REPLY_CHARS], _sanitise(choice.get("finish_reason"), 32)

    # -- public ------------------------------------------------------------
    def ask(self, prompt: str, *, image_jpeg: bytes | None = None,
            timeout: float = DEFAULT_TIMEOUT) -> str:
        """Send one prompt and return the model's text.

        Raises AIError with ERROR_AI_DISABLED when the channel is not usable
        (disabled, or enabled without a key) and ERROR_AI_UNAVAILABLE for
        transport, authentication and empty-content failures. Retries once on a
        5xx, a timeout, and a 400 caused by unsupported sampling fields.
        """
        if not self._settings.usable:
            raise AIError(ERROR_AI_DISABLED)

        if not isinstance(prompt, str) or not prompt.strip():
            raise AIError(ERROR_AI_INVALID)

        user: Any = prompt
        if image_jpeg is not None:
            if not isinstance(image_jpeg, (bytes, bytearray)) or not image_jpeg:
                raise AIError(ERROR_AI_INVALID)
            raw = bytes(image_jpeg)
            encoded = base64.b64encode(raw).decode("ascii")
            user = [
                {"type": "text", "text": prompt},
                {"type": "image_url",
                 "image_url": {"url": "data:" + _image_mime(raw) + ";base64," + encoded}},
            ]
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user},
        ]

        max_tokens = FIRST_MAX_TOKENS
        minimal = False
        network_retry = False
        escalated = False

        while True:
            payload: dict[str, Any] = {
                "model": self._settings.model or self._provider().default_model(),
                "messages": messages,
                "stream": False,
            }
            if not minimal:
                payload.update({"temperature": 0, "max_tokens": max_tokens})
            response = self._post(payload, timeout=timeout)
            status = int(getattr(response, "status_code", 0) or 0)

            if status >= 500:
                if not network_retry:
                    network_retry = True
                    time.sleep(RETRY_PAUSE_SECONDS)
                    continue
                raise AIError(ERROR_AI_UNAVAILABLE, "http_" + str(status))
            if status == 400 and not minimal:
                # Gateway that rejects temperature/max_tokens. Retry with the core
                # fields only rather than making the user pick another model.
                minimal = True
                continue
            if status >= 400:
                raise AIError(ERROR_AI_UNAVAILABLE, "http_" + str(status))
            if status == 0:
                raise AIError(ERROR_AI_UNAVAILABLE, "transport")

            text, finish = self._content(response)
            if not text.strip():
                # Empty content with finish_reason=length means the reasoning
                # trace ate the whole budget; escalate once, then fail closed.
                if finish == "length" and not escalated:
                    escalated = True
                    max_tokens = ESCALATED_MAX_TOKENS
                    continue
                raise AIError(ERROR_AI_UNAVAILABLE, "empty_content")
            return text

    def answer_choice(self, question: str, options: list[str], *,
                      image_jpeg: bytes | None = None) -> int | None:
        """Pick one option for the question, or None when nothing is certain."""
        if not isinstance(options, list) or not options:
            return None
        usable = [str(o or "") for o in options[:MAX_OPTIONS]]
        prompt = _choice_prompt(question, usable, with_image=image_jpeg is not None)
        reply = self.ask(prompt, image_jpeg=image_jpeg)
        return parse_choice(reply, len(usable))

    def answer_fill(self, question: str, *, image_jpeg: bytes | None = None) -> str:
        """Answer a fill-in question; empty string when the model refuses."""
        reply = self.ask(_fill_prompt(question, with_image=image_jpeg is not None),
                         image_jpeg=image_jpeg)
        return parse_fill(reply)

    def answer_multi(self, question: str, options: list[str], *,
                     image_jpeg: bytes | None = None) -> list[int]:
        """Pick the options of a multi-select question; [] when not confident."""
        if not isinstance(options, list) or len(options) < 2:
            return []
        usable = [str(o or "") for o in options[:MAX_OPTIONS]]
        prompt = _multi_prompt(question, usable, with_image=image_jpeg is not None)
        reply = self.ask(prompt, image_jpeg=image_jpeg)
        return parse_multi(reply, len(usable))

    def transcribe_image(self, image_jpeg: bytes, *, timeout: float = DEFAULT_TIMEOUT) -> str:
        """Read the visible question text out of a card screenshot.

        Chaoxing's font-cxsecret face makes the DOM characters differ from the
        glyphs on screen, so the paper needs the picture read back instead of
        copying the (wrong) DOM text.
        """
        prompt = (
            "请把截图中的题目逐字转写为纯文本。保留题型、题干和所有选项字母，"
            "不要答题，不要解释，不要输出 Markdown 代码块。"
            "如果某处是图片，用 [图片] 标记。"
        )
        reply = self.ask(prompt, image_jpeg=image_jpeg, timeout=timeout)
        text = reply.strip()
        if text.startswith("```"):
            text = text.strip("`").strip()
            text = re.sub(r"^(?:text|markdown)?\s*\n", "", text, flags=re.IGNORECASE)
        return text[:4000]
