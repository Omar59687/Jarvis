"""Operational StepExecutor adapters reusing existing Jarvis services (M13-B).

Every executor wraps an existing trusted domain service—zero mocked executors in
production wiring, zero duplicate mission/task/job state machines, and fail-closed
HTTP 423 stubs for gated capabilities deferred to later M13 packages.
"""
from __future__ import annotations

import json
import secrets
from typing import Any, Mapping

from .intent_routing import (
    IntentCatalog,
    IntentKind,
    IntentProposal,
    IntentRoutingError,
    MAX_INTENT_GOAL_CHARS,
    MAX_INTENT_PATH_CHARS,
    ToolName,
)
from .intent_tool_dispatcher import IntentToolDispatcher
from .mission_planning import MissionPlanningConfig, MissionPlanningService
from .model_lifecycle import ModelLifecycleCoordinator
from .orchestration import TaskPlanningRequest
from .personal_assistant import PersonalAssistantService
from .personal_files import ApprovedFolderMutationAdapter
from .storage import Database, Permission
from .windows_automation import PersonalActionDispatcher
from .workflow_supervisor import (
    ExecutorRegistry,
    StepExecutionContext,
    StepOutcome,
)


class ReadOnlyToolStepExecutor:
    """Reuses M13-A IntentToolDispatcher for read-only workspace/project/repo steps."""

    idempotent = True
    requires_approval = False
    required_permission = Permission.READ

    def __init__(self, tool: ToolName, dispatcher: IntentToolDispatcher):
        self.tool = tool
        self.step_kind = tool.value
        self._dispatcher = dispatcher

    def validate_arguments(self, arguments: Mapping[str, Any], catalog: IntentCatalog) -> dict[str, str]:
        if self.tool in {ToolName.WORKSPACE_CURRENT, ToolName.PROJECT_LIST}:
            if arguments:
                raise IntentRoutingError("arguments_invalid")
            return {}
        if self.tool is ToolName.PROJECT_GET:
            if set(arguments) != {"project_id"}:
                raise IntentRoutingError("arguments_invalid")
            pid = arguments["project_id"]
            if not isinstance(pid, str) or pid not in catalog.projects:
                raise IntentRoutingError("resource_not_authorized")
            if pid in catalog.ambiguous_projects:
                raise IntentRoutingError("resource_ambiguous")
            return {"project_id": pid}
        if self.tool is ToolName.REPOSITORY_ANALYZE:
            if set(arguments) != {"repository_id"}:
                raise IntentRoutingError("arguments_invalid")
            rid = arguments["repository_id"]
            if not isinstance(rid, str) or rid not in catalog.repositories:
                raise IntentRoutingError("resource_not_authorized")
            if rid in catalog.ambiguous_repositories:
                raise IntentRoutingError("resource_ambiguous")
            return {"repository_id": rid}
        raise IntentRoutingError("tool_invalid")

    def execute(self, context: StepExecutionContext) -> StepOutcome:
        catalog = self._dispatcher.catalog(context.actor_id, context.workspace_id)
        proposal = IntentProposal(IntentKind.INFORMATION_RETRIEVAL, self.tool, dict(context.arguments))
        dispatched = self._dispatcher.dispatch(
            proposal,
            actor_id=context.actor_id,
            workspace_id=context.workspace_id,
            message=context.step_key,
            catalog=catalog,
        )
        tool_result = dispatched.payload.get("tool_result")
        result_dict: dict[str, object] = (
            dict(tool_result) if isinstance(tool_result, Mapping) else {"reply": dispatched.reply}
        )
        result_dict.setdefault("summary", dispatched.reply)
        linked = (
            context.arguments.get("project_id")
            or context.arguments.get("repository_id")
            or context.workspace_id
        )
        return StepOutcome(status="succeeded", result=result_dict, linked_entity_id=linked)

    def apply_approval(self, context: StepExecutionContext, *, action_id: str, sha256: str) -> StepOutcome:
        raise NotImplementedError("read-only step does not accept approval")


class DevelopmentPlanStepExecutor:
    """Stateless development planning reusing MissionPlanningService.

    Never creates or mutates an independent `missions` row or mission lifecycle.
    """

    step_kind = "development.plan"
    idempotent = True
    requires_approval = False
    required_permission = Permission.READ

    def __init__(
        self,
        mission_planner: MissionPlanningService | None,
        *,
        model_lifecycle: ModelLifecycleCoordinator | None = None,
    ):
        self._planner = mission_planner
        self._model_lifecycle = model_lifecycle

    def _effective_planner(self) -> MissionPlanningService:
        assert self._planner is not None
        if self._model_lifecycle is None:
            return self._planner
        live_ctx = self._model_lifecycle.active_context_length(self._planner.model)
        if live_ctx is None:
            return self._planner
        bounded_ctx = max(2_048, min(32_768, int(live_ctx)))
        base = self._planner.config
        reserved = max(128, min(base.reserved_output_tokens, bounded_ctx // 4))
        max_out = max(128, min(base.max_output_tokens, reserved))
        if (bounded_ctx == base.context_window_tokens
                and reserved == base.reserved_output_tokens
                and max_out == base.max_output_tokens):
            return self._planner
        return MissionPlanningService(
            provider=self._planner.provider,
            model=self._planner.model,
            repositories=self._planner.repositories,
            config=MissionPlanningConfig(
                context_window_tokens=bounded_ctx,
                reserved_output_tokens=reserved,
                max_output_tokens=max_out,
                planning_timeout_seconds=base.planning_timeout_seconds,
                max_attempts=base.max_attempts,
                max_context_files=base.max_context_files,
                max_context_chars=base.max_context_chars,
            ),
        )

    def validate_arguments(self, arguments: Mapping[str, Any], catalog: IntentCatalog) -> dict[str, str]:
        if set(arguments) != {"goal"}:
            raise IntentRoutingError("arguments_invalid")
        goal = arguments["goal"]
        if not isinstance(goal, str) or not goal.strip() or len(goal) > MAX_INTENT_GOAL_CHARS or "\x00" in goal:
            raise IntentRoutingError("arguments_invalid")
        return {"goal": goal.strip()}

    @staticmethod
    def _extract_prior_evidence(
        prior_results: Mapping[str, dict[str, object]],
    ) -> tuple[str | None, str | None, list[str]]:
        repo_id: str | None = None
        repo_commit: str | None = None
        notes: list[str] = []
        for prior_key, prior_data in sorted(prior_results.items()):
            if not isinstance(prior_data, Mapping):
                continue
            project = prior_data.get("project")
            if isinstance(project, Mapping):
                parts = [f"Project {project.get('name', '')}"]
                desc = project.get("description")
                if isinstance(desc, str) and desc.strip():
                    parts.append(desc.strip()[:200])
                goals = project.get("goals")
                if isinstance(goals, list) and goals:
                    parts.append("goals=" + ", ".join(str(g)[:80] for g in goals[:5]))
                tasks = prior_data.get("tasks")
                if isinstance(tasks, list) and tasks:
                    task_items = [
                        f"{t.get('task_key', '')}:{t.get('title', '')}({t.get('status', '')})"
                        for t in tasks[:8] if isinstance(t, Mapping)
                    ]
                    if task_items:
                        parts.append("tasks=[" + "; ".join(task_items) + "]")
                notes.append(f"{prior_key}: " + " | ".join(parts))
                continue
            if prior_data.get("tool") == ToolName.REPOSITORY_ANALYZE.value:
                cand_rid = prior_data.get("repository_id")
                cand_sha = prior_data.get("commit_sha")
                if repo_id is None and isinstance(cand_rid, str) and isinstance(cand_sha, str) and cand_sha:
                    repo_id, repo_commit = cand_rid, cand_sha
                arch = prior_data.get("architecture")
                arch_desc = ""
                if isinstance(arch, Mapping):
                    langs = arch.get("languages")
                    lang_str = f", langs={langs}" if langs else ""
                    arch_desc = f"files={arch.get('file_count', 0)}{lang_str}"
                deps = prior_data.get("dependencies")
                dep_str = f", deps={deps[:8]}" if isinstance(deps, list) and deps else ""
                notes.append(
                    f"{prior_key}: Repo {prior_data.get('repository_name', '')}@{str(cand_sha or '')[:12]} "
                    f"({arch_desc}{dep_str})"
                )
                continue
            summary = prior_data.get("summary")
            if isinstance(summary, str) and summary.strip():
                notes.append(f"{prior_key}: {summary.strip()[:250]}")
        return repo_id, repo_commit, notes

    def execute(self, context: StepExecutionContext) -> StepOutcome:
        if self._planner is None:
            return StepOutcome(status="failed", error_code="planner_unavailable")
        goal = context.arguments["goal"]
        repo_id, repo_commit, context_notes = self._extract_prior_evidence(context.prior_results)
        use_repo = self._planner.repositories is not None and repo_id is not None and repo_commit is not None
        grounded_goal = goal if not context_notes else f"{goal}\nAuthorized evidence: {'; '.join(context_notes[:4])}"
        request = TaskPlanningRequest(
            task_id=secrets.token_hex(16),
            workspace_id=context.workspace_id,
            repository_id=repo_id if use_repo else None,
            repository_commit=repo_commit if use_repo else None,
            goal=grounded_goal[:2500],
            requested_capabilities=(),
            currently_granted_capabilities=(),
        )
        plan = self._effective_planner().plan(context.actor_id, request)
        if plan.planner != "local_model":
            return StepOutcome(
                status="failed",
                error_code=plan.fallback_reason or "development_planner_fallback",
                result={
                    "goal": goal,
                    "provenance": plan.provenance(),
                    "approved": False,
                    "executed": False,
                    "mission_created": False,
                },
                inference_calls_used=plan.attempts,
            )
        steps = [
            {
                "id": step.id,
                "title": step.title,
                "goal": step.goal,
                "acceptance_condition": step.acceptance_condition,
                "dependencies": list(step.dependencies),
            }
            for step in plan.proposal.subtasks
        ]
        return StepOutcome(
            status="succeeded",
            result={
                "goal": goal,
                "step_count": len(steps),
                "steps": steps,
                "summary": f"Prepared a {len(steps)}-step development plan via {plan.model_id or 'local_model'}.",
                "provenance": plan.provenance(),
                "approved": False,
                "executed": False,
                "mission_created": False,
            },
            inference_calls_used=plan.attempts,
        )

    def apply_approval(self, context: StepExecutionContext, *, action_id: str, sha256: str) -> StepOutcome:
        raise NotImplementedError("planning step does not accept approval")


class ConsequentialFolderStepExecutor:
    """Approval-gated approved-root folder creation reusing PersonalAssistantService."""

    step_kind = "folder.create"
    idempotent = False
    requires_approval = True
    required_permission = Permission.WRITE

    def __init__(
        self,
        *,
        assistant: PersonalAssistantService | None,
        folder_adapter: ApprovedFolderMutationAdapter | None,
        action_dispatcher: PersonalActionDispatcher | None,
    ):
        self._assistant = assistant
        self._folder_adapter = folder_adapter
        self._action_dispatcher = action_dispatcher

    def validate_arguments(self, arguments: Mapping[str, Any], catalog: IntentCatalog) -> dict[str, str]:
        if set(arguments) != {"root_id", "relative_path"}:
            raise IntentRoutingError("arguments_invalid")
        root_id, rel = arguments["root_id"], arguments["relative_path"]
        if not isinstance(root_id, str) or root_id not in catalog.folder_roots:
            raise IntentRoutingError("resource_not_authorized")
        if root_id in catalog.ambiguous_folder_roots:
            raise IntentRoutingError("resource_ambiguous")
        if not isinstance(rel, str) or not rel.strip() or len(rel) > MAX_INTENT_PATH_CHARS or "\x00" in rel:
            raise IntentRoutingError("arguments_invalid")
        return {"root_id": root_id, "relative_path": rel.strip()}

    def execute(self, context: StepExecutionContext) -> StepOutcome:
        if self._assistant is None or self._folder_adapter is None:
            return StepOutcome(status="failed", error_code="folder_service_unavailable")
        file_request, file_preview = self._folder_adapter.prepare(
            context.actor_id,
            context.workspace_id,
            {
                "root_id": context.arguments["root_id"],
                "relative_path": context.arguments["relative_path"],
                "operation": "mkdir",
            },
        )
        preview = self._assistant.preview_action(
            context.actor_id,
            context.workspace_id,
            "file",
            file_request,
        )
        return StepOutcome(
            status="awaiting_approval",
            personal_action_id=preview["id"],
            approval_sha256=preview["sha256"],
            result={
                "preview": preview,
                "file_preview": file_preview,
                "summary": f"Awaiting authenticated approval to create folder '{context.arguments['relative_path']}'.",
            },
        )

    def apply_approval(self, context: StepExecutionContext, *, action_id: str, sha256: str) -> StepOutcome:
        if self._assistant is None or (self._action_dispatcher is None and self._folder_adapter is None):
            return StepOutcome(status="failed", error_code="folder_service_unavailable")
        self._assistant.approve_action(context.actor_id, context.workspace_id, action_id, sha256)

        def _apply_cb(kind: str, request: dict[str, object]) -> dict[str, object]:
            if self._action_dispatcher is not None:
                return self._action_dispatcher.dispatch(
                    kind, request, approval_verified=True,
                    actor_id=context.actor_id, workspace_id=context.workspace_id,
                )
            assert self._folder_adapter is not None
            return self._folder_adapter.apply(
                context.actor_id, context.workspace_id, request, approval_verified=True,
            )

        applied = self._assistant.apply_action(
            context.actor_id,
            context.workspace_id,
            action_id,
            sha256,
            _apply_cb,
        )
        return StepOutcome(
            status="succeeded",
            linked_entity_id=action_id,
            result={
                "applied": applied,
                "relative_path": context.arguments["relative_path"],
                "summary": f"Created folder '{context.arguments['relative_path']}' after authenticated approval.",
            },
        )


class GatedCapabilityExecutor:
    """Fail-closed stub preserving M09/M12-B/GitHub write gates until later M13 packages."""

    idempotent = False
    requires_approval = True
    required_permission = Permission.WRITE

    def __init__(self, step_kind: str, *, gate_code: str):
        self.step_kind = step_kind
        self._gate_code = gate_code

    def validate_arguments(self, arguments: Mapping[str, Any], catalog: IntentCatalog) -> dict[str, str]:
        if set(arguments) != {"goal"} or not isinstance(arguments.get("goal"), str) or not arguments["goal"].strip():
            raise IntentRoutingError("arguments_invalid")
        return {"goal": arguments["goal"].strip()[:MAX_INTENT_GOAL_CHARS]}

    def execute(self, context: StepExecutionContext) -> StepOutcome:
        return StepOutcome(status="blocked_gated", error_code=self._gate_code)

    def apply_approval(self, context: StepExecutionContext, *, action_id: str, sha256: str) -> StepOutcome:
        return StepOutcome(status="blocked_gated", error_code=self._gate_code)


def build_default_workflow_registry(
    *,
    database: Database,
    intent_dispatcher: IntentToolDispatcher,
    mission_planner: MissionPlanningService | None,
    assistant: PersonalAssistantService | None,
    folder_adapter: ApprovedFolderMutationAdapter | None,
    action_dispatcher: PersonalActionDispatcher | None,
    model_lifecycle: ModelLifecycleCoordinator | None = None,
) -> ExecutorRegistry:
    del database
    return ExecutorRegistry((
        ReadOnlyToolStepExecutor(ToolName.WORKSPACE_CURRENT, intent_dispatcher),
        ReadOnlyToolStepExecutor(ToolName.PROJECT_LIST, intent_dispatcher),
        ReadOnlyToolStepExecutor(ToolName.PROJECT_GET, intent_dispatcher),
        ReadOnlyToolStepExecutor(ToolName.REPOSITORY_ANALYZE, intent_dispatcher),
        DevelopmentPlanStepExecutor(mission_planner, model_lifecycle=model_lifecycle),
        ConsequentialFolderStepExecutor(
            assistant=assistant,
            folder_adapter=folder_adapter,
            action_dispatcher=action_dispatcher,
        ),
        GatedCapabilityExecutor("local_engineering", gate_code="production_execution_disabled"),
        GatedCapabilityExecutor("external_delegation", gate_code="external_delegation_disabled"),
        GatedCapabilityExecutor("github_delivery", gate_code="github_write_disabled"),
    ))


__all__ = [
    "ConsequentialFolderStepExecutor",
    "DevelopmentPlanStepExecutor",
    "GatedCapabilityExecutor",
    "ReadOnlyToolStepExecutor",
    "build_default_workflow_registry",
]
