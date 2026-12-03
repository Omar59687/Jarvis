"""Automated acceptance tests for M12-B: T3 Code adapter, provider registry, durable delegation,
artifact validation, cancellation, recovery, and trusted verification boundary."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest

from jarvis_core.coding_agents import CodingCapability
from jarvis_core.developer import DeveloperRepositoryService
from jarvis_core.external_agents import (
    ExternalAgentBudget,
    ExternalAgentProviderKind,
    ExternalAgentSessionState,
    ExternalAgentTaskContract,
)
from jarvis_core.external_delegation import (
    ExternalDelegationConflictError,
    ExternalDelegationDisabledError,
    ExternalDelegationError,
    ExternalDelegationService,
    TrustedReconciliationReceipt,
)
from jarvis_core.project_intelligence import (
    ProjectIntelligenceService,
    ProjectVerificationRequiredError,
    TrustedExecutionVerifier,
)
from jarvis_core.storage import AccessDenied, Database, Permission, SCHEMA_VERSION, WorkspaceKind
from jarvis_core.t3_code_adapter import (
    CancellationState,
    CommandOutcome,
    ExternalAdapterError,
    ExternalProviderRegistry,
    OpenCodeAdapterFoundation,
    ProviderAvailabilityStatus,
    ProviderDescriptor,
    T3CodeCliAdapter,
)


def _init_git_repo(repo_dir: Path) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True)
    (repo_dir / "README.md").write_text("# Synthetic Repo\n", encoding="utf-8")
    (repo_dir / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=repo_dir, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()


class T3CodeAdapterContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fake_exe = Path(self._tmp.name) / "t3.exe"
        self.fake_exe.write_bytes(b"MZ")

    def test_cli_construction_option_injection_and_unsupported_version(self) -> None:
        # Reject .cmd, .bat, .ps1 batch/script wrappers unconditionally
        for bad_name in ("t3.cmd", "t3.bat", "t3.ps1", "evil.exe"):
            bad_path = Path(self._tmp.name) / bad_name
            bad_path.write_text("", encoding="utf-8")
            with self.assertRaises(ValueError, msg=f"Should reject {bad_name}"):
                T3CodeCliAdapter(executable_path=bad_path)

        # Native Electron PE launcher validates resources/server.asar installation boundary
        install_dir = Path(self._tmp.name) / "t3code"
        (install_dir / "resources").mkdir(parents=True)
        electron_exe = install_dir / "T3 Code (Beta).exe"
        electron_exe.write_bytes(b"MZ")
        (install_dir / "resources" / "server.asar").write_bytes(b"ASAR")
        pe_adapter = T3CodeCliAdapter(
            executable_path=electron_exe,
            runner=lambda argv, stdin, timeout: CommandOutcome(0, "t3 v0.1.12\n", ""),
        )
        self.assertEqual(pe_adapter.executable_path, electron_exe.resolve())
        self.assertIsNotNone(pe_adapter.entrypoint_path)
        self.assertEqual(pe_adapter.entrypoint_path.name, "bin.mjs")
        # Controlled subprocess env strips unrelated host secrets
        import os
        old_tok = os.environ.get("GH_TOKEN")
        os.environ["GH_TOKEN"] = "ghp_should_never_leak"
        try:
            sub_env = pe_adapter._subprocess_env()
            self.assertNotIn("GH_TOKEN", sub_env)
            self.assertEqual(sub_env.get("ELECTRON_RUN_AS_NODE"), "1")
        finally:
            if old_tok is None:
                os.environ.pop("GH_TOKEN", None)
            else:
                os.environ["GH_TOKEN"] = old_tok
        # Entrypoint escaping server.asar is rejected
        with self.assertRaises(ValueError):
            T3CodeCliAdapter(executable_path=electron_exe, entrypoint_path=install_dir / "evil.mjs")

        # Unsupported version fails closed
        old_adapter = T3CodeCliAdapter(
            executable_path=self.fake_exe,
            runner=lambda argv, stdin, timeout: CommandOutcome(0, "t3 v0.0.9\n", ""),
        )
        info = old_adapter.detect_version()
        self.assertTrue(info["installed"])
        self.assertFalse(info["supported"])
        with self.assertRaises(ExternalAdapterError) as ctx:
            old_adapter.check_version_supported()
        self.assertEqual(ctx.exception.code, "unsupported_version")

        # Valid version + strict argument validation & option injection rejection
        adapter = T3CodeCliAdapter(
            executable_path=self.fake_exe,
            allowed_providers=["codex"],
            allowed_models=["gpt-5"],
            runner=lambda argv, stdin, timeout: CommandOutcome(0, "t3 v0.1.12\n", ""),
        )
        self.assertEqual(adapter.check_version_supported(), (0, 1, 12))
        argv = adapter.build_thread_start_argv(
            project_ref="C:/Synthetic/Repo",
            title="Analyze app.py",
            provider_instance="codex",
            model="gpt-5",
            worktree_ref="a" * 40,
            branch="feature/test-branch",
        )
        # Prompt is delivered via stdin ('-'), never in argv
        self.assertEqual(argv[-1], "-")
        self.assertIn("--json", argv)

        # Option injection rejected
        with self.assertRaises(ValueError):
            adapter.build_thread_start_argv(project_ref="--evil-flag")
        with self.assertRaises(ValueError):
            adapter.build_thread_start_argv(project_ref=".", provider_instance="--inject")
        with self.assertRaises(ValueError):
            adapter.build_thread_start_argv(project_ref=".", branch="-bad-branch")
        # Non-allowlisted provider/model rejected
        with self.assertRaises(ExternalAdapterError):
            adapter.build_thread_start_argv(project_ref=".", provider_instance="unapproved")
        with self.assertRaises(ExternalAdapterError):
            adapter.build_thread_start_argv(project_ref=".", model="fictional-model")

    def test_submission_polling_cancellation_and_failure_classification(self) -> None:
        calls: list[tuple[list[str], str | None]] = []

        def runner(argv: list[str], stdin: str | None, timeout: int) -> CommandOutcome:
            calls.append((argv, stdin))
            if "--version" in argv:
                return CommandOutcome(0, "t3 v0.1.12\n", "")
            if "thread" in argv and "start" in argv:
                return CommandOutcome(0, json.dumps({"threadId": "thr-abc123"}), "")
            if "thread" in argv and "show" in argv:
                return CommandOutcome(0, json.dumps({"status": "completed", "summary": "Analysis done"}), "")
            if "workflow" in argv and "start" in argv:
                return CommandOutcome(0, json.dumps({"runId": "wf-run-001"}), "")
            if "workflow" in argv and "cancel" in argv:
                return CommandOutcome(0, json.dumps({"ok": True}), "")
            if "workflow" in argv and "show" in argv:
                return CommandOutcome(0, json.dumps({"status": "cancelled"}), "")
            return CommandOutcome(1, "", "unexpected command")

        adapter = T3CodeCliAdapter(executable_path=self.fake_exe, runner=runner)
        contract = ExternalAgentTaskContract(
            task_id="t1", project_id="p1", workspace_id="w1", repository_id="r1",
            base_commit="a" * 40, objective="Analyze parser",
            project_context={"untrusted_data": True},
            allowed_operations=(CodingCapability.READ_REPOSITORY_METADATA,),
            expected_deliverables=("report.json",),
            acceptance_criteria=("Report generated",),
            budget=ExternalAgentBudget(timeout_seconds=60),
            metadata={"t3_mode": "thread", "t3_project_ref": "."},
        )
        s = adapter.create_session(contract)
        submitted = adapter.submit_task(s.session_id, contract)
        self.assertEqual(submitted.state, ExternalAgentSessionState.RUNNING)
        self.assertEqual(submitted.external_session_id, "thr-abc123")
        # Verify prompt was passed via stdin, not CLI argv
        start_call = next(c for c in calls if "start" in c[0])
        self.assertIsNotNone(start_call[1])
        self.assertIn("Analyze parser", start_call[1] or "")

        # Poll progress transitions to completed
        events = adapter.poll_progress(s.session_id)
        self.assertEqual(events[-1].phase, "completed")
        self.assertEqual(adapter.get_result(s.session_id).summary, "Analysis done")

        # Thread cancellation is honestly UNCONFIRMED (t3 v0.1.12 lacks thread cancel CLI)
        c_state, _ = adapter.cancel_remote("thr-abc123", mode="thread", reason="stop")
        self.assertEqual(c_state, CancellationState.UNCONFIRMED)

        # Workflow cancellation IS independently confirmed via `t3 workflow show --json`
        wf_state, _ = adapter.cancel_remote("wf-run-001", mode="workflow", reason="stop")
        self.assertEqual(wf_state, CancellationState.CONFIRMED)

        # Malformed JSON, timeout, quota exhaustion, and auth failure handling
        for label, outcome, expected_code in (
            ("invalid_json", CommandOutcome(0, "not-json{", ""), "invalid_json"),
            ("missing_id", CommandOutcome(0, json.dumps({"ok": True}), ""), "missing_session_id"),
            ("timeout", CommandOutcome(-1, "", "", timed_out=True), "timeout"),
            ("quota", CommandOutcome(1, "", "429 rate limit exceeded"), "quota_exhausted"),
            ("auth", CommandOutcome(1, "", "401 Unauthorized login required"), "auth_failure"),
        ):
            def make_runner(out: CommandOutcome):
                def _r(argv, stdin, timeout):
                    if "--version" in argv:
                        return CommandOutcome(0, "t3 v0.1.12\n", "")
                    return out
                return _r

            err_adapter = T3CodeCliAdapter(executable_path=self.fake_exe, runner=make_runner(outcome))
            es = err_adapter.create_session(contract)
            res_s = err_adapter.submit_task(es.session_id, contract)
            self.assertIn(res_s.state, {ExternalAgentSessionState.FAILED, ExternalAgentSessionState.TIMED_OUT}, label)
            self.assertEqual(err_adapter.get_result(es.session_id).failure.code, expected_code, label)

    def test_opencode_foundation_is_honestly_non_live(self) -> None:
        fake_oc = Path(self._tmp.name) / "opencode.exe"
        fake_oc.write_bytes(b"MZ")
        oc = OpenCodeAdapterFoundation(
            executable_path=fake_oc,
            runner=lambda argv, stdin, timeout: CommandOutcome(0, "opencode v2.3.0\n", ""),
        )
        info = oc.detect_status()
        self.assertFalse(info["is_live"])
        self.assertEqual(info["version"], "2.3.0")
        self.assertEqual(info["status"], ProviderAvailabilityStatus.INSTALLED.value)


class ExternalDelegationServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.db_path = self.root / "jarvis.sqlite3"
        self.db = Database(self.db_path)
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

        self.projects = ProjectIntelligenceService(self.db)
        self.proj = self.projects.create_project(
            "alice", self.ws_a.id, "Synthetic Project",
            repository_id=self.repo.id, goals=["Analyze code safely"],
        )
        self.task = self.projects.add_task(
            "alice", self.proj.id, "T-001", "Analyze app.py",
            acceptance_criteria=["Report produced"],
        )

        self.fake_exe = self.root / "t3.exe"
        self.fake_exe.write_bytes(b"MZ")

        def ok_runner(argv, stdin, timeout):
            if "--version" in argv:
                return CommandOutcome(0, "t3 v0.1.12\n", "")
            if "thread" in argv and "start" in argv:
                return CommandOutcome(0, json.dumps({"threadId": "thr-live-001"}), "")
            if "thread" in argv and "show" in argv:
                return CommandOutcome(0, json.dumps({"status": "completed", "summary": "Found add(a, b)"}), "")
            return CommandOutcome(0, json.dumps({"ok": True}), "")

        self.adapter = T3CodeCliAdapter(executable_path=self.fake_exe, runner=ok_runner)
        self.registry = ExternalProviderRegistry()
        self.registry.register(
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
            adapter=self.adapter,
        )

    def _authorized_session(self, svc: ExternalDelegationService, key: str):
        session = svc.prepare_delegation(
            "alice", self.ws_a.id, self.proj.id, "T-001", "t3-code",
            idempotency_key=key, model="gpt-5", allowed_paths=["app.py"],
        )
        return svc.authorize_delegation(
            "alice", session.id, expected_contract_sha256=session.contract_sha256,
            confirmed=True, allow_billable_confirmed=True,
        )

    def test_unknown_submission_cancellation_race_and_repeated_quarantine(self) -> None:
        svc = ExternalDelegationService(
            self.db, projects=self.projects, repositories=self.dev, registry=self.registry,
            live_external_agents_enabled=True,
        )
        svc.configure_provider("alice", self.ws_a.id, "t3-code", enabled=True, allow_billable=True, preferred_model="gpt-5")

        # Hold the mocked provider response after its submission starts; cancel
        # while there is no returned remote ID, then let the response arrive.
        entered_submit = threading.Event()
        release_submit = threading.Event()

        def blocked_runner(argv, stdin_text, timeout):
            if "--version" in argv:
                return CommandOutcome(0, "t3 v0.1.12\n", "")
            if "thread" in argv and "start" in argv:
                entered_submit.set()
                if not release_submit.wait(5):
                    return CommandOutcome(1, "", "synthetic timeout")
                return CommandOutcome(0, json.dumps({"threadId": "thr-race-001"}), "")
            if "thread" in argv and "show" in argv:
                return CommandOutcome(0, json.dumps({"status": "running"}), "")
            return CommandOutcome(0, "{}", "")

        self.adapter._custom_runner = blocked_runner
        raced = self._authorized_session(svc, "idem-cancel-submit-race")
        result: list[object] = []
        errors: list[BaseException] = []

        def submit():
            try:
                result.append(svc.start_session("alice", raced.id))
            except BaseException as exc:
                errors.append(exc)

        worker = threading.Thread(target=submit)
        worker.start()
        self.assertTrue(entered_submit.wait(3), "mocked submission did not reach provider call")
        during_submit = svc.cancel_session("alice", raced.id)
        self.assertEqual(during_submit.state, "quarantined")
        self.assertEqual(svc.cancel_session("alice", raced.id).state, "quarantined")
        release_submit.set()
        worker.join(5)
        self.assertFalse(worker.is_alive(), "mocked submission thread did not finish")
        self.assertFalse(errors, errors)
        after_race = svc.get_session("alice", raced.id)
        self.assertEqual(after_race.state, "quarantined")
        self.assertEqual(after_race.external_session_id, "thr-race-001")

        # Once submission may have started, a missing remote ID is not proof
        # that no provider run exists. Repeated cancellation cannot release it.
        unknown = self._authorized_session(svc, "idem-cancel-unknown-id")
        with self.db._connection() as conn:
            conn.execute("UPDATE external_agent_sessions SET state='submitting' WHERE id=?", (unknown.id,))
            conn.commit()
        quarantined = svc.cancel_session("alice", unknown.id)
        self.assertEqual(quarantined.state, "quarantined")
        self.assertEqual(quarantined.cancellation_state, "unconfirmed")
        repeated = svc.cancel_session("alice", unknown.id, reason="retry")
        self.assertEqual(repeated.state, "quarantined")
        self.assertEqual(repeated.cancellation_state, "unconfirmed")

    def test_restart_quarantines_active_sessions_but_interrupts_expired_unsent_auth(self) -> None:
        svc = ExternalDelegationService(
            self.db, projects=self.projects, repositories=self.dev, registry=self.registry,
            live_external_agents_enabled=True,
        )
        svc.configure_provider("alice", self.ws_a.id, "t3-code", enabled=True, allow_billable=True, preferred_model="gpt-5")
        running = self._authorized_session(svc, "idem-restart-running")
        waiting = self._authorized_session(svc, "idem-restart-waiting")
        expired = self._authorized_session(svc, "idem-restart-expired-auth")
        with self.db._connection() as conn:
            conn.execute("UPDATE external_agent_sessions SET state='running' WHERE id=?", (running.id,))
            conn.execute("UPDATE external_agent_sessions SET state='waiting_for_provider' WHERE id=?", (waiting.id,))
            conn.execute(
                "UPDATE external_agent_sessions SET authorization_expires_at='2000-01-01T00:00:00Z' WHERE id=?",
                (expired.id,),
            )
            conn.commit()
        recovered = svc.recover_after_restart()
        self.assertEqual(set(recovered), {running.id, waiting.id, expired.id})
        self.assertEqual(svc.get_session("alice", running.id).state, "quarantined")
        self.assertEqual(svc.get_session("alice", waiting.id).state, "quarantined")
        self.assertEqual(svc.get_session("alice", expired.id).state, "interrupted")

    def test_schema_v22_opt_in_authorization_idempotency_and_no_auto_completion(self) -> None:
        self.assertEqual(self.db.current_version, SCHEMA_VERSION)
        # Default-off service blocks live start (opt-in required)
        disabled_svc = ExternalDelegationService(
            self.db, projects=self.projects, repositories=self.dev, registry=self.registry,
            live_external_agents_enabled=False,
        )
        disabled_svc.configure_provider("alice", self.ws_a.id, "t3-code", enabled=True, allow_billable=True, preferred_model="gpt-5")
        s0 = disabled_svc.prepare_delegation(
            "alice", self.ws_a.id, self.proj.id, "T-001", "t3-code",
            idempotency_key="idem-disabled-1", model="gpt-5", allowed_paths=["app.py"],
        )
        # Unknown cost must be None, never 0.0
        self.assertIsNone(s0.disclosure["estimated_cost_usd"])
        # Forbidden holdout path disclosure rejected
        with self.assertRaises(AccessDenied):
            disabled_svc.prepare_delegation(
                "alice", self.ws_a.id, self.proj.id, "T-001", "t3-code",
                idempotency_key="idem-holdout", allowed_paths=["eval/holdouts/secret.json"],
            )
        # Mutating mode blocked without verified sandbox
        with self.assertRaises(ExternalDelegationDisabledError):
            disabled_svc.prepare_delegation(
                "alice", self.ws_a.id, self.proj.id, "T-001", "t3-code",
                idempotency_key="idem-mut", execution_mode="isolated_implementation",
            )
        # Billable approval required
        with self.assertRaises(AccessDenied):
            disabled_svc.authorize_delegation(
                "alice", s0.id, expected_contract_sha256=s0.contract_sha256,
                confirmed=True, allow_billable_confirmed=False,
            )
        # Wrong contract digest rejected
        with self.assertRaises(ExternalDelegationConflictError):
            disabled_svc.authorize_delegation(
                "alice", s0.id, expected_contract_sha256="0" * 64,
                confirmed=True, allow_billable_confirmed=True,
            )
        auth_s0 = disabled_svc.authorize_delegation(
            "alice", s0.id, expected_contract_sha256=s0.contract_sha256,
            confirmed=True, allow_billable_confirmed=True,
        )
        with self.assertRaises(ExternalDelegationDisabledError):
            disabled_svc.start_session("alice", auth_s0.id)

        # Enabled service runs authorized read-only session
        svc = ExternalDelegationService(
            self.db, projects=self.projects, repositories=self.dev, registry=self.registry,
            live_external_agents_enabled=True,
        )
        # Idempotent replay returns same session; conflicting replay raises conflict
        replay = svc.prepare_delegation(
            "alice", self.ws_a.id, self.proj.id, "T-001", "t3-code",
            idempotency_key="idem-disabled-1", model="gpt-5", allowed_paths=["app.py"],
        )
        self.assertEqual(replay.id, s0.id)
        with self.assertRaises(ExternalDelegationConflictError):
            svc.prepare_delegation(
                "alice", self.ws_a.id, self.proj.id, "T-001", "t3-code",
                idempotency_key="idem-disabled-1", model="gpt-5", allowed_paths=["README.md"],
            )

        started = svc.start_session("alice", auth_s0.id)
        self.assertEqual(started.state, "awaiting_verification")
        self.assertEqual(started.external_session_id, "thr-live-001")

        # Project task MUST NOT be marked completed automatically from external agent report!
        task_after = self.projects.list_tasks("alice", self.proj.id)[0]
        self.assertEqual(task_after.status, "todo")
        self.assertFalse(task_after.has_passed_verification())
        with self.assertRaises(ProjectVerificationRequiredError):
            self.projects.update_task("alice", self.proj.id, "T-001", status="completed")

        # Cross-workspace & cross-principal access denied
        with self.assertRaises(AccessDenied):
            svc.get_session("bob", started.id)

        # Forged TrustedExecutionVerifier rejected
        fake_verifier = TrustedExecutionVerifier("forged", _token="wrong-secret")
        with self.assertRaises(AccessDenied):
            self.projects.record_trusted_execution_verification(
                fake_verifier, "alice", self.proj.id, "T-001",
                kind="ci", summary="forged", passed=True, task_revision=task_after.current_task_revision(),
            )

    def test_artifact_validation_cancellation_quarantine_and_restart_recovery(self) -> None:
        svc = ExternalDelegationService(
            self.db, projects=self.projects, repositories=self.dev, registry=self.registry,
            live_external_agents_enabled=True,
        )
        svc.configure_provider("alice", self.ws_a.id, "t3-code", enabled=True, allow_billable=True, preferred_model="gpt-5")
        s = svc.prepare_delegation(
            "alice", self.ws_a.id, self.proj.id, "T-001", "t3-code",
            idempotency_key="idem-art-1", model="gpt-5", allowed_paths=["app.py"],
        )
        s = svc.authorize_delegation(
            "alice", s.id, expected_contract_sha256=s.contract_sha256,
            confirmed=True, allow_billable_confirmed=True,
        )
        s = svc.start_session("alice", s.id)

        # Valid artifact passes & records SHA-256
        content = "def add(a, b):\n    return a + b\n"
        sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
        s = svc.validate_and_record_artifacts("alice", s.id, [{"relative_path": "app.py", "content": content, "content_sha256": sha}])
        self.assertEqual(len(s.artifacts), 1)
        self.assertEqual(s.artifacts[0]["content_sha256"], sha)

        # Path traversal, out-of-scope file, mismatched digest, binary, and secret material all rejected
        with self.assertRaises(ValueError):
            svc.validate_and_record_artifacts("alice", s.id, [{"relative_path": "../outside.py", "content": "x"}])
        with self.assertRaises(AccessDenied):
            svc.validate_and_record_artifacts("alice", s.id, [{"relative_path": "README.md", "content": "x"}])
        with self.assertRaises(ExternalDelegationConflictError):
            svc.validate_and_record_artifacts("alice", s.id, [{"relative_path": "app.py", "content": content, "content_sha256": "0" * 64}])
        with self.assertRaises(ExternalDelegationError):
            svc.validate_and_record_artifacts("alice", s.id, [{"relative_path": "app.py", "content": "abc\x00def"}])
        with self.assertRaises(AccessDenied):
            svc.validate_and_record_artifacts("alice", s.id, [{"relative_path": "app.py", "content": "api_key = sk-1234567890abcdef1234567890"}])

        # Unconfirmed cancellation in thread mode -> quarantined (blocks artifacts AND new live submissions!)
        with self.db._connection() as conn:
            conn.execute("UPDATE external_agent_sessions SET state='running' WHERE id=?", (s.id,))
            conn.commit()
        cancelled = svc.cancel_session("alice", s.id, reason="stop_now")
        self.assertEqual(cancelled.state, "quarantined")
        self.assertEqual(cancelled.cancellation_state, "unconfirmed")
        with self.assertRaises(ExternalDelegationConflictError):
            svc.validate_and_record_artifacts("alice", s.id, [{"relative_path": "app.py", "content": content}])

        # While quarantined, a new authorized session CANNOT start (concurrency slot held!)
        s_blocked = svc.prepare_delegation(
            "alice", self.ws_a.id, self.proj.id, "T-001", "t3-code",
            idempotency_key="idem-blocked-by-quarantine", model="gpt-5", allowed_paths=["app.py"],
        )
        s_blocked = svc.authorize_delegation(
            "alice", s_blocked.id, expected_contract_sha256=s_blocked.contract_sha256,
            confirmed=True, allow_billable_confirmed=True,
        )
        with self.assertRaises(ExternalDelegationConflictError):
            svc.start_session("alice", s_blocked.id)

        # Bare confirmation or forged receipt MUST fail!
        with self.assertRaises(AccessDenied):
            svc.reconcile_quarantined_session(
                "alice", s.id, resolution_note="Just trust me", confirmed=True,
            )
        forged_receipt = TrustedReconciliationReceipt(
            session_id=s.id,
            external_session_id=s.external_session_id,
            local_execution_kind="provider_managed",
            local_container_terminated=None,
            container_cleanup_verified=None,
            remote_execution_stopped=True,
            evidence_source="provider_workflow_show_cancelled",
            observed_at="2026-12-03T00:00:00Z",
            _signature="0" * 64,
        )
        with self.assertRaises(AccessDenied):
            svc.reconcile_quarantined_session(
                "alice", s.id, resolution_note="Forged", confirmed=True, receipt=forged_receipt,
            )
        # Authentic receipt with remote_execution_stopped=False MUST still retain quarantine!
        incomplete_receipt = TrustedReconciliationReceipt.issue(
            session_id=s.id,
            external_session_id=s.external_session_id,
            local_execution_kind="provider_managed",
            local_container_terminated=None,
            container_cleanup_verified=None,
            remote_execution_stopped=False,
            evidence_source="docker_inspect_and_provider_confirmed",
        )
        with self.assertRaises(ExternalDelegationConflictError):
            svc.reconcile_quarantined_session(
                "alice", s.id, resolution_note="Local stopped only", confirmed=True, receipt=incomplete_receipt,
            )
        with self.assertRaises(ValueError):
            TrustedReconciliationReceipt.issue(
                session_id=s.id,
                external_session_id=s.external_session_id,
                local_execution_kind="provider_managed",
                local_container_terminated=True,
                container_cleanup_verified=True,
                remote_execution_stopped=True,
                evidence_source="provider_workflow_show_cancelled",
            )
        # Server-side active verification for thread-mode session retains quarantine (unverifiable)
        with self.assertRaises(ExternalDelegationConflictError):
            svc.verify_and_reconcile_quarantined_session(
                "alice", s.id, resolution_note="Try server verify", confirmed=True,
            )

        # Authentic trusted receipt confirming BOTH local & remote stop -> releases concurrency slot
        authentic_receipt = TrustedReconciliationReceipt.issue(
            session_id=s.id,
            external_session_id=s.external_session_id,
            local_execution_kind="provider_managed",
            local_container_terminated=None,
            container_cleanup_verified=None,
            remote_execution_stopped=True,
            evidence_source="provider_workflow_show_cancelled",
        )
        reconciled = svc.reconcile_quarantined_session(
            "alice", s.id, resolution_note="Confirmed remote process stopped", confirmed=True,
            receipt=authentic_receipt,
        )
        self.assertEqual(reconciled.state, "interrupted")
        self.assertEqual(reconciled.verification_state, "rejected")
        # Now s_blocked can start cleanly
        started_after_reconcile = svc.start_session("alice", s_blocked.id)
        self.assertEqual(started_after_reconcile.state, "awaiting_verification")

        # Restart recovery reconciles running/submitting/expired sessions without auto-resuming
        s2 = svc.prepare_delegation(
            "alice", self.ws_a.id, self.proj.id, "T-001", "t3-code",
            idempotency_key="idem-restart-1", model="gpt-5", allowed_paths=["app.py"],
        )
        with self.db._connection() as conn:
            conn.execute("UPDATE external_agent_sessions SET state='submitting' WHERE id=?", (s2.id,))
            conn.commit()
        recovered = svc.recover_after_restart()
        self.assertIn(s2.id, recovered)
        self.assertEqual(svc.get_session("alice", s2.id).state, "quarantined")

        # Conversational delegation proposal recommends eligible task without granting authority
        proposal = svc.propose_next_delegation("alice", self.ws_a.id, self.proj.id, preferred_provider="t3-code")
        self.assertTrue(proposal["proposal_only"])
        self.assertTrue(proposal["requires_explicit_authorization"])
        self.assertEqual(proposal["eligible_task"]["task_key"], "T-001")


if __name__ == "__main__":
    unittest.main()
