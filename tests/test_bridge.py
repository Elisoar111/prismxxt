from studyflow.services import bridge
from studyflow.services.bridge import dispatch


def test_ping():
    assert dispatch({"id": "a", "version": 1, "operation": "ping"})["data"]["version"] == 1


def test_status_contract():
    result = dispatch({"id": "b", "version": 1, "operation": "platform.status"})
    assert result["ok"]
    # Xuexitong is the only served platform; a retired platform must not reappear.
    assert [p["platform"] for p in result["data"]] == ["xuexitong"]
    assert all(isinstance(p["connected"], bool) for p in result["data"])


def test_unknown_platform():
    result = dispatch({"id": "c", "version": 1, "operation": "courses.list", "platform": "unknown"})
    assert result["error"] == "UNKNOWN_PLATFORM"


def test_rejects_unrecognized_request():
    assert dispatch({"id": "d", "version": 1, "operation": "delete.all"})["error"] == "UNKNOWN_OPERATION"


def test_retired_platform_operations_stay_unknown():
    for operation in ("zhidao.progress.sync", "zhidao.course.detail", "yuketang.progress",
                      "yuketang.course.detail", "ucampus.session.clear"):
        result = dispatch({"id": "retired", "version": 1, "operation": operation})
        assert result == {"id": "retired", "ok": False, "error": "UNKNOWN_OPERATION"}, result


def test_studyflow_consent_bridge_reads_and_persists_acceptance(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    status = dispatch({"id": "c1", "version": 1, "operation": "studyflow.consent.status"})
    assert status["ok"] and status["data"]["accepted"] is False

    accepted = dispatch({"id": "c2", "version": 1, "operation": "studyflow.consent.accept"})
    assert accepted["ok"] and accepted["data"]["accepted"] is True
    assert accepted["data"]["accepted_at"]

    # Acceptance must survive a fresh read of the stored record.
    reread = dispatch({"id": "c3", "version": 1, "operation": "studyflow.consent.status"})
    assert reread["data"] == accepted["data"]


def test_main_keeps_diagnostics_off_jsonl_stdout(monkeypatch, capsys):
    import io
    from types import SimpleNamespace

    request = {"id": "noisy-1", "version": 1, "operation": "ping"}
    monkeypatch.setattr(
        bridge.sys,
        "stdin",
        SimpleNamespace(buffer=io.BytesIO((__import__("json").dumps(request) + "\n").encode())),
    )

    def noisy_dispatch(value):
        print("diagnostic that must not enter JSONL")
        return {"id": value["id"], "ok": True, "data": {"version": 1}}

    monkeypatch.setattr(bridge, "dispatch", noisy_dispatch)
    protocol = io.StringIO()
    assert bridge.main(protocol) == 0

    rows = protocol.getvalue().splitlines()
    assert len(rows) == 1
    assert __import__("json").loads(rows[0]) == {
        "id": "noisy-1", "ok": True, "data": {"version": 1}
    }
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "diagnostic that must not enter JSONL" in captured.err
