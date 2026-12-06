from __future__ import annotations

import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest

from jarvis_core.storage import Database, WorkspaceKind
from prototypes.m03_b1.service import LocalChatServer


class M12EHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(Path(self.tmp.name) / "assistant.sqlite")
        self.db.initialize()
        self.workspace = self.db.create_workspace("Personal", WorkspaceKind.PERSONAL, "alice")
        self.server = LocalChatServer(
            0, generator=None, model=None, provider_name="test", pairing_code="123456",
            database=self.db, actor_id="alice",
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
