"""任务类型筛选：浏览器只做非媒体任务，媒体固定交给本地心跳。

_run_point 决定每个任务点要不要处理，模式来自 IPC options，因此非法值必须
回落到 all 而不是抛异常；这里只钉住决策，不驱动真实页面。
"""
from __future__ import annotations

import io
import json
import threading
from types import SimpleNamespace

import pytest

from studyflow.platforms.xuexitong.browser import ai, engine
from studyflow.services import bridge

from studyflow.platforms.xuexitong.browser.chaoxing import (
    KIND_AUDIO,
    KIND_DOCUMENT,
    KIND_PRACTICE,
    KIND_QUIZ,
    KIND_VIDEO,
)
from studyflow.platforms.xuexitong.browser.engine import (
    TASK_MODE_ALL,
    TASK_MODE_DOCUMENT,
    TASK_MODE_QUIZ,
    AutomationEngine,
)


def test_default_options_run_every_task_kind():
    assert AutomationEngine._normalise_options({})["task_mode"] == TASK_MODE_ALL


@pytest.mark.parametrize("mode", [TASK_MODE_ALL, TASK_MODE_DOCUMENT, TASK_MODE_QUIZ])
def test_known_task_modes_survive_normalisation(mode):
    assert AutomationEngine._normalise_options({"task_mode": mode})["task_mode"] == mode


def test_unknown_task_mode_falls_back_to_all():
    assert AutomationEngine._normalise_options({"task_mode": "exercises"})["task_mode"] == TASK_MODE_ALL


def test_concurrency_is_clamped_and_defaults_to_two():
    document = {"task_mode": TASK_MODE_DOCUMENT}
    assert AutomationEngine._normalise_options(document)["concurrency"] == 2
    assert AutomationEngine._normalise_options({**document, "concurrency": 9})["concurrency"] == 4
    assert AutomationEngine._normalise_options({**document, "concurrency": 0})["concurrency"] == 1
    assert AutomationEngine._normalise_options({**document, "concurrency": "bad"})["concurrency"] == 2


@pytest.mark.parametrize("mode", [TASK_MODE_QUIZ])
def test_quiz_tasks_are_forced_to_one_tab(mode):
    """习题与「全部任务」都含习题：多标签会被平台当成重复登录。"""
    options = AutomationEngine._normalise_options(
        {"task_mode": mode, "concurrency": 4, "windowless": True})
    assert options["concurrency"] == 1
    assert options["windowless"] is False


def test_all_tasks_keep_chapter_concurrency_but_need_a_window():
    options = AutomationEngine._normalise_options(
        {"task_mode": TASK_MODE_ALL, "concurrency": 3, "windowless": True})
    assert options["concurrency"] == 3
    assert options["windowless"] is False


def test_document_runs_may_be_windowless():
    options = AutomationEngine._normalise_options(
        {"task_mode": TASK_MODE_DOCUMENT, "windowless": True})
    assert options["windowless"] is True
    assert options["concurrency"] == 2


def test_quiz_mode_ignores_non_quiz_task_points(monkeypatch):
    """只做习题时不再枚举/跳过视频、文档，任务总数只算习题。"""
    run = AutomationEngine(account="fixture-account")
    run._course_id = "1:2:3"
    run._options = run._normalise_options(
        {"task_mode": TASK_MODE_QUIZ, "quiz_mode": "assist"})
    points = [
        SimpleNamespace(uid="v", label="视频", kind=KIND_VIDEO, done=False, tab_index=1),
        SimpleNamespace(uid="q", label="测验", kind=KIND_QUIZ, done=False, tab_index=2),
    ]
    monkeypatch.setattr(engine, "unfinished_task_points", lambda _site: list(points))
    handled: list[str] = []
    monkeypatch.setattr(run, "_run_point",
                        lambda _site, _control, point, _options, **_kw:
                        handled.append(point.kind) or "answered")
    site = SimpleNamespace(open_course=lambda *_args: None,
                           is_chapter_finished=lambda: False)
    store = SimpleNamespace(save=lambda _progress: None)
    progress = SimpleNamespace(is_completed=lambda _id: False,
                               mark_completed=lambda _id: None)

    run._process_chapter(site, engine.TaskControl(), {"id": "c1", "title": "章"},
                         run._options, store, progress)

    assert handled == [KIND_QUIZ]
    assert run._task_total == 1
    assert run.status()["stats"].get("skipped", 0) == 0


def test_all_mode_skips_media_points(monkeypatch):
    """浏览器「全部其它任务」不再打开视频/音频，任务总数只算它负责的项。"""
    run = AutomationEngine(account="fixture-account")
    run._course_id = "1:2:3"
    run._options = run._normalise_options({"task_mode": TASK_MODE_ALL, "concurrency": 2})
    points = [
        SimpleNamespace(uid="v1", label="视频", kind=KIND_VIDEO, done=False, tab_index=1),
        SimpleNamespace(uid="a1", label="音频", kind=KIND_AUDIO, done=False, tab_index=2),
        SimpleNamespace(uid="d1", label="文档", kind=KIND_DOCUMENT, done=False, tab_index=3),
        SimpleNamespace(uid="q1", label="测验", kind=KIND_QUIZ, done=False, tab_index=4),
    ]
    monkeypatch.setattr(engine, "unfinished_task_points", lambda _site: list(points))
    handled: list[str] = []
    monkeypatch.setattr(run, "_run_point",
                        lambda _site, _control, point, _options, **_kw:
                        handled.append(point.kind) or "completed")
    monkeypatch.setattr(engine, "chapter_completion", lambda _site: (2, 2))
    site = SimpleNamespace(open_course=lambda *_args: None,
                           is_chapter_finished=lambda: False)
    store = SimpleNamespace(save=lambda _progress: None)
    progress = SimpleNamespace(is_completed=lambda _id: False,
                               mark_completed=lambda _id: None)

    run._process_chapter(site, engine.TaskControl(), {"id": "c1", "title": "第一章"},
                         run._options, store, progress)

    assert handled == [KIND_DOCUMENT, KIND_QUIZ]
    assert run.status()["media"] == []
    assert run.status()["chapters"][0]["task_total"] == 2


def test_platform_completed_chapters_are_not_opened(monkeypatch):
    """目录里已打勾的章节不再打开，本地存档落后时也不会重做。"""
    run = AutomationEngine(account="fixture-account")
    run._course_id = "1:2:3"
    run._options = run._normalise_options(
        {"task_mode": TASK_MODE_QUIZ, "quiz_mode": "assist"})
    nodes = [
        {"chapter_id": "c1", "title": "一", "unfinished": False},
        {"chapter_id": "c2", "title": "二", "unfinished": True},
        {"chapter_id": "c3", "title": "三", "unfinished": None},
    ]
    monkeypatch.setattr(run, "_chapters",
                        lambda _site: [dict(node, id=node["chapter_id"]) for node in nodes])
    monkeypatch.setattr(engine.progress_store, "ProgressStore",
                        lambda _account: SimpleNamespace(load=lambda _cid: SimpleNamespace(
                            is_completed=lambda _id: False)))
    seen: list[str] = []
    monkeypatch.setattr(run, "_process_chapter",
                        lambda _site, _control, chapter, _options, _store, _progress:
                        seen.append(str(chapter["id"])))
    site = SimpleNamespace(course_title=lambda: "课程",
                           chapter_nodes=lambda: [],
                           open_course=lambda *_args: None)

    run._drive(site, engine.TaskControl())

    assert seen == ["c2", "c3"]
    assert any("跳过平台已完成的章节" in entry["message"]
               for entry in run.logs()["entries"])


def test_local_progress_does_not_hide_chapters_with_pending_points(monkeypatch):
    """本地存档说完成、平台却还有待完成任务点时，必须继续处理而不是跳过。"""
    run = AutomationEngine(account="fixture-account")
    run._course_id = "1:2:3"
    run._options = run._normalise_options({"task_mode": TASK_MODE_DOCUMENT, "concurrency": 1})
    points = [SimpleNamespace(uid="d1", label="文档", kind=KIND_DOCUMENT, done=False, tab_index=1)]
    monkeypatch.setattr(engine, "unfinished_task_points", lambda _site: list(points))
    handled: list[str] = []
    monkeypatch.setattr(run, "_run_point",
                        lambda _site, _control, point, _options, **_kw:
                        handled.append(point.kind) or "completed")
    monkeypatch.setattr(engine, "chapter_completion", lambda _site: (1, 1))
    site = SimpleNamespace(open_course=lambda *_args: None,
                           is_chapter_finished=lambda: False)
    store = SimpleNamespace(save=lambda _progress: None)
    progress = SimpleNamespace(is_completed=lambda _id: True,
                               mark_completed=lambda _id: None)

    run._process_chapter(
        site, engine.TaskControl(),
        {"id": "c22", "title": "2.2 校园常见的火灾隐患", "unfinished": True},
        run._options, store, progress,
    )

    assert handled == [KIND_DOCUMENT]
    assert run.status()["stats"].get("skipped", 0) == 0


def test_chapters_are_dispatched_to_parallel_tabs(monkeypatch):
    """Three chapters must overlap, not wait for one another."""
    run = AutomationEngine(account="fixture-account")
    run._course_id = "1:2:3"
    run._options = run._normalise_options({"concurrency": 3, "task_mode": TASK_MODE_DOCUMENT})
    chapters = [{"id": "c1", "title": "一"}, {"id": "c2", "title": "二"},
                {"id": "c3", "title": "三"}]
    monkeypatch.setattr(run, "_chapters", lambda _site: list(chapters))
    monkeypatch.setattr(engine.progress_store, "ProgressStore",
                        lambda _account: SimpleNamespace(load=lambda _cid: SimpleNamespace(
                            is_completed=lambda _id: False)))
    barrier = threading.Barrier(3)
    seen: list[str] = []

    def worker(_control, chapter, _options, _store, _progress):
        seen.append(str(chapter["id"]))
        barrier.wait(timeout=5)

    monkeypatch.setattr(run, "_process_chapter_in_tab", worker)
    site = SimpleNamespace(course_title=lambda: "课程",
                           chapter_nodes=lambda: [],
                           open_course=lambda *_args: None)
    run._drive(site, engine.TaskControl())

    assert sorted(seen) == ["c1", "c2", "c3"]


@pytest.mark.parametrize(
    ("mode", "wanted", "rejected"),
    [
        (TASK_MODE_QUIZ, (KIND_QUIZ, KIND_PRACTICE), (KIND_VIDEO, KIND_AUDIO, KIND_DOCUMENT)),
        (TASK_MODE_DOCUMENT, (KIND_DOCUMENT,), (KIND_VIDEO, KIND_AUDIO, KIND_QUIZ, KIND_PRACTICE)),
        (TASK_MODE_ALL, (KIND_DOCUMENT, KIND_QUIZ, KIND_PRACTICE), (KIND_VIDEO, KIND_AUDIO)),
    ],
)
def test_task_mode_selects_the_task_kinds(mode, wanted, rejected):
    for kind in wanted:
        assert AutomationEngine._task_wanted(kind, mode) is True
    for kind in rejected:
        assert AutomationEngine._task_wanted(kind, mode) is False


def test_all_mode_never_claims_media():
    for kind in (KIND_VIDEO, KIND_AUDIO):
        assert AutomationEngine._task_wanted(kind, TASK_MODE_ALL) is False
    for kind in (KIND_DOCUMENT, KIND_QUIZ, KIND_PRACTICE):
        assert AutomationEngine._task_wanted(kind, TASK_MODE_ALL) is True


@pytest.fixture
def automation_ipc(monkeypatch, tmp_path):
    monkeypatch.setenv("STUDYFLOW_DATA_DIR", str(tmp_path))
    run = AutomationEngine()
    monkeypatch.setattr(bridge, "_engine", lambda: run)
    monkeypatch.setattr(run, "_attach", lambda _control: pytest.fail("no real browser"))

    def dispatch(operation, **fields):
        return bridge.dispatch({"id": "test-run", "version": 1,
                                "operation": "xuexitong.automation." + operation, **fields})

    return run, dispatch


def _save_ai(key):
    ai.save_settings({"enabled": True, "base_url": "https://fixture.invalid/v1",
                      "model": "fixture-model", "api_key": key})


@pytest.mark.parametrize(("settings", "mode", "code"), [
    ("missing", "auto", ai.ERROR_AI_DISABLED),
    ("valid", "off", ai.ERROR_AI_DISABLED),
    ("missing-key", "assist", ai.ERROR_AI_KEY_REQUIRED),
    ("corrupt", "auto", ai.ERROR_AI_UNAVAILABLE),
])
def test_quiz_start_rejects_local_preflight_before_worker(automation_ipc, settings, mode, code):
    run, dispatch = automation_ipc
    if settings == "corrupt":
        ai._settings_path().write_text("invalid-private-fixture", encoding="utf-8")
    elif settings in ("valid", "missing-key"):
        _save_ai("private-fixture-key" if settings == "valid" else "")
    assert dispatch("start", course_id="1:2:3", options={"task_mode": "quiz", "quiz_mode": mode}) == {
        "id": "test-run", "ok": False, "error": code,
    }
    assert run.state == engine.STATE_IDLE
    assert run.status()["task_mode"] == ""
    assert run._thread is None
    assert run.logs() == {"run_id": None, "entries": []}


def test_quiz_start_and_controls_are_scoped_to_current_run(automation_ipc, monkeypatch):
    run, dispatch = automation_ipc
    _save_ai("private-fixture-key")
    entered, release = threading.Event(), threading.Event()

    def attach(control):
        entered.set()
        assert release.wait(5)
        control.throw_if_stopped()
        pytest.fail("test must stop before course operations")

    monkeypatch.setattr(run, "_attach", attach)
    options = {"task_mode": "quiz", "quiz_mode": "auto"}
    reply = dispatch("start", course_id="1:2:3", options=options)
    assert reply["ok"]
    rid = reply["data"]["run_id"]
    thread = run._thread
    assert thread is not None
    try:
        assert entered.wait(3)
        status = dispatch("status")["data"]
        assert (status["run_id"], status["course_id"], status["task_mode"]) == (rid, "1:2:3", "quiz")
        assert dispatch("logs")["data"]["run_id"] == rid
        assert dispatch("start", course_id="1:2:3", options=options)["error"] == engine.ERROR_ALREADY_RUNNING
        stale = "f" * (len(rid) - 1) + ("e" if rid.endswith("f") else "f")
        for verb in ("pause", "resume", "stop"):
            assert dispatch(verb, run_id=stale)["error"] == engine.ERROR_RUN_ID_MISMATCH
            assert dispatch(verb)["error"] == "XUEXITONG_RUN_ID_REQUIRED"
        assert run.state == engine.STATE_RUNNING
        assert not run._control.stopped and not run._control.paused
        assert dispatch("pause", run_id=rid)["data"]["state"] == engine.STATE_PAUSED
        assert dispatch("resume", run_id=rid)["data"]["state"] == engine.STATE_RUNNING
        assert dispatch("stop", run_id=rid)["data"]["state"] == engine.STATE_STOPPING
    finally:
        run.stop()
        release.set()
        thread.join(timeout=3)
    assert not thread.is_alive()
    assert run.state == engine.STATE_DONE


def test_non_quiz_start_does_not_preflight_ai_and_can_retry_thread_failure(automation_ipc, monkeypatch):
    run, dispatch = automation_ipc
    monkeypatch.setattr(engine, "load_settings", lambda: pytest.fail("unexpected AI settings access"))
    monkeypatch.setattr(run, "_run", lambda: None)

    def no_thread(_self):
        raise RuntimeError("private-fixture-thread-diagnostic")

    options = {"task_mode": "document", "quiz_mode": "auto"}
    baseline = run.status()
    with monkeypatch.context() as failure:
        failure.setattr(threading.Thread, "start", no_thread)
        assert dispatch("start", course_id="1:2:3", options=options) == {
            "id": "test-run", "ok": False, "error": engine.ERROR_AUTOMATION_FAILED,
        }
    assert run.status() == baseline
    assert run.logs() == {"run_id": None, "entries": []}
    assert dispatch("start", course_id="1:2:3", options=options)["ok"]
    run._thread.join(timeout=3)
    assert run.status()["task_mode"] == "document"


def test_unexpected_start_failure_is_safe_and_keeps_jsonl_alive(automation_ipc, monkeypatch):
    run, _ = automation_ipc

    def broken_start(_payload):
        raise OSError("private-fixture-error")

    monkeypatch.setattr(run, "start", broken_start)
    requests = [
        {"id": "attempt", "version": 1, "operation": "xuexitong.automation.start", "course_id": "1:2:3"},
        {"id": "still-alive", "version": 1, "operation": "ping"},
    ]
    raw = "\n".join(map(json.dumps, requests)).encode("utf-8")
    monkeypatch.setattr(bridge.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(raw)))
    output = io.StringIO()
    assert bridge.main(output) == 0
    reply, ping = map(json.loads, output.getvalue().splitlines())
    assert reply == {"id": "attempt", "ok": False, "error": engine.ERROR_AUTOMATION_FAILED}
    assert ping == {"id": "still-alive", "ok": True, "data": {"version": 1, "service": "studyflow"}}
