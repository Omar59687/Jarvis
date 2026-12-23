"""Approval-gated WorkflowSupervisor executor for GitHub PR delivery (M13-G).

Fail-closed by default: when ``write_policy`` is absent or
``write_policy.write_enabled`` is ``False``, execution returns
``status="blocked_gated"`` with ``error_code="github_write_disabled"``.

When enabled, ``execute()`` prepares a validated ``GitHubDeliveryPlan`` and
pauses in ``awaiting_approval`` bound to ``plan.digest()``.
``apply_approval()`` verifies exact digest equality, live ``Permission.WRITE``,
records a durable one-use receipt, and delegates to
``GitHubRestDeliveryAdapter.deliver(...)`` with ``merged=False`` and
``deployed=False``.
"""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import hmac
import json
import re
import secrets
from typing import Any

from .github_delivery import GitHubDeliveryError, GitHubDeliveryPlan
from .github_delivery_rest import (
    DeliveryFileChange,
    DurableDeliveryReceiptStore,
    GitHubRestDeliveryAdapter,
    GitHubWritePolicy,
    _REPO_FULL_NAME_RE,
)
from .intent_routing import IntentCatalog, IntentRoutingError, MAX_INTENT_GOAL_CHARS
from .storage import AccessDenied, Database, Permission
from .workflow_supervisor import StepExecutionContext, StepOutcome


_ALLOWED_ARG_KEYS = frozenset({
    "goal",
    "repository_id",
    "branch",
    "base_commit",
    "base_branch",
    "artifact_sha256",
    "commit_message",
    "pull_request_title",
    "pull_request_body",
})
_HEX40_64_RE = re.compile(r"[0-9a-f]{40,64}\Z")
_HEX64_RE = re.compile(r"[0-9a-f]{64}\Z")
_ARG_MAX_LEN: dict[str, int] = {
    "goal": MAX_INTENT_GOAL_CHARS,
    "repository_id": 200,
    "branch": 100,
    "base_commit": 64,
    "base_branch": 255,
    "artifact_sha256": 64,
    "commit_message": 200,
    "pull_request_title": 200,
    "pull_request_body": 10_000,
}


def compute_delivery_approval_sha256(
    plan: GitHubDeliveryPlan,
    *,
    base_branch: str = "main",
    draft: bool = True,
    files: tuple[DeliveryFileChange, ...] = (),
) -> str:
    """Compute a deterministic digest binding approval to plan, base_branch, draft, and files."""
    file_entries = [
        {
            "path": change.path,
            "operation": change.operation,
            "sha256": (
                change.sha256
                or hashlib.sha256(change.content.encode("utf-8")).hexdigest()
            ),
        }
        for change in files
    ]
    payload = {
        "plan_digest": plan.digest(),
        "base_branch": base_branch,
        "draft": bool(draft),
        "files": file_entries,
    }
    canonical = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class GitHubDeliveryStepExecutor:
    """Approval-gated ``github_delivery`` workflow step executor."""

    step_kind = "github_delivery"
    idempotent = False
    requires_approval = True
    required_permission = Permission.WRITE

    def __init__(
        self,
        *,
        database: Database,
        write_policy: GitHubWritePolicy | None = None,
        delivery_adapter: GitHubRestDeliveryAdapter | None = None,
        receipt_store: DurableDeliveryReceiptStore | None = None,
    ) -> None:
        self._database = database
        self._write_policy = write_policy
        self._adapter = delivery_adapter
        self._receipt_store = receipt_store

    def _is_write_enabled(self) -> bool:
        return self._write_policy is not None and self._write_policy.write_enabled is True

    def validate_arguments(
        self, arguments: Mapping[str, Any], catalog: IntentCatalog
    ) -> dict[str, str]:
        if not isinstance(arguments, Mapping) or not set(arguments) <= _ALLOWED_ARG_KEYS:
            raise IntentRoutingError("arguments_invalid")
        goal = arguments.get("goal")
        if (
            not isinstance(goal, str)
            or not goal.strip()
            or len(goal) > MAX_INTENT_GOAL_CHARS
            or "\x00" in goal
        ):
            raise IntentRoutingError("arguments_invalid")
        cleaned: dict[str, str] = {"goal": goal.strip()}
        for key in _ALLOWED_ARG_KEYS - {"goal"}:
            if key not in arguments:
                continue
            value = arguments[key]
            if (
                not isinstance(value, str)
                or "\x00" in value
                or len(value) > _ARG_MAX_LEN[key]
            ):
                raise IntentRoutingError("arguments_invalid")
            stripped = value.strip() if key != "pull_request_body" else value
            if key != "pull_request_body" and not stripped:
                raise IntentRoutingError("arguments_invalid")
            cleaned[key] = stripped
        return cleaned

    @staticmethod
    def _extract_prior_delivery_inputs(
        prior_results: Mapping[str, dict[str, object]],
    ) -> tuple[dict[str, str], tuple[DeliveryFileChange, ...]]:
        extracted: dict[str, str] = {}
        files: list[DeliveryFileChange] = []

        for prior_data in reversed(list(prior_results.values())):
            if not isinstance(prior_data, Mapping):
                continue

            if "artifact_sha256" not in extracted:
                for key in ("artifact_set_sha256", "artifact_sha256"):
                    cand = prior_data.get(key)
                    if isinstance(cand, str) and _HEX64_RE.fullmatch(cand):
                        extracted["artifact_sha256"] = cand
                        break

            binding = prior_data.get("binding")
            if isinstance(binding, Mapping):
                if "base_commit" not in extracted:
                    cand_commit = binding.get("commit_sha")
                    if isinstance(cand_commit, str) and _HEX40_64_RE.fullmatch(cand_commit):
                        extracted["base_commit"] = cand_commit
                if "repository_id" not in extracted:
                    cand_repo = binding.get("repository_id")
                    if isinstance(cand_repo, str) and _REPO_FULL_NAME_RE.fullmatch(cand_repo):
                        extracted["repository_id"] = cand_repo

            if "repository_id" not in extracted:
                for key in ("github_repository", "full_name", "repository_id"):
                    cand_repo = prior_data.get(key)
                    if isinstance(cand_repo, str) and _REPO_FULL_NAME_RE.fullmatch(cand_repo):
                        extracted["repository_id"] = cand_repo
                        break

            if "base_commit" not in extracted:
                for key in ("base_commit", "commit_sha"):
                    cand_commit = prior_data.get(key)
                    if isinstance(cand_commit, str) and _HEX40_64_RE.fullmatch(cand_commit):
                        extracted["base_commit"] = cand_commit
                        break

            if "branch" not in extracted:
                cand_branch = prior_data.get("branch")
                if isinstance(cand_branch, str) and cand_branch.strip():
                    extracted["branch"] = cand_branch.strip()

            if not files:
                raw_files = prior_data.get("files") or prior_data.get("artifacts")
                if isinstance(raw_files, list):
                    for item in raw_files:
                        if not isinstance(item, Mapping):
                            continue
                        path = item.get("path")
                        content = item.get("content")
                        if not isinstance(path, str) or not isinstance(content, str):
                            continue
                        op = item.get("operation", "modify")
                        sha = item.get("sha256", "")
                        files.append(
                            DeliveryFileChange(
                                path=path,
                                content=content,
                                operation=str(op),
                                sha256=str(sha) if isinstance(sha, str) else "",
                            )
                        )

        return extracted, tuple(files)

    def _build_and_validate_plan(
        self, context: StepExecutionContext
    ) -> tuple[GitHubDeliveryPlan, tuple[DeliveryFileChange, ...], str]:
        assert self._write_policy is not None
        prior, files = self._extract_prior_delivery_inputs(context.prior_results)
        args = context.arguments
        goal = args["goal"]

        repository_id = args.get("repository_id") or prior.get("repository_id", "")
        base_commit = args.get("base_commit") or prior.get("base_commit", "")
        artifact_sha256 = args.get("artifact_sha256") or prior.get("artifact_sha256", "")
        default_branch = f"feature/jarvis-{re.sub(r'[^A-Za-z0-9._-]', '-', context.step_id)[:24]}"
        branch = args.get("branch") or prior.get("branch") or default_branch
        base_branch = args.get("base_branch") or "main"
        commit_message = (args.get("commit_message") or goal)[:200].strip()
        pr_title = (args.get("pull_request_title") or goal)[:200].strip()
        pr_body = args.get("pull_request_body")
        if pr_body is None:
            pr_body = (
                f"Automated draft pull request for goal:\n{goal}\n\n"
                f"Artifact SHA-256: {artifact_sha256}"
            )[:10_000]

        plan = GitHubDeliveryPlan(
            repository_id=repository_id,
            base_commit=base_commit,
            branch=branch,
            artifact_sha256=artifact_sha256,
            commit_message=commit_message,
            pull_request_title=pr_title,
            pull_request_body=pr_body,
        )
        self._write_policy.validate_plan(plan)
        for change in files:
            change.validate()
        return plan, files, base_branch

    def execute(self, context: StepExecutionContext) -> StepOutcome:
        if not self._is_write_enabled():
            return StepOutcome(status="blocked_gated", error_code="github_write_disabled")
        try:
            self._database.require_access(
                context.actor_id, context.workspace_id, Permission.WRITE
            )
        except AccessDenied:
            return StepOutcome(status="failed", error_code="permission_revoked")
        try:
            plan, files, base_branch = self._build_and_validate_plan(context)
        except GitHubDeliveryError as exc:
            return StepOutcome(status="failed", error_code=str(exc))

        plan_digest = plan.digest()
        approval_sha = compute_delivery_approval_sha256(
            plan, base_branch=base_branch, draft=True, files=files
        )
        action_id = f"ghdel_{secrets.token_hex(12)}"
        return StepOutcome(
            status="awaiting_approval",
            personal_action_id=action_id,
            linked_entity_id=plan.repository_id,
            approval_sha256=approval_sha,
            result={
                "summary": (
                    f"Awaiting authenticated approval to open draft PR on "
                    f"{plan.repository_id} branch '{plan.branch}'."
                ),
                "plan": {
                    "repository_id": plan.repository_id,
                    "base_commit": plan.base_commit,
                    "branch": plan.branch,
                    "artifact_sha256": plan.artifact_sha256,
                    "commit_message": plan.commit_message,
                    "pull_request_title": plan.pull_request_title,
                    "pull_request_body": plan.pull_request_body,
                },
                "plan_digest": plan_digest,
                "approval_sha256": approval_sha,
                "file_count": len(files),
                "base_branch": base_branch,
                "draft": True,
                "merged": False,
                "deployed": False,
            },
        )

    def apply_approval(
        self, context: StepExecutionContext, *, action_id: str, sha256: str
    ) -> StepOutcome:
        if not self._is_write_enabled():
            return StepOutcome(status="blocked_gated", error_code="github_write_disabled")
        if self._adapter is None:
            return StepOutcome(
                status="failed", error_code="github_delivery_adapter_unavailable"
            )
        effective_store = self._receipt_store or self._adapter.receipt_store
        if effective_store is None:
            return StepOutcome(status="failed", error_code="receipt_store_required")

        try:
            self._database.require_access(
                context.actor_id, context.workspace_id, Permission.WRITE
            )
        except AccessDenied:
            return StepOutcome(status="failed", error_code="permission_revoked")

        try:
            plan, files, base_branch = self._build_and_validate_plan(context)
        except GitHubDeliveryError as exc:
            return StepOutcome(status="failed", error_code=str(exc))

        plan_digest = plan.digest()
        approval_sha = compute_delivery_approval_sha256(
            plan, base_branch=base_branch, draft=True, files=files
        )
        if not isinstance(sha256, str) or not hmac.compare_digest(sha256, approval_sha):
            return StepOutcome(status="failed", error_code="approval_digest_mismatch")
        if not isinstance(action_id, str) or not action_id.strip():
            return StepOutcome(status="failed", error_code="delivery_receipt_invalid")

        # Consume receipt here only if the adapter does not share this exact store;
        # when shared, adapter.deliver() performs the single atomic consume.
        executor_consumed = False
        if (
            self._receipt_store is not None
            and self._receipt_store is not self._adapter.receipt_store
        ):
            if not self._receipt_store.consume(
                context.workspace_id,
                context.actor_id,
                plan_digest,
                action_id,
                repository_id=plan.repository_id,
                branch=plan.branch,
            ):
                return StepOutcome(
                    status="failed", error_code="delivery_authorization_replayed"
                )
            executor_consumed = True

        try:
            delivery_result = self._adapter.deliver(
                plan,
                workspace_id=context.workspace_id,
                principal_id=context.actor_id,
                auth_id=action_id,
                files=files,
                base_branch=base_branch,
                draft=True,
            )
        except GitHubDeliveryError as exc:
            error_code = str(exc)
            if executor_consumed and self._receipt_store is not None:
                self._receipt_store.record_result(
                    context.workspace_id,
                    context.actor_id,
                    plan_digest,
                    action_id,
                    status="failed",
                    result={
                        "error_code": error_code[:120],
                        "merged": False,
                        "deployed": False,
                    },
                )
            return StepOutcome(status="failed", error_code=error_code)

        if (
            delivery_result.get("merged") is not False
            or delivery_result.get("deployed") is not False
        ):
            return StepOutcome(
                status="failed", error_code="github_merge_or_deploy_disabled"
            )

        safe_result: dict[str, object] = {
            "summary": (
                f"Opened draft PR #{delivery_result.get('pr_number')} on "
                f"{plan.repository_id} ({plan.branch})."
            ),
            **delivery_result,
            "merged": False,
            "deployed": False,
        }
        if executor_consumed and self._receipt_store is not None:
            self._receipt_store.record_result(
                context.workspace_id,
                context.actor_id,
                plan_digest,
                action_id,
                status="succeeded",
                result=safe_result,
            )
        return StepOutcome(
            status="succeeded",
            linked_entity_id=str(delivery_result.get("pr_url") or action_id),
            result=safe_result,
        )


__all__ = ["GitHubDeliveryStepExecutor", "compute_delivery_approval_sha256"]
