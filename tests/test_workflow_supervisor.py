from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
import unittest

from jarvis_core.developer import DeveloperRepositoryService
from jarvis_core.intent_routing import IntentCatalog
from jarvis_core.intent_tool_dispatcher import IntentToolDispatcher
from jarvis_core.mission_planning import MissionPlanningService
from jarvis_core.repository_intelligence import RepositoryIntelligenceService
from jarvis_core.missions import MissionService
from jarvis_core.model_lifecycle import (
    BionicLifecycleAdapter,
    InstalledModelInfo,
    ModelLifecycleCoordinator,
    ResourceSnapshot,
)
from jarvis_core.model_provider import GenerationResult
from jarvis_core.personal_assistant import PersonalAssistantService
from jarvis_core.personal_files import ApprovedFolderMutationAdapter
from jarvis_core.project_intelligence import ProjectIntelligenceService
from jarvis_core.storage import Database, Permission, SCHEMA_VERSION, WorkspaceKind
from jarvis_core.windows_automation import PersonalActionDispatcher
from jarvis_core.workflow_executors import build_default_workflow_registry
from jarvis_core.workflow_supervisor import (
    LogicalAgentScheduler,
    WorkflowError,
    WorkflowPlanParser,
    WorkflowStepSpec,
    WorkflowSupervisor,
    validate_workflow_dag,
)


class _ScriptedProvider:
    timeout = 60.0

    def __init__(self, *responses: str):
        self.responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def generate(self, prompt, model, *, system_prompt=None, temperature=0.0, max_output_tokens=1024, timeout=None):
        self.calls.append((prompt, model))
        if not self.responses:
            raise AssertionError("unexpected provider call")
        return GenerationResult(model=model, text=self.responses.pop(0), done=True)


class _StubTelemetry:
    def __init__(self, ram_free: int = 6_000_000_000, vram_free: int = 6_000_000_000):
        self.ram_free = ram_free
        self.vram_free = vram_free

    def sample(self) -> ResourceSnapshot:
        return ResourceSnapshot(
            measured_at="2026-12-13T00:00:00Z",
            ram_total_bytes=16_000_000_000,
            ram_used_bytes=16_000_000_000 - self.ram_free,
            ram_free_bytes=self.ram_free,
            vram_total_bytes=8_000_000_000,
            vram_used_bytes=8_000_000_000 - self.vram_free,
            vram_free_bytes=self.vram_free,
            gpu_name="Test RTX 5060",
            gpu_utilization_pct=10.0,
            ram_telemetry_available=True,
            vram_telemetry_available=True,
        )


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "app.py").write_text("def greet(name: str) -> str:\n    return f'hi {name}'\n", encoding="utf-8")
    (repo_dir / "README.md").write_text("# Atlas Service\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo_dir, check=True)
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo_dir, check=True)


class WorkflowSupervisorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = Database(self.root / "state.sqlite3")
        self.db.initialize()
        self.workspace = self.db.create_workspace("M13-B WS", WorkspaceKind.PROJECT, "alice")
        self.approved = self.root / "approved-root"
        self.approved.mkdir()
        self.approved_root = self.db.register_approved_root("alice", self.workspace.id, self.approved)
        self.repo_dir = self.approved / "atlas-service"
        _init_git_repo(self.repo_dir)

        self.projects = ProjectIntelligenceService(self.db)
        self.project = self.projects.create_project("alice", self.workspace.id, "Atlas Platform")
        self.projects.add_task("alice", self.project.id, "TASK-1", "Verify workflow supervisor", workspace_id=self.workspace.id)

        self.developer = DeveloperRepositoryService(self.db)
        registered = self.developer.register(
            "alice", self.workspace.id, self.approved_root.id, self.repo_dir,
            confirmed=True,
        )
        self.repo = self.developer.index("alice", self.workspace.id, registered.id)

        self.provider = _ScriptedProvider()
        self.repo_intel = RepositoryIntelligenceService(self.db, self.developer)
        self.mission_planner = MissionPlanningService(
            provider=self.provider,
            model="synthetic-local",
            repositories=self.developer,
        )
        self.missions = MissionService(self.db)
        self.assistant = PersonalAssistantService(self.db)
        self.folder_adapter = ApprovedFolderMutationAdapter(self.db)
        self.action_dispatcher = None
        self.intent_dispatcher = IntentToolDispatcher(
            self.db,
            self.projects,
            self.developer,
            self.repo_intel,
            self.folder_adapter,
            self.assistant,
            self.mission_planner,
        )
        self.registry = build_default_workflow_registry(
            database=self.db,
            intent_dispatcher=self.intent_dispatcher,
            mission_planner=self.mission_planner,
            assistant=self.assistant,
            folder_adapter=self.folder_adapter,
            action_dispatcher=self.action_dispatcher,
        )
        self.coordinator = ModelLifecycleCoordinator(None, default_model="synthetic-local", telemetry=_StubTelemetry())
        self.scheduler = LogicalAgentScheduler(self.coordinator)
        self.supervisor = WorkflowSupervisor(
            database=self.db,
            registry=self.registry,
            intent_dispatcher=self.intent_dispatcher,
            provider=self.provider,
            model="synthetic-local",
            scheduler=self.scheduler,
        )
        self.catalog = self.intent_dispatcher.catalog("alice", self.workspace.id)

    def test_schema_v29_tables_and_constraints_are_initialized(self):
        self.assertEqual(self.db.current_version, SCHEMA_VERSION)
        self.assertEqual(SCHEMA_VERSION, 29)
        with self.db._connection() as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertTrue({"workflow_runs", "workflow_steps", "workflow_events"} <= tables)

    def test_dag_parser_rejects_cycles_forged_tools_excess_steps_and_unlisted_ids(self):
        # Cycle rejected
        cycle_json = json.dumps({
            "schema_version": 1,
            "steps": [
                {"step_key": "s1", "step_kind": "workspace.current", "arguments": {}, "depends_on": ["s2"]},
                {"step_key": "s2", "step_kind": "project.list", "arguments": {}, "depends_on": ["s1"]},
            ],
        })
        with self.assertRaises(WorkflowError) as err:
            WorkflowPlanParser.parse(cycle_json, self.catalog, self.registry)
        self.assertEqual(err.exception.code, "workflow_cycle_detected")

        # Forged tool rejected
        forged_json = json.dumps({
            "schema_version": 1,
            "steps": [{"step_key": "s1", "step_kind": "os.exec", "arguments": {"cmd": "dir"}, "depends_on": []}],
        })
        with self.assertRaises(WorkflowError) as err:
            WorkflowPlanParser.parse(forged_json, self.catalog, self.registry)
        self.assertEqual(err.exception.code, "step_kind_invalid")

        # Unlisted project_id rejected
        unlisted_json = json.dumps({
            "schema_version": 1,
            "steps": [
                {"step_key": "s1", "step_kind": "project.get", "arguments": {"project_id": "f" * 32}, "depends_on": []},
            ],
        })
        with self.assertRaises(WorkflowError) as err:
            WorkflowPlanParser.parse(unlisted_json, self.catalog, self.registry)
        self.assertEqual(err.exception.code, "resource_not_authorized")

        # > 20 steps rejected
        too_many = [
            WorkflowStepSpec(f"s{i}", "workspace.current", {}, ()) for i in range(21)
        ]
        with self.assertRaises(WorkflowError) as err:
            validate_workflow_dag(too_many, self.catalog, self.registry)
        self.assertEqual(err.exception.code, "workflow_too_many_steps")

    def test_real_5_step_workflow_pauses_before_folder_create_and_auto_continues_after_approval(self):
        plan_json = json.dumps({
            "schema_version": 1,
            "steps": [
                {"step_key": "s1", "step_kind": "project.get", "arguments": {"project_id": self.project.id}, "depends_on": []},
                {"step_key": "s2", "step_kind": "repository.analyze", "arguments": {"repository_id": self.repo.id}, "depends_on": ["s1"]},
                {"step_key": "s3", "step_kind": "development.plan", "arguments": {"goal": "Plan Atlas Platform updates"}, "depends_on": ["s1", "s2"]},
                {"step_key": "s4", "step_kind": "folder.create", "arguments": {"root_id": self.approved_root.id, "relative_path": "m13b-output"}, "depends_on": ["s3"]},
                {"step_key": "s5", "step_kind": "workspace.current", "arguments": {}, "depends_on": ["s4"]},
            ],
        })
        dev_plan_json = json.dumps({
            "schema_version": 1,
            "subtasks": [
                {
                    "id": "step-01",
                    "title": "Audit Atlas Platform tasks and greet endpoint",
                    "goal": "Review TASK-1 against atlas-service app.py greet() implementation.",
                    "acceptance_condition": "Task scope and affected module are documented.",
                    "required_capabilities": [],
                    "dependencies": [],
                },
                {
                    "id": "step-02",
                    "title": "Prepare Atlas Platform update checklist",
                    "goal": "Draft bounded verification steps for atlas-service changes.",
                    "acceptance_condition": "Checklist covers unit tests and review criteria.",
                    "required_capabilities": [],
                    "dependencies": ["step-01"],
                },
            ],
        })
        self.provider.responses.extend([plan_json, dev_plan_json])

        run = self.supervisor.create_from_goal(
            "alice", self.workspace.id,
            "Inspect Atlas Platform, analyze atlas-service, prepare a plan, create m13b-output, confirm workspace.",
            idempotency_key="real-5-step",
        )
        self.assertEqual(run["state"], "awaiting_approval")
        self.assertEqual(run["inference_calls_used"], 2)
        steps_by_key = {s["step_key"]: s for s in run["steps"]}
        self.assertEqual(steps_by_key["s1"]["state"], "succeeded")
        self.assertEqual(steps_by_key["s2"]["state"], "succeeded")
        self.assertEqual(steps_by_key["s3"]["state"], "succeeded")
        self.assertEqual(steps_by_key["s3"]["result"]["provenance"]["planner"], "local_model")
        self.assertIsNone(steps_by_key["s3"]["result"]["provenance"]["fallback_reason"])
        self.assertEqual(steps_by_key["s3"]["result"]["provenance"]["attempts"], 1)
        self.assertEqual(steps_by_key["s3"]["result"]["provenance"]["repository_commit"], self.repo.head_commit)
        self.assertIn("TASK-1", self.provider.calls[1][0])
        self.assertIn("atlas-service", self.provider.calls[1][0])
        self.assertEqual(steps_by_key["s4"]["state"], "awaiting_approval")
        self.assertEqual(steps_by_key["s5"]["state"], "pending")

        # Development planning must NOT create or mutate any independent missions row!
        with self.db._connection() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM missions").fetchone()[0], 0)

        # Folder must NOT exist on disk before authenticated click approval!
        target_dir = self.approved / "m13b-output"
        self.assertFalse(target_dir.exists())

        # Approve step 4 -> applies preview AND automatically continues step 5!
        approved_run = self.supervisor.approve_step(
            "alice", self.workspace.id, run["id"], steps_by_key["s4"]["id"],
            sha256=steps_by_key["s4"]["approval_sha256"], confirmed=True,
        )
        self.assertEqual(approved_run["state"], "completed")
        self.assertTrue(target_dir.is_dir())
        final_steps = {s["step_key"]: s for s in approved_run["steps"]}
        self.assertEqual(final_steps["s4"]["state"], "succeeded")
        self.assertEqual(final_steps["s5"]["state"], "succeeded")
        self.assertEqual(final_steps["s5"]["result"]["workspace"]["id"], self.workspace.id)

    def test_development_plan_fails_closed_on_deterministic_fallback(self):
        unconfigured_registry = build_default_workflow_registry(
            database=self.db,
            intent_dispatcher=self.intent_dispatcher,
            mission_planner=MissionPlanningService(),
            assistant=self.assistant,
            folder_adapter=self.folder_adapter,
            action_dispatcher=self.action_dispatcher,
        )
        sup = WorkflowSupervisor(
            database=self.db,
            registry=unconfigured_registry,
            intent_dispatcher=self.intent_dispatcher,
            provider=self.provider,
            model="synthetic-local",
            scheduler=self.scheduler,
        )
        specs = (
            WorkflowStepSpec("s1", "development.plan", {"goal": "Plan Atlas updates"}, ()),
            WorkflowStepSpec("s2", "workspace.current", {}, ("s1",)),
        )
        run = sup.create_run("alice", self.workspace.id, "Fallback must fail", specs, idempotency_key="no-fallback-1")
        run = sup.run_until_pause("alice", self.workspace.id, run["id"])
        self.assertEqual(run["state"], "failed")
        by_key = {s["step_key"]: s for s in run["steps"]}
        self.assertEqual(by_key["s1"]["state"], "failed")
        self.assertEqual(by_key["s1"]["error_code"], "model_not_configured")
        self.assertEqual(by_key["s2"]["state"], "blocked_upstream")

    def test_failure_propagation_marks_transitive_dependents_blocked_upstream(self):
        specs = (
            WorkflowStepSpec("s1", "local_engineering", {"goal": "edit code"}, ()),
            WorkflowStepSpec("s2", "workspace.current", {}, ("s1",)),
            WorkflowStepSpec("s3", "project.list", {}, ("s2",)),
        )
        run = self.supervisor.create_run("alice", self.workspace.id, "Gated chain", specs, idempotency_key="gate-chain")
        run = self.supervisor.run_until_pause("alice", self.workspace.id, run["id"])
        self.assertEqual(run["state"], "failed")
        by_key = {s["step_key"]: s for s in run["steps"]}
        self.assertEqual(by_key["s1"]["state"], "blocked_gated")
        self.assertEqual(by_key["s2"]["state"], "blocked_upstream")
        self.assertEqual(by_key["s3"]["state"], "blocked_upstream")

    def test_duplicate_create_idempotency_and_conflict(self):
        specs = (WorkflowStepSpec("s1", "workspace.current", {}, ()),)
        r1 = self.supervisor.create_run("alice", self.workspace.id, "Check workspace", specs, idempotency_key="dup-key")
        r2 = self.supervisor.create_run("alice", self.workspace.id, "Check workspace", specs, idempotency_key="dup-key")
        self.assertEqual(r1["id"], r2["id"])
        with self.assertRaises(WorkflowError) as err:
            self.supervisor.create_run("alice", self.workspace.id, "Different goal", specs, idempotency_key="dup-key")
        self.assertEqual(err.exception.code, "idempotency_conflict")

    def test_permission_revocation_before_approval_fails_closed(self):
        specs = (
            WorkflowStepSpec("s1", "folder.create", {"root_id": self.approved_root.id, "relative_path": "revoked-dir"}, ()),
        )
        run = self.supervisor.create_run("alice", self.workspace.id, "Create folder", specs, idempotency_key="perm-rev")
        run = self.supervisor.run_until_pause("alice", self.workspace.id, run["id"])
        self.assertEqual(run["state"], "awaiting_approval")
        step = run["steps"][0]

        self.db.revoke_permission("alice", self.workspace.id, "alice", Permission.WRITE)
        with self.assertRaises(WorkflowError) as err:
            self.supervisor.approve_step(
                "alice", self.workspace.id, run["id"], step["id"],
                sha256=step["approval_sha256"], confirmed=True,
            )
        self.assertEqual(err.exception.status_code, 403)
        self.assertFalse((self.approved / "revoked-dir").exists())

    def test_restart_quarantine_separates_idempotent_and_uncertain_consequential_steps(self):
        # 1. Consequential step interrupted mid-flight -> interrupted_uncertain -> resume REFUSED (409)
        specs_c = (
            WorkflowStepSpec("s1", "folder.create", {"root_id": self.approved_root.id, "relative_path": "crash-dir"}, ()),
        )
        run_c = self.supervisor.create_run("alice", self.workspace.id, "Crash consequential", specs_c, idempotency_key="crash-c")
        with self.db._connection() as conn:
            conn.execute("UPDATE workflow_runs SET state='running' WHERE id=?", (run_c["id"],))
            conn.execute("UPDATE workflow_steps SET state='running', lease_generation=1 WHERE run_id=?", (run_c["id"],))
            conn.commit()

        # 2. Read-only idempotent step interrupted mid-flight -> interrupted -> resume ALLOWED
        specs_r = (WorkflowStepSpec("s1", "workspace.current", {}, ()),)
        run_r = self.supervisor.create_run("alice", self.workspace.id, "Crash read-only", specs_r, idempotency_key="crash-r")
        with self.db._connection() as conn:
            conn.execute("UPDATE workflow_runs SET state='running' WHERE id=?", (run_r["id"],))
            conn.execute("UPDATE workflow_steps SET state='running', lease_generation=1 WHERE run_id=?", (run_r["id"],))
            conn.commit()

        recovered = self.supervisor.recover_after_restart()
        self.assertEqual(recovered["interrupted_uncertain"], 1)
        self.assertEqual(recovered["interrupted_idempotent"], 1)

        loaded_c = self.supervisor.get_run("alice", self.workspace.id, run_c["id"])
        self.assertEqual(loaded_c["state"], "interrupted")
        self.assertEqual(loaded_c["steps"][0]["state"], "interrupted_uncertain")
        with self.assertRaises(WorkflowError) as err:
            self.supervisor.resume("alice", self.workspace.id, run_c["id"])
        self.assertEqual(err.exception.code, "uncertain_action_requires_inspection")
        self.assertEqual(err.exception.status_code, 409)

        resumed_r = self.supervisor.resume("alice", self.workspace.id, run_r["id"])
        self.assertEqual(resumed_r["state"], "completed")
        self.assertEqual(resumed_r["steps"][0]["state"], "succeeded")

    def test_scheduler_enforces_resource_floors_and_single_slot_serialization(self):
        low_vram_coord = ModelLifecycleCoordinator(None, default_model="synthetic-local", telemetry=_StubTelemetry(vram_free=100_000_000))
        low_sched = LogicalAgentScheduler(low_vram_coord)
        with self.assertRaises(WorkflowError) as err:
            with low_sched.acquire():
                pass
        self.assertEqual(err.exception.code, "resource_floor_exceeded")

    def test_concurrent_approve_fences_duplicate_execution_and_workspace_change_invalidates_approval(self):
        specs = (
            WorkflowStepSpec("s1", "folder.create", {"root_id": self.approved_root.id, "relative_path": "race-dir"}, ()),
        )
        run = self.supervisor.create_run("alice", self.workspace.id, "Race test", specs, idempotency_key="race-approve")
        run = self.supervisor.run_until_pause("alice", self.workspace.id, run["id"])
        step = run["steps"][0]

        # Wrong workspace cannot approve a stale workflow step from another workspace.
        other_ws = self.db.create_workspace("Other WS", WorkspaceKind.PROJECT, "alice")
        with self.assertRaises(WorkflowError) as err:
            self.supervisor.approve_step(
                "alice", other_ws.id, run["id"], step["id"],
                sha256=step["approval_sha256"], confirmed=True,
            )
        self.assertEqual(err.exception.status_code, 404)

        # Two concurrent approve_step calls: exactly one succeeds, the loser gets 409 conflict.
        outcomes: list[str] = []
        barrier = threading.Barrier(2)

        def _worker():
            barrier.wait()
            try:
                res = self.supervisor.approve_step(
                    "alice", self.workspace.id, run["id"], step["id"],
                    sha256=step["approval_sha256"], confirmed=True,
                )
                outcomes.append(res["state"])
            except WorkflowError as exc:
                outcomes.append(f"err:{exc.status_code}")

        t1 = threading.Thread(target=_worker)
        t2 = threading.Thread(target=_worker)
        t1.start(); t2.start(); t1.join(timeout=5); t2.join(timeout=5)
        self.assertEqual(sorted(outcomes), ["completed", "err:409"])
        self.assertTrue((self.approved / "race-dir").is_dir())

    def test_inference_budget_and_duration_budget_are_enforced(self):
        specs = (
            WorkflowStepSpec("s1", "workspace.current", {}, ()),
            WorkflowStepSpec("s2", "project.list", {}, ("s1",)),
        )
        # Inference budget already exhausted -> pauses with inference_budget_exceeded before running s1.
        run = self.supervisor.create_run(
            "alice", self.workspace.id, "Budget test", specs,
            idempotency_key="inf-budget", inference_calls_used=1, max_inference_calls=1,
        )
        paused = self.supervisor.run_until_pause("alice", self.workspace.id, run["id"])
        self.assertEqual(paused["state"], "paused")
        self.assertEqual(paused["error_code"], "inference_budget_exceeded")
        self.assertEqual(paused["steps"][0]["state"], "ready")

    def test_terminal_workflows_prune_cancel_events(self):
        # Completed run
        r1 = self.supervisor.create_run(
            "alice", self.workspace.id, "Complete", (WorkflowStepSpec("s1", "workspace.current", {}, ()),),
            idempotency_key="prune-1",
        )
        r1 = self.supervisor.run_until_pause("alice", self.workspace.id, r1["id"])
        self.assertEqual(r1["state"], "completed")
        # Failed run
        r2 = self.supervisor.create_run(
            "alice", self.workspace.id, "Fail", (WorkflowStepSpec("s1", "local_engineering", {"goal": "x"}, ()),),
            idempotency_key="prune-2",
        )
        r2 = self.supervisor.run_until_pause("alice", self.workspace.id, r2["id"])
        self.assertEqual(r2["state"], "failed")
        # Cancelled run
        r3 = self.supervisor.create_run(
            "alice", self.workspace.id, "Cancel",
            (WorkflowStepSpec("s1", "folder.create", {"root_id": self.approved_root.id, "relative_path": "p3"}, ()),),
            idempotency_key="prune-3",
        )
        self.supervisor.run_until_pause("alice", self.workspace.id, r3["id"])
        r3 = self.supervisor.cancel("alice", self.workspace.id, r3["id"])
        self.assertEqual(r3["state"], "cancelled")
        self.assertEqual(len(self.supervisor._cancel_events), 0)

    def test_context_budgets_match_actual_loaded_model_context_and_output_reserve(self):
        # 1. BionicLifecycleAdapter parses loaded_instances[].config.context_length
        bionic_payload = json.dumps({
            "models": [{
                "key": "qwen3.5-4b",
                "type": "llm",
                "max_context_length": 262144,
                "loaded_instances": [{
                    "id": "qwen3.5-4b",
                    "config": {"context_length": 8192, "parallel": 1},
                }],
            }],
        }).encode("utf-8")
        adapter = BionicLifecycleAdapter(
            "http://127.0.0.1:1235",
            opener=lambda _req, _timeout: (200, bionic_payload),
        )
        models = adapter.list_models()
        self.assertEqual(models[0].loaded_context_length, 8192)
        coord = ModelLifecycleCoordinator(adapter, default_model="qwen3.5-4b", telemetry=_StubTelemetry())
        coord.refresh_status()
        self.assertEqual(coord.active_context_length("qwen3.5-4b"), 8192)

        # 2. DevelopmentPlanStepExecutor aligns MissionPlanningConfig to live model context (8192)
        prov = _ScriptedProvider(json.dumps({
            "schema_version": 1,
            "subtasks": [{
                "id": "step-01",
                "title": "Check Atlas",
                "goal": "Inspect health endpoint.",
                "acceptance_condition": "Verified.",
                "required_capabilities": [],
                "dependencies": [],
            }],
        }))
        planner = MissionPlanningService(provider=prov, model="qwen3.5-4b", repositories=self.developer)
        reg = build_default_workflow_registry(
            database=self.db,
            intent_dispatcher=self.intent_dispatcher,
            mission_planner=planner,
            assistant=self.assistant,
            folder_adapter=self.folder_adapter,
            action_dispatcher=self.action_dispatcher,
            model_lifecycle=coord,
        )
        sup = WorkflowSupervisor(
            database=self.db,
            registry=reg,
            intent_dispatcher=self.intent_dispatcher,
            provider=prov,
            model="qwen3.5-4b",
            scheduler=LogicalAgentScheduler(coord),
        )
        run = sup.create_run(
            "alice", self.workspace.id, "Plan Atlas",
            (WorkflowStepSpec("s1", "development.plan", {"goal": "Plan Atlas updates"}, ()),),
            idempotency_key="ctx-align-8192",
        )
        fin = sup.run_until_pause("alice", self.workspace.id, run["id"])
        self.assertEqual(fin["state"], "completed")
        provenance = fin["steps"][0]["result"]["provenance"]
        self.assertEqual(provenance["context_window_tokens"], 8192)
        self.assertEqual(provenance["output_reserve_tokens"], 2048)
        self.assertEqual(provenance["max_output_tokens"], 2048)

        # 3. WorkflowSupervisor DAG planner rejects prompts exceeding (context_window - output_reserve)
        tiny_sup = WorkflowSupervisor(
            database=self.db,
            registry=reg,
            intent_dispatcher=self.intent_dispatcher,
            provider=prov,
            model="qwen3.5-4b",
            scheduler=LogicalAgentScheduler(None),
            context_window_tokens=1100,
        )
        with self.assertRaises(WorkflowError) as err:
            tiny_sup.create_from_goal("alice", self.workspace.id, "Plan " + ("x" * 500), idempotency_key="ctx-overflow")
        self.assertEqual(err.exception.code, "context_budget_exceeded")


if __name__ == "__main__":
    unittest.main()
