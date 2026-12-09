"""Multi-provider AI settings: DeepSeek is built in, everything else is user-defined.

These tests pin the pieces that made the reference build confusing: which
endpoint a question actually goes to, whether a stored key survives an unrelated
form save, and whether an old single-endpoint settings file keeps working after
the upgrade.
"""
from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path

import pytest

from studyflow.platforms.xuexitong.browser import ai as ai_module
from studyflow.platforms.xuexitong.browser.ai import (
    AIError,
    AIClient,
    AISettings,
    DEFAULT_PROVIDER_ID,
    ERROR_AI_DISABLED,
    MAX_PROVIDERS,
    PRESETS,
    Provider,
    load_settings,
    save_settings,
)


@pytest.fixture()
def settings_root(monkeypatch):
    """A settings directory inside the repo tree (tmp_path is not enumerable here)."""
    root = Path(__file__).resolve().parent / (".tmp-aiprov-" + uuid.uuid4().hex)
    root.mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(root))
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _provider(pid="acme", *, key="secret", models=("m1",), url="https://api.example.com"):
    entry = {"id": pid, "label": pid.title(), "base_url": url, "models": list(models)}
    if key:
        entry["api_key"] = key
    return entry


# --------------------------------------------------------------------------- #
# presets
# --------------------------------------------------------------------------- #
def test_deepseek_ships_as_the_only_built_in_preset():
    assert [preset.id for preset in PRESETS] == ["deepseek"]
    preset = PRESETS[0]
    assert preset.label == "DeepSeek"
    # Documented OpenAI-compatible base url, no /v1 suffix (the docs call
    # https://api.deepseek.com/chat/completions directly).
    assert preset.base_url == "https://api.deepseek.com"
    assert preset.models[0] == "deepseek-flash"
    assert "deepseek-v4-pro" in preset.models


def test_presets_are_never_persisted_until_the_user_adds_them(settings_root):
    saved = save_settings({"enabled": False, "providers": [], "provider_id": "", "model": ""})
    assert saved.providers == ()
    payload = saved.as_payload()
    assert payload["providers"] == []
    assert [p["id"] for p in payload["presets"]] == ["deepseek"]
    on_disk = json.loads((settings_root / "StudyFlow" / ai_module.SETTINGS_FILENAME).read_text("utf-8"))
    assert on_disk["providers"] == []


# --------------------------------------------------------------------------- #
# storing providers
# --------------------------------------------------------------------------- #
def test_several_providers_round_trip_and_each_key_stays_hidden(settings_root):
    saved = save_settings({
        "enabled": True,
        "provider_id": "deepseek",
        "providers": [
            _provider("deepseek", key="ds-key", models=("deepseek-flash",),
                      url="https://api.deepseek.com"),
            _provider("acme", key="acme-key", models=("m1", "m2")),
        ],
    })
    assert [p.id for p in saved.providers] == ["deepseek", "acme"]
    assert saved.provider_id == "deepseek"
    # model defaults to the active provider's first model
    assert saved.model == "deepseek-flash"
    payload = saved.as_payload()
    assert [p["has_api_key"] for p in payload["providers"]] == [True, True]
    assert "ds-key" not in json.dumps(payload)
    assert "acme-key" not in json.dumps(payload)
    assert "ds-key" not in repr(saved)
    assert load_settings() == saved


def test_editing_one_provider_keeps_the_other_providers_key(settings_root):
    save_settings({
        "enabled": True, "provider_id": "acme", "model": "m1",
        "providers": [_provider("deepseek", key="ds-key", url="https://api.deepseek.com"),
                      _provider("acme", key="acme-key")],
    })
    again = save_settings({
        "enabled": True, "provider_id": "acme", "model": "m1",
        "providers": [
            # the DeepSeek row is re-saved without its key: it must survive
            _provider("deepseek", key="", url="https://api.deepseek.com"),
            _provider("acme", key="new-acme-key"),
        ],
    })
    keys = {p.id: p.api_key for p in again.providers}
    assert keys == {"deepseek": "ds-key", "acme": "new-acme-key"}


def test_provider_id_must_be_a_lowercase_slug(settings_root):
    for bad in ("Acme", "1acme", "ac me", "", "acme!"):
        with pytest.raises(AIError):
            save_settings({"enabled": False, "providers": [_provider(bad)]})


def test_duplicate_provider_ids_are_rejected(settings_root):
    with pytest.raises(AIError):
        save_settings({"enabled": False, "providers": [_provider("acme"), _provider("acme")]})


def test_provider_count_and_http_endpoint_are_rejected(settings_root):
    too_many = [_provider("p" + str(i)) for i in range(MAX_PROVIDERS + 1)]
    with pytest.raises(AIError):
        save_settings({"enabled": False, "providers": too_many})
    with pytest.raises(AIError):
        save_settings({"enabled": False,
                       "providers": [_provider(url="http://api.example.com")]})


def test_unknown_protocol_and_unknown_keys_are_rejected(settings_root):
    entry = dict(_provider("acme"), protocol="anthropic")
    with pytest.raises(AIError):
        save_settings({"enabled": False, "providers": [entry]})
    entry = dict(_provider("acme"), extra="x")
    with pytest.raises(AIError):
        save_settings({"enabled": False, "providers": [entry]})
    with pytest.raises(AIError):
        save_settings({"enabled": False, "providers": [_provider("acme")], "bogus": 1})


def test_enabling_requires_a_provider_and_a_model(settings_root):
    with pytest.raises(AIError):
        save_settings({"enabled": True, "providers": []})
    # a provider with no models and no model name cannot be enabled either
    with pytest.raises(AIError):
        save_settings({"enabled": True, "provider_id": "acme",
                       "providers": [_provider("acme", models=())], "model": ""})


def test_selecting_an_unknown_provider_is_rejected(settings_root):
    with pytest.raises(AIError):
        save_settings({"enabled": False, "provider_id": "nope",
                       "providers": [_provider("acme")]})


def test_a_model_outside_the_catalogue_is_allowed(settings_root):
    """The UI says so: gateways accept ids their model page does not list."""
    saved = save_settings({"enabled": True, "provider_id": "acme", "model": "gpt-4o-mini",
                           "providers": [_provider("acme")]})
    assert saved.model == "gpt-4o-mini"
    assert saved.usable is True


# --------------------------------------------------------------------------- #
# upgrading an old single-endpoint settings file
# --------------------------------------------------------------------------- #
def test_legacy_file_is_migrated_into_one_custom_provider(settings_root):
    target = settings_root / "StudyFlow"
    target.mkdir(parents=True, exist_ok=True)
    (target / ai_module.SETTINGS_FILENAME).write_text(json.dumps({
        "enabled": True,
        "base_url": "https://api.example.com/v1/",
        "model": "demo-model",
        "api_key": "old-key",
    }), "utf-8")

    loaded = load_settings()
    assert loaded.enabled is True
    assert loaded.provider_id == DEFAULT_PROVIDER_ID
    provider = loaded.active
    assert provider is not None
    assert provider.base_url == "https://api.example.com/v1"
    assert provider.models == ("demo-model",)
    assert provider.api_key == "old-key"
    assert loaded.usable is True
    # the payload shows presence only, never the key
    assert "old-key" not in json.dumps(loaded.as_payload())


def test_legacy_save_payload_is_accepted_and_keeps_its_key(settings_root):
    first = save_settings({"enabled": True, "base_url": "https://api.example.com",
                           "model": "m", "api_key": "keep-me"})
    assert first.active is not None and first.active.api_key == "keep-me"
    again = save_settings({"enabled": False, "base_url": "https://api.example.com", "model": "m"})
    assert again.active is not None and again.active.api_key == "keep-me"


# --------------------------------------------------------------------------- #
# routing: the active provider is the one that gets the request
# --------------------------------------------------------------------------- #
class FakeResponse:
    status_code = 200

    def __init__(self, text="A"):
        self._text = text

    def json(self):
        return {"choices": [{"message": {"content": self._text}, "finish_reason": "stop"}]}


def test_requests_go_to_the_active_provider(settings_root, monkeypatch):
    saved = save_settings({
        "enabled": True, "provider_id": "acme",
        "providers": [_provider("deepseek", key="ds-key", models=("deepseek-flash",),
                                url="https://api.deepseek.com"),
                      _provider("acme", key="acme-key", models=("m1", "m2"))],
    })
    seen: dict[str, object] = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        seen["url"] = url
        seen["auth"] = (headers or {}).get("Authorization")
        seen["model"] = (json or {}).get("model")
        return FakeResponse("B")

    monkeypatch.setattr(ai_module.requests, "post", fake_post)
    client = AIClient(saved)
    assert client.answer_choice("2+2=?", ["3", "4", "5"]) == 1
    assert seen["url"] == "https://api.example.com/chat/completions"
    assert seen["auth"] == "Bearer acme-key"
    assert seen["model"] == "m1"


def test_switching_the_active_provider_switches_the_model(settings_root, monkeypatch):
    settings = AISettings(
        enabled=True,
        provider_id="acme",
        model="",
        providers=(
            Provider(id="deepseek", label="DeepSeek", base_url="https://api.deepseek.com",
                     models=("deepseek-flash",), api_key="ds-key"),
            Provider(id="acme", label="Acme", base_url="https://api.example.com",
                     models=("m2",), api_key="acme-key"),
        ),
    )
    seen: dict[str, object] = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        seen["url"] = url
        seen["model"] = (json or {}).get("model")
        return FakeResponse("A")

    monkeypatch.setattr(ai_module.requests, "post", fake_post)
    assert AIClient(settings).ask("hi").strip() == "A"
    assert seen == {"url": "https://api.example.com/chat/completions", "model": "m2"}

    switched = AISettings(enabled=True, provider_id="deepseek", model="deepseek-flash",
                          providers=settings.providers)
    AIClient(switched).ask("hi")
    assert seen["url"] == "https://api.deepseek.com/chat/completions"


def test_provider_without_a_key_fails_closed(settings_root):
    settings = AISettings(
        enabled=True,
        provider_id="acme",
        model="m1",
        providers=(Provider(id="acme", label="Acme", base_url="https://api.example.com",
                            models=("m1",), api_key=""),),
    )
    with pytest.raises(AIError) as caught:
        AIClient(settings).ask("hello")
    assert caught.value.code == ERROR_AI_DISABLED


def test_settings_without_any_provider_fails_closed():
    with pytest.raises(AIError) as caught:
        AIClient(AISettings(enabled=True)).ask("hello")
    assert caught.value.code == ERROR_AI_DISABLED


def test_the_file_on_disk_never_contains_a_top_level_key(settings_root):
    save_settings({"enabled": True, "provider_id": "acme",
                   "providers": [_provider("acme", key="acme-key")]})
    raw = json.loads((settings_root / "StudyFlow" / ai_module.SETTINGS_FILENAME).read_text("utf-8"))
    assert "api_key" not in raw
    assert raw["providers"][0]["api_key"] == "acme-key"
    assert raw["provider_id"] == "acme"


class CatalogueResponse:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def iter_content(self, *, chunk_size):
        encoded = json.dumps(self.payload).encode()
        return (encoded[i:i+chunk_size] for i in range(0, len(encoded), chunk_size))


def test_model_discovery_accepts_a_draft_and_does_not_save_or_expose_the_key(settings_root, monkeypatch):
    from studyflow.services.bridge import dispatch

    def fake_get(url, **kwargs):
        assert url == "https://api.example.com/v1/models"
        assert kwargs["headers"]["Authorization"] == "Bearer draft-key"
        assert kwargs["stream"] and not kwargs["allow_redirects"]
        return CatalogueResponse(payload={"data": [
            {"id": "vendor/b"}, {"id": "a"}, {"id": "a"}, {"id": "draft-key"}, {"id": "bad\nmodel"},
            {"id": "c" * 121}, {}, None,
        ]})

    monkeypatch.setattr(ai_module.requests, "get", fake_get)
    provider = {"id": "acme", "base_url": "https://api.example.com/v1/chat/completions/", "api_key": "draft-key"}
    reply = dispatch({"id": "list", "version": 1, "operation": "xuexitong.ai.models.list", "provider": provider})
    assert reply == {"id": "list", "ok": True, "data": {"models": ["a", "vendor/b"]}}
    assert not load_settings().providers


class ChatResponse:
    def __init__(self, status, payload):
        self.status_code = status
        self.payload = payload

    def json(self):
        return self.payload


def test_connectivity_probe_uses_the_draft_key_and_returns_model_and_latency(settings_root, monkeypatch):
    from studyflow.services.bridge import dispatch

    seen = {}

    def fake_post(url, **kwargs):
        seen["url"] = url
        seen["json"] = kwargs["json"]
        seen["headers"] = kwargs["headers"]
        return ChatResponse(200, {"choices": [{"message": {"content": "OK"}}]})

    monkeypatch.setattr(ai_module.requests, "post", fake_post)
    reply = dispatch({"id": "probe", "version": 1, "operation": "xuexitong.ai.test",
                      "provider": {"id": "acme", "base_url": "https://api.example.com/v1/chat/completions",
                                   "api_key": "draft-key", "model": "vendor/model"}})
    assert reply["ok"] is True
    assert reply["data"]["model"] == "vendor/model"
    assert isinstance(reply["data"]["latency_ms"], int)
    assert reply["data"]["reply"] == "OK"
    assert seen["url"] == "https://api.example.com/v1/chat/completions"
    assert seen["headers"]["Authorization"] == "Bearer draft-key"
    assert seen["json"]["model"] == "vendor/model"
    assert not load_settings().providers


@pytest.mark.parametrize("status,code", [
    (401, ai_module.ERROR_TEST_AUTH), (403, ai_module.ERROR_TEST_AUTH),
    (404, ai_module.ERROR_TEST_MODEL), (500, ai_module.ERROR_TEST_UNAVAILABLE)])
def test_connectivity_probe_reports_specific_failures(status, code, monkeypatch):
    monkeypatch.setattr(ai_module.requests, "post",
                        lambda *args, **kwargs: ChatResponse(status, {"secret": "must-not-return"}))
    with pytest.raises(AIError, match=code):
        ai_module.test_connection(_provider() | {"model": "vendor/model"})


def test_key_can_be_saved_before_selecting_a_model_and_reused_for_same_endpoint(settings_root, monkeypatch):
    from studyflow.services.bridge import dispatch

    provider = _provider(key="first-key", models=(), url="https://api.example.com/v1")
    reply = dispatch({"id": "save", "version": 1, "operation": "xuexitong.ai.settings.save",
                      "settings": {"enabled": False, "providers": [provider]}})
    assert reply["ok"] and reply["data"]["providers"][0]["has_api_key"]
    assert "first-key" not in json.dumps(reply)
    assert load_settings().active.api_key == "first-key"

    def fake_get(url, **kwargs):
        assert url == "https://api.example.com/v1/models"
        assert kwargs["headers"]["Authorization"] == "Bearer first-key"
        return CatalogueResponse(payload={"data": [{"id": "chosen"}]})

    monkeypatch.setattr(ai_module.requests, "get", fake_get)
    assert ai_module.discover_models({"id": "acme", "base_url": "https://api.example.com/v1/models"}) == ["chosen"]
    with pytest.raises(AIError, match=ai_module.ERROR_AI_KEY_REQUIRED):
        ai_module.discover_models({"id": "acme", "base_url": "https://other.example.com/v1"})
    changed = save_settings({"enabled": False, "providers": [_provider(key="", url="https://other.example.com")]})
    assert changed.active.api_key == ""


@pytest.mark.parametrize("status,code", [(302, ai_module.ERROR_MODELS_UNAVAILABLE),
    (401, ai_module.ERROR_MODELS_AUTH), (403, ai_module.ERROR_MODELS_AUTH),
    (404, ai_module.ERROR_MODELS_UNSUPPORTED), (429, ai_module.ERROR_MODELS_UNAVAILABLE)])
def test_model_catalogue_errors_are_specific_and_do_not_echo_response(status, code, monkeypatch):
    monkeypatch.setattr(ai_module.requests, "get", lambda *args, **kwargs: CatalogueResponse(status, {"secret": "must-not-return"}))
    with pytest.raises(AIError, match=code):
        ai_module.discover_models(_provider())


def test_oversize_or_unwritable_save_never_replaces_previous_value(settings_root, monkeypatch):
    initial = {"providers": [_provider(key="initial")]}
    save_settings(initial)
    with monkeypatch.context() as scoped:
        scoped.setattr(ai_module, "SETTINGS_LIMIT_BYTES", 300)
        with pytest.raises(AIError, match=ai_module.ERROR_AI_INVALID):
            save_settings({"providers": [_provider(key="x" * 300)]})
    def fail_replace(*_args):
        raise PermissionError("path must not leak")
    monkeypatch.setattr(ai_module.os, "replace", fail_replace)
    with pytest.raises(AIError, match=ai_module.ERROR_AI_STORAGE):
        save_settings({"providers": [_provider(key="replacement")]})
    assert load_settings().active.api_key == "initial"
    assert not list(ai_module._settings_path().parent.glob("*.tmp"))


def test_image_mime_is_read_from_magic_bytes():
    assert ai_module._image_mime(b"\x89PNG\r\n\x1a\n....") == "image/png"
    assert ai_module._image_mime(b"\xff\xd8\xff\xe0....") == "image/jpeg"
    assert ai_module._image_mime(b"GIF89a....") == "image/gif"
    assert ai_module._image_mime(b"RIFF\x00\x00\x00\x00WEBP") == "image/webp"
