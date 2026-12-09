"""Synthetic-only DPAPI handoff and visible browser lifecycle tests."""
from __future__ import annotations

import os
import socket
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from studyflow.platforms.xuexitong import credentials
from studyflow.platforms.xuexitong.browser import cdp, engine, launcher, session_handoff as handoff
from studyflow.services import session_storage


class Connection:
    def __init__(self, cookies=None, *, audit=None, fail_after_set=None, targets=None):
        self.cookies = cookies or []
        self.targets = targets
        self.audit = audit if audit is not None else []
        self.fail_after_set = fail_after_set

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def call(self, method, params=None, **_kw):
        self.audit.append((method, params))
        if method == "Network.getCookies":
            return {"cookies": self.cookies}
        if method == "Storage.setCookies":
            if self.fail_after_set:
                self.fail_after_set()
            return {}
        if method == "Target.getTargets":
            return {"targetInfos": list(self.targets or [])}
        if method == "Target.createTarget":
            if self.targets is not None:
                self.targets.append({"type": "page", "url": params["url"], "targetId": "course-target"})
            return {"targetId": "course-target"}
        if method == "Target.closeTarget" and self.targets is not None:
            self.targets[:] = [tab for tab in self.targets if tab["targetId"] != params["targetId"]]
        return {}


def cookie(name, value, domain=".chaoxing.com", **overrides):
    return {"name": name, "value": value, "domain": domain, "path": "/", "secure": True,
            "httpOnly": True, "session": True, "expires": -1, "priority": "High",
            "sourceScheme": "Secure", "sourcePort": 443} | overrides


def test_fresh_launch_closes_every_startup_page_before_showing_the_course():
    """Edge can add its own new-tab page next to the requested URL."""
    targets = [
        {"type": "page", "url": "about:blank", "targetId": "blank"},
        {"type": "page", "url": "edge://newtab/", "targetId": "edge-newtab"},
        {"type": "page", "url": "chrome-extension://abc/start.html", "targetId": "extension"},
    ]
    conn = Connection(targets=targets)
    assert launcher._navigate(conn, "https://i.chaoxing.com/", discard_initial_blank=True) == "course-target"
    assert [tab["targetId"] for tab in targets] == ["course-target"]
    assert not any(tab["url"].startswith(("about:blank", "edge://", "chrome-extension://"))
                   for tab in targets)


def test_reused_browser_closes_internal_new_tab_but_keeps_worker_blank_tabs():
    """Parallel chapter workers park on about:blank; only internal pages are disposable."""
    targets = [
        {"type": "page", "url": "about:blank", "targetId": "worker-blank"},
        {"type": "page", "url": "edge://newtab/", "targetId": "edge-newtab"},
    ]
    conn = Connection(targets=targets)
    assert launcher._navigate(conn, "https://i.chaoxing.com/", discard_initial_blank=False) == "course-target"
    assert {tab["targetId"] for tab in targets} == {"worker-blank", "course-target"}


@pytest.fixture
def primary(monkeypatch, tmp_path):
    monkeypatch.setenv("STUDYFLOW_DATA_DIR", str(tmp_path))
    events = []

    def fake_dpapi(data, *, protect):
        events.append(protect)
        if protect:
            return b"synthetic-dpapi:" + bytes(b ^ 0xA5 for b in data)
        assert data.startswith(b"synthetic-dpapi:")
        return bytes(b ^ 0xA5 for b in data.removeprefix(b"synthetic-dpapi:"))

    monkeypatch.setattr(handoff.dpapi_storage, "crypt", fake_dpapi)
    monkeypatch.setattr(session_storage, "crypt", fake_dpapi)
    credentials._store().save("_uid=123; auth=synthetic-primary")
    return events


def test_capture_and_hydrate_exact_first_party_cookie_scope(primary):
    expires = time.time() + 1200
    host_cookie = cookie("auth-host", "synthetic-host", "i.chaoxing.com", path="/base", sameSite="Lax",
                         session=False, expires=expires)
    domain_cookie = cookie("auth-domain", "synthetic-domain", path="/mooc-ans", sameSite="None")
    ignored = [cookie("external", "synthetic-not-first-party", "chaoxing.com.evil.test"),
               cookie("external", "synthetic-not-first-party", "notchaoxing.com"),
               cookie("partitioned", "synthetic-other", partitionKey={"topLevelSite": "https://other.test"}),
               cookie("opaque", "synthetic-other", partitionKeyOpaque=True),
               cookie("expired", "synthetic-old", session=False, expires=time.time() - 1)]
    source = Connection([cookie("_uid", "123"), host_cookie, domain_cookie, *ignored])
    assert handoff.capture(SimpleNamespace(connection=source), "123") is True
    [(method, requested)] = source.audit
    assert method == "Network.getCookies"
    assert requested["urls"] and all(urlsplit(u).hostname.endswith(".chaoxing.com") for u in requested["urls"])
    blob = handoff._path().read_bytes()
    assert b"synthetic-host" not in blob and b"synthetic-primary" not in blob
    snapshot = handoff.load()
    assert snapshot is not None and "synthetic" not in repr(snapshot)
    target = Connection()
    assert handoff.apply(target, snapshot)
    [(method, params)] = target.audit
    assert method == "Storage.setCookies"
    by_name = {c["name"]: c for c in params["cookies"]}
    assert set(by_name) == {"_uid", "auth-host", "auth-domain"}
    assert by_name["auth-host"] == {
        "name": "auth-host", "value": "synthetic-host", "url": "https://i.chaoxing.com/",
        "path": "/base", "secure": True, "httpOnly": True, "sameSite": "Lax", "expires": expires,
        "priority": "High", "sourceScheme": "Secure", "sourcePort": 443,
    }
    assert by_name["auth-domain"] == {
        "name": "auth-domain", "value": "synthetic-domain", "url": "https://chaoxing.com/",
        "domain": ".chaoxing.com", "path": "/mooc-ans", "secure": True, "httpOnly": True,
        "sameSite": "None", "priority": "High", "sourceScheme": "Secure", "sourcePort": 443,
    }
    assert True in primary and False in primary


def test_same_uid_different_session_or_logout_cannot_reuse_snapshot(primary):
    page = SimpleNamespace(connection=Connection([cookie("_uid", "123")]))
    assert handoff.capture(page, "123")
    snapshot = handoff.load()
    assert snapshot is not None
    credentials._store().save("_uid=123; auth=changed-primary")
    assert handoff.load() is None
    target = Connection()
    assert not handoff.apply(target, snapshot)
    assert target.audit == []
    credentials._store().save("_uid=123; auth=synthetic-primary")
    assert handoff.load()
    handoff.clear()
    handoff.clear()
    assert handoff.load() is None


def test_capture_rejects_mismatched_ambiguous_or_unreadable_source(primary, monkeypatch):
    for cookies in ([cookie("_uid", "999")], [cookie("_uid", "123"), cookie("UID", "999")],
                    [cookie("_uid", "123", "chaoxing.com.other.test")]):
        assert not handoff.capture(SimpleNamespace(connection=Connection(cookies)), "123")
    source = Connection([cookie("_uid", "123")])
    assert not handoff.capture(SimpleNamespace(connection=source), "999")
    assert source.audit == []

    def fail(*_args, **_kwargs):
        raise cdp.CDPError(cdp.ERROR_CALL_FAILED, "synthetic secret diagnostic")

    monkeypatch.setattr(source, "call", fail)
    assert not handoff.capture(SimpleNamespace(connection=source), "123")
    assert not handoff._path().exists()


def test_binding_changed_during_install_is_detected(primary):
    assert handoff.capture(SimpleNamespace(connection=Connection([cookie("_uid", "123")])), "123")
    snapshot = handoff.load()
    assert snapshot is not None
    target = Connection(fail_after_set=lambda: credentials._store().save("_uid=567; auth=new-primary"))
    assert not handoff.apply(target, snapshot)


class Child:
    pid = 4200

    def __init__(self):
        self.exit = None
        self.targets = [{"type": "page", "url": "about:blank", "targetId": "blank"}]

    def poll(self):
        return self.exit

    def wait(self, *_args, **_kw):
        self.exit = 0
        return 0

    def terminate(self):
        self.exit = -1


@pytest.fixture
def fake_visible(monkeypatch, primary):
    audit = []
    children = []

    def spawn(args, **_kwargs):
        child = Child()
        children.append(child)
        audit.append(("Popen", args))
        assert "--remote-debugging-port=0" in args
        profile = next(arg.split("=", 1)[1] for arg in args if arg.startswith("--user-data-dir="))
        Path(profile, "DevToolsActivePort").write_text("54421\n/devtools/browser/12345678-1234-1234-1234-123456789abc\n")
        return child

    monkeypatch.setattr(launcher, "_OWNED", {})
    monkeypatch.setattr(launcher, "find_browser", lambda: ("chrome", "synthetic-chrome.exe"))
    monkeypatch.setattr(launcher.subprocess, "Popen", spawn)
    monkeypatch.setattr(launcher, "_verified_websocket", lambda port, child:
                        f"ws://127.0.0.1:{port}/devtools/browser/12345678-1234-1234-1234-123456789abc"
                        if port == 54421 and child.poll() is None else None)
    monkeypatch.setattr(launcher, "_listener_is_child", lambda _port, child: child.poll() is None)
    monkeypatch.setattr(cdp, "Connection", lambda *_a, **_k: Connection(audit=audit, targets=children[-1].targets))
    monkeypatch.setattr(cdp, "available", lambda _port: any(child.poll() is None for child in children))
    return audit, children


def test_visible_launch_hydrates_before_url_and_normal_exit_cleans_profile(fake_visible):
    audit, children = fake_visible
    assert handoff.capture(SimpleNamespace(connection=Connection([cookie("_uid", "123")])), "123")
    status = launcher.launch(engine.START_URL)
    assert status["running"]
    assert "synthetic-primary" not in repr(status)
    assert [entry[0] for entry in audit] == [
        "Popen", "Storage.setCookies", "Target.getTargets", "Target.createTarget", "Target.closeTarget",
    ]
    assert audit[0][1][-1] == "about:blank"
    temp = launcher._OWNED[cdp.DEFAULT_PORT].temporary_profile
    assert temp and temp.is_dir() and temp != launcher.profile_dir()
    assert launcher.prepare_automation(engine.START_URL) is None  # avoid replacing a live rotated cookie jar
    assert sum(name == "Storage.setCookies" for name, _ in audit) == 1
    launcher.close_temporary()
    assert children[0].poll() == 0 and not temp.exists()
    assert "Browser.close" in [entry[0] for entry in audit]


def test_running_owned_browser_recovers_missing_learning_tab_without_touching_other_pages(fake_visible):
    audit, children = fake_visible
    launcher.launch(engine.START_URL)
    child = children[0]
    other_page = {"type": "page", "url": "https://chaoxing.com.fixture.invalid/", "targetId": "other"}
    child.targets[:] = [other_page]
    before = len(audit)
    assert launcher.status()["running"]
    assert launcher.prepare_automation(engine.START_URL) == "course-target"
    assert children == [child] and child.poll() is None
    assert audit[before:] == [("Target.getTargets", None), ("Target.createTarget", {"url": engine.START_URL})]
    assert other_page in child.targets
    before = len(audit)
    assert launcher.prepare_automation(engine.START_URL) is None
    assert audit[before:] == [("Target.getTargets", None)]
    launcher.close()


def test_new_session_does_not_merge_into_existing_visible_profile(fake_visible):
    audit, children = fake_visible
    assert handoff.capture(SimpleNamespace(connection=Connection([cookie("_uid", "123")])), "123")
    launcher.launch(engine.START_URL)
    previous = launcher._OWNED[cdp.DEFAULT_PORT].temporary_profile
    credentials._store().save("_uid=432; auth=another-synthetic")
    assert handoff.capture(SimpleNamespace(connection=Connection([cookie("_uid", "432")])), "432")
    assert launcher.prepare_automation(engine.START_URL) == "course-target"
    second = launcher._OWNED[cdp.DEFAULT_PORT].temporary_profile
    assert previous and not previous.exists() and second and second != previous
    assert children[0].poll() == 0 and children[1].poll() is None
    assert [p["cookies"][0]["value"] for name, p in audit if name == "Storage.setCookies"] == ["123", "432"]
    launcher.close_temporary()


def test_foreign_default_listener_never_becomes_the_automation_browser(fake_visible, monkeypatch):
    audit, children = fake_visible
    monkeypatch.setattr(cdp, "available", lambda _port: pytest.fail("foreign port probed"))
    assert not launcher.status()["running"]
    assert not launcher.automation_targets()
    assert launcher.close() == {"closed": False}
    status = launcher.launch(engine.START_URL)
    assert status["running"] and status["port"] == 54421
    assert launcher.automation_targets()[0].websocket_url.startswith("ws://127.0.0.1:54421/")
    assert launcher.close(status["port"]) == {"closed": True}
    assert children[0].poll() is not None and any(method == "Browser.close" for method, _ in audit)


def test_unverified_child_never_gets_session_or_course(fake_visible, monkeypatch):
    audit, children = fake_visible
    assert handoff.capture(SimpleNamespace(connection=Connection([cookie("_uid", "123")])), "123")
    monkeypatch.setattr(launcher, "_listener_is_child", lambda *_args: False)
    with pytest.raises(cdp.CDPError, match=launcher.ERROR_LAUNCH_FAILED):
        launcher.launch(engine.START_URL)
    assert [m for m, _ in audit] == ["Popen"]
    assert not launcher._OWNED and children[0].poll() is not None


@pytest.mark.skipif(os.name != "nt", reason="requires the Windows TCP owner table")
def test_windows_loopback_listener_must_match_the_live_child_pid():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        current = SimpleNamespace(pid=os.getpid(), poll=lambda: None)
        wrong = SimpleNamespace(pid=os.getpid() + 1, poll=lambda: None)
        exited = SimpleNamespace(pid=os.getpid(), poll=lambda: 0)
        assert launcher._listener_is_child(port, current)
        assert not launcher._listener_is_child(port, wrong)
        assert not launcher._listener_is_child(port, exited)


def test_automation_attaches_only_new_page_for_handoff(monkeypatch):
    audit = []
    port = cdp.DEFAULT_PORT
    good = cdp.Target("owned-page", engine.START_URL, "", "page", "ws://127.0.0.1:9333/devtools/page/owned-page")
    other = cdp.Target("other-page", engine.START_URL, "", "page", "ws://127.0.0.1:9333/devtools/page/other-page")
    monkeypatch.setattr(launcher, "prepare_automation", lambda url, port: audit.append((url, port)) or "owned-page")
    monkeypatch.setattr(launcher, "automation_targets", lambda port: audit.append(port) or [other, good])
    conn = SimpleNamespace(call=lambda *a, **kw: {"result": {"value": True}})
    monkeypatch.setattr(cdp, "Connection", lambda ws, **kw: audit.append(ws) or conn)
    monkeypatch.setattr(cdp, "Page", lambda connection: "page" if connection is conn else None)
    run = engine.AutomationEngine(port)
    assert run._attach(run._control) == ("page", conn)
    assert audit == [(engine.START_URL, port), port, good.websocket_url]
    assert not run._is_learning_page("https://chaoxing.com.other.test/")
    assert not run._is_learning_page("https://other.test/chaoxing.com/")


def test_attach_failure_exposes_code_not_private_cdp_diagnostic(monkeypatch):
    target = cdp.Target("owned-page", engine.START_URL, "", "page", "ws://127.0.0.1:9333/devtools/page/owned-page")
    monkeypatch.setattr(launcher, "prepare_automation", lambda *_: target.target_id)
    monkeypatch.setattr(launcher, "automation_targets", lambda _port: [target])
    monkeypatch.setattr(engine, "ATTACH_SECONDS", 0.01)

    def reject_connection(_url, **kw):
        raise cdp.CDPError(cdp.ERROR_TIMEOUT, "private-fixture-cdp-diagnostic")

    monkeypatch.setattr(cdp, "Connection", reject_connection)
    run = engine.AutomationEngine()
    run._run()
    assert run.status()["error"] == cdp.ERROR_TIMEOUT
    assert run.state == engine.STATE_ERROR
    assert "private-fixture-cdp-diagnostic" not in repr((run.status(), run.logs()))
