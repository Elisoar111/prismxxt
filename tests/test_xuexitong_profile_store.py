"""The cached portrait must never share a file with the encrypted session cookie."""
from __future__ import annotations

import json

from studyflow.platforms.xuexitong import credentials
from studyflow.services import session_storage, xuexitong_login


def test_the_profile_cache_is_not_the_session_store(tmp_path, monkeypatch):
    monkeypatch.setattr(xuexitong_login, "_profile_path", lambda: tmp_path / "profile.json")
    store = xuexitong_login._profile_store()
    xuexitong_login.save_profile("12", "测试昵称", "")

    assert (tmp_path / "profile.json").exists()
    assert not (tmp_path / "xuexitong.dpapi").exists()
    assert json.loads(xuexitong_login._JsonStore.load(store) or "{}")["name"] == "测试昵称"


def test_legacy_unbound_cache_never_renders(tmp_path, monkeypatch):
    monkeypatch.setattr(xuexitong_login, "_profile_path", lambda: tmp_path / "profile.json")
    (tmp_path / "profile.json").write_text('{"name":"Old","avatar":""}', encoding="utf-8")
    assert xuexitong_login.load_profile("12") == {"name": "", "avatar": ""}


def test_a_second_account_gets_its_own_file():
    primary = session_storage._file_name("xuexitong", credentials.SERVICE, credentials.ACCOUNT)
    remembered = session_storage._file_name("xuexitong", xuexitong_login.REMEMBER_SERVICE,
                                            xuexitong_login.REMEMBER_ACCOUNT)

    assert primary == "xuexitong.dpapi"
    assert remembered != primary
    assert remembered.startswith("xuexitong-") and remembered.endswith(".dpapi")


def test_the_json_store_tolerates_a_corrupt_file(tmp_path):
    path = tmp_path / "profile.json"
    path.write_text("{not json", encoding="utf-8")
    store = xuexitong_login._JsonStore(path, validate=json.loads)

    assert store.load() is None


def test_the_json_store_clear_removes_the_file(tmp_path):
    path = tmp_path / "profile.json"
    store = xuexitong_login._JsonStore(path)
    store.save('{"name": "x", "avatar": ""}')
    store.clear()

    assert not path.exists()
    assert store.load() is None
