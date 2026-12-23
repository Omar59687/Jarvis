"""M13-F external coding-agent delegation executor and bounded multi-agent coordinator.

Bridges WorkflowSupervisor (M13-B) with ExternalDelegationService (M12-B) while
preserving every Jarvis security invariant:
- Live external delegation is default-off and fails closed (`blocked_gated`,
  `external_delegation_disabled`) unless explicitly enabled on
  ExternalDelegationService (or strictly opted-in to a non-live
  MockExternalAgentAdapter for offline contract verification via
  `allow_mock_adapter=True`).
- Mutating execution (`isolated_implementation`) remains disabled unless
  `external_delegation.live_mutating_enabled` is explicitly True.
- Every external agent output enters strictly as untrusted `agent_report`
  evidence with `task_completed=False` and `trusted_verification_required=True`.
- Canonical repositories are never mutated by external agents.
- Local model `parallel=1` serialization is never relaxed by external session
  concurrency (bounded strictly to 1..4 independent read-only/advisory sessions).
- Cooperative cancellation propagates to `cancel_session(...)` and preserves
  honest quarantine semantics.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import math
from pathlib import Path
import re
import threading
from typing import Any, Callable, Mapping, Sequence

from .developer import RepositoryError, _safe_relative
from .external_agents import MockExternalAgentAdapter
from .external_delegation import (
    DurableExternalSession,
    ExternalDelegationConflictError,
    ExternalDelegationDisabledError,
    ExternalDelegationError,
    ExternalDelegationService,
)
from .intent_routing import IntentCatalog, IntentRoutingError, MAX_INTENT_GOAL_CHARS
from .storage import AccessDenied, Database, Permission
from .t3_code_adapter import ExternalProviderRegistry
from .workflow_supervisor import (
    ExecutorRegistry,
    LogicalAgentScheduler,
    StepExecutionContext,
    StepOutcome,
)

STEP_KIND_EXTERNAL_DELEGATION = "external_delegation"
GATE_CODE_DISABLED = "external_delegation_disabled"
MAX_COORDINATED_CONCURRENCY = 4
MIN_COORDINATED_CONCURRENCY = 1
MAX_REPORT_SUMMARY_CHARS = 1_000
MAX_REPORT_ARTIFACTS = 25
MAX_BUDGET_CALLS = 50

_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_TASK_KEY_RE = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")
_SAFE_IDENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,119}\Z")
_SAFE_KEY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_FORBIDDEN_DISCLOSURE_PREFIXES = ("eval/holdouts/", ".git/", ".env")

_ALLOWED_STEP_ARG_KEYS = frozenset({
    "goal",
    "provider_id",
    "project_id",
    "task_key",
    "model",
    "execution_mode",
    "allowed_paths",
    "timeout_seconds",
    "idempotency_key",
    "max_context_chars",
    "allow_billable",
    "t3_mode",
    "workflow_name",
    "expected_task_revision",
    "max_external_calls",
})

ArtifactProvider = Callable[
    [DurableExternalSession],
    tuple[Sequence[dict[str, Any]], Path | None],
]


class ExternalBudgetExceededError(ExternalDelegationError):
    """Raised when a workflow exhausts its external delegation call or cost budget."""


@dataclass(frozen=True)
class WorkflowExternalBudget:
    """Per-workflow bounded external delegation call and cost caps."""

    max_calls: int = 4
    max_cost_usd: float = 0.0

    def validate(self) -> None:
        if type(self.max_calls) is not int or not 1 <= self.max_calls <= MAX_BUDGET_CALLS:
            raise ValueError(f"max_calls must be an int between 1 and {MAX_BUDGET_CALLS}")
        if (
            isinstance(self.max_cost_usd, bool)
            or not isinstance(self.max_cost_usd, (int, float))
            or not math.isfinite(self.max_cost_usd)
            or self.max_cost_usd < 0.0
        ):
            raise ValueError("max_cost_usd must be a finite non-negative number")


@dataclass
class _BudgetUsage:
    budget: WorkflowExternalBudget
    calls_used: int = 0
    cost_usd_used: float = 0.0
    unknown_cost_calls: int = 0


class WorkflowBudgetLedger:
    """Thread-safe per-(workspace_id, workflow_run_id) external call/cost ledger."""

    def __init__(self, default_budget: WorkflowExternalBudget | None = None) -> None:
        self._default_budget = default_budget or WorkflowExternalBudget()
        self._default_budget.validate()
        self._lock = threading.Lock()
        self._entries: dict[tuple[str, str], _BudgetUsage] = {}

    def configure(
        self,
        workflow_run_id: str,
        workspace_id: str,
        budget: WorkflowExternalBudget,
    ) -> None:
        budget.validate()
        key = (workspace_id, workflow_run_id)
        with self._lock:
            existing = self._entries.get(key)
            if existing is None:
                self._entries[key] = _BudgetUsage(budget=budget)
            else:
                existing.budget = budget

    def reserve(
        self,
        workflow_run_id: str,
        workspace_id: str,
        *,
        estimated_cost_usd: float | None = None,
        billable: bool = False,
        allow_billable: bool = False,
        override_budget: WorkflowExternalBudget | None = None,
    ) -> dict[str, object]:
        if override_budget is not None:
            override_budget.validate()
        if estimated_cost_usd is not None:
            if (
                isinstance(estimated_cost_usd, bool)
                or not isinstance(estimated_cost_usd, (int, float))
                or not math.isfinite(estimated_cost_usd)
                or estimated_cost_usd < 0.0
            ):
                raise ExternalDelegationError("estimated_cost_usd must be finite and non-negative")
        key = (workspace_id, workflow_run_id)
        with self._lock:
            usage = self._entries.get(key)
            if usage is None:
                if override_budget is not None:
                    initial_budget = WorkflowExternalBudget(
                        max_calls=min(self._default_budget.max_calls, override_budget.max_calls),
                        max_cost_usd=min(self._default_budget.max_cost_usd, override_budget.max_cost_usd),
                    )
                else:
                    initial_budget = self._default_budget
                usage = _BudgetUsage(budget=initial_budget)
                self._entries[key] = usage
            elif override_budget is not None:
                usage.budget = WorkflowExternalBudget(
                    max_calls=min(usage.budget.max_calls, override_budget.max_calls),
                    max_cost_usd=min(usage.budget.max_cost_usd, override_budget.max_cost_usd),
                )

            cap = usage.budget
            if usage.calls_used >= cap.max_calls:
                raise ExternalBudgetExceededError("external_call_budget_exceeded")
            if billable and estimated_cost_usd is None and not allow_billable:
                raise ExternalBudgetExceededError("billable_unknown_cost_requires_approval")
            if estimated_cost_usd is not None:
                if usage.cost_usd_used + float(estimated_cost_usd) > cap.max_cost_usd:
                    raise ExternalBudgetExceededError("external_cost_budget_exceeded")

            usage.calls_used += 1
            if estimated_cost_usd is not None:
                usage.cost_usd_used += float(estimated_cost_usd)
            elif billable:
                usage.unknown_cost_calls += 1
            return {
                "calls_used": usage.calls_used,
                "max_calls": cap.max_calls,
                "cost_usd_used": usage.cost_usd_used,
                "max_cost_usd": cap.max_cost_usd,
                "unknown_cost_calls": usage.unknown_cost_calls,
            }

    def snapshot(self, workflow_run_id: str, workspace_id: str) -> dict[str, object]:
        key = (workspace_id, workflow_run_id)
        with self._lock:
            usage = self._entries.get(key)
            if usage is None:
                cap = self._default_budget
                return {
                    "calls_used": 0,
                    "max_calls": cap.max_calls,
                    "cost_usd_used": 0.0,
                    "max_cost_usd": cap.max_cost_usd,
                    "unknown_cost_calls": 0,
                }
            cap = usage.budget
            return {
                "calls_used": usage.calls_used,
                "max_calls": cap.max_calls,
                "cost_usd_used": usage.cost_usd_used,
                "max_cost_usd": cap.max_cost_usd,
                "unknown_cost_calls": usage.unknown_cost_calls,
            }


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_canonical(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def compute_delegation_approval_sha256(
    session: DurableExternalSession,
    *,
    allow_billable: bool = False,
) -> str:
    """Compute a deterministic digest binding approval to contract, disclosure, budget, and billable flag."""
    payload = {
        "session_id": session.id,
        "workspace_id": session.workspace_id,
        "principal_id": session.principal_id,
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
        "allow_billable": bool(allow_billable),
    }
    return _sha256_canonical(payload)


def _is_verified_mock_provider(
    service: ExternalDelegationService,
    provider_name: str,
) -> bool:
    """Return True strictly when provider is a non-live MockExternalAgentAdapter."""
    try:
        descriptor = service.registry.get_descriptor(provider_name)
        adapter = service.registry.get_adapter(provider_name)
    except KeyError:
        return False
    return (
        descriptor.is_live is False
        and isinstance(adapter, MockExternalAgentAdapter)
        and adapter.is_live is False
    )


def _check_delegation_gate(
    service: ExternalDelegationService | None,
    provider_name: str | None,
    *,
    allow_mock_adapter: bool,
) -> tuple[bool, bool]:
    """Check fail-closed gate.

    Returns `(allowed, using_mock_opt_in)`.
    Never allows a live adapter when `service.live_external_agents_enabled` is False.
    """
    if service is None:
        return False, False
    if service.live_external_agents_enabled is True:
        return True, False
    if not allow_mock_adapter or not provider_name:
        return False, False
    if _is_verified_mock_provider(service, provider_name):
        return True, True
    return False, False


def _scoped_mock_service(
    service: ExternalDelegationService,
    provider_name: str,
) -> ExternalDelegationService:
    """Build an ephemeral read-only service wrapper containing ONLY one verified mock adapter.

    Never mutates the caller's `service.live_external_agents_enabled` or
    `service.live_mutating_enabled`, and cannot access any other provider.
    """
    if not _is_verified_mock_provider(service, provider_name):
        raise ExternalDelegationDisabledError(GATE_CODE_DISABLED)
    descriptor = service.registry.get_descriptor(provider_name)
    adapter = service.registry.get_adapter(provider_name)
    isolated_registry = ExternalProviderRegistry()
    isolated_registry.register(descriptor, adapter=adapter)
    return ExternalDelegationService(
        service.db,
        projects=service.projects,
        repositories=service.repositories,
        registry=isolated_registry,
        live_external_agents_enabled=True,
        live_mutating_enabled=False,
        max_concurrent_sessions=service.max_concurrent_sessions,
    )


def _bound_artifacts(artifacts: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in list(artifacts)[:MAX_REPORT_ARTIFACTS]:
        if not isinstance(item, Mapping):
            continue
        out.append({
            "kind": str(item.get("kind") or "report")[:40],
            "relative_path": str(item.get("relative_path") or "")[:240],
            "content_sha256": str(item.get("content_sha256") or "")[:64],
            "size_bytes": int(item.get("size_bytes") or 0),
        })
    return out


def _untrusted_result_envelope(
    *,
    session: DurableExternalSession | None,
    approval_sha256: str | None = None,
    error_code: str | None = None,
    report_summary: str = "",
    artifacts_validated: bool = False,
    artifact_validation_status: str = "none_returned",
    mock_adapter_used: bool = False,
    is_live: bool = False,
    extra: Mapping[str, object] | None = None,
) -> dict[str, object]:
    bounded_summary = str(report_summary or "")[:MAX_REPORT_SUMMARY_CHARS]
    result: dict[str, object] = {
        "provenance": "agent_report",
        "untrusted": True,
        "task_completed": False,
        "trusted_verification_required": True,
        "canonical_repository_modified": False,
        "session_id": session.id if session is not None else None,
        "external_session_id": session.external_session_id if session is not None else None,
        "session_state": session.state if session is not None else None,
        "cancellation_state": session.cancellation_state if session is not None else None,
        "verification_state": session.verification_state if session is not None else "unverified",
        "provider_name": session.provider_name if session is not None else None,
        "execution_mode": session.execution_mode if session is not None else None,
        "contract_sha256": session.contract_sha256 if session is not None else None,
        "approval_sha256": approval_sha256,
        "report_summary": bounded_summary,
        "artifacts": _bound_artifacts(session.artifacts) if session is not None else [],
        "artifacts_validated": artifacts_validated,
        "artifact_validation_status": artifact_validation_status,
        "is_live": is_live,
        "mock_adapter_used": mock_adapter_used,
        "summary": f"[UNTRUSTED AGENT REPORT] {bounded_summary}" if bounded_summary else "[UNTRUSTED AGENT REPORT]",
    }
    if error_code is not None:
        result["error_code"] = error_code
    if extra:
        for k, v in extra.items():
            if k not in {
                "provenance",
                "untrusted",
                "task_completed",
                "trusted_verification_required",
                "canonical_repository_modified",
            }:
                result[k] = v
    return result


def _parse_int_arg(raw: Any, *, minimum: int, maximum: int) -> int:
    if not isinstance(raw, str) or not raw.strip().isdigit():
        raise IntentRoutingError("arguments_invalid")
    val = int(raw.strip())
    if not minimum <= val <= maximum:
        raise IntentRoutingError("arguments_invalid")
    return val


def _parse_allowed_paths_str(raw: str) -> list[str]:
    if not raw.strip():
        return []
    out: list[str] = []
    for part in raw.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        try:
            safe = _safe_relative(cleaned)
        except (RepositoryError, ValueError):
            raise IntentRoutingError("arguments_invalid") from None
        if any(safe.startswith(prefix) for prefix in _FORBIDDEN_DISCLOSURE_PREFIXES):
            raise IntentRoutingError("resource_not_authorized")
        if safe not in out:
            out.append(safe)
    return out


def _map_delegation_exception(exc: BaseException) -> str:
    if isinstance(exc, ExternalBudgetExceededError):
        return str(exc) or "external_budget_exceeded"
    if isinstance(exc, ExternalDelegationDisabledError):
        return GATE_CODE_DISABLED
    if isinstance(exc, AccessDenied):
        msg = str(exc)
        if msg in {
            "provider_not_enabled_by_owner_policy",
            "provider_policy_revoked",
            "explicit_billable_usage_approval_required",
            "authorization_expired",
            "authorization_digest_mismatch",
            "external_session_unavailable",
        }:
            return msg
        if msg.startswith(("forbidden_", "artifact_outside_", "secret_material_", "symlink_")):
            return msg[:96]
        return "permission_revoked"
    if isinstance(exc, ExternalDelegationConflictError):
        return str(exc)[:96] or "external_delegation_conflict"
    if isinstance(exc, ExternalDelegationError):
        return str(exc)[:96] or "external_delegation_invalid"
    return "external_delegation_failed"


def _cancel_session_quietly(
    service: ExternalDelegationService,
    actor_id: str,
    session_id: str,
    workspace_id: str,
    *,
    reason: str,
) -> DurableExternalSession | None:
    try:
        return service.cancel_session(
            actor_id, session_id, reason=reason, workspace_id=workspace_id
        )
    except Exception:
        return None


def _start_with_cancel_propagation(
    *,
    control_service: ExternalDelegationService,
    dispatch_service: ExternalDelegationService,
    actor_id: str,
    workspace_id: str,
    session_id: str,
    cancel_event: threading.Event,
) -> tuple[DurableExternalSession, bool]:
    """Run `start_session` while cooperatively propagating `cancel_event` to `cancel_session`."""
    done_event = threading.Event()
    cancel_triggered = threading.Event()

    def _watch_cancel() -> None:
        while not done_event.is_set():
            if cancel_event.wait(timeout=0.05):
                if not done_event.is_set():
                    cancel_triggered.set()
                    _cancel_session_quietly(
                        control_service,
                        actor_id,
                        session_id,
                        workspace_id,
                        reason="workflow_cancelled_in_flight",
                    )
                return

    watcher = threading.Thread(target=_watch_cancel, daemon=True)
    watcher.start()
    try:
        started = dispatch_service.start_session(
            actor_id, session_id, workspace_id=workspace_id
        )
    finally:
        done_event.set()
        watcher.join(timeout=2.0)

    if cancel_event.is_set() or cancel_triggered.is_set():
        cancelled = _cancel_session_quietly(
            control_service,
            actor_id,
            session_id,
            workspace_id,
            reason="workflow_cancelled",
        )
        return (cancelled or started), True
    return started, False


def _validate_session_artifacts(
    service: ExternalDelegationService,
    actor_id: str,
    workspace_id: str,
    session: DurableExternalSession,
    *,
    artifact_root: Path | None = None,
    artifact_provider: ArtifactProvider | None = None,
    explicit_candidates: Sequence[dict[str, Any]] | None = None,
) -> tuple[DurableExternalSession, bool, str]:
    """Validate candidate deliverables via ExternalDelegationService.validate_and_record_artifacts."""
    candidates: Sequence[dict[str, Any]] | None = explicit_candidates
    effective_root = artifact_root

    if candidates is None and artifact_provider is not None:
        provided_items, provided_root = artifact_provider(session)
        candidates = provided_items
        if provided_root is not None:
            effective_root = provided_root

    if candidates is None:
        result_artifacts = (session.result or {}).get("artifacts") if isinstance(session.result, Mapping) else None
        if isinstance(result_artifacts, list) and result_artifacts:
            candidates = result_artifacts

    if not candidates:
        return session, True, "none_returned"

    has_inline_content = all(
        isinstance(item, Mapping) and isinstance(item.get("content"), str)
        for item in candidates
    )
    if effective_root is None and not has_inline_content:
        return session, False, "metadata_only_unverified"

    validated = service.validate_and_record_artifacts(
        actor_id,
        session.id,
        candidates,
        artifact_root=effective_root,
        workspace_id=workspace_id,
    )
    return validated, True, "validated"


@dataclass(frozen=True)
class CoordinatedSessionRequest:
    """One independent read-only/advisory external session scheduled by MultiAgentCoordinator."""

    session_id: str
    provider_name: str
    expected_contract_sha256: str | None = None
    execution_mode: str = "read_only_analysis"
    allow_billable: bool = False
    estimated_cost_usd: float | None = None
    artifact_candidates: tuple[dict[str, Any], ...] = ()
    artifact_root: Path | None = None


@dataclass(frozen=True)
class CoordinatedSessionResult:
    """Bounded, untrusted result of one coordinated read-only/advisory external session."""

    session_id: str
    status: str  # "succeeded" | "failed" | "cancelled" | "blocked_gated"
    error_code: str | None = None
    session_state: str | None = None
    cancellation_state: str | None = None
    verification_state: str = "unverified"
    provenance: str = "agent_report"
    untrusted: bool = True
    task_completed: bool = False
    trusted_verification_required: bool = True
    canonical_repository_modified: bool = False
    report_summary: str = ""
    artifacts: tuple[dict[str, Any], ...] = ()
    artifacts_validated: bool = False
    artifact_validation_status: str = "none_returned"
    mock_adapter_used: bool = False
    metadata: dict[str, object] = field(default_factory=dict)


class MultiAgentCoordinator:
    """Lightweight bounded coordinator for independent read-only/advisory external sessions.

    Enforces:
    - External concurrency cap strictly in [1, 4], clamped to the underlying
      ExternalDelegationService cap.
    - Local model `parallel=1` serialization is never relaxed (never acquires
      multiple local inference slots; `local_model_parallelism == 1`).
    - Per-workflow external call and cost budgets via `WorkflowBudgetLedger`.
    - Read-only/advisory mode only (rejects mutating sessions fail-closed).
    - Cooperative cancellation and quarantine reconciliation delegation.
    """

    def __init__(
        self,
        external_delegation: ExternalDelegationService,
        *,
        max_concurrent_sessions: int = 1,
        local_scheduler: LogicalAgentScheduler | None = None,
        allow_mock_adapter: bool = False,
        default_max_calls_per_workflow: int = 4,
        default_max_cost_usd_per_workflow: float = 0.0,
    ) -> None:
        if (
            type(max_concurrent_sessions) is not int
            or not MIN_COORDINATED_CONCURRENCY <= max_concurrent_sessions <= MAX_COORDINATED_CONCURRENCY
        ):
            raise ValueError(
                f"max_concurrent_sessions must be an int between "
                f"{MIN_COORDINATED_CONCURRENCY} and {MAX_COORDINATED_CONCURRENCY}"
            )
        default_budget = WorkflowExternalBudget(
            max_calls=default_max_calls_per_workflow,
            max_cost_usd=default_max_cost_usd_per_workflow,
        )
        default_budget.validate()
        self._external_delegation = external_delegation
        self.max_concurrent_sessions = max_concurrent_sessions
        self.effective_max_concurrency = min(
            max_concurrent_sessions,
            external_delegation.max_concurrent_sessions,
        )
        self.local_scheduler = local_scheduler
        self._allow_mock_adapter = bool(allow_mock_adapter)
        self.budget_ledger = WorkflowBudgetLedger(default_budget)
        self._slots = threading.BoundedSemaphore(self.effective_max_concurrency)
        self._metrics_lock = threading.Lock()
        self._active_in_flight = 0
        self._peak_in_flight = 0

    @property
    def local_model_parallelism(self) -> int:
        """Local model inference remains strictly serialized (parallel=1)."""
        return 1

    @property
    def active_in_flight(self) -> int:
        with self._metrics_lock:
            return self._active_in_flight

    @property
    def peak_in_flight(self) -> int:
        with self._metrics_lock:
            return self._peak_in_flight

    def configure_workflow_budget(
        self,
        workflow_run_id: str,
        workspace_id: str,
        budget: WorkflowExternalBudget,
    ) -> None:
        self.budget_ledger.configure(workflow_run_id, workspace_id, budget)

    def budget_snapshot(self, workflow_run_id: str, workspace_id: str) -> dict[str, object]:
        return self.budget_ledger.snapshot(workflow_run_id, workspace_id)

    def _run_one(
        self,
        *,
        actor_id: str,
        workspace_id: str,
        workflow_run_id: str,
        req: CoordinatedSessionRequest,
        cancel_event: threading.Event,
        budget: WorkflowExternalBudget | None,
        authorize_missing: bool,
    ) -> CoordinatedSessionResult:
        if req.execution_mode != "read_only_analysis":
            return CoordinatedSessionResult(
                session_id=req.session_id,
                status="blocked_gated",
                error_code="only_read_only_advisory_sessions_allowed",
            )

        allowed, using_mock = _check_delegation_gate(
            self._external_delegation,
            req.provider_name,
            allow_mock_adapter=self._allow_mock_adapter,
        )
        if not allowed:
            return CoordinatedSessionResult(
                session_id=req.session_id,
                status="blocked_gated",
                error_code=GATE_CODE_DISABLED,
            )

        if cancel_event.is_set():
            cancelled = _cancel_session_quietly(
                self._external_delegation,
                actor_id,
                req.session_id,
                workspace_id,
                reason="coordinator_cancelled_before_start",
            )
            return CoordinatedSessionResult(
                session_id=req.session_id,
                status="cancelled",
                error_code="task_cancelled",
                session_state=cancelled.state if cancelled else None,
                cancellation_state=cancelled.cancellation_state if cancelled else None,
                mock_adapter_used=using_mock,
            )

        self._slots.acquire()
        with self._metrics_lock:
            self._active_in_flight += 1
            if self._active_in_flight > self._peak_in_flight:
                self._peak_in_flight = self._active_in_flight
        try:
            if cancel_event.is_set():
                cancelled = _cancel_session_quietly(
                    self._external_delegation,
                    actor_id,
                    req.session_id,
                    workspace_id,
                    reason="coordinator_cancelled_before_start",
                )
                return CoordinatedSessionResult(
                    session_id=req.session_id,
                    status="cancelled",
                    error_code="task_cancelled",
                    session_state=cancelled.state if cancelled else None,
                    cancellation_state=cancelled.cancellation_state if cancelled else None,
                    mock_adapter_used=using_mock,
                )

            try:
                self._external_delegation.db.require_access(
                    actor_id, workspace_id, Permission.WRITE
                )
            except AccessDenied:
                return CoordinatedSessionResult(
                    session_id=req.session_id,
                    status="failed",
                    error_code="permission_revoked",
                    mock_adapter_used=using_mock,
                )

            try:
                session = self._external_delegation.get_session(
                    actor_id, req.session_id, workspace_id=workspace_id
                )
            except Exception as exc:
                return CoordinatedSessionResult(
                    session_id=req.session_id,
                    status="failed",
                    error_code=_map_delegation_exception(exc),
                    mock_adapter_used=using_mock,
                )

            if session.provider_name.lower() != req.provider_name.strip().lower():
                return CoordinatedSessionResult(
                    session_id=req.session_id,
                    status="failed",
                    error_code="provider_mismatch",
                    session_state=session.state,
                    mock_adapter_used=using_mock,
                )

            if session.execution_mode != "read_only_analysis":
                return CoordinatedSessionResult(
                    session_id=req.session_id,
                    status="blocked_gated",
                    error_code="only_read_only_advisory_sessions_allowed",
                    session_state=session.state,
                    mock_adapter_used=using_mock,
                )

            billable = bool(session.disclosure.get("billable"))
            try:
                self.budget_ledger.reserve(
                    workflow_run_id,
                    workspace_id,
                    estimated_cost_usd=req.estimated_cost_usd,
                    billable=billable,
                    allow_billable=req.allow_billable,
                    override_budget=budget,
                )
            except ExternalBudgetExceededError as exc:
                return CoordinatedSessionResult(
                    session_id=req.session_id,
                    status="failed",
                    error_code=str(exc),
                    session_state=session.state,
                    mock_adapter_used=using_mock,
                )

            if session.state == "pending_approval":
                if not authorize_missing or not req.expected_contract_sha256:
                    return CoordinatedSessionResult(
                        session_id=req.session_id,
                        status="failed",
                        error_code="session_authorization_required",
                        session_state=session.state,
                        mock_adapter_used=using_mock,
                    )
                try:
                    session = self._external_delegation.authorize_delegation(
                        actor_id,
                        session.id,
                        expected_contract_sha256=req.expected_contract_sha256,
                        confirmed=True,
                        allow_billable_confirmed=req.allow_billable,
                        workspace_id=workspace_id,
                    )
                except Exception as exc:
                    return CoordinatedSessionResult(
                        session_id=req.session_id,
                        status="failed",
                        error_code=_map_delegation_exception(exc),
                        session_state=session.state,
                        mock_adapter_used=using_mock,
                    )

            dispatch_svc = (
                _scoped_mock_service(self._external_delegation, session.provider_name)
                if using_mock
                else self._external_delegation
            )

            try:
                started, was_cancelled = _start_with_cancel_propagation(
                    control_service=self._external_delegation,
                    dispatch_service=dispatch_svc,
                    actor_id=actor_id,
                    workspace_id=workspace_id,
                    session_id=session.id,
                    cancel_event=cancel_event,
                )
            except Exception as exc:
                return CoordinatedSessionResult(
                    session_id=req.session_id,
                    status="failed",
                    error_code=_map_delegation_exception(exc),
                    session_state=session.state,
                    mock_adapter_used=using_mock,
                )

            if was_cancelled:
                return CoordinatedSessionResult(
                    session_id=req.session_id,
                    status="cancelled",
                    error_code="task_cancelled",
                    session_state=started.state,
                    cancellation_state=started.cancellation_state,
                    verification_state=started.verification_state,
                    mock_adapter_used=using_mock,
                )

            if started.state != "awaiting_verification":
                err = (
                    str((started.failure or {}).get("code") or started.state)
                    if started.state != "running"
                    else "external_session_incomplete"
                )
                return CoordinatedSessionResult(
                    session_id=req.session_id,
                    status="failed",
                    error_code=err[:96],
                    session_state=started.state,
                    cancellation_state=started.cancellation_state,
                    verification_state=started.verification_state,
                    mock_adapter_used=using_mock,
                )

            try:
                final_session, artifacts_ok, artifact_status = _validate_session_artifacts(
                    self._external_delegation,
                    actor_id,
                    workspace_id,
                    started,
                    artifact_root=req.artifact_root,
                    explicit_candidates=req.artifact_candidates or None,
                )
            except Exception as exc:
                return CoordinatedSessionResult(
                    session_id=req.session_id,
                    status="failed",
                    error_code=_map_delegation_exception(exc),
                    session_state=started.state,
                    cancellation_state=started.cancellation_state,
                    verification_state=started.verification_state,
                    mock_adapter_used=using_mock,
                )

            summary = str((final_session.result or {}).get("summary") or "")[:MAX_REPORT_SUMMARY_CHARS]
            return CoordinatedSessionResult(
                session_id=final_session.id,
                status="succeeded",
                session_state=final_session.state,
                cancellation_state=final_session.cancellation_state,
                verification_state=final_session.verification_state,
                report_summary=summary,
                artifacts=tuple(_bound_artifacts(final_session.artifacts)),
                artifacts_validated=artifacts_ok,
                artifact_validation_status=artifact_status,
                mock_adapter_used=using_mock,
            )
        finally:
            with self._metrics_lock:
                self._active_in_flight -= 1
            self._slots.release()

    def run_read_only_batch(
        self,
        actor_id: str,
        workspace_id: str,
        workflow_run_id: str,
        requests: Sequence[CoordinatedSessionRequest],
        *,
        cancel_event: threading.Event | None = None,
        budget: WorkflowExternalBudget | None = None,
        authorize_missing: bool = False,
    ) -> tuple[CoordinatedSessionResult, ...]:
        """Schedule independent read-only/advisory external sessions up to the cap (1..4)."""
        if not requests:
            return ()
        ev = cancel_event or threading.Event()
        if budget is not None:
            budget.validate()
            self.budget_ledger.configure(workflow_run_id, workspace_id, budget)

        # Fail closed upfront if any request asks for mutating execution.
        for req in requests:
            if req.execution_mode != "read_only_analysis":
                raise ExternalDelegationDisabledError("only_read_only_advisory_sessions_allowed")

        workers = min(self.effective_max_concurrency, len(requests))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(
                    self._run_one,
                    actor_id=actor_id,
                    workspace_id=workspace_id,
                    workflow_run_id=workflow_run_id,
                    req=req,
                    cancel_event=ev,
                    budget=budget,
                    authorize_missing=authorize_missing,
                )
                for req in requests
            ]
            return tuple(f.result() for f in futures)

    def cancel_sessions(
        self,
        actor_id: str,
        workspace_id: str,
        session_ids: Sequence[str],
        *,
        reason: str = "coordinator_cancelled",
    ) -> tuple[DurableExternalSession, ...]:
        """Cooperatively cancel sessions, preserving honest quarantine semantics."""
        results: list[DurableExternalSession] = []
        for sid in session_ids:
            results.append(
                self._external_delegation.cancel_session(
                    actor_id, sid, reason=reason, workspace_id=workspace_id
                )
            )
        return tuple(results)

    def verify_and_reconcile_quarantined_session(
        self,
        actor_id: str,
        session_id: str,
        *,
        resolution_note: str,
        confirmed: bool,
        workspace_id: str | None = None,
    ) -> DurableExternalSession:
        """Delegate active termination verification and quarantine reconciliation."""
        return self._external_delegation.verify_and_reconcile_quarantined_session(
            actor_id,
            session_id,
            resolution_note=resolution_note,
            confirmed=confirmed,
            workspace_id=workspace_id,
        )


class ExternalDelegationStepExecutor:
    """Approval-gated M13-F workflow step executor for external coding-agent delegation."""

    step_kind = STEP_KIND_EXTERNAL_DELEGATION
    idempotent = False
    requires_approval = True
    required_permission = Permission.WRITE

    def __init__(
        self,
        *,
        database: Database | None = None,
        external_delegation: ExternalDelegationService | None = None,
        coordinator: MultiAgentCoordinator | None = None,
        default_provider_id: str | None = None,
        allow_mock_adapter: bool = False,
        max_calls_per_workflow: int = 4,
        max_cost_usd_per_workflow: float = 0.0,
        artifact_root: Path | None = None,
        artifact_provider: ArtifactProvider | None = None,
    ) -> None:
        self._external_delegation = external_delegation
        self._database = database or (
            external_delegation.db if external_delegation is not None else None
        )
        self._coordinator = coordinator
        self._default_provider_id = default_provider_id
        self._allow_mock_adapter = bool(allow_mock_adapter)
        self._default_budget = WorkflowExternalBudget(
            max_calls=max_calls_per_workflow,
            max_cost_usd=max_cost_usd_per_workflow,
        )
        self._default_budget.validate()
        self._budget_ledger = (
            coordinator.budget_ledger
            if coordinator is not None
            else WorkflowBudgetLedger(self._default_budget)
        )
        self._artifact_root = Path(artifact_root) if artifact_root is not None else None
        self._artifact_provider = artifact_provider

    def _resolve_provider_id(
        self, arguments: Mapping[str, str]
    ) -> str | None:
        raw = arguments.get("provider_id") or self._default_provider_id
        if raw is None:
            return None
        cleaned = raw.strip()
        return cleaned or None

    def _check_gate(self, provider_id: str | None) -> tuple[bool, bool]:
        return _check_delegation_gate(
            self._external_delegation,
            provider_id,
            allow_mock_adapter=self._allow_mock_adapter,
        )

    @staticmethod
    def _extract_project_task_binding(
        context: StepExecutionContext,
    ) -> tuple[str | None, str | None, str | None]:
        project_id = context.arguments.get("project_id")
        task_key = context.arguments.get("task_key")
        expected_rev = context.arguments.get("expected_task_revision")
        if project_id and task_key:
            return project_id, task_key, expected_rev
        for prior_data in reversed(list(context.prior_results.values())):
            if not isinstance(prior_data, Mapping):
                continue
            binding = prior_data.get("binding")
            if isinstance(binding, Mapping):
                p_id = project_id or (binding.get("project_id") if isinstance(binding.get("project_id"), str) else None)
                t_key = task_key or (binding.get("task_key") if isinstance(binding.get("task_key"), str) else None)
                t_rev = expected_rev or (
                    binding.get("task_revision")
                    if isinstance(binding.get("task_revision"), str)
                    else None
                )
                if p_id and t_key:
                    return p_id, t_key, t_rev
            proj = prior_data.get("project")
            if not project_id and isinstance(proj, Mapping) and isinstance(proj.get("id"), str):
                project_id = proj["id"]
        return project_id, task_key, expected_rev

    def validate_arguments(
        self, arguments: Mapping[str, Any], catalog: IntentCatalog
    ) -> dict[str, str]:
        if not isinstance(arguments, Mapping) or not set(arguments) <= _ALLOWED_STEP_ARG_KEYS:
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

        if "provider_id" in arguments:
            pid = arguments["provider_id"]
            if not isinstance(pid, str) or not _SAFE_IDENT_RE.fullmatch(pid.strip()):
                raise IntentRoutingError("arguments_invalid")
            cleaned["provider_id"] = pid.strip()

        if "project_id" in arguments:
            proj_id = arguments["project_id"]
            if not isinstance(proj_id, str) or proj_id not in catalog.projects:
                raise IntentRoutingError("resource_not_authorized")
            if proj_id in catalog.ambiguous_projects:
                raise IntentRoutingError("resource_ambiguous")
            cleaned["project_id"] = proj_id

        if "task_key" in arguments:
            if "project_id" not in cleaned:
                raise IntentRoutingError("arguments_invalid")
            tkey = arguments["task_key"]
            if not isinstance(tkey, str) or not _TASK_KEY_RE.fullmatch(tkey):
                raise IntentRoutingError("arguments_invalid")
            cleaned["task_key"] = tkey

        if "expected_task_revision" in arguments:
            if "project_id" not in cleaned or "task_key" not in cleaned:
                raise IntentRoutingError("arguments_invalid")
            rev = arguments["expected_task_revision"]
            if not isinstance(rev, str) or not _SHA256_RE.fullmatch(rev):
                raise IntentRoutingError("arguments_invalid")
            cleaned["expected_task_revision"] = rev

        if "model" in arguments:
            model = arguments["model"]
            if (
                not isinstance(model, str)
                or not model.strip()
                or model.strip().startswith("-")
                or not _SAFE_IDENT_RE.fullmatch(model.strip())
            ):
                raise IntentRoutingError("arguments_invalid")
            cleaned["model"] = model.strip()

        if "execution_mode" in arguments:
            mode = arguments["execution_mode"]
            if mode not in {"read_only_analysis", "isolated_implementation"}:
                raise IntentRoutingError("arguments_invalid")
            cleaned["execution_mode"] = mode

        if "allowed_paths" in arguments:
            raw_paths = arguments["allowed_paths"]
            if not isinstance(raw_paths, str) or "\x00" in raw_paths:
                raise IntentRoutingError("arguments_invalid")
            normalized = _parse_allowed_paths_str(raw_paths)
            cleaned["allowed_paths"] = ",".join(normalized)

        if "timeout_seconds" in arguments:
            ts = _parse_int_arg(arguments["timeout_seconds"], minimum=10, maximum=3600)
            cleaned["timeout_seconds"] = str(ts)

        if "max_context_chars" in arguments:
            mcc = _parse_int_arg(arguments["max_context_chars"], minimum=256, maximum=20_000)
            cleaned["max_context_chars"] = str(mcc)

        if "max_external_calls" in arguments:
            mec = _parse_int_arg(arguments["max_external_calls"], minimum=1, maximum=MAX_BUDGET_CALLS)
            cleaned["max_external_calls"] = str(mec)

        if "idempotency_key" in arguments:
            ikey = arguments["idempotency_key"]
            if not isinstance(ikey, str) or not _SAFE_KEY_RE.fullmatch(ikey.strip()):
                raise IntentRoutingError("arguments_invalid")
            cleaned["idempotency_key"] = ikey.strip()

        if "allow_billable" in arguments:
            ab = arguments["allow_billable"]
            if ab not in {"true", "false"}:
                raise IntentRoutingError("arguments_invalid")
            cleaned["allow_billable"] = ab

        if "t3_mode" in arguments:
            t3m = arguments["t3_mode"]
            if t3m not in {"thread", "workflow"}:
                raise IntentRoutingError("arguments_invalid")
            cleaned["t3_mode"] = t3m

        if "workflow_name" in arguments:
            wfn = arguments["workflow_name"]
            if not isinstance(wfn, str) or not _SAFE_IDENT_RE.fullmatch(wfn.strip()):
                raise IntentRoutingError("arguments_invalid")
            cleaned["workflow_name"] = wfn.strip()

        return cleaned

    def execute(self, context: StepExecutionContext) -> StepOutcome:
        provider_id = self._resolve_provider_id(context.arguments)
        allowed, using_mock = self._check_gate(provider_id)
        if not allowed:
            return StepOutcome(
                status="blocked_gated",
                error_code=GATE_CODE_DISABLED,
                result=_untrusted_result_envelope(
                    session=None,
                    error_code=GATE_CODE_DISABLED,
                ),
            )

        assert self._external_delegation is not None
        svc = self._external_delegation
        if self._database is None:
            return StepOutcome(status="failed", error_code="database_unavailable")

        # 1. Re-verify workspace/principal WRITE permission.
        try:
            self._database.require_access(context.actor_id, context.workspace_id, Permission.WRITE)
        except AccessDenied:
            return StepOutcome(status="failed", error_code="permission_revoked")

        if context.cancel_event.is_set():
            return StepOutcome(status="failed", error_code="task_cancelled")

        # 2. Validate provider_id against registry.
        if not provider_id:
            return StepOutcome(status="failed", error_code="provider_required")
        try:
            svc.registry.get_descriptor(provider_id)
        except KeyError:
            return StepOutcome(status="failed", error_code="provider_not_found")

        # 3. Enforce mutating execution gate strictly.
        execution_mode = context.arguments.get("execution_mode", "read_only_analysis")
        if execution_mode == "isolated_implementation" and not svc.live_mutating_enabled:
            return StepOutcome(
                status="blocked_gated",
                error_code="live_mutating_execution_disabled_without_verified_sandbox",
            )

        # 4. Validate project/task binding.
        project_id, task_key, expected_rev = self._extract_project_task_binding(context)
        if not project_id or not task_key:
            return StepOutcome(status="failed", error_code="project_task_binding_required")

        if expected_rev is not None:
            try:
                tasks = svc.projects.list_tasks(
                    context.actor_id, project_id, workspace_id=context.workspace_id
                )
            except Exception as exc:
                return StepOutcome(status="failed", error_code=_map_delegation_exception(exc))
            task_obj = next((t for t in tasks if t.task_key == task_key), None)
            if task_obj is None or task_obj.current_task_revision() != expected_rev:
                return StepOutcome(status="failed", error_code="stale_task_revision")

        # 5. Pre-check per-workflow call budget before creating a proposal.
        step_max_calls = (
            int(context.arguments["max_external_calls"])
            if "max_external_calls" in context.arguments
            else self._default_budget.max_calls
        )
        snap = self._budget_ledger.snapshot(context.run_id, context.workspace_id)
        if int(snap["calls_used"]) >= min(int(snap["max_calls"]), step_max_calls):
            return StepOutcome(status="failed", error_code="external_call_budget_exceeded")

        # 6. Prepare durable external delegation proposal.
        allowed_paths = (
            _parse_allowed_paths_str(context.arguments["allowed_paths"])
            if context.arguments.get("allowed_paths")
            else None
        )
        timeout_seconds = int(context.arguments.get("timeout_seconds", "300"))
        max_context_chars = int(context.arguments.get("max_context_chars", "6000"))
        idem_key = context.arguments.get("idempotency_key") or f"wf-{context.run_id[:24]}-{context.step_id[:24]}"
        try:
            session = svc.prepare_delegation(
                context.actor_id,
                context.workspace_id,
                project_id,
                task_key,
                provider_id,
                idempotency_key=idem_key,
                model=context.arguments.get("model"),
                execution_mode=execution_mode,
                allowed_paths=allowed_paths,
                timeout_seconds=timeout_seconds,
                max_context_chars=max_context_chars,
                t3_mode=context.arguments.get("t3_mode", "thread"),
                workflow_name=context.arguments.get("workflow_name"),
            )
        except Exception as exc:
            return StepOutcome(status="failed", error_code=_map_delegation_exception(exc))

        allow_billable = context.arguments.get("allow_billable") == "true"
        approval_sha = compute_delegation_approval_sha256(
            session, allow_billable=allow_billable
        )
        return StepOutcome(
            status="awaiting_approval",
            personal_action_id=session.id,
            linked_entity_id=session.id,
            approval_sha256=approval_sha,
            result={
                "summary": (
                    f"Awaiting explicit approval to delegate task {session.task_key} "
                    f"to provider '{session.provider_name}' ({session.execution_mode})."
                ),
                "session_id": session.id,
                "provider_name": session.provider_name,
                "model": session.model,
                "execution_mode": session.execution_mode,
                "project_id": session.project_id,
                "task_key": session.task_key,
                "task_revision": session.task_revision,
                "repository_id": session.repository_id,
                "base_commit": session.base_commit,
                "contract_sha256": session.contract_sha256,
                "approval_sha256": approval_sha,
                "disclosure": session.disclosure,
                "budget": session.budget,
                "billable": bool(session.disclosure.get("billable")),
                "allow_billable": allow_billable,
                "mock_adapter_used": using_mock,
                "is_live": not using_mock,
                "provenance": "agent_report",
                "untrusted": True,
                "task_completed": False,
                "trusted_verification_required": True,
                "canonical_repository_modified": False,
            },
        )

    def apply_approval(
        self,
        context: StepExecutionContext,
        *,
        action_id: str,
        sha256: str,
    ) -> StepOutcome:
        if self._external_delegation is None or self._database is None:
            return StepOutcome(
                status="blocked_gated",
                error_code=GATE_CODE_DISABLED,
            )
        svc = self._external_delegation

        # 1. Re-verify current WRITE permission.
        try:
            self._database.require_access(context.actor_id, context.workspace_id, Permission.WRITE)
        except AccessDenied:
            return StepOutcome(status="failed", error_code="permission_revoked")

        if not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256):
            return StepOutcome(status="failed", error_code="approval_digest_mismatch")

        # 2. Load persisted session scoped to workspace and principal.
        try:
            session = svc.get_session(
                context.actor_id, action_id, workspace_id=context.workspace_id
            )
        except Exception as exc:
            return StepOutcome(status="failed", error_code=_map_delegation_exception(exc))

        # 3. Re-verify fail-closed gate against the session's actual provider!
        allowed, using_mock = self._check_gate(session.provider_name)
        if not allowed:
            return StepOutcome(
                status="blocked_gated",
                error_code=GATE_CODE_DISABLED,
                linked_entity_id=session.id,
            )

        if session.execution_mode == "isolated_implementation" and not svc.live_mutating_enabled:
            return StepOutcome(
                status="blocked_gated",
                error_code="live_mutating_execution_disabled_without_verified_sandbox",
                linked_entity_id=session.id,
            )

        # 4. Verify approval digest matches current contract/disclosure/budget/allow_billable.
        allow_billable = context.arguments.get("allow_billable") == "true"
        expected_sha = compute_delegation_approval_sha256(
            session, allow_billable=allow_billable
        )
        if not hmac.compare_digest(expected_sha, sha256):
            return StepOutcome(
                status="failed",
                error_code="approval_digest_mismatch",
                linked_entity_id=session.id,
            )

        # 5. Propagate cancellation if already set prior to authorization.
        if context.cancel_event.is_set():
            cancelled = _cancel_session_quietly(
                svc,
                context.actor_id,
                session.id,
                context.workspace_id,
                reason="workflow_cancelled_before_authorize",
            )
            return StepOutcome(
                status="failed",
                error_code="task_cancelled",
                linked_entity_id=session.id,
                result=_untrusted_result_envelope(
                    session=cancelled or session,
                    approval_sha256=sha256,
                    error_code="task_cancelled",
                    mock_adapter_used=using_mock,
                    is_live=not using_mock,
                ),
            )

        # 6. Reserve per-workflow external call/cost budget before authorizing & starting.
        billable = bool(session.disclosure.get("billable"))
        override_budget: WorkflowExternalBudget | None = None
        if "max_external_calls" in context.arguments:
            override_budget = WorkflowExternalBudget(
                max_calls=int(context.arguments["max_external_calls"]),
                max_cost_usd=self._default_budget.max_cost_usd,
            )
        try:
            budget_used = self._budget_ledger.reserve(
                context.run_id,
                context.workspace_id,
                estimated_cost_usd=session.disclosure.get("estimated_cost_usd"),
                billable=billable,
                allow_billable=allow_billable,
                override_budget=override_budget,
            )
        except ExternalBudgetExceededError as exc:
            return StepOutcome(
                status="failed",
                error_code=str(exc),
                linked_entity_id=session.id,
                result=_untrusted_result_envelope(
                    session=session,
                    approval_sha256=sha256,
                    error_code=str(exc),
                    mock_adapter_used=using_mock,
                    is_live=not using_mock,
                ),
            )

        # 7. Authorize exact contract digest.
        try:
            authorized = svc.authorize_delegation(
                context.actor_id,
                session.id,
                expected_contract_sha256=session.contract_sha256,
                confirmed=True,
                allow_billable_confirmed=allow_billable,
                workspace_id=context.workspace_id,
            )
        except Exception as exc:
            return StepOutcome(
                status="failed",
                error_code=_map_delegation_exception(exc),
                linked_entity_id=session.id,
            )

        # 8. Re-check cancellation and WRITE permission immediately before dispatch.
        if context.cancel_event.is_set():
            cancelled = _cancel_session_quietly(
                svc,
                context.actor_id,
                authorized.id,
                context.workspace_id,
                reason="workflow_cancelled_before_start",
            )
            return StepOutcome(
                status="failed",
                error_code="task_cancelled",
                linked_entity_id=authorized.id,
                result=_untrusted_result_envelope(
                    session=cancelled or authorized,
                    approval_sha256=sha256,
                    error_code="task_cancelled",
                    mock_adapter_used=using_mock,
                    is_live=not using_mock,
                    extra={"budget_usage": budget_used},
                ),
            )
        try:
            self._database.require_access(context.actor_id, context.workspace_id, Permission.WRITE)
        except AccessDenied:
            _cancel_session_quietly(
                svc,
                context.actor_id,
                authorized.id,
                context.workspace_id,
                reason="permission_revoked",
            )
            return StepOutcome(
                status="failed",
                error_code="permission_revoked",
                linked_entity_id=authorized.id,
            )

        # 9. Start session (never mutating the caller's live_external_agents_enabled flag).
        dispatch_svc = (
            _scoped_mock_service(svc, authorized.provider_name)
            if using_mock
            else svc
        )
        try:
            started, was_cancelled = _start_with_cancel_propagation(
                control_service=svc,
                dispatch_service=dispatch_svc,
                actor_id=context.actor_id,
                workspace_id=context.workspace_id,
                session_id=authorized.id,
                cancel_event=context.cancel_event,
            )
        except Exception as exc:
            return StepOutcome(
                status="failed",
                error_code=_map_delegation_exception(exc),
                linked_entity_id=authorized.id,
                result=_untrusted_result_envelope(
                    session=authorized,
                    approval_sha256=sha256,
                    error_code=_map_delegation_exception(exc),
                    mock_adapter_used=using_mock,
                    is_live=not using_mock,
                    extra={"budget_usage": budget_used},
                ),
            )

        if was_cancelled:
            return StepOutcome(
                status="failed",
                error_code="task_cancelled",
                linked_entity_id=started.id,
                result=_untrusted_result_envelope(
                    session=started,
                    approval_sha256=sha256,
                    error_code="task_cancelled",
                    mock_adapter_used=using_mock,
                    is_live=not using_mock,
                    extra={"budget_usage": budget_used},
                ),
            )

        if started.state != "awaiting_verification":
            err_code = (
                str((started.failure or {}).get("code") or started.state)[:96]
                if started.state != "running"
                else "external_session_incomplete"
            )
            return StepOutcome(
                status="failed",
                error_code=err_code,
                linked_entity_id=started.id,
                result=_untrusted_result_envelope(
                    session=started,
                    approval_sha256=sha256,
                    error_code=err_code,
                    mock_adapter_used=using_mock,
                    is_live=not using_mock,
                    extra={"budget_usage": budget_used},
                ),
            )

        # 10. Validate returned deliverables before reporting untrusted agent_report output.
        try:
            final_session, artifacts_ok, artifact_status = _validate_session_artifacts(
                svc,
                context.actor_id,
                context.workspace_id,
                started,
                artifact_root=self._artifact_root,
                artifact_provider=self._artifact_provider,
            )
        except Exception as exc:
            err_code = _map_delegation_exception(exc)
            return StepOutcome(
                status="failed",
                error_code=err_code,
                linked_entity_id=started.id,
                result=_untrusted_result_envelope(
                    session=started,
                    approval_sha256=sha256,
                    error_code=err_code,
                    mock_adapter_used=using_mock,
                    is_live=not using_mock,
                    extra={"budget_usage": budget_used},
                ),
            )

        report_summary = str((final_session.result or {}).get("summary") or "")
        return StepOutcome(
            status="succeeded",
            linked_entity_id=final_session.id,
            result=_untrusted_result_envelope(
                session=final_session,
                approval_sha256=sha256,
                report_summary=report_summary,
                artifacts_validated=artifacts_ok,
                artifact_validation_status=artifact_status,
                mock_adapter_used=using_mock,
                is_live=not using_mock,
                extra={"budget_usage": budget_used},
            ),
        )


def register_m13f_executors(
    registry: ExecutorRegistry,
    *,
    external_delegation: ExternalDelegationService | None,
    database: Database | None = None,
    coordinator: MultiAgentCoordinator | None = None,
    default_provider_id: str | None = None,
    allow_mock_adapter: bool = False,
    max_calls_per_workflow: int = 4,
    max_cost_usd_per_workflow: float = 0.0,
    artifact_root: Path | None = None,
    artifact_provider: ArtifactProvider | None = None,
) -> ExternalDelegationStepExecutor:
    """Register the M13-F ExternalDelegationStepExecutor on an ExecutorRegistry."""
    executor = ExternalDelegationStepExecutor(
        database=database,
        external_delegation=external_delegation,
        coordinator=coordinator,
        default_provider_id=default_provider_id,
        allow_mock_adapter=allow_mock_adapter,
        max_calls_per_workflow=max_calls_per_workflow,
        max_cost_usd_per_workflow=max_cost_usd_per_workflow,
        artifact_root=artifact_root,
        artifact_provider=artifact_provider,
    )
    registry.register(executor)
    return executor


__all__ = [
    "ArtifactProvider",
    "CoordinatedSessionRequest",
    "CoordinatedSessionResult",
    "ExternalBudgetExceededError",
    "ExternalDelegationStepExecutor",
    "GATE_CODE_DISABLED",
    "MAX_COORDINATED_CONCURRENCY",
    "MIN_COORDINATED_CONCURRENCY",
    "MultiAgentCoordinator",
    "STEP_KIND_EXTERNAL_DELEGATION",
    "WorkflowBudgetLedger",
    "WorkflowExternalBudget",
    "compute_delegation_approval_sha256",
    "register_m13f_executors",
]
