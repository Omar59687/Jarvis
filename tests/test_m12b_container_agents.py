"""Automated unit tests for M12-B containerized external-agent isolation & allowlist proxy."""
from __future__ import annotations

import hashlib
import json
import subprocess
import unittest

from jarvis_core.coding_agents import CodingCapability, IndexedSourceInput
from jarvis_core.container_agents import (
    ContainerIsolationSpec,
    ContainerizedAgentRunner,
    ContainerizedCodexAdapter,
    validate_outbound_allowlist,
)
from jarvis_core.docker_execution import PINNED_PYTHON_IMAGE
from jarvis_core.external_agents import (
    ExternalAgentBudget,
    ExternalAgentSessionState,
    ExternalAgentTaskContract,
)
from jarvis_core.t3_code_adapter import ExternalAdapterError


class ContainerIsolationSpecTests(unittest.TestCase):
    def test_outbound_allowlist_rejects_ips_wildcards_and_host_local(self) -> None:
        self.assertEqual(validate_outbound_allowlist(["API.OpenAI.com"]), ("api.openai.com",))
        for bad in (
            ["127.0.0.1"],
            ["169.254.169.254"],
            ["*.openai.com"],
            ["localhost"],
            ["host.docker.internal"],
            ["gateway.docker.internal"],
            ["service.local"],
            ["internal.internal"],
            [""],
        ):
            with self.assertRaises(ValueError, msg=f"Should reject {bad}"):
                validate_outbound_allowlist(bad)

    def test_spec_requires_digest_pinned_images_and_bounded_limits(self) -> None:
        valid = ContainerIsolationSpec()
        valid.validate()
        with self.assertRaises(ValueError):
            ContainerIsolationSpec(agent_image="python:3.12-slim").validate()
        with self.assertRaises(ValueError):
            ContainerIsolationSpec(proxy_image="python:latest").validate()
        with self.assertRaises(ValueError):
            ContainerIsolationSpec(memory_bytes=2 * 1024 * 1024 * 1024).validate()
        with self.assertRaises(ValueError):
            ContainerIsolationSpec(pids_limit=512).validate()

    def test_mocked_canary_runner_and_cleanup_verification(self) -> None:
        calls: list[list[str]] = []

        def fake_cli(argv: list[str], *, input_bytes=None, timeout=30.0):
            calls.append(argv)
            sub = argv[1:]
            if sub[:2] == ["network", "create"]:
                return subprocess.CompletedProcess(argv, 0, b"net-001\n", b"")
            if sub[0] == "create" and "proxy" in " ".join(sub):
                return subprocess.CompletedProcess(argv, 0, b"proxy-001\n", b"")
            if sub[0] == "create":
                return subprocess.CompletedProcess(argv, 0, b"agent-001\n", b"")
            if sub[0] == "inspect" and "--format" in sub:
                return subprocess.CompletedProcess(argv, 0, b"172.25.0.2\n", b"")
            if sub[0] == "inspect" and sub[1] == "agent-001" and len(sub) == 2:
                # First call is pre-start containment inspect; second call is post-rm cleanup verify
                inspect_count = sum(1 for c in calls if c[1:3] == ["inspect", "agent-001"] and len(c) == 3)
                if inspect_count == 1:
                    payload = [{"HostConfig": {"ReadonlyRootfs": True, "Binds": None}, "Mounts": []}]
                    return subprocess.CompletedProcess(argv, 0, json.dumps(payload).encode(), b"")
                return subprocess.CompletedProcess(argv, 1, b"", b"No such object")
            if sub[0] == "inspect" and sub[1] == "proxy-001":
                return subprocess.CompletedProcess(argv, 1, b"", b"No such object")
            if sub[:2] == ["network", "inspect"]:
                return subprocess.CompletedProcess(argv, 1, b"", b"No such network")
            if sub[0] == "exec" and "-i" not in sub:
                probe = {
                    "uid": 65532,
                    "synthetic_readable": True,
                    "root_write_blocked": True,
                    "host_canary_inaccessible": True,
                    "direct_internet_blocked": True,
                    "proxy_disallowed_host_blocked": True,
                    "proxy_host_loopback_blocked": True,
                }
                return subprocess.CompletedProcess(argv, 0, json.dumps(probe).encode(), b"")
            if sub[0] == "stats":
                return subprocess.CompletedProcess(argv, 0, b"24.5MiB / 512MiB\n", b"")
            return subprocess.CompletedProcess(argv, 0, b"ok\n", b"")

        runner = ContainerizedAgentRunner(cli_runner=fake_cli)
        src = IndexedSourceInput("app.py", hashlib.sha256(b"print(1)\n").hexdigest(), "print(1)\n")
        report = runner.run_isolation_canaries([src])
        self.assertTrue(report.all_passed)
        self.assertTrue(report.cleanup_verified)
        self.assertTrue(report.direct_internet_blocked)
        self.assertTrue(report.proxy_disallowed_host_blocked)
        self.assertTrue(report.proxy_host_loopback_blocked)
        self.assertGreater(report.measured_memory_bytes or 0, 0)

    def test_containerized_codex_adapter_fail_closed_without_auth_or_image(self) -> None:
        def ready_cli(argv: list[str], *, input_bytes=None, timeout=30.0):
            if argv[1] == "info":
                return subprocess.CompletedProcess(argv, 0, json.dumps({"OSType": "linux", "MemTotal": 8 * 1024**3, "NCPU": 8, "ServerVersion": "29.9.3"}).encode(), b"")
            return subprocess.CompletedProcess(argv, 1, b"", b"absent")

        runner = ContainerizedAgentRunner(cli_runner=ready_cli)
        contract = ExternalAgentTaskContract(
            task_id="t1", project_id="p1", workspace_id="w1", repository_id="r1",
            base_commit="a" * 40, objective="Analyze app.py",
            project_context={"untrusted_data": True},
            allowed_operations=(CodingCapability.READ_REPOSITORY_METADATA,),
            expected_deliverables=("report.json",),
            acceptance_criteria=("Report produced",),
            budget=ExternalAgentBudget(timeout_seconds=120),
        )

        # Missing auth fails closed
        no_auth = ContainerizedCodexAdapter(runner=runner, auth_secret_provider=lambda: None)
        with self.assertRaises(ExternalAdapterError) as ctx:
            no_auth.create_session(contract)
        self.assertEqual(ctx.exception.code, "auth_failure")

        # Synthetic placeholder only: this does not establish Codex subscription
        # auth compatibility or credential isolation. Dispatch remains fail-closed.
        with_auth = ContainerizedCodexAdapter(runner=runner, auth_secret_provider=lambda: "ephemeral-test-token")
        s = with_auth.create_session(contract)
        self.assertEqual(s.state, ExternalAgentSessionState.CREATED)
        with self.assertRaises(ExternalAdapterError) as ctx2:
            with_auth.submit_task(s.session_id, contract)
        self.assertEqual(ctx2.exception.code, "provider_image_not_provisioned")
        cancelled = with_auth.cancel_session(s.session_id, reason="stop")
        self.assertEqual(cancelled.state, ExternalAgentSessionState.CANCELLED)


if __name__ == "__main__":
    unittest.main()
