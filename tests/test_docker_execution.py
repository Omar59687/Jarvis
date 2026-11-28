from __future__ import annotations

from threading import Event, Thread
import hashlib
import json
from dataclasses import replace
import socket
import subprocess
import time
import unittest
from unittest.mock import patch

from jarvis_core.coding_agents import AgentChange, AgentTaskInput, IndexedSourceInput
from jarvis_core.docker_execution import (
    PINNED_PYTHON_IMAGE, RestrictedDockerBackend, parse_artifact_archive,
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


def _docker_ready() -> bool:
    try:
        result = subprocess.run(["docker", "version", "--format", "{{.Server.Version}}"],
                                capture_output=True, timeout=5, check=False)
        return result.returncode == 0 and bool(result.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        return False


@unittest.skipUnless(_docker_ready(), "Docker Desktop Linux engine unavailable")
class DockerExecutionAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.backend = RestrictedDockerBackend(PINNED_PYTHON_IMAGE, enabled=True)
        self.limits = ResourceLimits(wall_seconds=30, cpu_seconds=20,
                                     memory_bytes=512 * 1024 * 1024,
                                     process_count=32, writable_bytes=16 * 1024 * 1024,
                                     output_bytes=64 * 1024)

    def tearDown(self):
        if self.backend._task_id:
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
        while time.monotonic() < deadline:
            try:
                files = self.backend.export_artifacts(task.task_id)
                pid_file = next((x for x in files if x.path == "child.pid"), None)
                if pid_file:
                    break
            except EngineeringRuntimeError:
                pass
            time.sleep(0.2)
        else:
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
        self.assertNotEqual(inspect.stdout.strip(), "running")
        self.backend.close(task.task_id, quarantine=True)
        for pid in descendant_pids:
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                alive = subprocess.run(["wsl", "-d", "docker-desktop", "--", "sh", "-c",
                                        f"test -e /proc/{pid}"],
                                       capture_output=True, timeout=5, check=False)
                if alive.returncode != 0:
                    break
                time.sleep(0.1)
            self.assertNotEqual(alive.returncode, 0,
                                f"container process {pid} survived cancellation bound")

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
            backend.start(replace(_task(), task_id=task_id), self.limits)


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


if __name__ == "__main__":
    unittest.main()
