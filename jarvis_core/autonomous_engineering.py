"""Local-first M12-C workflow composition over existing project and M09 services.

This module adds routing and project-task binding; it does not enable execution.
The M09 engineering job remains the durable execution record and safety gate.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import re
import secrets
from typing import Any

from .coding_agents import AgentTaskInput, CodingAuthorizationDenied, IndexedSourceInput
from .engineering_jobs import EngineeringJobError, EngineeringJobService
from .docker_execution import PINNED_PYTHON_IMAGE
from .intelligence_router import (
    CategoryBenchmarkEvidence,
    IntelligenceRouter,
    RoutingPreferences,
)
from .model_lifecycle import ResourceSnapshot
from .project_intelligence import ProjectIntelligenceService, TrustedExecutionVerifier
from .python_engineering import (
    DEFAULT_ENGINEERING_MODEL,
    EngineeringModelError,
    LocalPythonEngineeringAdapter,
    SAFE_PLANNING_MODEL_ERROR_CODES,
)
from .storage import AccessDenied, Database


LOCAL_ENGINEERING_MODELS = frozenset({
    "qwen3.5-4b",
    "ternary-bonsai-2-9b-q2_0",
    "prism-ml/bonsai-27b",
})
M12C_ACCEPTANCE_SOURCE_PATH = "examples/m12c_live_acceptance/src/discounts.py"
M12C_ACCEPTANCE_TEST_PATHS = (
    "verification/__init__.py",
    "verification/m12c_live_acceptance/__init__.py",
    "verification/m12c_live_acceptance/test_discounts.py",
)
M12C_ACCEPTANCE_TASK_TITLE = "Implement the percentage discount helper"
M12C_ACCEPTANCE_TASK_DESCRIPTION = (
    "Use percentage points, preserve cent precision, and reject invalid input ranges."
)
M12C_ACCEPTANCE_CRITERIA = (
    "The protected independent Python verification suite passes for the approved implementation snapshot.",
)
M12C_ACCEPTANCE_CRITERION_COMMAND_MAP = {
    M12C_ACCEPTANCE_CRITERIA[0]: ["python_unittest"],
}
# Pin these to the committed synthetic fixture source/test bytes. Updates to the
# fixture require a reviewed source change and corresponding focused tests.
M12C_ACCEPTANCE_SOURCE_SET_SHA256 = "32d3ffcfc2095356925646421f3f5bc1b780a74651bab177a689a62e2b7dc75f"
M12C_ACCEPTANCE_TEST_SET_SHA256 = "70b2d85a41ee986ad96ec67086bb5b175a212edd44b5070989d809164e5aab6a"
_PROTECTED_PATH_PARTS = frozenset({
    ".github", "eval", "tests", "test", "verification", "verifications",
})
_ENGINEERING_VERIFICATION_SECRET = secrets.token_bytes(32)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _protected_path(path: str) -> bool:
    parts = [part.casefold() for part in path.replace("\\", "/").split("/")]
    name = parts[-1] if parts else ""
    return (
        any(part in _PROTECTED_PATH_PARTS for part in parts)
        or name.startswith("test_")
        or name.endswith("_test.py")
        or name in {"conftest.py", "pytest.ini", "tox.ini"}
    )


def _test_path(path: str) -> bool:
    parts = [part.casefold() for part in path.replace("\\", "/").split("/")]
    name = parts[-1] if parts else ""
    if any(part in {"eval", "holdouts", ".git", ".env", ".github"} for part in parts):
        return False
    return (
        path.replace("\\", "/") in {
            "verification/__init__.py",
            "verification/m12c_live_acceptance/__init__.py",
        }
        or
        any(part in {"test", "tests"} for part in parts)
        or (name.startswith("test_") and name.endswith(".py"))
        or name.endswith("_test.py")
        or name in {"conftest.py", "pytest.ini", "tox.ini"}
    )


def m12c_live_acceptance_scope() -> dict[str, object]:
    """Narrow M09 enablement to this one synthetic, read-only-test fixture."""
    if not (
        re.fullmatch(r"[0-9a-f]{64}", M12C_ACCEPTANCE_SOURCE_SET_SHA256)
        and re.fullmatch(r"[0-9a-f]{64}", M12C_ACCEPTANCE_TEST_SET_SHA256)
    ):
        raise EngineeringJobError("acceptance_fixture_digest_not_pinned")
    return {
        "selected_model": "qwen3.5-4b",
        "task_title": M12C_ACCEPTANCE_TASK_TITLE,
        "task_description": M12C_ACCEPTANCE_TASK_DESCRIPTION,
        "acceptance_criteria": list(M12C_ACCEPTANCE_CRITERIA),
        "criterion_command_map": M12C_ACCEPTANCE_CRITERION_COMMAND_MAP,
        "allowed_paths": [M12C_ACCEPTANCE_SOURCE_PATH],
        "protected_test_paths": list(M12C_ACCEPTANCE_TEST_PATHS),
        "implementation_base_sha256": M12C_ACCEPTANCE_SOURCE_SET_SHA256,
        "protected_test_sha256": M12C_ACCEPTANCE_TEST_SET_SHA256,
        "max_wall_seconds": 120,
        "max_memory_bytes": 512 * 1024 * 1024,
        "max_process_count": 32,
        "max_cpu_seconds": 60,
        "max_writable_bytes": 64 * 1024 * 1024,
        "max_output_bytes": 256 * 1024,
    }


@dataclass(frozen=True)
class LocalModelSelection:
    selected_model: str
    execution_preference: str
    route: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "selected_model": self.selected_model,
            "execution_preference": self.execution_preference,
            "route": self.route,
        }


@dataclass(frozen=True)
class TrustedEngineeringExecutionReceipt:
    """Process-local authenticated digest binding an observed isolated run."""

    task_revision: str
    repository_id: str
    base_commit: str
    approved_plan_sha256: str
    authorization_sha256: str
    source_snapshot_sha256: str
    artifact_set_sha256: str
    protected_test_sha256: str
    resource_admission_sha256: str
    command_identity_sha256: str
    test_results_sha256: str
    execution_attestation_sha256: str
    criterion_results: tuple[dict[str, Any], ...]
    test_outcomes: tuple[dict[str, Any], ...]
    observed_at: str
    _signature: str

    @classmethod
    def issue(cls, **evidence: Any) -> "TrustedEngineeringExecutionReceipt":
        for key in (
            "task_revision", "approved_plan_sha256", "authorization_sha256",
            "source_snapshot_sha256", "artifact_set_sha256",
            "protected_test_sha256", "resource_admission_sha256",
            "command_identity_sha256",
            "test_results_sha256", "execution_attestation_sha256",
        ):
            if not isinstance(evidence.get(key), str) or not re.fullmatch(
                r"[0-9a-f]{64}", evidence[key]
            ):
                raise ValueError("trusted_engineering_evidence_digest_invalid")
        if (not isinstance(evidence.get("repository_id"), str)
                or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", evidence.get("base_commit", ""))
                or not evidence.get("test_outcomes")
                or any(outcome.get("passed") is not True for outcome in evidence["test_outcomes"])):
            raise ValueError("trusted_engineering_observation_invalid")
        if type(evidence.get("criterion_results")) is not tuple:
            raise ValueError("trusted_engineering_criteria_invalid")
        evidence["observed_at"] = datetime.now(timezone.utc).isoformat()
        payload = json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode()
        signature = hmac.new(
            _ENGINEERING_VERIFICATION_SECRET, payload, hashlib.sha256
        ).hexdigest()
        return cls(**evidence, _signature=signature)

    def is_authentic(self) -> bool:
        payload = json.dumps({
            "task_revision": self.task_revision,
            "repository_id": self.repository_id,
            "base_commit": self.base_commit,
            "approved_plan_sha256": self.approved_plan_sha256,
            "authorization_sha256": self.authorization_sha256,
            "source_snapshot_sha256": self.source_snapshot_sha256,
            "artifact_set_sha256": self.artifact_set_sha256,
            "protected_test_sha256": self.protected_test_sha256,
            "resource_admission_sha256": self.resource_admission_sha256,
            "command_identity_sha256": self.command_identity_sha256,
            "test_results_sha256": self.test_results_sha256,
            "execution_attestation_sha256": self.execution_attestation_sha256,
            "criterion_results": self.criterion_results,
            "test_outcomes": self.test_outcomes,
            "observed_at": self.observed_at,
        }, sort_keys=True, separators=(",", ":")).encode()
        expected = hmac.new(
            _ENGINEERING_VERIFICATION_SECRET, payload, hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(expected, self._signature)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_revision": self.task_revision,
            "repository_id": self.repository_id,
            "base_commit": self.base_commit,
            "approved_plan_sha256": self.approved_plan_sha256,
            "authorization_sha256": self.authorization_sha256,
            "source_snapshot_sha256": self.source_snapshot_sha256,
            "artifact_set_sha256": self.artifact_set_sha256,
            "protected_test_sha256": self.protected_test_sha256,
            "resource_admission_sha256": self.resource_admission_sha256,
            "command_identity_sha256": self.command_identity_sha256,
            "test_results_sha256": self.test_results_sha256,
            "execution_attestation_sha256": self.execution_attestation_sha256,
            "criterion_results": self.criterion_results,
            "test_outcomes": list(self.test_outcomes),
            "observed_at": self.observed_at,
            "signature": self._signature,
            "signature_scope": "current_process_only",
        }


class LocalEngineeringModelRouter:
    """Use the existing evidence-based router, constrained to local models only."""

    def __init__(
        self,
        *,
        router: IntelligenceRouter | None = None,
        benchmark_evidence: dict[str, CategoryBenchmarkEvidence] | None = None,
    ) -> None:
        self.router = router or IntelligenceRouter(benchmark_evidence=benchmark_evidence)

    def select(
        self,
        objective: str,
        *,
        selected_model: str | None = None,
        local_only: bool = True,
        available_models: set[str] | frozenset[str] | None = None,
        active_model: str | None = None,
        telemetry: ResourceSnapshot | None = None,
    ) -> LocalModelSelection:
        if local_only is not True:
            raise AccessDenied("external_engineering_routing_not_enabled")
        available = set(available_models or LOCAL_ENGINEERING_MODELS)
        available.intersection_update(LOCAL_ENGINEERING_MODELS)
        if selected_model is not None:
            if selected_model not in LOCAL_ENGINEERING_MODELS:
                raise AccessDenied("model_not_allowlisted_for_local_engineering")
            if selected_model not in available:
                raise EngineeringJobError("local_model_unavailable")
            return LocalModelSelection(
                selected_model,
                "local_only",
                {
                    "reason": "explicit_local_model_selection",
                    "evidence_basis": "user_preference",
                    "escalated": False,
                    "requires_model_switch": active_model not in (None, selected_model),
                },
            )

        decision = self.router.route(
            objective,
            preferences=RoutingPreferences(
                preferred_model=DEFAULT_ENGINEERING_MODEL,
                allow_escalation=True,
                allow_auto_switch=False,
                min_measured_gain=0.10,
                min_sample_count=3,
            ),
            available_models=available,
            active_model=active_model,
            telemetry=telemetry,
        )
        # Bonsai 2 9B's existing M10 score was below Qwen's (20/25 vs 21/25).
        # It remains explicitly selectable, never parameter-count-escalated.
        if decision.selected_model not in available:
            if DEFAULT_ENGINEERING_MODEL not in available:
                raise EngineeringJobError("local_model_unavailable")
            selected = DEFAULT_ENGINEERING_MODEL
            route = {
                "reason": "preferred_local_model_unavailable",
                "evidence_basis": "availability_check",
                "escalated": False,
                "requires_model_switch": active_model not in (None, selected),
            }
        else:
            selected = decision.selected_model
            route = decision.to_dict()
        if selected != DEFAULT_ENGINEERING_MODEL and not decision.escalated:
            selected = DEFAULT_ENGINEERING_MODEL
            route["reason"] = "no_measured_category_gain_keep_qwen_default"
            route["escalated"] = False
        return LocalModelSelection(selected, "local_only", route)


class ProjectTaskEngineeringCoordinator:
    """Bind M12-A tasks to the existing durable M09 engineering-job lifecycle."""

    def __init__(
        self,
        database: Database,
        projects: ProjectIntelligenceService,
        jobs: EngineeringJobService,
        *,
        model_router: LocalEngineeringModelRouter | None = None,
        intelligence_reports=None,
    ) -> None:
        self.db = database
        self.projects = projects
        self.jobs = jobs
        self.model_router = model_router or LocalEngineeringModelRouter()
        self.intelligence_reports = intelligence_reports

    def select_model_for_project_task(
        self,
        principal_id: str,
        workspace_id: str,
        project_id: str,
        task_key: str,
        *,
        selected_model: str | None = None,
        available_models: set[str] | frozenset[str] | None = None,
        telemetry: ResourceSnapshot | None = None,
    ) -> LocalModelSelection:
        self.projects.get_project(principal_id, project_id, workspace_id=workspace_id)
        task = next(
            (item for item in self.projects.list_tasks(
                principal_id, project_id, workspace_id=workspace_id
            ) if item.task_key == task_key),
            None,
        )
        if task is None:
            raise EngineeringJobError("project_task_unavailable")
        return self.model_router.select(
            f"{task.title}\n{task.description}\n"
            + "\n".join(task.acceptance_criteria),
            selected_model=selected_model, local_only=True,
            available_models=available_models, telemetry=telemetry,
        )

    def prepare(
        self,
        principal_id: str,
        workspace_id: str,
        project_id: str,
        task_key: str,
        allowed_paths: list[str] | tuple[str, ...],
        planner: LocalPythonEngineeringAdapter,
        *,
        verification_paths: list[str] | tuple[str, ...] | None = None,
        criterion_command_map: dict[str, list[str]] | None = None,
        selected_model: str | None = None,
        route_selection: LocalModelSelection | None = None,
        available_models: set[str] | frozenset[str] | None = None,
        telemetry: ResourceSnapshot | None = None,
    ) -> dict[str, Any]:
        project = self.projects.get_project(
            principal_id, project_id, workspace_id=workspace_id
        )
        task = next(
            (item for item in self.projects.list_tasks(
                principal_id, project_id, workspace_id=workspace_id
            ) if item.task_key == task_key),
            None,
        )
        if task is None:
            raise EngineeringJobError("project_task_unavailable")
        if task.status in {"completed", "cancelled"}:
            raise EngineeringJobError("project_task_not_actionable")
        if not project.repository_id:
            raise EngineeringJobError("project_repository_unavailable")
        if type(allowed_paths) not in (list, tuple) or not 1 <= len(allowed_paths) <= 50:
            raise ValueError("engineering_scope_required")
        paths: list[str] = []
        seen: set[str] = set()
        for path in allowed_paths:
            if (not isinstance(path, str) or not path or len(path) > 240
                    or path.startswith(("/", "\\")) or "\\" in path
                    or any(p in {"", ".", ".."} for p in path.split("/"))
                    or ":" in path or _protected_path(path)):
                raise AccessDenied("engineering_scope_path_rejected")
            if path in seen:
                raise ValueError("engineering_scope_duplicate_path")
            seen.add(path)
            paths.append(path)

        if getattr(planner, "model", None) not in LOCAL_ENGINEERING_MODELS:
            raise AccessDenied("planner_must_use_allowlisted_local_model")
        selection = route_selection or self.model_router.select(
            f"{task.title}\n{task.description}",
            selected_model=selected_model or planner.model,
            local_only=True, available_models=available_models, telemetry=telemetry,
        )
        if selection.selected_model != planner.model:
            raise EngineeringJobError("planner_model_selection_mismatch")

        repository = next(
            (repo for repo in self.jobs.tasks.repositories.list_repositories(
                principal_id, workspace_id
            ) if repo.id == project.repository_id),
            None,
        )
        if (repository is None or repository.index_status != "ready"
                or not repository.head_commit):
            raise EngineeringJobError("repository_snapshot_stale")
        objective = (
            f"{task.title}\n\n{task.description}\n\nAcceptance criteria:\n"
            + "\n".join(f"- {criterion}" for criterion in task.acceptance_criteria)
        )
        intelligence_binding = None
        if self.intelligence_reports is not None:
            intelligence_binding = self.intelligence_reports.current_project_repository_report(
                principal_id, workspace_id, project_id, repository.id, repository.head_commit
            )
        reused_failed_job = task.coding_task_id is not None
        if reused_failed_job:
            partial = self.jobs.find_job_for_coding_task(
                principal_id, workspace_id, task.coding_task_id
            )
            if partial is None:
                raise EngineeringJobError("linked_coding_task_job_unavailable")
            job = self.jobs.recover_failed_planning_job(
                principal_id, workspace_id, partial["id"],
                coding_task_id=task.coding_task_id,
                repository_id=repository.id,
                base_commit=repository.head_commit,
                objective=objective,
            )
        else:
            job = self.jobs.create(
                principal_id, workspace_id, repository.id, repository.head_commit, objective
            )
        try:
            if not reused_failed_job:
                self.projects.link_coding_task(
                    principal_id, project_id, task_key, str(job["coding_task_id"]),
                    workspace_id=workspace_id,
                )
            coding_task = self.jobs.tasks.get_task(principal_id, job["coding_task_id"])
            if verification_paths is None:
                with self.db._connection() as connection:
                    rows = connection.execute(
                        "SELECT relative_path FROM developer_files WHERE workspace_id=? "
                        "AND repository_id=? AND commit_sha=? ORDER BY relative_path LIMIT 100",
                        (workspace_id, repository.id, repository.head_commit),
                    ).fetchall()
                protected_paths = sorted(
                    row["relative_path"] for row in rows
                    if _test_path(row["relative_path"])
                )
            else:
                if (type(verification_paths) not in (list, tuple)
                        or not 1 <= len(verification_paths) <= 50):
                    raise ValueError("protected_test_scope_required")
                protected_paths = []
                for path in verification_paths:
                    if not isinstance(path, str) or not _test_path(path):
                        raise AccessDenied("protected_test_path_rejected")
                    if path in protected_paths:
                        raise ValueError("protected_test_path_duplicate")
                    protected_paths.append(path)
                protected_paths.sort()
            sources = tuple(
                self.jobs.tasks._indexed_source(principal_id, coding_task, path)
                for path in sorted(paths)
            )
            if not set(paths) <= {source.relative_path for source in sources}:
                raise EngineeringJobError("engineering_scope_snapshot_mismatch")
            protected_sources = tuple(
                self.jobs.tasks._indexed_source(principal_id, coding_task, path)
                for path in protected_paths
            )
            if not protected_sources:
                raise EngineeringJobError("protected_test_suite_unavailable")
            protected_test_digest = _sha256(json.dumps(
                [(source.relative_path, source.content_sha256) for source in protected_sources],
                sort_keys=True, separators=(",", ":"),
            ))
            criterion_commands = criterion_command_map or {}
            if (
                type(criterion_commands) is not dict
                or any(
                    not isinstance(criterion, str)
                    or criterion not in task.acceptance_criteria
                    or type(commands) is not list
                    or not commands
                    or any(command != "python_unittest" for command in commands)
                    for criterion, commands in criterion_commands.items()
                )
            ):
                raise ValueError("acceptance_criterion_command_map_invalid")
            implementation_base_digest = _sha256(json.dumps(
                sorted((source.relative_path, source.content_sha256) for source in sources),
                separators=(",", ":"),
            ))
            budget = coding_task.manifest["budgets"]
            envelope = AgentTaskInput(
                coding_task.id, workspace_id, repository.id, repository.head_commit,
                job["objective"], coding_task.manifest, sources,
                int(budget["wall_time_seconds"]), min(int(budget["max_files"]), len(paths)),
                int(budget["max_file_bytes"]), int(budget["max_diff_bytes"]),
                tuple(paths), (),
            )
            plan = planner.plan(envelope)
            binding = {
                "project_id": project.id,
                "task_key": task.task_key,
                "task_title": task.title,
                "task_description": task.description,
                "task_revision": task.current_task_revision(),
                "acceptance_criteria": list(task.acceptance_criteria),
                "criterion_command_map": criterion_commands,
                "allowed_paths": paths,
                "repository_id": repository.id,
                "base_commit": repository.head_commit,
                "protected_test_sha256": protected_test_digest,
                "protected_test_count": len(protected_sources),
                "protected_test_paths": protected_paths,
                "implementation_base_sha256": implementation_base_digest,
            }
            if intelligence_binding is not None:
                binding["m12d_repository_report"] = intelligence_binding
            saved = self.jobs.save_plan(principal_id, job["id"], {
                "summary": plan.summary,
                "steps": list(plan.steps),
                "risks": list(plan.risks),
                "test_targets": list(plan.test_targets),
                "model_selection": selection.to_dict(),
                "project_binding": binding,
            })
            return saved
        except Exception as exc:
            try:
                if isinstance(exc, CodingAuthorizationDenied):
                    failure_code = str(exc)
                elif isinstance(exc, AccessDenied):
                    reason = str(exc)
                    failure_code = (
                        reason if re.fullmatch(r"[a-z][a-z0-9_:-]{0,95}", reason)
                        else "access_denied"
                    )
                elif isinstance(exc, EngineeringModelError):
                    code = str(exc)
                    failure_code = (
                        code if code in SAFE_PLANNING_MODEL_ERROR_CODES
                        else "engineering_model_error"
                    )
                elif isinstance(exc, EngineeringJobError):
                    failure_code = str(exc)
                elif isinstance(exc, ValueError):
                    failure_code = "engineering_plan_invalid"
                else:
                    failure_code = "engineering_plan_failed"
                self.jobs.fail_planning(principal_id, job["id"], failure_code)
            except Exception:
                pass
            raise

    def approve(
        self,
        principal_id: str,
        workspace_id: str,
        job_id: str,
        expected_plan_sha256: str,
    ) -> dict[str, Any]:
        job = self.jobs.get(principal_id, workspace_id, job_id)
        self._assert_project_snapshot_current(principal_id, workspace_id, job)
        return self.jobs.approve(
            principal_id, workspace_id, job_id, expected_plan_sha256
        )

    def _assert_project_snapshot_current(
        self, principal_id: str, workspace_id: str, job: dict[str, Any]
    ) -> None:
        plan = job.get("plan") or {}
        binding = plan.get("project_binding")
        if not binding:
            return
        if (binding.get("repository_id") != job["repository_id"]
                or binding.get("base_commit") != job["base_commit"]):
            raise EngineeringJobError("project_engineering_binding_mismatch")
        current = next(
            (item for item in self.projects.list_tasks(
                principal_id, binding["project_id"], workspace_id=workspace_id
            ) if item.task_key == binding["task_key"]),
            None,
        )
        if current is None or current.current_task_revision() != binding["task_revision"]:
            raise EngineeringJobError("project_task_revision_stale")
        if current.acceptance_criteria != tuple(binding["acceptance_criteria"]):
            raise EngineeringJobError("project_task_acceptance_stale")

    def verify_completed_job(
        self, principal_id: str, workspace_id: str, job_id: str
    ) -> dict[str, Any]:
        """Persist execution evidence for review; never self-certify task completion."""
        job = self.jobs.get(principal_id, workspace_id, job_id)
        self._assert_project_snapshot_current(principal_id, workspace_id, job)
        results = job.get("results") or []
        artifacts = self.jobs.artifacts(principal_id, workspace_id, job_id)
        resource_samples = [
            {
                "command_id": item.get("command_id"),
                **item["resource_usage"],
            }
            for item in results
            if isinstance(item.get("resource_usage"), dict)
        ]
        resource_peak_memory = max(
            (item.get("memory_peak_bytes", 0) for item in resource_samples),
            default=0,
        )
        resource_peak_pids = max(
            (item.get("pids_current", 0) for item in resource_samples),
            default=0,
        )
        command_identity = _sha256(json.dumps(
            job.get("commands") or [], sort_keys=True, separators=(",", ":")
        ))
        results_digest = _sha256(json.dumps(
            results, sort_keys=True, separators=(",", ":")
        ))
        artifact_digest = _sha256(json.dumps(
            [(item["path"], item["sha256"]) for item in artifacts],
            sort_keys=True, separators=(",", ":"),
        ))
        commands = job.get("commands") or []
        last_by_command: dict[str, dict[str, Any]] = {}
        for item in results:
            last_by_command[str(item.get("command_id") or "")] = item
        expected_commands = {
            str(item.get("command")) for item in commands if isinstance(item, dict)
        }
        final_outcomes = tuple(
            last_by_command.get(command, {}).get("test_outcome", {})
            for command in sorted(expected_commands)
        )
        source_snapshots = {
            item.get("source_snapshot_sha256") for item in results
        }
        source_snapshot_sha256 = (
            next(iter(source_snapshots))
            if len(source_snapshots) == 1 else None
        )
        authorization_digests = {
            item.get("authorization_sha256") for item in results
        }
        authorization_sha256 = (
            next(iter(authorization_digests))
            if len(authorization_digests) == 1 else None
        )
        binding = (job.get("plan") or {}).get("project_binding", {})
        protected_test_sha256 = binding.get("protected_test_sha256")
        resource_admission = (job.get("progress") or {}).get("resource_admission")
        resource_admission_valid = bool(
            isinstance(resource_admission, dict)
            and resource_admission.get("active_model") == "qwen3.5-4b"
            and type(resource_admission.get("free_ram_bytes")) is int
            and resource_admission["free_ram_bytes"] >= 4 * 1024**3 + 512 * 1024**2
            and type(resource_admission.get("free_vram_bytes")) is int
            and resource_admission["free_vram_bytes"] >= 4 * 1024**3
        )
        resource_admission_sha256 = (
            _sha256(json.dumps(resource_admission, sort_keys=True, separators=(",", ":")))
            if resource_admission_valid else None
        )
        final_attestations = tuple(
            last_by_command.get(command, {}).get("backend_attestation", {})
            for command in sorted(expected_commands)
        )
        attestation_valid = bool(final_attestations) and len(final_attestations) == len(final_outcomes) and all(
            isinstance(item, dict)
            and item.get("backend") == "m09_restricted_docker"
            and item.get("image_digest") == PINNED_PYTHON_IMAGE.rsplit("@", 1)[1]
            and item.get("uid") == 65532
            and item.get("network_mode") == "none"
            and item.get("readonly_root") is True
            and item.get("cap_drop") == ["ALL"]
            and item.get("no_new_privileges") is True
            and item.get("bind_mounts") == []
            and item.get("verification_assets_immutable_observed") is True
            and item.get("tested_code_snapshot_immutable_observed") is True
            and item.get("cleanup_verified") is True
            and item.get("memory_limit_bytes") == job.get("limits", {}).get("memory_bytes")
            and item.get("process_limit") == job.get("limits", {}).get("process_count")
            and type(item.get("cpu_quota")) is int and item["cpu_quota"] > 0
            and item.get("verification_assets_sha256") == protected_test_sha256
            and item.get("tested_artifact_sha256") == outcome.get("tested_artifact_sha256")
            for item, outcome in zip(final_attestations, final_outcomes)
        )
        execution_attestation_sha256 = _sha256(json.dumps(
            final_attestations, sort_keys=True, separators=(",", ":")
        ))
        actual_results = (
            bool(expected_commands)
            and len(final_outcomes) == len(expected_commands)
            and all(
                outcome.get("passed") is True
                and outcome.get("tested_artifact_sha256") == artifact_digest
                for outcome in final_outcomes
            )
            and all(
                last_by_command.get(command, {}).get("simulated") is False
                for command in expected_commands
            )
            and all(
                isinstance(last_by_command.get(command, {}).get("resource_usage"), dict)
                and all(
                    type(last_by_command[command]["resource_usage"].get(key)) is int
                    and last_by_command[command]["resource_usage"][key] >= 0
                    for key in (
                        "memory_current_bytes", "memory_peak_bytes",
                        "pids_current", "cpu_usage_usec",
                    )
                )
                for command in expected_commands
            )
            and isinstance(source_snapshot_sha256, str)
            and bool(re.fullmatch(r"[0-9a-f]{64}", source_snapshot_sha256))
            and authorization_sha256 == job.get("authorization_sha256")
            and attestation_valid
        )
        ready = (
            job.get("state") == "completed"
            and job.get("cleanup_state") == "clean"
            and actual_results
            and bool(artifacts)
            and isinstance(protected_test_sha256, str)
            and len(protected_test_sha256) == 64
            and resource_admission_valid
        )
        criteria = binding.get("acceptance_criteria", [])
        criterion_command_map = binding.get("criterion_command_map", {})
        outcomes_by_command = dict(zip(sorted(expected_commands), final_outcomes))
        criterion_results = []
        for criterion in criteria:
            criterion_commands = criterion_command_map.get(criterion, [])
            verified = bool(criterion_commands) and all(
                command in outcomes_by_command
                and outcomes_by_command[command].get("passed") is True
                and outcomes_by_command[command].get("tested_artifact_sha256") == artifact_digest
                for command in criterion_commands
            )
            criterion_results.append({
                "criterion": criterion,
                "verified": verified,
                "commands": criterion_commands,
                "reason": (
                    "trusted_test_outcome_matches_approved_snapshot"
                    if verified else "independent_criterion_mapping_or_pass_missing"
                ),
            })
        verified_criteria = [
            item["criterion"] for item in criterion_results if item["verified"]
        ]
        receipt = None
        if ready:
            receipt = TrustedEngineeringExecutionReceipt.issue(
                task_revision=binding["task_revision"],
                repository_id=job["repository_id"],
                base_commit=job["base_commit"],
                approved_plan_sha256=job["plan_sha256"],
                authorization_sha256=authorization_sha256,
                source_snapshot_sha256=source_snapshot_sha256,
                artifact_set_sha256=artifact_digest,
                protected_test_sha256=protected_test_sha256,
                resource_admission_sha256=resource_admission_sha256,
                command_identity_sha256=command_identity,
                test_results_sha256=results_digest,
                execution_attestation_sha256=execution_attestation_sha256,
                criterion_results=tuple(criterion_results),
                test_outcomes=final_outcomes,
            )
        trusted_project_evidence_recorded = False
        if receipt is not None and receipt.is_authentic() and verified_criteria:
            self.projects.record_trusted_execution_verification(
                TrustedExecutionVerifier.issue("m12c-restricted-docker-verifier"),
                principal_id,
                binding["project_id"],
                binding["task_key"],
                kind="m12c_isolated_python_tests",
                summary="Approved protected test command passed against the exact immutable implementation snapshot.",
                passed=True,
                task_revision=binding["task_revision"],
                acceptance_criteria=verified_criteria,
                commit_sha=job["base_commit"],
                artifact_sha256=artifact_digest,
                reference=f"engineering_job:{job_id}",
                workspace_id=workspace_id,
                execution_evidence={
                    "repository_id": job["repository_id"],
                    "base_commit": job["base_commit"],
                    "approved_plan_sha256": job["plan_sha256"],
                    "authorization_sha256": authorization_sha256,
                    "source_snapshot_sha256": source_snapshot_sha256,
                    "artifact_set_sha256": artifact_digest,
                    "protected_test_sha256": protected_test_sha256,
                    "resource_admission": resource_admission,
                    "command_identity_sha256": command_identity,
                    "test_results_sha256": results_digest,
                    "execution_attestation_sha256": execution_attestation_sha256,
                    "test_outcomes": list(final_outcomes),
                },
            )
            trusted_project_evidence_recorded = True
        packet = {
            "execution_evidence_complete": ready,
            "task_revision": binding.get("task_revision"),
            "repository_id": job["repository_id"],
            "base_commit": job["base_commit"],
            "approved_plan_sha256": job["plan_sha256"],
            "authorization_sha256": job["authorization_sha256"],
            "source_snapshot_sha256": source_snapshot_sha256,
            "command_identity_sha256": command_identity,
            "test_results_sha256": results_digest,
            "execution_attestation_sha256": execution_attestation_sha256,
            "artifact_set_sha256": artifact_digest,
            "protected_test_sha256": protected_test_sha256,
            "test_outcomes": list(final_outcomes),
            "resource_admission": job.get("progress", {}).get("resource_admission"),
            "resource_limits": job.get("limits"),
            "resource_usage": {
                "measured": bool(resource_samples),
                "samples": resource_samples,
                "peak_memory_bytes": resource_peak_memory,
                "peak_process_count": resource_peak_pids,
            },
            "acceptance_criteria": criterion_results,
            "provenance": (
                "trusted_restricted_execution_observation"
                if receipt is not None else "execution_record_pending_independent_verifier"
            ),
            "trusted_completion": False,
            "trusted_project_evidence_recorded": trusted_project_evidence_recorded,
            "trusted_execution_receipt": receipt.to_dict() if receipt else None,
        }
        if job.get("state") != "completed":
            raise EngineeringJobError("engineering_job_not_completed")
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                row = connection.execute(
                    "SELECT * FROM engineering_jobs WHERE id=? AND principal_id=? AND workspace_id=?",
                    (job_id, principal_id, workspace_id),
                ).fetchone()
                if row is None or row["state"] != "completed" or row["cleanup_state"] != "clean":
                    raise EngineeringJobError("engineering_job_not_verifiable")
                progress = json.loads(row["progress_json"] or "{}")
                progress["phase"] = "awaiting_independent_verification"
                progress["verification_packet"] = packet
                connection.execute(
                    "UPDATE engineering_jobs SET progress_json=?,updated_at=? WHERE id=? AND state='completed'",
                    (json.dumps(progress, sort_keys=True, separators=(",", ":")),
                     datetime.now(timezone.utc).isoformat(), job_id),
                )
                self.jobs._event(connection, row, "independent_verification_packet_created", {
                    "execution_evidence_complete": str(ready).lower(),
                    "test_results_sha256": results_digest,
                    "artifact_set_sha256": artifact_digest,
                })
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        return packet


__all__ = [
    "LOCAL_ENGINEERING_MODELS",
    "LocalEngineeringModelRouter",
    "LocalModelSelection",
    "ProjectTaskEngineeringCoordinator",
    "m12c_live_acceptance_scope",
]
