"""Focused M13-C1 tests for repository-aware engineering planning.

Covers:
1. Valid structured engineering plans grounded in commit-pinned repository evidence.
2. Separate read_only_context_paths, writable_paths, and creatable_paths with
   digest-bound scope validation (never granting execution authorization).
3. Invalid proposed scopes (traversal, overlap, missing snapshot paths,
   existing creatable paths, protected paths, out-of-scope changes, hallucinated symbols).
4. Malformed model output (invalid JSON, duplicate keys, missing/extra keys, bounds).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from jarvis_core.developer import DeveloperRepositoryService
from jarvis_core.intent_tool_dispatcher import IntentToolDispatcher
from jarvis_core.mission_planning import MissionPlanningConfig, MissionPlanningService
from jarvis_core.model_lifecycle import ModelLifecycleCoordinator
from jarvis_core.model_provider import GenerationResult
from jarvis_core.personal_assistant import PersonalAssistantService
from jarvis_core.personal_files import ApprovedFolderMutationAdapter
from jarvis_core.project_intelligence import ProjectIntelligenceService
from jarvis_core.python_engineering import (
    EngineeringModelError,
    REPOSITORY_ENGINEERING_PLAN_RESPONSE_FORMAT,
    parse_repository_engineering_plan,
)
from jarvis_core.repository_intelligence import RepositoryIntelligenceService
from jarvis_core.storage import AccessDenied, Database, Permission, WorkspaceKind
from jarvis_core.workflow_executors import (
    EngineeringPlanStepExecutor,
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


def _valid_plan_payload() -> dict[str, object]:
    return {
        "schema_version": 1,
        "summary": "Add input validation to greet() and extract formatting helper.",
        "relevant_files": [
            {"path": "src/app.py", "reason": "Contains greet() implementation"},
            {"path": "tests/test_app.py", "reason": "Existing unit tests for greet()"},
        ],
        "relevant_symbols": [
            {"path": "src/app.py", "symbol": "greet", "kind": "function"},
        ],
        "requirements": [
            "REQ-1: Reject blank names in greet()",
        ],
        "acceptance_criteria": [
            "greet('') raises ValueError",
            "Existing unit tests continue to pass",
        ],
        "proposed_scope": {
            "read_only_context_paths": ["tests/test_app.py"],
            "writable_paths": ["src/app.py"],
            "creatable_paths": ["src/formatting.py"],
        },
        "implementation_changes": [
            {
                "path": "src/app.py",
                "operation": "modify",
                "summary": "Validate non-empty name and delegate formatting to formatting.py",
                "symbols": ["greet"],
            },
            {
                "path": "src/formatting.py",
                "operation": "create",
                "summary": "Add format_greeting(name) helper",
                "symbols": ["format_greeting"],
            },
        ],
        "testing_strategy": {
            "test_targets": ["tests/test_app.py"],
            "verification_steps": [
                "Run python -m unittest tests/test_app.py to verify valid and invalid inputs.",
            ],
        },
        "acceptance_conditions": [
            "greet('') raises ValueError with a descriptive message.",
            "All tests in tests/test_app.py pass with zero regressions.",
        ],
        "risks": [
            "Callers passing whitespace-only names will now receive ValueError.",
        ],
    }


class RepositoryEngineeringPlanParserTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo_id = "repo-1"
        self.commit_sha = "a" * 40
        self.snapshot_sha = "b" * 64
        self.indexed_digests = {
            "src/app.py": _sha("def greet(name: str) -> str:\n    return f'hi {name}'\n"),
            "src/config.py": _sha("DEBUG = False\n"),
            "tests/test_app.py": _sha("import unittest\n"),
        }
        self.indexed_symbols = {
            "src/app.py": frozenset({"greet"}),
            "src/config.py": frozenset(),
            "tests/test_app.py": frozenset(),
        }

    def test_valid_plan_produces_digest_bound_non_authorizing_scope(self) -> None:
        raw = json.dumps(_valid_plan_payload())
        plan = parse_repository_engineering_plan(
            raw,
            repository_id=self.repo_id,
            commit_sha=self.commit_sha,
            snapshot_sha256=self.snapshot_sha,
            indexed_digests=self.indexed_digests,
            indexed_symbols=self.indexed_symbols,
        )
        self.assertEqual(plan.summary, _valid_plan_payload()["summary"])
        self.assertEqual(plan.proposed_scope.read_only_context_paths, ("tests/test_app.py",))
        self.assertEqual(plan.proposed_scope.writable_paths, ("src/app.py",))
        self.assertEqual(plan.proposed_scope.creatable_paths, ("src/formatting.py",))
        self.assertFalse(plan.proposed_scope.authorization_granted)
        self.assertEqual(len(plan.proposed_scope.scope_sha256), 64)
        self.assertEqual(len(plan.plan_sha256), 64)

        scope_dict = plan.proposed_scope.to_dict()
        self.assertFalse(scope_dict["authorization_granted"])
        self.assertFalse(scope_dict["execution_authorized"])
        self.assertEqual(
            scope_dict["read_only_context_paths"],
            [{"path": "tests/test_app.py", "content_sha256": self.indexed_digests["tests/test_app.py"]}],
        )
        self.assertEqual(
            scope_dict["writable_paths"],
            [{"path": "src/app.py", "content_sha256": self.indexed_digests["src/app.py"]}],
        )
        self.assertEqual(
            scope_dict["creatable_paths"],
            [{"path": "src/formatting.py", "exists_in_snapshot": False}],
        )

    def test_invalid_scopes_are_rejected_fail_closed(self) -> None:
        # 1. Path traversal in creatable_paths
        p1 = _valid_plan_payload()
        p1["proposed_scope"]["creatable_paths"] = ["../escape.py"]
        with self.assertRaises(EngineeringModelError) as err:
            parse_repository_engineering_plan(
                json.dumps(p1),
                repository_id=self.repo_id,
                commit_sha=self.commit_sha,
                snapshot_sha256=self.snapshot_sha,
                indexed_digests=self.indexed_digests,
                indexed_symbols=self.indexed_symbols,
            )
        self.assertEqual(str(err.exception), "proposed_scope_path_invalid")

        # 2. Overlap between read_only_context_paths and writable_paths
        p2 = _valid_plan_payload()
        p2["proposed_scope"]["read_only_context_paths"] = ["src/app.py"]
        with self.assertRaises(EngineeringModelError) as err:
            parse_repository_engineering_plan(
                json.dumps(p2),
                repository_id=self.repo_id,
                commit_sha=self.commit_sha,
                snapshot_sha256=self.snapshot_sha,
                indexed_digests=self.indexed_digests,
                indexed_symbols=self.indexed_symbols,
            )
        self.assertEqual(str(err.exception), "proposed_scope_overlap")

        # 3. Protected test path in writable_paths
        p3 = _valid_plan_payload()
        p3["proposed_scope"]["read_only_context_paths"] = []
        p3["proposed_scope"]["writable_paths"] = ["src/app.py", "tests/test_app.py"]
        with self.assertRaises(EngineeringModelError) as err:
            parse_repository_engineering_plan(
                json.dumps(p3),
                repository_id=self.repo_id,
                commit_sha=self.commit_sha,
                snapshot_sha256=self.snapshot_sha,
                indexed_digests=self.indexed_digests,
                indexed_symbols=self.indexed_symbols,
            )
        self.assertEqual(str(err.exception), "proposed_scope_protected_path")

        # 4. Protected path in creatable_paths
        p4 = _valid_plan_payload()
        p4["proposed_scope"]["creatable_paths"] = ["tests/test_new.py"]
        with self.assertRaises(EngineeringModelError) as err:
            parse_repository_engineering_plan(
                json.dumps(p4),
                repository_id=self.repo_id,
                commit_sha=self.commit_sha,
                snapshot_sha256=self.snapshot_sha,
                indexed_digests=self.indexed_digests,
                indexed_symbols=self.indexed_symbols,
            )
        self.assertEqual(str(err.exception), "proposed_scope_protected_path")

        # 5. Writable path missing from commit-pinned snapshot
        p5 = _valid_plan_payload()
        p5["proposed_scope"]["writable_paths"] = ["src/app.py", "src/missing.py"]
        with self.assertRaises(EngineeringModelError) as err:
            parse_repository_engineering_plan(
                json.dumps(p5),
                repository_id=self.repo_id,
                commit_sha=self.commit_sha,
                snapshot_sha256=self.snapshot_sha,
                indexed_digests=self.indexed_digests,
                indexed_symbols=self.indexed_symbols,
            )
        self.assertEqual(str(err.exception), "proposed_scope_path_not_in_snapshot")

        # 6. Creatable path already exists in commit-pinned snapshot (exact and case-insensitive Windows collision)
        for existing_variant in ("src/config.py", "src/CONFIG.py"):
            p6 = _valid_plan_payload()
            p6["proposed_scope"]["creatable_paths"] = [existing_variant]
            with self.assertRaises(EngineeringModelError) as err:
                parse_repository_engineering_plan(
                    json.dumps(p6),
                    repository_id=self.repo_id,
                    commit_sha=self.commit_sha,
                    snapshot_sha256=self.snapshot_sha,
                    indexed_digests=self.indexed_digests,
                    indexed_symbols=self.indexed_symbols,
                )
            self.assertEqual(str(err.exception), "creatable_path_already_exists")

        # 7. Implementation change targeting path outside matching scope
        p7 = _valid_plan_payload()
        p7["implementation_changes"][0]["path"] = "src/config.py"
        with self.assertRaises(EngineeringModelError) as err:
            parse_repository_engineering_plan(
                json.dumps(p7),
                repository_id=self.repo_id,
                commit_sha=self.commit_sha,
                snapshot_sha256=self.snapshot_sha,
                indexed_digests=self.indexed_digests,
                indexed_symbols=self.indexed_symbols,
            )
        self.assertEqual(str(err.exception), "implementation_change_outside_scope")

        # 8. Hallucinated symbol not in indexed snapshot
        p8 = _valid_plan_payload()
        p8["relevant_symbols"] = [{"path": "src/app.py", "symbol": "nonexistent_fn", "kind": "function"}]
        with self.assertRaises(EngineeringModelError) as err:
            parse_repository_engineering_plan(
                json.dumps(p8),
                repository_id=self.repo_id,
                commit_sha=self.commit_sha,
                snapshot_sha256=self.snapshot_sha,
                indexed_digests=self.indexed_digests,
                indexed_symbols=self.indexed_symbols,
            )
        self.assertEqual(str(err.exception), "relevant_symbol_not_in_snapshot")

    def test_malformed_model_output_is_rejected(self) -> None:
        cases = [
            ("not json at all", "model_output_invalid"),
            ('{"schema_version":1,"schema_version":1}', "duplicate_json_key"),
            (json.dumps({**_valid_plan_payload(), "extra_key": True}), "model_output_schema_invalid"),
            (json.dumps({**_valid_plan_payload(), "schema_version": 2}), "model_output_schema_invalid"),
            (json.dumps({**_valid_plan_payload(), "implementation_changes": []}), "implementation_changes_missing"),
            (json.dumps({**_valid_plan_payload(), "acceptance_conditions": []}), "acceptance_conditions_missing"),
        ]
        for raw, expected_code in cases:
            with self.subTest(expected_code=expected_code):
                with self.assertRaises(EngineeringModelError) as err:
                    parse_repository_engineering_plan(
                        raw,
                        repository_id=self.repo_id,
                        commit_sha=self.commit_sha,
                        snapshot_sha256=self.snapshot_sha,
                        indexed_digests=self.indexed_digests,
                        indexed_symbols=self.indexed_symbols,
                    )
                self.assertEqual(str(err.exception), expected_code)


class _ScriptedProvider:
    timeout = 30.0

    def __init__(self, responses: list[str] | None = None, *, on_generate=None) -> None:
        self.responses = list(responses or [])
        self.calls: list[tuple[str, str, dict[str, object]]] = []
        self._on_generate = on_generate

    def generate(self, prompt: str, model: str, **kwargs: object) -> GenerationResult:
        self.calls.append((prompt, model, dict(kwargs)))
        if self._on_generate is not None:
            self._on_generate(prompt, model, kwargs)
        if not self.responses:
            raise AssertionError("No scripted provider responses remaining")
        return GenerationResult(text=self.responses.pop(0), model=model, done=True)


class _FakeModelLifecycle(ModelLifecycleCoordinator):
    def __init__(self, context_length: int | None = 8192) -> None:
        self._ctx = context_length

    def active_context_length(self, model_id: str | None = None) -> int | None:
        return self._ctx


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


class EngineeringPlanWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db = Database(self.root / "jarvis.db")
        self.db.initialize()
        self.workspace = self.db.create_workspace("Engineering WS", WorkspaceKind.PROJECT, "alice")
        self.other_ws = self.db.create_workspace("Other WS", WorkspaceKind.PROJECT, "bob")

        self.approved_dir = self.root / "approved"
        self.approved_dir.mkdir()
        self.approved_root = self.db.register_approved_root("alice", self.workspace.id, self.approved_dir)

        self.repo_dir = self.approved_dir / "atlas-service"
        self.initial_commit = _init_git_repo(
            self.repo_dir,
            {
                "src/app.py": "def greet(name: str) -> str:\n    return f'hello {name}'\n",
                "src/config.py": "DEFAULT_LOCALE = 'en'\n",
                "tests/test_app.py": (
                    "import unittest\n"
                    "from src.app import greet\n\n"
                    "class TestApp(unittest.TestCase):\n"
                    "    def test_greet(self):\n"
                    "        self.assertEqual(greet('world'), 'hello world')\n"
                ),
            },
        )
        self.repos = DeveloperRepositoryService(self.db)
        registered = self.repos.register(
            "alice", self.workspace.id, self.approved_root.id, self.repo_dir, confirmed=True
        )
        self.repo = self.repos.index("alice", self.workspace.id, registered.id)
        self.repo_intel = RepositoryIntelligenceService(self.db, self.repos)

        self.projects = ProjectIntelligenceService(self.db)
        self.project = self.projects.create_project(
            "alice",
            self.workspace.id,
            "Atlas Platform",
            description="Core greeting service",
            repository_id=self.repo.id,
        )
        self.projects.add_requirement(
            "alice",
            self.project.id,
            "REQ-1",
            "functional",
            "Validate greeting names",
            description="Reject empty or whitespace-only names in greet().",
            workspace_id=self.workspace.id,
        )
        self.task = self.projects.add_task(
            "alice",
            self.project.id,
            "TASK-1",
            "Harden greet() input validation",
            description="Validate name in src/app.py and extract formatting helper.",
            acceptance_criteria=("greet('') raises ValueError", "Existing tests pass"),
            workspace_id=self.workspace.id,
        )

        # Other workspace repo & project for cross-workspace isolation tests
        self.other_approved = self.root / "other_approved"
        self.other_approved.mkdir()
        self.other_root = self.db.register_approved_root("bob", self.other_ws.id, self.other_approved)
        self.other_repo_dir = self.other_approved / "secret-repo"
        _init_git_repo(self.other_repo_dir, {"src/secret.py": "SECRET = 1\n"})
        other_reg = self.repos.register(
            "bob", self.other_ws.id, self.other_root.id, self.other_repo_dir, confirmed=True
        )
        self.other_repo = self.repos.index("bob", self.other_ws.id, other_reg.id)

        self.provider = _ScriptedProvider()
        self.model_lifecycle = _FakeModelLifecycle(8192)
        self.mission_planner = MissionPlanningService(
            provider=self.provider,
            model="qwen3.5-4b",
            repositories=self.repos,
            config=MissionPlanningConfig(
                context_window_tokens=8192,
                reserved_output_tokens=2048,
                max_output_tokens=2048,
            ),
        )
        self.folder_adapter = ApprovedFolderMutationAdapter(self.db)
        self.assistant = PersonalAssistantService(self.db)
        self.action_dispatcher = None
        self.intent_dispatcher = IntentToolDispatcher(
            self.db,
            self.projects,
            self.repos,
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
            model_lifecycle=self.model_lifecycle,
        )
        self.supervisor = WorkflowSupervisor(
            database=self.db,
            registry=self.registry,
            intent_dispatcher=self.intent_dispatcher,
            provider=self.provider,
            model="qwen3.5-4b",
            scheduler=LogicalAgentScheduler(None),
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_valid_repository_engineering_plan_workflow_is_pinned_bounded_and_read_only(self) -> None:
        self.provider.responses.append(json.dumps(_valid_plan_payload()))
        specs = (
            WorkflowStepSpec("s1", "project.get", {"project_id": self.project.id}, ()),
            WorkflowStepSpec("s2", "repository.analyze", {"repository_id": self.repo.id}, ("s1",)),
            WorkflowStepSpec(
                "s3",
                "engineering.plan",
                {
                    "repository_id": self.repo.id,
                    "project_id": self.project.id,
                    "task_key": "TASK-1",
                    "goal": "Implement greet() input validation and formatting helper",
                    "expected_commit": self.repo.head_commit,
                    "expected_task_revision": self.task.current_task_revision(),
                },
                ("s1", "s2"),
            ),
        )
        run = self.supervisor.create_run(
            "alice", self.workspace.id, "Plan TASK-1", specs, idempotency_key="m13c1-valid"
        )
        run = self.supervisor.run_until_pause("alice", self.workspace.id, run["id"])
        self.assertEqual(run["state"], "completed")
        self.assertEqual(run["inference_calls_used"], 1)

        step = {s["step_key"]: s for s in run["steps"]}["s3"]
        self.assertEqual(step["state"], "succeeded")
        res = step["result"]
        self.assertFalse(res["approved"])
        self.assertFalse(res["executed"])
        self.assertFalse(res["execution_authorized"])
        self.assertFalse(res["scope_grants_execution"])
        self.assertTrue(res["read_only_planning"])

        # Commit-pinned & task-revision-bound
        binding = res["binding"]
        self.assertEqual(binding["repository_id"], self.repo.id)
        self.assertEqual(binding["commit_sha"], self.repo.head_commit)
        self.assertEqual(binding["project_id"], self.project.id)
        self.assertEqual(binding["task_key"], "TASK-1")
        self.assertEqual(binding["task_revision"], self.task.current_task_revision())
        self.assertEqual(len(binding["binding_sha256"]), 64)

        # Scope digests & non-authorization
        scope = res["plan"]["proposed_scope"]
        self.assertFalse(scope["authorization_granted"])
        self.assertFalse(scope["execution_authorized"])
        self.assertEqual([x["path"] for x in scope["writable_paths"]], ["src/app.py"])
        self.assertEqual([x["path"] for x in scope["creatable_paths"]], ["src/formatting.py"])
        self.assertEqual([x["path"] for x in scope["read_only_context_paths"]], ["tests/test_app.py"])

        # 8192-token budget alignment & output reserve
        prov = res["provenance"]
        self.assertEqual(prov["context_window_tokens"], 8192)
        self.assertEqual(prov["reserved_output_tokens"], 2048)
        self.assertEqual(prov["input_budget_tokens"], 6144)
        self.assertLessEqual(prov["estimated_input_tokens"], prov["input_budget_tokens"])

        # Repository remained completely read-only (no created/modified files)
        self.assertFalse((self.repo_dir / "src/formatting.py").exists())
        status = subprocess.check_output(["git", "status", "--porcelain"], cwd=self.repo_dir, text=True)
        self.assertEqual(status.strip(), "")

    def test_stale_commit_and_drifted_head_are_rejected_without_model_call(self) -> None:
        # 1. Explicit expected_commit mismatch
        specs = (
            WorkflowStepSpec(
                "s1",
                "engineering.plan",
                {
                    "repository_id": self.repo.id,
                    "goal": "Plan greet() validation",
                    "expected_commit": "0" * 40,
                },
                (),
            ),
        )
        run = self.supervisor.create_run("alice", self.workspace.id, "Stale expected commit", specs, idempotency_key="stale-c1")
        run = self.supervisor.run_until_pause("alice", self.workspace.id, run["id"])
        self.assertEqual(run["state"], "failed")
        self.assertEqual(run["steps"][0]["error_code"], "repository_snapshot_stale")
        self.assertEqual(len(self.provider.calls), 0)

        # 2. On-disk git HEAD advances after indexing
        (self.repo_dir / "src/config.py").write_text("DEFAULT_LOCALE = 'ar'\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=self.repo_dir, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "advance head"], cwd=self.repo_dir, check=True)

        specs2 = (
            WorkflowStepSpec(
                "s1",
                "engineering.plan",
                {"repository_id": self.repo.id, "goal": "Plan greet() validation"},
                (),
            ),
        )
        run2 = self.supervisor.create_run("alice", self.workspace.id, "Drifted head", specs2, idempotency_key="stale-c2")
        run2 = self.supervisor.run_until_pause("alice", self.workspace.id, run2["id"])
        self.assertEqual(run2["state"], "failed")
        self.assertEqual(run2["steps"][0]["error_code"], "repository_snapshot_stale")
        self.assertEqual(len(self.provider.calls), 0)

    def test_stale_task_revision_before_and_during_inference_is_rejected(self) -> None:
        # 1. Stale expected_task_revision before model call
        specs = (
            WorkflowStepSpec(
                "s1",
                "engineering.plan",
                {
                    "repository_id": self.repo.id,
                    "project_id": self.project.id,
                    "task_key": "TASK-1",
                    "goal": "Plan TASK-1",
                    "expected_task_revision": "f" * 64,
                },
                (),
            ),
        )
        run = self.supervisor.create_run("alice", self.workspace.id, "Stale rev", specs, idempotency_key="stale-t1")
        run = self.supervisor.run_until_pause("alice", self.workspace.id, run["id"])
        self.assertEqual(run["state"], "failed")
        self.assertEqual(run["steps"][0]["error_code"], "project_task_revision_stale")
        self.assertEqual(len(self.provider.calls), 0)

        # 2. Task mutates concurrently during model inference -> post-inference recheck fails closed
        def _mutate_task(_prompt, _model, _kwargs) -> None:
            self.projects.update_task(
                "alice",
                self.project.id,
                "TASK-1",
                commit_refs=("1" * 40,),
                workspace_id=self.workspace.id,
            )

        mutating_provider = _ScriptedProvider([json.dumps(_valid_plan_payload())], on_generate=_mutate_task)
        planner = MissionPlanningService(
            provider=mutating_provider,
            model="qwen3.5-4b",
            repositories=self.repos,
            config=MissionPlanningConfig(context_window_tokens=8192, reserved_output_tokens=2048, max_output_tokens=2048),
        )
        reg = build_default_workflow_registry(
            database=self.db,
            intent_dispatcher=self.intent_dispatcher,
            mission_planner=planner,
            assistant=self.assistant,
            folder_adapter=self.folder_adapter,
            action_dispatcher=self.action_dispatcher,
            model_lifecycle=self.model_lifecycle,
        )
        sup = WorkflowSupervisor(
            database=self.db,
            registry=reg,
            intent_dispatcher=self.intent_dispatcher,
            provider=mutating_provider,
            model="qwen3.5-4b",
            scheduler=LogicalAgentScheduler(None),
        )
        specs2 = (
            WorkflowStepSpec(
                "s1",
                "engineering.plan",
                {
                    "repository_id": self.repo.id,
                    "project_id": self.project.id,
                    "task_key": "TASK-1",
                    "goal": "Plan TASK-1",
                },
                (),
            ),
        )
        run2 = sup.create_run("alice", self.workspace.id, "Mid-flight task edit", specs2, idempotency_key="stale-t2")
        run2 = sup.run_until_pause("alice", self.workspace.id, run2["id"])
        self.assertEqual(run2["state"], "failed")
        self.assertEqual(run2["steps"][0]["error_code"], "project_task_revision_stale")

    def test_permission_enforcement_blocks_cross_workspace_and_revoked_read(self) -> None:
        # 1. Cross-workspace repository_id rejected at creation
        specs = (
            WorkflowStepSpec(
                "s1",
                "engineering.plan",
                {"repository_id": self.other_repo.id, "goal": "Inspect bob's repo"},
                (),
            ),
        )
        with self.assertRaises(WorkflowError) as err:
            self.supervisor.create_run("alice", self.workspace.id, "Cross ws", specs, idempotency_key="perm-1")
        self.assertEqual(err.exception.code, "resource_not_authorized")
        self.assertEqual(err.exception.status_code, 403)

        # 2. Revoked READ permission before execution fails closed without calling model
        specs2 = (
            WorkflowStepSpec(
                "s1",
                "engineering.plan",
                {"repository_id": self.repo.id, "goal": "Plan greet()"},
                (),
            ),
        )
        run = self.supervisor.create_run("alice", self.workspace.id, "Revoke test", specs2, idempotency_key="perm-2")
        with self.db._connection() as conn:
            conn.execute(
                "DELETE FROM workspace_permissions WHERE workspace_id=? AND principal_id=? AND permission=?",
                (self.workspace.id, "alice", Permission.READ.value),
            )
            conn.commit()
        with self.assertRaises(AccessDenied):
            self.supervisor.run_until_pause("alice", self.workspace.id, run["id"])
        self.assertEqual(len(self.provider.calls), 0)

    def test_malformed_model_output_in_workflow_fails_closed_without_fallback(self) -> None:
        self.provider.responses.extend([
            '{"schema_version": 1, "unexpected": true}',
            '{"schema_version": 1, "unexpected": true}',
        ])
        specs = (
            WorkflowStepSpec(
                "s1",
                "engineering.plan",
                {"repository_id": self.repo.id, "goal": "Plan greet() validation"},
                (),
            ),
            WorkflowStepSpec("s2", "workspace.current", {}, ("s1",)),
        )
        run = self.supervisor.create_run("alice", self.workspace.id, "Malformed model output", specs, idempotency_key="bad-model-1")
        run = self.supervisor.run_until_pause("alice", self.workspace.id, run["id"])
        self.assertEqual(run["state"], "failed")
        self.assertEqual(run["error_code"], "model_output_schema_invalid")
        by_key = {s["step_key"]: s for s in run["steps"]}
        self.assertEqual(by_key["s1"]["state"], "failed")
        self.assertEqual(by_key["s1"]["error_code"], "model_output_schema_invalid")
        self.assertEqual(by_key["s2"]["state"], "blocked_upstream")

    def test_failed_run_surfaces_unindexed_relevant_file_reason(self) -> None:
        invalid_plan = _valid_plan_payload()
        invalid_plan["relevant_files"].append({
            "path": "src/new_module.py",
            "reason": "Proposed new implementation file",
        })
        response = json.dumps(invalid_plan)
        self.provider.responses.extend([response, response])
        specs = (
            WorkflowStepSpec(
                "s1",
                "engineering.plan",
                {"repository_id": self.repo.id, "goal": "Create a new module"},
                (),
            ),
        )

        run = self.supervisor.create_run(
            "alice", self.workspace.id, "Unindexed relevant file", specs,
            idempotency_key="unindexed-relevant-file",
        )
        run = self.supervisor.run_until_pause("alice", self.workspace.id, run["id"])

        self.assertEqual(run["state"], "failed")
        self.assertEqual(run["error_code"], "relevant_file_not_in_snapshot")
        self.assertEqual(run["steps"][0]["error_code"], "relevant_file_not_in_snapshot")
        events = self.supervisor.events("alice", self.workspace.id, run["id"])
        failed_event = next(event for event in events if event["event_type"] == "step.failed")
        self.assertEqual(failed_event["detail"]["error_code"], "relevant_file_not_in_snapshot")

    def test_unindexed_new_file_retry_guides_model_to_creatable_scope(self) -> None:
        invalid_plan = _valid_plan_payload()
        invalid_plan["relevant_files"].append({
            "path": "src/new_module.py",
            "reason": "New module to create",
        })
        self.provider.responses.extend([
            json.dumps(invalid_plan),
            json.dumps(_valid_plan_payload()),
        ])
        specs = (
            WorkflowStepSpec(
                "s1",
                "engineering.plan",
                {"repository_id": self.repo.id, "goal": "Create a new helper module"},
                (),
            ),
        )

        run = self.supervisor.create_run(
            "alice", self.workspace.id, "Repair new-file classification", specs,
            idempotency_key="repair-new-file-classification",
        )
        run = self.supervisor.run_until_pause("alice", self.workspace.id, run["id"])

        self.assertEqual(run["state"], "completed")
        self.assertEqual(run["steps"][0]["state"], "succeeded")
        self.assertEqual(len(self.provider.calls), 2)
        repair_prompt = self.provider.calls[1][0]
        self.assertIn("relevant_file_not_in_snapshot", repair_prompt)
        self.assertIn("creatable_paths", repair_prompt)
        self.assertIn("remove every unindexed/new path", repair_prompt.lower())
        system_prompt = self.provider.calls[1][2]["system_prompt"]
        self.assertIn("Classify paths by snapshot existence", system_prompt)
        schema = REPOSITORY_ENGINEERING_PLAN_RESPONSE_FORMAT["json_schema"]["schema"]
        self.assertIn("existing files only", schema["properties"]["relevant_files"]["description"].lower())
        self.assertIn("proposed new", schema["properties"]["proposed_scope"]["properties"]["creatable_paths"]["description"].lower())

    def test_context_budget_bounds_large_repo_and_fails_closed_when_window_too_small(self) -> None:
        # Add many large files to exceed max_context_chars and verify trimming keeps input <= budget
        for i in range(8):
            (self.repo_dir / f"src/extra_{i}.py").write_text(
                f"def helper_{i}():\n    return '{'x' * 1500}'\n",
                encoding="utf-8",
            )
        subprocess.run(["git", "add", "."], cwd=self.repo_dir, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "add large files"], cwd=self.repo_dir, check=True)
        self.repo = self.repos.index("alice", self.workspace.id, self.repo.id)

        self.provider.responses.append(json.dumps(_valid_plan_payload()))
        specs = (
            WorkflowStepSpec(
                "s1",
                "engineering.plan",
                {"repository_id": self.repo.id, "goal": "Plan greet() validation"},
                (),
            ),
        )
        run = self.supervisor.create_run("alice", self.workspace.id, "Large repo budget", specs, idempotency_key="budget-1")
        run = self.supervisor.run_until_pause("alice", self.workspace.id, run["id"])
        self.assertEqual(run["state"], "completed")
        prov = run["steps"][0]["result"]["provenance"]
        self.assertEqual(prov["context_window_tokens"], 8192)
        self.assertEqual(prov["reserved_output_tokens"], 2048)
        self.assertLessEqual(prov["estimated_input_tokens"], prov["input_budget_tokens"])
        self.assertGreater(prov["omitted_file_count"] + prov["truncated_file_count"], 0)

        # Tiny context window (e.g., 2048 ctx with 1800 reserve -> 248 input tokens) must fail closed
        tight_executor = EngineeringPlanStepExecutor(
            database=self.db,
            projects=self.projects,
            repositories=self.repos,
            repository_intelligence=self.repo_intel,
            mission_planner=self.mission_planner,
            model_lifecycle=_FakeModelLifecycle(2048),
            reserved_output_tokens=1800,
        )
        self.registry.register(tight_executor)
        run2 = self.supervisor.create_run("alice", self.workspace.id, "Too tight", specs, idempotency_key="budget-2")
        run2 = self.supervisor.run_until_pause("alice", self.workspace.id, run2["id"])
        self.assertEqual(run2["state"], "failed")
        self.assertEqual(run2["steps"][0]["error_code"], "context_budget_exceeded")
        self.assertEqual(len(self.provider.calls), 1)  # Still only the 1 call from budget-1

    def test_m09_local_engineering_gate_remains_blocked_after_valid_plan(self) -> None:
        self.provider.responses.append(json.dumps(_valid_plan_payload()))
        specs = (
            WorkflowStepSpec(
                "s1",
                "engineering.plan",
                {"repository_id": self.repo.id, "goal": "Plan greet() validation"},
                (),
            ),
            WorkflowStepSpec(
                "s2",
                "local_engineering",
                {"goal": "Execute the plan"},
                ("s1",),
            ),
        )
        run = self.supervisor.create_run("alice", self.workspace.id, "Plan then gated exec", specs, idempotency_key="gate-1")
        run = self.supervisor.run_until_pause("alice", self.workspace.id, run["id"])
        self.assertEqual(run["state"], "failed")
        by_key = {s["step_key"]: s for s in run["steps"]}
        self.assertEqual(by_key["s1"]["state"], "succeeded")
        self.assertEqual(by_key["s2"]["state"], "blocked_gated")
        self.assertEqual(by_key["s2"]["error_code"], "production_execution_disabled")


if __name__ == "__main__":
    unittest.main()
