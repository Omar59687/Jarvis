"""Focused M13-C2 offline TDD test suite.

Covers all 9 mandatory refinements with deterministic providers and mocked Docker
boundaries (zero Docker startup, zero model loading, zero eval holdout access).
"""
from __future__ import annotations

from dataclasses import replace
import ast
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import patch

from jarvis_core.coding_agents import (
    AgentChange,
    AgentTaskInput,
    CodingCapability,
    CodingCapabilityPolicy,
    CodingTaskService,
    IndexedSourceInput,
)
from jarvis_core.developer import DeveloperRepositoryService
from jarvis_core.docker_execution import (
    PINNED_PYTHON_IMAGE,
    RestrictedDockerBackend,
    _validate_snapshot,
)
from jarvis_core.engineering_jobs import EngineeringJobService, _source_set_digest
from jarvis_core.engineering_runtime import (
    ArtifactEntry,
    AuthorizationReplayStore,
    EngineeringRuntimeError,
    EngineeringSupervisor,
    ExecutionAuthorization,
    ExecutionResult,
    FakeExecutionBackend,
    PythonCommand,
    PythonCommandRequest,
    ResourceLimits,
    _authorization_digest,
    _source_snapshot_digest,
    authorize_execution,
)
from jarvis_core.intent_tool_dispatcher import IntentToolDispatcher
from jarvis_core.mission_planning import MissionPlanningConfig, MissionPlanningService
from jarvis_core.model_lifecycle import ModelLifecycleCoordinator, ResourceSnapshot
from jarvis_core.model_provider import GenerationResult
from jarvis_core.personal_assistant import PersonalAssistantService
from jarvis_core.personal_files import ApprovedFolderMutationAdapter
from jarvis_core.project_intelligence import ProjectIntelligenceService
from jarvis_core.python_engineering import (
    ENGINEERING_FAILURE_ANALYSIS_RESPONSE_FORMAT,
    ENGINEERING_PROPOSAL_RESPONSE_FORMAT,
    EngineeringModelError,
    LocalPythonEngineeringAdapter,
)
from jarvis_core.repository_intelligence import RepositoryIntelligenceService
from jarvis_core.storage import Database, Permission, WorkspaceKind
from jarvis_core.workflow_executors import (
    LocalEngineeringStepExecutor,
    build_default_workflow_registry,
)
from jarvis_core.workflow_supervisor import (
    LogicalAgentScheduler,
    WorkflowError,
    WorkflowStepSpec,
    WorkflowSupervisor,
)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _source(path: str, content: str) -> IndexedSourceInput:
    return IndexedSourceInput(relative_path=path, content_sha256=_sha(content), content=content)


class _RecordingProvider:
    timeout = 30.0

    def __init__(self, responses: list[str] | None = None, *, accept_response_format: bool = True) -> None:
        self.responses = list(responses or [])
        self.calls: list[dict[str, object]] = []
        self._accept_rf = accept_response_format

    def generate(self, prompt: str, model: str, **kwargs: object) -> GenerationResult:
        if not self._accept_rf and "response_format" in kwargs:
            raise TypeError("unexpected keyword argument 'response_format'")
        self.calls.append({"prompt": prompt, "model": model, "kwargs": dict(kwargs)})
        if not self.responses:
            raise AssertionError("No scripted provider responses remaining")
        return GenerationResult(text=self.responses.pop(0), model=model, done=True)


def _ledger_task(
    *,
    writable_paths: tuple[str, ...] = ("ledger_kit/ledger.py",),
    creatable_paths: tuple[str, ...] = ("ledger_kit/fx.py",),
    read_only_context_paths: tuple[str, ...] = ("ledger_kit/models.py", "ledger_kit/__init__.py"),
    include_verification: bool = True,
) -> AgentTaskInput:
    models_src = _source(
        "ledger_kit/models.py",
        "from dataclasses import dataclass\nfrom decimal import Decimal\n\n"
        "@dataclass(frozen=True)\nclass Money:\n    amount: Decimal\n    currency: str\n",
    )
    init_src = _source("ledger_kit/__init__.py", '"""ledger_kit"""\n')
    ledger_src = _source(
        "ledger_kit/ledger.py",
        "from decimal import Decimal\nfrom .models import Money\n\n"
        "class Ledger:\n    def balance(self) -> Money:\n        return Money(Decimal('0'), 'USD')\n",
    )
    verif_src = _source(
        "tests/test_ledger.py",
        "import unittest\nclass LedgerTests(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n",
    )
    return AgentTaskInput(
        task_id="task-fx-1",
        workspace_id="ws-1",
        repository_id="repo-1",
        base_commit="a" * 40,
        request_text="Add currency conversion in ledger_kit/fx.py and ledger_kit/ledger.py.",
        capability_manifest={"capabilities": ["propose_edit"]},
        indexed_sources=(init_src, ledger_src, models_src),
        timeout_seconds=60,
        max_files=5,
        max_file_bytes=65_536,
        max_diff_bytes=131_072,
        writable_paths=writable_paths,
        verification_sources=(verif_src,) if include_verification else (),
        creatable_paths=creatable_paths,
        read_only_context_paths=read_only_context_paths,
    )


class ScopeAndStructuredProposalTests(unittest.TestCase):
    def test_snapshot_and_authorization_digests_bind_extended_scopes_and_preserve_legacy(self) -> None:
        legacy_task = AgentTaskInput(
            task_id="t-legacy",
            workspace_id="ws-1",
            repository_id="repo-1",
            base_commit="a" * 40,
            request_text="Fix bug",
            capability_manifest={"capabilities": ["propose_edit"]},
            indexed_sources=(_source("src/app.py", "x = 1\n"),),
            timeout_seconds=60,
            max_files=2,
            max_file_bytes=65_536,
            max_diff_bytes=131_072,
            writable_paths=("src/app.py",),
            verification_sources=(),
        )
        # Exact legacy digest format when creatable_paths & read_only_context_paths are empty
        expected_legacy = hashlib.sha256(json.dumps({
            "sources": [("src/app.py", _sha("x = 1\n"))],
            "writable_paths": ["src/app.py"],
            "verification_paths": [],
        }, separators=(",", ":")).encode("utf-8")).hexdigest()
        self.assertEqual(_source_snapshot_digest(legacy_task), expected_legacy)

        # Adding creatable_paths changes the digest so old approvals cannot grant file creation
        extended_task = _ledger_task()
        no_create_task = _ledger_task(creatable_paths=())
        self.assertNotEqual(_source_snapshot_digest(extended_task), _source_snapshot_digest(no_create_task))

        # implement_before_test=True changes authorization digest vs legacy default False
        cmds = (PythonCommandRequest(PythonCommand.UNITTEST),)
        d_legacy = _authorization_digest(
            "t1", "alice", "ws", "repo", "a" * 40, "b" * 64, "c" * 64, "d" * 64, cmds, 100.0
        )
        d_impl = _authorization_digest(
            "t1", "alice", "ws", "repo", "a" * 40, "b" * 64, "c" * 64, "d" * 64, cmds, 100.0,
            implement_before_test=True,
        )
        self.assertNotEqual(d_legacy, d_impl)

    def test_propose_supports_creatable_paths_structured_schema_and_bionic_fallback(self) -> None:
        valid_proposal = json.dumps({
            "analysis": "Create fx.py and update ledger.py while keeping models.py read-only.",
            "changes": [
                {"path": "ledger_kit/fx.py", "content": "from decimal import Decimal\ndef convert(a: Decimal, r: Decimal) -> Decimal:\n    return a * r\n"},
                {"path": "ledger_kit/ledger.py", "content": "from .fx import convert\n"},
            ],
            "evidence_paths": ["ledger_kit/ledger.py", "ledger_kit/models.py"],
        })
        # 1. Grammar-capable provider receives ENGINEERING_PROPOSAL_RESPONSE_FORMAT
        provider = _RecordingProvider([valid_proposal], accept_response_format=True)
        adapter = LocalPythonEngineeringAdapter(provider, model="qwen3.5-4b", context_window_tokens=8192)
        task = _ledger_task()
        proposal = adapter.propose(task, Event(), failure_context="Previous run failed: NameError")
        self.assertEqual([c.relative_path for c in proposal.changes], ["ledger_kit/fx.py", "ledger_kit/ledger.py"])
        self.assertEqual(provider.calls[0]["kwargs"]["response_format"], ENGINEERING_PROPOSAL_RESPONSE_FORMAT)
        self.assertIn("Previous run failed: NameError", str(provider.calls[0]["prompt"]))

        # 2. Bionic-style provider (rejects response_format) falls back cleanly with inline schema
        bionic_provider = _RecordingProvider([valid_proposal], accept_response_format=False)
        bionic_adapter = LocalPythonEngineeringAdapter(bionic_provider, model="qwen3.5-4b", context_window_tokens=8192)
        proposal2 = bionic_adapter.propose(task, Event())
        self.assertEqual(len(proposal2.changes), 2)
        self.assertNotIn("response_format", bionic_provider.calls[0]["kwargs"])

    def test_propose_rejects_read_only_protected_and_case_collision_paths(self) -> None:
        task = _ledger_task()
        bad_targets = [
            "ledger_kit/models.py",       # read-only sibling
            "ledger_kit/MODELS.py",       # Windows case collision with read-only sibling
            "tests/test_ledger.py",       # protected test file
            "ledger_kit/unapproved.py",   # not in writable or creatable
        ]
        for target in bad_targets:
            with self.subTest(target=target):
                raw = json.dumps({
                    "analysis": "Attempt unauthorized write",
                    "changes": [{"path": target, "content": "x = 1\n"}],
                    "evidence_paths": ["ledger_kit/ledger.py"],
                })
                adapter = LocalPythonEngineeringAdapter(_RecordingProvider([raw]), model="qwen3.5-4b")
                with self.assertRaises(EngineeringModelError) as err:
                    adapter.propose(task, Event())
                self.assertEqual(str(err.exception), "change_path_outside_evidence")

    def test_propose_and_analyze_failure_enforce_8192_context_budget_without_silent_truncation(self) -> None:
        # Tight context window that cannot fit task + failure_context -> fail closed, 0 model calls
        provider = _RecordingProvider([])
        adapter = LocalPythonEngineeringAdapter(
            provider, model="qwen3.5-4b", context_window_tokens=2048, reserved_output_tokens=1800, max_output_tokens=1024
        )
        task = _ledger_task()
        with self.assertRaises(EngineeringModelError) as err:
            adapter.propose(task, Event(), failure_context="Failure details " * 80)
        self.assertEqual(str(err.exception), "context_budget_exceeded")
        self.assertEqual(len(provider.calls), 0)

        # analyze_failure passes ENGINEERING_FAILURE_ANALYSIS_RESPONSE_FORMAT on valid budget
        fa_json = json.dumps({
            "analysis": "Missing fx module",
            "repair_objective": "Create ledger_kit/fx.py with Decimal conversion helpers.",
        })
        ok_provider = _RecordingProvider([fa_json], accept_response_format=True)
        ok_adapter = LocalPythonEngineeringAdapter(ok_provider, model="qwen3.5-4b", context_window_tokens=8192)
        analysis = ok_adapter.analyze_failure(task, "ImportError: no module named fx", Event())
        self.assertEqual(analysis, "Missing fx module")
        self.assertEqual(ok_provider.calls[0]["kwargs"]["response_format"], ENGINEERING_FAILURE_ANALYSIS_RESPONSE_FORMAT)


class MockedDockerIsolationTests(unittest.TestCase):
    def test_validate_snapshot_enforces_read_only_writable_and_creatable_scopes(self) -> None:
        task = _ledger_task()
        archive = _validate_snapshot(task)
        self.assertIsInstance(archive, bytes)

        # Unclassified non-writable source rejected
        bad_unclassified = _ledger_task(read_only_context_paths=("ledger_kit/__init__.py",))
        with self.assertRaises(EngineeringRuntimeError) as err:
            _validate_snapshot(bad_unclassified)
        self.assertEqual(str(err.exception), "unclassified_read_only_snapshot_asset")

        # Protected path in creatable_paths rejected
        bad_protected = _ledger_task(creatable_paths=("tests/test_new.py",))
        with self.assertRaises(EngineeringRuntimeError) as err:
            _validate_snapshot(bad_protected)
        self.assertEqual(str(err.exception), "verification_asset_write_scope_rejected")

        # Existing path (or Windows case-collision) in creatable_paths rejected
        for existing in ("ledger_kit/models.py", "ledger_kit/MODELS.py"):
            bad_exists = _ledger_task(creatable_paths=(existing,))
            with self.assertRaises(EngineeringRuntimeError) as err:
                _validate_snapshot(bad_exists)
            self.assertEqual(str(err.exception), "creatable_scope_invalid")

        # Overlap between read_only and writable rejected
        bad_overlap = _ledger_task(
            writable_paths=("ledger_kit/ledger.py", "ledger_kit/models.py"),
            read_only_context_paths=("ledger_kit/models.py", "ledger_kit/__init__.py"),
        )
        with self.assertRaises(EngineeringRuntimeError) as err:
            _validate_snapshot(bad_overlap)
        self.assertEqual(str(err.exception), "scope_overlap")

    def test_mocked_docker_stages_readonly_siblings_allows_creatable_and_rebuilds_immutable_verification_code(self) -> None:
        task = _ledger_task()
        backend = RestrictedDockerBackend(PINNED_PYTHON_IMAGE, enabled=True)
        cli_calls: list[tuple[list[str], bytes | None]] = []

        from jarvis_core.docker_execution import DockerContainmentReport
        fake_report = DockerContainmentReport(
            container_id="a" * 64,
            image_digest=PINNED_PYTHON_IMAGE,
            uid=65532,
            network_mode="none",
            read_only_root=True,
            cap_drop=("ALL",),
            no_new_privileges=True,
            bind_mounts=(),
            memory_limit=512 * 1024 * 1024,
            cpu_quota=100_000,
            pids_limit=32,
            writable_tmpfs_bytes=64 * 1024 * 1024,
        )

        def fake_cli(args: list[str], *, timeout: float = 20, input_bytes: bytes | None = None, output_limit: int = 4096) -> bytes:
            cli_calls.append((list(args), input_bytes))
            if args[:1] == ["create"]:
                return ("a" * 64 + "\n").encode()
            return b""

        with patch.object(backend, "_cli", side_effect=fake_cli), \
             patch.object(backend, "_check_image", return_value=None), \
             patch.object(backend, "_inspect_and_validate", return_value=fake_report):
            backend.start(task, ResourceLimits())
            # 0. Verify read_only_context_paths are imported into root-owned /readonly-context
            #    and NEVER into writable /workspace!
            ws_imports = [
                payload for args, payload in cli_calls
                if "--workdir" in args and "/workspace" in args and payload
            ]
            ro_imports = [
                payload for args, payload in cli_calls
                if "--workdir" in args and "/readonly-context" in args and payload
            ]
            self.assertEqual(len(ws_imports), 1)
            self.assertEqual(len(ro_imports), 1)
            with tarfile.open(fileobj=io.BytesIO(ws_imports[0]), mode="r:*") as tf:
                self.assertEqual(set(tf.getnames()), {"ledger_kit/ledger.py"})
            with tarfile.open(fileobj=io.BytesIO(ro_imports[0]), mode="r:*") as tf:
                self.assertEqual(set(tf.getnames()), {"ledger_kit/models.py", "ledger_kit/__init__.py"})

            # 1. apply_changes allows writable + creatable paths, rejects read-only sibling
            backend.apply_changes(
                task.task_id,
                (
                    AgentChange("ledger_kit/fx.py", "def convert(x):\n    return x\n"),
                    AgentChange("ledger_kit/ledger.py", "from .fx import convert\n"),
                ),
            )
            with self.assertRaises(EngineeringRuntimeError) as err:
                backend.apply_changes(task.task_id, (AgentChange("ledger_kit/models.py", "# tampered\n"),))
            self.assertEqual(str(err.exception), "artifact_path_unapproved_or_collision")

            # 2. prepare_verification_snapshot merges host-verified read_only_context_paths
            #    with validated writable/creatable artifacts into root-owned /verification-code
            exported_entries = (
                ArtifactEntry("ledger_kit/fx.py", b"def convert(x):\n    return x\n"),
                ArtifactEntry("ledger_kit/ledger.py", b"from .fx import convert\n"),
            )
            digest = backend.prepare_verification_snapshot(task.task_id, exported_entries)
            self.assertEqual(len(digest), 64)

            # Inspect the tar archive imported into /verification-code
            verif_code_imports = [
                payload for args, payload in cli_calls
                if "--workdir" in args and "/verification-code" in args and payload
            ]
            self.assertEqual(len(verif_code_imports), 1)
            with tarfile.open(fileobj=io.BytesIO(verif_code_imports[0]), mode="r:*") as tf:
                archived_names = set(tf.getnames())
                self.assertIn("workspace/ledger_kit/models.py", archived_names)
                self.assertIn("workspace/ledger_kit/__init__.py", archived_names)
                self.assertIn("workspace/ledger_kit/ledger.py", archived_names)
                self.assertIn("workspace/ledger_kit/fx.py", archived_names)
                models_bytes = tf.extractfile("workspace/ledger_kit/models.py").read()
                self.assertIn(b"class Money:", models_bytes)

    def test_docker_unittest_argv_supports_src_layout_and_targeted_selector(self) -> None:
        task = _ledger_task()
        backend = RestrictedDockerBackend(PINNED_PYTHON_IMAGE, enabled=True)
        captured_cmds: list[list[str]] = []

        class _FakeProc:
            def __init__(self) -> None:
                self.stdout = io.BytesIO(b'JARVIS_TEST_RESULT:{"errors":0,"failures":0,"passed":true,"tests_run":1}\n')
                self.stderr = io.BytesIO(b"")
                self.returncode = 0

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

        def fake_popen(cmd, **kwargs):
            captured_cmds.append(list(cmd))
            return _FakeProc()

        backend._container_id = "cid-test-123"
        backend._task_id = task.task_id
        backend._limits = ResourceLimits()
        with patch("jarvis_core.docker_execution.subprocess.Popen", side_effect=fake_popen), \
             patch.object(backend, "resource_usage", return_value={"memory_peak_bytes": 1024, "pids_current": 1}):
            res = backend.execute(
                task,
                PythonCommandRequest(PythonCommand.UNITTEST, ("test_ledger.LedgerTests.test_ok",)),
                ResourceLimits(),
                Event(),
            )
            self.assertEqual(res.exit_code, 0)
            script = captured_cmds[0][-2]
            self.assertIn("os.path.join(code,'src')", script)
            self.assertIn("loadTestsFromName", script)
            self.assertEqual(captured_cmds[0][-1], "test_ledger.LedgerTests.test_ok")

    def test_validate_snapshot_rejects_forbidden_writable_and_unbounded_readonly_context(self) -> None:
        for forbidden in (".github/ci.yml", "eval/holdouts/x.py", ".env", ".git/config"):
            with self.subTest(forbidden=forbidden):
                bad_source = _source(forbidden, "x = 1\n")
                base = _ledger_task(
                    writable_paths=("ledger_kit/ledger.py", forbidden),
                    read_only_context_paths=("ledger_kit/models.py", "ledger_kit/__init__.py"),
                )
                bad_task = replace(base, indexed_sources=base.indexed_sources + (bad_source,))
                with self.assertRaises(EngineeringRuntimeError) as err:
                    _validate_snapshot(bad_task)
                self.assertEqual(str(err.exception), "writable_scope_invalid")

        # Non-empty read_only_context_paths with writable_paths=None must be rejected
        task_none_writable = replace(
            _ledger_task(),
            writable_paths=None,
            read_only_context_paths=("ledger_kit/models.py",),
        )
        with self.assertRaises(EngineeringRuntimeError) as err:
            _validate_snapshot(task_none_writable)
        self.assertEqual(str(err.exception), "read_only_scope_invalid")

    def test_inspect_and_validate_checks_readonly_context_tmpfs_and_close_clears_entries(self) -> None:
        backend = RestrictedDockerBackend(PINNED_PYTHON_IMAGE, enabled=True)
        limits = ResourceLimits()
        task_id = "ro-tmpfs-check"
        container_id = "d" * 64
        task_label = hashlib.sha256(task_id.encode("utf-8")).hexdigest()

        def make_inspect(tmpfs_override: dict[str, str]) -> bytes:
            return json.dumps([{
                "Config": {
                    "User": "65532:65532",
                    "Labels": {"com.jarvis.m09.owner": "jarvis", "com.jarvis.m09.task": task_label},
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
                    "Tmpfs": tmpfs_override,
                },
            }]).encode("utf-8")

        base_tmpfs = {
            "/workspace": f"rw,nosuid,nodev,noexec,size={limits.writable_bytes},uid=65532,gid=65532,mode=700",
            "/tmp": "rw,nosuid,nodev,noexec,size=16777216,uid=65532,gid=65532,mode=700",
            "/verification": "rw,nosuid,nodev,noexec,size=16777216,uid=0,gid=0,mode=755",
            "/verification-code": "rw,nosuid,nodev,noexec,size=16777216,uid=0,gid=0,mode=755",
        }
        # Missing /readonly-context
        with patch.object(backend, "_cli", return_value=make_inspect(dict(base_tmpfs))):
            with self.assertRaisesRegex(EngineeringRuntimeError, "container_storage_config_invalid"):
                backend._inspect_and_validate(container_id, limits, task_id)

        # Invalid options on /readonly-context (oversized, wrong uid, wrong gid, wrong mode)
        bad_ro_specs = (
            "rw,nosuid,nodev,noexec,size=33554432,uid=0,gid=0,mode=755",
            "rw,nosuid,nodev,noexec,size=16777216,uid=65532,gid=0,mode=755",
            "rw,nosuid,nodev,noexec,size=16777216,uid=0,gid=65532,mode=755",
            "rw,nosuid,nodev,noexec,size=16777216,uid=0,gid=0,mode=777",
        )
        for bad_spec in bad_ro_specs:
            with self.subTest(bad_spec=bad_spec):
                tmpfs = {**base_tmpfs, "/readonly-context": bad_spec}
                with patch.object(backend, "_cli", return_value=make_inspect(tmpfs)):
                    with self.assertRaisesRegex(EngineeringRuntimeError, "readonly_context_storage_invalid"):
                        backend._inspect_and_validate(container_id, limits, task_id)

        # Valid /readonly-context succeeds
        valid_tmpfs = {
            **base_tmpfs,
            "/readonly-context": "rw,nosuid,nodev,noexec,size=16777216,uid=0,gid=0,mode=755",
        }
        with patch.object(backend, "_cli", return_value=make_inspect(valid_tmpfs)):
            report = backend._inspect_and_validate(container_id, limits, task_id)
            self.assertEqual(report.container_id, container_id)

        # close() clears _readonly_context_entries so source bytes are not retained
        backend._container_id = container_id
        backend._task_id = task_id
        backend._task_label_digest = task_label
        backend._allowed_paths = {"ledger_kit/ledger.py"}
        backend._readonly_context_entries = (ArtifactEntry("ledger_kit/models.py", b"secret-ctx"),)

        def close_cli(args, **_kwargs):
            if args[0] == "inspect":
                return make_inspect(valid_tmpfs)
            return b""

        with patch.object(backend, "_cli", side_effect=close_cli), \
             patch.object(backend, "_verify_container_absent", return_value=True):
            backend.close(task_id)
        self.assertEqual(backend._readonly_context_entries, ())
        self.assertEqual(backend._allowed_paths, set())


class _VerifyingFakeBackend(FakeExecutionBackend):
    """FakeExecutionBackend with export_artifacts + prepare_verification_snapshot for offline M13-C2 tests."""

    def __init__(self, *results: ExecutionResult) -> None:
        super().__init__(*results)
        self.applied_history: list[tuple[AgentChange, ...]] = []
        self.events: list[str] = []

    def start(self, task: AgentTaskInput, limits: ResourceLimits) -> None:
        self.events.append("start")

    def close(self, task_id: str | None = None, *, quarantine: bool = False) -> None:
        self.events.append("close")

    def apply_changes(self, task_id: str, changes) -> None:
        super().apply_changes(task_id, changes)
        self.applied_history.append(tuple(changes))
        self.events.append("apply_changes")

    def export_artifacts(self, task_id: str) -> tuple[ArtifactEntry, ...]:
        changes = getattr(self, "changes", ())
        return tuple(ArtifactEntry(c.relative_path, c.new_content.encode("utf-8")) for c in changes)

    def prepare_verification_snapshot(self, task_id: str, entries: tuple[ArtifactEntry, ...]) -> str:
        self.events.append("prepare_verification_snapshot")
        return hashlib.sha256(json.dumps(
            sorted((e.path, hashlib.sha256(e.content).hexdigest()) for e in entries),
            separators=(",", ":"),
        ).encode("utf-8")).hexdigest()

    def execute(self, task: AgentTaskInput, request: PythonCommandRequest,
                limits: ResourceLimits, cancelled: Event) -> ExecutionResult:
        self.events.append(f"execute:{request.command.value}")
        return super().execute(task, request, limits, cancelled)


class _LiveContractFakeBackend(_VerifyingFakeBackend):
    """Mock the persisted M13-C2 fixture's public API checks without running code."""

    def execute(self, task: AgentTaskInput, request: PythonCommandRequest,
                limits: ResourceLimits, cancelled: Event) -> ExecutionResult:
        self.calls.append(request)
        self.events.append(f"execute:{request.command.value}")
        changes = {change.relative_path: change.new_content for change in getattr(self, "changes", ())}
        try:
            fx_tree = ast.parse(changes["ledger_kit/fx.py"])
            ledger_tree = ast.parse(changes["ledger_kit/ledger.py"])
            fx = next(node for node in fx_tree.body if isinstance(node, ast.FunctionDef) and node.name == "convert_money")
            ledger = next(node for node in ledger_tree.body if isinstance(node, ast.ClassDef) and node.name == "Ledger")
            converted = next(node for node in ledger.body if isinstance(node, ast.FunctionDef) and node.name == "converted_balance")
            fx_args = [arg.arg for arg in fx.args.args]
            converted_args = [arg.arg for arg in converted.args.args]
        except (KeyError, StopIteration, SyntaxError):
            fx_args, converted_args = [], []
        if fx_args != ["money", "target_currency", "rates"] or converted_args != [
            "self", "account", "target_currency", "rates"
        ]:
            return ExecutionResult(
                1,
                stdout='JARVIS_TEST_RESULT:{"errors":6,"failures":0,"passed":false,"tests_run":8}\n',
                stderr=(
                    "TypeError: convert_money() takes 2 positional arguments but 3 were given\n"
                    "AttributeError: 'Ledger' object has no attribute 'converted_balance'\n"
                ),
                simulated=False,
            )
        return ExecutionResult(
            0,
            stdout='JARVIS_TEST_RESULT:{"errors":0,"failures":0,"passed":true,"tests_run":8}\n',
            simulated=False,
        )


class ImplementBeforeTestAndRepairTests(unittest.TestCase):
    def _authorized_task(self, commands: tuple[PythonCommandRequest, ...], *, implement_before_test: bool = True):
        base = _ledger_task()
        manifest = {"execution_enabled": True, "process_execution_enabled": True}
        task = replace(base, capability_manifest=manifest)
        manifest_sha = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        auth = authorize_execution(
            confirmed=True,
            task_id=task.task_id,
            principal_id="alice",
            task=task,
            manifest_sha256=manifest_sha,
            commands=commands,
            expires_monotonic=time.monotonic() + 120.0,
            limits=ResourceLimits(),
            implement_before_test=implement_before_test,
        )
        return task, auth

    def test_initial_implementation_runs_before_testing_and_combined_repair_redacts_protected_tests(self) -> None:
        init_proposal = json.dumps({
            "analysis": "Initial implementation of fx.py and ledger.py.",
            "changes": [
                {"path": "ledger_kit/fx.py", "content": "def convert(x, r):\n    return x * r\n"},
                {"path": "ledger_kit/ledger.py", "content": "from .fx import convert\n"},
            ],
            "evidence_paths": ["ledger_kit/ledger.py", "ledger_kit/models.py"],
        })
        repair_proposal = json.dumps({
            "analysis": "Fixed Decimal validation for non-positive FX rates.",
            "changes": [
                {"path": "ledger_kit/fx.py", "content": "def convert(x, r):\n    if r <= 0: raise ValueError('bad')\n    return x * r\n"},
                {"path": "ledger_kit/ledger.py", "content": "from .fx import convert\n"},
            ],
            "evidence_paths": ["ledger_kit/ledger.py", "ledger_kit/models.py"],
        })
        provider = _RecordingProvider([init_proposal, repair_proposal])
        adapter = LocalPythonEngineeringAdapter(provider, model="qwen3.5-4b", context_window_tokens=8192)
        backend = _VerifyingFakeBackend(
            ExecutionResult(
                exit_code=1,
                stdout='AssertionError: SECRET_ASSERTION_VALUE_999\nJARVIS_TEST_RESULT:{"errors":0,"failures":1,"passed":false,"tests_run":2}\n',
                stderr="",
                simulated=False,
            ),
            ExecutionResult(
                exit_code=0,
                stdout='JARVIS_TEST_RESULT:{"errors":0,"failures":0,"passed":true,"tests_run":2}\n',
                stderr="",
                simulated=False,
            ),
        )
        commands = (PythonCommandRequest(PythonCommand.UNITTEST),)
        task, auth = self._authorized_task(commands, implement_before_test=True)
        supervisor = EngineeringSupervisor(adapter, backend, max_repairs=2)

        results = supervisor.run(task, auth, Event(), lambda _a: True)
        self.assertEqual([r.exit_code for r in results], [1, 0])
        # Initial apply_changes happened BEFORE the first execute!
        self.assertEqual(backend.events[0], "apply_changes")
        self.assertEqual(backend.events[1], "prepare_verification_snapshot")
        self.assertEqual(backend.events[2], "execute:python_unittest")
        # Combined diagnosis+repair used only 2 total model calls (1 initial + 1 repair, NOT 3!)
        self.assertEqual(len(provider.calls), 2)
        # Protected test assertion text was NEVER leaked to the repair prompt!
        repair_prompt = str(provider.calls[1]["prompt"])
        self.assertIn("Protected verification suite failed: 2 tests, 1 failures, 0 errors.", repair_prompt)
        self.assertNotIn("SECRET_ASSERTION_VALUE_999", repair_prompt)

    def test_targeted_unittest_cannot_bypass_mandatory_final_independent_verification_suite(self) -> None:
        provider = _RecordingProvider([])
        adapter = LocalPythonEngineeringAdapter(provider, model="qwen3.5-4b")
        backend = _VerifyingFakeBackend()
        # Only a targeted selector, missing final untargeted full suite
        commands = (PythonCommandRequest(PythonCommand.UNITTEST, ("test_ledger.LedgerTests.test_ok",)),)
        task, auth = self._authorized_task(commands, implement_before_test=True)
        supervisor = EngineeringSupervisor(adapter, backend, max_repairs=2)
        with self.assertRaises(EngineeringRuntimeError) as err:
            supervisor.run(task, auth, Event(), lambda _a: True)
        self.assertEqual(str(err.exception), "independent_verification_suite_required")
        self.assertEqual(len(provider.calls), 0)

    def test_repair_loop_stops_strictly_at_max_two_attempts(self) -> None:
        prop = json.dumps({
            "analysis": "Attempt fix",
            "changes": [
                {"path": "ledger_kit/fx.py", "content": "x = 1\n"},
                {"path": "ledger_kit/ledger.py", "content": "y = 1\n"},
            ],
            "evidence_paths": ["ledger_kit/ledger.py"],
        })
        # 1 initial + 2 repairs = 3 model calls max; 3 failing test runs -> stops!
        provider = _RecordingProvider([prop, prop, prop])
        adapter = LocalPythonEngineeringAdapter(provider, model="qwen3.5-4b")
        fail_res = ExecutionResult(
            exit_code=1,
            stdout='JARVIS_TEST_RESULT:{"errors":0,"failures":1,"passed":false,"tests_run":1}\n',
            simulated=False,
        )
        backend = _VerifyingFakeBackend(fail_res, fail_res, fail_res)
        task, auth = self._authorized_task((PythonCommandRequest(PythonCommand.UNITTEST),), implement_before_test=True)
        supervisor = EngineeringSupervisor(adapter, backend, max_repairs=2)
        results = supervisor.run(task, auth, Event(), lambda _a: True)
        self.assertEqual(len(results), 3)
        self.assertEqual(len(provider.calls), 3)


def _init_git_repo(repo_dir: Path, files: dict[str, str]) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        target = repo_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.local"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_dir, check=True)
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=repo_dir, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()


class _FakeLifecycle(ModelLifecycleCoordinator):
    def __init__(self, *, free_ram_bytes: int, free_vram_bytes: int, ctx: int = 8192) -> None:
        self._ctx = ctx
        self._snap = ResourceSnapshot(
            measured_at="2026-12-14T00:00:00Z",
            ram_total_bytes=16 * 1024**3,
            ram_free_bytes=free_ram_bytes,
            vram_total_bytes=8 * 1024**3,
            vram_free_bytes=free_vram_bytes,
            vram_used_bytes=8 * 1024**3 - free_vram_bytes,
            ram_telemetry_available=True,
            vram_telemetry_available=True,
        )

    def active_context_length(self, model_id: str | None = None) -> int | None:
        return self._ctx

    def current_telemetry(self) -> ResourceSnapshot:
        return self._snap


class WorkflowLocalEngineeringIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db = Database(self.root / "jarvis.sqlite3")
        self.db.initialize()
        self.ws = self.db.create_workspace("Ledger WS", WorkspaceKind.PROJECT, "alice")
        self.approved = self.root / "approved"
        self.approved.mkdir()
        self.approved_root = self.db.register_approved_root("alice", self.ws.id, self.approved)
        self.repo_dir = self.approved / "ledger_kit"
        self.head = _init_git_repo(self.repo_dir, {
            "ledger_kit/__init__.py": '"""ledger_kit"""\n',
            "ledger_kit/models.py": "from dataclasses import dataclass\nfrom decimal import Decimal\n\n@dataclass(frozen=True)\nclass Money:\n    amount: Decimal\n    currency: str\n",
            "ledger_kit/ledger.py": "from decimal import Decimal\nfrom .models import Money\n\nclass Ledger:\n    def balance(self) -> Money:\n        return Money(Decimal('0'), 'USD')\n",
            "tests/test_ledger.py": "import unittest\nclass LedgerTests(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n",
        })
        self.repos = DeveloperRepositoryService(self.db)
        reg = self.repos.register("alice", self.ws.id, self.approved_root.id, self.repo_dir, confirmed=True)
        self.repo = self.repos.index("alice", self.ws.id, reg.id)
        self.repo_intel = RepositoryIntelligenceService(self.db, self.repos)
        self.projects = ProjectIntelligenceService(self.db)
        self.project = self.projects.create_project("alice", self.ws.id, "Ledger Kit", repository_id=self.repo.id)
        self.req = self.projects.add_requirement(
            "alice", self.project.id, "REQ-FX-1", "functional", "Currency conversion",
            description="Convert balances via fx.py", workspace_id=self.ws.id,
        )
        self.task = self.projects.add_task(
            "alice", self.project.id, "TASK-FX-1", "Add currency conversion",
            description="Modify ledger.py, create fx.py, keep models.py read-only.",
            acceptance_criteria=("Protected tests pass",), workspace_id=self.ws.id,
        )
        self.plan_json = json.dumps({
            "schema_version": 1,
            "summary": "Add fx.py and update ledger.py",
            "relevant_files": [
                {"path": "ledger_kit/models.py", "reason": "Read-only Money model"},
                {"path": "ledger_kit/ledger.py", "reason": "Add converted_balance"},
                {"path": "tests/test_ledger.py", "reason": "Protected verification"},
            ],
            "relevant_symbols": [
                {"path": "ledger_kit/models.py", "symbol": "Money", "kind": "class"},
                {"path": "ledger_kit/ledger.py", "symbol": "Ledger", "kind": "class"},
            ],
            "requirements": ["REQ-FX-1"],
            "acceptance_criteria": ["Protected tests pass"],
            "proposed_scope": {
                "read_only_context_paths": ["ledger_kit/models.py", "ledger_kit/__init__.py", "tests/test_ledger.py"],
                "writable_paths": ["ledger_kit/ledger.py"],
                "creatable_paths": ["ledger_kit/fx.py"],
            },
            "implementation_changes": [
                {"path": "ledger_kit/fx.py", "operation": "create", "summary": "Create FX module", "symbols": ["convert"]},
                {"path": "ledger_kit/ledger.py", "operation": "modify", "summary": "Use fx.convert", "symbols": ["Ledger"]},
            ],
            "testing_strategy": {
                "test_targets": ["tests/test_ledger.py"],
                "verification_steps": ["Run python -m unittest tests.test_ledger"],
            },
            "acceptance_conditions": ["Existing unittest suite passes unchanged."],
            "risks": ["Keep models.py untouched"],
        })
        self.impl_json = json.dumps({
            "analysis": "Implemented fx.py and updated ledger.py",
            "changes": [
                {"path": "ledger_kit/fx.py", "content": "from decimal import Decimal\ndef convert(a: Decimal, r: Decimal) -> Decimal:\n    return a * r\n"},
                {"path": "ledger_kit/ledger.py", "content": "from decimal import Decimal\nfrom .fx import convert\nfrom .models import Money\n\nclass Ledger:\n    def balance(self) -> Money:\n        return Money(convert(Decimal('0'), Decimal('1')), 'USD')\n"},
            ],
            "evidence_paths": ["ledger_kit/ledger.py", "ledger_kit/models.py"],
        })

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _build_supervisor(
        self, provider, *, execution_enabled: bool, lifecycle, backend=None,
        with_pinned_scope: bool = True,
        execution_scope_override: dict[str, object] | None = None,
        pinned_implementation_paths: tuple[str, ...] = (
            "ledger_kit/__init__.py", "ledger_kit/ledger.py", "ledger_kit/models.py",
        ),
    ):
        planner = MissionPlanningService(
            provider=provider, model="qwen3.5-4b", repositories=self.repos,
            config=MissionPlanningConfig(context_window_tokens=8192, reserved_output_tokens=2048, max_output_tokens=2048),
        )
        folder_adapter = ApprovedFolderMutationAdapter(self.db)
        assistant = PersonalAssistantService(self.db)
        dispatcher = IntentToolDispatcher(
            self.db, self.projects, self.repos, self.repo_intel, folder_adapter, assistant, planner
        )
        registry = build_default_workflow_registry(
            database=self.db, intent_dispatcher=dispatcher, mission_planner=planner,
            assistant=assistant, folder_adapter=folder_adapter, action_dispatcher=None,
            model_lifecycle=lifecycle,
        )
        if execution_enabled:
            policy = CodingCapabilityPolicy(self.db)
            policy.grant(
                "alice", self.ws.id, self.repo.id, "alice", CodingCapability.READ_REPOSITORY_METADATA,
                confirmed=True,
            )
            policy.grant(
                "alice", self.ws.id, self.repo.id, "alice", CodingCapability.READ_INDEXED_SOURCE,
                confirmed=True,
            )
            policy.grant(
                "alice", self.ws.id, self.repo.id, "alice", CodingCapability.PROPOSE_CODE_MODIFICATIONS,
                confirmed=True,
            )
            coding_tasks = CodingTaskService(self.db, self.repos, policy)
            pinned_scope = None
            if execution_scope_override is not None:
                pinned_scope = execution_scope_override
            elif with_pinned_scope:
                with self.db._connection() as conn:
                    rows = conn.execute(
                        "SELECT relative_path, content_sha256, content FROM developer_files "
                        "WHERE workspace_id=? AND repository_id=? AND commit_sha=?",
                        (self.ws.id, self.repo.id, self.repo.head_commit),
                    ).fetchall()
                by_p = {str(r["relative_path"]): IndexedSourceInput(str(r["relative_path"]), str(r["content_sha256"]), str(r["content"])) for r in rows}
                pinned_scope = {
                    "selected_model": "qwen3.5-4b",
                    "task_title": "Add currency conversion",
                    "task_description": "Modify ledger.py, create fx.py, keep models.py read-only.",
                    "acceptance_criteria": ["Protected tests pass"],
                    "criterion_command_map": {},
                    "allowed_paths": ["ledger_kit/ledger.py"],
                    "protected_test_paths": ["tests/test_ledger.py"],
                    "implementation_base_sha256": _source_set_digest([
                        by_p[path] for path in pinned_implementation_paths
                    ]),
                    "protected_test_sha256": _source_set_digest([by_p["tests/test_ledger.py"]]),
                    "max_wall_seconds": 120,
                    "max_memory_bytes": 512 * 1024 * 1024,
                    "max_process_count": 32,
                    "max_cpu_seconds": 60,
                    "max_writable_bytes": 64 * 1024 * 1024,
                    "max_output_bytes": 256 * 1024,
                }
            self.engineering_jobs = EngineeringJobService(
                self.db, coding_tasks,
                execution_enabled=True, execution_scope=pinned_scope,
            )
            adapter = LocalPythonEngineeringAdapter(provider, model="qwen3.5-4b", context_window_tokens=8192)
            registry.register(LocalEngineeringStepExecutor(
                database=self.db,
                projects=self.projects,
                repositories=self.repos,
                engineering_jobs=self.engineering_jobs,
                model_adapter=adapter,
                backend=backend,
                model_lifecycle=lifecycle,
            ))
        return WorkflowSupervisor(
            database=self.db, registry=registry, intent_dispatcher=dispatcher,
            provider=provider, model="qwen3.5-4b", scheduler=LogicalAgentScheduler(lifecycle),
        )

    def test_unconfirmed_requirement_blocks_local_engineering_even_when_opted_in(self) -> None:
        provider = _RecordingProvider([self.plan_json])
        lifecycle = _FakeLifecycle(free_ram_bytes=4 * 1024**3, free_vram_bytes=5 * 1024**3)
        backend = _VerifyingFakeBackend(ExecutionResult(0, stdout='JARVIS_TEST_RESULT:{"errors":0,"failures":0,"passed":true,"tests_run":1}\n', simulated=False))
        sup = self._build_supervisor(provider, execution_enabled=True, lifecycle=lifecycle, backend=backend)
        specs = (
            WorkflowStepSpec("s1", "engineering.plan", {
                "repository_id": self.repo.id, "project_id": self.project.id,
                "task_key": "TASK-FX-1", "goal": "Add currency conversion",
            }, ()),
            WorkflowStepSpec("s2", "local_engineering", {"goal": "Execute TASK-FX-1"}, ("s1",)),
        )
        run = sup.create_run("alice", self.ws.id, "Unconfirmed req", specs, idempotency_key="unconf-req")
        run = sup.run_until_pause("alice", self.ws.id, run["id"])
        self.assertEqual(run["state"], "failed")
        by_key = {s["step_key"]: s for s in run["steps"]}
        self.assertEqual(by_key["s1"]["state"], "succeeded")
        self.assertEqual(by_key["s2"]["state"], "failed")
        self.assertEqual(by_key["s2"]["error_code"], "project_requirement_unconfirmed")

    def test_strict_engineering_resource_admission_rejects_below_2gib_ram_or_4gib_vram(self) -> None:
        self.projects.set_requirement_status("alice", self.project.id, "REQ-FX-1", "confirmed", workspace_id=self.ws.id)
        # 1 GiB free RAM passes general 512 MiB scheduler but MUST fail strict 2 GiB engineering admission!
        provider = _RecordingProvider([self.plan_json])
        lifecycle = _FakeLifecycle(free_ram_bytes=1 * 1024**3, free_vram_bytes=5 * 1024**3)
        backend = _VerifyingFakeBackend()
        sup = self._build_supervisor(provider, execution_enabled=True, lifecycle=lifecycle, backend=backend)
        specs = (
            WorkflowStepSpec("s1", "engineering.plan", {
                "repository_id": self.repo.id, "project_id": self.project.id,
                "task_key": "TASK-FX-1", "goal": "Add currency conversion",
            }, ()),
            WorkflowStepSpec("s2", "local_engineering", {"goal": "Execute TASK-FX-1"}, ("s1",)),
        )
        run = sup.create_run("alice", self.ws.id, "Low RAM", specs, idempotency_key="low-ram")
        run = sup.run_until_pause("alice", self.ws.id, run["id"])
        self.assertEqual(run["state"], "failed")
        self.assertEqual({s["step_key"]: s for s in run["steps"]}["s2"]["error_code"], "engineering_resource_admission_failed")

    def test_opt_in_workflow_pauses_approves_executes_and_delivers_patch_only_without_repo_mutation(self) -> None:
        self.projects.set_requirement_status("alice", self.project.id, "REQ-FX-1", "confirmed", workspace_id=self.ws.id)
        provider = _RecordingProvider([self.plan_json, self.impl_json])
        lifecycle = _FakeLifecycle(free_ram_bytes=4 * 1024**3, free_vram_bytes=5 * 1024**3)
        backend = _VerifyingFakeBackend(
            ExecutionResult(0, stdout='JARVIS_TEST_RESULT:{"errors":0,"failures":0,"passed":true,"tests_run":1}\n', simulated=False),
        )
        sup = self._build_supervisor(provider, execution_enabled=True, lifecycle=lifecycle, backend=backend)
        specs = (
            WorkflowStepSpec("s1", "engineering.plan", {
                "repository_id": self.repo.id, "project_id": self.project.id,
                "task_key": "TASK-FX-1", "goal": "Add currency conversion",
            }, ()),
            WorkflowStepSpec("s2", "local_engineering", {"goal": "Execute TASK-FX-1"}, ("s1",)),
        )
        run = sup.create_run("alice", self.ws.id, "Opt-in C2", specs, idempotency_key="opt-in-c2")
        run = sup.run_until_pause("alice", self.ws.id, run["id"])
        self.assertEqual(run["state"], "awaiting_approval")
        s2 = {s["step_key"]: s for s in run["steps"]}["s2"]
        self.assertEqual(s2["state"], "awaiting_approval")
        self.assertEqual(len(s2["approval_sha256"]), 64)
        self.assertEqual(len(backend.applied_history), 0)

        # Wrong approval digest rejected
        with self.assertRaises(WorkflowError):
            sup.approve_step("alice", self.ws.id, run["id"], s2["id"], sha256="0" * 64, confirmed=True)

        # Authenticated approval executes and delivers patch-only result
        done = sup.approve_step("alice", self.ws.id, run["id"], s2["id"], sha256=s2["approval_sha256"], confirmed=True)
        self.assertEqual(done["state"], "completed")
        execution_prompt = str(provider.calls[-1]["prompt"])
        self.assertIn("Modify ledger.py, create fx.py, keep models.py read-only.", execution_prompt)
        self.assertIn("Protected tests pass", execution_prompt)
        s2_done = {s["step_key"]: s for s in done["steps"]}["s2"]
        res = s2_done["result"]
        self.assertTrue(res["patch_only"])
        self.assertFalse(res["canonical_repository_modified"])
        self.assertFalse(res["trusted_completion"])
        # Verify authoritative EngineeringJobService lifecycle + persisted artifacts were used!
        job = self.engineering_jobs.get("alice", self.ws.id, res["engineering_job_id"])
        self.assertEqual(job["state"], "completed")
        stored = self.engineering_jobs.artifacts("alice", self.ws.id, res["engineering_job_id"])
        self.assertEqual(sorted(a["path"] for a in stored), ["ledger_kit/fx.py", "ledger_kit/ledger.py"])
        self.assertEqual(sorted(a["path"] for a in res["artifacts"]), ["ledger_kit/fx.py", "ledger_kit/ledger.py"])
        self.assertEqual(len(res["artifact_set_sha256"]), 64)
        fx_diff = next(d for d in res["unified_diffs"] if "b/ledger_kit/fx.py" in d)
        ledger_diff = next(d for d in res["unified_diffs"] if "b/ledger_kit/ledger.py" in d)
        self.assertIn("--- /dev/null", fx_diff)
        self.assertIn("+from decimal import Decimal\n", fx_diff)
        self.assertIn("+def convert(a: Decimal, r: Decimal) -> Decimal:\n", fx_diff)
        self.assertIn("+    return a * r\n", fx_diff)
        self.assertIn("--- a/ledger_kit/ledger.py", ledger_diff)
        self.assertIn("+from .fx import convert\n", ledger_diff)
        self.assertIn("-        return Money(Decimal('0'), 'USD')\n", ledger_diff)
        self.assertIn("+        return Money(convert(Decimal('0'), Decimal('1')), 'USD')\n", ledger_diff)
        self.assertFalse(any("b'" in d or 'b"' in d for d in res["unified_diffs"]))

        # Canonical repository on disk MUST remain completely untouched
        self.assertFalse((self.repo_dir / "ledger_kit" / "fx.py").exists())
        status = subprocess.check_output(["git", "status", "--porcelain"], cwd=self.repo_dir, text=True)
        self.assertEqual(status.strip(), "")

        # Duplicate approval on already-completed step is rejected (no replay!)
        with self.assertRaises(WorkflowError):
            sup.approve_step("alice", self.ws.id, run["id"], s2["id"], sha256=s2["approval_sha256"], confirmed=True)

    def test_approval_scope_mismatch_is_persisted_and_does_not_consume_authorization(self) -> None:
        self.projects.set_requirement_status("alice", self.project.id, "REQ-FX-1", "confirmed", workspace_id=self.ws.id)
        plan = json.loads(self.plan_json)
        plan["proposed_scope"]["read_only_context_paths"].remove("ledger_kit/__init__.py")
        provider = _RecordingProvider([json.dumps(plan), self.impl_json])
        lifecycle = _FakeLifecycle(free_ram_bytes=4 * 1024**3, free_vram_bytes=5 * 1024**3)
        backend = _VerifyingFakeBackend()
        sup = self._build_supervisor(provider, execution_enabled=True, lifecycle=lifecycle, backend=backend)
        specs = (
            WorkflowStepSpec("s1", "engineering.plan", {
                "repository_id": self.repo.id, "project_id": self.project.id,
                "task_key": "TASK-FX-1", "goal": "Create fx.py and update ledger.py; read models.py only.",
            }, ()),
            WorkflowStepSpec("s2", "local_engineering", {"goal": "Execute TASK-FX-1"}, ("s1",)),
        )
        run = sup.create_run("alice", self.ws.id, "Pinned scope mismatch", specs, idempotency_key="scope-mismatch")
        run = sup.run_until_pause("alice", self.ws.id, run["id"])
        step = {s["step_key"]: s for s in run["steps"]}["s2"]

        failed = sup.approve_step(
            "alice", self.ws.id, run["id"], step["id"],
            sha256=step["approval_sha256"], confirmed=True,
        )

        self.assertEqual(failed["state"], "failed")
        self.assertEqual(failed["error_code"], "acceptance_execution_scope_mismatch")
        failed_step = {s["step_key"]: s for s in failed["steps"]}["s2"]
        self.assertEqual(failed_step["error_code"], "acceptance_execution_scope_mismatch")
        failed_event = next(e for e in sup.events("alice", self.ws.id, run["id"]) if e["event_type"] == "step.approval_failed")
        self.assertEqual(failed_event["detail"]["error_code"], "acceptance_execution_scope_mismatch")
        job = self.engineering_jobs.get("alice", self.ws.id, step["personal_action_id"])
        self.assertEqual(job["state"], "plan_ready")
        self.assertFalse(job["approved"])
        self.assertIsNone(job["authorization_sha256"])
        self.assertIsNone(job["authorization_expires_at"])
        self.assertFalse(job["cancel_requested"])
        self.assertEqual(job["cleanup_state"], "not_started")
        self.assertEqual(backend.applied_history, [])

    def test_approval_scope_digest_excludes_unplanned_package_init_file(self) -> None:
        self.projects.set_requirement_status("alice", self.project.id, "REQ-FX-1", "confirmed", workspace_id=self.ws.id)
        plan = json.loads(self.plan_json)
        plan["proposed_scope"]["read_only_context_paths"].remove("ledger_kit/__init__.py")
        provider = _RecordingProvider([json.dumps(plan), self.impl_json])
        lifecycle = _FakeLifecycle(free_ram_bytes=4 * 1024**3, free_vram_bytes=5 * 1024**3)
        backend = _VerifyingFakeBackend(
            ExecutionResult(0, stdout='JARVIS_TEST_RESULT:{"errors":0,"failures":0,"passed":true,"tests_run":1}\n', simulated=False),
        )
        sup = self._build_supervisor(
            provider, execution_enabled=True, lifecycle=lifecycle, backend=backend,
            pinned_implementation_paths=("ledger_kit/ledger.py", "ledger_kit/models.py"),
        )
        specs = (
            WorkflowStepSpec("s1", "engineering.plan", {
                "repository_id": self.repo.id, "project_id": self.project.id,
                "task_key": "TASK-FX-1", "goal": "Create fx.py and update ledger.py; read models.py only.",
            }, ()),
            WorkflowStepSpec("s2", "local_engineering", {"goal": "Execute TASK-FX-1"}, ("s1",)),
        )

        run = sup.create_run("alice", self.ws.id, "Approval scope from proposed paths", specs, idempotency_key="scope-no-init")
        run = sup.run_until_pause("alice", self.ws.id, run["id"])
        self.assertEqual(run["state"], "awaiting_approval")
        step = {s["step_key"]: s for s in run["steps"]}["s2"]
        completed = sup.approve_step(
            "alice", self.ws.id, run["id"], step["id"],
            sha256=step["approval_sha256"], confirmed=True,
        )

        self.assertEqual(completed["state"], "completed")
        self.assertEqual(len(backend.applied_history), 1)

    def test_failed_approved_execution_persists_mocked_verification_evidence(self) -> None:
        self.projects.set_requirement_status("alice", self.project.id, "REQ-FX-1", "confirmed", workspace_id=self.ws.id)
        failure = ExecutionResult(
            1,
            stdout='JARVIS_TEST_RESULT:{"errors":6,"failures":0,"passed":false,"tests_run":8}\n',
            stderr=(
                "TypeError: convert_money() takes 2 positional arguments but 3 were given\n"
                "AttributeError: 'Ledger' object has no attribute 'converted_balance'\n"
            ),
            simulated=False,
        )
        provider = _RecordingProvider([self.plan_json, self.impl_json, self.impl_json, self.impl_json])
        lifecycle = _FakeLifecycle(free_ram_bytes=4 * 1024**3, free_vram_bytes=5 * 1024**3)
        backend = _VerifyingFakeBackend(failure, failure, failure)
        sup = self._build_supervisor(provider, execution_enabled=True, lifecycle=lifecycle, backend=backend)
        specs = (
            WorkflowStepSpec("s1", "engineering.plan", {
                "repository_id": self.repo.id, "project_id": self.project.id,
                "task_key": "TASK-FX-1", "goal": "Create fx.py and update ledger.py",
            }, ()),
            WorkflowStepSpec("s2", "local_engineering", {"goal": "Execute TASK-FX-1"}, ("s1",)),
        )

        run = sup.create_run("alice", self.ws.id, "Mocked verification failure", specs, idempotency_key="mocked-fx-failure")
        run = sup.run_until_pause("alice", self.ws.id, run["id"])
        approval_step = {s["step_key"]: s for s in run["steps"]}["s2"]
        failed = sup.approve_step(
            "alice", self.ws.id, run["id"], approval_step["id"],
            sha256=approval_step["approval_sha256"], confirmed=True,
        )

        self.assertEqual(failed["state"], "failed")
        self.assertEqual(failed["error_code"], "independent_verification_failed")
        failed_step = {s["step_key"]: s for s in failed["steps"]}["s2"]
        self.assertEqual(failed_step["error_code"], "independent_verification_failed")
        evidence = failed_step["result"]["execution_evidence"]
        self.assertEqual(evidence[-1]["test_outcome"]["errors"], 6)
        self.assertIn(
            {"type": "TypeError", "message": "convert_money() takes 2 positional arguments but 3 were given"},
            evidence[-1]["exceptions"],
        )
        job = self.engineering_jobs.get("alice", self.ws.id, approval_step["personal_action_id"])
        self.assertEqual(job["state"], "failed")
        self.assertEqual(job["cleanup_state"], "clean")
        self.assertTrue(job["authorization_consumed"])
        job_events = self.engineering_jobs.events("alice", self.ws.id, approval_step["personal_action_id"])
        self.assertIn("execution_claimed", [event["event"] for event in job_events])
        self.assertEqual(len(backend.calls), 3)


    def test_execution_request_includes_exact_persisted_project_contract(self) -> None:
        task_description = (
            "Create ledger_kit/fx.py with convert_money(money: Money, target_currency: str, "
            "rates: dict[tuple[str, str], Decimal]) -> Money and modify ledger_kit/ledger.py "
            "to add Ledger.converted_balance(account: str, target_currency: str, "
            "rates: dict[tuple[str, str], Decimal]) -> Money. Read ledger_kit/models.py as "
            "read-only context without modifying it; preserve protected tests."
        )
        criteria = [
            "convert_money converts positive, negative, and zero Money amounts with 0.01 Decimal precision.",
            "convert_money rejects missing currency pairs and zero/negative rates.",
            "Ledger.converted_balance aggregates multi-currency entries for the requested account only.",
            "ledger_kit/models.py remains unmodified and existing Ledger.balance tests pass.",
        ]
        request_text = EngineeringJobService._execution_request_text({
            "objective": "Implement convert_money and Ledger.converted_balance per TASK-FX-1.",
            "plan": {
                "summary": "Implement currency conversion functionality.",
                "steps": ["create ledger_kit/fx.py", "modify ledger_kit/ledger.py"],
                "test_targets": ["verification/test_currency_conversion.py"],
                "project_binding": {
                    "task_title": "Add currency conversion to Ledger",
                    "task_description": task_description,
                    "acceptance_criteria": criteria,
                },
            },
        })
        context = json.loads(request_text)

        self.assertIn("convert_money(money: Money, target_currency: str", context["approved_project_task"]["description"])
        self.assertIn("Ledger.converted_balance(account: str", context["approved_project_task"]["description"])
        self.assertEqual(context["approved_project_task"]["acceptance_criteria"], criteria)
        self.assertEqual(
            context["approved_implementation_plan"]["test_targets"],
            ["verification/test_currency_conversion.py"],
        )

    def test_exact_fixture_authorization_and_mocked_repair_flow(self) -> None:
        for relative_path, contents in {
            "tests/__init__.py": '"""Synthetic test package marker."""\n',
            "verification/__init__.py": '"""Synthetic verification package marker."""\n',
            "verification/test_currency_conversion.py": "import unittest\nclass ProtectedSuite(unittest.TestCase):\n    pass\n",
        }.items():
            target = self.repo_dir / relative_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(contents, encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=self.repo_dir, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "add isolated verification contract"], cwd=self.repo_dir, check=True)
        self.repo = self.repos.index("alice", self.ws.id, self.repo.id)

        task_description = (
            "Create ledger_kit/fx.py with convert_money(money: Money, target_currency: str, "
            "rates: dict[tuple[str, str], Decimal]) -> Money and modify ledger_kit/ledger.py "
            "to add Ledger.converted_balance(account: str, target_currency: str, "
            "rates: dict[tuple[str, str], Decimal]) -> Money. Read ledger_kit/models.py as "
            "read-only context without modifying it; preserve protected tests."
        )
        criteria = [
            "convert_money converts positive, negative, and zero Money amounts with 0.01 Decimal precision.",
            "convert_money rejects missing currency pairs and zero/negative rates.",
            "Ledger.converted_balance aggregates multi-currency entries for the requested account only.",
            "ledger_kit/models.py remains unmodified and existing Ledger.balance tests pass.",
        ]
        project = self.projects.create_project(
            "alice", self.ws.id, "M13-C2 exact contract", repository_id=self.repo.id
        )
        self.projects.add_requirement(
            "alice", project.id, "REQ-FX-1", "functional", "Currency conversion",
            description="Implement the approved currency conversion contract.",
            workspace_id=self.ws.id,
        )
        task = self.projects.add_task(
            "alice", project.id, "TASK-FX-1", "Add currency conversion to Ledger",
            description=task_description, acceptance_criteria=tuple(criteria),
            workspace_id=self.ws.id,
        )
        self.projects.set_requirement_status(
            "alice", project.id, "REQ-FX-1", "confirmed", workspace_id=self.ws.id
        )

        with self.db._connection() as conn:
            rows = conn.execute(
                "SELECT relative_path, content_sha256, content FROM developer_files "
                "WHERE workspace_id=? AND repository_id=? AND commit_sha=?",
                (self.ws.id, self.repo.id, self.repo.head_commit),
            ).fetchall()
        by_path = {
            row["relative_path"]: IndexedSourceInput(
                row["relative_path"], row["content_sha256"], row["content"]
            )
            for row in rows
        }
        protected_paths = sorted((
            "tests/__init__.py", "tests/test_ledger.py",
            "verification/__init__.py", "verification/test_currency_conversion.py",
        ))
        pinned_scope = {
            "selected_model": "qwen3.5-4b",
            "task_title": task.title,
            "task_description": task.description,
            "acceptance_criteria": list(task.acceptance_criteria),
            "criterion_command_map": {},
            "allowed_paths": ["ledger_kit/ledger.py"],
            "protected_test_paths": protected_paths,
            "implementation_base_sha256": _source_set_digest([
                by_path["ledger_kit/ledger.py"], by_path["ledger_kit/models.py"],
            ]),
            "protected_test_sha256": _source_set_digest([by_path[path] for path in protected_paths]),
            "max_wall_seconds": 120,
            "max_memory_bytes": 512 * 1024 * 1024,
            "max_process_count": 32,
            "max_cpu_seconds": 60,
            "max_writable_bytes": 64 * 1024 * 1024,
            "max_output_bytes": 256 * 1024,
        }
        plan = json.loads(self.plan_json)
        plan["acceptance_criteria"] = criteria
        plan["proposed_scope"] = {
            "read_only_context_paths": ["ledger_kit/models.py"],
            "writable_paths": ["ledger_kit/ledger.py"],
            "creatable_paths": ["ledger_kit/fx.py"],
        }
        plan["implementation_changes"] = [
            {"path": "ledger_kit/fx.py", "operation": "create", "summary": "Create convert_money", "symbols": []},
            {"path": "ledger_kit/ledger.py", "operation": "modify", "summary": "Add converted_balance", "symbols": ["Ledger"]},
        ]
        plan["testing_strategy"]["test_targets"] = ["verification/test_currency_conversion.py"]

        bad_proposal = {
            "analysis": "Initial implementation attempt",
            "changes": [
                {"path": "ledger_kit/fx.py", "content": "from .models import Money\ndef convert_money(money, rate):\n    return Money(money.amount * rate, money.currency)\n"},
                {"path": "ledger_kit/ledger.py", "content": "from decimal import Decimal\nfrom .models import Money\nclass Ledger:\n    def balance(self):\n        return Money(Decimal('0'), 'USD')\n"},
            ],
            "evidence_paths": ["ledger_kit/ledger.py", "ledger_kit/models.py"],
        }
        corrected_proposal = {
            "analysis": "Implement the approved signatures and acceptance criteria.",
            "changes": [
                {
                    "path": "ledger_kit/fx.py",
                    "content": (
                        "from decimal import Decimal, ROUND_HALF_UP\n"
                        "from .models import Money\n"
                        "def convert_money(money: Money, target_currency: str, rates: dict) -> Money:\n"
                        "    rate = Decimal('1') if money.currency == target_currency else rates[(money.currency, target_currency)]\n"
                        "    return Money((money.amount * rate).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP), target_currency)\n"
                    ),
                },
                {
                    "path": "ledger_kit/ledger.py",
                    "content": (
                        "from decimal import Decimal, ROUND_HALF_UP\n"
                        "from .fx import convert_money\n"
                        "from .models import Money\n"
                        "class Ledger:\n"
                        "    def __init__(self): self._entries = []\n"
                        "    def balance(self): return Money(Decimal('0'), 'USD')\n"
                        "    def converted_balance(self, account: str, target_currency: str, rates: dict) -> Money:\n"
                        "        total = sum((convert_money(entry.money, target_currency, rates).amount for entry in self._entries if entry.account == account), Decimal('0'))\n"
                        "        return Money(total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP), target_currency)\n"
                    ),
                },
            ],
            "evidence_paths": ["ledger_kit/ledger.py", "ledger_kit/models.py"],
        }
        provider = _RecordingProvider([
            json.dumps(plan), json.dumps(bad_proposal), json.dumps(corrected_proposal),
        ])
        lifecycle = _FakeLifecycle(free_ram_bytes=4 * 1024**3, free_vram_bytes=5 * 1024**3)
        backend = _LiveContractFakeBackend()
        sup = self._build_supervisor(
            provider, execution_enabled=True, lifecycle=lifecycle, backend=backend,
            execution_scope_override=pinned_scope,
        )
        specs = (
            WorkflowStepSpec("s1", "engineering.plan", {
                "repository_id": self.repo.id, "project_id": project.id,
                "task_key": "TASK-FX-1", "goal": "Implement the exact approved TASK-FX-1 contract.",
            }, ()),
            WorkflowStepSpec("s2", "local_engineering", {
                "goal": "Implement TASK-FX-1 per its approved task description and acceptance criteria.",
            }, ("s1",)),
        )
        run = sup.create_run("alice", self.ws.id, "Exact M13-C2 contract", specs, idempotency_key="exact-m13c2-contract")
        run = sup.run_until_pause("alice", self.ws.id, run["id"])
        self.assertEqual(run["state"], "awaiting_approval")
        pending = {step["step_key"]: step for step in run["steps"]}["s2"]
        self.assertEqual(backend.calls, [])
        approved = sup.approve_step(
            "alice", self.ws.id, run["id"], pending["id"],
            sha256=pending["approval_sha256"], confirmed=True,
        )

        self.assertEqual(approved["state"], "completed")
        self.assertEqual(len(backend.calls), 2)
        for call in provider.calls[1:]:
            self.assertIn("convert_money(money: Money, target_currency: str", str(call["prompt"]))
            self.assertIn("Ledger.converted_balance(account: str", str(call["prompt"]))
            self.assertIn(criteria[0], str(call["prompt"]))
        result = {step["step_key"]: step for step in approved["steps"]}["s2"]["result"]
        job = self.engineering_jobs.get("alice", self.ws.id, result["engineering_job_id"])
        self.assertEqual(job["state"], "completed")
        self.assertEqual(job["commands"], [{"command": "python_unittest", "arguments": []}])
        self.assertEqual(job["limits"]["memory_bytes"], 512 * 1024 * 1024)

    def test_default_off_gate_and_write_revocation_before_approval_fail_closed(self) -> None:
        self.projects.set_requirement_status("alice", self.project.id, "REQ-FX-1", "confirmed", workspace_id=self.ws.id)
        # 1. Default-off registry keeps local_engineering blocked_gated
        provider_off = _RecordingProvider([self.plan_json])
        lifecycle = _FakeLifecycle(free_ram_bytes=4 * 1024**3, free_vram_bytes=5 * 1024**3)
        sup_off = self._build_supervisor(provider_off, execution_enabled=False, lifecycle=lifecycle)
        specs = (
            WorkflowStepSpec("s1", "engineering.plan", {
                "repository_id": self.repo.id, "project_id": self.project.id,
                "task_key": "TASK-FX-1", "goal": "Add currency conversion",
            }, ()),
            WorkflowStepSpec("s2", "local_engineering", {"goal": "Execute TASK-FX-1"}, ("s1",)),
        )
        run_off = sup_off.create_run("alice", self.ws.id, "Default off", specs, idempotency_key="def-off")
        run_off = sup_off.run_until_pause("alice", self.ws.id, run_off["id"])
        self.assertEqual({s["step_key"]: s for s in run_off["steps"]}["s2"]["state"], "blocked_gated")
        self.assertEqual({s["step_key"]: s for s in run_off["steps"]}["s2"]["error_code"], "production_execution_disabled")

        # 1b. Bare execution_enabled=True WITHOUT pinned execution_scope MUST remain blocked_gated!
        provider_bare = _RecordingProvider([self.plan_json])
        sup_bare = self._build_supervisor(
            provider_bare, execution_enabled=True, lifecycle=lifecycle, with_pinned_scope=False
        )
        run_bare = sup_bare.create_run("alice", self.ws.id, "Bare bool blocked", specs, idempotency_key="bare-bool")
        run_bare = sup_bare.run_until_pause("alice", self.ws.id, run_bare["id"])
        self.assertEqual({s["step_key"]: s for s in run_bare["steps"]}["s2"]["state"], "blocked_gated")
        self.assertEqual({s["step_key"]: s for s in run_bare["steps"]}["s2"]["error_code"], "production_execution_disabled")

        # 2. Revoking Permission.WRITE before approval fails closed
        provider_on = _RecordingProvider([self.plan_json])
        backend = _VerifyingFakeBackend()
        sup_on = self._build_supervisor(provider_on, execution_enabled=True, lifecycle=lifecycle, backend=backend)
        run_on = sup_on.create_run("alice", self.ws.id, "Revoke write", specs, idempotency_key="rev-write")
        run_on = sup_on.run_until_pause("alice", self.ws.id, run_on["id"])
        s2 = {s["step_key"]: s for s in run_on["steps"]}["s2"]
        with self.db._connection() as conn:
            conn.execute(
                "DELETE FROM workspace_permissions WHERE workspace_id=? AND principal_id=? AND permission=?",
                (self.ws.id, "alice", Permission.WRITE.value),
            )
            conn.commit()
        with self.assertRaises(WorkflowError) as err:
            sup_on.approve_step("alice", self.ws.id, run_on["id"], s2["id"], sha256=s2["approval_sha256"], confirmed=True)
        self.assertEqual(err.exception.code, "permission_revoked")
        self.assertEqual(len(backend.applied_history), 0)

    def _base_job_plan(self, **binding_overrides: object) -> dict[str, object]:
        binding: dict[str, object] = {
            "project_id": self.project.id,
            "task_key": self.task.task_key,
            "task_title": self.task.title,
            "task_description": self.task.description,
            "task_revision": self.task.current_task_revision(),
            "acceptance_criteria": list(self.task.acceptance_criteria),
            "criterion_command_map": {},
            "allowed_paths": ["ledger_kit/ledger.py"],
            "creatable_paths": ["ledger_kit/fx.py"],
            "read_only_context_paths": ["ledger_kit/models.py"],
            "implement_before_test": True,
            "repository_id": self.repo.id,
            "base_commit": self.repo.head_commit,
            "protected_test_sha256": "b" * 64,
            "protected_test_count": 1,
            "protected_test_paths": ["tests/test_ledger.py"],
            "implementation_base_sha256": "c" * 64,
        }
        binding.update(binding_overrides)
        return {
            "summary": "Audit scope test",
            "steps": ["Apply change"],
            "risks": [],
            "test_targets": ["tests/test_ledger.py"],
            "model_selection": {
                "selected_model": "qwen3.5-4b",
                "execution_preference": "local_only",
                "route": {"reason": "test", "escalated": False},
            },
            "project_binding": binding,
        }

    def _grant_read_caps(self) -> CodingCapabilityPolicy:
        policy = CodingCapabilityPolicy(self.db)
        policy.grant(
            "alice", self.ws.id, self.repo.id, "alice", CodingCapability.READ_REPOSITORY_METADATA,
            confirmed=True,
        )
        policy.grant(
            "alice", self.ws.id, self.repo.id, "alice", CodingCapability.READ_INDEXED_SOURCE,
            confirmed=True,
        )
        return policy

    def test_save_plan_rejects_forbidden_paths_and_casefolded_cross_list_overlaps(self) -> None:
        jobs = EngineeringJobService(self.db, policy=self._grant_read_caps())
        forbidden_paths = (
            ".github/workflows/ci.yml",
            "eval/holdouts/secret.py",
            "holdouts/case.py",
            ".git/config",
            ".env",
            "verification/helper.py",
        )
        for bad in forbidden_paths:
            with self.subTest(field="allowed_paths", path=bad):
                job = jobs.create("alice", self.ws.id, self.repo.id, self.repo.head_commit, "Test")
                with self.assertRaisesRegex(ValueError, "engineering_project_binding_invalid"):
                    jobs.save_plan("alice", job["id"], self._base_job_plan(allowed_paths=[bad]))
            with self.subTest(field="creatable_paths", path=bad):
                job = jobs.create("alice", self.ws.id, self.repo.id, self.repo.head_commit, "Test")
                with self.assertRaisesRegex(ValueError, "engineering_project_binding_invalid"):
                    jobs.save_plan("alice", job["id"], self._base_job_plan(creatable_paths=[bad]))

        # Cross-list casefolded overlap checks
        overlaps = (
            {"allowed_paths": ["ledger_kit/ledger.py"], "creatable_paths": ["ledger_kit/LEDGER.py"]},
            {"allowed_paths": ["ledger_kit/ledger.py"], "read_only_context_paths": ["ledger_kit/LEDGER.py"]},
            {"creatable_paths": ["ledger_kit/fx.py"], "read_only_context_paths": ["ledger_kit/FX.py"]},
            {"read_only_context_paths": ["tests/TEST_LEDGER.py"], "protected_test_paths": ["tests/test_ledger.py"]},
        )
        for override in overlaps:
            with self.subTest(overlap=override):
                job = jobs.create("alice", self.ws.id, self.repo.id, self.repo.head_commit, "Test")
                with self.assertRaisesRegex(ValueError, "engineering_project_binding_invalid"):
                    jobs.save_plan("alice", job["id"], self._base_job_plan(**override))

        # Forbidden path in read_only_context_paths
        for bad_ro in (".github/ci.yml", "eval/case.py", "holdouts/x.py", ".git/HEAD", ".env"):
            with self.subTest(field="read_only_context_paths", path=bad_ro):
                job = jobs.create("alice", self.ws.id, self.repo.id, self.repo.head_commit, "Test")
                with self.assertRaisesRegex(ValueError, "engineering_project_binding_invalid"):
                    jobs.save_plan("alice", job["id"], self._base_job_plan(read_only_context_paths=[bad_ro]))

        # Casefolded duplicate within allowed_paths
        job = jobs.create("alice", self.ws.id, self.repo.id, self.repo.head_commit, "Test")
        with self.assertRaisesRegex(ValueError, "engineering_project_binding_invalid"):
            jobs.save_plan("alice", job["id"], self._base_job_plan(
                allowed_paths=["ledger_kit/ledger.py", "ledger_kit/LEDGER.py"],
            ))

    def test_enforce_execution_scope_pins_creatable_readonly_and_implement_before_test(self) -> None:
        base_scope = {
            "selected_model": "qwen3.5-4b",
            "task_title": self.task.title,
            "task_description": self.task.description,
            "acceptance_criteria": list(self.task.acceptance_criteria),
            "criterion_command_map": {},
            "allowed_paths": ["ledger_kit/ledger.py"],
            "creatable_paths": ["ledger_kit/fx.py"],
            "read_only_context_paths": ["ledger_kit/models.py"],
            "implement_before_test": True,
            "protected_test_paths": ["tests/test_ledger.py"],
            "implementation_base_sha256": "c" * 64,
            "protected_test_sha256": "b" * 64,
            "max_wall_seconds": 120,
            "max_memory_bytes": 512 * 1024 * 1024,
            "max_process_count": 32,
            "max_cpu_seconds": 60,
            "max_writable_bytes": 64 * 1024 * 1024,
            "max_output_bytes": 256 * 1024,
        }
        # Invalid optional field types rejected at construction
        for bad_override in (
            {"creatable_paths": "ledger_kit/fx.py"},
            {"read_only_context_paths": [123]},
            {"implement_before_test": 1},
        ):
            with self.assertRaisesRegex(ValueError, "engineering_execution_scope_invalid"):
                EngineeringJobService(self.db, execution_enabled=True, execution_scope={**base_scope, **bad_override})

        policy = self._grant_read_caps()
        jobs = EngineeringJobService(self.db, policy=policy, execution_enabled=True, execution_scope=base_scope)
        ok_job = jobs.create("alice", self.ws.id, self.repo.id, self.repo.head_commit, "OK")
        jobs.save_plan("alice", ok_job["id"], self._base_job_plan())
        self.assertTrue(jobs.execution_scope_allows_job("alice", self.ws.id, ok_job["id"]))

        for mismatch in (
            {"creatable_paths": ["ledger_kit/other.py"]},
            {"read_only_context_paths": ["ledger_kit/other.py"]},
            {"implement_before_test": False},
        ):
            with self.subTest(mismatch=mismatch):
                bad_job = jobs.create("alice", self.ws.id, self.repo.id, self.repo.head_commit, "Bad")
                jobs.save_plan("alice", bad_job["id"], self._base_job_plan(**mismatch))
                self.assertFalse(jobs.execution_scope_allows_job("alice", self.ws.id, bad_job["id"]))

    def test_zero_requirements_fails_closed_for_local_engineering(self) -> None:
        empty_proj = self.projects.create_project("alice", self.ws.id, "No Reqs", repository_id=self.repo.id)
        self.projects.add_task(
            "alice", empty_proj.id, "TASK-NO-REQ", "No req task",
            description="Do work without requirements.",
            acceptance_criteria=("Protected tests pass",), workspace_id=self.ws.id,
        )
        provider = _RecordingProvider([self.plan_json])
        lifecycle = _FakeLifecycle(free_ram_bytes=4 * 1024**3, free_vram_bytes=5 * 1024**3)
        backend = _VerifyingFakeBackend()
        sup = self._build_supervisor(provider, execution_enabled=True, lifecycle=lifecycle, backend=backend)
        specs = (
            WorkflowStepSpec("s1", "engineering.plan", {
                "repository_id": self.repo.id, "project_id": empty_proj.id,
                "task_key": "TASK-NO-REQ", "goal": "Add currency conversion",
            }, ()),
            WorkflowStepSpec("s2", "local_engineering", {"goal": "Execute TASK-NO-REQ"}, ("s1",)),
        )
        run = sup.create_run("alice", self.ws.id, "Zero reqs", specs, idempotency_key="zero-reqs")
        run = sup.run_until_pause("alice", self.ws.id, run["id"])
        self.assertEqual(run["state"], "failed")
        self.assertEqual({s["step_key"]: s for s in run["steps"]}["s2"]["error_code"], "project_requirement_unconfirmed")

    def test_forbidden_context_path_and_unknown_protected_context_fail_closed(self) -> None:
        self.projects.set_requirement_status("alice", self.project.id, "REQ-FX-1", "confirmed", workspace_id=self.ws.id)
        lifecycle = _FakeLifecycle(free_ram_bytes=4 * 1024**3, free_vram_bytes=5 * 1024**3)
        backend = _VerifyingFakeBackend()
        sup = self._build_supervisor(_RecordingProvider([]), execution_enabled=True, lifecycle=lifecycle, backend=backend)
        executor = sup.registry._executors["local_engineering"]
        from jarvis_core.workflow_supervisor import StepExecutionContext

        for bad_ro, expected_code in (
            (".github/workflows/ci.yml", "forbidden_context_path_rejected"),
            ("eval/holdouts/secret.py", "forbidden_context_path_rejected"),
            (".env", "forbidden_context_path_rejected"),
            ("tests/test_missing.py", "protected_context_path_invalid"),
        ):
            with self.subTest(bad_ro=bad_ro):
                ctx = StepExecutionContext(
                    actor_id="alice",
                    workspace_id=self.ws.id,
                    run_id="run-ro-check",
                    step_id="step-ro-check",
                    step_key="s2",
                    arguments={"goal": "Check context validation"},
                    prior_results={
                        "s1": {
                            "binding": {
                                "repository_id": self.repo.id,
                                "commit_sha": self.repo.head_commit,
                                "project_id": self.project.id,
                                "task_key": self.task.task_key,
                                "task_revision": self.task.current_task_revision(),
                            },
                            "plan": {
                                "summary": "Test",
                                "proposed_scope": {
                                    "writable_paths": [{"path": "ledger_kit/ledger.py"}],
                                    "creatable_paths": [{"path": "ledger_kit/fx.py"}],
                                    "read_only_context_paths": [{"path": "ledger_kit/models.py"}, {"path": bad_ro}],
                                },
                                "implementation_changes": [],
                                "testing_strategy": {"test_targets": []},
                                "risks": [],
                            },
                        },
                    },
                    cancel_event=Event(),
                )
                outcome = executor.execute(ctx)
                self.assertEqual(outcome.status, "failed")
                self.assertEqual(outcome.error_code, expected_code)

    def test_protected_test_discovery_paginates_past_100_files_and_includes_verification_dir(self) -> None:
        self.projects.set_requirement_status("alice", self.project.id, "REQ-FX-1", "confirmed", workspace_id=self.ws.id)
        # Add 105 alphabetically earlier non-test files plus verification/helpers.py
        for idx in range(105):
            p = self.repo_dir / f"aaa_{idx:03d}.py"
            p.write_text(f"VAL = {idx}\n", encoding="utf-8")
        verif_helper = self.repo_dir / "verification" / "helpers.py"
        verif_helper.parent.mkdir(parents=True, exist_ok=True)
        verif_helper.write_text("HELPER = True\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=self.repo_dir, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "add >100 files and verification helper"], cwd=self.repo_dir, check=True)
        self.repo = self.repos.index("alice", self.ws.id, self.repo.id)

        lifecycle = _FakeLifecycle(free_ram_bytes=4 * 1024**3, free_vram_bytes=5 * 1024**3)
        backend = _VerifyingFakeBackend()
        sup = self._build_supervisor(_RecordingProvider([]), execution_enabled=True, lifecycle=lifecycle, backend=backend)
        executor = sup.registry._executors["local_engineering"]
        from jarvis_core.workflow_supervisor import StepExecutionContext

        ctx = StepExecutionContext(
            actor_id="alice",
            workspace_id=self.ws.id,
            run_id="run-paginate",
            step_id="step-paginate",
            step_key="s2",
            arguments={"goal": "Discover protected tests past 100 files"},
            prior_results={
                "s1": {
                    "binding": {
                        "repository_id": self.repo.id,
                        "commit_sha": self.repo.head_commit,
                        "project_id": self.project.id,
                        "task_key": self.task.task_key,
                        "task_revision": self.task.current_task_revision(),
                    },
                    "plan": {
                        "summary": "Test pagination",
                        "proposed_scope": {
                            "writable_paths": [{"path": "ledger_kit/ledger.py"}],
                            "creatable_paths": [{"path": "ledger_kit/fx.py"}],
                            "read_only_context_paths": [{"path": "ledger_kit/models.py"}],
                        },
                        "implementation_changes": [],
                        "testing_strategy": {"test_targets": ["tests/test_ledger.py"]},
                        "risks": [],
                    },
                },
            },
            cancel_event=Event(),
        )
        outcome = executor.execute(ctx)
        self.assertEqual(outcome.status, "awaiting_approval", outcome.error_code)
        job = self.engineering_jobs.get("alice", self.ws.id, outcome.personal_action_id)
        protected = job["plan"]["project_binding"]["protected_test_paths"]
        self.assertIn("tests/test_ledger.py", protected)
        self.assertIn("verification/helpers.py", protected)

        # >50 protected test files fails closed cleanly instead of truncating
        for idx in range(52):
            tp = self.repo_dir / "tests" / f"test_extra_{idx:02d}.py"
            tp.write_text("import unittest\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=self.repo_dir, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "add >50 protected tests"], cwd=self.repo_dir, check=True)
        self.repo = self.repos.index("alice", self.ws.id, self.repo.id)
        ctx_over = StepExecutionContext(
            actor_id="alice",
            workspace_id=self.ws.id,
            run_id="run-over-50",
            step_id="step-over-50",
            step_key="s2",
            arguments={"goal": "Exceed protected test cap"},
            prior_results={
                "s1": {
                    "binding": {
                        "repository_id": self.repo.id,
                        "commit_sha": self.repo.head_commit,
                        "project_id": self.project.id,
                        "task_key": self.task.task_key,
                        "task_revision": self.task.current_task_revision(),
                    },
                    "plan": {
                        "summary": "Test >50 cap",
                        "proposed_scope": {
                            "writable_paths": [{"path": "ledger_kit/ledger.py"}],
                            "creatable_paths": [{"path": "ledger_kit/fx.py"}],
                            "read_only_context_paths": [{"path": "ledger_kit/models.py"}],
                        },
                        "implementation_changes": [],
                        "testing_strategy": {"test_targets": ["tests/test_ledger.py"]},
                        "risks": [],
                    },
                },
            },
            cancel_event=Event(),
        )
        over_outcome = executor.execute(ctx_over)
        self.assertEqual(over_outcome.status, "failed")
        self.assertEqual(over_outcome.error_code, "protected_test_suite_limit_exceeded")

    def test_invalid_utf8_artifact_fails_closed_during_diff_generation(self) -> None:
        self.projects.set_requirement_status("alice", self.project.id, "REQ-FX-1", "confirmed", workspace_id=self.ws.id)
        provider = _RecordingProvider([self.plan_json, self.impl_json])
        lifecycle = _FakeLifecycle(free_ram_bytes=4 * 1024**3, free_vram_bytes=5 * 1024**3)
        backend = _VerifyingFakeBackend(
            ExecutionResult(0, stdout='JARVIS_TEST_RESULT:{"errors":0,"failures":0,"passed":true,"tests_run":1}\n', simulated=False),
        )
        sup = self._build_supervisor(provider, execution_enabled=True, lifecycle=lifecycle, backend=backend)
        specs = (
            WorkflowStepSpec("s1", "engineering.plan", {
                "repository_id": self.repo.id, "project_id": self.project.id,
                "task_key": "TASK-FX-1", "goal": "Add currency conversion",
            }, ()),
            WorkflowStepSpec("s2", "local_engineering", {"goal": "Execute TASK-FX-1"}, ("s1",)),
        )
        run = sup.create_run("alice", self.ws.id, "Invalid UTF-8 artifact", specs, idempotency_key="bad-utf8")
        run = sup.run_until_pause("alice", self.ws.id, run["id"])
        step = {s["step_key"]: s for s in run["steps"]}["s2"]
        bad_bytes = b"\xff\xfe\x00invalid"
        with patch.object(
            self.engineering_jobs,
            "artifacts",
            return_value=[{"id": "a1", "path": "ledger_kit/fx.py", "content": bad_bytes, "sha256": hashlib.sha256(bad_bytes).hexdigest()}],
        ):
            failed = sup.approve_step("alice", self.ws.id, run["id"], step["id"], sha256=step["approval_sha256"], confirmed=True)
        self.assertEqual(failed["state"], "failed")
        self.assertEqual(failed["error_code"], "engineering_artifact_encoding_invalid")


if __name__ == "__main__":
    unittest.main()
