from __future__ import annotations

import json
import hashlib
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from dataclasses import replace

from jarvis_core.autonomous_engineering import (
    LocalEngineeringModelRouter,
    ProjectTaskEngineeringCoordinator,
    TrustedEngineeringExecutionReceipt,
    _test_path,
    m12c_live_acceptance_scope,
)
from jarvis_core.coding_agents import CodingCapability, CodingCapabilityPolicy
from jarvis_core.developer import DeveloperRepositoryService
from jarvis_core.engineering_jobs import EngineeringJobService
from jarvis_core.engineering_jobs import _unittest_outcome
from jarvis_core.engineering_runtime import ArtifactEntry, ExecutionResult
from jarvis_core.model_provider import GenerationResult
from jarvis_core.m12d_intelligence import M12DIntelligenceService
from jarvis_core.project_intelligence import (
    ProjectIntelligenceService,
    TrustedExecutionVerifier,
)
from jarvis_core.python_engineering import LocalPythonEngineeringAdapter
from jarvis_core.storage import AccessDenied, Database, WorkspaceKind


class SyntheticLocalProvider:
    timeout = 1

    def __init__(self):
        self.prompts = []

    def generate(self, prompt, model, **kwargs):
        self.prompts.append(prompt)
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

    def prepare_verification_snapshot(self, task_id, entries):
        return hashlib.sha256(json.dumps(
            sorted((item.path, hashlib.sha256(item.content).hexdigest()) for item in entries),
            separators=(",", ":"),
        ).encode()).hexdigest()

    def close(self, task_id, *, quarantine=False):
        self._container_id = None


class M12CAutonomousEngineeringTests(unittest.TestCase):
    def test_pinned_acceptance_package_initializers_are_verification_paths_only(self):
        self.assertTrue(_test_path("verification/__init__.py"))
        self.assertTrue(_test_path("verification/m12c_live_acceptance/__init__.py"))
        self.assertFalse(_test_path("verification/other_project/__init__.py"))
        self.assertFalse(_test_path("src/__init__.py"))

    def test_live_acceptance_scope_is_pinned_to_committed_fixture_contents(self):
        root = Path(__file__).resolve().parents[1]
        scope = m12c_live_acceptance_scope()
        for paths_key, digest_key in (
            ("allowed_paths", "implementation_base_sha256"),
            ("protected_test_paths", "protected_test_sha256"),
        ):
            items = [
                (path, hashlib.sha256((root / path).read_bytes()).hexdigest())
                for path in scope[paths_key]
            ]
            expected_set_digest = hashlib.sha256(json.dumps(
                sorted(items), separators=(",", ":")
            ).encode()).hexdigest()
            self.assertEqual(scope[digest_key], expected_set_digest)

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
        self.repository_path = repo_dir
        subprocess.run(["git", "init", "-q"], cwd=repo_dir, check=True)
        subprocess.run(["git", "config", "user.name", "Synthetic"], cwd=repo_dir, check=True)
        subprocess.run(["git", "config", "user.email", "synthetic@example.invalid"], cwd=repo_dir, check=True)
        (repo_dir / "main.py").write_text("def answer():\n    return 0\n", encoding="utf-8")
        (repo_dir / "test_main.py").write_text(
            "def test_answer():\n"
            "    # SECRET_ACCEPTANCE_CASE_TOKEN_729 must never enter model context\n"
            "    assert 42 == 42\n",
            encoding="utf-8",
        )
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
        self.m12d = M12DIntelligenceService(self.db, self.repositories)
        self.repository_report = self.m12d.analyze_repository(
            "owner", "ws", self.repository.id, project_id=self.project.id
        )
        self.jobs = EngineeringJobService(self.db, policy=self.policy, execution_enabled=True)
        self.coordinator = ProjectTaskEngineeringCoordinator(
            self.db, self.projects, self.jobs, intelligence_reports=self.m12d
        )
        self.provider = SyntheticLocalProvider()

    def test_local_only_project_task_lifecycle_and_mocked_verification(self):
        planner = LocalPythonEngineeringAdapter(self.provider)
        job = self.coordinator.prepare(
            "owner", "ws", self.project.id, "T-001", ["main.py"], planner,
            criterion_command_map={
                "The approved Python test suite passes.": ["python_unittest"],
            },
        )
        self.assertNotIn(
            "SECRET_ACCEPTANCE_CASE_TOKEN_729",
            "\n".join(self.provider.prompts),
        )
        self.assertEqual(job["state"], "plan_ready")
        self.assertEqual(job["plan"]["model_selection"]["selected_model"], "qwen3.5-4b")
        self.assertEqual(job["plan"]["model_selection"]["execution_preference"], "local_only")
        self.assertEqual(job["plan"]["project_binding"]["task_revision"], self.task.current_task_revision())
        self.assertEqual(
            job["plan"]["project_binding"]["m12d_repository_report"]["report_id"],
            self.repository_report["report_id"],
        )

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
        self.assertIsNone(verification["trusted_execution_receipt"])
        self.assertEqual(
            verification["protected_test_sha256"],
            job["plan"]["project_binding"]["protected_test_sha256"],
        )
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

    def test_failed_preapproval_job_is_reused_without_duplicate_task_or_job(self):
        task = self.task
        objective = (
            f"{task.title}\n\n{task.description}\n\nAcceptance criteria:\n"
            + "\n".join(f"- {criterion}" for criterion in task.acceptance_criteria)
        )
        partial = self.jobs.create(
            "owner", "ws", self.repository.id, self.repository.head_commit, objective
        )
        self.projects.link_coding_task(
            "owner", self.project.id, task.task_key,
            partial["coding_task_id"], workspace_id="ws",
        )
        self.jobs.fail_planning(
            "owner", partial["id"], "coding_capability_denied"
        )
        self.assertEqual(
            self.jobs.get("owner", "ws", partial["id"])["progress"]["error"],
            "coding_capability_denied",
        )
        recovered = self.coordinator.prepare(
            "owner", "ws", self.project.id, task.task_key, ["main.py"],
            LocalPythonEngineeringAdapter(self.provider),
        )
        self.assertEqual(recovered["id"], partial["id"])
        self.assertEqual(recovered["state"], "plan_ready")
        self.assertEqual(len(self.jobs.list("owner", "ws")), 1)
        current_task = next(
            item for item in self.projects.list_tasks("owner", self.project.id)
            if item.task_key == task.task_key
        )
        self.assertEqual(current_task.coding_task_id, partial["coding_task_id"])
        events = self.jobs.events("owner", "ws", partial["id"])
        self.assertIn(
            "planning_retry_started", [item["event"] for item in events]
        )

    def test_failed_plan_rebases_only_when_scoped_source_and_test_digests_are_pinned(self):
        def indexed_digest(relative_path):
            with self.db._connection() as connection:
                row = connection.execute(
                    "SELECT content_sha256 FROM developer_files WHERE workspace_id=? "
                    "AND repository_id=? AND commit_sha=? AND relative_path=?",
                    ("ws", self.repository.id, self.repository.head_commit, relative_path),
                ).fetchone()
            self.assertIsNotNone(row)
            return hashlib.sha256(json.dumps(
                [(relative_path, row["content_sha256"])], separators=(",", ":")
            ).encode()).hexdigest()
        scope = {
            "selected_model": "qwen3.5-4b",
            "task_title": "Validate the answer function",
            "task_description": "Inspect main.py and run the tests.",
            "acceptance_criteria": ["The approved Python test suite passes."],
            "criterion_command_map": {},
            "allowed_paths": ["main.py"],
            "protected_test_paths": ["test_main.py"],
            "implementation_base_sha256": indexed_digest("main.py"),
            "protected_test_sha256": indexed_digest("test_main.py"),
            "max_wall_seconds": 120,
            "max_memory_bytes": 512 * 1024 * 1024,
            "max_process_count": 32,
            "max_cpu_seconds": 60,
            "max_writable_bytes": 64 * 1024 * 1024,
            "max_output_bytes": 256 * 1024,
        }
        scoped_jobs = EngineeringJobService(
            self.db, policy=self.policy, execution_enabled=True,
            execution_scope=scope,
        )
        objective = (
            f"{self.task.title}\n\n{self.task.description}\n\nAcceptance criteria:\n"
            + "\n".join(f"- {item}" for item in self.task.acceptance_criteria)
        )
        partial = scoped_jobs.create(
            "owner", "ws", self.repository.id, self.repository.head_commit, objective
        )
        self.projects.link_coding_task(
            "owner", self.project.id, self.task.task_key,
            partial["coding_task_id"], workspace_id="ws",
        )
        scoped_jobs.fail_planning("owner", partial["id"], "local_model_unavailable")

        # Advance only an unrelated tracked file. The protected implementation
        # and test blobs remain pinned to the controlled acceptance scope.
        unrelated = self.repository_path / "unrelated.py"
        unrelated.write_text("VALUE = 1\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repository_path), "add", "unrelated.py"], check=True)
        subprocess.run(
            ["git", "-C", str(self.repository_path), "commit", "-qm", "unrelated advance"],
            check=True,
        )
        new_head = subprocess.check_output(
            ["git", "-C", str(self.repository_path), "rev-parse", "HEAD"], text=True
        ).strip()
        self.repositories.index_confirmed("owner", "ws", self.repository.id, new_head)

        recovered = scoped_jobs.recover_failed_planning_job(
            "owner", "ws", partial["id"],
            coding_task_id=partial["coding_task_id"],
            repository_id=self.repository.id,
            base_commit=new_head,
            objective=objective,
        )
        self.assertEqual(recovered["id"], partial["id"])
        self.assertEqual(recovered["base_commit"], new_head)
        self.assertEqual(recovered["state"], "planning")
        rebound = scoped_jobs.tasks.get_task("owner", partial["coding_task_id"])
        self.assertEqual(rebound.base_commit, new_head)
        self.assertEqual(len(scoped_jobs.list("owner", "ws")), 1)

    def test_trusted_receipt_authenticates_all_bound_evidence(self):
        receipt = TrustedEngineeringExecutionReceipt.issue(
            task_revision="a" * 64,
            repository_id="repository",
            base_commit="b" * 40,
            approved_plan_sha256="c" * 64,
            authorization_sha256="d" * 64,
            source_snapshot_sha256="e" * 64,
            artifact_set_sha256="f" * 64,
            protected_test_sha256="1" * 64,
            resource_admission_sha256="5" * 64,
            command_identity_sha256="2" * 64,
            test_results_sha256="3" * 64,
            execution_attestation_sha256="4" * 64,
            criterion_results=({"criterion": "All", "verified": True},),
            test_outcomes=({"tests_run": 2, "failures": 0, "errors": 0, "passed": True},),
        )
        self.assertTrue(receipt.is_authentic())
        altered = replace(receipt, protected_test_sha256="5" * 64)
        self.assertFalse(altered.is_authentic())

    def test_trusted_execution_evidence_is_bound_without_auto_completing_task(self):
        task = next(
            item for item in self.projects.list_tasks("owner", self.project.id)
            if item.task_key == "T-001"
        )
        artifact_sha = "a" * 64
        evidence = {
            "repository_id": self.repository.id,
            "base_commit": self.repository.head_commit,
            "approved_plan_sha256": "b" * 64,
            "authorization_sha256": "c" * 64,
            "source_snapshot_sha256": "d" * 64,
            "artifact_set_sha256": artifact_sha,
            "protected_test_sha256": "e" * 64,
            "resource_admission": {
                "active_model": "qwen3.5-4b",
                "free_ram_bytes": 5 * 1024**3,
                "free_vram_bytes": 5 * 1024**3,
                "required_free_ram_bytes": 4 * 1024**3 + 512 * 1024**2,
                "required_free_vram_bytes": 4 * 1024**3,
            },
            "command_identity_sha256": "1" * 64,
            "test_results_sha256": "2" * 64,
            "execution_attestation_sha256": "3" * 64,
            "test_outcomes": [{
                "tests_run": 1, "failures": 0, "errors": 0,
                "exit_code": 0, "simulated": False, "passed": True,
                "tested_artifact_sha256": artifact_sha,
            }],
        }
        updated = self.projects.record_trusted_execution_verification(
            TrustedExecutionVerifier.issue("synthetic-verifier-unit-test"),
            "owner", self.project.id, "T-001",
            kind="m12c_fixture_test",
            summary="Synthetic verifier persistence unit test.",
            passed=True,
            task_revision=task.current_task_revision(),
            acceptance_criteria=list(task.acceptance_criteria),
            commit_sha=self.repository.head_commit,
            artifact_sha256=artifact_sha,
            reference="engineering_job:" + "f" * 32,
            workspace_id="ws",
            execution_evidence=evidence,
        )
        self.assertEqual(updated.status, "todo")
        self.assertTrue(updated.has_passed_verification(expected_artifact_sha256=artifact_sha))
        self.assertEqual(updated.verification_evidence[-1]["execution_evidence"], evidence)

    def test_observed_unittest_outcome_requires_real_nonempty_suite(self):
        actual = _unittest_outcome(ExecutionResult(
            0, stdout='JARVIS_TEST_RESULT:{"errors":0,"failures":0,"passed":true,"tests_run":3}\n',
            simulated=False,
            tested_artifact_sha256="a" * 64,
        ))
        self.assertTrue(actual["passed"])
        self.assertEqual(actual["tests_run"], 3)
        self.assertFalse(_unittest_outcome(
            ExecutionResult(0, stdout="mock success", simulated=True)
        )["passed"])
        self.assertFalse(_unittest_outcome(
            ExecutionResult(0, stdout="Ran 0 tests in 0.000s\n\nOK\n", simulated=False)
        )["passed"])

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

    def test_verify_completed_job_preserves_resource_admission_and_issues_trusted_receipt(self):
        from jarvis_core.docker_execution import PINNED_PYTHON_IMAGE
        from jarvis_core.engineering_runtime import ArtifactEntry

        criterion = self.projects.list_tasks("owner", self.project.id)[0].acceptance_criteria[0]
        job = self.coordinator.prepare(
            "owner", "ws", self.project.id, "T-001", ["main.py"],
            LocalPythonEngineeringAdapter(self.provider),
            criterion_command_map={criterion: ["python_unittest"]},
        )
        approved = self.coordinator.approve("owner", "ws", job["id"], job["plan_sha256"])
        observation = {
            "active_model": "qwen3.5-4b",
            "free_ram_bytes": 5 * 1024**3,
            "free_vram_bytes": 5 * 1024**3,
            "required_free_ram_bytes": 4 * 1024**3 + 512 * 1024**2,
            "required_free_vram_bytes": 4 * 1024**3,
        }
        self.jobs.record_resource_admission("owner", "ws", job["id"], observation)
        generation, approval_receipt = self.jobs.claim("owner", "ws", job["id"])
        self.assertEqual(approval_receipt, approved["authorization_sha256"])
        claimed = self.jobs.get("owner", "ws", job["id"])
        self.assertEqual(claimed["progress"].get("resource_admission"), observation)

        artifact = ArtifactEntry("main.py", b"def answer():\n    return 42\n")
        artifact_digest = hashlib.sha256(json.dumps(
            [(artifact.path, hashlib.sha256(artifact.content).hexdigest())],
            sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        binding = approved["plan"]["project_binding"]
        self.jobs.finish(
            "owner", "ws", job["id"], generation,
            state="completed",
            cleanup_confirmed=True,
            results=[{
                "command_id": "python_unittest",
                "exit_code": 0,
                "cancelled": False,
                "simulated": False,
                "stdout": 'JARVIS_TEST_RESULT:{"errors":0,"failures":0,"passed":true,"tests_run":1}\n',
                "stderr": "",
                "authorization_sha256": approval_receipt,
                "source_snapshot_sha256": "e" * 64,
                "resource_usage": {
                    "memory_current_bytes": 16 * 1024**2,
                    "memory_peak_bytes": 24 * 1024**2,
                    "pids_current": 2,
                    "cpu_usage_usec": 100_000,
                },
                "test_outcome": {
                    "tests_run": 1,
                    "failures": 0,
                    "errors": 0,
                    "exit_code": 0,
                    "simulated": False,
                    "passed": True,
                    "tested_artifact_sha256": artifact_digest,
                },
                "backend_attestation": {
                    "backend": "m09_restricted_docker",
                    "image_digest": PINNED_PYTHON_IMAGE.rsplit("@", 1)[1],
                    "uid": 65532,
                    "network_mode": "none",
                    "readonly_root": True,
                    "cap_drop": ["ALL"],
                    "no_new_privileges": True,
                    "bind_mounts": [],
                    "verification_assets_immutable_observed": True,
                    "tested_code_snapshot_immutable_observed": True,
                    "cleanup_verified": True,
                    "memory_limit_bytes": approved["limits"]["memory_bytes"],
                    "process_limit": approved["limits"]["process_count"],
                    "cpu_quota": 1_000_000_000,
                    "verification_assets_sha256": binding["protected_test_sha256"],
                    "tested_artifact_sha256": artifact_digest,
                },
            }],
        )
        self.jobs.store_artifacts("owner", "ws", job["id"], (artifact,), {"main.py"})
        packet = self.coordinator.verify_completed_job("owner", "ws", job["id"])
        self.assertTrue(packet["execution_evidence_complete"])
        self.assertTrue(packet["trusted_project_evidence_recorded"])
        self.assertIsNotNone(packet["trusted_execution_receipt"])
        self.assertEqual(packet["resource_admission"], observation)


if __name__ == "__main__":
    unittest.main()
