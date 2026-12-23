"""Offline unit and integration tests for M13-H unified lifecycle, packaging, and CLI."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import threading
import tomllib
import unittest
from unittest.mock import MagicMock
from uuid import uuid4

from jarvis_core.engineering_jobs import EngineeringJobService
from jarvis_core.external_delegation import ExternalDelegationService
from jarvis_core.lifecycle import (
    DEFAULT_SAFETY_GATES,
    RECOVERY_ORDER,
    ShutdownReport,
    StartupRecoveryReport,
    UnifiedLifecycleCoordinator,
)
from jarvis_core.missions import MissionService
from jarvis_core.model_lifecycle import (
    InstalledModelInfo,
    ModelLifecycleCoordinator,
    ResourceSnapshot,
)
from jarvis_core.orchestration import TaskOrchestrationService
from jarvis_core.personal_assistant import PersonalAssistantService
from jarvis_core.storage import Database, SCHEMA_VERSION, WorkspaceKind
from jarvis_core.workflow_supervisor import ExecutorRegistry, WorkflowSupervisor
from scripts import jarvis_launcher


REPO_ROOT = Path(__file__).resolve().parent.parent


class _StubTelemetry:
    def __init__(self, snapshot: ResourceSnapshot) -> None:
        self._snapshot = snapshot

    def sample(self) -> ResourceSnapshot:
        return self._snapshot


class _StubLifecycleBackend:
    def __init__(self, models: tuple[InstalledModelInfo, ...] = ()) -> None:
        self._models = models
        self.unloaded: list[str] = []

    def list_models(self, *, timeout: float = 10.0) -> tuple[InstalledModelInfo, ...]:
        return self._models

    def load_model(self, model_id: str, *, timeout: float = 120.0) -> str | None:
        return "inst-1"

    def unload_model(self, instance_id: str, *, timeout: float = 60.0) -> None:
        self.unloaded.append(instance_id)
        self._models = tuple(
            InstalledModelInfo(
                model_id=m.model_id,
                display_name=m.display_name,
                model_type=m.model_type,
                state="not_loaded",
                loaded_instances=(),
            )
            for m in self._models
        )


def _now_iso(offset_seconds: float = 0.0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)).isoformat(
        timespec="microseconds"
    )


class TestM13HLifecycleAndRecovery(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory(prefix="jarvis-m13h-test-")
        self.tmp_path = Path(self._tmpdir.name)
        self.db_path = self.tmp_path / "jarvis.sqlite3"
        self.db = Database(self.db_path)
        self.db.initialize()
        self.actor_id = "owner-1"
        self.ws = self.db.create_workspace("Main", WorkspaceKind.PERSONAL, self.actor_id)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_startup_recovery_report_enforces_never_resumed_invariant(self) -> None:
        with self.assertRaises(ValueError):
            StartupRecoveryReport(recovered_at=_now_iso(), never_resumed=False)

        report = StartupRecoveryReport(
            recovered_at=_now_iso(),
            engineering_jobs_count=1,
            engineering_job_ids=("a" * 32,),
            workflow_runs_count=1,
            workflow_interrupted_uncertain=1,
            quarantine_summary=(("total_quarantined", 2),),
            subsystem_order=RECOVERY_ORDER,
        )
        self.assertTrue(report.never_resumed)
        payload = report.to_dict()
        self.assertTrue(payload["never_resumed"])
        self.assertEqual(payload["total_recovered"], 2)
        self.assertEqual(payload["quarantine_summary"], {"total_quarantined": 2})

    def test_unified_startup_recovery_across_all_subsystems_deterministic_order(self) -> None:
        call_order: list[str] = []

        eng_stub = MagicMock()
        eng_stub.recover_after_restart.side_effect = lambda: (call_order.append("engineering_jobs") or ["e" * 32])

        ext_stub = MagicMock()
        ext_stub.recover_after_restart.side_effect = lambda: (call_order.append("external_delegation") or ["x" * 32])

        wf_stub = MagicMock()
        wf_stub.recover_after_restart.side_effect = lambda: (
            call_order.append("workflow_supervisor")
            or {"recovered_runs": 2, "interrupted_idempotent": 1, "interrupted_uncertain": 1}
        )

        missions_stub = MagicMock()
        missions_stub.recover_after_restart.side_effect = lambda actor, ws_id: (
            call_order.append(f"missions:{actor}:{ws_id}") or ("m" * 32,)
        )

        pa_stub = MagicMock()
        pa_stub.recover_after_restart.side_effect = lambda: (call_order.append("personal_assistant") or 3)

        # Insert one expired conversation turn to verify purge runs safely.
        settings = self.db.set_conversation_memory_settings(
            self.actor_id, self.ws.id, enabled=True, retention_days=1
        )
        conv_id = self.db.save_persistent_conversation_turn(
            self.actor_id,
            self.ws.id,
            conversation_id=None,
            expected_revision=int(settings["revision"]),
            user_text="old question",
            assistant_text="old answer",
        )
        past = _now_iso(-86400 * 5)
        with self.db._connection() as conn:
            conn.execute("UPDATE persistent_conversations SET expires_at=? WHERE id=?", (past, conv_id))
            conn.execute(
                "UPDATE persistent_conversation_turns SET expires_at=? WHERE conversation_id=?",
                (past, conv_id),
            )
            conn.commit()

        coordinator = UnifiedLifecycleCoordinator(
            database=self.db,
            actor_id=self.actor_id,
            engineering_jobs=eng_stub,
            external_delegation=ext_stub,
            workflow_supervisor=wf_stub,
            missions=missions_stub,
            personal_assistant=pa_stub,
        )
        report = coordinator.run_startup_recovery()

        self.assertTrue(report.never_resumed)
        self.assertEqual(report.subsystem_order, RECOVERY_ORDER)
        self.assertEqual(
            call_order,
            [
                "engineering_jobs",
                "external_delegation",
                "workflow_supervisor",
                f"missions:{self.actor_id}:{self.ws.id}",
                "personal_assistant",
            ],
        )
        self.assertEqual(report.engineering_jobs_count, 1)
        self.assertEqual(report.external_delegation_count, 1)
        self.assertEqual(report.workflow_runs_count, 2)
        self.assertEqual(report.workflow_interrupted_idempotent, 1)
        self.assertEqual(report.workflow_interrupted_uncertain, 1)
        self.assertEqual(report.missions_count, 1)
        self.assertEqual(report.personal_actions_count, 3)
        self.assertGreaterEqual(report.expired_conversation_turns_purged, 1)
        self.assertEqual(report.subsystem_errors, ())
        self.assertIs(coordinator.last_recovery_report, report)

    def test_unified_startup_recovery_with_real_services_quarantines_without_resuming(self) -> None:
        eng_service = EngineeringJobService(self.db)
        ext_service = ExternalDelegationService(self.db)
        wf_supervisor = WorkflowSupervisor(
            database=self.db,
            registry=ExecutorRegistry(),
            intent_dispatcher=None,
        )
        orch_service = TaskOrchestrationService(self.db)
        mission_service = MissionService(self.db, orch_service)
        pa_service = PersonalAssistantService(self.db)

        now = _now_iso()
        # Create a real mission + linked orchestration task, then simulate prior in-flight state.
        mission = mission_service.create(
            self.actor_id,
            self.ws.id,
            "mission goal",
            idempotency_key="m13h-mission-recovery-0001",
        )
        # Seed running workflow run & non-idempotent running step.
        run_id = uuid4().hex
        step_id = uuid4().hex
        # Seed applying personal assistant action.
        action_id = uuid4().hex
        with self.db._connection() as conn:
            conn.execute(
                "INSERT INTO workflow_runs (id,workspace_id,principal_id,idempotency_key,"
                "request_sha256,goal,state,generation,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,'running',1,?,?)",
                (run_id, self.ws.id, self.actor_id, "k1", "a" * 64, "goal", now, now),
            )
            conn.execute(
                "INSERT INTO workflow_steps (id,run_id,step_key,step_kind,arguments_json,"
                "depends_on_json,idempotent,requires_approval,state,updated_at) "
                "VALUES (?,?,?,?,?,?,0,1,'running',?)",
                (step_id, run_id, "step_1", "folder.create", "{}", "[]", now),
            )
            conn.execute(
                "INSERT INTO personal_assistant_actions "
                "(id,workspace_id,principal_id,action_kind,state,request_json,request_sha256,"
                "created_at,updated_at,expires_at,ephemeral_payload) "
                "VALUES (?,?,?,'file','applying','{}',?,?,?,?,0)",
                (action_id, self.ws.id, self.actor_id, "b" * 64, now, now, _now_iso(300)),
            )
            conn.execute(
                "UPDATE orchestration_tasks SET state='simulating' WHERE id=?",
                (mission.task_id,),
            )
            conn.execute(
                "UPDATE missions SET state='running' WHERE id=?",
                (mission.id,),
            )
            conn.commit()

        coordinator = UnifiedLifecycleCoordinator(
            database=self.db,
            actor_id=self.actor_id,
            engineering_jobs=eng_service,
            external_delegation=ext_service,
            workflow_supervisor=wf_supervisor,
            missions=mission_service,
            personal_assistant=pa_service,
        )
        report = coordinator.run_startup_recovery()

        self.assertTrue(report.never_resumed)
        self.assertEqual(report.subsystem_errors, ())
        self.assertEqual(report.workflow_runs_count, 1)
        self.assertEqual(report.workflow_interrupted_uncertain, 1)
        self.assertEqual(report.missions_count, 1)
        self.assertEqual(report.mission_ids, (mission.id,))
        self.assertEqual(report.personal_actions_count, 1)

        with self.db._connection() as conn:
            wf_run_state = conn.execute(
                "SELECT state FROM workflow_runs WHERE id=?", (run_id,)
            ).fetchone()["state"]
            wf_step_state = conn.execute(
                "SELECT state FROM workflow_steps WHERE id=?", (step_id,)
            ).fetchone()["state"]
            pa_state = conn.execute(
                "SELECT state FROM personal_assistant_actions WHERE id=?", (action_id,)
            ).fetchone()["state"]
            orch_state = conn.execute(
                "SELECT state FROM orchestration_tasks WHERE id=?", (mission.task_id,)
            ).fetchone()["state"]
            mission_state = conn.execute(
                "SELECT state FROM missions WHERE id=?", (mission.id,)
            ).fetchone()["state"]

        self.assertEqual(wf_run_state, "interrupted")
        self.assertEqual(wf_step_state, "interrupted_uncertain")
        self.assertEqual(pa_state, "interrupted")
        self.assertEqual(orch_state, "interrupted")
        self.assertEqual(mission_state, "interrupted")

        qsum = dict(report.quarantine_summary)
        self.assertEqual(qsum["workflow_interrupted_uncertain"], 1)
        self.assertEqual(qsum["missions_interrupted"], 1)
        self.assertEqual(qsum["personal_actions_interrupted"], 1)

    def test_startup_recovery_captures_subsystem_errors_without_crashing(self) -> None:
        broken = MagicMock()
        broken.recover_after_restart.side_effect = RuntimeError("sensitive internal detail")
        ok_pa = MagicMock()
        ok_pa.recover_after_restart.return_value = 0

        coordinator = UnifiedLifecycleCoordinator(
            database=self.db,
            actor_id=self.actor_id,
            engineering_jobs=broken,
            personal_assistant=ok_pa,
        )
        report = coordinator.run_startup_recovery()
        self.assertTrue(report.never_resumed)
        self.assertEqual(report.subsystem_errors, (("engineering_jobs", "RuntimeError"),))
        health = coordinator.health_summary()
        self.assertEqual(health["status"], "degraded")

    def test_graceful_shutdown_stops_threads_workers_and_unloads_model(self) -> None:
        stop_event = threading.Event()
        worker_thread = threading.Thread(target=stop_event.wait, name="bg-loop", daemon=True)
        worker_thread.start()

        workers_stub = MagicMock()
        model_stub = MagicMock()
        model_stub.unload_active_model.return_value = 0.25
        ext_stub = MagicMock()

        coordinator = UnifiedLifecycleCoordinator(
            database=self.db,
            actor_id=self.actor_id,
            engineering_workers=workers_stub,
            external_delegation=ext_stub,
            model_lifecycle=model_stub,
        )
        report = coordinator.graceful_shutdown(
            stop_events=(("bg-stop", stop_event),),
            threads=(("bg-loop", worker_thread),),
            thread_join_timeout=2.0,
            worker_shutdown_timeout=3.0,
            unload_model=True,
            cancel_external_sessions=True,
            external_session_targets=((self.actor_id, "s" * 32, self.ws.id),),
        )

        self.assertIsInstance(report, ShutdownReport)
        self.assertTrue(report.clean)
        self.assertTrue(stop_event.is_set())
        self.assertEqual(report.threads_stopped, ("bg-loop",))
        self.assertEqual(report.threads_timed_out, ())
        self.assertTrue(report.engineering_workers_stopped)
        workers_stub.shutdown.assert_called_once_with(timeout=3.0)
        self.assertTrue(report.model_unload_attempted)
        self.assertTrue(report.model_unloaded)
        self.assertEqual(report.model_unload_duration_seconds, 0.25)
        model_stub.unload_active_model.assert_called_once()
        ext_stub.cancel_session.assert_called_once_with(
            self.actor_id, "s" * 32, reason="graceful_shutdown", workspace_id=self.ws.id
        )
        self.assertEqual(report.external_sessions_cancelled, ("s" * 32,))

    def test_graceful_shutdown_catches_model_unload_errors_and_timeouts(self) -> None:
        release = threading.Event()
        slow_thread = threading.Thread(target=release.wait, args=(5.0,), daemon=True)
        slow_thread.start()
        try:
            model_stub = MagicMock()
            model_stub.unload_active_model.side_effect = RuntimeError("unload failed")

            coordinator = UnifiedLifecycleCoordinator(model_lifecycle=model_stub)
            report = coordinator.graceful_shutdown(
                threads=(("slow-thread", slow_thread),),
                thread_join_timeout=0.05,
                unload_model=True,
            )
            self.assertFalse(report.clean)
            self.assertEqual(report.threads_timed_out, ("slow-thread",))
            self.assertTrue(report.model_unload_attempted)
            self.assertFalse(report.model_unloaded)
            self.assertEqual(report.model_unload_error, "RuntimeError")
        finally:
            release.set()
            slow_thread.join(timeout=1.0)

    def test_health_summary_reports_gates_resources_schema_and_rejects_non_loopback(self) -> None:
        snap = ResourceSnapshot(
            measured_at=_now_iso(),
            ram_total_bytes=32 * 1024**3,
            ram_used_bytes=12 * 1024**3,
            ram_free_bytes=20 * 1024**3,
            vram_total_bytes=16 * 1024**3,
            vram_used_bytes=4 * 1024**3,
            vram_free_bytes=12 * 1024**3,
            gpu_name="Test GPU",
            gpu_utilization_pct=5.0,
            ram_telemetry_available=True,
            vram_telemetry_available=True,
        )
        model_info = InstalledModelInfo(
            model_id="qwen3.5-4b",
            display_name="Qwen 3.5 4B",
            model_type="llm",
            state="loaded",
            loaded_instances=("inst-1",),
        )
        ml_coordinator = ModelLifecycleCoordinator(
            _StubLifecycleBackend((model_info,)),
            telemetry=_StubTelemetry(snap),
        )
        ml_coordinator.refresh_status()

        coordinator = UnifiedLifecycleCoordinator(
            database=self.db,
            actor_id=self.actor_id,
            model_lifecycle=ml_coordinator,
        )
        coordinator.run_startup_recovery()
        summary = coordinator.health_summary(host="127.0.0.1", port=8765, uptime_seconds=12.3456)

        self.assertEqual(summary["status"], "ok")
        self.assertTrue(summary["loopback_only"])
        self.assertEqual(summary["host"], "127.0.0.1")
        self.assertEqual(summary["port"], 8765)
        self.assertEqual(summary["schema_version"], SCHEMA_VERSION)
        self.assertEqual(summary["gates"], DEFAULT_SAFETY_GATES)
        self.assertFalse(summary["gates"]["production_execution_enabled"])
        self.assertFalse(summary["gates"]["external_delegation_enabled"])
        self.assertFalse(summary["gates"]["github_write_enabled"])
        self.assertFalse(summary["gates"]["voice_action_authorization_enabled"])
        self.assertEqual(summary["resources"]["gpu_name"], "Test GPU")
        self.assertEqual(summary["resources"]["ram_free_bytes"], 20 * 1024**3)
        self.assertEqual(summary["resources"]["vram_free_bytes"], 12 * 1024**3)
        self.assertEqual(summary["model_lifecycle"]["active_model"], "qwen3.5-4b")
        self.assertTrue(summary["recovery_report"]["never_resumed"])
        self.assertEqual(summary["uptime_seconds"], 12.346)

        bad_host = coordinator.health_summary(host="0.0.0.0", port=8765)
        self.assertFalse(bad_host["loopback_only"])
        self.assertEqual(bad_host["host"], "non_loopback_rejected")
        self.assertEqual(bad_host["status"], "degraded")

    def test_verify_memory_revocation_and_backup_round_trip(self) -> None:
        settings = self.db.set_conversation_memory_settings(
            self.actor_id, self.ws.id, enabled=True, retention_days=30
        )
        self.db.save_persistent_conversation_turn(
            self.actor_id,
            self.ws.id,
            conversation_id=None,
            expected_revision=int(settings["revision"]),
            user_text="keep this on live db",
            assistant_text="live reply",
        )

        coordinator = UnifiedLifecycleCoordinator(database=self.db, actor_id=self.actor_id)
        backup_dir = self.tmp_path / "backups"
        result = coordinator.verify_memory_revocation_and_backup(
            self.actor_id, self.ws.id, backup_dir
        )

        self.assertTrue(result["ok"])
        self.assertTrue(result["backup_verified"])
        self.assertTrue(result["restore_verified"])
        self.assertTrue(result["revocation_verified"])
        self.assertEqual(result["integrity_check"], "ok")
        self.assertEqual(result["foreign_key_violations"], 0)
        self.assertEqual(result["schema_version"], SCHEMA_VERSION)
        self.assertGreaterEqual(result["turns_before_revocation"], 2)
        self.assertEqual(result["turns_after_revocation"], 0)
        self.assertEqual(result["conversations_after_revocation"], 0)
        self.assertFalse(result["live_revocation_applied"])
        # Live DB remains untouched when revoke_live=False.
        self.assertEqual(len(self.db.list_persistent_conversations(self.actor_id, self.ws.id)), 1)

        # Explicitly revoking live DB clears turns there too.
        live_backup_file = self.tmp_path / "live-backup.sqlite3"
        result_live = coordinator.verify_memory_revocation_and_backup(
            self.actor_id, self.ws.id, live_backup_file, revoke_live=True
        )
        self.assertTrue(result_live["ok"])
        self.assertTrue(result_live["live_revocation_applied"])
        self.assertEqual(result_live["live_turns_after_revocation"], 0)
        self.assertEqual(self.db.list_persistent_conversations(self.actor_id, self.ws.id), [])

    def test_pyproject_toml_metadata_and_entry_point(self) -> None:
        pyproject_path = REPO_ROOT / "pyproject.toml"
        self.assertTrue(pyproject_path.is_file())
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        project = data["project"]
        self.assertEqual(project["name"], "jarvis-local")
        self.assertEqual(project["requires-python"], ">=3.11")
        self.assertEqual(project["dependencies"], [])
        optional = project["optional-dependencies"]
        self.assertIn("voice", optional)
        self.assertIn("browser", optional)
        self.assertTrue(any("faster-whisper==" in dep for dep in optional["voice"]))
        self.assertTrue(any("playwright==" in dep for dep in optional["browser"]))
        self.assertEqual(project["scripts"]["jarvis"], "scripts.jarvis_launcher:main")

    def test_launcher_loopback_validation_and_provider_probe(self) -> None:
        self.assertEqual(jarvis_launcher.validate_loopback_host("127.0.0.1"), "127.0.0.1")
        self.assertEqual(jarvis_launcher.validate_loopback_host("::1"), "::1")
        for bad in ("0.0.0.0", "192.168.1.5", "localhost", "::", ""):
            with self.assertRaises(ValueError):
                jarvis_launcher.validate_loopback_host(bad)

        def fake_get(url: str, timeout: float) -> tuple[int, bytes]:
            if url.endswith("/api/v1/models"):
                body = json.dumps(
                    {"models": [{"key": "qwen3.5-4b", "loaded_instances": [{"id": "i1"}]}]}
                ).encode("utf-8")
                return 200, body
            return 404, b""

        probe = jarvis_launcher.probe_local_provider("http://127.0.0.1:1234", http_get=fake_get)
        self.assertTrue(probe["reachable"])
        self.assertEqual(probe["probe_kind"], "bionic_rest_v1")
        self.assertEqual(probe["loaded_models"], ["qwen3.5-4b"])

        with self.assertRaises(ValueError):
            jarvis_launcher.probe_local_provider("http://example.com:1234", http_get=fake_get)

    def test_launcher_doctor_and_onboarding_check_cli_output(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            code = jarvis_launcher.main(["doctor", "--database", str(self.db_path), "--json"])
        self.assertEqual(code, 0)
        doctor_data = json.loads(out.getvalue())
        self.assertTrue(doctor_data["ok"])
        self.assertTrue(doctor_data["python"]["ok"])
        self.assertTrue(doctor_data["sqlite_fts5"]["fts5_available"])
        self.assertTrue(doctor_data["loopback"]["ok"])
        self.assertEqual(doctor_data["database"]["schema_version"], SCHEMA_VERSION)
        self.assertFalse(doctor_data["modifications_made"])

        out_text = io.StringIO()
        with redirect_stdout(out_text):
            code_text = jarvis_launcher.main(["onboarding-check", "--database", str(self.db_path)])
        self.assertEqual(code_text, 0)
        rendered = out_text.getvalue()
        self.assertIn("Jarvis Windows Onboarding Check", rendered)
        self.assertIn("SQLite FTS5", rendered)
        self.assertIn("No system settings were modified and no packages were installed.", rendered)

        err = io.StringIO()
        with redirect_stderr(err):
            bad_code = jarvis_launcher.main(
                [
                    "start",
                    "--host",
                    "0.0.0.0",
                    "--provider",
                    "llamacpp",
                    "--model",
                    "qwen3.5-4b",
                    "--base-url",
                    "http://127.0.0.1:8080",
                    "--check-only",
                ]
            )
        self.assertEqual(bad_code, 2)
        self.assertIn("Non-loopback host rejected", err.getvalue())

        ok_start = io.StringIO()
        with redirect_stdout(ok_start):
            ok_code = jarvis_launcher.main(
                [
                    "start",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "8765",
                    "--provider",
                    "llamacpp",
                    "--model",
                    "qwen3.5-4b",
                    "--base-url",
                    "http://127.0.0.1:8080",
                    "--check-only",
                ]
            )
        self.assertEqual(ok_code, 0)
        parsed = json.loads(ok_start.getvalue())
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["gates"], DEFAULT_SAFETY_GATES)

        status_out = io.StringIO()
        with redirect_stdout(status_out):
            status_code = jarvis_launcher.main(["status", "--database", str(self.db_path), "--json"])
        self.assertEqual(status_code, 0)
        status_data = json.loads(status_out.getvalue())
        self.assertEqual(status_data["status"], "ok")
        self.assertTrue(status_data["loopback_only"])
        self.assertEqual(status_data["gates"], DEFAULT_SAFETY_GATES)

    def test_launcher_start_shuts_down_once_via_server_close(self) -> None:
        from unittest.mock import patch

        fake_server = MagicMock()
        fake_server.server_port = 8765
        fake_server.pairing.terminal_code = "synthetic-code"
        fake_server.serve_forever.side_effect = KeyboardInterrupt()

        with (
            patch("prototypes.m03_b1.service.make_server", return_value=fake_server),
            patch("scripts.jarvis_launcher.UnifiedLifecycleCoordinator") as coord_cls,
            redirect_stdout(io.StringIO()),
        ):
            code = jarvis_launcher.main(
                [
                    "start",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "8765",
                    "--provider",
                    "llamacpp",
                    "--model",
                    "qwen3.5-4b",
                    "--base-url",
                    "http://127.0.0.1:8080",
                    "--database",
                    str(self.db_path),
                ]
            )
        self.assertEqual(code, 0)
        coord_cls.assert_not_called()
        fake_server.server_close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
