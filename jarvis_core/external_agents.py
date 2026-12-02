"""External coding-agent orchestration contracts and deterministic mock adapter.

Extends Jarvis's existing CodingCapability and AgentAdapter boundaries to support
future controlled integration with local models (Qwen, Bonsai) and external coding
agents (T3 Code, Codex, Gemini-compatible agents, OpenCode, and future providers).

M12-A defines contracts and deterministic mock-adapter tests only; no live external
agent adapter is executed or enabled in this package.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
import re
from typing import Any, Protocol, runtime_checkable
from uuid import uuid4

from .coding_agents import CodingAuthorizationDenied, CodingCapability, GRANTABLE_CODING_CAPABILITIES

_COMMIT_SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class ExternalAgentProviderKind(str, Enum):
    LOCAL_QWEN = "local_qwen"
    LOCAL_BONSAI = "local_bonsai"
    T3_CODE = "t3_code"
    CODEX = "codex"
    GEMINI_COMPATIBLE = "gemini_compatible"
    OPENCODE = "opencode"
    OTHER = "other"


class ExternalAgentSessionState(str, Enum):
    CREATED = "created"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


@dataclass(frozen=True)
class ExternalAgentBudget:
    timeout_seconds: int = 300
    max_tokens: int = 16384
    max_steps: int = 20
    max_files: int = 20
    max_diff_bytes: int = 512 * 1024
    max_cost_usd: float = 0.0

    def validate(self) -> None:
        if type(self.timeout_seconds) is not int or not 1 <= self.timeout_seconds <= 7200:
            raise ValueError("timeout_seconds must be between 1 and 7200")
        if type(self.max_tokens) is not int or not 256 <= self.max_tokens <= 1_000_000:
            raise ValueError("max_tokens must be between 256 and 1,000,000")
        if type(self.max_steps) is not int or not 1 <= self.max_steps <= 200:
            raise ValueError("max_steps must be between 1 and 200")
        if type(self.max_files) is not int or not 1 <= self.max_files <= 100:
            raise ValueError("max_files must be between 1 and 100")
        if type(self.max_diff_bytes) is not int or not 1024 <= self.max_diff_bytes <= 5 * 1024 * 1024:
            raise ValueError("max_diff_bytes out of bounds")
        if not isinstance(self.max_cost_usd, (int, float)) or self.max_cost_usd < 0:
            raise ValueError("max_cost_usd must be non-negative")


@dataclass(frozen=True)
class ExternalAgentTaskContract:
    task_id: str
    project_id: str
    workspace_id: str
    repository_id: str
    base_commit: str
    objective: str
    project_context: dict[str, Any]
    allowed_operations: tuple[CodingCapability, ...]
    expected_deliverables: tuple[str, ...]
    acceptance_criteria: tuple[str, ...]
    budget: ExternalAgentBudget = field(default_factory=ExternalAgentBudget)
    metadata: dict[str, str] = field(default_factory=dict)

    def validate(self, *, allow_non_grantable: bool = False) -> None:
        for label, val in (
            ("task_id", self.task_id),
            ("project_id", self.project_id),
            ("workspace_id", self.workspace_id),
            ("repository_id", self.repository_id),
            ("objective", self.objective),
        ):
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"{label} must be a non-empty string")
        if not _COMMIT_SHA_RE.match(self.base_commit):
            raise ValueError("base_commit must be a 40- or 64-character hex commit SHA")
        if not isinstance(self.project_context, dict):
            raise ValueError("project_context must be a dict")
        if not self.allowed_operations:
            raise ValueError("allowed_operations must contain at least one capability")
        for cap in self.allowed_operations:
            if not isinstance(cap, CodingCapability):
                raise ValueError(f"invalid capability: {cap!r}")
            if not allow_non_grantable and cap not in GRANTABLE_CODING_CAPABILITIES:
                raise CodingAuthorizationDenied(f"capability_unavailable_without_isolation:{cap.value}")
        if not self.expected_deliverables:
            raise ValueError("expected_deliverables must be non-empty")
        if not self.acceptance_criteria:
            raise ValueError("acceptance_criteria must be non-empty")
        self.budget.validate()

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "project_id": self.project_id,
            "workspace_id": self.workspace_id,
            "repository_id": self.repository_id,
            "base_commit": self.base_commit,
            "objective": self.objective,
            "project_context": self.project_context,
            "allowed_operations": [c.value for c in self.allowed_operations],
            "expected_deliverables": list(self.expected_deliverables),
            "acceptance_criteria": list(self.acceptance_criteria),
            "budget": asdict(self.budget),
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class ExternalAgentSession:
    session_id: str
    provider_kind: ExternalAgentProviderKind
    provider_name: str
    external_session_id: str
    task_id: str
    state: ExternalAgentSessionState
    is_live: bool
    created_at: str
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "provider_kind": self.provider_kind.value,
            "provider_name": self.provider_name,
            "external_session_id": self.external_session_id,
            "task_id": self.task_id,
            "state": self.state.value,
            "is_live": self.is_live,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class ExternalAgentProgressEvent:
    event_id: str
    session_id: str
    phase: str
    message: str
    percent: int
    timestamp: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ExternalAgentArtifact:
    kind: str  # "patch" | "document" | "report" | "test_log"
    relative_path: str
    content_sha256: str
    size_bytes: int
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ExternalAgentVerificationEvidence:
    kind: str
    command_or_check: str
    passed: bool
    summary: str
    recorded_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ExternalAgentFailure:
    code: str
    message: str
    retryable: bool = False
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ExternalAgentResult:
    session_id: str
    task_id: str
    provider_kind: ExternalAgentProviderKind
    is_live: bool
    status: ExternalAgentSessionState
    artifacts: tuple[ExternalAgentArtifact, ...] = ()
    verification_evidence: tuple[ExternalAgentVerificationEvidence, ...] = ()
    failure: ExternalAgentFailure | None = None
    summary: str = ""
    completed_at: str = field(default_factory=_utc_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "task_id": self.task_id,
            "provider_kind": self.provider_kind.value,
            "is_live": self.is_live,
            "status": self.status.value,
            "artifacts": [a.to_dict() for a in self.artifacts],
            "verification_evidence": [e.to_dict() for e in self.verification_evidence],
            "failure": self.failure.to_dict() if self.failure else None,
            "summary": self.summary,
            "completed_at": self.completed_at,
        }


@runtime_checkable
class ExternalAgentAdapter(Protocol):
    """Unified contract for local and external coding-agent providers."""

    provider_kind: ExternalAgentProviderKind
    provider_name: str
    is_live: bool

    def create_session(self, contract: ExternalAgentTaskContract) -> ExternalAgentSession: ...

    def submit_task(
        self, session_id: str, contract: ExternalAgentTaskContract
    ) -> ExternalAgentSession: ...

    def poll_progress(self, session_id: str) -> tuple[ExternalAgentProgressEvent, ...]: ...

    def get_result(self, session_id: str) -> ExternalAgentResult: ...

    def cancel_session(self, session_id: str, reason: str = "user_cancelled") -> ExternalAgentSession: ...


class ExternalAgentRegistry:
    """Registry that validates contracts and enforces capability boundaries."""

    def __init__(self) -> None:
        self._adapters: dict[str, ExternalAgentAdapter] = {}

    def register(self, adapter: ExternalAgentAdapter) -> None:
        key = adapter.provider_name.strip().lower()
        if not key:
            raise ValueError("adapter provider_name must be non-empty")
        self._adapters[key] = adapter

    def get(self, provider_name: str) -> ExternalAgentAdapter:
        key = provider_name.strip().lower()
        if key not in self._adapters:
            raise KeyError(f"unknown external agent adapter: {provider_name!r}")
        return self._adapters[key]

    def list_adapters(self) -> list[dict[str, Any]]:
        return [
            {
                "provider_name": adapter.provider_name,
                "provider_kind": adapter.provider_kind.value,
                "is_live": adapter.is_live,
            }
            for adapter in self._adapters.values()
        ]

    def dispatch(
        self, provider_name: str, contract: ExternalAgentTaskContract
    ) -> ExternalAgentSession:
        contract.validate(allow_non_grantable=False)
        adapter = self.get(provider_name)
        session = adapter.create_session(contract)
        return adapter.submit_task(session.session_id, contract)


class MockExternalAgentAdapter:
    """Deterministic offline mock adapter for contract verification only (is_live=False)."""

    is_live: bool = False

    def __init__(
        self,
        provider_kind: ExternalAgentProviderKind,
        provider_name: str,
        *,
        mode: str = "success",  # "success" | "failure" | "timeout"
        artifacts: tuple[ExternalAgentArtifact, ...] = (),
        verification_evidence: tuple[ExternalAgentVerificationEvidence, ...] = (),
    ) -> None:
        if mode not in {"success", "failure", "timeout"}:
            raise ValueError("mode must be 'success', 'failure', or 'timeout'")
        self.provider_kind = provider_kind
        self.provider_name = provider_name
        self.mode = mode
        self._default_artifacts = artifacts
        self._default_evidence = verification_evidence
        self._sessions: dict[str, ExternalAgentSession] = {}
        self._events: dict[str, list[ExternalAgentProgressEvent]] = {}
        self._results: dict[str, ExternalAgentResult] = {}

    def create_session(self, contract: ExternalAgentTaskContract) -> ExternalAgentSession:
        contract.validate(allow_non_grantable=False)
        now = _utc_now()
        session = ExternalAgentSession(
            session_id=uuid4().hex,
            provider_kind=self.provider_kind,
            provider_name=self.provider_name,
            external_session_id=f"mock-{self.provider_kind.value}-{uuid4().hex[:12]}",
            task_id=contract.task_id,
            state=ExternalAgentSessionState.CREATED,
            is_live=False,
            created_at=now,
            updated_at=now,
        )
        self._sessions[session.session_id] = session
        self._events[session.session_id] = [
            ExternalAgentProgressEvent(
                event_id=uuid4().hex,
                session_id=session.session_id,
                phase="created",
                message=f"Mock session created for {self.provider_name}",
                percent=0,
                timestamp=now,
            )
        ]
        return session

    def submit_task(
        self, session_id: str, contract: ExternalAgentTaskContract
    ) -> ExternalAgentSession:
        if session_id not in self._sessions:
            raise KeyError("unknown session_id")
        contract.validate(allow_non_grantable=False)
        current = self._sessions[session_id]
        if current.state == ExternalAgentSessionState.CANCELLED:
            return current
        now = _utc_now()
        if self.mode == "timeout":
            final_state = ExternalAgentSessionState.TIMED_OUT
            failure = ExternalAgentFailure(
                code="timeout",
                message=f"Mock timeout after {contract.budget.timeout_seconds}s budget",
                retryable=True,
            )
            result = ExternalAgentResult(
                session_id=session_id,
                task_id=contract.task_id,
                provider_kind=self.provider_kind,
                is_live=False,
                status=final_state,
                failure=failure,
                summary="Mock agent timed out.",
                completed_at=now,
            )
        elif self.mode == "failure":
            final_state = ExternalAgentSessionState.FAILED
            failure = ExternalAgentFailure(
                code="mock_execution_error",
                message="Deterministic mock failure",
                retryable=False,
            )
            result = ExternalAgentResult(
                session_id=session_id,
                task_id=contract.task_id,
                provider_kind=self.provider_kind,
                is_live=False,
                status=final_state,
                failure=failure,
                summary="Mock agent failed.",
                completed_at=now,
            )
        else:
            final_state = ExternalAgentSessionState.COMPLETED
            result = ExternalAgentResult(
                session_id=session_id,
                task_id=contract.task_id,
                provider_kind=self.provider_kind,
                is_live=False,
                status=final_state,
                artifacts=self._default_artifacts,
                verification_evidence=self._default_evidence,
                summary=f"Mock completion for {contract.objective[:80]}",
                completed_at=now,
            )

        updated = ExternalAgentSession(
            session_id=current.session_id,
            provider_kind=current.provider_kind,
            provider_name=current.provider_name,
            external_session_id=current.external_session_id,
            task_id=current.task_id,
            state=final_state,
            is_live=False,
            created_at=current.created_at,
            updated_at=now,
        )
        self._sessions[session_id] = updated
        self._events[session_id].append(
            ExternalAgentProgressEvent(
                event_id=uuid4().hex,
                session_id=session_id,
                phase=final_state.value,
                message=result.summary,
                percent=100 if final_state == ExternalAgentSessionState.COMPLETED else 50,
                timestamp=now,
            )
        )
        self._results[session_id] = result
        return updated

    def poll_progress(self, session_id: str) -> tuple[ExternalAgentProgressEvent, ...]:
        if session_id not in self._events:
            raise KeyError("unknown session_id")
        return tuple(self._events[session_id])

    def get_result(self, session_id: str) -> ExternalAgentResult:
        if session_id not in self._results:
            raise KeyError("result not available for session_id")
        return self._results[session_id]

    def cancel_session(self, session_id: str, reason: str = "user_cancelled") -> ExternalAgentSession:
        if session_id not in self._sessions:
            raise KeyError("unknown session_id")
        current = self._sessions[session_id]
        now = _utc_now()
        cancelled = ExternalAgentSession(
            session_id=current.session_id,
            provider_kind=current.provider_kind,
            provider_name=current.provider_name,
            external_session_id=current.external_session_id,
            task_id=current.task_id,
            state=ExternalAgentSessionState.CANCELLED,
            is_live=False,
            created_at=current.created_at,
            updated_at=now,
        )
        self._sessions[session_id] = cancelled
        self._events[session_id].append(
            ExternalAgentProgressEvent(
                event_id=uuid4().hex,
                session_id=session_id,
                phase="cancelled",
                message=f"Cancelled: {reason}",
                percent=0,
                timestamp=now,
            )
        )
        self._results[session_id] = ExternalAgentResult(
            session_id=session_id,
            task_id=current.task_id,
            provider_kind=self.provider_kind,
            is_live=False,
            status=ExternalAgentSessionState.CANCELLED,
            failure=ExternalAgentFailure(code="cancelled", message=reason, retryable=False),
            summary=f"Cancelled: {reason}",
            completed_at=now,
        )
        return cancelled
