"""Local-first M12-C workflow composition over existing project and M09 services.

This module adds routing and project-task binding; it does not enable execution.
The M09 engineering job remains the durable execution record and safety gate.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from typing import Any

from .coding_agents import AgentTaskInput, IndexedSourceInput
from .engineering_jobs import EngineeringJobError, EngineeringJobService
from .intelligence_router import (
    CategoryBenchmarkEvidence,
    IntelligenceRouter,
    RoutingPreferences,
)
from .model_lifecycle import ResourceSnapshot
from .project_intelligence import ProjectIntelligenceService
from .python_engineering import (
    DEFAULT_ENGINEERING_MODEL,
    LocalPythonEngineeringAdapter,
)
from .storage import AccessDenied, Database


LOCAL_ENGINEERING_MODELS = frozenset({
    "qwen3.5-4b",
    "ternary-bonsai-2-9b-q2_0",
    "prism-ml/bonsai-27b",
})
_PROTECTED_PATH_PARTS = frozenset({
    ".github", "eval", "tests", "test", "verification", "verifications",
})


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
        any(part in {"test", "tests"} for part in parts)
        or (name.startswith("test_") and name.endswith(".py"))
        or name.endswith("_test.py")
        or name in {"conftest.py", "pytest.ini", "tox.ini"}
    )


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
    ) -> None:
        self.db = database
        self.projects = projects
        self.jobs = jobs
        self.model_router = model_router or LocalEngineeringModelRouter()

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
        if task.coding_task_id is not None:
            raise EngineeringJobError("project_task_already_has_coding_task")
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
        job = self.jobs.create(
            principal_id, workspace_id, repository.id, repository.head_commit,
            f"{task.title}\n\n{task.description}\n\nAcceptance criteria:\n"
            + "\n".join(f"- {criterion}" for criterion in task.acceptance_criteria),
        )
        try:
            self.projects.link_coding_task(
                principal_id, project_id, task_key, str(job["coding_task_id"]),
                workspace_id=workspace_id,
            )
            coding_task = self.jobs.tasks.get_task(principal_id, job["coding_task_id"])
            indexed_paths = set(paths)
            with self.db._connection() as connection:
                rows = connection.execute(
                    "SELECT relative_path FROM developer_files WHERE workspace_id=? "
                    "AND repository_id=? AND commit_sha=? ORDER BY relative_path LIMIT 100",
                    (workspace_id, repository.id, repository.head_commit),
                ).fetchall()
            indexed_paths.update(
                row["relative_path"] for row in rows
                if _test_path(row["relative_path"])
            )
            sources = tuple(
                self.jobs.tasks._indexed_source(principal_id, coding_task, path)
                for path in sorted(indexed_paths)
            )
            if not set(paths) <= {source.relative_path for source in sources}:
                raise EngineeringJobError("engineering_scope_snapshot_mismatch")
            budget = coding_task.manifest["budgets"]
            envelope = AgentTaskInput(
                coding_task.id, workspace_id, repository.id, repository.head_commit,
                job["objective"], coding_task.manifest, sources,
                int(budget["wall_time_seconds"]), min(int(budget["max_files"]), len(paths)),
                int(budget["max_file_bytes"]), int(budget["max_diff_bytes"]),
                tuple(paths),
            )
            plan = planner.plan(envelope)
            binding = {
                "project_id": project.id,
                "task_key": task.task_key,
                "task_revision": task.current_task_revision(),
                "acceptance_criteria": list(task.acceptance_criteria),
                "allowed_paths": paths,
                "repository_id": repository.id,
                "base_commit": repository.head_commit,
            }
            saved = self.jobs.save_plan(principal_id, job["id"], {
                "summary": plan.summary,
                "steps": list(plan.steps),
                "risks": list(plan.risks),
                "test_targets": list(plan.test_targets),
                "model_selection": selection.to_dict(),
                "project_binding": binding,
            })
            return saved
        except Exception:
            try:
                self.jobs.fail_planning(principal_id, job["id"], "engineering_plan_failed")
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
        actual_results = bool(results) and all(
            item.get("simulated") is False and item.get("exit_code") == 0
            for item in results
        )
        commands = job.get("commands") or []
        ready = (
            job.get("state") == "completed"
            and job.get("cleanup_state") == "clean"
            and actual_results
            and bool(artifacts)
            and len(results) >= len(commands) > 0
        )
        binding = (job.get("plan") or {}).get("project_binding", {})
        criteria = binding.get("acceptance_criteria", [])
        packet = {
            "execution_evidence_complete": ready,
            "task_revision": binding.get("task_revision"),
            "repository_id": job["repository_id"],
            "base_commit": job["base_commit"],
            "command_identity_sha256": command_identity,
            "test_results_sha256": results_digest,
            "artifact_set_sha256": artifact_digest,
            "test_results": [
                {"exit_code": item.get("exit_code"), "simulated": item.get("simulated")}
                for item in results
            ],
            "resource_limits": job.get("limits"),
            "resource_usage": {
                "measured": False,
                "reason": "execution_backend_does_not_report_per_job_usage",
            },
            "acceptance_criteria": [
                {"criterion": item, "verified": False, "reason": "independent_criterion_mapping_required"}
                for item in criteria
            ],
            "provenance": "execution_record_pending_independent_verifier",
            "trusted_completion": False,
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
]
