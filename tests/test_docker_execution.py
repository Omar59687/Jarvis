from __future__ import annotations

from threading import Event, Thread
import hashlib
import json
from dataclasses import replace
import os
import shutil
import socket
import subprocess
import time
import unittest
from unittest.mock import patch

from jarvis_core.coding_agents import AgentChange, AgentTaskInput, IndexedSourceInput
from jarvis_core.docker_execution import (
    PINNED_PYTHON_IMAGE, RestrictedDockerBackend, _validate_snapshot,
    parse_artifact_archive,
)
from jarvis_core.engineering_runtime import (
    ArtifactEntry, EngineeringRuntimeError, ExecutionResult, PythonCommand,
    PythonCommandRequest, ResourceLimits,
)


def _source(path: str, content: str) -> IndexedSourceInput:
    return IndexedSourceInput(path, hashlib.sha256(content.encode()).hexdigest(), content)


def _task(*, sleep_test: bool = False) -> AgentTaskInput:
    if sleep_test:
        source = (
            "import multiprocessing, os, time, unittest\n"
            "def _child():\n    while True: time.sleep(1)\n"
            "class SleepTests(unittest.TestCase):\n"
            " def test_wait(self):\n"
            "  child=multiprocessing.Process(target=_child); child.start()\n"
            "  open('/workspace/child.pid','w').write(str(child.pid))\n"
            "  time.sleep(30)\n"
        )
        return AgentTaskInput(
            "docker-cancel", "synthetic", "synthetic-repo", "a" * 40,
            "Test process-tree cancellation.",
            {"execution_enabled": True, "process_execution_enabled": True},
            (_source("test_sleep.py", source), _source("child.pid", "")),
            30, 4, 20_000, 40_000,
        )
    module = "def total(items):\n    return sum(items[1:])\n"
    tests = (
        "import unittest\nfrom calc import total\n"
        "class TotalTests(unittest.TestCase):\n"
        " def test_total(self): self.assertEqual(total([1,2,3]), 6)\n"
    )
    return AgentTaskInput(
        "docker-live", "synthetic", "synthetic-repo", "b" * 40,
        "Fix the missing first item.",
        {"execution_enabled": True, "process_execution_enabled": True},
        (_source("calc.py", module), _source("test_total.py", tests)),
        90, 4, 20_000, 40_000,
    )


REQUIRE_DOCKER_ACCEPTANCE_ENV = "JARVIS_REQUIRE_DOCKER_ACCEPTANCE"


def _require_docker_acceptance() -> bool:
    return os.environ.get(REQUIRE_DOCKER_ACCEPTANCE_ENV) == "1"


def _docker_acceptance_status() -> tuple[bool, str]:
    """Verify the exact Docker Desktop Linux engine and pinned image prerequisites.

    Uses the same restricted environment as RestrictedDockerBackend without
    pulling images or modifying runtime state.
    """
    docker = shutil.which("docker") or "docker"
    env = RestrictedDockerBackend._docker_env()
    try:
        version = subprocess.run(
            [docker, "version", "--format", "{{.Server.Os}}"],
            capture_output=True, timeout=5, check=False, env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        return (
            False,
            "Prepared Docker Desktop Linux engine unavailable "
            f"(set {REQUIRE_DOCKER_ACCEPTANCE_ENV}=1 to require)",
        )
    server_os = version.stdout.decode("utf-8", "replace").strip().lower()
    if version.returncode != 0 or server_os != "linux":
        return (
            False,
            "Prepared Docker Desktop Linux engine unavailable "
            f"(set {REQUIRE_DOCKER_ACCEPTANCE_ENV}=1 to require)",
        )
    try:
        inspect = subprocess.run(
            [docker, "image", "inspect", PINNED_PYTHON_IMAGE,
             "--format", "{{json .RepoDigests}}"],
            capture_output=True, timeout=5, check=False, env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        return (
            False,
            f"Pinned acceptance image {PINNED_PYTHON_IMAGE} could not be inspected "
            f"(set {REQUIRE_DOCKER_ACCEPTANCE_ENV}=1 to require)",
        )
    if inspect.returncode != 0:
        return (
            False,
            f"Pinned acceptance image {PINNED_PYTHON_IMAGE} not cached locally "
            f"(set {REQUIRE_DOCKER_ACCEPTANCE_ENV}=1 to require)",
        )
    try:
        digests = json.loads(inspect.stdout.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return (
            False,
            f"Pinned acceptance image {PINNED_PYTHON_IMAGE} metadata invalid "
            f"(set {REQUIRE_DOCKER_ACCEPTANCE_ENV}=1 to require)",
        )
    if not isinstance(digests, list) or PINNED_PYTHON_IMAGE not in digests:
        return (
            False,
            f"Pinned acceptance image {PINNED_PYTHON_IMAGE} digest mismatch "
            f"(set {REQUIRE_DOCKER_ACCEPTANCE_ENV}=1 to require)",
        )
    return True, "ready"


class DockerSnapshotUnitTests(unittest.TestCase):
    def test_scoped_snapshot_allows_read_only_tests_but_not_test_writes(self):
        task = replace(_task(), writable_paths=("calc.py",))
        archive = _validate_snapshot(task)
        self.assertTrue(archive)
        with self.assertRaisesRegex(EngineeringRuntimeError, "verification_asset_write_scope_rejected"):
            _validate_snapshot(replace(task, writable_paths=("calc.py", "test_total.py")))

    def test_scoped_snapshot_rejects_unclassified_read_only_source(self):
        task = _task()
        # A non-test path cannot be smuggled into the immutable fixture area.
        task = replace(
            task,
            indexed_sources=task.indexed_sources + (_source("notes.txt", "fixture"),),
            writable_paths=("calc.py",),
        )
        with self.assertRaisesRegex(EngineeringRuntimeError, "unclassified_read_only_snapshot_asset"):
            _validate_snapshot(task)

    def test_separate_protected_suite_is_pinned_but_never_writable(self):
        source = _source("main.py", "def answer(): return 42\n")
        test = _source("tests/test_answer.py", "def test_answer(): assert True\n")
        task = AgentTaskInput(
            "scoped-verify", "synthetic", "repository", "a" * 40,
            "Implement answer.",
            {"execution_enabled": True, "process_execution_enabled": True},
            (source,), 60, 1, 4096, 8192, ("main.py",), (test,),
        )
        self.assertTrue(_validate_snapshot(task))
        with self.assertRaisesRegex(EngineeringRuntimeError, "protected_verification_snapshot_invalid"):
            _validate_snapshot(replace(
                task,
                verification_sources=(_source("eval/holdouts/test_hidden.py", "def test_x(): pass\n"),),
            ))


class DockerExecutionAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.backend = None
        ready, reason = _docker_acceptance_status()
        if not ready:
            if _require_docker_acceptance():
                self.fail(f"Mandatory Docker acceptance prerequisites missing: {reason}")
            self.skipTest(reason)
        self.backend = RestrictedDockerBackend(PINNED_PYTHON_IMAGE, enabled=True)
        self.limits = ResourceLimits(wall_seconds=30, cpu_seconds=20,
                                     memory_bytes=512 * 1024 * 1024,
                                     process_count=32, writable_bytes=16 * 1024 * 1024,
                                     output_bytes=64 * 1024)

    def tearDown(self):
        if self.backend is not None and self.backend._task_id:
            self.backend.close(self.backend._task_id, quarantine=True)

    def test_real_container_boundary_failure_repair_export_and_cleanup(self):
        task = _task()
        with socket.socket() as canary:
            canary.bind(("127.0.0.1", 0))
            canary.listen(1)
            canary.settimeout(0.2)
            port = canary.getsockname()[1]
            report = self.backend.start(task, self.limits)
            self.assertEqual(report.image_digest, PINNED_PYTHON_IMAGE.rsplit("@", 1)[1])
            self.assertEqual(report.uid, 65532)
            self.assertEqual(report.network_mode, "none")
            self.assertTrue(report.read_only_root)
            self.assertEqual(report.cap_drop, ("ALL",))
            self.assertTrue(report.no_new_privileges)
            self.assertEqual(report.bind_mounts, ())
            self.assertEqual(report.memory_limit, self.limits.memory_bytes)
            probe = self.backend.containment_probe(task.task_id, host_loopback_port=port)
            self.assertEqual(probe["uid"], 65532)
            self.assertEqual(probe["cap_eff"], "0000000000000000")
            self.assertFalse(probe["root_write"])
            self.assertFalse(probe["docker_socket"])
            self.assertEqual(probe["host_paths"], [])
            self.assertFalse(probe["host_loopback_reached"])
            self.assertFalse(probe["internet_reached"])
            self.assertTrue(probe["workspace_write"])
            self.assertEqual(probe["cgroup_limits"]["memory.max"], str(self.limits.memory_bytes))
            self.assertEqual(probe["cgroup_limits"]["pids.max"], str(self.limits.process_count))

            compile_result = self.backend.execute(
                task, PythonCommandRequest(PythonCommand.COMPILE, ("calc.py",)),
                self.limits, Event())
            self.assertEqual(compile_result.exit_code, 0, compile_result.stderr)
            failed = self.backend.execute(
                task, PythonCommandRequest(PythonCommand.UNITTEST), self.limits, Event())
            self.assertNotEqual(failed.exit_code, 0)
            self.assertIn("FAILED", failed.stderr)
            self.backend.apply_changes(task.task_id, (
                AgentChange("calc.py", "def total(items):\n    return sum(items)\n"),
            ))
            passed = self.backend.execute(
                task, PythonCommandRequest(PythonCommand.UNITTEST), self.limits, Event())
            self.assertEqual(passed.exit_code, 0, passed.stderr)
            artifacts = self.backend.export_artifacts(task.task_id)
            self.assertEqual({entry.path for entry in artifacts}, {"calc.py", "test_total.py"})
            self.assertEqual(next(a.content for a in artifacts if a.path == "calc.py"),
                             b"def total(items):\n    return sum(items)\n")
            container_id = report.container_id
        self.backend.close(task.task_id)
        inspection = subprocess.run(["docker", "inspect", container_id],
                                    capture_output=True, timeout=5, check=False)
        self.assertNotEqual(inspection.returncode, 0, "container was not removed")

    def test_cancellation_kills_container_containing_descendant_process(self):
        task = _task(sleep_test=True)
        report = self.backend.start(task, self.limits)
        cancelled = Event()
        outcome: list[ExecutionResult] = []

        def execute():
            outcome.append(self.backend.execute(
                task, PythonCommandRequest(PythonCommand.UNITTEST), self.limits, cancelled))

        worker = Thread(target=execute)
        worker.start()
        deadline = time.monotonic() + 10
        child_pid = None
        while time.monotonic() < deadline:
            try:
                files = self.backend.export_artifacts(task.task_id)
                pid_file = next((x for x in files if x.path == "child.pid"), None)
                raw_pid = pid_file.content.decode("ascii").strip() if pid_file else ""
                if raw_pid.isdigit() and 1 < int(raw_pid) < 2**31:
                    candidate = int(raw_pid)
                    try:
                        self.backend._cli(["exec", report.container_id, "python", "-I", "-c",
                                           "import os,sys; os.kill(int(sys.argv[1]),0)", raw_pid],
                                          timeout=3)
                        child_pid = candidate
                        break
                    except EngineeringRuntimeError:
                        pass
            except EngineeringRuntimeError:
                pass
            time.sleep(0.2)
        if child_pid is None:
            self.fail("synthetic child process did not start")
        top = None
        descendant_pids = []
        tree_deadline = time.monotonic() + 3
        while time.monotonic() < tree_deadline:
            top = subprocess.run(["docker", "top", report.container_id, "-eo", "pid,comm"],
                                 capture_output=True, text=True, timeout=5, check=True)
            descendant_pids = [line.split()[0] for line in top.stdout.splitlines()[1:]
                               if len(line.split()) >= 2 and line.split()[0].isdigit()]
            if len(descendant_pids) >= 3:
                break
            time.sleep(0.1)
        self.assertGreaterEqual(len(descendant_pids), 3, top.stdout)
        self.backend._cli(["exec", report.container_id, "python", "-I", "-c",
                           "import os,sys; os.kill(int(sys.argv[1]),0)", str(child_pid)],
                          timeout=5)
        cancel_started = time.monotonic()
        cancelled.set()
        worker.join(timeout=12)
        cancel_elapsed = time.monotonic() - cancel_started
        self.assertFalse(worker.is_alive(), "cancel did not return")
        self.assertLessEqual(cancel_elapsed, 12, "cancellation exceeded its acceptance bound")
        self.assertTrue(outcome and outcome[0].cancelled)
        inspect = subprocess.run(["docker", "inspect", report.container_id,
                                  "--format", "{{.State.Status}}"],
                                 capture_output=True, text=True, timeout=5, check=False)
        self.assertNotEqual(inspect.returncode, 0,
                            "cancelled task container and its process namespace still exist")
        task_label = hashlib.sha256(task.task_id.encode()).hexdigest()
        remaining = subprocess.run(
            ["docker", "ps", "-aq", "--filter", "label=com.jarvis.m09.owner=jarvis",
             "--filter", f"label=com.jarvis.m09.task={task_label}"],
            capture_output=True, text=True, timeout=5, check=True)
        self.assertEqual(remaining.stdout.strip(), "",
                         "owned task container remained after cancellation")

    def test_cancellation_already_set_removes_container_before_return(self):
        task = _task()
        report = self.backend.start(task, self.limits)
        cancelled = Event()
        cancelled.set()
        result = self.backend.execute(
            task, PythonCommandRequest(PythonCommand.UNITTEST), self.limits, cancelled)
        self.assertTrue(result.cancelled)
        self.assertIn(task.task_id, self.backend._quarantined_task_ids)
        inspection = subprocess.run(["docker", "inspect", report.container_id],
                                    capture_output=True, timeout=5, check=False)
        self.assertNotEqual(inspection.returncode, 0, "cancelled container still exists")

class DockerBackendUnitTests(unittest.TestCase):
    def test_cleanup_failure_retains_owned_container_and_quarantines_task(self):
        task_id = "cleanup-task"
        backend = RestrictedDockerBackend(PINNED_PYTHON_IMAGE, enabled=True)
        backend._container_id = "a" * 64
        backend._task_id = task_id
        backend._task_label_digest = hashlib.sha256(task_id.encode()).hexdigest()
        inspect = json.dumps([{"Config": {"Labels": {
            "com.jarvis.m09.owner": "jarvis",
            "com.jarvis.m09.task": backend._task_label_digest,
        }}}]).encode()

        def fake_cli(args, **_kwargs):
            if args[0] == "inspect":
                return inspect
            if args[0] == "rm":
                raise EngineeringRuntimeError("docker_engine_unavailable")
            return b""

        with patch.object(backend, "_cli", side_effect=fake_cli):
            with self.assertRaisesRegex(EngineeringRuntimeError, "container_cleanup_failed"):
                backend.close(task_id, quarantine=True)
        self.assertEqual(backend._container_id, "a" * 64)
        self.assertIn(task_id, backend._quarantined_task_ids)
        backend._container_id = None
        with self.assertRaisesRegex(EngineeringRuntimeError, "task_environment_quarantined"):
            backend.start(replace(_task(), task_id=task_id), ResourceLimits())

    def test_docker_readiness_skips_when_engine_or_pinned_image_unavailable(self):
        missing_engine = subprocess.CompletedProcess(
            ["docker"], 1, stdout=b"", stderr=b"context not found",
        )
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(REQUIRE_DOCKER_ACCEPTANCE_ENV, None)
            with patch("tests.test_docker_execution.subprocess.run", return_value=missing_engine):
                ready, reason = _docker_acceptance_status()
                self.assertFalse(ready)
                self.assertIn("Linux engine unavailable", reason)
                case = DockerExecutionAcceptanceTests(
                    "test_cancellation_already_set_removes_container_before_return",
                )
                with self.assertRaises(unittest.SkipTest):
                    case.setUp()

        linux_engine = subprocess.CompletedProcess(["docker"], 0, stdout=b"linux\n", stderr=b"")
        missing_image = subprocess.CompletedProcess(["docker"], 1, stdout=b"", stderr=b"No such image")
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(REQUIRE_DOCKER_ACCEPTANCE_ENV, None)
            with patch("tests.test_docker_execution.subprocess.run",
                       side_effect=[linux_engine, missing_image]):
                ready, reason = _docker_acceptance_status()
                self.assertFalse(ready)
                self.assertIn("not cached locally", reason)

    def test_mandatory_docker_acceptance_fails_explicitly_when_prerequisites_missing(self):
        linux_engine = subprocess.CompletedProcess(["docker"], 0, stdout=b"linux\n", stderr=b"")
        missing_image = subprocess.CompletedProcess(["docker"], 1, stdout=b"", stderr=b"No such image")
        with patch.dict(os.environ, {REQUIRE_DOCKER_ACCEPTANCE_ENV: "1"}, clear=False):
            with patch("tests.test_docker_execution.subprocess.run",
                       side_effect=[linux_engine, missing_image]):
                case = DockerExecutionAcceptanceTests(
                    "test_cancellation_already_set_removes_container_before_return",
                )
                with self.assertRaisesRegex(
                    AssertionError,
                    "Mandatory Docker acceptance prerequisites missing",
                ):
                    case.setUp()

    def test_start_imports_protected_verification_archive_into_readonly_verification_root(self):
        task_id = "verification-import-task"
        limits = ResourceLimits()
        task = AgentTaskInput(
            task_id, "synthetic", "synthetic-repo", "a" * 40,
            "Verify read-only verification archive import.",
            {"execution_enabled": True, "process_execution_enabled": True},
            (_source("src/discounts.py", "def f(): return 1\n"),),
            60, 10, 65536, 65536,
            ("src/discounts.py",),
            (_source("verification/test_discounts.py", "import unittest\n"),),
        )
        backend = RestrictedDockerBackend(PINNED_PYTHON_IMAGE, enabled=True)
        container_id = "c" * 64
        task_label = hashlib.sha256(task_id.encode("utf-8")).hexdigest()
        inspect_payload = json.dumps([{
            "Config": {
                "User": "65532:65532",
                "Labels": {
                    "com.jarvis.m09.owner": "jarvis",
                    "com.jarvis.m09.task": task_label,
                },
            },
            "Mounts": [],
            "HostConfig": {
                "NetworkMode": "none",
                "ReadonlyRootfs": True,
                "CapDrop": ["ALL"],
                "SecurityOpt": ["no-new-privileges:true"],
                "Memory": limits.memory_bytes,
                "PidsLimit": limits.process_count,
                "NanoCpus": 1_000_000_000,
                "Tmpfs": {
                    "/workspace": f"rw,nosuid,nodev,noexec,size={limits.writable_bytes},uid=65532,gid=65532,mode=700",
                    "/tmp": "rw,nosuid,nodev,noexec,size=16777216,uid=65532,gid=65532,mode=700",
                    "/verification": "rw,nosuid,nodev,noexec,size=16777216,uid=0,gid=0,mode=755",
                    "/verification-code": "rw,nosuid,nodev,noexec,size=16777216,uid=0,gid=0,mode=755",
                    "/readonly-context": "rw,nosuid,nodev,noexec,size=16777216,uid=0,gid=0,mode=755",
                },
            },
        }]).encode("utf-8")
        cli_calls: list[list[str]] = []

        def fake_cli(args, **_kwargs):
            cli_calls.append(list(args))
            if args[:2] == ["image", "inspect"]:
                return json.dumps([PINNED_PYTHON_IMAGE]).encode("utf-8")
            if args[0] == "create":
                return (container_id + "\n").encode("utf-8")
            if args[0] == "inspect":
                return inspect_payload
            return b""

        with patch.object(backend, "_cli", side_effect=fake_cli):
            report = backend.start(task, limits)

        self.assertEqual(report.container_id, container_id)
        self.assertIsNotNone(backend.execution_attestation)
        self.assertTrue(backend.execution_attestation["verification_assets_immutable_observed"])
        verification_imports = [
            call for call in cli_calls
            if call[:2] == ["exec", "-i"] and "--workdir" in call and call[call.index("--workdir") + 1] == "/verification"
        ]
        self.assertEqual(len(verification_imports), 1)
        self.assertIn("--user", verification_imports[0])
        self.assertEqual(verification_imports[0][verification_imports[0].index("--user") + 1], "0:0")


class ArtifactArchiveValidationTests(unittest.TestCase):
    def test_hostile_archive_member_types_and_traversal_are_rejected(self):
        import io
        import tarfile

        for name, kind in (("../escape.py", tarfile.REGTYPE),
                           ("safe.py", tarfile.SYMTYPE)):
            stream = io.BytesIO()
            with tarfile.open(fileobj=stream, mode="w") as archive:
                info = tarfile.TarInfo(name)
                info.type = kind
                if kind == tarfile.REGTYPE:
                    info.size = 4
                    archive.addfile(info, io.BytesIO(b"pass"))
                else:
                    info.linkname = "../../secret"
                    archive.addfile(info)
            with self.subTest(name=name), self.assertRaises(EngineeringRuntimeError):
                parse_artifact_archive(stream.getvalue(), allowed_paths={"safe.py"})

    def test_fast_exiting_output_overflow_still_enforces_limit_and_quarantines(self):
        import io
        task = _task()
        limits = ResourceLimits(wall_seconds=10, cpu_seconds=10,
                                memory_bytes=128 * 1024 * 1024,
                                process_count=16, writable_bytes=8 * 1024 * 1024,
                                output_bytes=1024)
        backend = RestrictedDockerBackend(PINNED_PYTHON_IMAGE, enabled=True)
        backend._container_id = "b" * 64
        backend._task_id = task.task_id
        backend._limits = limits

        class FastOverflowProcess:
            returncode = 0
            def __init__(self):
                self.stdout = io.BytesIO(b"x" * 2048)
                self.stderr = io.BytesIO(b"")
            def poll(self):
                return 0
            def wait(self, timeout=None):
                return 0
            def kill(self):
                pass

        closed = []
        with patch("jarvis_core.docker_execution.subprocess.Popen",
                   return_value=FastOverflowProcess()), \
             patch.object(backend, "close",
                          side_effect=lambda tid, *, quarantine=False: closed.append((tid, quarantine))):
            result = backend.execute(
                task, PythonCommandRequest(PythonCommand.UNITTEST), limits, Event())
        self.assertEqual(result.exit_code, 124)
        self.assertEqual(len(result.stdout), 1024)
        self.assertEqual(closed, [(task.task_id, True)])


if __name__ == "__main__":
    unittest.main()
