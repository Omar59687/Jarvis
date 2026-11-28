"""End-to-end synthetic Qwen repair acceptance in the restricted Docker backend."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import socket
import sys
import tempfile
import time
from threading import Event

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jarvis_core.coding_agents import AgentTaskInput, IndexedSourceInput
from jarvis_core.docker_execution import PINNED_PYTHON_IMAGE, RestrictedDockerBackend
from jarvis_core.engineering_runtime import (
    AuthorizationReplayStore, EngineeringSupervisor, PythonCommand,
    PythonCommandRequest, ResourceLimits, authorize_execution,
)
from jarvis_core.lmstudio import LMStudioBionicClient
from jarvis_core.python_engineering import EngineeringModelError, LocalPythonEngineeringAdapter


BASE_URL = "http://127.0.0.1:1235"
SOURCES = {
    "src/summary.py": "def summarize(values):\n    return sum(values[1:])\n",
    "test_summary.py": (
        "import unittest\nfrom src.summary import summarize\n"
        "class SummaryTests(unittest.TestCase):\n"
        " def test_first_value_is_included(self):\n"
        "  self.assertEqual(summarize([1, 2, 3]), 6)\n"
    ),
}


class CountingAdapter(LocalPythonEngineeringAdapter):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.failure_analyses = 0
        self.repair_proposals = 0

    def analyze_failure(self, task, failure, cancelled=None):
        self.failure_analyses += 1
        return super().analyze_failure(task, failure, cancelled)

    def propose(self, task, cancelled):
        self.repair_proposals += 1
        return super().propose(task, cancelled)


def task_input() -> AgentTaskInput:
    sources = tuple(IndexedSourceInput(path, hashlib.sha256(text.encode()).hexdigest(), text)
                    for path, text in SOURCES.items())
    return AgentTaskInput(
        "m09-live-docker-synthetic", "m09-synthetic-workspace",
        "m09-synthetic-repository", "c" * 40,
        "Fix summarize so it includes the first value. Keep the focused unittest passing.",
        {"execution_enabled": True, "process_execution_enabled": True}, sources,
        90, 4, 20_000, 65_536,
    )


def main() -> int:
    task = task_input()
    limits = ResourceLimits(wall_seconds=60, cpu_seconds=40,
                            memory_bytes=512 * 1024 * 1024, process_count=32,
                            writable_bytes=16 * 1024 * 1024, output_bytes=65_536)
    adapter = CountingAdapter(
        LMStudioBionicClient(BASE_URL, timeout=120, reasoning="off"),
        model="qwen3.5-4b", max_output_tokens=2048,
    )
    backend = RestrictedDockerBackend(PINNED_PYTHON_IMAGE, enabled=True)
    record: dict[str, object] = {
        "model": "qwen3.5-4b", "execution": "actual Docker container",
        "simulated": False, "status": "BLOCKED",
    }
    stage = "plan"
    try:
        plan = adapter.plan(task, Event())
        record["plan_steps"] = len(plan.steps)
        with socket.socket() as canary:
            canary.bind(("127.0.0.1", 0))
            canary.listen(1)
            canary.settimeout(0.2)
            report = backend.start(task, limits)
            stage = "containment_probe"
            record["container_digest"] = report.image_digest
            probe = backend.containment_probe(task.task_id, host_loopback_port=canary.getsockname()[1])
            record["containment"] = {
                "non_root": probe.get("uid") == 65532,
                "capabilities_dropped": probe.get("cap_eff") == "0000000000000000",
                "no_host_paths_or_socket": not probe.get("host_paths") and not probe.get("docker_socket"),
                "network_and_loopback_denied": not probe.get("internet_reached") and not probe.get("host_loopback_reached"),
                "resource_limits_present": bool(probe.get("cgroup_limits", {}).get("memory.max")),
            }
        manifest_sha256 = hashlib.sha256(json.dumps(
            task.capability_manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        authorization = authorize_execution(
            confirmed=True, task_id=task.task_id, principal_id="synthetic-acceptance-owner",
            task=task, manifest_sha256=manifest_sha256,
            commands=(PythonCommandRequest(PythonCommand.COMPILE, ("src/summary.py",)),
                      PythonCommandRequest(PythonCommand.UNITTEST)),
            expires_monotonic=time.monotonic() + 300,
            limits=limits,
        )
        with tempfile.TemporaryDirectory(prefix="jarvis-m09-auth-") as directory:
            stage = "supervised_execution_and_repair"
            supervisor = EngineeringSupervisor(
                adapter, backend, max_repairs=2, limits=limits,
                replay_store=AuthorizationReplayStore(str(Path(directory) / "replay.sqlite")),
            )
            results = supervisor.run(task, authorization, Event(), lambda _authorization: True)
        record["command_exit_codes"] = [result.exit_code for result in results]
        record["failure_analysis_count"] = adapter.failure_analyses
        record["repair_proposal_count"] = adapter.repair_proposals
        record["failure_analysis_and_repair"] = (
            adapter.failure_analyses >= 1 and adapter.repair_proposals >= 1)
        artifacts = backend.export_artifacts(task.task_id)
        record["exported_paths"] = sorted(entry.path for entry in artifacts)
        record["patch_validated"] = (
            {entry.path for entry in artifacts} == set(SOURCES)
            and any(entry.path == "src/summary.py" and b"sum(values)" in entry.content
                    for entry in artifacts)
        )
        record["status"] = "PASSED" if (
            results and results[0].exit_code == 0
            and results[-1].exit_code == 0
            and record["failure_analysis_and_repair"]
            and all(record["containment"].values())
            and record["patch_validated"]
        ) else "FAILED"
        stage = "complete"
    except EngineeringModelError as exc:
        record["reason"] = str(exc)
        record["stage"] = stage
        record["failure_analysis_count"] = adapter.failure_analyses
        record["repair_proposal_count"] = adapter.repair_proposals
    except Exception as exc:
        record["reason"] = type(exc).__name__
        record["stage"] = stage
    finally:
        if backend._task_id:
            backend.close(backend._task_id, quarantine=record["status"] != "PASSED")
    print(json.dumps(record, sort_keys=True))
    return 0 if record["status"] == "PASSED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
