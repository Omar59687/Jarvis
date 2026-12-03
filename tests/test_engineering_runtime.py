from __future__ import annotations

from threading import Event
import hashlib
import json
from pathlib import Path
import tempfile
from threading import Thread
import time
import unittest

from jarvis_core.coding_agents import AgentTaskInput, IndexedSourceInput
from jarvis_core.engineering_runtime import (
    ArtifactEntry, AuthorizationReplayStore, EngineeringRuntimeError, EngineeringSupervisor,
    ExecutionResult, FakeExecutionBackend, PythonCommand,
    PythonCommandRequest, RestrictedDockerBackend, ResourceLimits,
    authorize_execution, validate_artifacts, validate_command,
)
from jarvis_core.model_provider import GenerationResult
from jarvis_core.python_engineering import LocalPythonEngineeringAdapter


def make_task(manifest=None):
    source = "def f():\n    return 1\n"
    return AgentTaskInput("task", "workspace", "repo", "a" * 40, "fix bug",
                          manifest or {"execution_enabled": True,
                                      "process_execution_enabled": True},
                          (IndexedSourceInput("src/a.py", hashlib.sha256(source.encode()).hexdigest(), source),),
                          120, 4, 10000, 20000)


class FakeProvider:
    def generate(self, prompt, model, **kwargs):
        return GenerationResult(model, json.dumps({"analysis": "failure details", "repair_objective": "fix"}), True)


class RepairingModel(LocalPythonEngineeringAdapter):
    def __init__(self):
        super().__init__(FakeProvider())
        self.failure_analyses = 0

    def analyze_failure(self, task, failure, cancelled=None):
        self.failure_analyses += 1
        return "The first test run failed."

    def propose(self, task, cancelled):
        from jarvis_core.coding_agents import AgentChange
        return type("Proposal", (), {"changes": (AgentChange("src/a.py", "def f():\n    return 2\n"),)})()


class EngineeringRuntimeTests(unittest.TestCase):
    def test_fixed_command_ids_and_arguments(self):
        self.assertEqual(validate_command(PythonCommandRequest(PythonCommand.COMPILE, ("src/a.py",))).command,
                         PythonCommand.COMPILE)
        for request in (PythonCommandRequest("shell", ("whoami",)),
                        PythonCommandRequest(PythonCommand.COMPILE, ("../secret.py",)),
                        PythonCommandRequest(PythonCommand.UNITTEST, ("tests.test_x", "--locals"))):
            with self.subTest(request=request), self.assertRaises(EngineeringRuntimeError):
                validate_command(request)

    def test_task_bound_authorization_requires_granted_execution(self):
        task = make_task({"execution_enabled": False, "process_execution_enabled": False})
        digest = hashlib.sha256(json.dumps(task.capability_manifest, sort_keys=True,
                                           separators=(",", ":")).encode()).hexdigest()
        with self.assertRaises(EngineeringRuntimeError):
            authorize_execution(confirmed=True, task_id="task", principal_id="user", task=task,
                                manifest_sha256=digest,
                                commands=(PythonCommandRequest(PythonCommand.UNITTEST),),
                                expires_monotonic=time.monotonic() + 30)

    def test_authorization_binds_exact_source_and_resource_limits(self):
        from dataclasses import replace
        from jarvis_core.coding_agents import IndexedSourceInput

        task = make_task()
        digest = hashlib.sha256(json.dumps(task.capability_manifest, sort_keys=True,
                                           separators=(",", ":")).encode()).hexdigest()
        limits = ResourceLimits(memory_bytes=256 * 1024 * 1024)
        auth = authorize_execution(confirmed=True, task_id="task", principal_id="user", task=task,
                                   manifest_sha256=digest,
                                   commands=(PythonCommandRequest(PythonCommand.UNITTEST),),
                                   expires_monotonic=time.monotonic() + 30, limits=limits)
        changed_content = "def f():\n    return 2\n"
        changed = replace(task, indexed_sources=(IndexedSourceInput(
            "src/a.py", hashlib.sha256(changed_content.encode()).hexdigest(), changed_content),))
        backend = FakeExecutionBackend(ExecutionResult(0))
        supervisor = EngineeringSupervisor(LocalPythonEngineeringAdapter(FakeProvider()), backend,
                                           limits=limits)
        with self.assertRaisesRegex(EngineeringRuntimeError, "authorization_snapshot_mismatch"):
            supervisor.run(changed, auth, Event(), lambda _auth: True)
        mismatched_limits = EngineeringSupervisor(
            LocalPythonEngineeringAdapter(FakeProvider()), backend,
            limits=ResourceLimits(memory_bytes=512 * 1024 * 1024))
        with self.assertRaisesRegex(EngineeringRuntimeError, "authorization_snapshot_mismatch"):
            mismatched_limits.run(task, auth, Event(), lambda _auth: True)

    def test_fake_supervisor_and_permission_revocation(self):
        task = make_task()
        digest = hashlib.sha256(json.dumps(task.capability_manifest, sort_keys=True,
                                           separators=(",", ":")).encode()).hexdigest()
        auth = authorize_execution(confirmed=True, task_id="task", principal_id="user", task=task,
                                   manifest_sha256=digest,
                                   commands=(PythonCommandRequest(PythonCommand.UNITTEST),),
                                   expires_monotonic=time.monotonic() + 30)
        backend = FakeExecutionBackend(ExecutionResult(0, simulated=True))
        supervisor = EngineeringSupervisor(LocalPythonEngineeringAdapter(FakeProvider()), backend)
        result = supervisor.run(task, auth, Event(), lambda _auth: True)
        self.assertEqual(len(result), 1)
        self.assertTrue(result[0].simulated)
        with self.assertRaises(EngineeringRuntimeError):
            supervisor.run(task, auth, Event(), lambda _auth: False)

    def test_supervisor_runs_bounded_analysis_repair_and_retest(self):
        task = make_task()
        digest = hashlib.sha256(json.dumps(task.capability_manifest, sort_keys=True,
                                           separators=(",", ":")).encode()).hexdigest()
        auth = authorize_execution(confirmed=True, task_id="task", principal_id="user", task=task,
                                   manifest_sha256=digest,
                                   commands=(PythonCommandRequest(PythonCommand.UNITTEST),),
                                   expires_monotonic=time.monotonic() + 30)
        backend = FakeExecutionBackend(ExecutionResult(1, stderr="AssertionError"),
                                       ExecutionResult(0))
        model = RepairingModel()
        with tempfile.TemporaryDirectory() as directory:
            store = AuthorizationReplayStore(str(Path(directory) / "auth.sqlite"))
            supervisor = EngineeringSupervisor(model, backend, max_repairs=1,
                                               replay_store=store)
            results = supervisor.run(task, auth, Event(), lambda _auth: True)
            self.assertEqual([result.exit_code for result in results], [1, 0])
            self.assertTrue(all(result.simulated for result in results))
            self.assertEqual(model.failure_analyses, 1)
            self.assertEqual(len(backend.changes), 1)
            restarted = EngineeringSupervisor(model, backend, replay_store=store)
            with self.assertRaisesRegex(EngineeringRuntimeError, "authorization_replayed"):
                restarted.run(task, auth, Event(), lambda _auth: True)

    def test_supervisor_stops_after_bounded_repair_budget(self):
        task = make_task()
        digest = hashlib.sha256(json.dumps(
            task.capability_manifest, sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()
        auth = authorize_execution(
            confirmed=True, task_id="task", principal_id="user", task=task,
            manifest_sha256=digest,
            commands=(PythonCommandRequest(PythonCommand.UNITTEST),),
            expires_monotonic=time.monotonic() + 30,
        )
        backend = FakeExecutionBackend(
            ExecutionResult(1, stderr="synthetic assertion failure"),
            ExecutionResult(1, stderr="still failing"),
            ExecutionResult(1, stderr="must not run"),
        )
        model = RepairingModel()
        supervisor = EngineeringSupervisor(model, backend, max_repairs=1)
        results = supervisor.run(task, auth, Event(), lambda _auth: True)
        self.assertEqual([result.exit_code for result in results], [1, 1])
        self.assertEqual(len(backend.calls), 2)
        self.assertEqual(model.failure_analyses, 1)

    def test_permission_revocation_during_execution_cancels_before_success_publication(self):
        from threading import Event as ThreadEvent

        task = make_task()
        digest = hashlib.sha256(json.dumps(task.capability_manifest, sort_keys=True,
                                           separators=(",", ":")).encode()).hexdigest()
        auth = authorize_execution(confirmed=True, task_id="task", principal_id="user", task=task,
                                   manifest_sha256=digest,
                                   commands=(PythonCommandRequest(PythonCommand.UNITTEST),),
                                   expires_monotonic=time.monotonic() + 30)

        class BlockingBackend(FakeExecutionBackend):
            def __init__(self):
                super().__init__()
                self.started = ThreadEvent()

            def execute(self, task, request, limits, cancelled):
                self.started.set()
                deadline = time.monotonic() + 2
                while not cancelled.is_set() and time.monotonic() < deadline:
                    time.sleep(0.01)
                return ExecutionResult(130, cancelled=cancelled.is_set())

        backend = BlockingBackend()
        supervisor = EngineeringSupervisor(LocalPythonEngineeringAdapter(FakeProvider()), backend)
        revoked = ThreadEvent()
        outcomes = []

        def run_task():
            try:
                outcomes.append(supervisor.run(task, auth, Event(), lambda _auth: not revoked.is_set()))
            except Exception as exc:
                outcomes.append(exc)

        worker = Thread(target=run_task)
        worker.start()
        self.assertTrue(backend.started.wait(2))
        revoked.set()
        worker.join(1)
        self.assertFalse(worker.is_alive(), "revocation did not stop the active command promptly")
        self.assertEqual(len(outcomes), 1)
        self.assertIsInstance(outcomes[0], EngineeringRuntimeError)
        self.assertIn("permission_revoked", str(outcomes[0]))

    def test_docker_backend_is_fail_closed(self):
        backend = RestrictedDockerBackend("python@sha256:" + "0" * 64)
        with self.assertRaisesRegex(EngineeringRuntimeError, "real_execution_disabled"):
            backend.execute(make_task(), PythonCommandRequest(PythonCommand.UNITTEST),
                            ResourceLimits(), Event())

    def test_hostile_artifact_paths_and_types_rejected(self):
        good = (ArtifactEntry("src/a.py", b"print('ok')\n"),)
        self.assertEqual(validate_artifacts(good, allowed_paths={"src/a.py"}, max_files=3,
                                            max_file_bytes=100, max_total_bytes=100), good)
        for bad in ((ArtifactEntry("../escape.py", b"pass\n"),),
                    (ArtifactEntry("src/a.py", b"pass\n", "symlink"),),
                    (ArtifactEntry("src/A.py", b"pass\n"), ArtifactEntry("src/a.py", b"pass\n"))):
            with self.subTest(bad=bad), self.assertRaises(EngineeringRuntimeError):
                validate_artifacts(bad, allowed_paths={"src/a.py", "src/A.py"}, max_files=3,
                                   max_file_bytes=100, max_total_bytes=100)

    def test_read_only_verification_assets_are_not_writable_model_paths(self):
        from dataclasses import replace
        from jarvis_core.python_engineering import EngineeringModelError

        main = make_task().indexed_sources[0]
        test_content = "def test_f():\n    assert True\n"
        test_source = type(main)(
            "tests/test_f.py", hashlib.sha256(test_content.encode()).hexdigest(), test_content
        )
        task = replace(
            make_task(),
            indexed_sources=(main, test_source),
            writable_paths=("src/a.py",),
        )

        class TestTamperingProvider:
            def generate(self, prompt, model, **kwargs):
                return GenerationResult(model, json.dumps({
                    "analysis": "try to weaken verification",
                    "changes": [{"path": "tests/test_f.py", "content": "def test_f(): pass\n"}],
                    "evidence_paths": ["tests/test_f.py"],
                }), True)

        with self.assertRaisesRegex(EngineeringModelError, "change_path_outside_evidence"):
            LocalPythonEngineeringAdapter(TestTamperingProvider()).propose(task, Event())

    def test_protected_test_failure_details_are_not_sent_to_repair_model(self):
        from dataclasses import replace
        source = make_task().indexed_sources[0]
        hidden_text = "def test_hidden(): assert 'SECRET_CASE_913' == 'SECRET_CASE_913'\n"
        hidden = type(source)(
            "tests/test_hidden.py", hashlib.sha256(hidden_text.encode()).hexdigest(), hidden_text
        )
        task = replace(
            make_task(),
            indexed_sources=(source,),
            writable_paths=("src/a.py",),
            verification_sources=(hidden,),
        )
        digest = hashlib.sha256(json.dumps(
            task.capability_manifest, sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()
        auth = authorize_execution(
            confirmed=True, task_id=task.task_id, principal_id="user",
            task=task, manifest_sha256=digest,
            commands=(PythonCommandRequest(PythonCommand.UNITTEST),),
            expires_monotonic=time.monotonic() + 30,
        )

        class CapturingModel(RepairingModel):
            failure_text = ""
            def analyze_failure(self, task, failure, cancelled=None):
                self.failure_text = failure
                return super().analyze_failure(task, failure, cancelled)

        class VerificationBackend(FakeExecutionBackend):
            def export_artifacts(self, task_id):
                content = (
                    self.changes[0].new_content.encode()
                    if getattr(self, "changes", None)
                    else source.content.encode()
                )
                return (ArtifactEntry("src/a.py", content),)

            def prepare_verification_snapshot(self, task_id, entries):
                return hashlib.sha256(json.dumps(
                    sorted((entry.path, hashlib.sha256(entry.content).hexdigest()) for entry in entries),
                    separators=(",", ":"),
                ).encode()).hexdigest()

        model = CapturingModel()
        backend = VerificationBackend(
            ExecutionResult(1, stderr="SECRET_CASE_913 failed"),
            ExecutionResult(0),
        )
        supervisor = EngineeringSupervisor(model, backend, max_repairs=1)
        supervisor.run(task, auth, Event(), lambda _auth: True)
        self.assertNotIn("SECRET_CASE_913", model.failure_text)
        self.assertIn("Protected verification suite failed", model.failure_text)


if __name__ == "__main__":
    unittest.main()
