"""长驻 Sidecar 心跳桥接层离线验证：不发真实请求、不写用户目录。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from studyflow.services import xuexitong_heartbeat_bridge as bridge  # noqa: E402


class FakeService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def handle(self, operation: str, payload: dict | None = None) -> dict:
        self.calls.append((operation, dict(payload or {})))
        return {"ok": True, "operation": operation, "echo": dict(payload or {})}

    def wait(self, timeout: float = 5.0) -> bool:
        self.calls.append(("__wait__", {"timeout": timeout}))
        return True


class TestHeartbeatBridge(unittest.TestCase):
    def setUp(self) -> None:
        self._original = bridge._SERVICE
        self.fake = FakeService()
        bridge._SERVICE = self.fake

    def tearDown(self) -> None:
        bridge._SERVICE = self._original

    def test_non_heartbeat_operation_is_not_intercepted(self) -> None:
        self.assertIsNone(bridge.dispatch("courses.list", {"platform": "xuexitong"}))
        self.assertEqual(self.fake.calls, [])

    def test_course_id_is_mapped_to_course_key(self) -> None:
        result = bridge.dispatch("xuexitong.heartbeat.start", {
            "id": "req-1", "version": 1,
            "operation": "xuexitong.heartbeat.start",
            "course_id": "100001:200002:300003",
            "speed": 1.5, "jobs": 2,
            "settings": {"playback_speed": 1.5},
        })
        self.assertTrue(result["ok"])
        operation, payload = self.fake.calls[0]
        self.assertEqual(operation, "xuexitong.heartbeat.start")
        self.assertEqual(payload["course_key"], "100001:200002:300003")
        self.assertNotIn("course_id", payload)
        self.assertNotIn("id", payload)
        self.assertNotIn("version", payload)
        self.assertEqual(payload["speed"], 1.5)

    def test_control_operations_forward_run_id(self) -> None:
        bridge.dispatch("xuexitong.heartbeat.pause", {
            "operation": "xuexitong.heartbeat.pause", "run_id": "aabbcc",
        })
        self.assertEqual(self.fake.calls[0][1]["run_id"], "aabbcc")

    def test_public_controls_require_valid_run_id(self) -> None:
        for operation in ("xuexitong.heartbeat.pause", "xuexitong.heartbeat.resume",
                          "xuexitong.heartbeat.stop"):
            for run_id in (None, "", "previous-run", 123, "a" * 65):
                request = {"operation": operation}
                if run_id is not None:
                    request["run_id"] = run_id
                result = bridge.dispatch(operation, request)
                self.assertEqual(result, {"ok": False, "error": "XUEXITONG_RUN_ID_REQUIRED"})
        self.assertEqual(self.fake.calls, [])

    def test_main_dispatch_uses_persistent_heartbeat_service(self) -> None:
        from studyflow.services.bridge import dispatch as app_dispatch
        response = app_dispatch({
            "id": "hb-ipc-1", "version": 1,
            "operation": "xuexitong.heartbeat.status",
            "course_id": "100001:200002:300003",
        })
        self.assertTrue(response["ok"])
        self.assertEqual(response["id"], "hb-ipc-1")
        self.assertEqual(self.fake.calls[0][0], "xuexitong.heartbeat.status")

    def test_credentials_change_resets_persistent_worker(self) -> None:
        self.assertTrue(bridge.reset_for_credentials_change())
        self.assertIsNone(bridge._SERVICE)
        operations = [name for name, _payload in self.fake.calls]
        self.assertIn("xuexitong.heartbeat.stop", operations)
        self.assertIn("__wait__", operations)

    def test_graceful_stop_waits_for_queue_before_returning(self) -> None:
        result = bridge.dispatch("xuexitong.heartbeat.stop", {
            "id": "shutdown-test", "version": 1,
            "operation": "xuexitong.heartbeat.stop", "graceful": True,
        })
        self.assertTrue(result["ok"])
        self.assertEqual([name for name, _payload in self.fake.calls],
                         ["xuexitong.heartbeat.stop", "__wait__"])

    def test_shutdown_stops_and_waits(self) -> None:
        bridge.shutdown()
        operations = [name for name, _payload in self.fake.calls]
        self.assertIn("xuexitong.heartbeat.stop", operations)
        self.assertIn("__wait__", operations)

    def test_state_path_is_user_scoped_and_versioned(self) -> None:
        path = bridge.state_path().replace("\\", "/")
        self.assertTrue(path.endswith("StudyFlow/xuexitong-heartbeat-state-v2.json"))


class TestLoginBridge(unittest.TestCase):
    """The three sign-in operations must reach the login service and keep its codes."""

    def _dispatch(self, **extra) -> dict:
        from studyflow.services.bridge import dispatch
        return dispatch({"id": "login-ipc", "version": 1, **extra})

    def test_session_login_routes_phone_and_password_to_the_service(self) -> None:
        from unittest.mock import patch
        from studyflow.services import xuexitong_login
        with patch.object(xuexitong_login, "sign_in", return_value={
            "connected": True, "already": False, "account": "166****0152",
            "display_name": "张三", "uid": "405236802", "remembered": True,
        }) as sign_in:
            response = self._dispatch(operation="xuexitong.session.login",
                                      phone="16656080152", password="secret", remember=True)
        self.assertTrue(response["ok"])
        self.assertEqual(response["data"]["uid"], "405236802")
        sign_in.assert_called_once()
        args, kwargs = sign_in.call_args
        self.assertEqual(args[:2], ("16656080152", "secret"))
        self.assertTrue(kwargs["remember"])
        self.assertFalse(kwargs["force"])

    def test_session_login_rejects_a_short_phone_without_touching_the_browser(self) -> None:
        from unittest.mock import patch
        from studyflow.services import xuexitong_login
        with patch.object(xuexitong_login, "_page") as page:
            response = self._dispatch(operation="xuexitong.session.login",
                                      phone="1234", password="secret")
        self.assertEqual(response, {"id": "login-ipc", "ok": False, "error": "INVALID_XUEXITONG_LOGIN"})
        page.assert_not_called()

    def test_session_login_reports_the_service_error_code(self) -> None:
        from unittest.mock import patch
        from studyflow.platforms.xuexitong.browser import login as browser_login
        from studyflow.services import xuexitong_login
        with patch.object(xuexitong_login, "sign_in",
                          side_effect=browser_login.LoginError("XUEXITONG_LOGIN_REJECTED", "tip")):
            response = self._dispatch(operation="xuexitong.session.login",
                                      phone="16656080152", password="secret")
        self.assertEqual(response["error"], "XUEXITONG_LOGIN_REJECTED")

    def test_session_login_saved_and_account_are_served(self) -> None:
        from unittest.mock import patch
        from studyflow.services import xuexitong_login
        with patch.object(xuexitong_login, "sign_in_saved", return_value={
            "connected": True, "already": False, "account": "166****0152",
            "display_name": "", "uid": "405236802", "remembered": True,
        }):
            saved = self._dispatch(operation="xuexitong.session.login.saved")
        self.assertTrue(saved["ok"])
        with patch.object(xuexitong_login, "account_payload", return_value={
            "remembered": False, "phone": "", "connected": False, "uid": "",
        }):
            account = self._dispatch(operation="xuexitong.session.account")
        self.assertEqual(account["data"], {"remembered": False, "phone": "",
                                          "connected": False, "uid": ""})


if __name__ == "__main__":
    unittest.main(verbosity=2)
