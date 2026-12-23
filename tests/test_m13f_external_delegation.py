"""Offline unit and workflow-integration tests for M13-F external delegation & coordination.

Uses MockExternalAgentAdapter, real temp SQLite Database, real project/repo
services, and WorkflowSupervisor. Zero live credentials or external CLI calls.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest

from jarvis_core.developer import DeveloperRepositoryService
from jarvis_core.external_agents import (
    ExternalAgentArtifact,
    ExternalAgentProviderKind,
    MockExternalAgentAdapter,
)
from jarvis_core.external_delegation import (
    ExternalDelegationConflictError,
    ExternalDelegationDisabledError,
    ExternalDelegationService,
)
from jarvis_core.intent_routing import IntentCatalog
from jarvis_core.intent_tool_dispatcher import IntentToolDispatcher
from jarvis_core.mission_planning import MissionPlanningService
from jarvis_core.personal_assistant import PersonalAssistantService
from jarvis_core.personal_files import ApprovedFolderMutationAdapter
from jarvis_core.project_intelligence import ProjectIntelligenceService
from jarvis_core.repository_intelligence import RepositoryIntelligenceService
from jarvis_core.storage import Database, Permission, WorkspaceKind
from jarvis_core.t3_code_adapter import (
    CommandOutcome,
    ExternalProviderRegistry,
    ProviderAvailabilityStatus,
    ProviderDescriptor,
    T3CodeCliAdapter,
)
from jarvis_core.workflow_delegation_executor import (
    ExternalBudgetExceededError,
    ExternalDelegationStepExecutor,
    GATE_CODE_DISABLED,
    MultiAgentCoordinator,
    STEP_KIND_EXTERNAL_DELEGATION,
    WorkflowExternalBudget,
    compute_delegation_approval_sha256,
    register_m13f_executors,
)
from jarvis_core.workflow_executors import GatedCapabilityExecutor
from jarvis_core.workflow_supervisor import (
    ExecutorRegistry,
    LogicalAgentScheduler,
    StepExecutionContext,
    WorkflowError,
    WorkflowStepSpec,
    WorkflowSupervisor,
)


def _init_git_repo(repo_dir: Path) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "m13f@example.invalid"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "M13-F Test"], cwd=repo_dir, check=True)
    (repo_dir / "README.md").write_text("# Synthetic M13-F Repo\n", encoding="utf-8")
    (repo_dir / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=repo_dir, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()


class _TrackingMockAdapter(MockExternalAgentAdapter):
    """Mock adapter tracking invocations, peak concurrency, and optional blocking hook."""

    def __init__(
        self,
        provider_kind: ExternalAgentProviderKind,
        provider_name: str,
        *,
        mode: str = "success",
        artifacts: tuple[ExternalAgentArtifact, ...] = (),
        delay_seconds: float = 0.0,
        entered_event: threading.Event | None = None,
        release_event: threading.Event | None = None,
    ) -> None:
        super().__init__(provider_kind, provider_name, mode=mode, artifacts=artifacts)
        self.delay_seconds = delay_seconds
        self.entered_event = entered_event
        self.release_event = release_event
        self.submit_count = 0
        self.current_concurrent = 0
        self.peak_concurrent = 0
        self._stats_lock = threading.Lock()

    def submit_task(self, session_id: str, contract):
        with self._stats_lock:
            self.submit_count += 1
            self.current_concurrent += 1
            if self.current_concurrent > self.peak_concurrent:
                self.peak_concurrent = self.current_concurrent
        try:
            if self.entered_event is not None:
                self.entered_event.set()
            if self.release_event is not None:
                self.release_event.wait(timeout=5.0)
            if self.delay_seconds > 0:
                time.sleep(self.delay_seconds)
            return super().submit_task(session_id, contract)
        finally:
            with self._stats_lock:
                self.current_concurrent -= 1


class M13FExternalDelegationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.db = Database(self.root / "jarvis.sqlite3")
        self.db.initialize()
        self.ws_a = self.db.create_workspace("Alpha", WorkspaceKind.PROJECT, "alice")
        self.ws_b = self.db.create_workspace("Beta", WorkspaceKind.PROJECT, "bob")

        approved_root = self.root / "repos"
        self.repo_dir = approved_root / "synth"
        self.head = _init_git_repo(self.repo_dir)
        approved = self.db.register_approved_root("alice", self.ws_a.id, approved_root)
        self.dev = DeveloperRepositoryService(self.db)
        self.repo = self.dev.register("alice", self.ws_a.id, approved.id, self.repo_dir, confirmed=True)
        self.dev.index_confirmed("alice", self.ws_a.id, self.repo.id, self.head)

        self.repo_intel = RepositoryIntelligenceService(self.db, self.dev)
        self.projects = ProjectIntelligenceService(self.db)
        self.proj = self.projects.create_project(
            "alice", self.ws_a.id, "Synthetic Project",
            repository_id=self.repo.id, goals=["Analyze code safely"],
        )
        self.task = self.projects.add_task(
            "alice", self.proj.id, "T-001", "Analyze app.py",
            acceptance_criteria=["Report produced"],
            workspace_id=self.ws_a.id,
        )

        self.assistant = PersonalAssistantService(self.db)
        self.folder_adapter = ApprovedFolderMutationAdapter(self.db)
        self.planner = MissionPlanningService(
            provider=None, model="unused-local", repositories=self.dev,
        )
        self.intent_dispatcher = IntentToolDispatcher(
            self.db,
            self.projects,
            self.dev,
            self.repo_intel,
            self.folder_adapter,
            self.assistant,
            self.planner,
        )

        self.artifact_root = self.root / "artifacts"
        self.artifact_root.mkdir()
        self.artifact_text = "Analysis report for app.py: add(a, b) returns a + b.\n"
        self.artifact_sha = hashlib.sha256(self.artifact_text.encode("utf-8")).hexdigest()
        (self.artifact_root / "app.py").write_bytes(self.artifact_text.encode("utf-8"))

        self.mock_adapter = _TrackingMockAdapter(
            ExternalAgentProviderKind.CODEX,
            "mock-codex",
            artifacts=(
                ExternalAgentArtifact(
                    kind="report",
                    relative_path="app.py",
                    content_sha256=self.artifact_sha,
                    size_bytes=len(self.artifact_text.encode("utf-8")),
                    summary="Synthetic read-only report",
                ),
            ),
        )
        self.provider_registry = ExternalProviderRegistry()
        self.provider_registry.register(
            ProviderDescriptor(
                provider_name="mock-codex",
                provider_kind=ExternalAgentProviderKind.CODEX,
                status=ProviderAvailabilityStatus.AVAILABLE,
                is_live=False,
                models=("mock-model-1",),
                supports_read_only=True,
                supports_mutating_isolated=False,
                billable=False,
                cost_tracking_available=True,
                privacy_boundary="local_only",
            ),
            adapter=self.mock_adapter,
        )

    def _make_delegation_service(
        self,
        *,
        live_enabled: bool = False,
        live_mutating: bool = False,
        max_concurrent_sessions: int = 1,
        registry: ExternalProviderRegistry | None = None,
    ) -> ExternalDelegationService:
        svc = ExternalDelegationService(
            self.db,
            projects=self.projects,
            repositories=self.dev,
            registry=registry or self.provider_registry,
            live_external_agents_enabled=live_enabled,
            live_mutating_enabled=live_mutating,
            max_concurrent_sessions=max_concurrent_sessions,
        )
        svc.configure_provider(
            "alice", self.ws_a.id, "mock-codex",
            enabled=True, allow_billable=False, preferred_model="mock-model-1",
            max_submissions_per_task=10,
        )
        return svc

    def _make_supervisor(
        self,
        executor: ExternalDelegationStepExecutor,
        *,
        scheduler: LogicalAgentScheduler | None = None,
    ) -> WorkflowSupervisor:
        reg = ExecutorRegistry()
        reg.register(executor)
        return WorkflowSupervisor(
            database=self.db,
            registry=reg,
            intent_dispatcher=self.intent_dispatcher,
            scheduler=scheduler or LogicalAgentScheduler(),
        )

    def _step_args(self, **overrides: str) -> dict[str, str]:
        base = {
            "goal": "Analyze app.py safely",
            "provider_id": "mock-codex",
            "project_id": self.proj.id,
            "task_key": "T-001",
            "model": "mock-model-1",
            "allowed_paths": "app.py",
        }
        base.update(overrides)
        return base

    def _direct_ctx(self, *, actor_id: str = "alice", workspace_id: str | None = None,
                    run_id: str = "run-direct-1", step_id: str = "step-direct-1",
                    arguments: dict[str, str] | None = None,
                    cancel_event: threading.Event | None = None) -> StepExecutionContext:
        return StepExecutionContext(
            actor_id=actor_id,
            workspace_id=workspace_id or self.ws_a.id,
            run_id=run_id,
            step_id=step_id,
            step_key="delegate_1",
            arguments=arguments or self._step_args(),
            prior_results={},
            cancel_event=cancel_event or threading.Event(),
        )

    # ---- Gate & default-off invariants ----

    def test_default_off_fail_closed_none_service(self) -> None:
        executor = ExternalDelegationStepExecutor(
            database=self.db,
            external_delegation=None,
        )
        self.assertEqual(executor.step_kind, STEP_KIND_EXTERNAL_DELEGATION)
        self.assertFalse(executor.idempotent)
        self.assertTrue(executor.requires_approval)
        self.assertEqual(executor.required_permission, Permission.WRITE)

        sup = self._make_supervisor(executor)
        run = sup.create_run(
            "alice", self.ws_a.id, "Try gated delegation",
            [WorkflowStepSpec("s1", "external_delegation", {"goal": "Analyze app.py"})],
        )
        done = sup.run_until_pause("alice", self.ws_a.id, run["id"])
        self.assertEqual(done["state"], "failed")
        self.assertEqual(done["steps"][0]["state"], "blocked_gated")
        self.assertEqual(done["steps"][0]["error_code"], GATE_CODE_DISABLED)

        apply_out = executor.apply_approval(self._direct_ctx(), action_id="x", sha256="0" * 64)
        self.assertEqual(apply_out.status, "blocked_gated")
        self.assertEqual(apply_out.error_code, GATE_CODE_DISABLED)

    def test_default_off_fail_closed_disabled_service(self) -> None:
        svc = self._make_delegation_service(live_enabled=False)
        self.assertFalse(svc.live_external_agents_enabled)
        self.assertFalse(svc.live_mutating_enabled)

        executor = ExternalDelegationStepExecutor(
            database=self.db,
            external_delegation=svc,
            allow_mock_adapter=False,
        )
        outcome = executor.execute(self._direct_ctx())
        self.assertEqual(outcome.status, "blocked_gated")
        self.assertEqual(outcome.error_code, GATE_CODE_DISABLED)
        self.assertEqual(self.mock_adapter.submit_count, 0)

    def test_allow_mock_adapter_rejects_live_adapter_when_gate_closed(self) -> None:
        fake_exe = self.root / "t3.exe"
        fake_exe.write_bytes(b"MZ")
        cli_calls: list[list[str]] = []

        def forbid_runner(argv, stdin, timeout):
            cli_calls.append(argv)
            raise AssertionError("live adapter must never be invoked when gate is closed")

        live_adapter = T3CodeCliAdapter(executable_path=fake_exe, runner=forbid_runner)
        reg = ExternalProviderRegistry()
        reg.register(
            ProviderDescriptor(
                provider_name="t3-live",
                provider_kind=ExternalAgentProviderKind.T3_CODE,
                status=ProviderAvailabilityStatus.AVAILABLE,
                is_live=True,
                models=("gpt-5",),
                supports_read_only=True,
                supports_mutating_isolated=False,
                billable=True,
                cost_tracking_available=False,
                privacy_boundary="external_authorized",
            ),
            adapter=live_adapter,
        )
        svc = ExternalDelegationService(
            self.db, projects=self.projects, repositories=self.dev, registry=reg,
            live_external_agents_enabled=False,
        )
        executor = ExternalDelegationStepExecutor(
            database=self.db,
            external_delegation=svc,
            allow_mock_adapter=True,
        )
        outcome = executor.execute(self._direct_ctx(arguments=self._step_args(provider_id="t3-live", model="gpt-5")))
        self.assertEqual(outcome.status, "blocked_gated")
        self.assertEqual(outcome.error_code, GATE_CODE_DISABLED)
        self.assertEqual(cli_calls, [])

    # ---- Full WorkflowSupervisor lifecycle ----

    def test_full_workflow_prepare_approve_start_and_artifact_validation(self) -> None:
        svc = self._make_delegation_service(live_enabled=False, live_mutating=False)
        executor = ExternalDelegationStepExecutor(
            database=self.db,
            external_delegation=svc,
            allow_mock_adapter=True,
            artifact_root=self.artifact_root,
        )
        sup = self._make_supervisor(executor)
        run = sup.create_run(
            "alice", self.ws_a.id, "Delegate read-only analysis",
            [WorkflowStepSpec("delegate_1", "external_delegation", self._step_args())],
        )
        paused = sup.run_until_pause("alice", self.ws_a.id, run["id"])
        self.assertEqual(paused["state"], "awaiting_approval")
        step = paused["steps"][0]
        self.assertEqual(step["state"], "awaiting_approval")
        session_id = step["personal_action_id"]
        self.assertIsNotNone(session_id)
        self.assertEqual(step["result"]["session_id"], session_id)
        self.assertFalse(step["result"]["task_completed"])
        self.assertTrue(step["result"]["trusted_verification_required"])
        self.assertEqual(self.mock_adapter.submit_count, 0)

        persisted = svc.get_session("alice", session_id, workspace_id=self.ws_a.id)
        self.assertEqual(persisted.state, "pending_approval")
        expected_sha = compute_delegation_approval_sha256(persisted)
        self.assertEqual(step["approval_sha256"], expected_sha)

        completed = sup.approve_step(
            "alice", self.ws_a.id, run["id"], step["id"],
            sha256=expected_sha, confirmed=True,
        )
        self.assertEqual(completed["state"], "completed", completed["steps"][0].get("error_code"))
        final_step = completed["steps"][0]
        self.assertEqual(final_step["state"], "succeeded")
        self.assertEqual(final_step["linked_entity_id"], session_id)

        result = final_step["result"]
        self.assertEqual(result["provenance"], "agent_report")
        self.assertTrue(result["untrusted"])
        self.assertFalse(result["task_completed"])
        self.assertTrue(result["trusted_verification_required"])
        self.assertFalse(result["canonical_repository_modified"])
        self.assertTrue(result["artifacts_validated"])
        self.assertEqual(result["artifact_validation_status"], "validated")
        self.assertTrue(result["mock_adapter_used"])
        self.assertFalse(result["is_live"])
        self.assertEqual(len(result["artifacts"]), 1)
        self.assertEqual(result["artifacts"][0]["content_sha256"], self.artifact_sha)
        self.assertEqual(self.mock_adapter.submit_count, 1)

        # Original service flags MUST remain default-off (never mutated).
        self.assertFalse(svc.live_external_agents_enabled)
        self.assertFalse(svc.live_mutating_enabled)

        # Project task must NOT be marked complete; evidence is strictly agent_report.
        overview = self.projects.get_project_overview("alice", self.proj.id, workspace_id=self.ws_a.id)
        task_row = next(t for t in overview["tasks"] if t["task_key"] == "T-001")
        self.assertNotEqual(task_row["status"], "completed")
        self.assertFalse(task_row["verified"])
        ev = task_row["verification_evidence"]
        self.assertTrue(any(e["provenance"] == "agent_report" for e in ev))

    def test_metadata_only_artifact_reported_unverified(self) -> None:
        svc = self._make_delegation_service(live_enabled=False)
        executor = ExternalDelegationStepExecutor(
            database=self.db,
            external_delegation=svc,
            allow_mock_adapter=True,
            artifact_root=None,
        )
        ctx = self._direct_ctx()
        prepared = executor.execute(ctx)
        self.assertEqual(prepared.status, "awaiting_approval")
        applied = executor.apply_approval(
            ctx, action_id=prepared.linked_entity_id, sha256=prepared.approval_sha256,
        )
        self.assertEqual(applied.status, "succeeded")
        self.assertFalse(applied.result["artifacts_validated"])
        self.assertEqual(applied.result["artifact_validation_status"], "metadata_only_unverified")
        self.assertFalse(applied.result["task_completed"])
        self.assertTrue(applied.result["trusted_verification_required"])

    def test_artifact_validation_rejects_secret_material(self) -> None:
        svc = self._make_delegation_service(live_enabled=False)

        def bad_artifacts(session):
            return (
                [{
                    "kind": "report",
                    "relative_path": "app.py",
                    "content": "api_key = synthetic_test_value_123456\n",
                }],
                None,
            )

        executor = ExternalDelegationStepExecutor(
            database=self.db,
            external_delegation=svc,
            allow_mock_adapter=True,
            artifact_provider=bad_artifacts,
        )
        ctx = self._direct_ctx()
        prepared = executor.execute(ctx)
        applied = executor.apply_approval(
            ctx, action_id=prepared.linked_entity_id, sha256=prepared.approval_sha256,
        )
        self.assertEqual(applied.status, "failed")
        self.assertIn("secret_material_rejected", applied.error_code or "")
        self.assertFalse(applied.result["task_completed"])
        self.assertTrue(applied.result["trusted_verification_required"])

    # ---- Digest mismatch & permission revocation ----

    def test_digest_mismatch_rejected_by_supervisor_and_executor(self) -> None:
        svc = self._make_delegation_service(live_enabled=False)
        executor = ExternalDelegationStepExecutor(
            database=self.db,
            external_delegation=svc,
            allow_mock_adapter=True,
            artifact_root=self.artifact_root,
        )
        sup = self._make_supervisor(executor)
        run = sup.create_run(
            "alice", self.ws_a.id, "Digest mismatch test",
            [WorkflowStepSpec("s1", "external_delegation", self._step_args())],
        )
        paused = sup.run_until_pause("alice", self.ws_a.id, run["id"])
        step = paused["steps"][0]

        # Wrong sha256 rejected by WorkflowSupervisor
        with self.assertRaises(WorkflowError) as err:
            sup.approve_step(
                "alice", self.ws_a.id, run["id"], step["id"],
                sha256="f" * 64, confirmed=True,
            )
        self.assertEqual(err.exception.code, "approval_digest_mismatch")
        self.assertEqual(self.mock_adapter.submit_count, 0)

        # Tamper disclosure in DB after execute(); executor.apply_approval rejects mismatch
        session_id = step["personal_action_id"]
        with self.db._connection() as conn:
            row = conn.execute(
                "SELECT disclosure_json FROM external_agent_sessions WHERE id=?", (session_id,),
            ).fetchone()
            tampered = json.loads(row["disclosure_json"])
            tampered["context_char_count"] = 999999
            conn.execute(
                "UPDATE external_agent_sessions SET disclosure_json=? WHERE id=?",
                (json.dumps(tampered, sort_keys=True), session_id),
            )
            conn.commit()

        applied = executor.apply_approval(
            self._direct_ctx(), action_id=session_id, sha256=step["approval_sha256"],
        )
        self.assertEqual(applied.status, "failed")
        self.assertEqual(applied.error_code, "approval_digest_mismatch")
        self.assertEqual(self.mock_adapter.submit_count, 0)

    def test_permission_revocation_blocks_approval_and_execution(self) -> None:
        self.db.grant_permission("alice", self.ws_a.id, "carol", Permission.READ)
        self.db.grant_permission("alice", self.ws_a.id, "carol", Permission.WRITE)

        carol_proj = self.projects.create_project(
            "carol", self.ws_a.id, "Carol Project",
            repository_id=self.repo.id, goals=["Analyze code safely"],
        )
        self.projects.add_task(
            "carol", carol_proj.id, "T-C01", "Analyze app.py",
            acceptance_criteria=["Report produced"],
            workspace_id=self.ws_a.id,
        )
        carol_args = self._step_args(project_id=carol_proj.id, task_key="T-C01")

        svc = self._make_delegation_service(live_enabled=False)
        svc.configure_provider(
            "carol", self.ws_a.id, "mock-codex",
            enabled=True, allow_billable=False, preferred_model="mock-model-1",
        )
        executor = ExternalDelegationStepExecutor(
            database=self.db,
            external_delegation=svc,
            allow_mock_adapter=True,
            artifact_root=self.artifact_root,
        )
        sup = self._make_supervisor(executor)
        run = sup.create_run(
            "carol", self.ws_a.id, "Carol delegation",
            [WorkflowStepSpec("s1", "external_delegation", carol_args)],
        )
        paused = sup.run_until_pause("carol", self.ws_a.id, run["id"])
        step = paused["steps"][0]
        self.assertEqual(step["state"], "awaiting_approval")

        # Revoke WRITE before approval
        self.db.revoke_permission("alice", self.ws_a.id, "carol", Permission.WRITE)
        with self.assertRaises(WorkflowError) as err:
            sup.approve_step(
                "carol", self.ws_a.id, run["id"], step["id"],
                sha256=step["approval_sha256"], confirmed=True,
            )
        self.assertEqual(err.exception.code, "permission_revoked")
        self.assertEqual(err.exception.status_code, 403)
        self.assertEqual(self.mock_adapter.submit_count, 0)

        # Direct apply_approval also rejects revoked WRITE
        direct = executor.apply_approval(
            self._direct_ctx(actor_id="carol", arguments=carol_args),
            action_id=step["personal_action_id"],
            sha256=step["approval_sha256"],
        )
        self.assertEqual(direct.status, "failed")
        self.assertEqual(direct.error_code, "permission_revoked")
        self.assertEqual(self.mock_adapter.submit_count, 0)

    # ---- Cancellation propagation ----

    def test_cancellation_before_start_cancels_session(self) -> None:
        svc = self._make_delegation_service(live_enabled=False)
        executor = ExternalDelegationStepExecutor(
            database=self.db,
            external_delegation=svc,
            allow_mock_adapter=True,
            artifact_root=self.artifact_root,
        )
        ctx = self._direct_ctx()
        prepared = executor.execute(ctx)
        self.assertEqual(prepared.status, "awaiting_approval")

        ctx.cancel_event.set()
        applied = executor.apply_approval(
            ctx, action_id=prepared.linked_entity_id, sha256=prepared.approval_sha256,
        )
        self.assertEqual(applied.status, "failed")
        self.assertEqual(applied.error_code, "task_cancelled")
        self.assertFalse(applied.result["task_completed"])
        self.assertEqual(self.mock_adapter.submit_count, 0)

        sess = svc.get_session("alice", prepared.linked_entity_id, workspace_id=self.ws_a.id)
        self.assertEqual(sess.state, "cancelled")
        self.assertEqual(sess.cancellation_state, "confirmed")

    def test_cancellation_in_flight_propagates_and_preserves_quarantine(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        blocking_adapter = _TrackingMockAdapter(
            ExternalAgentProviderKind.CODEX,
            "mock-codex",
            entered_event=entered,
            release_event=release,
        )
        reg = ExternalProviderRegistry()
        reg.register(
            ProviderDescriptor(
                provider_name="mock-codex",
                provider_kind=ExternalAgentProviderKind.CODEX,
                status=ProviderAvailabilityStatus.AVAILABLE,
                is_live=False,
                models=("mock-model-1",),
                supports_read_only=True,
                supports_mutating_isolated=False,
                billable=False,
                cost_tracking_available=True,
                privacy_boundary="local_only",
            ),
            adapter=blocking_adapter,
        )
        svc = self._make_delegation_service(live_enabled=False, registry=reg)
        executor = ExternalDelegationStepExecutor(
            database=self.db,
            external_delegation=svc,
            allow_mock_adapter=True,
        )
        ctx = self._direct_ctx(run_id="run-cancel-inflight")
        prepared = executor.execute(ctx)
        self.assertEqual(prepared.status, "awaiting_approval")

        results = []

        def worker():
            results.append(
                executor.apply_approval(
                    ctx, action_id=prepared.linked_entity_id, sha256=prepared.approval_sha256,
                )
            )

        t = threading.Thread(target=worker)
        t.start()
        self.assertTrue(entered.wait(timeout=3.0), "mock submit_task did not start")
        ctx.cancel_event.set()
        # Allow watcher thread to invoke cancel_session while submission is active
        time.sleep(0.15)
        release.set()
        t.join(timeout=5.0)
        self.assertFalse(t.is_alive())
        self.assertEqual(len(results), 1)
        out = results[0]
        self.assertEqual(out.status, "failed")
        self.assertEqual(out.error_code, "task_cancelled")
        self.assertFalse(out.result["task_completed"])
        self.assertTrue(out.result["trusted_verification_required"])
        sess = svc.get_session("alice", prepared.linked_entity_id, workspace_id=self.ws_a.id)
        self.assertEqual(sess.state, "quarantined")

    # ---- Budget exhaustion & mutating gate ----

    def test_budget_exhaustion_in_executor_and_coordinator(self) -> None:
        svc = self._make_delegation_service(live_enabled=False, max_concurrent_sessions=2)
        executor = ExternalDelegationStepExecutor(
            database=self.db,
            external_delegation=svc,
            allow_mock_adapter=True,
            max_calls_per_workflow=1,
            artifact_root=self.artifact_root,
        )
        ctx1 = self._direct_ctx(run_id="run-budget-1", step_id="s1")
        p1 = executor.execute(ctx1)
        self.assertEqual(p1.status, "awaiting_approval")
        a1 = executor.apply_approval(ctx1, action_id=p1.linked_entity_id, sha256=p1.approval_sha256)
        self.assertEqual(a1.status, "succeeded", a1.error_code)

        # Second step in the same workflow hits call budget exhaustion
        ctx2 = self._direct_ctx(run_id="run-budget-1", step_id="s2")
        p2 = executor.execute(ctx2)
        self.assertEqual(p2.status, "failed")
        self.assertEqual(p2.error_code, "external_call_budget_exceeded")

        # Cost budget and unknown-cost billable guard in coordinator ledger
        coord = MultiAgentCoordinator(
            svc,
            max_concurrent_sessions=2,
            allow_mock_adapter=True,
            default_max_calls_per_workflow=4,
            default_max_cost_usd_per_workflow=0.50,
        )
        coord.budget_ledger.reserve("wf-cost", self.ws_a.id, estimated_cost_usd=0.30)
        with self.assertRaises(ExternalBudgetExceededError):
            coord.budget_ledger.reserve("wf-cost", self.ws_a.id, estimated_cost_usd=0.25)
        with self.assertRaises(ExternalBudgetExceededError):
            coord.budget_ledger.reserve("wf-bill", self.ws_a.id, billable=True, estimated_cost_usd=None, allow_billable=False)

    def test_mutating_mode_blocked_in_executor_and_coordinator(self) -> None:
        svc = self._make_delegation_service(live_enabled=True, live_mutating=False)
        executor = ExternalDelegationStepExecutor(
            database=self.db,
            external_delegation=svc,
        )
        out = executor.execute(
            self._direct_ctx(arguments=self._step_args(execution_mode="isolated_implementation"))
        )
        self.assertEqual(out.status, "blocked_gated")
        self.assertEqual(out.error_code, "live_mutating_execution_disabled_without_verified_sandbox")

        coord = MultiAgentCoordinator(svc, max_concurrent_sessions=1)
        from jarvis_core.workflow_delegation_executor import CoordinatedSessionRequest
        with self.assertRaises(ExternalDelegationDisabledError):
            coord.run_read_only_batch(
                "alice", self.ws_a.id, "wf-mut",
                [CoordinatedSessionRequest(
                    session_id="s-mut",
                    provider_name="mock-codex",
                    execution_mode="isolated_implementation",
                )],
            )

    # ---- Argument validation ----

    def test_argument_validation_rejects_invalid_and_forbidden_inputs(self) -> None:
        svc = self._make_delegation_service(live_enabled=False)
        executor = ExternalDelegationStepExecutor(database=self.db, external_delegation=svc)
        catalog = IntentCatalog(
            projects={self.proj.id: "Synthetic Project"},
            repositories={self.repo.id: "synth"},
            folder_roots={},
        )
        valid = executor.validate_arguments(self._step_args(timeout_seconds="120"), catalog)
        self.assertEqual(valid["timeout_seconds"], "120")

        bad_cases = (
            {"goal": "ok", "unknown": "x"},
            {"goal": "ok", "project_id": "other-ws-project"},
            {"goal": "ok", "task_key": "T-001"},  # missing project_id
            {"goal": "ok", "allowed_paths": "eval/holdouts/secret.json"},
            {"goal": "ok", "allowed_paths": ".git/config"},
            {"goal": "ok", "allowed_paths": ".env"},
            {"goal": "ok", "allowed_paths": "../escape.py"},
            {"goal": "ok", "timeout_seconds": "5"},
            {"goal": "ok", "timeout_seconds": "9999"},
            {"goal": "ok", "execution_mode": "unrestricted_root"},
            {"goal": "ok", "model": "--inject"},
        )
        for bad in bad_cases:
            with self.assertRaises(Exception, msg=f"Should reject {bad!r}"):
                executor.validate_arguments(bad, catalog)

    # ---- MultiAgentCoordinator bounded concurrency & quarantine reconciliation ----

    def test_multi_agent_coordinator_concurrency_cap_and_local_serialization(self) -> None:
        # Strict 1..4 cap validation
        svc = self._make_delegation_service(live_enabled=False, max_concurrent_sessions=4)
        for bad_cap in (0, -1, 5, True):
            with self.assertRaises(ValueError, msg=f"Should reject cap={bad_cap!r}"):
                MultiAgentCoordinator(svc, max_concurrent_sessions=bad_cap)  # type: ignore[arg-type]

        concurrent_adapter = _TrackingMockAdapter(
            ExternalAgentProviderKind.CODEX,
            "mock-codex",
            delay_seconds=0.12,
        )
        reg = ExternalProviderRegistry()
        reg.register(
            ProviderDescriptor(
                provider_name="mock-codex",
                provider_kind=ExternalAgentProviderKind.CODEX,
                status=ProviderAvailabilityStatus.AVAILABLE,
                is_live=False,
                models=("mock-model-1",),
                supports_read_only=True,
                supports_mutating_isolated=False,
                billable=False,
                cost_tracking_available=True,
                privacy_boundary="local_only",
            ),
            adapter=concurrent_adapter,
        )
        svc_c = self._make_delegation_service(live_enabled=False, max_concurrent_sessions=4, registry=reg)
        local_scheduler = LogicalAgentScheduler()
        coord = MultiAgentCoordinator(
            svc_c,
            max_concurrent_sessions=2,
            local_scheduler=local_scheduler,
            allow_mock_adapter=True,
            default_max_calls_per_workflow=4,
        )
        self.assertEqual(coord.effective_max_concurrency, 2)
        self.assertEqual(coord.local_model_parallelism, 1)

        from jarvis_core.workflow_delegation_executor import CoordinatedSessionRequest
        reqs = []
        for idx in range(4):
            s = svc_c.prepare_delegation(
                "alice", self.ws_a.id, self.proj.id, "T-001", "mock-codex",
                idempotency_key=f"coord-batch-{idx}", model="mock-model-1",
                allowed_paths=["app.py"],
            )
            reqs.append(
                CoordinatedSessionRequest(
                    session_id=s.id,
                    provider_name="mock-codex",
                    expected_contract_sha256=s.contract_sha256,
                    artifact_candidates=({
                        "kind": "report",
                        "relative_path": "app.py",
                        "content": f"Report #{idx} for app.py\n",
                    },),
                )
            )

        results = coord.run_read_only_batch(
            "alice", self.ws_a.id, "wf-batch-1", reqs,
            authorize_missing=True,
            budget=WorkflowExternalBudget(max_calls=4, max_cost_usd=0.0),
        )
        self.assertEqual(len(results), 4)
        for res in results:
            self.assertEqual(res.status, "succeeded", res.error_code)
            self.assertEqual(res.provenance, "agent_report")
            self.assertTrue(res.untrusted)
            self.assertFalse(res.task_completed)
            self.assertTrue(res.trusted_verification_required)
            self.assertTrue(res.artifacts_validated)
        self.assertLessEqual(coord.peak_in_flight, 2)
        self.assertEqual(coord.peak_in_flight, 2)
        self.assertLessEqual(concurrent_adapter.peak_concurrent, 2)
        self.assertEqual(coord.active_in_flight, 0)
        self.assertEqual(coord.budget_snapshot("wf-batch-1", self.ws_a.id)["calls_used"], 4)
        # Original service remains default-off.
        self.assertFalse(svc_c.live_external_agents_enabled)

        # Cooperative cancel_sessions helper cancels pending sessions cleanly
        pending = svc_c.prepare_delegation(
            "alice", self.ws_a.id, self.proj.id, "T-001", "mock-codex",
            idempotency_key="coord-cancel-pending", model="mock-model-1",
            allowed_paths=["app.py"],
        )
        cancelled = coord.cancel_sessions("alice", self.ws_a.id, [pending.id], reason="batch_abort")
        self.assertEqual(cancelled[0].state, "cancelled")

    def test_multi_agent_coordinator_quarantine_reconciliation(self) -> None:
        # 1. Mock adapter lacks independent remote termination proof -> retains quarantine.
        svc_mock = self._make_delegation_service(live_enabled=False)
        coord_mock = MultiAgentCoordinator(svc_mock, max_concurrent_sessions=1, allow_mock_adapter=True)
        sm = svc_mock.prepare_delegation(
            "alice", self.ws_a.id, self.proj.id, "T-001", "mock-codex",
            idempotency_key="quar-mock-1", model="mock-model-1", allowed_paths=["app.py"],
        )
        with self.db._connection() as conn:
            conn.execute(
                "UPDATE external_agent_sessions SET state='quarantined', external_session_id='mock-ext-1' WHERE id=?",
                (sm.id,),
            )
            conn.commit()
        with self.assertRaises(ExternalDelegationConflictError):
            coord_mock.verify_and_reconcile_quarantined_session(
                "alice", sm.id, resolution_note="try reconcile", confirmed=True, workspace_id=self.ws_a.id,
            )
        self.assertEqual(svc_mock.get_session("alice", sm.id).state, "quarantined")

        # 2. T3CodeCliAdapter workflow mode (mocked CommandRunner, zero live CLI) -> reconciles!
        fake_exe = self.root / "t3.exe"
        fake_exe.write_bytes(b"MZ")

        def wf_cancelled_runner(argv, stdin, timeout):
            if "--version" in argv:
                return CommandOutcome(0, "t3 v0.1.12\n", "")
            if "workflow" in argv and "show" in argv:
                return CommandOutcome(0, json.dumps({"status": "cancelled"}), "")
            return CommandOutcome(0, json.dumps({"ok": True}), "")

        t3_adapter = T3CodeCliAdapter(executable_path=fake_exe, runner=wf_cancelled_runner, default_mode="workflow")
        t3_reg = ExternalProviderRegistry()
        t3_reg.register(
            ProviderDescriptor(
                provider_name="t3-code",
                provider_kind=ExternalAgentProviderKind.T3_CODE,
                status=ProviderAvailabilityStatus.AVAILABLE,
                is_live=True,
                models=("gpt-5",),
                supports_read_only=True,
                supports_mutating_isolated=False,
                billable=True,
                cost_tracking_available=False,
                privacy_boundary="external_authorized",
            ),
            adapter=t3_adapter,
        )
        svc_t3 = ExternalDelegationService(
            self.db, projects=self.projects, repositories=self.dev, registry=t3_reg,
            live_external_agents_enabled=False,
        )
        st3 = svc_t3.prepare_delegation(
            "alice", self.ws_a.id, self.proj.id, "T-001", "t3-code",
            idempotency_key="quar-t3-1", model="gpt-5", allowed_paths=["app.py"],
            t3_mode="workflow", workflow_name="synth-wf",
        )
        with self.db._connection() as conn:
            conn.execute(
                "UPDATE external_agent_sessions SET state='quarantined', external_session_id='wf-ext-001' WHERE id=?",
                (st3.id,),
            )
            conn.commit()
        coord_t3 = MultiAgentCoordinator(svc_t3, max_concurrent_sessions=1)
        reconciled = coord_t3.verify_and_reconcile_quarantined_session(
            "alice", st3.id, resolution_note="confirmed stopped via mocked workflow show",
            confirmed=True, workspace_id=self.ws_a.id,
        )
        self.assertEqual(reconciled.state, "interrupted")
        self.assertEqual(reconciled.verification_state, "rejected")

    def test_register_m13f_executors_replaces_gated_stub(self) -> None:
        reg = ExecutorRegistry()
        reg.register(GatedCapabilityExecutor("external_delegation", gate_code=GATE_CODE_DISABLED))
        self.assertIsInstance(reg.get("external_delegation"), GatedCapabilityExecutor)

        svc = self._make_delegation_service(live_enabled=False)
        executor = register_m13f_executors(
            reg,
            external_delegation=svc,
            allow_mock_adapter=False,
        )
        self.assertIsInstance(executor, ExternalDelegationStepExecutor)
        self.assertIs(reg.get("external_delegation"), executor)

    def test_budget_override_only_tightens_and_allow_billable_is_digest_bound(self) -> None:
        from jarvis_core.workflow_delegation_executor import WorkflowBudgetLedger

        ledger = WorkflowBudgetLedger(WorkflowExternalBudget(max_calls=2, max_cost_usd=1.0))
        # Attempt to raise cap on first reserve via override_budget -> clamped to default.
        snap = ledger.reserve(
            "wf-clamp",
            self.ws_a.id,
            estimated_cost_usd=0.25,
            override_budget=WorkflowExternalBudget(max_calls=50, max_cost_usd=999.0),
        )
        self.assertEqual(snap["max_calls"], 2)
        self.assertEqual(snap["max_cost_usd"], 1.0)

        # Attempt to raise cap on existing entry -> still clamped.
        snap2 = ledger.reserve(
            "wf-clamp",
            self.ws_a.id,
            estimated_cost_usd=0.25,
            override_budget=WorkflowExternalBudget(max_calls=20, max_cost_usd=500.0),
        )
        self.assertEqual(snap2["max_calls"], 2)
        self.assertEqual(snap2["max_cost_usd"], 1.0)
        with self.assertRaises(ExternalBudgetExceededError):
            ledger.reserve(
                "wf-clamp",
                self.ws_a.id,
                override_budget=WorkflowExternalBudget(max_calls=50, max_cost_usd=500.0),
            )

        # Tightening IS allowed.
        snap_tight = ledger.reserve(
            "wf-tight",
            self.ws_a.id,
            override_budget=WorkflowExternalBudget(max_calls=1, max_cost_usd=0.10),
        )
        self.assertEqual(snap_tight["max_calls"], 1)
        self.assertEqual(snap_tight["max_cost_usd"], 0.10)
        with self.assertRaises(ExternalBudgetExceededError):
            ledger.reserve("wf-tight", self.ws_a.id)

        # allow_billable must be bound into compute_delegation_approval_sha256 and apply_approval.
        svc = self._make_delegation_service(live_enabled=False)
        executor = ExternalDelegationStepExecutor(
            database=self.db,
            external_delegation=svc,
            allow_mock_adapter=True,
            artifact_root=self.artifact_root,
        )
        ctx_false = self._direct_ctx(
            run_id="run-billable-bind",
            arguments=self._step_args(allow_billable="false"),
        )
        prepared = executor.execute(ctx_false)
        self.assertEqual(prepared.status, "awaiting_approval")
        persisted = svc.get_session("alice", prepared.linked_entity_id, workspace_id=self.ws_a.id)
        sha_false = compute_delegation_approval_sha256(persisted, allow_billable=False)
        sha_true = compute_delegation_approval_sha256(persisted, allow_billable=True)
        self.assertNotEqual(sha_false, sha_true)
        self.assertEqual(prepared.approval_sha256, sha_false)

        ctx_tampered = self._direct_ctx(
            run_id="run-billable-bind",
            arguments=self._step_args(allow_billable="true"),
        )
        rejected = executor.apply_approval(
            ctx_tampered,
            action_id=prepared.linked_entity_id,
            sha256=prepared.approval_sha256,
        )
        self.assertEqual(rejected.status, "failed")
        self.assertEqual(rejected.error_code, "approval_digest_mismatch")
        self.assertEqual(self.mock_adapter.submit_count, 0)


if __name__ == "__main__":
    unittest.main()
