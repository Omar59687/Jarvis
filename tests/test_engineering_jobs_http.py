from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from jarvis_core.coding_agents import CodingCapability, CodingCapabilityPolicy
from jarvis_core.developer import DeveloperRepositoryService
from jarvis_core.engineering_jobs import EngineeringJobService
from jarvis_core.engineering_runtime import ArtifactEntry, ExecutionResult
from jarvis_core.model_provider import GenerationResult
from jarvis_core.python_engineering import LocalPythonEngineeringAdapter
from jarvis_core.storage import Database, Permission, WorkspaceKind
from prototypes.m03_b1.service import API_PREFIX, make_server


class PlanProvider:
    timeout = 1.0

    def generate(self, prompt, model, **kwargs):
        return GenerationResult(model, json.dumps({
            "summary": "Check the synthetic calculation.",
            "steps": ["Inspect indexed Python source", "Run the fixed unit test suite"],
            "risks": [], "test_targets": ["test_math.py"],
        }), True)


class EngineeringJobsHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.db = Database(base / "jarvis.sqlite3")
        self.db.initialize()
        self.db.create_workspace("Engineering", WorkspaceKind.PROJECT, "alice", "workspace")
        approved = base / "approved"
        approved.mkdir()
        root = self.db.register_approved_root("alice", "workspace", approved)
        self.repo_path = approved / "repo"
        self.repo_path.mkdir()
        self._git("init", "-q")
        self._git("config", "user.name", "Synthetic")
        self._git("config", "user.email", "synthetic@example.invalid")
        (self.repo_path / "math.py").write_text("def total(xs): return sum(xs)\n", encoding="utf-8")
        (self.repo_path / "test_math.py").write_text("def test_total(): assert total([2]) == 2\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-qm", "baseline")
        repos = DeveloperRepositoryService(self.db)
        registered = repos.register("alice", "workspace", root.id, self.repo_path, confirmed=True)
        self.repository = repos.index("alice", "workspace", registered.id)
        policy = CodingCapabilityPolicy(self.db)
        for capability in (CodingCapability.READ_REPOSITORY_METADATA,
                           CodingCapability.READ_INDEXED_SOURCE):
            policy.grant("alice", "workspace", self.repository.id, "alice",
                         capability, confirmed=True)
        self.server = make_server(0, generator=PlanProvider(), model="qwen3.5-4b",
                                  actor_id="alice", database=self.db,
                                  pairing_code="synthetic-pair")
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        status, headers, body = self.request(f"{API_PREFIX}/session/pair", method="POST",
                                             payload={"pairing_code": "synthetic-pair"})
        self.assertEqual(status, 200)
        self.cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.csrf = json.loads(body)["csrf_token"]
        status, _, _ = self.request(f"{API_PREFIX}/session/workspace", method="PUT",
                                     payload={"workspace_id": "workspace"},
                                     cookie=self.cookie, csrf=self.csrf)
        self.assertEqual(status, 200)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp.cleanup()

    def _git(self, *args):
        subprocess.run(["git", "-C", str(self.repo_path), *args], check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def request(self, path, *, method="GET", payload=None, cookie=None, csrf=None):
        headers = {"Host": self.server.expected_host, "Origin": self.server.expected_origin}
        if cookie:
            headers["Cookie"] = cookie
        if csrf:
            headers["X-Jarvis-CSRF"] = csrf
        data = None
        if payload is not None:
            data = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        req = Request("http://" + self.server.expected_host + path, data=data,
                      headers=headers, method=method)
        try:
            with urlopen(req, timeout=15) as response:
                return response.status, response.headers, response.read()
        except HTTPError as response:
            with response:
                return response.code, response.headers, response.read()

    def test_authenticated_plan_approval_and_disabled_execution_are_scoped(self):
        base = f"{API_PREFIX}/engineering/jobs"
        status, _, _ = self.request(base, method="POST",
                                    payload={"repository_id": self.repository.id,
                                             "objective": "Check total calculation"},
                                    cookie=self.cookie)
        self.assertEqual(status, 403)
        status, _, body = self.request(base, method="POST",
                                       payload={"repository_id": self.repository.id,
                                                "objective": "Check total calculation"},
                                       cookie=self.cookie, csrf=self.csrf)
        self.assertEqual(status, 201, body.decode())
        job = json.loads(body)["job"]
        self.assertEqual(job["state"], "plan_ready")
        self.assertEqual(job["base_commit"], self.repository.head_commit)
        self.assertFalse(job["plan"] is None)
        status, _, body = self.request(base + "/" + job["id"] + "/authorize", method="POST",
                                       payload={"confirmed": True, "plan_sha256": job["plan_sha256"]},
                                       cookie=self.cookie, csrf=self.csrf)
        self.assertEqual(status, 200, body.decode())
        approved = json.loads(body)["job"]
        self.assertEqual(approved["state"], "authorized")
        self.assertEqual(approved["principal_id"], "alice")
        self.assertFalse(json.loads(body)["production_execution_enabled"])
        status, _, body = self.request(base + "/" + job["id"] + "/execute", method="POST",
                                       payload={"confirm": True},
                                       cookie=self.cookie, csrf=self.csrf)
        self.assertEqual(status, 423)
        self.assertEqual(json.loads(body)["error"], "real_execution_disabled")
        status, _, body = self.request(base + "/" + job["id"] + "/cancel", method="POST",
                                       payload={"confirmed": True},
                                       cookie=self.cookie, csrf=self.csrf)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["job"]["state"], "cancelled")
        self.assertFalse(CodingCapabilityPolicy(self.db).is_granted(
            "alice", "workspace", self.repository.id, CodingCapability.EXECUTE_VERIFICATION))

    def test_authenticated_artifact_review_and_export_are_scoped(self):
        import base64
        base = f"{API_PREFIX}/engineering/jobs"
        status, _, body = self.request(base, method="POST",
                                       payload={"repository_id": self.repository.id,
                                                "objective": "Check total calculation"},
                                       cookie=self.cookie, csrf=self.csrf)
        self.assertEqual(status, 201, body.decode())
        job = json.loads(body)["job"]
        status, _, body = self.request(base + "/" + job["id"] + "/authorize", method="POST",
                                       payload={"confirmed": True, "plan_sha256": job["plan_sha256"]},
                                       cookie=self.cookie, csrf=self.csrf)
        self.assertEqual(status, 200, body.decode())

        class Backend:
            _container_id = None
            def start(self, task, limits):
                self._container_id = "synthetic"
            def execute(self, task, request, limits, cancelled):
                return ExecutionResult(0, stdout="OK\n", simulated=True)
            def close(self, task_id, *, quarantine=False):
                self._container_id = None
            def export_artifacts(self, task_id):
                return (ArtifactEntry("math.py", b"def total(xs):\n    return sum(xs)\n"),)

        runner = EngineeringJobService(self.db, execution_enabled=True)
        completed = runner.execute_authorized(
            "alice", "workspace", job["id"], Backend(),
            LocalPythonEngineeringAdapter(PlanProvider()),
        )
        self.assertEqual(completed["state"], "completed")
        self.assertEqual(completed["cleanup_state"], "clean")

        status, _, body = self.request(base + "/" + job["id"], cookie=self.cookie)
        self.assertEqual(status, 200)
        detail = json.loads(body)
        self.assertEqual(detail["job"]["state"], "completed")
        self.assertTrue(any(ev["event"] == "validated_artifacts_saved" for ev in detail["events"]))

        status, _, body = self.request(base + "/" + job["id"] + "/artifacts", cookie=self.cookie)
        self.assertEqual(status, 200)
        artifacts = json.loads(body)["artifacts"]
        self.assertEqual(len(artifacts), 1)
        self.assertEqual(artifacts[0]["path"], "math.py")
        self.assertEqual(base64.b64decode(artifacts[0]["content_base64"]),
                         b"def total(xs):\n    return sum(xs)\n")

        # Unauthenticated artifact access must be denied.
        status, _, _ = self.request(base + "/" + job["id"] + "/artifacts")
        self.assertEqual(status, 401)

        # Cross-workspace artifact access must be denied.
        self.db.create_workspace("Other", WorkspaceKind.PROJECT, "alice", "other")
        status, _, _ = self.request(f"{API_PREFIX}/session/workspace", method="PUT",
                                     payload={"workspace_id": "other"},
                                     cookie=self.cookie, csrf=self.csrf)
        self.assertEqual(status, 200)
        status, _, _ = self.request(base + "/" + job["id"] + "/artifacts", cookie=self.cookie)
        self.assertEqual(status, 404)
        status, _, _ = self.request(base + "/" + job["id"], cookie=self.cookie)
        self.assertEqual(status, 404)

    def test_project_task_route_binds_revision_scope_and_local_model(self):
        project = self.server.projects.create_project(
            "alice", "workspace", "Bound engineering project",
            repository_id=self.repository.id,
        )
        task = self.server.projects.add_task(
            "alice", project.id, "T-LOCAL-1", "Inspect math module",
            description="Check the sum helper.",
            acceptance_criteria=["The fixed Python test suite passes."],
        )
        status, _, body = self.request(
            f"{API_PREFIX}/engineering/jobs/from-project-task",
            method="POST",
            payload={
                "project_id": project.id,
                "task_key": task.task_key,
                "allowed_paths": ["math.py"],
                "execution_preference": "local_only",
                "model_id": "qwen3.5-4b",
            },
            cookie=self.cookie,
            csrf=self.csrf,
        )
        self.assertEqual(status, 201, body)
        job = json.loads(body)["job"]
        self.assertEqual(job["plan"]["model_selection"]["selected_model"], "qwen3.5-4b")
        binding = job["plan"]["project_binding"]
        self.assertEqual(binding["task_revision"], task.current_task_revision())
        self.assertEqual(binding["allowed_paths"], ["math.py"])

        status, _, _ = self.request(
            f"{API_PREFIX}/engineering/jobs",
            method="POST",
            payload={
                "repository_id": self.repository.id,
                "objective": "try external",
                "model_id": "codex",
                "execution_preference": "local_only",
            },
            cookie=self.cookie,
            csrf=self.csrf,
        )
        self.assertEqual(status, 403)

    def test_coding_capability_denial_keeps_specific_error_code(self):
        project = self.server.projects.create_project(
            "alice", "workspace", "Missing-source-grant project",
            repository_id=self.repository.id,
        )
        task = self.server.projects.add_task(
            "alice", project.id, "T-CAP-1", "Check math source",
            acceptance_criteria=["The protected test suite passes."],
        )
        policy = CodingCapabilityPolicy(self.db)
        source_grant = next(
            grant for grant in policy.list_grants("alice", "workspace", self.repository.id)
            if grant.capability is CodingCapability.READ_INDEXED_SOURCE
        )
        policy.revoke("alice", source_grant.id, confirmed=True)
        status, _, body = self.request(
            f"{API_PREFIX}/engineering/jobs/from-project-task",
            method="POST",
            payload={
                "project_id": project.id,
                "task_key": task.task_key,
                "allowed_paths": ["math.py"],
                "verification_paths": ["test_math.py"],
                "execution_preference": "local_only",
                "model_id": "qwen3.5-4b",
            },
            cookie=self.cookie,
            csrf=self.csrf,
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body)["error"], "coding_capability_denied")
        self.assertEqual(self.server.engineering_jobs.list("alice", "workspace"), [])

    def test_opt_in_worker_manager_route_preserves_approval_and_patch_only_delivery(self):
        import base64

        class Backend:
            _container_id = None
            def start(self, task, limits):
                self._container_id = "synthetic"
            def execute(self, task, request, limits, cancelled):
                return ExecutionResult(0, stdout="OK\n", simulated=True)
            def close(self, task_id, *, quarantine=False):
                self._container_id = None
            def export_artifacts(self, task_id):
                return (ArtifactEntry("math.py", b"def total(xs):\n    return sum(xs)\n"),)

        opt_in_server = make_server(
            0, generator=PlanProvider(), model="qwen3.5-4b",
            actor_id="alice", database=self.db, pairing_code="opt-in-pair",
            engineering_execution_enabled=True,
            engineering_backend_factory=Backend,
            engineering_model_factory=lambda: LocalPythonEngineeringAdapter(PlanProvider()),
        )
        opt_in_thread = threading.Thread(target=opt_in_server.serve_forever, daemon=True)
        opt_in_thread.start()
        try:
            def req(path, *, method="GET", payload=None, cookie=None, csrf=None):
                headers = {"Host": opt_in_server.expected_host, "Origin": opt_in_server.expected_origin}
                if cookie:
                    headers["Cookie"] = cookie
                if csrf:
                    headers["X-Jarvis-CSRF"] = csrf
                data = json.dumps(payload).encode() if payload is not None else None
                if data is not None:
                    headers["Content-Type"] = "application/json"
                r = Request("http://" + opt_in_server.expected_host + path, data=data, headers=headers, method=method)
                try:
                    with urlopen(r, timeout=15) as resp:
                        return resp.status, resp.headers, resp.read()
                except HTTPError as resp:
                    with resp:
                        return resp.code, resp.headers, resp.read()

            status, headers, body = req(f"{API_PREFIX}/session/pair", method="POST",
                                        payload={"pairing_code": "opt-in-pair"})
            self.assertEqual(status, 200)
            cookie = headers["Set-Cookie"].split(";", 1)[0]
            csrf = json.loads(body)["csrf_token"]
            status, _, _ = req(f"{API_PREFIX}/session/workspace", method="PUT",
                               payload={"workspace_id": "workspace"}, cookie=cookie, csrf=csrf)
            self.assertEqual(status, 200)

            base = f"{API_PREFIX}/engineering/jobs"
            status, _, body = req(base, method="POST",
                                  payload={"repository_id": self.repository.id,
                                           "objective": "Check total calculation"},
                                  cookie=cookie, csrf=csrf)
            self.assertEqual(status, 201)
            job = json.loads(body)["job"]

            # Unapproved job cannot execute even when opt-in worker manager is configured.
            status, _, body = req(base + "/" + job["id"] + "/execute", method="POST",
                                  payload={"confirmed": True}, cookie=cookie, csrf=csrf)
            self.assertEqual(status, 409)
            self.assertEqual(json.loads(body)["error"], "engineering_authorization_required")

            status, _, body = req(base + "/" + job["id"] + "/authorize", method="POST",
                                  payload={"confirmed": True, "plan_sha256": job["plan_sha256"]},
                                  cookie=cookie, csrf=csrf)
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(body)["production_execution_enabled"])

            status, _, body = req(base + "/" + job["id"] + "/execute", method="POST",
                                  payload={"confirmed": True}, cookie=cookie, csrf=csrf)
            self.assertEqual(status, 202, body.decode())
            self.assertTrue(opt_in_server.engineering_workers.wait_for(job["id"], timeout=10))

            status, _, body = req(base + "/" + job["id"], cookie=cookie)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["job"]["state"], "completed")

            status, _, body = req(base + "/" + job["id"] + "/artifacts", cookie=cookie)
            self.assertEqual(status, 200)
            artifacts = json.loads(body)["artifacts"]
            self.assertEqual(len(artifacts), 1)
            self.assertEqual(base64.b64decode(artifacts[0]["content_base64"]),
                             b"def total(xs):\n    return sum(xs)\n")

            # Replaying /execute on the consumed approval is rejected.
            status, _, _ = req(base + "/" + job["id"] + "/execute", method="POST",
                               payload={"confirmed": True}, cookie=cookie, csrf=csrf)
            self.assertEqual(status, 409)
        finally:
            opt_in_server.shutdown()
            opt_in_server.server_close()
            opt_in_thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
