from __future__ import annotations

import http.client
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest

from jarvis_core import Database, GenerationResult, Permission, WorkspaceKind
from prototypes.m03_b1.service import LocalChatServer


class _SeqProvider:
    timeout = 60.0

    def __init__(self, *responses: str):
        self.responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def generate(self, prompt, model, *, system_prompt=None, temperature=0.0, max_output_tokens=1024, timeout=None):
        self.calls.append((prompt, model))
        if not self.responses:
            raise AssertionError("unexpected provider call")
        return GenerationResult(model, self.responses.pop(0), True)


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "app.py").write_text("def status():\n    return 'ok'\n", encoding="utf-8")
    (repo_dir / "README.md").write_text("# Atlas Service\n", encoding="utf-8")
    for args in (
        ("init", "-q"),
        ("config", "user.email", "m13b@example.invalid"),
        ("config", "user.name", "M13-B"),
        ("add", "."),
        ("commit", "-qm", "init"),
    ):
        subprocess.run(["git", "-C", str(repo_dir), *args], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


class M13BWorkflowsHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db_path = self.root / "state.sqlite3"
        self.db = Database(self.db_path)
        self.db.initialize()
        self.workspace = self.db.create_workspace("M13-B HTTP WS", WorkspaceKind.PROJECT, "alice")
        self.approved = self.root / "approved-root"
        self.approved.mkdir()
        self.approved_root = self.db.register_approved_root("alice", self.workspace.id, self.approved)
        self.repo_dir = self.approved / "atlas-service"
        _init_git_repo(self.repo_dir)

        self.provider = _SeqProvider()
        self.server = LocalChatServer(
            0, generator=self.provider, model="synthetic-local",
            provider_name="test", pairing_code="pair-code",
            database=self.db, actor_id="alice",
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)
        self.port = self.server.server_address[1]
        self.origin = f"http://127.0.0.1:{self.port}"

        self.project = self.server.projects.create_project("alice", self.workspace.id, "Atlas Platform")
        self.server.projects.add_task("alice", self.project.id, "T-1", "Verify M13-B", workspace_id=self.workspace.id)
        reg = self.server.developer.register("alice", self.workspace.id, self.approved_root.id, self.repo_dir, confirmed=True)
        self.repo = self.server.developer.index("alice", self.workspace.id, reg.id)

        st, paired, headers = self.request("POST", "/api/v1/session/pair", {"pairing_code": "pair-code"})
        self.assertEqual(st, 200, paired)
        self.cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.csrf = paired["csrf_token"]
        st, _, _ = self.request("PUT", "/api/v1/session/workspace", {"workspace_id": self.workspace.id})
        self.assertEqual(st, 200)

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def request(self, method: str, path: str, payload=None, *, with_auth: bool = True, with_csrf: bool = True):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        headers = {"Host": f"127.0.0.1:{self.port}", "Origin": self.origin}
        if with_auth and hasattr(self, "cookie"):
            headers["Cookie"] = self.cookie
            if with_csrf:
                headers["X-Jarvis-CSRF"] = self.csrf
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        if body is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        out_headers = dict(resp.getheaders())
        conn.close()
        return resp.status, (json.loads(raw) if raw else {}), out_headers

    def test_end_to_end_5_step_workflow_pause_bypass_block_and_auto_continue(self):
        plan_json = json.dumps({
            "schema_version": 1,
            "steps": [
                {"step_key": "s1", "step_kind": "project.get", "arguments": {"project_id": self.project.id}, "depends_on": []},
                {"step_key": "s2", "step_kind": "repository.analyze", "arguments": {"repository_id": self.repo.id}, "depends_on": ["s1"]},
                {"step_key": "s3", "step_kind": "development.plan", "arguments": {"goal": "Plan Atlas updates"}, "depends_on": ["s1", "s2"]},
                {"step_key": "s4", "step_kind": "folder.create", "arguments": {"root_id": self.approved_root.id, "relative_path": "m13b-output"}, "depends_on": ["s3"]},
                {"step_key": "s5", "step_kind": "workspace.current", "arguments": {}, "depends_on": ["s4"]},
            ],
        })
        dev_plan_json = json.dumps({
            "schema_version": 1,
            "subtasks": [
                {
                    "id": "step-01",
                    "title": "Review Atlas Platform scope",
                    "goal": "Check T-1 and atlas-service status() endpoint.",
                    "acceptance_condition": "Scope verified against indexed snapshot.",
                    "required_capabilities": [],
                    "dependencies": [],
                },
            ],
        })
        self.provider.responses.extend([plan_json, dev_plan_json])

        st, body, _ = self.request(
            "POST", "/api/v1/workflows/from-message",
            {"goal": "Inspect Atlas Platform, analyze atlas-service, plan, create m13b-output, confirm workspace."},
        )
        self.assertEqual(st, 201, body)
        wf = body["workflow"]
        self.assertEqual(wf["state"], "awaiting_approval")
        steps = {s["step_key"]: s for s in wf["steps"]}
        self.assertEqual(steps["s3"]["state"], "succeeded")
        self.assertEqual(steps["s3"]["result"]["provenance"]["planner"], "local_model")
        self.assertEqual(steps["s3"]["result"]["provenance"]["attempts"], 1)
        self.assertEqual(steps["s4"]["state"], "awaiting_approval")
        self.assertEqual(steps["s5"]["state"], "pending")
        target = self.approved / "m13b-output"
        self.assertFalse(target.exists())

        # Standalone personal-action confirm & cancel MUST NOT bypass workflow approval!
        action_id = steps["s4"]["personal_action_id"]
        sha = steps["s4"]["approval_sha256"]
        st_bypass, bypass_body, _ = self.request(
            "POST", f"/api/v1/personal/actions/{action_id}/confirm",
            {"sha256": sha, "confirmed": True},
        )
        self.assertEqual(st_bypass, 409, bypass_body)
        self.assertEqual(bypass_body["error"], "workflow_action_requires_workflow_approval")
        self.assertFalse(target.exists())

        st_cancel_bypass, _, _ = self.request("POST", f"/api/v1/personal/actions/{action_id}/cancel", {})
        self.assertEqual(st_cancel_bypass, 409)

        # Authenticated workflow click approval applies folder creation and auto-continues s5!
        st_app, app_body, _ = self.request(
            "POST", f"/api/v1/workflows/{wf['id']}/steps/{steps['s4']['id']}/approve",
            {"sha256": sha, "confirmed": True},
        )
        self.assertEqual(st_app, 200, app_body)
        completed = app_body["workflow"]
        self.assertEqual(completed["state"], "completed")
        self.assertTrue(target.is_dir())
        final_steps = {s["step_key"]: s for s in completed["steps"]}
        self.assertEqual(final_steps["s5"]["state"], "succeeded")

        # GET workflow + events returns durable audit log
        st_get, get_body, _ = self.request("GET", f"/api/v1/workflows/{wf['id']}")
        self.assertEqual(st_get, 200, get_body)
        self.assertGreaterEqual(len(get_body["events"]), 6)

    def test_auth_csrf_and_cancellation_enforcement(self):
        st_unauth, _, _ = self.request("GET", "/api/v1/workflows", with_auth=False)
        self.assertEqual(st_unauth, 401)
        st_nocsrf, _, _ = self.request(
            "POST", "/api/v1/workflows/from-message", {"goal": "Check workspace"}, with_csrf=False,
        )
        self.assertEqual(st_nocsrf, 403)

        self.provider.responses.append(json.dumps({
            "schema_version": 1,
            "steps": [
                {"step_key": "s1", "step_kind": "folder.create", "arguments": {"root_id": self.approved_root.id, "relative_path": "never-created"}, "depends_on": []},
            ],
        }))
        st, body, _ = self.request("POST", "/api/v1/workflows/from-message", {"goal": "Create folder"})
        self.assertEqual(st, 201)
        wf_id = body["workflow"]["id"]

        st_c, cancel_body, _ = self.request("POST", f"/api/v1/workflows/{wf_id}/cancel", {})
        self.assertEqual(st_c, 200, cancel_body)
        self.assertEqual(cancel_body["workflow"]["state"], "cancelled")
        self.assertFalse((self.approved / "never-created").exists())

    def test_normal_chat_multi_step_objective_routes_to_workflow_supervisor_and_approves(self):
        route_json = json.dumps({
            "schema_version": 1,
            "intent": "workflow",
            "tool": "workflow.run",
            "arguments": {"goal": "Inspect Atlas Platform, analyze atlas-service, plan, create chat-wf-dir, confirm workspace."},
            "clarification": None,
            "reply": None,
        })
        plan_json = json.dumps({
            "schema_version": 1,
            "steps": [
                {"step_key": "s1", "step_kind": "project.get", "arguments": {"project_id": self.project.id}, "depends_on": []},
                {"step_key": "s2", "step_kind": "repository.analyze", "arguments": {"repository_id": self.repo.id}, "depends_on": ["s1"]},
                {"step_key": "s3", "step_kind": "development.plan", "arguments": {"goal": "Plan Atlas Platform updates"}, "depends_on": ["s1", "s2"]},
                {"step_key": "s4", "step_kind": "folder.create", "arguments": {"root_id": self.approved_root.id, "relative_path": "chat-wf-dir"}, "depends_on": ["s3"]},
                {"step_key": "s5", "step_kind": "workspace.current", "arguments": {}, "depends_on": ["s4"]},
            ],
        })
        dev_plan_json = json.dumps({
            "schema_version": 1,
            "subtasks": [
                {
                    "id": "step-01",
                    "title": "Review Atlas Platform and atlas-service",
                    "goal": "Inspect T-1 and status() in app.py.",
                    "acceptance_condition": "Findings recorded.",
                    "required_capabilities": [],
                    "dependencies": [],
                },
            ],
        })
        self.provider.responses.extend([route_json, plan_json, dev_plan_json])

        st, body, _ = self.request(
            "POST", "/api/v1/chat",
            {
                "message": "Inspect Atlas Platform, analyze atlas-service, prepare a plan, create chat-wf-dir inside approved-root, and confirm the current workspace.",
                "mode": "general",
            },
        )
        self.assertEqual(st, 200, body)
        self.assertEqual(body["intent_proposal"]["intent"], "workflow")
        self.assertEqual(body["intent_proposal"]["tool"], "workflow.run")
        self.assertEqual(body["tool_proposal"]["status"], "workflow_dispatched")
        wf = body["workflow"]
        self.assertEqual(wf["state"], "awaiting_approval")
        steps = {s["step_key"]: s for s in wf["steps"]}
        self.assertEqual(steps["s3"]["result"]["provenance"]["planner"], "local_model")
        self.assertEqual(steps["s4"]["state"], "awaiting_approval")
        target = self.approved / "chat-wf-dir"
        self.assertFalse(target.exists())

        # Approve via existing workflow approval endpoint -> creates folder & auto-continues s5!
        st_app, app_body, _ = self.request(
            "POST", f"/api/v1/workflows/{wf['id']}/steps/{steps['s4']['id']}/approve",
            {"sha256": steps["s4"]["approval_sha256"], "confirmed": True},
        )
        self.assertEqual(st_app, 200, app_body)
        self.assertEqual(app_body["workflow"]["state"], "completed")
        self.assertTrue(target.is_dir())

        # Verify ordinary conversation still stays single-call without creating a workflow.
        calls_before = len(self.provider.calls)
        self.provider.responses.append(json.dumps({
            "schema_version": 1,
            "intent": "conversation",
            "tool": None,
            "arguments": {},
            "clarification": None,
            "reply": "Hello! Ready to help.",
        }))
        st_chat, chat_body, _ = self.request("POST", "/api/v1/chat", {"message": "Hello", "mode": "general"})
        self.assertEqual(st_chat, 200, chat_body)
        self.assertEqual(chat_body["reply"], "Hello! Ready to help.")
        self.assertNotIn("workflow", chat_body)
        self.assertEqual(len(self.provider.calls) - calls_before, 1)


if __name__ == "__main__":
    unittest.main()
