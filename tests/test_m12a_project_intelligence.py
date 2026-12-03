"""Automated acceptance tests for M12-A Project Intelligence, Docs, Memory, and Agent Contracts."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from jarvis_core.approved_changes import ApprovedFileChangeService
from jarvis_core.coding_agents import CodingAuthorizationDenied, CodingCapability, CodingCapabilityPolicy
from jarvis_core.developer import DeveloperRepositoryService, StaleRepository
from jarvis_core.external_agents import (
    ExternalAgentArtifact,
    ExternalAgentBudget,
    ExternalAgentProviderKind,
    ExternalAgentRegistry,
    ExternalAgentSessionState,
    ExternalAgentTaskContract,
    ExternalAgentVerificationEvidence,
    MockExternalAgentAdapter,
)
from jarvis_core.model_provider import GenerationResult, ProviderTimeout
from jarvis_core.project_docs import MANAGED_END, MANAGED_START, ProjectDocumentationService
from jarvis_core.project_intelligence import (
    ProjectConflictError,
    ProjectIntelligenceError,
    ProjectIntelligenceService,
    ProjectVerificationRequiredError,
    TrustedExecutionVerifier,
)
from jarvis_core.storage import AccessDenied, Database, Permission, SCHEMA_VERSION, WorkspaceKind


class _StubModelProvider:
    def __init__(self, response: str | Exception) -> None:
        self._response = response

    def generate(self, model: str, prompt: str, *, system: str | None = None, settings=None, timeout=None) -> GenerationResult:
        if isinstance(self._response, Exception):
            raise self._response
        return GenerationResult(model=model, text=self._response, done=True)


def _init_git_repo(repo_dir: Path) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True)
    (repo_dir / "README.md").write_text("# User Authored Title\n\nCustom user notes.\n", encoding="utf-8")
    (repo_dir / "docs").mkdir(exist_ok=True)
    (repo_dir / "docs" / "PROJECT.md").write_text("# Existing Project Notes\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=repo_dir, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()


class ProjectIntelligenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db_path = self.root / "jarvis.sqlite3"
        self.db = Database(self.db_path)
        self.db.initialize()
        self.ws_a = self.db.create_workspace("Alpha", WorkspaceKind.PROJECT, "alice")
        self.ws_b = self.db.create_workspace("Beta", WorkspaceKind.PROJECT, "bob")
        self.projects = ProjectIntelligenceService(self.db)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_schema_version_and_project_persistence_across_restart(self) -> None:
        self.assertEqual(self.db.current_version, SCHEMA_VERSION)
        proj = self.projects.create_project(
            "alice", self.ws_a.id, "Jarvis Manager",
            description="Synthetic engineering manager project",
            goals=["Track requirements", "Verify deliverables"],
        )
        req = self.projects.add_requirement("alice", proj.id, "FR-001", "functional", "Persist state")
        self.assertEqual(req.status, "proposed")
        confirmed = self.projects.set_requirement_status("alice", proj.id, "FR-001", "confirmed")
        self.assertEqual(confirmed.status, "confirmed")
        self.assertEqual(confirmed.confirmed_by, "alice")

        dec = self.projects.add_decision("alice", proj.id, "ADR-001", "architecture", "Use SQLite", rationale="Lightweight")
        self.assertEqual(dec.status, "proposed")
        approved_dec = self.projects.set_decision_status("alice", proj.id, "ADR-001", "approved")
        self.assertEqual(approved_dec.status, "approved")

        # Simulate backend restart by opening a fresh Database & service instance
        restarted_db = Database(self.db_path)
        restarted_db.initialize()
        restarted_projects = ProjectIntelligenceService(restarted_db)
        overview = restarted_projects.get_project_overview("alice", proj.id)
        self.assertEqual(overview["project"]["name"], "Jarvis Manager")
        self.assertEqual(overview["progress"]["confirmed_requirements"], 1)
        self.assertEqual(overview["progress"]["approved_decisions"], 1)

    def test_milestones_tasks_dependencies_and_verification_gate(self) -> None:
        proj = self.projects.create_project("alice", self.ws_a.id, "Deps Project")
        self.projects.add_milestone("alice", proj.id, "M1", "Foundation", sort_order=0)
        self.projects.add_milestone("alice", proj.id, "M2", "Integration", depends_on=["M1"], sort_order=1)

        with self.assertRaises(ProjectConflictError):
            self.projects.add_milestone("alice", proj.id, "M3", "Bad Dep", depends_on=["M999"])
        with self.assertRaises(ProjectConflictError):
            self.projects.add_milestone("alice", proj.id, "M4", "Self Dep", depends_on=["M4"])

        self.projects.add_task("alice", proj.id, "T-001", "Core module", milestone_key="M1")
        self.projects.add_task("alice", proj.id, "T-002", "API integration", milestone_key="M2", depends_on=["T-001"])

        # Cannot complete without passing verification evidence
        with self.assertRaises(ProjectVerificationRequiredError):
            self.projects.update_task("alice", proj.id, "T-001", status="completed")

        # Failing verification is not enough
        self.projects.record_task_verification(
            "alice", proj.id, "T-001", kind="unit_test", summary="1 failed", passed=False
        )
        with self.assertRaises(ProjectVerificationRequiredError):
            self.projects.update_task("alice", proj.id, "T-001", status="completed")

        # Attach implementation refs before verification so evidence binds to the current revision
        self.projects.update_task(
            "alice", proj.id, "T-001",
            commit_refs=["abcdef1234567890"], pr_refs=["#42"],
        )

        # Passing verification bound to current revision via trusted internal verifier unlocks completion
        verifier = TrustedExecutionVerifier.issue("unittest-runner")
        t1_rev = self.projects.list_tasks("alice", proj.id)[0].current_task_revision()
        self.projects.record_trusted_execution_verification(
            verifier, "alice", proj.id, "T-001",
            kind="unit_test", summary="12/12 passed", passed=True,
            task_revision=t1_rev, commit_sha="abcdef1234567890",
        )
        done_t1 = self.projects.update_task("alice", proj.id, "T-001", status="completed")
        self.assertEqual(done_t1.status, "completed")
        self.assertTrue(done_t1.has_passed_verification())

        # Cannot complete T-002 before T-001 if T-001 wasn't done; now T-001 is done, T-002 still needs verification
        with self.assertRaises(ProjectVerificationRequiredError):
            self.projects.update_task("alice", proj.id, "T-002", status="completed")

        # Blocking requires a reason
        with self.assertRaises(ProjectIntelligenceError):
            self.projects.update_task("alice", proj.id, "T-002", status="blocked")
        blocked = self.projects.update_task("alice", proj.id, "T-002", status="blocked", blocker_reason="Waiting on review")
        self.assertEqual(blocked.status, "blocked")
        self.assertEqual(blocked.blocker_reason, "Waiting on review")

    def test_plan_approval_digest_binding_and_no_authority_escalation(self) -> None:
        proj = self.projects.create_project("alice", self.ws_a.id, "Governed Project")
        self.projects.add_requirement("alice", proj.id, "FR-001", "functional", "Initial req")
        proposed = self.projects.propose_plan("alice", proj.id)
        self.assertEqual(proposed.plan_status, "proposed")
        self.assertEqual(proposed.plan_revision, 1)

        # Requires explicit confirmation
        with self.assertRaises(AccessDenied):
            self.projects.approve_plan(
                "alice", proj.id,
                expected_plan_revision=1, expected_plan_sha256=proposed.plan_sha256 or "", confirmed=False,
            )

        # Mutating project state makes the proposed plan stale
        self.projects.add_requirement("alice", proj.id, "FR-002", "functional", "Added after propose")
        with self.assertRaises(ProjectConflictError):
            self.projects.approve_plan(
                "alice", proj.id,
                expected_plan_revision=1, expected_plan_sha256=proposed.plan_sha256 or "", confirmed=True,
            )

        # Re-propose and approve exact snapshot
        proposed2 = self.projects.propose_plan("alice", proj.id)
        approval = self.projects.approve_plan(
            "alice", proj.id,
            expected_plan_revision=proposed2.plan_revision,
            expected_plan_sha256=proposed2.plan_sha256 or "",
            confirmed=True,
        )
        self.assertEqual(approval["project"]["plan_status"], "approved")
        self.assertEqual(approval["project"]["status"], "active")
        # Project approval MUST NOT escalate authority
        self.assertEqual(approval["authority_boundary"], {
            "grants_execution": False,
            "grants_github_write": False,
            "grants_external_disclosure": False,
            "grants_deployment": False,
        })

    def test_requirements_discussion_workflow_model_and_fallback(self) -> None:
        # 1. Deterministic fallback when no model is passed
        draft = self.projects.discuss_project_idea(
            "alice", self.ws_a.id, "Build a local-first Python CLI for budgeting with SQLite."
        )
        self.assertEqual(draft.source, "deterministic_fallback")
        self.assertTrue(draft.clarifying_questions)
        self.assertTrue(draft.requires_owner_review)
        self.assertFalse(draft.grants_execution)
        self.assertFalse(draft.grants_github_write)

        # 2. Invalid JSON from local model safely falls back
        bad_provider = _StubModelProvider("not valid json {{{")
        draft_bad = self.projects.discuss_project_idea(
            "alice", self.ws_a.id, "Build a desktop notes app.",
            provider=bad_provider, model="qwen3.5-4b",
        )
        self.assertEqual(draft_bad.source, "deterministic_fallback")
        self.assertIsNotNone(draft_bad.fallback_reason)

        # 3. Timeout from local model safely falls back
        timeout_provider = _StubModelProvider(ProviderTimeout("timed out"))
        draft_timeout = self.projects.discuss_project_idea(
            "alice", self.ws_a.id, "Build a desktop notes app.",
            provider=timeout_provider, model="qwen3.5-4b",
        )
        self.assertEqual(draft_timeout.source, "deterministic_fallback")

        # 4. Valid structured local model output is validated and kept as proposed
        valid_json = json.dumps({
            "proposed_name": "Budget CLI",
            "proposed_description": "Local Python SQLite budgeting tool",
            "clarifying_questions": ["Should CSV export be supported?"],
            "proposed_goals": ["Track expenses offline"],
            "proposed_requirements": [
                {"req_key": "FR-001", "kind": "functional", "title": "Record expense", "description": "Add expense entry", "priority": "must"}
            ],
            "proposed_decisions": [
                {"decision_key": "ADR-001", "category": "technology", "title": "SQLite storage", "rationale": "Zero setup", "consequences": "Single file"}
            ],
            "proposed_milestones": [
                {"milestone_key": "M1", "title": "MVP", "description": "Core CLI", "depends_on": [], "acceptance_criteria": ["CLI adds expense"]}
            ],
            "proposed_tasks": [
                {"task_key": "T-001", "milestone_key": "M1", "title": "Schema", "description": "Create DB", "depends_on": [], "acceptance_criteria": ["Tests pass"]}
            ],
        })
        good_provider = _StubModelProvider(valid_json)
        draft_good = self.projects.discuss_project_idea(
            "alice", self.ws_a.id, "Build a budget CLI",
            provider=good_provider, model="qwen3.5-4b",
        )
        self.assertEqual(draft_good.source, "local_model")
        overview = self.projects.persist_discussion_draft("alice", self.ws_a.id, draft_good)
        self.assertEqual(overview["project"]["plan_status"], "proposed")
        # All persisted requirements/decisions must still be proposed (not auto-confirmed)
        self.assertTrue(all(r["status"] == "proposed" for r in overview["requirements"]))
        self.assertTrue(all(d["status"] == "proposed" for d in overview["decisions"]))

    def test_project_memory_bounded_context_and_secret_rejection(self) -> None:
        proj = self.projects.create_project("alice", self.ws_a.id, "Memory Project")
        self.projects.add_requirement("alice", proj.id, "FR-001", "functional", "Auth isolation", status="confirmed")
        self.projects.add_decision("alice", proj.id, "ADR-001", "security", "Deny cross-workspace", status="approved")
        self.projects.add_task("alice", proj.id, "T-001", "Verify isolation")

        # Secret-like material is rejected
        with self.assertRaises(ProjectIntelligenceError):
            self.projects.add_memory("alice", proj.id, "fact", "Bad", "api_key = sk-1234567890abcdef1234567890")

        mem = self.projects.add_memory("alice", proj.id, "fact", "SQLite note", "Use WAL mode for concurrency", retention_days=30)
        updated = self.projects.update_memory("alice", proj.id, mem.id, content="Use WAL mode and foreign keys")
        self.assertIn("foreign keys", updated.content)

        # Opt-in periodic summary requires explicit confirmation
        with self.assertRaises(AccessDenied):
            self.projects.generate_periodic_summary("alice", proj.id, cadence="daily", opt_in_confirmed=False)
        summary = self.projects.generate_periodic_summary("alice", proj.id, cadence="daily", opt_in_confirmed=True)
        self.assertEqual(summary.kind, "daily_summary")

        ctx = self.projects.retrieve_project_context("alice", proj.id, query="isolation", max_chars=2000)
        self.assertTrue(ctx.untrusted_data)
        self.assertLessEqual(ctx.char_count, 2000)
        self.assertEqual(len(ctx.confirmed_requirements), 1)
        self.assertEqual(len(ctx.approved_decisions), 1)
        self.assertGreaterEqual(len(ctx.memories), 1)

        # Soft delete removes from active list
        self.assertTrue(self.projects.delete_memory("alice", proj.id, mem.id))
        active_ids = [m.id for m in self.projects.list_memories("alice", proj.id)]
        self.assertNotIn(mem.id, active_ids)

    def test_cross_workspace_cross_principal_isolation_and_revocation(self) -> None:
        proj_a = self.projects.create_project("alice", self.ws_a.id, "Alice Private Project")
        # Bob (different workspace & principal) cannot access Alice's project
        with self.assertRaises(AccessDenied):
            self.projects.get_project("bob", proj_a.id)
        with self.assertRaises(AccessDenied):
            self.projects.list_projects("bob", self.ws_a.id)

        # Grant charlie READ+WRITE in ws_a (not manager): charlie still cannot read alice's project
        self.db.grant_permission("alice", self.ws_a.id, "charlie", Permission.READ)
        self.db.grant_permission("alice", self.ws_a.id, "charlie", Permission.WRITE)
        with self.assertRaises(AccessDenied):
            self.projects.get_project("charlie", proj_a.id)

        # Charlie creates own project in ws_a, then permissions are revoked -> immediately denied
        proj_c = self.projects.create_project("charlie", self.ws_a.id, "Charlie Project")
        self.assertEqual(self.projects.get_project("charlie", proj_c.id).name, "Charlie Project")
        self.db.revoke_permission("alice", self.ws_a.id, "charlie", Permission.WRITE)
        with self.assertRaises(AccessDenied):
            self.projects.add_requirement("charlie", proj_c.id, "FR-001", "functional", "Denied write")
        self.db.revoke_permission("alice", self.ws_a.id, "charlie", Permission.READ)
        with self.assertRaises(AccessDenied):
            self.projects.get_project("charlie", proj_c.id)

    def test_controlled_documentation_generation_preservation_and_conflict_handling(self) -> None:
        approved_root = self.root / "repos"
        repo_dir = approved_root / "sample_repo"
        head = _init_git_repo(repo_dir)

        approved = self.db.register_approved_root("alice", self.ws_a.id, approved_root)
        dev = DeveloperRepositoryService(self.db)
        repo = dev.register("alice", self.ws_a.id, approved.id, repo_dir, confirmed=True)
        dev.index_confirmed("alice", self.ws_a.id, repo.id, head)

        policy = CodingCapabilityPolicy(self.db)
        for cap in (
            CodingCapability.READ_REPOSITORY_METADATA,
            CodingCapability.READ_INDEXED_SOURCE,
            CodingCapability.PROPOSE_CODE_MODIFICATIONS,
            CodingCapability.APPLY_APPROVED_FILE_CHANGES,
        ):
            policy.grant("alice", self.ws_a.id, repo.id, "alice", cap, confirmed=True)

        proj = self.projects.create_project(
            "alice", self.ws_a.id, "Sample Repo Project",
            description="Synthetic repo test",
            complexity="small",
            repository_id=repo.id,
            goals=["Keep docs accurate"],
        )
        self.projects.add_task("alice", proj.id, "T-001", "Implement parser")

        file_changes = ApprovedFileChangeService(self.db, repositories=dev, policy=policy)
        docs = ProjectDocumentationService(self.db, projects=self.projects, repositories=dev, file_changes=file_changes)

        # Preview preserves existing user-authored README.md content
        preview = docs.preview_documentation("alice", proj.id)
        self.assertFalse(preview["has_conflicts"])
        readme_item = next(i for i in preview["_items"] if i.relative_path == "README.md")
        self.assertIn("# User Authored Title", readme_item.proposed_content)
        self.assertIn("Custom user notes.", readme_item.proposed_content)
        self.assertIn(MANAGED_START, readme_item.proposed_content)
        self.assertIn(MANAGED_END, readme_item.proposed_content)

        # Canonical repository is untouched after preview and after proposal
        before_readme = (repo_dir / "README.md").read_text(encoding="utf-8")
        result = docs.propose_documentation("alice", proj.id, expected_base_commit=head)
        self.assertEqual(result["status"], "proposed")
        self.assertIsNotNone(result["proposal"].get("id"))
        self.assertEqual((repo_dir / "README.md").read_text(encoding="utf-8"), before_readme)

        # Stale base_commit is rejected
        with self.assertRaises(ProjectConflictError):
            docs.propose_documentation("alice", proj.id, expected_base_commit="0" * 40)

        # External edit conflict detection: because repo README.md still differs from last_generated_sha256,
        # a second preview flags a conflict unless explicitly overridden
        preview2 = docs.preview_documentation("alice", proj.id)
        self.assertTrue(preview2["has_conflicts"])
        with self.assertRaises(ProjectConflictError):
            docs.propose_documentation("alice", proj.id, allow_conflicts=False)

    def test_external_agent_contracts_and_mock_adapters(self) -> None:
        registry = ExternalAgentRegistry()
        commit_sha = "a" * 40
        contract = ExternalAgentTaskContract(
            task_id="task-001",
            project_id="proj-001",
            workspace_id=self.ws_a.id,
            repository_id="repo-001",
            base_commit=commit_sha,
            objective="Generate unit tests for parser",
            project_context={"untrusted_data": True, "summary": "Sample"},
            allowed_operations=(
                CodingCapability.READ_REPOSITORY_METADATA,
                CodingCapability.PROPOSE_CODE_MODIFICATIONS,
            ),
            expected_deliverables=("tests/test_parser.py",),
            acceptance_criteria=("Unit tests pass",),
            budget=ExternalAgentBudget(timeout_seconds=120, max_tokens=8192, max_steps=10),
        )

        # Register mock adapters for all target provider kinds
        for kind, name in (
            (ExternalAgentProviderKind.LOCAL_QWEN, "qwen-local-mock"),
            (ExternalAgentProviderKind.LOCAL_BONSAI, "bonsai-local-mock"),
            (ExternalAgentProviderKind.T3_CODE, "t3-code-mock"),
            (ExternalAgentProviderKind.CODEX, "codex-mock"),
            (ExternalAgentProviderKind.GEMINI_COMPATIBLE, "gemini-mock"),
            (ExternalAgentProviderKind.OPENCODE, "opencode-mock"),
        ):
            adapter = MockExternalAgentAdapter(
                kind, name,
                artifacts=(ExternalAgentArtifact("patch", "tests/test_parser.py", "b" * 64, 512, "Test patch"),),
                verification_evidence=(ExternalAgentVerificationEvidence("unittest", "python -m unittest", True, "5/5 passed", "2026-12-02T00:00:00Z"),),
            )
            registry.register(adapter)
            session = registry.dispatch(name, contract)
            self.assertFalse(session.is_live)
            self.assertEqual(session.state, ExternalAgentSessionState.COMPLETED)
            events = adapter.poll_progress(session.session_id)
            self.assertGreaterEqual(len(events), 2)
            res = adapter.get_result(session.session_id)
            self.assertFalse(res.is_live)
            self.assertEqual(res.status, ExternalAgentSessionState.COMPLETED)
            self.assertEqual(len(res.artifacts), 1)
            self.assertEqual(len(res.verification_evidence), 1)

        # Disallowed non-grantable capability (e.g. PUSH_BRANCH / MERGE_OR_DEPLOY) is rejected
        bad_contract = ExternalAgentTaskContract(
            task_id="task-bad",
            project_id="proj-001",
            workspace_id=self.ws_a.id,
            repository_id="repo-001",
            base_commit=commit_sha,
            objective="Push branch",
            project_context={},
            allowed_operations=(CodingCapability.PUSH_BRANCH,),
            expected_deliverables=("branch",),
            acceptance_criteria=("pushed",),
        )
        with self.assertRaises(CodingAuthorizationDenied):
            registry.dispatch("t3-code-mock", bad_contract)

        # Timeout, failure, and cancellation modes
        timeout_adapter = MockExternalAgentAdapter(ExternalAgentProviderKind.T3_CODE, "t3-timeout", mode="timeout")
        registry.register(timeout_adapter)
        ts = registry.dispatch("t3-timeout", contract)
        self.assertEqual(ts.state, ExternalAgentSessionState.TIMED_OUT)
        self.assertEqual(timeout_adapter.get_result(ts.session_id).failure.code, "timeout")

        fail_adapter = MockExternalAgentAdapter(ExternalAgentProviderKind.CODEX, "codex-fail", mode="failure")
        registry.register(fail_adapter)
        fs = registry.dispatch("codex-fail", contract)
        self.assertEqual(fs.state, ExternalAgentSessionState.FAILED)

        cancel_adapter = MockExternalAgentAdapter(ExternalAgentProviderKind.OPENCODE, "opencode-cancel")
        s_created = cancel_adapter.create_session(contract)
        s_cancelled = cancel_adapter.cancel_session(s_created.session_id, reason="owner_stopped")
        self.assertEqual(s_cancelled.state, ExternalAgentSessionState.CANCELLED)

    def test_verification_freshness_provenance_staleness_and_multi_criteria(self) -> None:
        proj = self.projects.create_project("alice", self.ws_a.id, "Verification Integrity")
        self.projects.add_task(
            "alice", proj.id, "T-001", "Auth module",
            acceptance_criteria=["Unit tests pass", "Security check passes"],
        )
        commit_v1 = "1" * 40
        commit_v2 = "2" * 40
        artifact_v1 = "a" * 64
        artifact_v2 = "b" * 64
        self.projects.update_task("alice", proj.id, "T-001", commit_refs=[commit_v1])

        # 1. Untrusted agent_report claim cannot independently authorize completion
        self.projects.record_task_verification(
            "alice", proj.id, "T-001",
            kind="unit_test", summary="Agent claims all tests passed",
            passed=True, provenance="agent_report", commit_sha=commit_v1,
        )
        with self.assertRaises(ProjectVerificationRequiredError):
            self.projects.update_task("alice", proj.id, "T-001", status="completed")

        # 2. Multi-criteria: satisfying only 1 of 2 criteria cannot authorize completion
        verifier = TrustedExecutionVerifier.issue("ci-runner")
        rev1 = self.projects.list_tasks("alice", proj.id)[0].current_task_revision()
        self.projects.record_trusted_execution_verification(
            verifier, "alice", proj.id, "T-001",
            kind="unit_test", summary="Unit tests ok",
            passed=True, task_revision=rev1,
            acceptance_criteria=["Unit tests pass"],
            commit_sha=commit_v1, artifact_sha256=artifact_v1,
        )
        with self.assertRaises(ProjectVerificationRequiredError):
            self.projects.update_task("alice", proj.id, "T-001", status="completed")

        # 3. Satisfy second criterion -> now valid current verification permits completion
        self.projects.record_task_verification(
            "alice", proj.id, "T-001",
            kind="security_check", summary="Security audit ok",
            passed=True, provenance="human_attestation",
            acceptance_criteria=["Security check passes"],
            commit_sha=commit_v1, artifact_sha256=artifact_v1,
        )
        # Stale artifact digest mismatch cannot authorize completion
        with self.assertRaises(ProjectVerificationRequiredError):
            self.projects.update_task(
                "alice", proj.id, "T-001", status="completed",
                expected_artifact_sha256=artifact_v2,
            )
        # Matching artifact digest succeeds
        completed = self.projects.update_task(
            "alice", proj.id, "T-001", status="completed",
            expected_artifact_sha256=artifact_v1,
        )
        self.assertEqual(completed.status, "completed")
        self.assertTrue(completed.has_passed_verification(expected_artifact_sha256=artifact_v1))

        # 4. Earlier pass followed by subsequent relevant failure invalidates completion
        failed_after = self.projects.record_trusted_execution_verification(
            verifier, "alice", proj.id, "T-001",
            kind="unit_test", summary="Regression detected",
            passed=False, task_revision=rev1,
            acceptance_criteria=["Unit tests pass"],
            commit_sha=commit_v1,
        )
        self.assertEqual(failed_after.status, "in_review")
        self.assertFalse(failed_after.has_passed_verification())
        with self.assertRaises(ProjectVerificationRequiredError):
            self.projects.update_task("alice", proj.id, "T-001", status="completed")

        # 5. Re-pass unit_test -> completes again; then changing commit_refs invalidates completion
        self.projects.record_trusted_execution_verification(
            verifier, "alice", proj.id, "T-001",
            kind="unit_test", summary="Regression fixed",
            passed=True, task_revision=rev1,
            acceptance_criteria=["Unit tests pass"],
            commit_sha=commit_v1,
        )
        recompleted = self.projects.update_task("alice", proj.id, "T-001", status="completed")
        self.assertEqual(recompleted.status, "completed")

        # Updating commit_refs after completion demotes status to in_review (never preserves invalid completion)
        demoted = self.projects.update_task("alice", proj.id, "T-001", commit_refs=[commit_v2])
        self.assertEqual(demoted.status, "in_review")
        self.assertFalse(demoted.has_passed_verification())

        # Recording evidence for stale commit_v1 while task is at commit_v2 cannot authorize completion
        rev2 = demoted.current_task_revision()
        self.projects.record_trusted_execution_verification(
            verifier, "alice", proj.id, "T-001",
            kind="unit_test", summary="Old commit pass",
            passed=True, task_revision=rev2,
            commit_sha=commit_v1,
        )
        with self.assertRaises(ProjectVerificationRequiredError):
            self.projects.update_task("alice", proj.id, "T-001", status="completed")

        # Recording valid verification for commit_v2 succeeds
        self.projects.record_trusted_execution_verification(
            verifier, "alice", proj.id, "T-001",
            kind="unit_test", summary="Commit v2 verified",
            passed=True, task_revision=rev2,
            commit_sha=commit_v2,
        )
        final_done = self.projects.update_task("alice", proj.id, "T-001", status="completed")
        self.assertEqual(final_done.status, "completed")

    def test_legacy_unprovenanced_evidence_fails_closed(self) -> None:
        proj = self.projects.create_project("alice", self.ws_a.id, "Legacy DB Project")
        task = self.projects.add_task("alice", proj.id, "T-001", "Legacy task")
        # Inject legacy v21 evidence row lacking 'provenance' and 'task_revision'
        legacy_json = json.dumps([
            {"kind": "unit_test", "summary": "old pass", "passed": True, "recorded_at": "2026-01-01T00:00:00Z", "recorded_by": "alice"}
        ])
        with self.db._connection() as conn:
            conn.execute(
                "UPDATE project_tasks SET verification_evidence_json=? WHERE id=?",
                (legacy_json, task.id),
            )
            conn.commit()
        reloaded = self.projects.list_tasks("alice", proj.id)[0]
        self.assertFalse(reloaded.has_passed_verification())
        with self.assertRaises(ProjectVerificationRequiredError):
            self.projects.update_task("alice", proj.id, "T-001", status="completed")


if __name__ == "__main__":
    unittest.main()
