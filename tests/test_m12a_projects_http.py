"""Authenticated loopback HTTP tests for M12-A project intelligence endpoints and preserved gates."""
from __future__ import annotations

import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest

from jarvis_core.model_provider import GenerationResult
from jarvis_core.storage import Database, WorkspaceKind
from prototypes.m03_b1.service import LocalChatServer


class _FakeProvider:
    def generate(self, model: str, prompt: str, *, system: str | None = None, settings=None, timeout=None) -> GenerationResult:
        return GenerationResult(model=model, text="{}", done=True)


class M12AProjectsHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.db = Database(self.root / "jarvis.sqlite3")
        self.db.initialize()
        self.ws = self.db.create_workspace("Engineering", WorkspaceKind.PROJECT, "alice")
        self.service = LocalChatServer(
            0,
            generator=_FakeProvider(),
            model="qwen3.5-4b",
            provider_name="stub",
            pairing_code="123456",
            database=self.db,
            actor_id="alice",
        )
        self.port = self.service.server_address[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.service.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)
        self.cookie, self.csrf = self._pair_and_select_workspace()

    def _stop_server(self) -> None:
        self.service.shutdown()
        self.service.server_close()
        self.thread.join(timeout=3)

    def _req(self, method: str, path: str, body: dict | None = None, *, cookie: str | None = None, csrf: str | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Host": f"127.0.0.1:{self.port}", "Origin": self.origin}
        if cookie:
            headers["Cookie"] = cookie
        if csrf:
            headers["X-Jarvis-CSRF"] = csrf
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        set_cookie = resp.getheader("Set-Cookie")
        conn.close()
        return resp.status, json.loads(raw) if raw else {}, set_cookie

    def _pair_and_select_workspace(self) -> tuple[str, str]:
        status, data, set_cookie = self._req("POST", "/api/v1/session/pair", {"pairing_code": "123456"})
        self.assertEqual(status, 200)
        cookie = set_cookie.split(";", 1)[0]
        csrf = data["csrf_token"]
        status, _, _ = self._req(
            "PUT", "/api/v1/session/workspace", {"workspace_id": self.ws.id}, cookie=cookie, csrf=csrf
        )
        self.assertEqual(status, 200)
        return cookie, csrf

    def test_project_lifecycle_discussion_memory_and_plan_approval_http(self) -> None:
        # Unauthenticated request rejected
        status, _, _ = self._req("GET", "/api/v1/projects")
        self.assertEqual(status, 401)

        # Discuss & persist a project idea
        status, data, _ = self._req(
            "POST", "/api/v1/projects/discuss",
            {"idea": "Create a local-first Python task manager with SQLite.", "persist": True},
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(status, 201)
        project = data["overview"]["project"]
        pid = project["id"]
        self.assertEqual(project["plan_status"], "proposed")

        # List & get overview
        status, listed, _ = self._req("GET", "/api/v1/projects", cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertEqual(len(listed["projects"]), 1)

        # Approve exact plan snapshot -> must not grant execution
        status, approved, _ = self._req(
            "POST", f"/api/v1/projects/{pid}/plan/approve",
            {
                "expected_plan_revision": project["plan_revision"],
                "expected_plan_sha256": project["plan_sha256"],
                "confirmed": True,
            },
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(status, 200)
        self.assertEqual(approved["project"]["plan_status"], "approved")
        self.assertFalse(approved["authority_boundary"]["grants_execution"])
        self.assertFalse(approved["authority_boundary"]["grants_github_write"])

        # Add & retrieve bounded project context and memory
        status, mem_resp, _ = self._req(
            "POST", f"/api/v1/projects/{pid}/memories",
            {"kind": "fact", "title": "Constraint", "content": "Must run within 8 GB VRAM."},
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(status, 201)
        mem_id = mem_resp["memory"]["id"]

        status, ctx, _ = self._req("GET", f"/api/v1/projects/{pid}/context?q=VRAM&max_chars=2000", cookie=self.cookie)
        self.assertEqual(status, 200)
        self.assertTrue(ctx["untrusted_data"])
        self.assertEqual(len(ctx["memories"]), 1)

        # Delete memory
        status, del_resp, _ = self._req(
            "DELETE", f"/api/v1/projects/{pid}/memories/{mem_id}", cookie=self.cookie, csrf=self.csrf
        )
        self.assertEqual(status, 200)
        self.assertTrue(del_resp["deleted"])

        # Task completion without verification returns 409
        status, _, _ = self._req(
            "POST", f"/api/v1/projects/{pid}/tasks",
            {"action": "update", "task_key": "T-001", "status": "completed"},
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(status, 409)

    def test_strict_boolean_and_input_validation_on_project_routes(self) -> None:
        status, created, _ = self._req(
            "POST", "/api/v1/projects",
            {"name": "Strict Validation Project"},
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(status, 201)
        pid = created["project"]["id"]

        status, _, _ = self._req(
            "POST", f"/api/v1/projects/{pid}/tasks",
            {"task_key": "T-001", "title": "Verify strict booleans"},
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(status, 201)

        # String "false", string "0", integer 1, and missing "passed" must all be rejected with HTTP 400
        for bad_payload in (
            {"action": "verify", "task_key": "T-001", "kind": "unit_test", "summary": "bad", "passed": "false"},
            {"action": "verify", "task_key": "T-001", "kind": "unit_test", "summary": "bad", "passed": "0"},
            {"action": "verify", "task_key": "T-001", "kind": "unit_test", "summary": "bad", "passed": 1},
            {"action": "verify", "task_key": "T-001", "kind": "unit_test", "summary": "missing passed"},
        ):
            st, _, _ = self._req(
                "POST", f"/api/v1/projects/{pid}/tasks", bad_payload,
                cookie=self.cookie, csrf=self.csrf,
            )
            self.assertEqual(st, 400, f"Expected 400 for {bad_payload}")

        # Actual JSON false is accepted and recorded as failed (does NOT authorize completion)
        st, resp, _ = self._req(
            "POST", f"/api/v1/projects/{pid}/tasks",
            {"action": "verify", "task_key": "T-001", "kind": "unit_test", "summary": "tests failed", "passed": False},
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 200)
        self.assertFalse(resp["task"]["verified"])
        self.assertIs(resp["task"]["verification_evidence"][-1]["passed"], False)
        st, _, _ = self._req(
            "POST", f"/api/v1/projects/{pid}/tasks",
            {"action": "update", "task_key": "T-001", "status": "completed"},
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 409)

        # Untrusted agent_report over HTTP cannot authorize completion
        st, resp, _ = self._req(
            "POST", f"/api/v1/projects/{pid}/tasks",
            {
                "action": "verify", "task_key": "T-001", "kind": "unit_test",
                "summary": "agent says ok", "passed": True, "provenance": "agent_report",
            },
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 200)
        self.assertFalse(resp["task"]["verified"])
        st, _, _ = self._req(
            "POST", f"/api/v1/projects/{pid}/tasks",
            {"action": "update", "task_key": "T-001", "status": "completed"},
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 409)

        # Forging verified_execution over HTTP is rejected with 403 (requires trusted internal verifier)
        st, _, _ = self._req(
            "POST", f"/api/v1/projects/{pid}/tasks",
            {
                "action": "verify", "task_key": "T-001", "kind": "unit_test",
                "summary": "forged verified exec", "passed": True, "provenance": "verified_execution",
            },
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 403)

        # Valid authenticated human_attestation over HTTP permits completion
        st, resp, _ = self._req(
            "POST", f"/api/v1/projects/{pid}/tasks",
            {
                "action": "verify", "task_key": "T-001", "kind": "unit_test",
                "summary": "owner verified", "passed": True, "provenance": "human_attestation",
            },
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 200)
        self.assertTrue(resp["task"]["verified"])
        st, done_resp, _ = self._req(
            "POST", f"/api/v1/projects/{pid}/tasks",
            {"action": "update", "task_key": "T-001", "status": "completed"},
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 200)
        self.assertEqual(done_resp["task"]["status"], "completed")

        # Adjacent M12-A routes reject permissive boolean coercion & malformed inputs
        st, _, _ = self._req(
            "POST", "/api/v1/projects/discuss",
            {"idea": "Build a CLI", "use_local_model": "false"},
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 400)
        st, _, _ = self._req(
            "POST", "/api/v1/projects/discuss",
            {"idea": "Build a CLI", "persist": "true"},
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 400)
        st, _, _ = self._req(
            "POST", f"/api/v1/projects/{pid}/docs/propose",
            {"allow_conflicts": "false"},
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 400)
        st, _, _ = self._req(
            "GET", "/api/v1/projects?include_archived=banana",
            cookie=self.cookie,
        )
        self.assertEqual(st, 400)
        st, _, _ = self._req(
            "POST", f"/api/v1/projects/{pid}/plan/approve",
            {"expected_plan_revision": True, "expected_plan_sha256": "a" * 64, "confirmed": True},
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 400)
        st, _, _ = self._req(
            "POST", f"/api/v1/projects/{pid}/plan/approve",
            {"expected_plan_revision": 1, "expected_plan_sha256": "a" * 64, "confirmed": "true"},
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 400)

    def test_existing_security_gates_preserved(self) -> None:
        # Production engineering execution remains disabled (HTTP 423)
        status, data, _ = self._req(
            "POST", f"/api/v1/engineering/jobs/{'a' * 32}/execute",
            {"confirmed": True},
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(status, 423)
        self.assertEqual(data.get("error"), "real_execution_disabled")


if __name__ == "__main__":
    unittest.main()
