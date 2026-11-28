from __future__ import annotations

from pathlib import Path
import subprocess
import tempfile
import unittest
from threading import Event

from jarvis_core.coding_agents import CodingCapability, CodingCapabilityPolicy
from jarvis_core.developer import DeveloperRepositoryService
from jarvis_core.engineering_jobs import (
    EngineeringJobError, EngineeringJobService, EngineeringJobWorkerManager,
)
from jarvis_core.engineering_runtime import ExecutionResult
from jarvis_core.python_engineering import LocalPythonEngineeringAdapter
from jarvis_core.model_provider import GenerationResult
from jarvis_core.storage import Database, Permission, WorkspaceKind


class EngineeringJobServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.db = Database(base / "jarvis.sqlite3")
        self.db.initialize()
        self.db.create_workspace("Engineering", WorkspaceKind.PROJECT, "owner", "workspace")
        self.root = base / "approved"
        self.root.mkdir()
        root = self.db.register_approved_root("owner", "workspace", self.root)
        self.repository_path = self.root / "synthetic"
        self.repository_path.mkdir()
        self._git("init", "-q")
        self._git("config", "user.name", "Synthetic")
        self._git("config", "user.email", "synthetic@example.invalid")
        (self.repository_path / "main.py").write_text("def value(): return 1\n", encoding="utf-8")
        (self.repository_path / "test_main.py").write_text("def test_value(): assert True\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-qm", "baseline")
        self.repositories = DeveloperRepositoryService(self.db)
        registered = self.repositories.register("owner", "workspace", root.id,
                                                self.repository_path, confirmed=True)
        self.repository = self.repositories.index("owner", "workspace", registered.id)
        self.policy = CodingCapabilityPolicy(self.db)
        for capability in (CodingCapability.READ_REPOSITORY_METADATA,
                           CodingCapability.READ_INDEXED_SOURCE):
            self.policy.grant("owner", "workspace", self.repository.id, "owner",
                               capability, confirmed=True)
        self.jobs = EngineeringJobService(self.db, policy=self.policy)

    def _git(self, *args):
        subprocess.run(["git", "-C", str(self.repository_path), *args], check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def _planned(self):
        job = self.jobs.create("owner", "workspace", self.repository.id,
                               self.repository.head_commit, "Fix a synthetic calculation")
        return self.jobs.save_plan("owner", job["id"], {
            "summary": "Repair the calculation", "steps": ["Inspect source", "Run tests"],
            "risks": [], "test_targets": ["test_main.py"],
        })

    def test_human_approval_binds_snapshot_and_consumes_once_without_broad_grant(self):
        job = self._planned()
        with self.assertRaises(EngineeringJobError):
            self.jobs.approve("owner", "workspace", job["id"], "0" * 64)
        approved = self.jobs.approve("owner", "workspace", job["id"], job["plan_sha256"])
        self.assertEqual(approved["state"], "authorized")
        self.assertTrue(approved["approved"])
        self.assertFalse(self.policy.is_granted(
            "owner", "workspace", self.repository.id, CodingCapability.EXECUTE_VERIFICATION))
        generation, receipt = self.jobs.claim("owner", "workspace", job["id"])
        self.assertEqual(generation, 1)
        self.assertEqual(len(receipt), 64)
        with self.assertRaisesRegex(EngineeringJobError, "replayed"):
            self.jobs.claim("owner", "workspace", job["id"])

    def test_restart_quarantines_active_workers_and_never_auto_resumes(self):
        job = self._planned()
        self.jobs.approve("owner", "workspace", job["id"], job["plan_sha256"])
        generation, _ = self.jobs.claim("owner", "workspace", job["id"])
        recovered = self.jobs.recover_after_restart()
        self.assertEqual(recovered, [job["id"]])
        current = self.jobs.get("owner", "workspace", job["id"])
        self.assertEqual(current["state"], "quarantined")
        self.assertEqual(current["cleanup_state"], "quarantined")
        with self.assertRaisesRegex(EngineeringJobError, "stale_engineering_worker"):
            self.jobs.finish("owner", "workspace", job["id"], generation,
                             state="completed", results=[], cleanup_confirmed=True)

    def test_cancel_fences_stale_worker_and_signals_attached_execution(self):
        job = self._planned()
        self.jobs.approve("owner", "workspace", job["id"], job["plan_sha256"])
        generation, _ = self.jobs.claim("owner", "workspace", job["id"])
        signal = Event()
        self.jobs.attach_worker(job["id"], generation, signal)
        cancelled = self.jobs.cancel("owner", "workspace", job["id"])
        self.assertEqual(cancelled["state"], "cancelling")
        self.assertTrue(signal.is_set())
        result = self.jobs.finish("owner", "workspace", job["id"], generation,
                                  state="completed", results=[{"exit_code": 0}],
                                  cleanup_confirmed=False)
        self.assertEqual(result["state"], "quarantined")
        self.assertEqual(result["cleanup_state"], "quarantined")
        with self.assertRaisesRegex(EngineeringJobError, "stale_engineering_worker"):
            self.jobs.update_progress("owner", "workspace", job["id"], generation,
                                       {"phase": "published", "percent": 100})

    def test_repository_permission_revocation_cancels_worker_and_discards_success(self):
        job = self._planned()
        self.jobs.approve("owner", "workspace", job["id"], job["plan_sha256"])
        generation, _ = self.jobs.claim("owner", "workspace", job["id"])
        signal = Event()
        self.jobs.attach_worker(job["id"], generation, signal)
        grant = next(item for item in self.policy.list_grants(
            "owner", "workspace", self.repository.id)
                     if item.capability is CodingCapability.READ_INDEXED_SOURCE)
        self.policy.revoke("owner", grant.id, confirmed=True)
        self.assertTrue(signal.wait(3), "permission revocation did not cancel the worker")
        result = self.jobs.finish(
            "owner", "workspace", job["id"], generation, state="completed",
            results=[{"exit_code": 0}], cleanup_confirmed=True,
        )
        self.assertEqual(result["state"], "cancelled")
        self.assertEqual(result["results"], [])

    def test_supervised_job_runner_uses_one_use_human_approval_and_fenced_completion(self):
        job = self._planned()
        self.jobs.approve("owner", "workspace", job["id"], job["plan_sha256"])

        class Provider:
            timeout = 1
            def generate(self, prompt, model, **kwargs):
                return GenerationResult(model, "{}", True)

        class Backend:
            _container_id = None
            def start(self, task, limits):
                self._container_id = "synthetic"
            def execute(self, task, request, limits, cancelled):
                return ExecutionResult(0, simulated=True)
            def close(self, task_id, *, quarantine=False):
                self._container_id = None
            def export_artifacts(self, task_id):
                return ()

        runner = EngineeringJobService(self.db, policy=self.policy, execution_enabled=True)
        completed = runner.execute_authorized(
            "owner", "workspace", job["id"], Backend(),
            LocalPythonEngineeringAdapter(Provider()),
        )
        self.assertEqual(completed["state"], "completed", completed)
        self.assertEqual(completed["cleanup_state"], "clean")
        self.assertEqual(completed["results"][-1]["exit_code"], 0)

    def test_production_execution_switch_is_off_by_default(self):
        job = self._planned()
        self.jobs.approve("owner", "workspace", job["id"], job["plan_sha256"])
        with self.assertRaisesRegex(EngineeringJobError, "real_execution_disabled"):
            self.jobs.execute_authorized("owner", "workspace", job["id"], object(), object())
        workers = EngineeringJobWorkerManager(self.jobs)
        self.assertFalse(workers.can_execute)
        with self.assertRaisesRegex(EngineeringJobError, "real_execution_disabled"):
            workers.submit("owner", "workspace", job["id"])

    def test_worker_manager_enforces_gate_concurrency_and_clean_completion(self):
        job1 = self._planned()
        self.jobs.approve("owner", "workspace", job1["id"], job1["plan_sha256"])
        job2 = self._planned()
        self.jobs.approve("owner", "workspace", job2["id"], job2["plan_sha256"])

        started = Event()
        release = Event()

        class Provider:
            timeout = 1
            def generate(self, prompt, model, **kwargs):
                return GenerationResult(model, "{}", True)

        class BlockingBackend:
            _container_id = None
            def start(self, task, limits):
                self._container_id = "synthetic"
                started.set()
            def execute(self, task, request, limits, cancelled):
                release.wait(5)
                return ExecutionResult(0, simulated=True, cancelled=cancelled.is_set())
            def close(self, task_id, *, quarantine=False):
                self._container_id = None
            def export_artifacts(self, task_id):
                return ()

        runner = EngineeringJobService(self.db, policy=self.policy, execution_enabled=True)
        # Missing factories must still keep execution disabled.
        self.assertFalse(EngineeringJobWorkerManager(runner).can_execute)
        workers = EngineeringJobWorkerManager(
            runner,
            backend_factory=BlockingBackend,
            model_factory=lambda: LocalPythonEngineeringAdapter(Provider()),
            max_concurrent_jobs=1,
        )
        self.assertTrue(workers.can_execute)
        dispatch = workers.submit("owner", "workspace", job1["id"])
        self.assertTrue(dispatch["dispatched"])
        self.assertTrue(started.wait(5))
        with self.assertRaisesRegex(EngineeringJobError, "engineering_worker_busy"):
            workers.submit("owner", "workspace", job2["id"])
        release.set()
        self.assertTrue(workers.wait_for(job1["id"], timeout=5))
        completed = runner.get("owner", "workspace", job1["id"])
        self.assertEqual(completed["state"], "completed")
        self.assertEqual(completed["cleanup_state"], "clean")
        workers.shutdown()

    def test_claim_rejects_stale_repository_snapshot_without_consuming_approval(self):
        job = self._planned()
        self.jobs.approve("owner", "workspace", job["id"], job["plan_sha256"])
        (self.repository_path / "main.py").write_text("def value(): return 2\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-qm", "advance head")
        self.repositories.index("owner", "workspace", self.repository.id)
        with self.assertRaisesRegex(EngineeringJobError, "repository_snapshot_stale"):
            self.jobs.claim("owner", "workspace", job["id"])
        current = self.jobs.get("owner", "workspace", job["id"])
        self.assertEqual(current["state"], "authorized")
        self.assertEqual(current["worker_generation"], 0)

    def test_finish_and_worker_manager_join_watcher_and_exiting_worker_before_return(self):
        import threading
        from unittest.mock import patch

        job = self._planned()
        self.jobs.approve("owner", "workspace", job["id"], job["plan_sha256"])
        generation, _ = self.jobs.claim("owner", "workspace", job["id"])
        signal = Event()
        watcher_entered = Event()
        watcher_release = Event()
        original_connection = self.db._connection

        def slow_watcher_connection():
            if threading.current_thread().name == "jarvis-engineering-job-permission-watch":
                watcher_entered.set()
                watcher_release.wait(timeout=3)
            return original_connection()

        with patch.object(self.db, "_connection", side_effect=slow_watcher_connection):
            self.jobs.attach_worker(job["id"], generation, signal)
            watcher = self.jobs._active[job["id"]][4]
            self.assertTrue(watcher_entered.wait(timeout=2), "watcher did not start polling")
            finish_done = Event()

            def run_finish():
                self.jobs.finish(
                    "owner", "workspace", job["id"], generation,
                    state="completed", results=[{"exit_code": 0}], cleanup_confirmed=True,
                )
                finish_done.set()

            finisher = threading.Thread(target=run_finish, daemon=True)
            finisher.start()
            # finish() must wait for the watcher thread to exit and close its DB handle.
            self.assertFalse(finish_done.wait(timeout=0.1))
            watcher_release.set()
            self.assertTrue(finish_done.wait(timeout=3))
            finisher.join(timeout=2)
            self.assertFalse(watcher.is_alive())

        # wait_for() and shutdown() must still join a worker thread even after it pops
        # its concurrency slot from _workers.
        job2 = self._planned()
        self.jobs.approve("owner", "workspace", job2["id"], job2["plan_sha256"])
        runner = EngineeringJobService(self.db, policy=self.policy, execution_enabled=True)
        workers = EngineeringJobWorkerManager(
            runner,
            backend_factory=lambda: object(),
            model_factory=lambda: LocalPythonEngineeringAdapter(type("P", (), {"timeout": 1})()),
            max_concurrent_jobs=1,
        )
        exiting_release = Event()
        exiting_thread = threading.Thread(target=lambda: exiting_release.wait(timeout=3), daemon=True)
        exiting_thread.start()
        with workers._lock:
            workers._threads[job2["id"]] = exiting_thread
        # Not in _workers (simulating post-pop teardown), yet wait_for must not return early.
        self.assertFalse(workers.wait_for(job2["id"], timeout=0.05))
        self.assertTrue(exiting_thread.is_alive())
        exiting_release.set()
        workers.shutdown(timeout=3)
        self.assertFalse(exiting_thread.is_alive())
        self.assertTrue(workers.wait_for(job2["id"], timeout=1))


if __name__ == "__main__":
    unittest.main()
