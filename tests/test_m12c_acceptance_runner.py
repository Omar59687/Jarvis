"""Focused offline tests for the M12-C automated acceptance runner."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from jarvis_core.autonomous_engineering import m12c_live_acceptance_scope
from jarvis_core.engineering_runtime import ArtifactEntry, ExecutionResult
from jarvis_core.model_provider import GenerationResult
from prototypes.m03_b1.service import make_server
from scripts import m12c_acceptance

ROOT = Path(__file__).resolve().parents[1]


class _FakeModelLifecycle:
    def __init__(self) -> None:
        self.active_model: str | None = m12c_acceptance.MODEL
        self.owned = True
        self.ensure_calls: list[str] = []
        self.unload_calls: int = 0

    def owns_active_model(self, model_id: str) -> bool:
        return self.owned and self.active_model == model_id

    def ensure_model_loaded(self, model_id: str, **kwargs):
        self.ensure_calls.append(model_id)
        self.active_model = model_id
        self.owned = True
        return None

    def unload_active_model(self, **kwargs):
        self.unload_calls += 1
        self.active_model = None
        self.owned = False
        return 0.05

    def refresh_status(self, *, timeout: float = 5.0):
        return {
            "state": "ready" if self.active_model else "idle",
            "active_model": self.active_model,
            "active_inference_count": 0,
            "telemetry": {
                "ram_telemetry_available": True,
                "vram_telemetry_available": True,
                "ram_free_bytes": 6 * 1024**3,
                "vram_free_bytes": 6 * 1024**3,
            },
        }


class _FakeRepairProvider:
    timeout = 2.0

    def __init__(self) -> None:
        self.operations: list[str] = []

    def generate(self, prompt, model, **kwargs):
        value = json.loads(prompt)
        op = value.get("operation")
        self.operations.append(str(op))
        if op == "plan":
            return GenerationResult(model, json.dumps({
                "summary": "Inspect the pinned discount module and run protected tests.",
                "steps": ["Inspect source", "Run protected suite", "Repair if needed"],
                "risks": [],
                "test_targets": ["verification/m12c_live_acceptance/test_discounts.py"],
            }), True)
        if op == "analyze_failure":
            return GenerationResult(model, json.dumps({
                "analysis": "Synthetic offline failure analysis",
                "repair_objective": "Apply a bounded synthetic update to the allowed source.",
            }), True)
        # Placeholder non-solution edit used only to exercise the repair/diff pipeline.
        source_path = m12c_acceptance.m12c_live_acceptance_scope()["allowed_paths"][0]
        base_text = (ROOT / source_path).read_text(encoding="utf-8")
        return GenerationResult(model, json.dumps({
            "analysis": "Synthetic offline repair step",
            "changes": [{
                "path": source_path,
                "content": base_text + "\n# synthetic-offline-marker\n",
            }],
            "evidence_paths": [source_path],
        }), True)


class _FakeIsolatedBackend:
    """Offline stand-in simulating an initial test failure followed by bounded repair."""

    def __init__(self) -> None:
        self._container_id: str | None = None
        self._calls = 0
        self._entries: tuple[ArtifactEntry, ...] = ()

    def start(self, task, limits):
        self._container_id = "synthetic-offline-container"
        self.task_id = task.task_id
        self._entries = tuple(
            ArtifactEntry(s.relative_path, s.content.encode("utf-8"))
            for s in task.indexed_sources
            if s.relative_path in set(task.writable_paths or ())
        )

    def apply_changes(self, task_id, changes):
        self._entries = tuple(
            ArtifactEntry(item.relative_path, item.new_content.encode("utf-8"))
            for item in changes
        )

    def prepare_verification_snapshot(self, task_id, entries):
        self._entries = tuple(entries)
        return hashlib.sha256(json.dumps(
            sorted((item.path, hashlib.sha256(item.content).hexdigest()) for item in entries),
            separators=(",", ":"),
        ).encode()).hexdigest()

    def execute(self, task, request, limits, cancelled):
        self._calls += 1
        if self._calls == 1:
            return ExecutionResult(
                1,
                stdout='JARVIS_TEST_RESULT:{"errors":0,"failures":1,"passed":false,"tests_run":1}\n',
                simulated=True,
                resource_usage={
                    "memory_current_bytes": 16 * 1024 * 1024,
                    "memory_peak_bytes": 24 * 1024 * 1024,
                    "pids_current": 2,
                    "cpu_usage_usec": 12000,
                },
            )
        return ExecutionResult(
            0,
            stdout='JARVIS_TEST_RESULT:{"errors":0,"failures":0,"passed":true,"tests_run":1}\n',
            simulated=True,
            resource_usage={
                "memory_current_bytes": 18 * 1024 * 1024,
                "memory_peak_bytes": 28 * 1024 * 1024,
                "pids_current": 2,
                "cpu_usage_usec": 15000,
            },
        )

    def export_artifacts(self, task_id):
        return self._entries

    def close(self, task_id, *, quarantine=False):
        self._container_id = None


class M12CAcceptanceRunnerTests(unittest.TestCase):
    def test_deterministic_mode_remains_isolated_and_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            work_dir = Path(tmp) / "det"
            first = m12c_acceptance.run(work_dir)
            second = m12c_acceptance.run(work_dir)
            self.assertEqual(first["mode"], "deterministic")
            self.assertEqual(first["result"], "PASS")
            self.assertEqual(first["job_state"], "plan_ready")
            self.assertEqual(first["job_count"], 1)
            self.assertEqual(second["result"], "PASS")
            self.assertEqual(second["job_count"], 1)

    def test_real_mode_declined_owner_approval_stops_before_authorize_and_unloads(self):
        lifecycle = _FakeModelLifecycle()
        provider = _FakeRepairProvider()
        cleaned_tasks: list[str | None] = []
        presented_plans: list[str] = []

        def fake_server_factory(*, db, scope, base_url, pairing_code):
            return make_server(
                0,
                generator=provider,
                provider="llamacpp",
                model=m12c_acceptance.MODEL,
                actor_id=m12c_acceptance.PRINCIPAL,
                database=db,
                pairing_code=pairing_code,
                engineering_execution_enabled=True,
                engineering_execution_scope=scope,
                engineering_backend_factory=lambda: _FakeIsolatedBackend(),
                engineering_resource_admission=lambda: {
                    "active_model": m12c_acceptance.MODEL,
                    "free_ram_bytes": 6 * 1024**3,
                    "free_vram_bytes": 6 * 1024**3,
                    "required_free_ram_bytes": 4 * 1024**3 + 512 * 1024**2,
                    "required_free_vram_bytes": 4 * 1024**3,
                },
                model_lifecycle=lifecycle,
            )

        def decline(job):
            presented_plans.append(m12c_acceptance.format_plan_for_owner_approval(job))
            return False

        def fake_cleanup(task_id):
            cleaned_tasks.append(task_id)
            return {"checked": True, "removed_containers": [], "remaining_containers": []}

        with tempfile.TemporaryDirectory() as tmp:
            work_dir = Path(tmp) / "real-declined"
            report = m12c_acceptance.run_real(
                work_dir,
                base_url="http://127.0.0.1:1236",
                approval_callback=decline,
                server_factory=fake_server_factory,
                container_cleanup=fake_cleanup,
                poll_interval=0.05,
                execution_timeout=30.0,
            )
            self.assertEqual(report["mode"], "real")
            self.assertEqual(report["result"], "DECLINED")
            self.assertFalse(report["owner_approved"])
            self.assertEqual(report["job_state"], "plan_ready")
            self.assertEqual(len(presented_plans), 1)
            self.assertIn("Plan SHA-256:", presented_plans[0])
            self.assertIn("examples/m12c_live_acceptance/src/discounts.py", presented_plans[0])
            self.assertEqual(lifecycle.unload_calls, 1)
            self.assertEqual(len(cleaned_tasks), 1)
            self.assertTrue((work_dir / "evidence.json").is_file())

    def test_real_mode_approved_flow_collects_evidence_diff_resources_and_cleans_up(self):
        lifecycle = _FakeModelLifecycle()
        provider = _FakeRepairProvider()
        cleaned_tasks: list[str | None] = []

        def fake_server_factory(*, db, scope, base_url, pairing_code):
            return make_server(
                0,
                generator=provider,
                provider="llamacpp",
                model=m12c_acceptance.MODEL,
                actor_id=m12c_acceptance.PRINCIPAL,
                database=db,
                pairing_code=pairing_code,
                engineering_execution_enabled=True,
                engineering_execution_scope=scope,
                engineering_backend_factory=lambda: _FakeIsolatedBackend(),
                engineering_resource_admission=lambda: {
                    "active_model": m12c_acceptance.MODEL,
                    "free_ram_bytes": 6 * 1024**3,
                    "free_vram_bytes": 6 * 1024**3,
                    "required_free_ram_bytes": 4 * 1024**3 + 512 * 1024**2,
                    "required_free_vram_bytes": 4 * 1024**3,
                },
                model_lifecycle=lifecycle,
            )

        def fake_cleanup(task_id):
            cleaned_tasks.append(task_id)
            return {"checked": True, "removed_containers": [], "remaining_containers": []}

        with tempfile.TemporaryDirectory() as tmp:
            work_dir = Path(tmp) / "real-approved"
            report = m12c_acceptance.run_real(
                work_dir,
                base_url="http://127.0.0.1:1236",
                approval_callback=lambda job: True,
                server_factory=fake_server_factory,
                container_cleanup=fake_cleanup,
                poll_interval=0.05,
                execution_timeout=30.0,
            )
            # Simulated backend cannot earn a trusted Docker receipt, so real
            # mode must fail closed on verification even after completing the
            # repair loop and collecting all evidence and diffs.
            self.assertEqual(report["mode"], "real")
            self.assertEqual(report["result"], "FAIL")
            self.assertTrue(report["owner_approved"])
            evidence = json.loads((work_dir / "evidence.json").read_text(encoding="utf-8"))
            self.assertEqual(report["job_state"], "completed", msg=json.dumps(evidence.get("events"), indent=2))
            self.assertEqual(report["cleanup_state"], "clean")
            self.assertFalse(report["execution_evidence_complete"])
            self.assertEqual(report["command_exit_codes"], [1, 0])
            self.assertGreater(report["peak_container_memory_bytes"], 0)
            self.assertEqual(report["diff_files"], ["examples/m12c_live_acceptance/src/discounts.py"])
            self.assertEqual(lifecycle.unload_calls, 1)
            self.assertEqual(len(cleaned_tasks), 1)
            evidence = json.loads((work_dir / "evidence.json").read_text(encoding="utf-8"))
            self.assertIn("synthetic-offline-marker", evidence["final_diffs"][0]["unified_diff"])
            self.assertEqual(evidence["resource_measurements"]["command_exit_codes"], [1, 0])
            self.assertEqual(evidence["owned_container_cleanup"]["remaining_containers"], [])

    def test_real_mode_planning_validation_failure_preserves_specific_code_in_job_http_and_evidence(self):
        lifecycle = _FakeModelLifecycle()

        class _InvalidPlanProvider:
            timeout = 2.0

            def __init__(self) -> None:
                self.calls = 0
                self.response_formats: list[object] = []

            def generate(self, prompt, model, **kwargs):
                self.calls += 1
                self.response_formats.append(kwargs.get("response_format"))
                # Return a JSON object with a non-string step item to trigger plan_item_invalid.
                return GenerationResult(model, json.dumps({
                    "summary": "Plan summary",
                    "steps": [{"step": "structured object not allowed"}],
                    "risks": [],
                    "test_targets": ["verification/m12c_live_acceptance/test_discounts.py"],
                }), True)

        provider = _InvalidPlanProvider()

        def fake_server_factory(*, db, scope, base_url, pairing_code):
            return make_server(
                0,
                generator=provider,
                provider="llamacpp",
                model=m12c_acceptance.MODEL,
                actor_id=m12c_acceptance.PRINCIPAL,
                database=db,
                pairing_code=pairing_code,
                engineering_execution_enabled=True,
                engineering_execution_scope=scope,
                engineering_backend_factory=lambda: _FakeIsolatedBackend(),
                model_lifecycle=lifecycle,
            )

        with tempfile.TemporaryDirectory() as tmp:
            work_dir = Path(tmp) / "real-plan-invalid"
            with self.assertRaises(RuntimeError) as ctx:
                m12c_acceptance.run_real(
                    work_dir,
                    base_url="http://127.0.0.1:1236",
                    approval_callback=lambda job: False,
                    server_factory=fake_server_factory,
                    container_cleanup=lambda task_id: {
                        "checked": True, "removed_containers": [], "remaining_containers": [],
                    },
                    poll_interval=0.05,
                    execution_timeout=30.0,
                )
            # 1 initial + 2 bounded format-correction attempts = 3 total.
            self.assertEqual(provider.calls, 3)
            self.assertTrue(all(
                isinstance(rf, dict) and rf.get("type") == "json_schema"
                for rf in provider.response_formats
            ))
            # HTTP diagnostic preserves the specific allowlisted validation code.
            self.assertEqual(
                str(ctx.exception),
                "authenticated_plan_failed_http_503_engineering_plan_failed:plan_item_invalid",
            )
            # Owned model is still cleanly unloaded on failure.
            self.assertEqual(lifecycle.unload_calls, 1)
            # Acceptance evidence preserves the specific failure code and event.
            evidence = json.loads((work_dir / "evidence.json").read_text(encoding="utf-8"))
            self.assertEqual(evidence["result"], "FAIL")
            self.assertEqual(evidence["job_state"], "failed")
            self.assertEqual(evidence["planning_failure_reason"], "plan_item_invalid")
            self.assertEqual(
                evidence["diagnostic"],
                "authenticated_plan_failed_http_503_engineering_plan_failed:plan_item_invalid",
            )
            planning_failed_events = [
                ev for ev in evidence["events"] if ev.get("event") == "planning_failed"
            ]
            self.assertEqual(len(planning_failed_events), 1)
            self.assertEqual(planning_failed_events[0]["metadata"]["reason"], "plan_item_invalid")

    def test_real_mode_planning_recovers_within_two_bounded_format_retries(self):
        lifecycle = _FakeModelLifecycle()

        class _FlakyPlanProvider:
            timeout = 2.0

            def __init__(self) -> None:
                self.prompts: list[dict[str, object]] = []

            def generate(self, prompt, model, **kwargs):
                parsed = json.loads(prompt)
                self.prompts.append(parsed)
                if len(self.prompts) == 1:
                    return GenerationResult(model, '{"summary":"Missing keys"}', True)
                if len(self.prompts) == 2:
                    return GenerationResult(model, json.dumps({
                        "summary": "Still bad",
                        "steps": [{"bad": "item"}],
                        "risks": [],
                        "test_targets": [],
                    }), True)
                return GenerationResult(model, json.dumps({
                    "summary": "Fix percentage discount calculation.",
                    "steps": ["Inspect discounts.py", "Run protected suite"],
                    "risks": [],
                    "test_targets": ["verification/m12c_live_acceptance/test_discounts.py"],
                }), True)

        provider = _FlakyPlanProvider()

        def fake_server_factory(*, db, scope, base_url, pairing_code):
            return make_server(
                0,
                generator=provider,
                provider="llamacpp",
                model=m12c_acceptance.MODEL,
                actor_id=m12c_acceptance.PRINCIPAL,
                database=db,
                pairing_code=pairing_code,
                engineering_execution_enabled=True,
                engineering_execution_scope=scope,
                engineering_backend_factory=lambda: _FakeIsolatedBackend(),
                model_lifecycle=lifecycle,
            )

        with tempfile.TemporaryDirectory() as tmp:
            work_dir = Path(tmp) / "real-plan-retry"
            report = m12c_acceptance.run_real(
                work_dir,
                base_url="http://127.0.0.1:1236",
                approval_callback=lambda job: False,
                server_factory=fake_server_factory,
                container_cleanup=lambda task_id: {
                    "checked": True, "removed_containers": [], "remaining_containers": [],
                },
                poll_interval=0.05,
                execution_timeout=30.0,
            )
            self.assertEqual(report["result"], "DECLINED")
            self.assertEqual(report["job_state"], "plan_ready")
            self.assertEqual(len(provider.prompts), 3)
            self.assertNotIn("previous_validation_error", provider.prompts[0])
            self.assertIn("model_output_schema_invalid", str(provider.prompts[1]["previous_validation_error"]))
            self.assertIn("plan_item_invalid", str(provider.prompts[2]["previous_validation_error"]))
            self.assertNotIn("Still bad", str(provider.prompts[2]["previous_validation_error"]))
            self.assertEqual(lifecycle.unload_calls, 1)


if __name__ == "__main__":
    unittest.main()
