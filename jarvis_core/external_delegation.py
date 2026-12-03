"""Durable external-agent delegation, authorization, artifact validation, and recovery.

Integrates M12-A project intelligence with live external-agent adapters (T3 Code)
while preserving Jarvis's security boundaries:
- Live external delegation is opt-in and disabled by default.
- Live mutating execution remains disabled unless independently verified OS
  isolation is explicitly enabled.
- External-agent reports always enter as untrusted `agent_report` evidence and
  never mark project tasks complete.
- Canonical repositories are never mutated by external agents.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
from pathlib import Path, PurePosixPath
import secrets
import sqlite3
from typing import Any, Sequence
from uuid import uuid4

from .coding_agents import CodingAuthorizationDenied, CodingCapability
from .developer import (
    DeveloperRepositoryService,
    RepositoryError,
    _contains_secret_material,
    _path_has_link_component,
    _repo_head,
    _safe_relative,
)
from .external_agents import (
    ExternalAgentBudget,
    ExternalAgentProviderKind,
    ExternalAgentSessionState,
    ExternalAgentTaskContract,
)
from .project_intelligence import (
    ProjectConflictError,
    ProjectIntelligenceError,
    ProjectIntelligenceService,
)
from .storage import AccessDenied, Database, Permission, _nonempty, _now
from .t3_code_adapter import (
    CancellationState,
    ExternalAdapterError,
    ExternalProviderRegistry,
    ProviderAvailabilityStatus,
    T3CodeCliAdapter,
)

ACTIVE_SESSION_STATES = frozenset({"submitting", "running", "waiting_for_provider", "cancelling"})
TERMINAL_SESSION_STATES = frozenset({"cancelled", "failed", "timed_out", "interrupted", "quarantined", "awaiting_verification"})
MAX_ARTIFACT_COUNT = 25
MAX_ARTIFACT_BYTES = 256 * 1024
MAX_TOTAL_ARTIFACT_BYTES = 1024 * 1024
DEFAULT_AUTH_TTL_SECONDS = 900
MAX_AUTH_TTL_SECONDS = 3600
_FORBIDDEN_DISCLOSURE_PREFIXES = ("eval/holdouts/", ".git/", ".env")
_RECONCILIATION_SECRET = secrets.token_bytes(32)
_ALLOWED_RECONCILIATION_SOURCES = frozenset({
    "docker_inspect_and_provider_confirmed",
    "provider_workflow_show_cancelled",
    "session_ttl_and_container_verified",
})


@dataclass(frozen=True)
class TrustedReconciliationReceipt:
    """Process-local signed receipt recording applicable observed termination evidence.

    Cannot be forged from HTTP JSON or external-agent payloads.
    """

    session_id: str
    external_session_id: str | None
    local_execution_kind: str
    local_container_terminated: bool | None
    container_cleanup_verified: bool | None
    remote_execution_stopped: bool
    evidence_source: str
    observed_at: str
    _signature: str

    @classmethod
    def issue(
        cls,
        *,
        session_id: str,
        external_session_id: str | None,
        local_execution_kind: str,
        local_container_terminated: bool | None,
        container_cleanup_verified: bool | None,
        remote_execution_stopped: bool,
        evidence_source: str,
    ) -> "TrustedReconciliationReceipt":
        if evidence_source not in _ALLOWED_RECONCILIATION_SOURCES:
            raise ValueError(f"unsupported reconciliation evidence_source: {evidence_source!r}")
        if local_execution_kind not in {"container", "provider_managed"}:
            raise ValueError("unsupported local_execution_kind")
        if local_execution_kind == "container":
            if local_container_terminated is not True or container_cleanup_verified is not True:
                raise ValueError("container reconciliation requires observed termination and cleanup")
        elif local_container_terminated is not None or container_cleanup_verified is not None:
            raise ValueError("provider-managed execution must represent container evidence as not applicable")
        observed_at = _now()
        payload = _canonical_json({
            "session_id": session_id,
            "external_session_id": external_session_id,
            "local_execution_kind": local_execution_kind,
            "local_container_terminated": local_container_terminated,
            "container_cleanup_verified": container_cleanup_verified,
            "remote_execution_stopped": bool(remote_execution_stopped),
            "evidence_source": evidence_source,
            "observed_at": observed_at,
        }).encode("utf-8")
        sig = hmac.new(_RECONCILIATION_SECRET, payload, hashlib.sha256).hexdigest()
        return cls(
            session_id=session_id,
            external_session_id=external_session_id,
            local_execution_kind=local_execution_kind,
            local_container_terminated=local_container_terminated,
            container_cleanup_verified=container_cleanup_verified,
            remote_execution_stopped=bool(remote_execution_stopped),
            evidence_source=evidence_source,
            observed_at=observed_at,
            _signature=sig,
        )

    def is_authentic(self) -> bool:
        payload = _canonical_json({
            "session_id": self.session_id,
            "external_session_id": self.external_session_id,
            "local_execution_kind": self.local_execution_kind,
            "local_container_terminated": self.local_container_terminated,
            "container_cleanup_verified": self.container_cleanup_verified,
            "remote_execution_stopped": self.remote_execution_stopped,
            "evidence_source": self.evidence_source,
            "observed_at": self.observed_at,
        }).encode("utf-8")
        expected = hmac.new(_RECONCILIATION_SECRET, payload, hashlib.sha256).hexdigest()
        return hmac.compare_digest(self._signature, expected)


class ExternalDelegationError(ValueError):
    """Domain validation error in external-agent delegation."""


class ExternalDelegationConflictError(ExternalDelegationError):
    """Raised on stale contract/revision, duplicate active session, or idempotency conflict."""


class ExternalDelegationDisabledError(PermissionError):
    """Raised when live external-agent execution or mutating mode is disabled by policy."""


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _is_binary_bytes(raw: bytes) -> bool:
    if b"\x00" in raw:
        return True
    try:
        raw.decode("utf-8", errors="strict")
        return False
    except UnicodeDecodeError:
        return True


@dataclass(frozen=True)
class DurableExternalSession:
    id: str
    workspace_id: str
    principal_id: str
    project_id: str
    task_id: str
    task_key: str
    task_revision: str
    repository_id: str
    base_commit: str
    provider_name: str
    provider_kind: str
    model: str | None
    execution_mode: str
    external_session_id: str | None
    external_workflow_id: str | None
    idempotency_key: str
    contract: dict[str, Any]
    contract_sha256: str
    disclosure: dict[str, Any]
    budget: dict[str, Any]
    authorization_sha256: str | None
    authorized_by: str | None
    authorized_at: str | None
    authorization_expires_at: str | None
    state: str
    cancellation_state: str
    cancellation_reason: str | None
    progress: tuple[dict[str, Any], ...]
    result: dict[str, Any] | None
    artifacts: tuple[dict[str, Any], ...]
    failure: dict[str, Any] | None
    verification_state: str
    created_at: str
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "workspace_id": self.workspace_id,
            "principal_id": self.principal_id,
            "project_id": self.project_id,
            "task_id": self.task_id,
            "task_key": self.task_key,
            "task_revision": self.task_revision,
            "repository_id": self.repository_id,
            "base_commit": self.base_commit,
            "provider_name": self.provider_name,
            "provider_kind": self.provider_kind,
            "model": self.model,
            "execution_mode": self.execution_mode,
            "external_session_id": self.external_session_id,
            "external_workflow_id": self.external_workflow_id,
            "idempotency_key": self.idempotency_key,
            "contract_sha256": self.contract_sha256,
            "disclosure": self.disclosure,
            "budget": self.budget,
            "authorization_sha256": self.authorization_sha256,
            "authorized_by": self.authorized_by,
            "authorized_at": self.authorized_at,
            "authorization_expires_at": self.authorization_expires_at,
            "state": self.state,
            "cancellation_state": self.cancellation_state,
            "cancellation_reason": self.cancellation_reason,
            "progress": list(self.progress),
            "result": self.result,
            "artifacts": list(self.artifacts),
            "failure": self.failure,
            "verification_state": self.verification_state,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class ExternalDelegationService:
    """Trusted-host coordinator for authorized external coding-agent sessions."""

    def __init__(
        self,
        database: Database,
        *,
        projects: ProjectIntelligenceService | None = None,
        repositories: DeveloperRepositoryService | None = None,
        registry: ExternalProviderRegistry | None = None,
        live_external_agents_enabled: bool = False,
        live_mutating_enabled: bool = False,
        max_concurrent_sessions: int = 1,
    ) -> None:
        self.db = database
        self.projects = projects or ProjectIntelligenceService(database)
        self.repositories = repositories or DeveloperRepositoryService(database)
        self.registry = registry or ExternalProviderRegistry()
        self.live_external_agents_enabled = bool(live_external_agents_enabled)
        self.live_mutating_enabled = bool(live_mutating_enabled)
        if type(max_concurrent_sessions) is not int or not 1 <= max_concurrent_sessions <= 4:
            raise ValueError("max_concurrent_sessions must be between 1 and 4")
        self.max_concurrent_sessions = max_concurrent_sessions

    @staticmethod
    def _from_row(row: sqlite3.Row) -> DurableExternalSession:
        return DurableExternalSession(
            id=row["id"],
            workspace_id=row["workspace_id"],
            principal_id=row["principal_id"],
            project_id=row["project_id"],
            task_id=row["task_id"],
            task_key=row["task_key"],
            task_revision=row["task_revision"],
            repository_id=row["repository_id"],
            base_commit=row["base_commit"],
            provider_name=row["provider_name"],
            provider_kind=row["provider_kind"],
            model=row["model"],
            execution_mode=row["execution_mode"],
            external_session_id=row["external_session_id"],
            external_workflow_id=row["external_workflow_id"],
            idempotency_key=row["idempotency_key"],
            contract=json.loads(row["contract_json"]),
            contract_sha256=row["contract_sha256"],
            disclosure=json.loads(row["disclosure_json"]),
            budget=json.loads(row["budget_json"]),
            authorization_sha256=row["authorization_sha256"],
            authorized_by=row["authorized_by"],
            authorized_at=row["authorized_at"],
            authorization_expires_at=row["authorization_expires_at"],
            state=row["state"],
            cancellation_state=row["cancellation_state"],
            cancellation_reason=row["cancellation_reason"],
            progress=tuple(json.loads(row["progress_json"])),
            result=json.loads(row["result_json"]) if row["result_json"] else None,
            artifacts=tuple(json.loads(row["artifacts_json"])),
            failure=json.loads(row["failure_json"]) if row["failure_json"] else None,
            verification_state=row["verification_state"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _require_session(
        self,
        connection: sqlite3.Connection,
        actor_id: str,
        session_id: str,
        *,
        write: bool = False,
        workspace_id: str | None = None,
    ) -> DurableExternalSession:
        actor_id = _nonempty(actor_id, "actor ID")
        session_id = _nonempty(session_id, "session ID")
        row = connection.execute("SELECT * FROM external_agent_sessions WHERE id=?", (session_id,)).fetchone()
        if row is None:
            raise AccessDenied("external_session_unavailable")
        if workspace_id is not None and row["workspace_id"] != workspace_id:
            raise AccessDenied("external_session_unavailable")
        Database._require_access(
            connection, actor_id, row["workspace_id"], Permission.WRITE if write else Permission.READ
        )
        is_manager = self.db.check_access(actor_id, row["workspace_id"], Permission.MANAGE_WORKSPACE)
        if actor_id != row["principal_id"] and not is_manager:
            raise AccessDenied("external_session_unavailable")
        return self._from_row(row)

    def _append_event(
        self,
        connection: sqlite3.Connection,
        session_id: str,
        workspace_id: str,
        principal_id: str,
        event_type: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        connection.execute(
            """INSERT INTO external_agent_session_events
               (session_id, workspace_id, principal_id, event_type, metadata_json, created_at)
               VALUES (?,?,?,?,?,?)""",
            (session_id, workspace_id, principal_id, event_type, _canonical_json(metadata or {}), _now()),
        )

    # ---- Provider Configuration ----

    def configure_provider(
        self,
        actor_id: str,
        workspace_id: str,
        provider_name: str,
        *,
        enabled: bool,
        allow_billable: bool = False,
        preferred_model: str | None = None,
        max_timeout_seconds: int = 300,
        max_submissions_per_task: int = 3,
    ) -> dict[str, Any]:
        if type(enabled) is not bool or type(allow_billable) is not bool:
            raise ExternalDelegationError("enabled and allow_billable must be booleans")
        if type(max_timeout_seconds) is not int or not 10 <= max_timeout_seconds <= 3600:
            raise ExternalDelegationError("max_timeout_seconds must be between 10 and 3600")
        if type(max_submissions_per_task) is not int or not 1 <= max_submissions_per_task <= 20:
            raise ExternalDelegationError("max_submissions_per_task must be between 1 and 20")
        desc = self.registry.get_descriptor(provider_name)
        if preferred_model is not None:
            if not isinstance(preferred_model, str) or not preferred_model.strip():
                raise ExternalDelegationError("preferred_model must be a non-empty string")
            if desc.models and preferred_model not in desc.models:
                raise ExternalDelegationError(f"model {preferred_model!r} is not configured for {desc.provider_name}")
        now = _now()
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                Database._require_access(connection, actor_id, workspace_id, Permission.READ)
                Database._require_access(connection, actor_id, workspace_id, Permission.WRITE)
                connection.execute(
                    """INSERT INTO external_agent_providers (
                        workspace_id, principal_id, provider_name, provider_kind, preferred_model,
                        enabled, allow_billable, max_timeout_seconds, max_submissions_per_task,
                        config_json, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,'{}',?)
                    ON CONFLICT(workspace_id, principal_id, provider_name) DO UPDATE SET
                        preferred_model=excluded.preferred_model,
                        enabled=excluded.enabled,
                        allow_billable=excluded.allow_billable,
                        max_timeout_seconds=excluded.max_timeout_seconds,
                        max_submissions_per_task=excluded.max_submissions_per_task,
                        updated_at=excluded.updated_at""",
                    (
                        workspace_id, actor_id, desc.provider_name, desc.provider_kind.value,
                        preferred_model, 1 if enabled else 0, 1 if allow_billable else 0,
                        max_timeout_seconds, max_submissions_per_task, now,
                    ),
                )
                self.db._insert_audit(
                    connection, workspace_id, actor_id, "external_agent.provider_configured",
                    "external_agent_provider", desc.provider_name,
                    {"enabled": enabled, "allow_billable": allow_billable, "preferred_model": preferred_model},
                )
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        return {
            "provider_name": desc.provider_name,
            "enabled": enabled,
            "allow_billable": allow_billable,
            "preferred_model": preferred_model,
            "max_timeout_seconds": max_timeout_seconds,
            "max_submissions_per_task": max_submissions_per_task,
        }

    def list_providers(self, actor_id: str, workspace_id: str) -> list[dict[str, Any]]:
        self.db.require_access(actor_id, workspace_id, Permission.READ)
        with self.db._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM external_agent_providers WHERE workspace_id=? AND principal_id=?",
                (workspace_id, actor_id),
            ).fetchall()
        prefs = {r["provider_name"].lower(): dict(r) for r in rows}
        out: list[dict[str, Any]] = []
        for desc_dict in self.registry.list_providers():
            p = prefs.get(desc_dict["provider_name"].lower())
            policy_enabled = bool(p["enabled"]) if p else False
            effective_status = (
                desc_dict["status"]
                if (policy_enabled and self.live_external_agents_enabled)
                else ProviderAvailabilityStatus.DISABLED_BY_POLICY.value
                if desc_dict["status"] in {ProviderAvailabilityStatus.AVAILABLE.value, ProviderAvailabilityStatus.AUTHENTICATED.value}
                else desc_dict["status"]
            )
            out.append({
                **desc_dict,
                "effective_status": effective_status,
                "policy_enabled": policy_enabled,
                "allow_billable": bool(p["allow_billable"]) if p else False,
                "preferred_model": p["preferred_model"] if p else None,
                "max_timeout_seconds": p["max_timeout_seconds"] if p else 300,
                "max_submissions_per_task": p["max_submissions_per_task"] if p else 3,
                "live_external_agents_enabled": self.live_external_agents_enabled,
                "live_mutating_enabled": self.live_mutating_enabled,
            })
        return out

    # ---- Delegation Proposal & Authorization ----

    def prepare_delegation(
        self,
        actor_id: str,
        workspace_id: str,
        project_id: str,
        task_key: str,
        provider_name: str,
        *,
        idempotency_key: str,
        model: str | None = None,
        execution_mode: str = "read_only_analysis",
        allowed_paths: Sequence[str] | None = None,
        timeout_seconds: int = 300,
        max_context_chars: int = 6000,
        t3_mode: str = "thread",
        workflow_name: str | None = None,
    ) -> DurableExternalSession:
        """Prepare a bounded, disclosure-explicit external-agent delegation proposal."""
        if execution_mode not in {"read_only_analysis", "isolated_implementation"}:
            raise ExternalDelegationError(f"unsupported execution_mode: {execution_mode!r}")
        if execution_mode == "isolated_implementation" and not self.live_mutating_enabled:
            raise ExternalDelegationDisabledError("live_mutating_execution_disabled_without_verified_sandbox")
        idem_clean = _nonempty(idempotency_key, "idempotency_key", max_length=128)
        if type(timeout_seconds) is not int or not 10 <= timeout_seconds <= 3600:
            raise ExternalDelegationError("timeout_seconds must be between 10 and 3600")
        desc = self.registry.get_descriptor(provider_name)
        if model is not None and desc.models and model not in desc.models:
            raise ExternalDelegationError(f"model {model!r} is not supported for provider {desc.provider_name}")

        # Validate project, task, dependencies, and repository
        overview = self.projects.get_project_overview(actor_id, project_id, workspace_id=workspace_id)
        proj = overview["project"]
        repo_id = proj["repository_id"]
        if not repo_id:
            raise ExternalDelegationError("project has no registered repository associated")
        task_dict = next((t for t in overview["tasks"] if t["task_key"] == task_key), None)
        if task_dict is None:
            raise ExternalDelegationError(f"task {task_key!r} not found in project")
        if task_dict["status"] in {"completed", "cancelled"}:
            raise ExternalDelegationConflictError(f"task {task_key!r} is already {task_dict['status']}")
        completed_keys = {t["task_key"] for t in overview["tasks"] if t["status"] == "completed" and t["verified"]}
        unmet = [d for d in task_dict["depends_on"] if d not in completed_keys]
        if unmet:
            raise ExternalDelegationConflictError(f"unmet task dependencies: {', '.join(unmet)}")

        repo = self.repositories._repository(actor_id, workspace_id, repo_id)
        repo_root = self.repositories._repository_path(actor_id, workspace_id, repo)
        head_commit, _ = _repo_head(repo_root)
        if not repo.head_commit or head_commit != repo.head_commit:
            raise ExternalDelegationConflictError("registered repository index is stale; re-index before delegating")

        # Validate allowed_paths (block holdouts, .git, traversal)
        clean_paths: list[str] = []
        for raw_p in (allowed_paths or ()):
            safe = _safe_relative(str(raw_p))
            if any(safe.startswith(prefix) for prefix in _FORBIDDEN_DISCLOSURE_PREFIXES):
                raise AccessDenied(f"forbidden_disclosure_path:{safe}")
            if safe not in clean_paths:
                clean_paths.append(safe)

        # Build bounded project context package (untrusted data, no personal memories or holdouts)
        ctx = self.projects.retrieve_project_context(
            actor_id, project_id, query=task_dict["title"], max_chars=max_context_chars, workspace_id=workspace_id
        )
        allowed_ops = (
            (CodingCapability.READ_REPOSITORY_METADATA, CodingCapability.READ_INDEXED_SOURCE)
            if execution_mode == "read_only_analysis"
            else (
                CodingCapability.READ_REPOSITORY_METADATA,
                CodingCapability.READ_INDEXED_SOURCE,
                CodingCapability.PROPOSE_CODE_MODIFICATIONS,
            )
        )
        budget = ExternalAgentBudget(
            timeout_seconds=timeout_seconds,
            max_tokens=16384,
            max_steps=15,
            max_files=max(1, len(clean_paths)) if clean_paths else 10,
            max_diff_bytes=256 * 1024,
            max_cost_usd=0.0,
        )
        metadata: dict[str, str] = {
            "t3_mode": t3_mode,
            "idempotency_key": idem_clean,
            "execution_mode": execution_mode,
            "t3_project_ref": str(repo_root),
            "title": f"Jarvis {proj['slug']} {task_key}",
        }
        if model:
            metadata["model"] = model
        if workflow_name:
            metadata["workflow_name"] = workflow_name

        contract = ExternalAgentTaskContract(
            task_id=task_dict["id"],
            project_id=proj["id"],
            workspace_id=workspace_id,
            repository_id=repo.id,
            base_commit=head_commit,
            objective=f"{task_dict['task_key']}: {task_dict['title']} — {task_dict['description']}".strip(),
            project_context=ctx.to_dict(),
            allowed_operations=allowed_ops,
            expected_deliverables=tuple(clean_paths) if clean_paths else ("structured_analysis_report.json",),
            acceptance_criteria=tuple(task_dict["acceptance_criteria"]) or ("Produce source-grounded report",),
            budget=budget,
            metadata=metadata,
        )
        contract.validate(allow_non_grantable=False)
        contract_dict = contract.to_dict()
        contract_sha = _sha256_text(_canonical_json(contract_dict))

        disclosure = {
            "provider_name": desc.provider_name,
            "provider_kind": desc.provider_kind.value,
            "model": model,
            "privacy_boundary": desc.privacy_boundary,
            "repository_id": repo.id,
            "base_commit": head_commit,
            "allowed_paths": clean_paths,
            "context_char_count": ctx.char_count,
            "excludes_holdouts_and_personal_memories": True,
            "billable": desc.billable,
            "estimated_cost_usd": None,  # Unknown cost is never represented as 0.0
            "cost_tracking_available": desc.cost_tracking_available,
            "execution_mode": execution_mode,
            "canonical_repository_protected": True,
        }
        budget_dict = {
            "timeout_seconds": timeout_seconds,
            "max_concurrent_sessions": self.max_concurrent_sessions,
            "max_artifact_count": MAX_ARTIFACT_COUNT,
            "max_artifact_bytes": MAX_ARTIFACT_BYTES,
            "estimated_cost_usd": None,
            "cost_enforcement": "unavailable_requires_explicit_approval" if desc.billable and not desc.cost_tracking_available else "bounded",
        }

        sid = uuid4().hex
        now = _now()
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                Database._require_access(connection, actor_id, workspace_id, Permission.READ)
                Database._require_access(connection, actor_id, workspace_id, Permission.WRITE)
                existing = connection.execute(
                    "SELECT * FROM external_agent_sessions WHERE workspace_id=? AND principal_id=? AND idempotency_key=?",
                    (workspace_id, actor_id, idem_clean),
                ).fetchone()
                if existing is not None:
                    if existing["contract_sha256"] != contract_sha or existing["provider_name"] != desc.provider_name:
                        raise ExternalDelegationConflictError("idempotency_key already used with a different delegation contract")
                    self.db._commit(connection)
                    return self._from_row(existing)

                connection.execute(
                    """INSERT INTO external_agent_sessions (
                        id, workspace_id, principal_id, project_id, task_id, task_key, task_revision,
                        repository_id, base_commit, provider_name, provider_kind, model, execution_mode,
                        external_session_id, external_workflow_id, idempotency_key,
                        contract_json, contract_sha256, disclosure_json, budget_json,
                        authorization_sha256, authorized_by, authorized_at, authorization_expires_at,
                        state, cancellation_state, cancellation_reason, progress_json, result_json,
                        artifacts_json, failure_json, verification_state, created_at, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL,?,?,?,?,?,NULL,NULL,NULL,NULL,'pending_approval','none',NULL,'[]',NULL,'[]',NULL,'unverified',?,?)""",
                    (
                        sid, workspace_id, actor_id, proj["id"], task_dict["id"], task_key,
                        task_dict["task_revision"], repo.id, head_commit, desc.provider_name,
                        desc.provider_kind.value, model, execution_mode, idem_clean,
                        _canonical_json(contract_dict), contract_sha,
                        _canonical_json(disclosure), _canonical_json(budget_dict),
                        now, now,
                    ),
                )
                self._append_event(
                    connection, sid, workspace_id, actor_id, "delegation.prepared",
                    {"provider": desc.provider_name, "task_key": task_key, "contract_sha256": contract_sha},
                )
                self.db._insert_audit(
                    connection, workspace_id, actor_id, "external_agent.delegation_prepared",
                    "external_agent_session", sid,
                    {"project_id": proj["id"], "task_key": task_key, "provider": desc.provider_name},
                )
                row = connection.execute("SELECT * FROM external_agent_sessions WHERE id=?", (sid,)).fetchone()
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        return self._from_row(row)

    def authorize_delegation(
        self,
        actor_id: str,
        session_id: str,
        *,
        expected_contract_sha256: str,
        confirmed: bool,
        allow_billable_confirmed: bool = False,
        ttl_seconds: int = DEFAULT_AUTH_TTL_SECONDS,
        workspace_id: str | None = None,
    ) -> DurableExternalSession:
        """Explicitly authorize an exact delegation contract and data disclosure."""
        if confirmed is not True:
            raise AccessDenied("explicit_owner_authorization_required")
        if type(allow_billable_confirmed) is not bool:
            raise ExternalDelegationError("allow_billable_confirmed must be a boolean")
        if type(ttl_seconds) is not int or not 60 <= ttl_seconds <= MAX_AUTH_TTL_SECONDS:
            raise ExternalDelegationError(f"ttl_seconds must be between 60 and {MAX_AUTH_TTL_SECONDS}")
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat(timespec="microseconds")
        expires_at = (now_dt + timedelta(seconds=ttl_seconds)).isoformat(timespec="microseconds")

        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                session = self._require_session(connection, actor_id, session_id, write=True, workspace_id=workspace_id)
                if session.state != "pending_approval":
                    raise ExternalDelegationConflictError(f"cannot authorize session in state {session.state!r}")
                if session.contract_sha256 != expected_contract_sha256:
                    raise ExternalDelegationConflictError("contract_sha256 mismatch")

                # Check owner provider policy
                pref = connection.execute(
                    "SELECT * FROM external_agent_providers WHERE workspace_id=? AND principal_id=? AND provider_name=?",
                    (session.workspace_id, session.principal_id, session.provider_name),
                ).fetchone()
                if pref is None or not pref["enabled"]:
                    raise AccessDenied("provider_not_enabled_by_owner_policy")
                if session.disclosure.get("billable") and (not pref["allow_billable"] or not allow_billable_confirmed):
                    raise AccessDenied("explicit_billable_usage_approval_required")

                # Verify task revision is still current
                task_rows = self.projects.list_tasks(actor_id, session.project_id, workspace_id=session.workspace_id)
                task = next((t for t in task_rows if t.id == session.task_id), None)
                if task is None or task.current_task_revision() != session.task_revision:
                    raise ExternalDelegationConflictError("stale_task_revision")

                auth_payload = {
                    "actor_id": actor_id,
                    "workspace_id": session.workspace_id,
                    "project_id": session.project_id,
                    "task_id": session.task_id,
                    "task_revision": session.task_revision,
                    "repository_id": session.repository_id,
                    "base_commit": session.base_commit,
                    "provider_name": session.provider_name,
                    "model": session.model,
                    "execution_mode": session.execution_mode,
                    "contract_sha256": session.contract_sha256,
                    "disclosure": session.disclosure,
                    "budget": session.budget,
                    "expires_at": expires_at,
                }
                auth_sha = _sha256_text(_canonical_json(auth_payload))
                connection.execute(
                    """UPDATE external_agent_sessions
                       SET state='authorized', authorization_sha256=?, authorized_by=?,
                           authorized_at=?, authorization_expires_at=?, updated_at=?
                       WHERE id=?""",
                    (auth_sha, actor_id, now, expires_at, now, session.id),
                )
                self._append_event(
                    connection, session.id, session.workspace_id, session.principal_id,
                    "delegation.authorized", {"authorization_sha256": auth_sha, "expires_at": expires_at},
                )
                self.db._insert_audit(
                    connection, session.workspace_id, actor_id, "external_agent.delegation_authorized",
                    "external_agent_session", session.id,
                    {"authorization_sha256": auth_sha, "provider": session.provider_name},
                )
                row = connection.execute("SELECT * FROM external_agent_sessions WHERE id=?", (session.id,)).fetchone()
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        return self._from_row(row)

    def revoke_authorization(
        self, actor_id: str, session_id: str, *, reason: str = "owner_revoked", workspace_id: str | None = None
    ) -> DurableExternalSession:
        """Revoke authorization and cancel/quarantine if already active."""
        with self.db._connection() as connection:
            session = self._require_session(connection, actor_id, session_id, write=True, workspace_id=workspace_id)
        if session.state in ACTIVE_SESSION_STATES:
            return self.cancel_session(actor_id, session_id, reason=reason, workspace_id=workspace_id)
        now = _now()
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                session = self._require_session(connection, actor_id, session_id, write=True, workspace_id=workspace_id)
                if session.state in {"pending_approval", "authorized"}:
                    connection.execute(
                        """UPDATE external_agent_sessions
                           SET state='cancelled', cancellation_state='confirmed', cancellation_reason=?,
                               authorization_sha256=NULL, updated_at=?
                           WHERE id=?""",
                        (reason[:500], now, session.id),
                    )
                    self._append_event(
                        connection, session.id, session.workspace_id, session.principal_id,
                        "delegation.revoked", {"reason": reason[:200]},
                    )
                row = connection.execute("SELECT * FROM external_agent_sessions WHERE id=?", (session.id,)).fetchone()
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        return self._from_row(row)

    # ---- Submission, Polling & Artifact Ingestion ----

    def start_session(
        self, actor_id: str, session_id: str, *, workspace_id: str | None = None
    ) -> DurableExternalSession:
        """Submit an authorized session to its registered adapter after rechecking all gates."""
        if not self.live_external_agents_enabled:
            raise ExternalDelegationDisabledError("live_external_agents_disabled")

        now = _now()
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                session = self._require_session(connection, actor_id, session_id, write=True, workspace_id=workspace_id)
                if session.state != "authorized" or not session.authorization_sha256:
                    raise ExternalDelegationConflictError(f"session must be authorized before starting (state={session.state!r})")
                if session.authorization_expires_at and session.authorization_expires_at <= now:
                    connection.execute(
                        "UPDATE external_agent_sessions SET state='interrupted', updated_at=? WHERE id=?",
                        (now, session.id),
                    )
                    self.db._commit(connection)
                    raise AccessDenied("authorization_expired")
                if session.execution_mode == "isolated_implementation" and not self.live_mutating_enabled:
                    raise ExternalDelegationDisabledError("live_mutating_execution_disabled_without_verified_sandbox")

                # Recompute and verify exact authorization digest before submission
                expected_auth_payload = {
                    "actor_id": session.authorized_by,
                    "workspace_id": session.workspace_id,
                    "project_id": session.project_id,
                    "task_id": session.task_id,
                    "task_revision": session.task_revision,
                    "repository_id": session.repository_id,
                    "base_commit": session.base_commit,
                    "provider_name": session.provider_name,
                    "model": session.model,
                    "execution_mode": session.execution_mode,
                    "contract_sha256": session.contract_sha256,
                    "disclosure": session.disclosure,
                    "budget": session.budget,
                    "expires_at": session.authorization_expires_at,
                }
                if _sha256_text(_canonical_json(expected_auth_payload)) != session.authorization_sha256:
                    raise AccessDenied("authorization_digest_mismatch")

                # Recheck provider policy & budgets
                pref = connection.execute(
                    "SELECT * FROM external_agent_providers WHERE workspace_id=? AND principal_id=? AND provider_name=?",
                    (session.workspace_id, session.principal_id, session.provider_name),
                ).fetchone()
                if pref is None or not pref["enabled"]:
                    raise AccessDenied("provider_policy_revoked")

                # Enforce atomic concurrency cap INCLUDING quarantined/unresolved sessions!
                active_count = connection.execute(
                    "SELECT COUNT(*) FROM external_agent_sessions "
                    "WHERE workspace_id=? AND principal_id=? "
                    "AND state IN ('submitting','running','waiting_for_provider','cancelling','quarantined')",
                    (session.workspace_id, session.principal_id),
                ).fetchone()[0]
                if active_count >= self.max_concurrent_sessions:
                    raise ExternalDelegationConflictError(
                        "max_concurrent_external_sessions_reached_or_quarantined_unresolved"
                    )

                # Enforce max submissions per task
                prior_submissions = connection.execute(
                    "SELECT COUNT(*) FROM external_agent_sessions WHERE project_id=? AND task_id=? AND state NOT IN ('pending_approval','authorized')",
                    (session.project_id, session.task_id),
                ).fetchone()[0]
                if prior_submissions >= pref["max_submissions_per_task"]:
                    raise ExternalDelegationConflictError("max_submissions_per_task_exceeded")

                # Recheck task revision freshness
                task_rows = self.projects.list_tasks(actor_id, session.project_id, workspace_id=session.workspace_id)
                task = next((t for t in task_rows if t.id == session.task_id), None)
                if task is None or task.current_task_revision() != session.task_revision:
                    raise ExternalDelegationConflictError("stale_task_revision")

                # Mark submitting durably BEFORE calling external adapter (duplicate prevention!)
                connection.execute(
                    "UPDATE external_agent_sessions SET state='submitting', updated_at=? WHERE id=?",
                    (now, session.id),
                )
                self._append_event(
                    connection, session.id, session.workspace_id, session.principal_id,
                    "delegation.submitting", {"provider": session.provider_name},
                )
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise

        # Reconstruct contract and invoke adapter outside DB write lock
        adapter = self.registry.get_adapter(session.provider_name)
        c = session.contract
        contract = ExternalAgentTaskContract(
            task_id=c["task_id"],
            project_id=c["project_id"],
            workspace_id=c["workspace_id"],
            repository_id=c["repository_id"],
            base_commit=c["base_commit"],
            objective=c["objective"],
            project_context=c["project_context"],
            allowed_operations=tuple(CodingCapability(op) for op in c["allowed_operations"]),
            expected_deliverables=tuple(c["expected_deliverables"]),
            acceptance_criteria=tuple(c["acceptance_criteria"]),
            budget=ExternalAgentBudget(**c["budget"]),
            metadata=dict(c.get("metadata") or {}),
        )
        try:
            adapter_session = adapter.create_session(contract)
            submitted = adapter.submit_task(adapter_session.session_id, contract)
            events = [e.to_dict() for e in adapter.poll_progress(adapter_session.session_id)]
        except ExternalAdapterError as err:
            return self._persist_session_failure(session.id, actor_id, "failed", err.to_failure().to_dict())
        except Exception as exc:
            return self._persist_session_failure(
                session.id, actor_id, "quarantined",
                {"code": "lost_submission_response", "message": f"Submission response lost or errored: {exc}", "retryable": False},
            )

        now2 = _now()
        new_state = "running"
        result_dict: dict[str, Any] | None = None
        failure_dict: dict[str, Any] | None = None
        verification_state = "unverified"
        final_adapter_state = submitted.state
        if events and events[-1].get("phase") == "completed":
            final_adapter_state = ExternalAgentSessionState.COMPLETED
        elif events and events[-1].get("phase") == "failed":
            final_adapter_state = ExternalAgentSessionState.FAILED
        elif events and events[-1].get("phase") == "timed_out":
            final_adapter_state = ExternalAgentSessionState.TIMED_OUT

        if final_adapter_state == ExternalAgentSessionState.COMPLETED:
            new_state = "awaiting_verification"
            verification_state = "awaiting_verification"
            res = adapter.get_result(adapter_session.session_id)
            result_dict = res.to_dict()
        elif final_adapter_state == ExternalAgentSessionState.TIMED_OUT:
            new_state = "timed_out"
            res = adapter.get_result(adapter_session.session_id)
            failure_dict = res.failure.to_dict() if res.failure else {"code": "timeout", "message": "Timed out"}
        elif final_adapter_state == ExternalAgentSessionState.FAILED:
            new_state = "failed"
            res = adapter.get_result(adapter_session.session_id)
            failure_dict = res.failure.to_dict() if res.failure else {"code": "adapter_failed", "message": "Failed"}

        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                current = connection.execute(
                    "SELECT state FROM external_agent_sessions WHERE id=?", (session.id,)
                ).fetchone()
                if current is None:
                    raise ExternalDelegationConflictError("session_disappeared_during_submission")
                # A concurrent cancellation/recovery takes precedence over a
                # late adapter response; retain its quarantine and only attach
                # the newly learned provider identifier for reconciliation.
                persisted_state = (
                    "quarantined" if current["state"] in {"cancelling", "quarantined"} else new_state
                )
                connection.execute(
                    """UPDATE external_agent_sessions
                       SET state=?, external_session_id=?, progress_json=?, result_json=?,
                           failure_json=?, verification_state=?, updated_at=?
                       WHERE id=?""",
                    (
                        persisted_state, submitted.external_session_id or None,
                        _canonical_json(events),
                        _canonical_json(result_dict) if result_dict is not None else None,
                        _canonical_json(failure_dict) if failure_dict is not None else None,
                        ("rejected" if persisted_state == "quarantined" else verification_state),
                        now2, session.id,
                    ),
                )
                self._append_event(
                    connection, session.id, session.workspace_id, session.principal_id,
                    f"delegation.{persisted_state}",
                    {"external_session_id": submitted.external_session_id, "submission_result_state": new_state},
                )
                row = connection.execute("SELECT * FROM external_agent_sessions WHERE id=?", (session.id,)).fetchone()
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise

        updated_session = self._from_row(row)
        # If completed, record external report strictly as UNTRUSTED agent_report on the project task
        if persisted_state == "awaiting_verification" and result_dict is not None:
            self._record_untrusted_agent_report(actor_id, updated_session, result_dict)
        return updated_session

    def _persist_session_failure(
        self, session_id: str, actor_id: str, state: str, failure: dict[str, Any]
    ) -> DurableExternalSession:
        now = _now()
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                row = connection.execute("SELECT * FROM external_agent_sessions WHERE id=?", (session_id,)).fetchone()
                if row is None:
                    raise ExternalDelegationConflictError("session_disappeared_during_submission")
                persisted_state = (
                    "quarantined" if row["state"] in {"cancelling", "quarantined"} else state
                )
                connection.execute(
                    "UPDATE external_agent_sessions SET state=?, failure_json=?, updated_at=? WHERE id=?",
                    (persisted_state, _canonical_json(failure), now, session_id),
                )
                self._append_event(
                    connection, session_id, row["workspace_id"], row["principal_id"],
                    f"delegation.{persisted_state}", {"code": failure.get("code", "error")},
                )
                updated = connection.execute("SELECT * FROM external_agent_sessions WHERE id=?", (session_id,)).fetchone()
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        return self._from_row(updated)

    def _record_untrusted_agent_report(
        self, actor_id: str, session: DurableExternalSession, result_dict: dict[str, Any]
    ) -> None:
        """Record external-agent output strictly as untrusted agent_report evidence."""
        summary = str(result_dict.get("summary") or "External agent reported completion")[:400]
        try:
            self.projects.record_task_verification(
                actor_id,
                session.project_id,
                session.task_key,
                kind=f"external_{session.provider_name}",
                summary=f"[UNTRUSTED AGENT REPORT] {summary}",
                passed=True,
                provenance="agent_report",  # NEVER verified_execution or human_attestation!
                commit_sha=session.base_commit,
                reference=f"external_session:{session.id}",
                workspace_id=session.workspace_id,
            )
        except (ProjectIntelligenceError, AccessDenied):
            pass

    def validate_and_record_artifacts(
        self,
        actor_id: str,
        session_id: str,
        candidate_artifacts: Sequence[dict[str, Any]],
        *,
        artifact_root: Path | None = None,
        workspace_id: str | None = None,
    ) -> DurableExternalSession:
        """Independently inspect and validate external-agent deliverables before storing."""
        if len(candidate_artifacts) > MAX_ARTIFACT_COUNT:
            raise ExternalDelegationError(f"artifact count exceeds limit of {MAX_ARTIFACT_COUNT}")

        with self.db._connection() as connection:
            session = self._require_session(connection, actor_id, session_id, write=True, workspace_id=workspace_id)
            if session.state == "quarantined":
                raise ExternalDelegationConflictError("cannot ingest artifacts for a quarantined session")

        allowed_paths = set(session.disclosure.get("allowed_paths") or ())
        validated: list[dict[str, Any]] = []
        total_bytes = 0
        for item in candidate_artifacts:
            if not isinstance(item, dict):
                raise ExternalDelegationError("artifact entry must be an object")
            try:
                rel = _safe_relative(str(item.get("relative_path", "")))
            except (RepositoryError, ValueError) as exc:
                raise ExternalDelegationError(f"invalid_artifact_path:{exc}") from None
            if any(rel.startswith(p) for p in _FORBIDDEN_DISCLOSURE_PREFIXES):
                raise AccessDenied(f"forbidden_artifact_path:{rel}")
            if allowed_paths and rel not in allowed_paths:
                raise AccessDenied(f"artifact_outside_allowed_scope:{rel}")

            if artifact_root is not None:
                target = artifact_root.joinpath(*PurePosixPath(rel).parts)
                if _path_has_link_component(target, artifact_root):
                    raise AccessDenied(f"symlink_or_junction_rejected:{rel}")
                resolved_root = artifact_root.resolve(strict=True)
                resolved_target = target.resolve(strict=True)
                resolved_target.relative_to(resolved_root)
                raw_bytes = resolved_target.read_bytes()
            else:
                content = item.get("content")
                if not isinstance(content, str):
                    raise ExternalDelegationError("artifact content must be UTF-8 text")
                raw_bytes = content.encode("utf-8")

            if len(raw_bytes) > MAX_ARTIFACT_BYTES:
                raise ExternalDelegationError(f"artifact {rel} exceeds {MAX_ARTIFACT_BYTES} bytes")
            total_bytes += len(raw_bytes)
            if total_bytes > MAX_TOTAL_ARTIFACT_BYTES:
                raise ExternalDelegationError("total artifact size exceeds limit")
            if _is_binary_bytes(raw_bytes):
                raise ExternalDelegationError(f"unexpected binary artifact rejected: {rel}")
            text = raw_bytes.decode("utf-8", errors="strict")
            if _contains_secret_material(text):
                raise AccessDenied(f"secret_material_rejected_in_artifact:{rel}")

            actual_sha = hashlib.sha256(raw_bytes).hexdigest()
            claimed_sha = item.get("content_sha256")
            if claimed_sha is not None and claimed_sha != actual_sha:
                raise ExternalDelegationConflictError(f"artifact_digest_mismatch:{rel}")

            validated.append({
                "kind": str(item.get("kind") or "patch")[:40],
                "relative_path": rel,
                "content_sha256": actual_sha,
                "size_bytes": len(raw_bytes),
                "base_commit": session.base_commit,
                "validated_at": _now(),
            })

        now = _now()
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                session = self._require_session(connection, actor_id, session_id, write=True, workspace_id=workspace_id)
                connection.execute(
                    "UPDATE external_agent_sessions SET artifacts_json=?, verification_state='awaiting_verification', updated_at=? WHERE id=?",
                    (_canonical_json(validated), now, session.id),
                )
                self._append_event(
                    connection, session.id, session.workspace_id, session.principal_id,
                    "delegation.artifacts_validated", {"count": len(validated)},
                )
                row = connection.execute("SELECT * FROM external_agent_sessions WHERE id=?", (session.id,)).fetchone()
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        return self._from_row(row)

    def cancel_session(
        self, actor_id: str, session_id: str, *, reason: str = "owner_cancelled", workspace_id: str | None = None
    ) -> DurableExternalSession:
        """Cancel an external session with honest confirmation vs quarantine semantics."""
        now = _now()
        should_try_remote_cancel = False
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                session = self._require_session(connection, actor_id, session_id, write=True, workspace_id=workspace_id)
                if session.state in {"pending_approval", "authorized"}:
                    connection.execute(
                        """UPDATE external_agent_sessions
                           SET state='cancelled', cancellation_state='confirmed', cancellation_reason=?, updated_at=?
                           WHERE id=?""",
                        (reason[:500], now, session.id),
                    )
                    self._append_event(
                        connection, session.id, session.workspace_id, session.principal_id,
                        "delegation.cancelled_before_start", {"reason": reason[:200]},
                    )
                    row = connection.execute("SELECT * FROM external_agent_sessions WHERE id=?", (session.id,)).fetchone()
                    self.db._commit(connection)
                    return self._from_row(row)
                # A quarantine or in-flight cancellation must never be downgraded
                # by another cancellation request. Other terminal states are stable.
                if session.state in {"quarantined", "cancelling"} or session.state in {
                    "cancelled", "failed", "timed_out", "interrupted", "awaiting_verification"
                }:
                    self.db._commit(connection)
                    return session
                should_try_remote_cancel = bool(session.external_session_id)
                connection.execute(
                    """UPDATE external_agent_sessions
                       SET state='cancelling', cancellation_state='requested',
                           cancellation_reason=?, updated_at=?
                       WHERE id=? AND state IN ('submitting','running','waiting_for_provider')""",
                    (reason[:500], now, session.id),
                )
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise

        # Without an external identifier, the request may have crossed the
        # provider boundary but its response may have been lost. Keep quarantine.
        c_state = CancellationState.UNCONFIRMED
        detail = "Remote cancellation could not be confirmed; session quarantined."
        try:
            adapter = self.registry.get_adapter(session.provider_name) if should_try_remote_cancel else None
            if isinstance(adapter, T3CodeCliAdapter) and session.external_session_id:
                mode = (session.contract.get("metadata") or {}).get("t3_mode", "thread")
                c_state, detail = adapter.cancel_remote(session.external_session_id, mode=mode, reason=reason)
            elif session.external_session_id and hasattr(adapter, "cancel_session"):
                c_state = CancellationState.UNCONFIRMED
                detail = "Adapter does not provide independent remote cancellation confirmation; session quarantined."
            else:
                detail = "Submission may have started but no remote session identifier is recorded; session quarantined."
        except Exception as exc:
            c_state = CancellationState.UNCONFIRMED
            detail = f"Cancellation error: {exc}"

        final_state = "cancelled" if should_try_remote_cancel and c_state == CancellationState.CONFIRMED else "quarantined"
        now2 = _now()
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                # Compare-and-set prevents a late cancellation response from
                # overwriting any safer state written by submission/recovery.
                updated = connection.execute(
                    """UPDATE external_agent_sessions
                       SET state=?, cancellation_state=?, cancellation_reason=?, updated_at=?
                       WHERE id=? AND state='cancelling'""",
                    (final_state, c_state.value, f"{reason[:200]} ({detail[:250]})", now2, session.id),
                ).rowcount
                if updated:
                    self._append_event(
                        connection, session.id, session.workspace_id, session.principal_id,
                        f"delegation.cancel_{c_state.value}", {"final_state": final_state, "detail": detail[:250]},
                    )
                row = connection.execute("SELECT * FROM external_agent_sessions WHERE id=?", (session.id,)).fetchone()
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        return self._from_row(row)

    def reconcile_quarantined_session(
        self,
        actor_id: str,
        session_id: str,
        *,
        resolution_note: str,
        confirmed: bool,
        receipt: TrustedReconciliationReceipt | None = None,
        workspace_id: str | None = None,
    ) -> DurableExternalSession:
        """Reconcile a quarantined session ONLY with an authentic TrustedReconciliationReceipt.

        Caller-supplied booleans or digests cannot reconcile a quarantined session.
        """
        if confirmed is not True:
            raise AccessDenied("explicit_owner_confirmation_required")
        note = _nonempty(resolution_note, "resolution_note", max_length=500)
        if not isinstance(receipt, TrustedReconciliationReceipt) or not receipt.is_authentic():
            raise AccessDenied("authentic_trusted_reconciliation_receipt_required")
        if receipt.session_id != session_id:
            raise AccessDenied("reconciliation_receipt_session_mismatch")
        if not receipt.remote_execution_stopped:
            raise ExternalDelegationConflictError(
                "remote_termination_unconfirmed_quarantine_retained"
            )
        now = _now()
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                session = self._require_session(connection, actor_id, session_id, write=True, workspace_id=workspace_id)
                if session.state != "quarantined":
                    raise ExternalDelegationConflictError(f"session is not quarantined (state={session.state!r})")
                if not session.external_session_id:
                    raise ExternalDelegationConflictError(
                        "remote_session_identifier_unavailable_quarantine_retained"
                    )
                if receipt.external_session_id != session.external_session_id:
                    raise AccessDenied("reconciliation_receipt_external_id_mismatch")
                adapter = self.registry.get_adapter(session.provider_name)
                expected_local_kind = (
                    "provider_managed" if isinstance(adapter, T3CodeCliAdapter)
                    else getattr(adapter, "reconciliation_local_execution_kind", None)
                )
                if expected_local_kind not in {"container", "provider_managed"}:
                    raise ExternalDelegationConflictError(
                        "local_termination_evidence_requirement_unavailable_quarantine_retained"
                    )
                if receipt.local_execution_kind != expected_local_kind:
                    raise ExternalDelegationConflictError(
                        "reconciliation_local_execution_kind_mismatch_quarantine_retained"
                    )
                if expected_local_kind == "container" and not (
                    receipt.local_container_terminated is True
                    and receipt.container_cleanup_verified is True
                ):
                    raise ExternalDelegationConflictError(
                        "container_termination_or_cleanup_unverified_quarantine_retained"
                    )
                if expected_local_kind == "provider_managed" and (
                    receipt.local_container_terminated is not None
                    or receipt.container_cleanup_verified is not None
                ):
                    raise ExternalDelegationConflictError(
                        "provider_managed_container_evidence_must_be_not_applicable"
                    )
                connection.execute(
                    """UPDATE external_agent_sessions
                       SET state='interrupted', verification_state='rejected',
                           cancellation_reason=?, updated_at=?
                       WHERE id=?""",
                    (f"reconciled ({receipt.evidence_source}): {note}"[:500], now, session.id),
                )
                self._append_event(
                    connection, session.id, session.workspace_id, session.principal_id,
                    "delegation.quarantine_reconciled",
                    {
                        "resolution_note": note[:200],
                        "evidence_source": receipt.evidence_source,
                        "observed_at": receipt.observed_at,
                    },
                )
                self.db._insert_audit(
                    connection, session.workspace_id, actor_id, "external_agent.quarantine_reconciled",
                    "external_agent_session", session.id,
                    {"evidence_source": receipt.evidence_source, "observed_at": receipt.observed_at},
                )
                row = connection.execute("SELECT * FROM external_agent_sessions WHERE id=?", (session.id,)).fetchone()
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        return self._from_row(row)

    def verify_and_reconcile_quarantined_session(
        self,
        actor_id: str,
        session_id: str,
        *,
        resolution_note: str,
        confirmed: bool,
        workspace_id: str | None = None,
    ) -> DurableExternalSession:
        """Server-side active verification path for HTTP reconciliation.

        Queries the adapter directly to verify remote termination; if remote
        termination cannot be independently observed, retains quarantine.
        """
        if confirmed is not True:
            raise AccessDenied("explicit_owner_confirmation_required")
        with self.db._connection() as connection:
            session = self._require_session(connection, actor_id, session_id, write=True, workspace_id=workspace_id)
            if session.state != "quarantined":
                raise ExternalDelegationConflictError(f"session is not quarantined (state={session.state!r})")

        # Independently verify remote termination and determine which local
        # termination evidence applies to this provider.
        remote_stopped = False
        evidence_source = ""
        local_execution_kind: str | None = None
        local_container_terminated: bool | None = None
        container_cleanup_verified: bool | None = None
        try:
            adapter = self.registry.get_adapter(session.provider_name)
            if isinstance(adapter, T3CodeCliAdapter):
                local_execution_kind = "provider_managed"
            else:
                local_execution_kind = getattr(adapter, "reconciliation_local_execution_kind", None)
            if isinstance(adapter, T3CodeCliAdapter) and session.external_session_id:
                mode = (session.contract.get("metadata") or {}).get("t3_mode", "thread")
                if mode == "workflow":
                    remote = adapter.poll_remote_status(session.external_session_id, mode="workflow")
                    st = str(remote.get("status") or remote.get("state") or "").lower()
                    if st in {"cancelled", "canceled", "completed", "failed"}:
                        remote_stopped = True
                        evidence_source = "provider_workflow_show_cancelled"
            elif local_execution_kind == "container":
                verify_local = getattr(adapter, "verify_local_termination", None)
                observed = verify_local(session.id) if callable(verify_local) else None
                if isinstance(observed, dict):
                    local_container_terminated = observed.get("local_container_terminated")
                    container_cleanup_verified = observed.get("container_cleanup_verified")
                    if local_container_terminated is not True or container_cleanup_verified is not True:
                        local_container_terminated = False
                        container_cleanup_verified = False
        except Exception:
            remote_stopped = False

        if not remote_stopped:
            raise ExternalDelegationConflictError(
                "remote_termination_unverifiable_quarantine_retained"
            )
        if local_execution_kind not in {"container", "provider_managed"}:
            raise ExternalDelegationConflictError(
                "local_termination_evidence_requirement_unavailable_quarantine_retained"
            )
        if local_execution_kind == "container" and not (
            local_container_terminated is True and container_cleanup_verified is True
        ):
            raise ExternalDelegationConflictError(
                "container_termination_or_cleanup_unverified_quarantine_retained"
            )

        receipt = TrustedReconciliationReceipt.issue(
            session_id=session.id,
            external_session_id=session.external_session_id,
            local_execution_kind=local_execution_kind,
            local_container_terminated=local_container_terminated,
            container_cleanup_verified=container_cleanup_verified,
            remote_execution_stopped=True,
            evidence_source=evidence_source,
        )
        return self.reconcile_quarantined_session(
            actor_id,
            session.id,
            resolution_note=resolution_note,
            confirmed=True,
            receipt=receipt,
            workspace_id=workspace_id,
        )

    # ---- Restart Recovery & Reconciliation ----

    def recover_after_restart(self) -> list[str]:
        """Reconcile in-flight and expired sessions on startup; never auto-resume."""
        now = _now()
        recovered_ids: list[str] = []
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                rows = connection.execute(
                    """SELECT * FROM external_agent_sessions
                       WHERE state IN ('submitting','running','waiting_for_provider','cancelling')
                           OR (state='authorized' AND authorization_expires_at IS NOT NULL AND authorization_expires_at <= ?)""",
                    (now,),
                ).fetchall()
                for row in rows:
                    sid = row["id"]
                    state = row["state"]
                    if state in {"submitting", "running", "waiting_for_provider", "cancelling"}:
                        new_state = "quarantined"
                        reason = "backend_restart_with_unverified_remote_termination"
                    else:
                        new_state = "interrupted"
                        reason = "backend_restart_or_expired_authorization"
                    connection.execute(
                        "UPDATE external_agent_sessions SET state=?, updated_at=? WHERE id=?",
                        (new_state, now, sid),
                    )
                    self._append_event(
                        connection, sid, row["workspace_id"], row["principal_id"],
                        f"delegation.recovered_{new_state}", {"previous_state": state, "reason": reason},
                    )
                    recovered_ids.append(sid)
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        return recovered_ids

    # ---- Queries & Conversational Proposal ----

    def get_session(
        self, actor_id: str, session_id: str, *, workspace_id: str | None = None
    ) -> DurableExternalSession:
        with self.db._connection() as connection:
            return self._require_session(connection, actor_id, session_id, workspace_id=workspace_id)

    def list_sessions(
        self,
        actor_id: str,
        workspace_id: str,
        *,
        project_id: str | None = None,
        limit: int = 50,
    ) -> tuple[DurableExternalSession, ...]:
        self.db.require_access(actor_id, workspace_id, Permission.READ)
        is_manager = self.db.check_access(actor_id, workspace_id, Permission.MANAGE_WORKSPACE)
        sql = "SELECT * FROM external_agent_sessions WHERE workspace_id=?"
        params: list[Any] = [workspace_id]
        if not is_manager:
            sql += " AND principal_id=?"
            params.append(actor_id)
        if project_id is not None:
            sql += " AND project_id=?"
            params.append(project_id)
        sql += " ORDER BY updated_at DESC, id LIMIT ?"
        params.append(limit)
        with self.db._connection() as connection:
            rows = connection.execute(sql, params).fetchall()
        return tuple(self._from_row(r) for r in rows)

    def propose_next_delegation(
        self,
        actor_id: str,
        workspace_id: str,
        project_id: str,
        *,
        preferred_provider: str | None = None,
        local_only: bool = False,
    ) -> dict[str, Any]:
        """Conversational helper: recommend the next eligible task and provider (proposal only)."""
        overview = self.projects.get_project_overview(actor_id, project_id, workspace_id=workspace_id)
        completed_keys = {
            t["task_key"] for t in overview["tasks"] if t["status"] == "completed" and t["verified"]
        }
        eligible = [
            t for t in overview["tasks"]
            if t["status"] in {"todo", "in_progress"}
            and all(dep in completed_keys for dep in t["depends_on"])
        ]
        if not eligible:
            return {
                "proposal_only": True,
                "eligible_task": None,
                "provider_recommendation": None,
                "message": "No eligible pending tasks found (all tasks are completed, blocked, or waiting on dependencies).",
            }
        next_task = eligible[0]
        rec = self.registry.recommend_provider(
            task_type="analysis",
            preferred_provider=preferred_provider,
            local_only=local_only,
            allow_billable=False,
        )
        return {
            "proposal_only": True,
            "requires_explicit_authorization": True,
            "project_id": project_id,
            "eligible_task": {
                "task_key": next_task["task_key"],
                "title": next_task["title"],
                "task_revision": next_task["task_revision"],
                "acceptance_criteria": next_task["acceptance_criteria"],
            },
            "provider_recommendation": rec,
            "message": f"Recommended next task {next_task['task_key']}: {next_task['title']}. Explicit owner authorization is required before delegation.",
        }
