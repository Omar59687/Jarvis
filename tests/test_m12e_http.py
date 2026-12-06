from __future__ import annotations

import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest

from jarvis_core.storage import Database, WorkspaceKind
from jarvis_core.windows_automation import (
    ApplicationGrant,
    WindowsApplicationAdapter,
    WindowsPersonalActionDispatcher,
    WindowsUIAutomationAdapter,
)
from prototypes.m03_b1.service import LocalChatServer


class M12EHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(Path(self.tmp.name) / "assistant.sqlite")
        self.db.initialize()
        self.workspace = self.db.create_workspace("Personal", WorkspaceKind.PERSONAL, "alice")
        executable = Path(self.tmp.name) / "editor.exe"
        executable.write_bytes(b"fixture")

        class Process:
            pid = 501
            def poll(self):
                return None

        applications = WindowsApplicationAdapter(
            {"editor": ApplicationGrant("editor", executable)},
            process_factory=lambda *args, **kwargs: Process(),
            windows_platform=True,
        )
        dispatcher = WindowsPersonalActionDispatcher(
            applications,
            WindowsUIAutomationAdapter(applications, runner=lambda *args, **kwargs: None,
                                       windows_platform=True),
        )
        self.server = LocalChatServer(
            0, generator=None, model=None, provider_name="test", pairing_code="123456",
            database=self.db, actor_id="alice", personal_action_dispatcher=dispatcher,
        )
        self.port = self.server.server_address[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        status, data, cookie = self.request("POST", "/api/v1/session/pair", {"pairing_code": "123456"})
        self.assertEqual(status, 200)
        self.cookie = cookie.split(";", 1)[0]
        self.csrf = data["csrf_token"]
        self.assertEqual(self.request("PUT", "/api/v1/session/workspace",
                                      {"workspace_id": self.workspace.id}, auth=True)[0], 200)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def request(self, method, path, body=None, *, auth=False):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Host": f"127.0.0.1:{self.port}", "Origin": self.origin}
        if auth and hasattr(self, "cookie"):
            headers.update({"Cookie": self.cookie, "X-Jarvis-CSRF": self.csrf})
        if body is not None:
            headers["Content-Type"] = "application/json"
        connection.request(method, path, body=json.dumps(body).encode() if body is not None else None,
                           headers=headers)
        response = connection.getresponse()
        result = response.read()
        cookie = response.getheader("Set-Cookie", "")
        connection.close()
        return response.status, json.loads(result) if result else {}, cookie

    def test_personal_task_route_requires_session_csrf_and_selected_scope(self):
        status, _, _ = self.request("POST", "/api/v1/personal/tasks", {"title": "Fixture"})
        self.assertEqual(status, 401)
        status, _, _ = self.request("POST", "/api/v1/personal/tasks", {"title": "Fixture"}, auth=True)
        self.assertEqual(status, 201)
        status, data, _ = self.request("GET", "/api/v1/personal/tasks", auth=True)
        self.assertEqual(status, 200)
        self.assertEqual(data["tasks"][0]["title"], "Fixture")

    def test_personal_reminder_delivery_is_opt_in_and_acknowledgement_is_scoped(self):
        status, data, _ = self.request(
            "POST", "/api/v1/personal/tasks",
            {"title": "Synthetic reminder", "due_at": "2020-01-01T09:00:00+00:00"},
            auth=True,
        )
        self.assertEqual(status, 201)
        reminder_id = data["task"]["id"]
        status, data, _ = self.request("GET", "/api/v1/personal/reminders", auth=True)
        self.assertEqual(status, 200)
        self.assertEqual(data["reminders"][0]["id"], reminder_id)
        status, data, _ = self.request("GET", "/api/v1/personal/preferences", auth=True)
        self.assertEqual(status, 200)
        self.assertFalse(data["preferences"]["notifications_enabled"])
        status, _, _ = self.request(
            "POST", f"/api/v1/personal/reminders/{reminder_id}/ack", {}, auth=True,
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.request("GET", "/api/v1/personal/reminders", auth=True)[1]["reminders"], [])

    def test_authenticated_exact_preview_confirmation_dispatches_only_registered_action(self):
        status, data, _ = self.request(
            "POST", "/api/v1/personal/actions/preview",
            {"action_kind": "application",
             "request": {"application_id": "editor", "operation": "launch"}},
            auth=True,
        )
        self.assertEqual(status, 201)
        preview = data["preview"]
        status, result, _ = self.request(
            "POST", f"/api/v1/personal/actions/{preview['id']}/confirm",
            {"sha256": preview["sha256"], "confirmed": True},
            auth=True,
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["result"]["process_id"], 501)
        status, _, _ = self.request(
            "POST", f"/api/v1/personal/actions/{preview['id']}/confirm",
            {"sha256": preview["sha256"], "confirmed": True},
            auth=True,
        )
        self.assertEqual(status, 409)

    def test_personal_workflow_route_uses_mission_service_without_authorizing_execution(self):
        status, data, _ = self.request(
            "POST", "/api/v1/personal/workflows",
            {"goal": "Plan a synthetic weekly review",
             "idempotency_key": "m12e-http-workflow-01", "confirmed": True},
            auth=True,
        )
        self.assertEqual(status, 201)
        self.assertEqual(data["workflow"]["state"], "awaiting_authorization")
        self.assertTrue(data["workflow"]["steps"])
