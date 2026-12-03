from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest

from jarvis_core.autonomous_engineering import (
    LocalEngineeringModelRouter,
    ProjectTaskEngineeringCoordinator,
)
from jarvis_core.coding_agents import CodingCapability, CodingCapabilityPolicy
from jarvis_core.developer import DeveloperRepositoryService
from jarvis_core.engineering_jobs import EngineeringJobService
from jarvis_core.engineering_runtime import ArtifactEntry, ExecutionResult
from jarvis_core.model_provider import GenerationResult
from jarvis_core.project_intelligence import ProjectIntelligenceService
from jarvis_core.python_engineering import LocalPythonEngineeringAdapter
from jarvis_core.storage import AccessDenied, Database, WorkspaceKind


class SyntheticLocalProvider:
    timeout = 1

    def generate(self, prompt, model, **kwargs):
        payload = json.loads(prompt)
        if payload["operation"] == "plan":
            result = {
                "summary": "Inspect and validate the synthetic function.",
                "steps": ["Inspect the approved source", "Run the fixed Python test suite"],
                "risks": [],
                "test_targets": ["test_main.py"],
            }
        else:
            result = {"analysis": "Synthetic plan", "changes": [], "evidence_paths": ["main.py"]}
        return GenerationResult(model, json.dumps(result), True)


class SyntheticSnapshotBackend:
    _container_id = None

    def start(self, task, limits):
        self._container_id = "synthetic-not-docker"
        self.task_id = task.task_id

    def execute(self, task, request, limits, cancelled):
        return ExecutionResult(0, stdout="synthetic test pass", simulated=True)

    def export_artifacts(self, task_id):
        return (ArtifactEntry("main.py", b"def answer():\n    return 42\n"),)

    def close(self, task_id, *, quarantine=False):
        self._container_id = None


class M12CAutonomousEngineeringTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.db = Database(root / "jarvis.sqlite3")
        self.db.initialize()
        self.db.create_workspace("M12-C synthetic", WorkspaceKind.PROJECT, "owner", "ws")
        approved_root = root / "approved"
        approved_root.mkdir()
        approved = self.db.register_approved_root("owner", "ws", approved_root)
        repo_dir = approved_root / "synthetic"
        repo_dir.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=repo_dir, check=True)
        subprocess.run(["git", "config", "user.name", "Synthetic"], cwd=repo_dir, check=True)
        subprocess.run(["git", "config", "user.email", "synthetic@example.invalid"], cwd=repo_dir, check=True)
        (repo_dir / "main.py").write_text("def answer():\n    return 0\n", encoding="utf-8")
        (repo_dir / "test_main.py").write_text("def test_answer():\n    assert True\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
        subprocess.run(["git", "commit", "-qm", "synthetic baseline"], cwd=repo_dir, check=True)
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()
        self.repositories = DeveloperRepositoryService(self.db)
        self.repository = self.repositories.register(
            "owner", "ws", approved.id, repo_dir, confirmed=True
        )
        self.repositories.index_confirmed("owner", "ws", self.repository.id, head)
        self.policy = CodingCapabilityPolicy(self.db)
        for capability in (
            CodingCapability.READ_REPOSITORY_METADATA,
            CodingCapability.READ_INDEXED_SOURCE,
        ):
            self.policy.grant(
                "owner", "ws", self.repository.id, "owner", capability, confirmed=True
            )
        self.projects = ProjectIntelligenceService(self.db)
        self.project = self.projects.create_project(
            "owner", "ws", "Synthetic local engineering",
            repository_id=self.repository.id, goals=["Keep the project task tracked"],
        )
        self.task = self.projects.add_task(
            "owner", self.project.id, "T-001", "Validate the answer function",
            description="Inspect main.py and run the tests.",
            acceptance_criteria=["The approved Python test suite passes."],
        )
        self.jobs = EngineeringJobService(self.db, policy=self.policy, execution_enabled=True)
        self.coordinator = ProjectTaskEngineeringCoordinator(
            self.db, self.projects, self.jobs
        )
        self.provider = SyntheticLocalProvider()

    def test_local_only_project_task_lifecycle_and_mocked_verification(self):
        planner = LocalPythonEngineeringAdapter(self.provider)
        job = self.coordinator.prepare(
            "owner", "ws", self.project.id, "T-001", ["main.py"], planner,
        )
        self.assertEqual(job["state"], "plan_ready")
        self.assertEqual(job["plan"]["model_selection"]["selected_model"], "qwen3.5-4b")
        self.assertEqual(job["plan"]["model_selection"]["execution_preference"], "local_only")
        self.assertEqual(job["plan"]["project_binding"]["task_revision"], self.task.current_task_revision())

        approved = self.coordinator.approve(
            "owner", "ws", job["id"], job["plan_sha256"]
        )
        self.assertEqual(approved["state"], "authorized")
        result = self.jobs.execute_authorized(
            "owner", "ws", job["id"], SyntheticSnapshotBackend(),
            LocalPythonEngineeringAdapter(self.provider),
        )
        self.assertEqual(result["state"], "completed")
        verification = self.coordinator.verify_completed_job("owner", "ws", job["id"])
        self.assertFalse(verification["execution_evidence_complete"])
        self.assertEqual(verification["provenance"], "execution_record_pending_independent_verifier")
        self.assertFalse(verification["trusted_completion"])
        self.assertTrue(verification["acceptance_criteria"])
        self.assertFalse(verification["acceptance_criteria"][0]["verified"])
        durable_job = self.jobs.get("owner", "ws", job["id"])
        self.assertEqual(
            durable_job["progress"]["phase"], "awaiting_independent_verification"
        )
        current_task = next(
            task for task in self.projects.list_tasks("owner", self.project.id)
            if task.task_key == "T-001"
        )
        self.assertEqual(current_task.status, "todo")
        self.assertEqual(current_task.coding_task_id, job["coding_task_id"])

    def test_local_router_models_and_external_route_rejection(self):
        router = LocalEngineeringModelRouter()
        self.assertEqual(router.select("Fix main.py").selected_model, "qwen3.5-4b")
        self.assertEqual(
            router.select("Fix main.py", selected_model="ternary-bonsai-2-9b-q2_0").selected_model,
            "ternary-bonsai-2-9b-q2_0",
        )
        with self.assertRaises(AccessDenied):
            router.select("Fix main.py", local_only=False)
        with self.assertRaises(AccessDenied):
            router.select("Fix main.py", selected_model="codex")
        with self.assertRaisesRegex(Exception, "local_model_unavailable"):
            router.select("Fix main.py", available_models={"prism-ml/bonsai-27b"})

    def test_project_revision_and_protected_verification_paths_fail_closed(self):
        with self.assertRaises(AccessDenied):
            self.coordinator.prepare(
                "owner", "ws", self.project.id, "T-001", ["tests/test_main.py"],
                LocalPythonEngineeringAdapter(self.provider),
            )
        job = self.coordinator.prepare(
            "owner", "ws", self.project.id, "T-001", ["main.py"],
            LocalPythonEngineeringAdapter(self.provider),
        )
        self.projects.update_task(
            "owner", self.project.id, "T-001", commit_refs=["f" * 40]
        )
        with self.assertRaisesRegex(Exception, "project_task_revision_stale"):
            self.coordinator.approve("owner", "ws", job["id"], job["plan_sha256"])


if __name__ == "__main__":
    unittest.main()
