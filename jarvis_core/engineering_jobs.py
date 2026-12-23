"""Durable, workspace-scoped lifecycle for authenticated engineering jobs.

This service records approval and job state; it does not make real execution
available. Execution remains gated by the separate M09 isolation decision.
"""
from __future__ import annotations

from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import hashlib
import inspect
import json
import re
import threading
from typing import Callable
from uuid import uuid4

from .coding_agents import (
    AgentTaskInput, CodingCapability, CodingCapabilityPolicy,
    CodingTaskService,
)
from .engineering_runtime import (
    ArtifactEntry, EngineeringRuntimeError, EngineeringSupervisor, ExecutionResult, PythonCommand,
    PythonCommandRequest, ResourceLimits, authorize_execution, validate_artifacts,
    validate_command,
)
from .docker_execution import RestrictedDockerBackend
from .python_engineering import LocalPythonEngineeringAdapter, SAFE_PLANNING_MODEL_ERROR_CODES
from .project_intelligence import ProjectIntelligenceService
from .storage import AccessDenied, Database, Permission


_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_JOB_STATES = frozenset({"planning", "plan_ready", "authorized", "running",
                         "cancelling", "completed", "failed", "cancelled",
                         "interrupted", "quarantined"})
_SAFE_PLANNING_FAILURE_REASONS = frozenset({
    "access_denied", "active_task_limit", "coding_capability_denied",
    "engineering_model_error", "engineering_plan_failed", "engineering_plan_invalid",
    "engineering_scope_snapshot_mismatch", "planner_model_selection_mismatch",
    "indexed_source_unavailable", "local_model_unavailable", "project_task_unavailable",
    "project_repository_unavailable", "project_task_not_actionable",
    "project_task_already_has_coding_task", "linked_coding_task_job_unavailable",
    "failed_planning_job_not_recoverable", "linked_coding_task_not_recoverable",
    "planning_retry_limit_reached",
    "project_task_revision_stale", "project_task_acceptance_stale",
    "protected_test_path_rejected", "protected_test_scope_required",
    "protected_test_snapshot_stale", "protected_test_suite_unavailable",
    "protected_test_suite_limit_exceeded",
    "repository_permission_denied", "repository_snapshot_stale", "repository_unavailable",
    "task_expired", "task_not_proposable", "task_unavailable",
    *SAFE_PLANNING_MODEL_ERROR_CODES,
})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"))


def _approval_digest(*, job_id: str, principal_id: str, workspace_id: str,
                     repository_id: str, base_commit: str, plan_sha256: str,
                     commands_json: str, limits_json: str, expires_at: str) -> str:
    return hashlib.sha256(_json({
        "job_id": job_id, "principal_id": principal_id,
        "workspace_id": workspace_id, "repository_id": repository_id,
        "base_commit": base_commit, "plan_sha256": plan_sha256,
        "commands": json.loads(commands_json), "limits": json.loads(limits_json),
        "expires_at": expires_at,
    }).encode("utf-8")).hexdigest()


_FORBIDDEN_SCOPE_PARTS = frozenset({"eval", "holdouts", ".git", ".env", ".github"})
_PROTECTED_TEST_PARTS = frozenset({"test", "tests", "verification", "verifications"})


def _is_forbidden_write_path(path: str) -> bool:
    parts = path.replace("\\", "/").casefold().split("/")
    name = parts[-1] if parts else ""
    return (
        any(part in _FORBIDDEN_SCOPE_PARTS or part in _PROTECTED_TEST_PARTS for part in parts)
        or name.startswith("test_")
        or name.endswith("_test.py")
        or name in {"conftest.py", "pytest.ini", "tox.ini"}
    )


def _test_source_path(path: str) -> bool:
    parts = path.replace("\\", "/").casefold().split("/")
    name = parts[-1] if parts else ""
    if any(part in _FORBIDDEN_SCOPE_PARTS for part in parts):
        return False
    return (
        any(part in _PROTECTED_TEST_PARTS for part in parts)
        or (name.startswith("test_") and name.endswith(".py"))
        or name.endswith("_test.py")
        or name in {"conftest.py", "pytest.ini", "tox.ini"}
    )


def _source_set_digest(sources) -> str:
    return hashlib.sha256(json.dumps(
        sorted((source.relative_path, source.content_sha256) for source in sources),
        separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def _artifact_set_digest(entries: tuple[ArtifactEntry, ...]) -> str:
    return hashlib.sha256(json.dumps(
        sorted(
            (entry.path, hashlib.sha256(entry.content).hexdigest())
            for entry in entries
        ),
        separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def _unittest_outcome(result: ExecutionResult) -> dict[str, object]:
    text = result.stdout + "\n" + result.stderr
    markers = re.findall(r"^JARVIS_TEST_RESULT:(\{[^\r\n]+\})\s*$", text, re.M)
    observation: dict[str, object] = {}
    if len(markers) == 1:
        try:
            decoded = json.loads(markers[0])
            if (type(decoded) is dict and set(decoded) == {
                    "tests_run", "failures", "errors", "passed"
                } and type(decoded["tests_run"]) is int
                    and type(decoded["failures"]) is int
                    and type(decoded["errors"]) is int
                    and type(decoded["passed"]) is bool):
                observation = decoded
        except ValueError:
            observation = {}
    tests_run = int(observation.get("tests_run", 0))
    failures = int(observation.get("failures", 0))
    errors = int(observation.get("errors", 0))
    passed = bool(
        result.exit_code == 0 and not result.simulated
        and tests_run > 0 and failures == 0 and errors == 0
        and observation.get("passed") is True
    )
    return {
        "tests_run": tests_run,
        "failures": failures,
        "errors": errors,
        "exit_code": result.exit_code,
        "simulated": result.simulated,
        "passed": passed,
        "tested_artifact_sha256": result.tested_artifact_sha256,
    }


class EngineeringJobError(RuntimeError):
    """Stable, non-sensitive engineering job error."""


class EngineeringJobService:
    """Transactional persisted jobs, exact human approvals, and stale-worker fencing."""

    def __init__(self, database: Database, tasks: CodingTaskService | None = None,
                 policy: CodingCapabilityPolicy | None = None, *,
                 execution_enabled: bool = False,
                 execution_scope: dict[str, object] | None = None) -> None:
        if type(execution_enabled) is not bool:
            raise ValueError("engineering_execution_gate_invalid")
        if execution_scope is not None and not execution_enabled:
            raise ValueError("execution_scope_requires_explicit_execution_gate")
        if execution_scope is not None:
            if (
                type(execution_scope) is not dict
                or not {
                     "selected_model", "task_title", "acceptance_criteria",
                    "task_description", "criterion_command_map",
                    "allowed_paths", "protected_test_paths",
                    "implementation_base_sha256", "protected_test_sha256",
                    "max_wall_seconds", "max_memory_bytes", "max_process_count",
                    "max_cpu_seconds", "max_writable_bytes", "max_output_bytes",
                } <= set(execution_scope)
            ):
                raise ValueError("engineering_execution_scope_invalid")
            if "creatable_paths" in execution_scope and (
                type(execution_scope["creatable_paths"]) is not list
                or any(not isinstance(p, str) for p in execution_scope["creatable_paths"])
            ):
                raise ValueError("engineering_execution_scope_invalid")
            if "read_only_context_paths" in execution_scope and (
                type(execution_scope["read_only_context_paths"]) is not list
                or any(not isinstance(p, str) for p in execution_scope["read_only_context_paths"])
            ):
                raise ValueError("engineering_execution_scope_invalid")
            if "implement_before_test" in execution_scope and type(execution_scope["implement_before_test"]) is not bool:
                raise ValueError("engineering_execution_scope_invalid")
        self.db = database
        self.tasks = tasks or CodingTaskService(database)
        self.policy = policy or CodingCapabilityPolicy(database)
        self._active: dict[str, tuple[int, threading.Event, object | None, threading.Event]] = {}
        self._lock = threading.RLock()
        self.execution_enabled = execution_enabled
        self.execution_scope = dict(execution_scope) if execution_scope is not None else None

    @staticmethod
    def _payload(row) -> dict[str, object]:
        return {
            "id": row["id"], "workspace_id": row["workspace_id"],
            "repository_id": row["repository_id"], "principal_id": row["principal_id"],
            "coding_task_id": row["coding_task_id"], "base_commit": row["base_commit"],
            "objective": row["objective"], "plan": json.loads(row["plan_json"])
                if row["plan_json"] else None,
            "plan_sha256": row["plan_sha256"], "commands": json.loads(row["commands_json"]),
            "limits": json.loads(row["limits_json"]), "state": row["state"],
            "approved": row["approval_by"] is not None,
            "authorization_sha256": row["authorization_sha256"],
            "authorization_expires_at": row["authorization_expires_at"],
            "authorization_consumed": row["authorization_consumed_at"] is not None,
            "cancel_requested": bool(row["cancel_requested"]),
            "revocation_reason": row["revocation_reason"],
            "cleanup_state": row["cleanup_state"],
            "progress": json.loads(row["progress_json"]),
            "results": json.loads(row["results_json"]),
            "worker_generation": row["worker_generation"],
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }

    def _event(self, connection, row, event: str, metadata: dict[str, object] | None = None) -> None:
        connection.execute(
            "INSERT INTO engineering_job_events(job_id,workspace_id,principal_id,event_type,metadata_json,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (row["id"], row["workspace_id"], row["principal_id"], event,
             _json(metadata or {}), _now()),
        )

    def create(self, principal_id: str, workspace_id: str, repository_id: str,
               base_commit: str, objective: str) -> dict[str, object]:
        if (not isinstance(objective, str) or not objective.strip() or len(objective) > 4000
                or "\x00" in objective):
            raise ValueError("engineering_objective_invalid")
        # Reuse the existing scoped repository/coding task checks. Execution is
        # deliberately absent from this requested capability manifest.
        task = self.tasks.create_task(
            principal_id, workspace_id, repository_id, base_commit, objective,
            requested_capabilities=[CodingCapability.READ_REPOSITORY_METADATA,
                                    CodingCapability.READ_INDEXED_SOURCE],
        )
        job_id = uuid4().hex
        now = _now()
        commands = [{"command": PythonCommand.UNITTEST.value, "arguments": []}]
        limits = asdict(ResourceLimits())
        self.db.initialize()
        try:
            with self.db._connection() as connection:
                self.db._begin(connection)
                Database._require_access(connection, principal_id, workspace_id, Permission.READ)
                connection.execute(
                    "INSERT INTO engineering_jobs(id,workspace_id,repository_id,principal_id,coding_task_id,base_commit,objective,commands_json,limits_json,state,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,'planning',?,?)",
                    (job_id, workspace_id, repository_id, principal_id, task.id, base_commit,
                     objective.strip(), _json(commands), _json(limits), now, now),
                )
                row = connection.execute("SELECT * FROM engineering_jobs WHERE id=?", (job_id,)).fetchone()
                self._event(connection, row, "job_created", {"base_commit": base_commit})
                Database._insert_audit(connection, workspace_id, principal_id,
                                        "engineering.job_created", "engineering_job", job_id,
                                        {"repository_id": repository_id, "base_commit": base_commit})
                result = self._payload(row)
                self.db._commit(connection)
                return result
        except Exception:
            # Keep the existing coding-task audit history; mark its task as
            # cancelled if creation of the corresponding durable job failed.
            try:
                self.tasks.cancel_task(principal_id, task.id)
            except Exception:
                pass
            raise

    def save_plan(self, principal_id: str, job_id: str, plan: dict[str, object]) -> dict[str, object]:
        allowed_plan_keys = {
            "summary", "steps", "risks", "test_targets",
            "model_selection", "project_binding",
        }
        if (type(plan) is not dict or not {"summary", "steps", "risks", "test_targets"} <= set(plan)
                or set(plan) - allowed_plan_keys
                or not isinstance(plan["summary"], str) or len(plan["summary"]) > 1000
                or type(plan["steps"]) is not list or not 1 <= len(plan["steps"]) <= 8
                or any(not isinstance(step, str) or not step.strip() or len(step) > 500 for step in plan["steps"])
                or type(plan["risks"]) is not list or len(plan["risks"]) > 8
                or any(not isinstance(item, str) or len(item) > 500 for item in plan["risks"])
                or type(plan["test_targets"]) is not list or len(plan["test_targets"]) > 8
                or any(not isinstance(item, str) or len(item) > 200 for item in plan["test_targets"])):
            raise ValueError("engineering_plan_invalid")
        if "model_selection" in plan:
            selection = plan["model_selection"]
            if (type(selection) is not dict or selection.get("execution_preference") != "local_only"
                    or selection.get("selected_model") not in {
                        "qwen3.5-4b", "ternary-bonsai-2-9b-q2_0", "prism-ml/bonsai-27b"
                    } or len(_json(selection)) > 4096):
                raise ValueError("engineering_model_selection_invalid")
        if "project_binding" in plan:
            binding = plan["project_binding"]
            required_binding_keys = {
                "project_id", "task_key", "task_revision", "acceptance_criteria",
                "task_title", "task_description",
                "allowed_paths", "repository_id", "base_commit",
                "protected_test_sha256", "protected_test_count",
                "protected_test_paths", "implementation_base_sha256",
                "criterion_command_map",
            }
            optional_binding_keys = {
                "m12d_repository_report",
                "creatable_paths",
                "read_only_context_paths",
                "implement_before_test",
            }
            report_binding = binding.get("m12d_repository_report") if type(binding) is dict else None
            creatable_binding = binding.get("creatable_paths") if type(binding) is dict else None
            ro_binding = binding.get("read_only_context_paths") if type(binding) is dict else None
            impl_first_binding = binding.get("implement_before_test") if type(binding) is dict else None
            if (type(binding) is not dict
                    or not (required_binding_keys <= set(binding) <= (required_binding_keys | optional_binding_keys))
                    or (creatable_binding is not None and (
                        type(creatable_binding) is not list or len(creatable_binding) > 50
                        or len({str(p).casefold() for p in creatable_binding}) != len(creatable_binding)
                        or any(
                            not isinstance(p, str) or not p or len(p) > 240
                            or p.startswith(("/", "\\")) or "\\" in p or ":" in p
                            or any(part in {"", ".", ".."} for part in p.split("/"))
                            or _is_forbidden_write_path(p)
                            for p in creatable_binding
                        )
                    ))
                    or (ro_binding is not None and (
                        type(ro_binding) is not list or len(ro_binding) > 50
                        or len({str(p).casefold() for p in ro_binding}) != len(ro_binding)
                        or any(
                            not isinstance(p, str) or not p or len(p) > 240
                            or p.startswith(("/", "\\")) or "\\" in p or ":" in p
                            or any(part in {"", ".", ".."} for part in p.split("/"))
                            or any(part.casefold() in _FORBIDDEN_SCOPE_PARTS for part in p.split("/"))
                            for p in ro_binding
                        )
                    ))
                    or (impl_first_binding is not None and type(impl_first_binding) is not bool)
                    or (report_binding is not None and (
                        type(report_binding) is not dict
                        or set(report_binding) != {"report_id", "snapshot_sha256"}
                        or not isinstance(report_binding.get("report_id"), str)
                        or not re.fullmatch(r"[0-9a-f]{32}", report_binding["report_id"])
                        or not isinstance(report_binding.get("snapshot_sha256"), str)
                        or not _HEX64.fullmatch(report_binding["snapshot_sha256"])
                    ))
                    or any(not isinstance(binding.get(key), str) or not binding[key]
                           for key in ("project_id", "task_key", "task_revision", "task_title",
                                       "task_description",
                                       "repository_id", "base_commit"))
                    or not re.fullmatch(r"[0-9a-f]{32}", binding["project_id"])
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}", binding["task_key"])
                    or not _HEX64.fullmatch(binding["task_revision"])
                    or not _HEX64.fullmatch(binding["protected_test_sha256"])
                    or not _HEX64.fullmatch(binding["implementation_base_sha256"])
                    or type(binding["protected_test_count"]) is not int
                    or not 1 <= binding["protected_test_count"] <= 50
                    or type(binding["protected_test_paths"]) is not list
                    or len(binding["protected_test_paths"]) != binding["protected_test_count"]
                    or any(
                        not isinstance(path, str) or not _test_source_path(path)
                        or path.startswith(("/", "\\")) or "\\" in path or ":" in path
                        or any(part in {"", ".", ".."} for part in path.split("/"))
                           for path in binding["protected_test_paths"])
                    or len({path.casefold() for path in binding["protected_test_paths"]}) != len(binding["protected_test_paths"])
                    or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", binding["base_commit"])
                    or type(binding["acceptance_criteria"]) is not list
                    or len(binding["acceptance_criteria"]) > 30
                    or any(not isinstance(item, str) or not item.strip() or len(item) > 500
                           for item in binding["acceptance_criteria"])
                    or type(binding["criterion_command_map"]) is not dict
                    or any(
                        criterion not in binding["acceptance_criteria"]
                        or type(commands) is not list or not commands
                        or any(command != PythonCommand.UNITTEST.value for command in commands)
                        for criterion, commands in binding["criterion_command_map"].items()
                    )
                    or type(binding["allowed_paths"]) is not list
                    or not 1 <= len(binding["allowed_paths"]) <= 50
                    or any(
                        not isinstance(path, str) or not path or len(path) > 240
                        or path.startswith(("/", "\\")) or "\\" in path or ":" in path
                        or any(part in {"", ".", ".."} for part in path.split("/"))
                        or _is_forbidden_write_path(path)
                        for path in binding["allowed_paths"]
                    )
                    or len({path.casefold() for path in binding["allowed_paths"]}) != len(binding["allowed_paths"])
                    or len(_json(binding)) > 16_384):
                raise ValueError("engineering_project_binding_invalid")
            allowed_fold = {path.casefold() for path in binding["allowed_paths"]}
            protected_fold = {path.casefold() for path in binding["protected_test_paths"]}
            creatable_fold = {path.casefold() for path in (creatable_binding or ())}
            ro_fold = {path.casefold() for path in (ro_binding or ())}
            if (
                (allowed_fold & creatable_fold)
                or (allowed_fold & ro_fold)
                or (allowed_fold & protected_fold)
                or (creatable_fold & ro_fold)
                or (creatable_fold & protected_fold)
                or (ro_fold & protected_fold)
            ):
                raise ValueError("engineering_project_binding_invalid")
        encoded = _json(plan)
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                row = connection.execute(
                    "SELECT * FROM engineering_jobs WHERE id=? AND principal_id=?",
                    (job_id, principal_id),
                ).fetchone()
                if row is None:
                    raise EngineeringJobError("engineering_job_unavailable")
                Database._require_access(connection, principal_id, row["workspace_id"], Permission.READ)
                if row["state"] != "planning":
                    raise EngineeringJobError("engineering_job_state_conflict")
                connection.execute(
                    "UPDATE engineering_jobs SET plan_json=?,plan_sha256=?,state='plan_ready',updated_at=? WHERE id=? AND state='planning'",
                    (encoded, digest, _now(), job_id),
                )
                fresh = connection.execute("SELECT * FROM engineering_jobs WHERE id=?", (job_id,)).fetchone()
                self._event(connection, fresh, "plan_ready", {"plan_sha256": digest})
                self.db._commit(connection)
                return self._payload(fresh)
            except Exception:
                self.db._rollback(connection)
                raise

    def _validate_project_binding(self, row, principal_id: str, workspace_id: str) -> None:
        plan = json.loads(row["plan_json"]) if row["plan_json"] else {}
        binding = plan.get("project_binding") if isinstance(plan, dict) else None
        if binding is None:
            return
        if (not isinstance(binding, dict)
                or binding.get("repository_id") != row["repository_id"]
                or binding.get("base_commit") != row["base_commit"]):
            raise EngineeringJobError("project_engineering_binding_mismatch")
        with self.db._connection() as connection:
            current = connection.execute(
                """SELECT t.*, p.repository_id AS project_repository_id
                   FROM project_tasks t JOIN projects p ON p.id=t.project_id
                   WHERE t.project_id=? AND t.task_key=? AND t.workspace_id=?
                     AND t.principal_id=? AND p.workspace_id=? AND p.principal_id=?""",
                (binding.get("project_id"), binding.get("task_key"), workspace_id,
                 principal_id, workspace_id, principal_id),
            ).fetchone()
            if current is None or current["project_repository_id"] != row["repository_id"]:
                raise EngineeringJobError("project_task_unavailable")
            task = ProjectIntelligenceService._task_from_row(current)
            if task.current_task_revision() != binding.get("task_revision"):
                raise EngineeringJobError("project_task_revision_stale")
            if list(task.acceptance_criteria) != binding.get("acceptance_criteria"):
                raise EngineeringJobError("project_task_acceptance_stale")

    def _enforce_execution_scope(self, row) -> None:
        scope = self.execution_scope
        if scope is None:
            return
        plan = json.loads(row["plan_json"]) if row["plan_json"] else {}
        binding = plan.get("project_binding") if isinstance(plan, dict) else None
        selection = plan.get("model_selection") if isinstance(plan, dict) else None
        if not isinstance(binding, dict) or not isinstance(selection, dict):
            raise EngineeringJobError("acceptance_execution_scope_mismatch")
        limits = json.loads(row["limits_json"])
        commands = json.loads(row["commands_json"])
        if (
            selection.get("selected_model") != scope["selected_model"]
            or selection.get("execution_preference") != "local_only"
            or binding.get("task_title") != scope["task_title"]
            or binding.get("task_description") != scope["task_description"]
            or binding.get("acceptance_criteria") != scope["acceptance_criteria"]
            or binding.get("criterion_command_map") != scope["criterion_command_map"]
            or binding.get("allowed_paths") != scope["allowed_paths"]
            or binding.get("protected_test_paths") != scope["protected_test_paths"]
            or binding.get("implementation_base_sha256") != scope["implementation_base_sha256"]
            or binding.get("protected_test_sha256") != scope["protected_test_sha256"]
            or commands != [{"command": PythonCommand.UNITTEST.value, "arguments": []}]
            or limits.get("wall_seconds", 0) > scope["max_wall_seconds"]
            or limits.get("memory_bytes", 0) > scope["max_memory_bytes"]
            or limits.get("process_count", 0) > scope["max_process_count"]
            or limits.get("cpu_seconds", 0) > scope["max_cpu_seconds"]
            or limits.get("writable_bytes", 0) > scope["max_writable_bytes"]
            or limits.get("output_bytes", 0) > scope["max_output_bytes"]
        ):
            raise EngineeringJobError("acceptance_execution_scope_mismatch")
        if "creatable_paths" in scope and binding.get("creatable_paths") != scope["creatable_paths"]:
            raise EngineeringJobError("acceptance_execution_scope_mismatch")
        if "read_only_context_paths" in scope and binding.get("read_only_context_paths") != scope["read_only_context_paths"]:
            raise EngineeringJobError("acceptance_execution_scope_mismatch")
        if "implement_before_test" in scope and (
            type(binding.get("implement_before_test")) is not bool
            or binding.get("implement_before_test") is not scope["implement_before_test"]
        ):
            raise EngineeringJobError("acceptance_execution_scope_mismatch")

    def execution_scope_allows_job(
        self, principal_id: str, workspace_id: str, job_id: str
    ) -> bool:
        if not self.execution_enabled:
            return False
        try:
            with self.db._connection() as connection:
                row = connection.execute(
                    "SELECT * FROM engineering_jobs WHERE id=? AND principal_id=? AND workspace_id=?",
                    (job_id, principal_id, workspace_id),
                ).fetchone()
                if row is None:
                    return False
                self._enforce_execution_scope(row)
            return True
        except Exception:
            return False

    def get(self, principal_id: str, workspace_id: str, job_id: str) -> dict[str, object]:
        with self.db._connection() as connection:
            Database._require_access(connection, principal_id, workspace_id, Permission.READ)
            row = connection.execute(
                "SELECT * FROM engineering_jobs WHERE id=? AND principal_id=? AND workspace_id=?",
                (job_id, principal_id, workspace_id),
            ).fetchone()
            if row is None:
                raise EngineeringJobError("engineering_job_unavailable")
            return self._payload(row)

    def find_job_for_coding_task(
        self, principal_id: str, workspace_id: str, coding_task_id: str
    ) -> dict[str, object] | None:
        """Read the one durable job already linked to a project task's coding task."""
        with self.db._connection() as connection:
            Database._require_access(connection, principal_id, workspace_id, Permission.READ)
            row = connection.execute(
                """SELECT * FROM engineering_jobs
                   WHERE coding_task_id=? AND principal_id=? AND workspace_id=?""",
                (coding_task_id, principal_id, workspace_id),
            ).fetchone()
            return self._payload(row) if row is not None else None

    def fail_planning(self, principal_id: str, job_id: str, reason: str) -> None:
        if reason not in _SAFE_PLANNING_FAILURE_REASONS:
            reason = "engineering_plan_failed"
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                row = connection.execute(
                    "SELECT * FROM engineering_jobs WHERE id=? AND principal_id=?",
                    (job_id, principal_id),
                ).fetchone()
                if row is None or row["state"] != "planning":
                    raise EngineeringJobError("engineering_job_state_conflict")
                Database._require_access(connection, principal_id, row["workspace_id"], Permission.READ)
                connection.execute("UPDATE engineering_jobs SET state='failed',progress_json=?,updated_at=? WHERE id=? AND state='planning'",
                                   (_json({"phase": "planning_failed", "error": reason}), _now(), job_id))
                fresh = connection.execute("SELECT * FROM engineering_jobs WHERE id=?", (job_id,)).fetchone()
                self._event(connection, fresh, "planning_failed", {"reason": reason})
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise

    def fail_authorized_preflight(
        self, principal_id: str, workspace_id: str, job_id: str, reason: str
    ) -> None:
        """Durably fence an approved job whose backend/model preflight failed."""
        safe_reason = (
            reason if re.fullmatch(r"[a-zA-Z0-9_]{1,80}", reason)
            else "worker_start_failed"
        )
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                row = connection.execute(
                    "SELECT * FROM engineering_jobs WHERE id=? AND principal_id=? AND workspace_id=?",
                    (job_id, principal_id, workspace_id),
                ).fetchone()
                if row is None or row["state"] != "authorized":
                    raise EngineeringJobError("engineering_job_state_conflict")
                connection.execute(
                    """UPDATE engineering_jobs SET state='failed',cancel_requested=1,
                       revocation_reason=?,progress_json=?,worker_generation=worker_generation+1,
                       updated_at=? WHERE id=? AND state='authorized'""",
                    (safe_reason, _json({
                        "phase": "worker_start_failed",
                        "percent": 0,
                        "detail": safe_reason,
                    }), _now(), job_id),
                )
                fresh = connection.execute(
                    "SELECT * FROM engineering_jobs WHERE id=?", (job_id,)
                ).fetchone()
                self._event(connection, fresh, "worker_preflight_failed", {"reason": safe_reason})
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise

    def recover_failed_planning_job(
        self,
        principal_id: str,
        workspace_id: str,
        job_id: str,
        *,
        coding_task_id: str,
        repository_id: str,
        base_commit: str,
        objective: str,
    ) -> dict[str, object]:
        """Reuse a failed pre-approval plan job without duplicating its coding task."""
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                row = connection.execute(
                    "SELECT * FROM engineering_jobs WHERE id=? AND workspace_id=? "
                    "AND principal_id=? AND coding_task_id=?",
                    (job_id, workspace_id, principal_id, coding_task_id),
                ).fetchone()
                if row is None:
                    raise EngineeringJobError("failed_planning_job_unavailable")
                progress = json.loads(row["progress_json"] or "{}")
                if (
                    row["state"] != "failed"
                    or progress.get("phase") != "planning_failed"
                    or row["plan_json"] is not None
                    or row["plan_sha256"] is not None
                    or row["approval_by"] is not None
                    or row["authorization_sha256"] is not None
                    or row["authorization_consumed_at"] is not None
                    or row["cancel_requested"]
                    or row["cleanup_state"] != "not_started"
                    or json.loads(row["results_json"] or "[]")
                    or row["repository_id"] != repository_id
                    or row["objective"] != objective.strip()
                ):
                    raise EngineeringJobError("failed_planning_job_not_recoverable")
                Database._require_access(connection, principal_id, workspace_id, Permission.READ)
                Database._require_access(connection, principal_id, workspace_id, Permission.WRITE)
                repo = connection.execute(
                    """SELECT r.head_commit,r.index_status FROM developer_repositories r
                       JOIN approved_roots a ON a.id=r.approved_root_id
                         AND a.workspace_id=r.workspace_id
                       WHERE r.id=? AND r.workspace_id=? AND r.revoked_at IS NULL
                         AND a.revoked_at IS NULL""",
                    (repository_id, workspace_id),
                ).fetchone()
                if (repo is None or not repo["head_commit"]
                        or repo["head_commit"] != base_commit or repo["index_status"] != "ready"):
                    raise EngineeringJobError("repository_snapshot_stale")
                coding = connection.execute(
                    "SELECT status,base_commit,repository_id,request_sha256,manifest_json,"
                    "manifest_sha256,expires_at FROM coding_tasks "
                    "WHERE id=? AND workspace_id=? AND principal_id=?",
                    (coding_task_id, workspace_id, principal_id),
                ).fetchone()
                if (coding is None or coding["status"] != "requested"
                        or coding["base_commit"] != row["base_commit"]
                        or coding["repository_id"] != repository_id
                        or coding["request_sha256"] != hashlib.sha256(
                            objective.strip().encode("utf-8")
                        ).hexdigest()
                        or datetime.fromisoformat(coding["expires_at"]) <= datetime.now(timezone.utc)):
                    raise EngineeringJobError("linked_coding_task_not_recoverable")
                if connection.execute(
                    "SELECT 1 FROM engineering_job_artifacts WHERE job_id=? LIMIT 1",
                    (job_id,),
                ).fetchone() is not None:
                    raise EngineeringJobError("failed_planning_job_has_artifacts")
                manifest = json.loads(coding["manifest_json"])
                manifest_digest = hashlib.sha256(json.dumps(
                    manifest, sort_keys=True, separators=(",", ":")
                ).encode("utf-8")).hexdigest()
                if (manifest.get("base_commit") != coding["base_commit"]
                        or manifest_digest != coding["manifest_sha256"]):
                    raise EngineeringJobError("linked_coding_task_integrity_failure")
                if not all(
                    CodingCapabilityPolicy.is_granted_in_connection(
                        connection, principal_id, workspace_id, repository_id, capability
                    )
                    for capability in (
                        CodingCapability.READ_REPOSITORY_METADATA,
                        CodingCapability.READ_INDEXED_SOURCE,
                    )
                ):
                    raise AccessDenied("coding_capability_denied")
                retry_count = progress.get("retry_count", 0)
                if type(retry_count) is not int or retry_count >= 2:
                    raise EngineeringJobError("planning_retry_limit_reached")
                old_base_commit = row["base_commit"]
                new_base_commit = repo["head_commit"]
                snapshot_rebased = old_base_commit != new_base_commit
                if snapshot_rebased and self.execution_scope is None:
                    raise EngineeringJobError("repository_snapshot_stale")
                if self.execution_scope is not None:
                    scope = self.execution_scope
                    writable_paths = list(scope["allowed_paths"])
                    protected_paths = list(scope["protected_test_paths"])
                    indexed_paths = list(dict.fromkeys(writable_paths + protected_paths))
                    placeholders = ",".join("?" for _ in indexed_paths)
                    indexed_rows = connection.execute(
                        f"""SELECT relative_path,content_sha256 FROM developer_files
                            WHERE workspace_id=? AND repository_id=? AND commit_sha=?
                              AND relative_path IN ({placeholders})""",
                        (workspace_id, repository_id, new_base_commit, *indexed_paths),
                    ).fetchall()
                    indexed = {
                        item["relative_path"]: item["content_sha256"]
                        for item in indexed_rows
                    }
                    if set(indexed) != set(indexed_paths):
                        raise EngineeringJobError("acceptance_snapshot_files_unavailable")
                    implementation_digest = hashlib.sha256(json.dumps(
                        sorted((path, indexed[path]) for path in writable_paths),
                        separators=(",", ":"),
                    ).encode("utf-8")).hexdigest()
                    protected_digest = hashlib.sha256(json.dumps(
                        sorted((path, indexed[path]) for path in protected_paths),
                        separators=(",", ":"),
                    ).encode("utf-8")).hexdigest()
                    if (
                        implementation_digest != scope["implementation_base_sha256"]
                        or protected_digest != scope["protected_test_sha256"]
                    ):
                        raise EngineeringJobError("acceptance_fixture_snapshot_mismatch")
                elif snapshot_rebased:
                    raise EngineeringJobError("repository_snapshot_stale")

                if snapshot_rebased:
                    manifest["base_commit"] = new_base_commit
                    rebased_manifest_json = json.dumps(
                        manifest, sort_keys=True, separators=(",", ":")
                    )
                    rebased_manifest_sha256 = hashlib.sha256(
                        rebased_manifest_json.encode("utf-8")
                    ).hexdigest()
                    coding_update = connection.execute(
                        """UPDATE coding_tasks SET base_commit=?,manifest_json=?,
                           manifest_sha256=?,updated_at=?
                           WHERE id=? AND base_commit=? AND status='requested'""",
                        (new_base_commit, rebased_manifest_json, rebased_manifest_sha256,
                         _now(), coding_task_id, old_base_commit),
                    )
                    job_update = connection.execute(
                        "UPDATE engineering_jobs SET base_commit=?,updated_at=? "
                        "WHERE id=? AND state='failed' AND base_commit=?",
                        (new_base_commit, _now(), job_id, old_base_commit),
                    )
                    if coding_update.rowcount != 1 or job_update.rowcount != 1:
                        raise EngineeringJobError("failed_planning_job_rebase_race")
                    self._event(connection, row, "planning_snapshot_rebased", {
                        "from_commit": old_base_commit,
                        "to_commit": new_base_commit,
                        "implementation_base_sha256": str(
                            self.execution_scope["implementation_base_sha256"]
                        ),
                        "protected_test_sha256": str(
                            self.execution_scope["protected_test_sha256"]
                        ),
                    })
                next_progress = {
                    "phase": "planning_retry",
                    "percent": 0,
                    "retry_count": retry_count + 1,
                    "snapshot_rebased": snapshot_rebased,
                    "base_commit": new_base_commit,
                    "previous_failure": progress.get("error", "engineering_plan_failed"),
                }
                cursor = connection.execute(
                    """UPDATE engineering_jobs SET state='planning',progress_json=?,
                       revocation_reason=NULL,updated_at=?
                       WHERE id=? AND state='failed' AND base_commit=? AND plan_json IS NULL
                         AND plan_sha256 IS NULL AND authorization_sha256 IS NULL""",
                    (_json(next_progress), _now(), job_id, new_base_commit),
                )
                if cursor.rowcount != 1:
                    raise EngineeringJobError("failed_planning_job_recovery_race")
                fresh = connection.execute(
                    "SELECT * FROM engineering_jobs WHERE id=?", (job_id,)
                ).fetchone()
                self._event(connection, fresh, "planning_retry_started", {
                    "retry_count": str(retry_count + 1),
                    "previous_failure": str(next_progress["previous_failure"]),
                })
                payload = self._payload(fresh)
                self.db._commit(connection)
                return payload
            except Exception:
                self.db._rollback(connection)
                raise

    def list(self, principal_id: str, workspace_id: str, limit: int = 50) -> list[dict[str, object]]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("engineering_job_limit_invalid")
        with self.db._connection() as connection:
            Database._require_access(connection, principal_id, workspace_id, Permission.READ)
            rows = connection.execute(
                "SELECT * FROM engineering_jobs WHERE principal_id=? AND workspace_id=? ORDER BY updated_at DESC,id LIMIT ?",
                (principal_id, workspace_id, limit),
            ).fetchall()
            return [self._payload(row) for row in rows]

    def approve(self, principal_id: str, workspace_id: str, job_id: str,
                expected_plan_sha256: str, *, limits: ResourceLimits | None = None,
                lifetime_seconds: int = 300) -> dict[str, object]:
        """Record a CSRF-protected authenticated human decision for this plan."""
        if (not _HEX64.fullmatch(expected_plan_sha256 or "")
                or type(lifetime_seconds) is not int or not 30 <= lifetime_seconds <= 600):
            raise ValueError("engineering_approval_invalid")
        policy = limits or ResourceLimits()
        policy.validate()
        now_dt = datetime.now(timezone.utc)
        expires = (now_dt + timedelta(seconds=lifetime_seconds)).isoformat(timespec="microseconds")
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                row = connection.execute(
                    "SELECT * FROM engineering_jobs WHERE id=? AND principal_id=? AND workspace_id=?",
                    (job_id, principal_id, workspace_id),
                ).fetchone()
                if row is None:
                    raise EngineeringJobError("engineering_job_unavailable")
                Database._require_access(connection, principal_id, workspace_id, Permission.READ)
                if (row["state"] != "plan_ready" or row["plan_sha256"] != expected_plan_sha256
                        or row["principal_id"] != principal_id):
                    raise EngineeringJobError("engineering_approval_snapshot_mismatch")
                self._enforce_execution_scope(row)
                self._validate_project_binding(row, principal_id, workspace_id)
                repo = connection.execute(
                    "SELECT r.head_commit FROM developer_repositories r JOIN approved_roots a "
                    "ON a.id=r.approved_root_id AND a.workspace_id=r.workspace_id "
                    "WHERE r.id=? AND r.workspace_id=? AND r.revoked_at IS NULL AND a.revoked_at IS NULL",
                    (row["repository_id"], workspace_id),
                ).fetchone()
                if repo is None or repo["head_commit"] != row["base_commit"]:
                    raise EngineeringJobError("repository_snapshot_stale")
                if not CodingCapabilityPolicy.is_granted_in_connection(
                        connection, principal_id, workspace_id, row["repository_id"],
                        CodingCapability.READ_INDEXED_SOURCE):
                    raise EngineeringJobError("repository_permission_revoked")
                command_blob = row["commands_json"]
                limits_blob = _json(asdict(policy))
                authorization = _approval_digest(
                    job_id=job_id, principal_id=principal_id, workspace_id=workspace_id,
                    repository_id=row["repository_id"], base_commit=row["base_commit"],
                    plan_sha256=expected_plan_sha256, commands_json=command_blob,
                    limits_json=limits_blob, expires_at=expires,
                )
                cursor = connection.execute(
                    "UPDATE engineering_jobs SET state='authorized',approval_by=?,approval_at=?,authorization_sha256=?,authorization_expires_at=?,limits_json=?,updated_at=? "
                    "WHERE id=? AND state='plan_ready' AND plan_sha256=?",
                    (principal_id, _now(), authorization, expires, limits_blob, _now(), job_id,
                     expected_plan_sha256),
                )
                if cursor.rowcount != 1:
                    raise EngineeringJobError("engineering_approval_snapshot_mismatch")
                fresh = connection.execute("SELECT * FROM engineering_jobs WHERE id=?", (job_id,)).fetchone()
                self._event(connection, fresh, "human_approved", {
                    "authorization_sha256": authorization, "plan_sha256": expected_plan_sha256,
                    "expires_at": expires,
                })
                Database._insert_audit(connection, workspace_id, principal_id,
                                       "engineering.authorization_approved", "engineering_job", job_id,
                                       {"plan_sha256": expected_plan_sha256, "expires_at": expires})
                result = self._payload(fresh)
                self.db._commit(connection)
                return result
            except Exception:
                self.db._rollback(connection)
                raise

    def claim(self, principal_id: str, workspace_id: str, job_id: str) -> tuple[int, str]:
        """Consume the one-use approval and allocate a fenced worker generation."""
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                row = connection.execute(
                    "SELECT * FROM engineering_jobs WHERE id=? AND principal_id=? AND workspace_id=?",
                    (job_id, principal_id, workspace_id),
                ).fetchone()
                if row is None:
                    raise EngineeringJobError("engineering_job_unavailable")
                Database._require_access(connection, principal_id, workspace_id, Permission.READ)
                if row["state"] != "authorized" or row["authorization_consumed_at"] is not None:
                    raise EngineeringJobError("engineering_authorization_replayed")
                self._enforce_execution_scope(row)
                self._validate_project_binding(row, principal_id, workspace_id)
                if row["authorization_sha256"] != _approval_digest(
                        job_id=job_id, principal_id=principal_id, workspace_id=workspace_id,
                        repository_id=row["repository_id"], base_commit=row["base_commit"],
                        plan_sha256=row["plan_sha256"], commands_json=row["commands_json"],
                        limits_json=row["limits_json"],
                        expires_at=row["authorization_expires_at"]):
                    raise EngineeringJobError("engineering_approval_integrity_failure")
                if datetime.fromisoformat(row["authorization_expires_at"]) <= datetime.now(timezone.utc):
                    raise EngineeringJobError("engineering_authorization_expired")
                repo = connection.execute(
                    "SELECT r.head_commit FROM developer_repositories r JOIN approved_roots a "
                    "ON a.id=r.approved_root_id AND a.workspace_id=r.workspace_id "
                    "WHERE r.id=? AND r.workspace_id=? AND r.revoked_at IS NULL AND a.revoked_at IS NULL",
                    (row["repository_id"], workspace_id),
                ).fetchone()
                if repo is None or repo["head_commit"] != row["base_commit"]:
                    raise EngineeringJobError("repository_snapshot_stale")
                if not CodingCapabilityPolicy.is_granted_in_connection(
                        connection, principal_id, workspace_id, row["repository_id"],
                        CodingCapability.READ_INDEXED_SOURCE):
                    raise EngineeringJobError("repository_permission_revoked")
                generation = row["worker_generation"] + 1
                durable_progress = json.loads(row["progress_json"] or "{}")
                durable_progress.update({"phase": "starting", "percent": 0})
                cursor = connection.execute(
                    "UPDATE engineering_jobs SET state='running',authorization_consumed_at=?,worker_generation=?,progress_json=?,updated_at=? "
                    "WHERE id=? AND state='authorized' AND authorization_consumed_at IS NULL",
                    (_now(), generation, _json(durable_progress), _now(), job_id),
                )
                if cursor.rowcount != 1:
                    raise EngineeringJobError("engineering_authorization_replayed")
                fresh = connection.execute("SELECT * FROM engineering_jobs WHERE id=?", (job_id,)).fetchone()
                self._event(connection, fresh, "execution_claimed", {"generation": str(generation)})
                self.db._commit(connection)
                return generation, row["authorization_sha256"]
            except Exception:
                self.db._rollback(connection)
                raise

    def attach_worker(self, job_id: str, generation: int, cancel_event: threading.Event,
                      backend: object | None = None) -> None:
        stop = threading.Event()
        watcher = threading.Thread(
            target=self._watch_worker, args=(job_id, generation, cancel_event, stop),
            name="jarvis-engineering-job-permission-watch", daemon=True,
        )
        with self._lock:
            self._active[job_id] = (generation, cancel_event, backend, stop, watcher)
        watcher.start()

    def _watch_worker(self, job_id: str, generation: int,
                      cancel_event: threading.Event, stop: threading.Event) -> None:
        while not cancel_event.is_set() and not stop.wait(0.1):
            row = None
            try:
                with self.db._connection() as connection:
                    row = connection.execute(
                        "SELECT j.*,r.head_commit,r.revoked_at AS repo_revoked_at,"
                        "a.revoked_at AS root_revoked_at "
                        "FROM engineering_jobs j "
                        "LEFT JOIN developer_repositories r ON r.id=j.repository_id "
                        "AND r.workspace_id=j.workspace_id "
                        "LEFT JOIN approved_roots a ON a.id=r.approved_root_id "
                        "AND a.workspace_id=r.workspace_id "
                        "WHERE j.id=? AND j.worker_generation=?",
                        (job_id, generation),
                    ).fetchone()
                    if row is None or row["state"] != "running":
                        return
                    workspace_read = connection.execute(
                        "SELECT 1 FROM workspace_permissions WHERE workspace_id=? AND principal_id=? AND permission=?",
                        (row["workspace_id"], row["principal_id"], Permission.READ.value),
                    ).fetchone() is not None
                    repository_read = CodingCapabilityPolicy.is_granted_in_connection(
                        connection, row["principal_id"], row["workspace_id"],
                        row["repository_id"], CodingCapability.READ_INDEXED_SOURCE,
                    )
                    repo_current = (
                        row["head_commit"] == row["base_commit"]
                        and row["repo_revoked_at"] is None
                        and row["root_revoked_at"] is None
                    )
                    unexpired = datetime.fromisoformat(
                        row["authorization_expires_at"]) > datetime.now(timezone.utc)
                if not workspace_read or not repository_read or not repo_current:
                    self.cancel(row["principal_id"], row["workspace_id"], job_id,
                                reason="permission_revoked")
                    return
                if not unexpired:
                    self.cancel(row["principal_id"], row["workspace_id"], job_id,
                                reason="authorization_expired")
                    return
            except Exception:
                try:
                    if row is not None:
                        self.cancel(row["principal_id"], row["workspace_id"], job_id,
                                    reason="permission_revoked")
                    else:
                        cancel_event.set()
                except Exception:
                    cancel_event.set()
                return

    def update_progress(self, principal_id: str, workspace_id: str, job_id: str,
                        generation: int, progress: dict[str, object],
                        results: list[dict[str, object]] | None = None) -> None:
        if (type(progress) is not dict or set(progress) - {"phase", "percent", "detail"}
                or not isinstance(progress.get("phase"), str) or len(progress["phase"]) > 80
                or type(progress.get("percent")) is not int or not 0 <= progress["percent"] <= 100
                or ("detail" in progress and (not isinstance(progress["detail"], str)
                                                or len(progress["detail"]) > 500))
                or len(_json(progress)) > 4096):
            raise ValueError("engineering_progress_invalid")
        if results is not None and (type(results) is not list or len(results) > 16
                or any(type(item) is not dict or len(_json(item)) > 8192 for item in results)):
            raise ValueError("engineering_results_invalid")
        revoked = False
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                row = connection.execute(
                    "SELECT * FROM engineering_jobs WHERE id=? AND principal_id=? AND workspace_id=?",
                    (job_id, principal_id, workspace_id),
                ).fetchone()
                if row is None:
                    raise EngineeringJobError("engineering_job_unavailable")
                if row["state"] != "running" or row["worker_generation"] != generation or row["cancel_requested"]:
                    raise EngineeringJobError("stale_engineering_worker")
                workspace_access = connection.execute(
                    "SELECT 1 FROM workspace_permissions WHERE workspace_id=? AND principal_id=? AND permission=?",
                    (workspace_id, principal_id, Permission.READ.value),
                ).fetchone() is not None
                repository_access = CodingCapabilityPolicy.is_granted_in_connection(
                        connection, principal_id, workspace_id, row["repository_id"],
                        CodingCapability.READ_INDEXED_SOURCE)
                if not workspace_access or not repository_access:
                    connection.execute("UPDATE engineering_jobs SET state='cancelling',cancel_requested=1,revocation_reason='permission_revoked',updated_at=? WHERE id=?",
                                       (_now(), job_id))
                    fresh = connection.execute("SELECT * FROM engineering_jobs WHERE id=?", (job_id,)).fetchone()
                    self._event(connection, fresh, "permission_revoked", {})
                    revoked = True
                else:
                    values = _json(results) if results is not None else row["results_json"]
                    durable_progress = json.loads(row["progress_json"] or "{}")
                    durable_progress.update(progress)
                    cursor = connection.execute(
                        "UPDATE engineering_jobs SET progress_json=?,results_json=?,updated_at=? WHERE id=? AND state='running' AND worker_generation=? AND cancel_requested=0",
                        (_json(durable_progress), values, _now(), job_id, generation),
                    )
                    if cursor.rowcount != 1:
                        raise EngineeringJobError("stale_engineering_worker")
                    fresh = connection.execute("SELECT * FROM engineering_jobs WHERE id=?", (job_id,)).fetchone()
                    self._event(connection, fresh, "progress_updated", {
                        "phase": progress["phase"], "percent": str(progress["percent"]),
                    })
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        if revoked:
            with self._lock:
                active = self._active.get(job_id)
                if active and active[0] == generation:
                    active[1].set()
                    cancel_backend = getattr(active[2], "cancel", None)
                    if callable(cancel_backend):
                        cancel_backend(job_id)
            raise EngineeringJobError("repository_permission_revoked")

    def record_resource_admission(
        self,
        principal_id: str,
        workspace_id: str,
        job_id: str,
        observation: dict[str, object],
    ) -> None:
        required = {
            "active_model", "free_ram_bytes", "free_vram_bytes",
            "required_free_ram_bytes", "required_free_vram_bytes",
        }
        if (type(observation) is not dict or set(observation) != required
                or observation.get("active_model") != "qwen3.5-4b"
                or any(type(observation.get(key)) is not int or observation[key] < 0
                       for key in required - {"active_model"})):
            raise EngineeringJobError("resource_admission_observation_invalid")
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                row = connection.execute(
                    "SELECT * FROM engineering_jobs WHERE id=? AND principal_id=? AND workspace_id=?",
                    (job_id, principal_id, workspace_id),
                ).fetchone()
                if row is None or row["state"] != "authorized":
                    raise EngineeringJobError("engineering_job_state_conflict")
                self._enforce_execution_scope(row)
                durable_progress = json.loads(row["progress_json"] or "{}")
                durable_progress["resource_admission"] = observation
                connection.execute(
                    "UPDATE engineering_jobs SET progress_json=?,updated_at=? "
                    "WHERE id=? AND state='authorized'",
                    (_json(durable_progress), _now(), job_id),
                )
                self._event(connection, row, "resource_admission_observed", {
                    "active_model": str(observation["active_model"]),
                    "free_ram_bytes": str(observation["free_ram_bytes"]),
                    "free_vram_bytes": str(observation["free_vram_bytes"]),
                })
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise

    def finish(self, principal_id: str, workspace_id: str, job_id: str,
               generation: int, *, state: str, results: list[dict[str, object]],
               cleanup_confirmed: bool) -> dict[str, object]:
        if state not in {"completed", "failed", "cancelled"} or type(results) is not list:
            raise ValueError("engineering_result_invalid")
        watcher: threading.Thread | None = None
        try:
            with self.db._connection() as connection:
                self.db._begin(connection)
                try:
                    row = connection.execute(
                        "SELECT * FROM engineering_jobs WHERE id=? AND principal_id=? AND workspace_id=?",
                        (job_id, principal_id, workspace_id),
                    ).fetchone()
                    if row is None:
                        raise EngineeringJobError("engineering_job_unavailable")
                    if row["worker_generation"] != generation or row["state"] not in {"running", "cancelling"}:
                        raise EngineeringJobError("stale_engineering_worker")
                    if row["cancel_requested"] or row["state"] == "cancelling":
                        state = "cancelled" if cleanup_confirmed else "quarantined"
                        results = []
                    if not cleanup_confirmed:
                        state = "quarantined"
                        results = []
                    durable_progress = json.loads(row["progress_json"] or "{}")
                    durable_progress.update({"phase": "complete", "percent": 100})
                    connection.execute(
                        "UPDATE engineering_jobs SET state=?,cleanup_state=?,results_json=?,progress_json=?,updated_at=? WHERE id=? AND worker_generation=?",
                        (state, "clean" if cleanup_confirmed else "quarantined", _json(results),
                         _json(durable_progress), _now(), job_id, generation),
                    )
                    fresh = connection.execute("SELECT * FROM engineering_jobs WHERE id=?", (job_id,)).fetchone()
                    self._event(connection, fresh, "job_" + state, {"cleanup_confirmed": str(cleanup_confirmed).lower()})
                    self.db._commit(connection)
                    return self._payload(fresh)
                except Exception:
                    self.db._rollback(connection)
                    raise
        finally:
            with self._lock:
                active = self._active.get(job_id)
                if active and active[0] == generation:
                    active[3].set()
                    watcher = active[4] if len(active) > 4 else None
                    self._active.pop(job_id, None)
            if watcher is not None and watcher is not threading.current_thread():
                watcher.join(timeout=5.0)

    def cancel(self, principal_id: str, workspace_id: str, job_id: str,
               reason: str = "user_cancelled") -> dict[str, object]:
        if reason not in {"user_cancelled", "permission_revoked", "authorization_expired", "resource_violation"}:
            reason = "user_cancelled"
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                row = connection.execute(
                    "SELECT * FROM engineering_jobs WHERE id=? AND principal_id=? AND workspace_id=?",
                    (job_id, principal_id, workspace_id),
                ).fetchone()
                if row is None:
                    raise EngineeringJobError("engineering_job_unavailable")
                if row["state"] in {"completed", "failed", "cancelled", "interrupted", "quarantined"}:
                    return self._payload(row)
                state = "cancelling" if row["state"] == "running" else "cancelled"
                generation = row["worker_generation"] + (1 if state == "cancelled" else 0)
                connection.execute(
                    "UPDATE engineering_jobs SET state=?,cancel_requested=1,revocation_reason=?,worker_generation=?,updated_at=? WHERE id=?",
                    (state, reason, generation, _now(), job_id),
                )
                fresh = connection.execute("SELECT * FROM engineering_jobs WHERE id=?", (job_id,)).fetchone()
                self._event(connection, fresh, "cancellation_requested", {"reason": reason})
                Database._insert_audit(connection, workspace_id, principal_id,
                                       "engineering.cancel_requested", "engineering_job", job_id,
                                       {"reason": reason})
                payload = self._payload(fresh)
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        with self._lock:
            active = self._active.get(job_id)
            if active:
                active[1].set()
                cancel = getattr(active[2], "cancel", None)
                if callable(cancel):
                    cancel(job_id)
        return payload

    def store_artifacts(self, principal_id: str, workspace_id: str, job_id: str,
                        entries: tuple[ArtifactEntry, ...], allowed_paths: set[str]) -> list[dict[str, object]]:
        validated = validate_artifacts(entries, allowed_paths=allowed_paths,
                                       max_files=50, max_file_bytes=262144,
                                       max_total_bytes=2 * 1024 * 1024)
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                row = connection.execute(
                    "SELECT * FROM engineering_jobs WHERE id=? AND principal_id=? AND workspace_id=?",
                    (job_id, principal_id, workspace_id),
                ).fetchone()
                if row is None or row["state"] != "completed" or row["cleanup_state"] != "clean":
                    raise EngineeringJobError("engineering_artifact_unavailable")
                Database._require_access(connection, principal_id, workspace_id, Permission.READ)
                output = []
                for item in validated:
                    digest = hashlib.sha256(item.content).hexdigest()
                    artifact_id = uuid4().hex
                    connection.execute(
                        "INSERT INTO engineering_job_artifacts(id,job_id,workspace_id,principal_id,relative_path,content,content_sha256,validated,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                        (artifact_id, job_id, workspace_id, principal_id, item.path,
                         item.content, digest, 1, _now()),
                    )
                    output.append({"id": artifact_id, "path": item.path, "sha256": digest})
                self._event(connection, row, "validated_artifacts_saved", {"count": str(len(output))})
                self.db._commit(connection)
                return output
            except Exception:
                self.db._rollback(connection)
                raise

    def artifacts(self, principal_id: str, workspace_id: str, job_id: str) -> list[dict[str, object]]:
        with self.db._connection() as connection:
            Database._require_access(connection, principal_id, workspace_id, Permission.READ)
            exists = connection.execute(
                "SELECT 1 FROM engineering_jobs WHERE id=? AND workspace_id=? AND principal_id=?",
                (job_id, workspace_id, principal_id),
            ).fetchone()
            if not exists:
                raise EngineeringJobError("engineering_job_unavailable")
            rows = connection.execute(
                "SELECT id,relative_path,content,content_sha256 FROM engineering_job_artifacts WHERE job_id=? AND workspace_id=? AND principal_id=? AND validated=1 ORDER BY relative_path",
                (job_id, workspace_id, principal_id),
            ).fetchall()
            output = []
            for row in rows:
                content = bytes(row["content"])
                if hashlib.sha256(content).hexdigest() != row["content_sha256"]:
                    raise EngineeringJobError("engineering_artifact_integrity_failure")
                output.append({"id": row["id"], "path": row["relative_path"],
                               "content": content, "sha256": row["content_sha256"]})
            return output

    def authorization_current(self, job_id: str, generation: int) -> bool:
        try:
            with self.db._connection() as connection:
                row = connection.execute(
                    "SELECT j.*,r.head_commit FROM engineering_jobs j "
                    "JOIN developer_repositories r ON r.id=j.repository_id "
                    "AND r.workspace_id=j.workspace_id JOIN approved_roots a "
                    "ON a.id=r.approved_root_id AND a.workspace_id=r.workspace_id "
                    "WHERE j.id=? AND j.worker_generation=? AND r.revoked_at IS NULL "
                    "AND a.revoked_at IS NULL",
                    (job_id, generation),
                ).fetchone()
                if (row is None or row["state"] != "running" or row["cancel_requested"]
                        or row["head_commit"] != row["base_commit"]
                        or datetime.fromisoformat(row["authorization_expires_at"])
                        <= datetime.now(timezone.utc)):
                    return False
                try:
                    self._validate_project_binding(row, row["principal_id"], row["workspace_id"])
                except EngineeringJobError:
                    return False
                if connection.execute(
                    "SELECT 1 FROM workspace_permissions WHERE workspace_id=? AND principal_id=? AND permission=?",
                    (row["workspace_id"], row["principal_id"], Permission.READ.value),
                ).fetchone() is None:
                    return False
                return CodingCapabilityPolicy.is_granted_in_connection(
                    connection, row["principal_id"], row["workspace_id"],
                    row["repository_id"], CodingCapability.READ_INDEXED_SOURCE)
        except Exception:
            return False

    def execute_authorized(self, principal_id: str, workspace_id: str, job_id: str,
                           backend, model: LocalPythonEngineeringAdapter) -> dict[str, object]:
        """Run one approved job through the fixed supervisor; disabled by default."""
        if not self.execution_enabled:
            raise EngineeringJobError("real_execution_disabled")
        job = self.get(principal_id, workspace_id, job_id)
        request_text = self._execution_request_text(job)
        generation, approval_receipt = self.claim(principal_id, workspace_id, job_id)
        cancelled = threading.Event()
        self.attach_worker(job_id, generation, cancelled, backend)
        results = []
        artifacts: tuple[ArtifactEntry, ...] = ()
        state = "failed"
        cleanup_confirmed = False
        started = False
        try:
            coding_task = self.tasks.get_task(principal_id, job["coding_task_id"])
            with self.db._connection() as connection:
                binding = (job.get("plan") or {}).get("project_binding") or {}
                if binding:
                    snapshot_paths = list(dict.fromkeys(
                        list(binding["allowed_paths"])
                        + list(binding.get("read_only_context_paths") or ())
                        + list(binding["protected_test_paths"])
                    ))
                    if not 1 <= len(snapshot_paths) <= 100:
                        raise EngineeringJobError("project_snapshot_scope_invalid")
                    placeholders = ",".join("?" for _ in snapshot_paths)
                    hits = connection.execute(
                        "SELECT relative_path FROM developer_files WHERE workspace_id=? "
                        "AND repository_id=? AND commit_sha=? "
                        f"AND relative_path IN ({placeholders}) ORDER BY relative_path",
                        (workspace_id, job["repository_id"], job["base_commit"], *snapshot_paths),
                    ).fetchall()
                else:
                    hits = connection.execute(
                        "SELECT relative_path FROM developer_files WHERE workspace_id=? AND repository_id=? AND commit_sha=? ORDER BY relative_path LIMIT 100",
                        (workspace_id, job["repository_id"], job["base_commit"]),
                    ).fetchall()
            sources = []
            verification_sources = []
            total = 0
            binding = (job.get("plan") or {}).get("project_binding") or {}
            allowed_scope = binding.get("allowed_paths")
            allowed_scope_set = set(allowed_scope) if allowed_scope is not None else None
            ro_scope = tuple(binding.get("read_only_context_paths") or ())
            ro_scope_set = set(ro_scope)
            creatable_scope = tuple(binding.get("creatable_paths") or ())
            protected_scope = binding.get("protected_test_paths")
            protected_scope_set = set(protected_scope) if protected_scope is not None else None
            for hit in hits:
                relative_path = hit["relative_path"]
                if allowed_scope_set is None:
                    target_sources = sources
                elif relative_path in allowed_scope_set or relative_path in ro_scope_set:
                    target_sources = sources
                elif (
                    relative_path in protected_scope_set
                    if protected_scope_set is not None
                    else _test_source_path(relative_path)
                ):
                    target_sources = verification_sources
                else:
                    continue
                source = self.tasks._indexed_source(
                    principal_id, coding_task, relative_path)
                size = len(source.content.encode("utf-8"))
                if size <= 262144 and total + size <= 2 * 1024 * 1024:
                    target_sources.append(source)
                    total += size
                if len(sources) + len(verification_sources) >= 50:
                    break
            if not sources:
                raise EngineeringJobError("indexed_source_unavailable")
            if binding:
                if (len(verification_sources) != binding["protected_test_count"]
                        or _source_set_digest(verification_sources) != binding["protected_test_sha256"]):
                    raise EngineeringJobError("protected_test_snapshot_stale")
                if _source_set_digest(sources) != binding["implementation_base_sha256"]:
                    raise EngineeringJobError("implementation_base_snapshot_stale")
            manifest = dict(coding_task.manifest)
            # This execution grant is derived only from the persisted human
            # approval and remains separate from repository capability grants.
            manifest["execution_enabled"] = True
            manifest["process_execution_enabled"] = True
            budgets = manifest["budgets"]
            task = AgentTaskInput(
                coding_task.id, workspace_id, job["repository_id"], job["base_commit"],
                request_text, manifest, tuple(sources),
                int(budgets["wall_time_seconds"]), int(budgets["max_files"]),
                int(budgets["max_file_bytes"]), int(budgets["max_diff_bytes"]),
                tuple(allowed_scope) if allowed_scope is not None else None,
                tuple(verification_sources),
                creatable_paths=creatable_scope,
                read_only_context_paths=ro_scope,
            )
            commands_data = job["commands"]
            commands = tuple(PythonCommandRequest(
                PythonCommand(item["command"]), tuple(item["arguments"]))
                for item in commands_data
            )
            for command in commands:
                validate_command(command)
            if len(commands) > 8 or approval_receipt != job["authorization_sha256"]:
                raise EngineeringJobError("engineering_approval_invalid")
            limits = ResourceLimits(**job["limits"])
            limits.validate()
            selected_model = (job.get("plan") or {}).get("model_selection", {}).get("selected_model")
            if selected_model is not None and getattr(model, "model", None) != selected_model:
                raise EngineeringJobError("engineering_model_selection_mismatch")
            expires = datetime.fromisoformat(job["authorization_expires_at"])
            remaining = (expires - datetime.now(timezone.utc)).total_seconds()
            if not 0 < remaining <= 600:
                raise EngineeringJobError("engineering_authorization_expired")
            authorization = authorize_execution(
                confirmed=True, task_id=task.task_id, principal_id=principal_id,
                task=task, manifest_sha256=hashlib.sha256(_json(manifest).encode()).hexdigest(),
                commands=commands, expires_monotonic=__import__("time").monotonic() + remaining,
                limits=limits,
                implement_before_test=bool(binding.get("implement_before_test", False)),
            )
            if not self.authorization_current(job_id, generation):
                raise EngineeringJobError("engineering_authorization_revoked")
            backend.start(task, limits)
            started = True
            self.update_progress(principal_id, workspace_id, job_id, generation,
                                 {"phase": "testing", "percent": 20})
            supervisor = EngineeringSupervisor(model, backend, max_repairs=2, limits=limits)
            persisted_execution_results: list[dict[str, object]] = []
            progress_percent = 20

            def persist_supervisor_progress(progress: dict[str, object]) -> None:
                nonlocal progress_percent
                progress_percent = max(progress_percent, int(progress["percent"]))
                execution_result = progress.get("result")
                if isinstance(execution_result, ExecutionResult):
                    persisted_execution_results.append({
                        "exit_code": execution_result.exit_code,
                        "cancelled": execution_result.cancelled,
                        "simulated": execution_result.simulated,
                        "stdout": execution_result.stdout[:1800],
                        "stderr": execution_result.stderr[:1800],
                        "resource_usage": execution_result.resource_usage,
                    })
                self.update_progress(
                    principal_id, workspace_id, job_id, generation,
                    {
                        "phase": str(progress["phase"]),
                        "percent": min(99, progress_percent),
                        "detail": str(progress.get("detail") or "")[:500],
                    },
                    results=list(persisted_execution_results),
                )

            execution_results = supervisor.run(
                task, authorization, cancelled,
                lambda _auth: self.authorization_current(job_id, generation),
                progress_callback=persist_supervisor_progress,
            )
            results = [{
                "exit_code": result.exit_code, "cancelled": result.cancelled,
                "simulated": result.simulated,
                "stdout": result.stdout[:12000], "stderr": result.stderr[:12000],
                "resource_usage": result.resource_usage,
                "command_id": commands[min(index, len(commands) - 1)].command.value,
                "authorization_sha256": approval_receipt,
                "runtime_authorization_sha256": authorization.authorization_sha256,
                "source_snapshot_sha256": authorization.source_snapshot_sha256,
                **(
                    {"test_outcome": _unittest_outcome(result)}
                    if commands[min(index, len(commands) - 1)].command is PythonCommand.UNITTEST
                    else {}
                ),
            } for index, result in enumerate(execution_results)]
            if cancelled.is_set() or not self.authorization_current(job_id, generation):
                raise EngineeringJobError("engineering_authorization_revoked")
            artifacts = backend.export_artifacts(task.task_id)
            state = "completed" if execution_results and execution_results[-1].exit_code == 0 else "failed"
            if task.verification_sources and state == "completed":
                expected_tested_digest = execution_results[-1].tested_artifact_sha256
                if (not expected_tested_digest
                        or _artifact_set_digest(artifacts) != expected_tested_digest):
                    state = "failed"
                    results.append({
                        "phase": "independent_verification_failed",
                        "error_code": "final_artifact_differs_from_tested_snapshot",
                    })
        except Exception as exc:
            state = "cancelled" if cancelled.is_set() else "failed"
            detail = str(exc)
            code = (detail if re.fullmatch(r"[a-zA-Z0-9_]{1,80}", detail)
                    else type(exc).__name__)
            results = [{"phase": "execution_failed", "error_code": code}]
        finally:
            try:
                backend.close(job.get("coding_task_id"), quarantine=state != "completed")
                cleanup_confirmed = getattr(backend, "_container_id", None) is None
                if not hasattr(backend, "_container_id"):
                    cleanup_confirmed = True
            except Exception:
                cleanup_confirmed = False
        backend_attestation = None
        if type(backend) is RestrictedDockerBackend and cleanup_confirmed:
            backend_attestation = backend.execution_attestation
            if backend_attestation is not None:
                backend_attestation = {**backend_attestation, "cleanup_verified": True}
        for item in results:
            if backend_attestation is not None:
                item["backend_attestation"] = backend_attestation
        if not started and getattr(backend, "_container_id", None) is None:
            cleanup_confirmed = True
        final = self.finish(
            principal_id, workspace_id, job_id, generation, state=state,
            results=results, cleanup_confirmed=cleanup_confirmed,
        )
        if final["state"] == "completed" and artifacts:
            plan_binding = (job.get("plan") or {}).get("project_binding") or {}
            allowed_paths = set(
                plan_binding.get("allowed_paths", [source.relative_path for source in sources])
            ) | set(plan_binding.get("creatable_paths") or ())
            self.store_artifacts(principal_id, workspace_id, job_id, artifacts, allowed_paths)
            final = self.get(principal_id, workspace_id, job_id)
        return final

    def recover_after_restart(self) -> list[str]:
        """Fence every active worker; never resume backend execution after restart."""
        recovered = []
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                rows = connection.execute(
                    "SELECT * FROM engineering_jobs WHERE state IN ('planning','authorized','running','cancelling')"
                ).fetchall()
                for row in rows:
                    state = "quarantined" if row["state"] in {"running", "cancelling"} else "interrupted"
                    cleanup = "quarantined" if state == "quarantined" else row["cleanup_state"]
                    generation = row["worker_generation"] + 1
                    connection.execute(
                        "UPDATE engineering_jobs SET state=?,cleanup_state=?,cancel_requested=1,worker_generation=?,revocation_reason='backend_restart',updated_at=? WHERE id=?",
                        (state, cleanup, generation, _now(), row["id"]),
                    )
                    fresh = connection.execute("SELECT * FROM engineering_jobs WHERE id=?", (row["id"],)).fetchone()
                    self._event(connection, fresh, "job_recovered_after_restart", {"execution_resumed": "false"})
                    recovered.append(row["id"])
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        return recovered

    def events(self, principal_id: str, workspace_id: str, job_id: str) -> list[dict[str, object]]:
        with self.db._connection() as connection:
            Database._require_access(connection, principal_id, workspace_id, Permission.READ)
            rows = connection.execute(
                "SELECT event_type,metadata_json,created_at FROM engineering_job_events WHERE job_id=? AND workspace_id=? AND principal_id=? ORDER BY id LIMIT 500",
                (job_id, workspace_id, principal_id),
            ).fetchall()
            if not rows:
                exists = connection.execute("SELECT 1 FROM engineering_jobs WHERE id=? AND workspace_id=? AND principal_id=?",
                                            (job_id, workspace_id, principal_id)).fetchone()
                if not exists:
                    raise EngineeringJobError("engineering_job_unavailable")
            return [{"event": row["event_type"], "metadata": json.loads(row["metadata_json"]),
                     "created_at": row["created_at"]} for row in rows]

    @staticmethod
    def _execution_request_text(job: dict[str, object]) -> str:
        """Carry the exact approved project-task contract into code generation."""
        plan = job.get("plan")
        plan = plan if isinstance(plan, dict) else {}
        binding = plan.get("project_binding")
        if not isinstance(binding, dict):
            return str(job["objective"])

        criteria = binding.get("acceptance_criteria")
        steps = plan.get("steps")
        test_targets = plan.get("test_targets")
        if (not isinstance(binding.get("task_title"), str)
                or not isinstance(binding.get("task_description"), str)
                or not isinstance(criteria, list)
                or any(not isinstance(item, str) for item in criteria)
                or not isinstance(steps, list)
                or any(not isinstance(item, str) for item in steps)
                or not isinstance(test_targets, list)
                or any(not isinstance(item, str) for item in test_targets)):
            raise EngineeringJobError("engineering_task_context_invalid")
        context = {
            "objective": job["objective"],
            "approved_project_task": {
                "title": binding["task_title"],
                "description": binding["task_description"],
                "acceptance_criteria": criteria,
            },
            "approved_implementation_plan": {
                "summary": plan.get("summary", ""),
                "steps": steps,
                "test_targets": test_targets,
            },
        }
        request = json.dumps(context, ensure_ascii=False, separators=(",", ":"))
        if len(request) > 4000:
            raise EngineeringJobError("engineering_task_context_limit")
        return request


class EngineeringJobWorkerManager:
    """Bounded async worker manager wired behind the default-off execution gate."""

    def __init__(self, service: EngineeringJobService, *,
                 backend_factory: Callable[[], object] | None = None,
                 model_factory: Callable[..., LocalPythonEngineeringAdapter] | None = None,
                 max_concurrent_jobs: int = 1) -> None:
        if type(max_concurrent_jobs) is not int or not 1 <= max_concurrent_jobs <= 4:
            raise ValueError("engineering_worker_concurrency_invalid")
        self.service = service
        self._backend_factory = backend_factory
        self._model_factory = model_factory
        self._max_concurrent_jobs = max_concurrent_jobs
        self._lock = threading.RLock()
        self._workers: dict[str, tuple[threading.Thread, str, str]] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._closing = False

    @property
    def can_execute(self) -> bool:
        return (
            self.service.execution_enabled is True
            and callable(self._backend_factory)
            and callable(self._model_factory)
            and not self._closing
        )

    def active_job_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._workers))

    def submit(self, principal_id: str, workspace_id: str, job_id: str) -> dict[str, object]:
        if not self.can_execute:
            raise EngineeringJobError("real_execution_disabled")
        job = self.service.get(principal_id, workspace_id, job_id)
        if job["state"] != "authorized":
            raise EngineeringJobError("engineering_authorization_required")
        if self.service.execution_scope is not None and not self.service.execution_scope_allows_job(
            principal_id, workspace_id, job_id
        ):
            raise EngineeringJobError("acceptance_execution_scope_mismatch")
        with self._lock:
            if self._closing:
                raise EngineeringJobError("real_execution_disabled")
            if job_id in self._workers:
                raise EngineeringJobError("engineering_job_already_running")
            if len(self._workers) >= self._max_concurrent_jobs:
                raise EngineeringJobError("engineering_worker_busy")
            for finished_id, finished_thread in list(self._threads.items()):
                if finished_id not in self._workers and not finished_thread.is_alive():
                    self._threads.pop(finished_id, None)
            thread = threading.Thread(
                target=self._run_worker,
                args=(principal_id, workspace_id, job_id),
                name=f"jarvis-engineering-worker-{job_id[:8]}",
                daemon=True,
            )
            self._workers[job_id] = (thread, principal_id, workspace_id)
            self._threads[job_id] = thread
            active_count = len(self._workers)
        thread.start()
        return {"job_id": job_id, "dispatched": True, "active_workers": active_count}

    def _run_worker(self, principal_id: str, workspace_id: str, job_id: str) -> None:
        try:
            assert self._backend_factory is not None and self._model_factory is not None
            backend = self._backend_factory()
            job = self.service.get(principal_id, workspace_id, job_id)
            selected_model = (job.get("plan") or {}).get(
                "model_selection", {}
            ).get("selected_model")
            factory_signature = inspect.signature(self._model_factory)
            accepts_selection = any(
                parameter.kind in {
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    inspect.Parameter.VAR_POSITIONAL,
                }
                for parameter in factory_signature.parameters.values()
            )
            model = (
                self._model_factory(selected_model)
                if selected_model and accepts_selection
                else self._model_factory()
            )
            if selected_model and getattr(model, "model", None) != selected_model:
                raise EngineeringJobError("engineering_model_selection_mismatch")
            self.service.execute_authorized(principal_id, workspace_id, job_id, backend, model)
        except Exception as exc:
            # Failure/quarantine/cancellation state is persisted inside execute_authorized
            # or remains fenced if claim failed before execution started.
            try:
                self.service.fail_authorized_preflight(
                    principal_id, workspace_id, job_id, str(exc)
                )
            except Exception:
                pass
        finally:
            with self._lock:
                self._workers.pop(job_id, None)

    def wait_for(self, job_id: str, timeout: float = 10.0) -> bool:
        with self._lock:
            thread = self._threads.get(job_id)
            if thread is None:
                entry = self._workers.get(job_id)
                thread = entry[0] if entry is not None else None
        if thread is None:
            return True
        if thread is not threading.current_thread():
            thread.join(timeout=timeout)
        if not thread.is_alive():
            with self._lock:
                if self._threads.get(job_id) is thread and job_id not in self._workers:
                    self._threads.pop(job_id, None)
            return True
        return False

    def shutdown(self, timeout: float = 5.0) -> None:
        deadline = __import__("time").monotonic() + max(0.0, timeout)
        with self._lock:
            self._closing = True
            active = list(self._workers.items())
            threads = list(self._threads.items())
        for job_id, (_thread, principal_id, workspace_id) in active:
            try:
                self.service.cancel(principal_id, workspace_id, job_id, reason="user_cancelled")
            except Exception:
                pass
        for job_id, thread in threads:
            if thread is threading.current_thread():
                continue
            remaining = max(0.0, deadline - __import__("time").monotonic())
            thread.join(timeout=remaining)
            if not thread.is_alive():
                with self._lock:
                    if self._threads.get(job_id) is thread and job_id not in self._workers:
                        self._threads.pop(job_id, None)


__all__ = ["EngineeringJobError", "EngineeringJobService", "EngineeringJobWorkerManager"]
