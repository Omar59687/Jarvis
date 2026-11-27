"""Fail-closed supervisor contracts for bounded Python engineering.

Only :class:`FakeExecutionBackend` is runnable. Docker configuration is an
explicit proposal; the backend refuses calls until independent containment
acceptance has been recorded by a trusted deployment process.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import hashlib
import json
import re
import time
from threading import Event, Lock
from typing import Protocol

from .coding_agents import AgentTaskInput
from .python_engineering import LocalPythonEngineeringAdapter


class EngineeringRuntimeError(RuntimeError):
    """A fixed, non-sensitive engineering runtime failure."""


class PythonCommand(str, Enum):
    COMPILE = "python_compile"
    UNITTEST = "python_unittest"


@dataclass(frozen=True)
class PythonCommandRequest:
    command: PythonCommand
    arguments: tuple[str, ...] = ()


@dataclass(frozen=True)
class ResourceLimits:
    wall_seconds: int = 120
    cpu_seconds: int = 60
    memory_bytes: int = 512 * 1024 * 1024
    process_count: int = 32
    writable_bytes: int = 64 * 1024 * 1024
    output_bytes: int = 256 * 1024

    def validate(self) -> None:
        if (type(self.wall_seconds) is not int or not 1 <= self.wall_seconds <= 600
                or type(self.cpu_seconds) is not int or not 1 <= self.cpu_seconds <= 300
                or type(self.memory_bytes) is not int or not 32 * 1024 * 1024 <= self.memory_bytes <= 2 * 1024**3
                or type(self.process_count) is not int or not 1 <= self.process_count <= 128
                or type(self.writable_bytes) is not int or not 1024 <= self.writable_bytes <= 512 * 1024**2
                or type(self.output_bytes) is not int or not 1024 <= self.output_bytes <= 1024**2):
            raise ValueError("execution_limits_invalid")


def validate_command(request: PythonCommandRequest) -> PythonCommandRequest:
    if type(request) is not PythonCommandRequest or not isinstance(request.command, PythonCommand):
        raise EngineeringRuntimeError("command_invalid")
    args = request.arguments
    if type(args) is not tuple or len(args) > 4 or any(type(a) is not str or len(a) > 160 for a in args):
        raise EngineeringRuntimeError("command_arguments_invalid")
    if request.command is PythonCommand.COMPILE:
        if len(args) != 1 or not _safe_repo_path(args[0]) or not args[0].endswith(".py"):
            raise EngineeringRuntimeError("command_arguments_invalid")
    elif request.command is PythonCommand.UNITTEST:
        if len(args) > 1 or (args and not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", args[0])):
            raise EngineeringRuntimeError("command_arguments_invalid")
    return request


def _safe_repo_path(path: str) -> bool:
    return (bool(path) and "\\" not in path and not path.startswith("/")
            and all(part not in {"", ".", ".."} for part in path.split("/"))
            and not any(ord(ch) < 32 for ch in path) and ":" not in path)


@dataclass(frozen=True)
class ExecutionResult:
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    simulated: bool = True
    cancelled: bool = False


class ExecutionBackend(Protocol):
    def execute(self, task: AgentTaskInput, request: PythonCommandRequest,
                limits: ResourceLimits, cancelled: Event) -> ExecutionResult: ...


class FakeExecutionBackend:
    """Deterministic response fixture; it does not invoke Python or a process."""
    def __init__(self, *results: ExecutionResult) -> None:
        self.results = list(results)
        self.calls: list[PythonCommandRequest] = []

    def execute(self, task: AgentTaskInput, request: PythonCommandRequest,
                limits: ResourceLimits, cancelled: Event) -> ExecutionResult:
        validate_command(request)
        limits.validate()
        self.calls.append(request)
        if cancelled.is_set():
            return ExecutionResult(130, cancelled=True)
        return self.results.pop(0) if self.results else ExecutionResult(0)


class RestrictedDockerBackend:
    """Fail-closed Docker adapter placeholder; never starts Docker itself."""
    def __init__(self, image: str, *, containment_accepted: bool = False) -> None:
        if not isinstance(image, str) or not re.fullmatch(r"[A-Za-z0-9._/-]+@sha256:[0-9a-f]{64}", image):
            raise ValueError("container_image_must_be_digest_pinned")
        self.image = image
        self.containment_accepted = containment_accepted

    def execute(self, task: AgentTaskInput, request: PythonCommandRequest,
                limits: ResourceLimits, cancelled: Event) -> ExecutionResult:
        validate_command(request)
        limits.validate()
        # No command construction is enabled until there is independent evidence
        # for all host, network, process-tree, and artifact boundary invariants.
        if not self.containment_accepted:
            raise EngineeringRuntimeError("real_execution_disabled_containment_unaccepted")
        raise EngineeringRuntimeError("docker_backend_not_implemented")


@dataclass(frozen=True)
class ExecutionAuthorization:
    task_id: str
    principal_id: str
    workspace_id: str
    repository_id: str
    base_commit: str
    manifest_sha256: str
    commands: tuple[PythonCommandRequest, ...]
    expires_monotonic: float
    authorization_sha256: str


def authorize_execution(*, confirmed: bool, task_id: str, principal_id: str,
                        task: AgentTaskInput, manifest_sha256: str,
                        commands: tuple[PythonCommandRequest, ...],
                        expires_monotonic: float) -> ExecutionAuthorization:
    """Create a plan-bound authorization only after a trusted host confirmation."""
    if confirmed is not True or not all(isinstance(x, str) and x for x in (task_id, principal_id)):
        raise EngineeringRuntimeError("trusted_confirmation_required")
    expected_manifest = hashlib.sha256(json.dumps(
        task.capability_manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if task_id != task.task_id or manifest_sha256 != expected_manifest:
        raise EngineeringRuntimeError("authorization_snapshot_mismatch")
    if (task.capability_manifest.get("execution_enabled") is not True
            or task.capability_manifest.get("process_execution_enabled") is not True):
        raise EngineeringRuntimeError("execution_capability_not_granted")
    if not re.fullmatch(r"[0-9a-f]{64}", manifest_sha256) or type(commands) is not tuple or not commands:
        raise EngineeringRuntimeError("authorization_invalid")
    for command in commands:
        validate_command(command)
    if len(commands) > 8:
        raise EngineeringRuntimeError("command_budget_exceeded")
    if (type(expires_monotonic) not in (float, int)
            or not time.monotonic() < expires_monotonic <= time.monotonic() + 600):
        raise EngineeringRuntimeError("authorization_invalid")
    digest = _authorization_digest(task_id, principal_id, task.workspace_id,
                                   task.repository_id, task.base_commit,
                                   manifest_sha256, commands, float(expires_monotonic))
    return ExecutionAuthorization(task_id, principal_id, task.workspace_id, task.repository_id,
                                  task.base_commit, manifest_sha256, commands,
                                  float(expires_monotonic), digest)


def _authorization_digest(task_id: str, principal_id: str, workspace_id: str,
                           repository_id: str, base_commit: str, manifest_sha256: str,
                           commands: tuple[PythonCommandRequest, ...], expires: float) -> str:
    payload = {"task": task_id, "principal": principal_id, "workspace": workspace_id,
               "repository": repository_id, "base": base_commit,
               "manifest": manifest_sha256,
               "commands": [[c.command.value, *c.arguments] for c in commands],
               "expires": expires}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class ArtifactEntry:
    path: str
    content: bytes
    kind: str = "file"


def validate_artifacts(entries: tuple[ArtifactEntry, ...], *, allowed_paths: set[str],
                       max_files: int, max_file_bytes: int, max_total_bytes: int) -> tuple[ArtifactEntry, ...]:
    """Validate untrusted exported file records before presenting a proposal."""
    if type(entries) is not tuple or len(entries) > max_files:
        raise EngineeringRuntimeError("artifact_count_limit")
    seen: set[str] = set()
    total = 0
    for item in entries:
        if type(item) is not ArtifactEntry or item.kind != "file" or not _safe_repo_path(item.path):
            raise EngineeringRuntimeError("artifact_path_invalid")
        folded = item.path.casefold()
        if item.path not in allowed_paths or folded in seen:
            raise EngineeringRuntimeError("artifact_path_unapproved_or_collision")
        seen.add(folded)
        if type(item.content) is not bytes or len(item.content) > max_file_bytes or b"\x00" in item.content:
            raise EngineeringRuntimeError("artifact_content_invalid")
        try:
            item.content.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise EngineeringRuntimeError("artifact_content_invalid") from None
        total += len(item.content)
        if total > max_total_bytes:
            raise EngineeringRuntimeError("artifact_size_limit")
    return entries


class EngineeringSupervisor:
    """Bounded fake-verifiable plan/command/repair loop; real backend is opt-in gated."""
    def __init__(self, model: LocalPythonEngineeringAdapter, backend: ExecutionBackend,
                 *, max_repairs: int = 2, limits: ResourceLimits | None = None) -> None:
        if type(max_repairs) is not int or not 0 <= max_repairs <= 3:
            raise ValueError("repair_budget_invalid")
        self.model, self.backend, self.max_repairs = model, backend, max_repairs
        self.limits = limits or ResourceLimits()
        self.limits.validate()
        self._consumed_authorizations: set[str] = set()
        self._authorization_lock = Lock()

    def run(self, task: AgentTaskInput, authorization: ExecutionAuthorization,
            cancelled: Event, permission_check) -> tuple[ExecutionResult, ...]:
        if (authorization.task_id != task.task_id or authorization.workspace_id != task.workspace_id
                or authorization.repository_id != task.repository_id
                or authorization.base_commit != task.base_commit
                or authorization.manifest_sha256 != hashlib.sha256(json.dumps(
                    task.capability_manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()):
            raise EngineeringRuntimeError("authorization_snapshot_mismatch")
        if time.monotonic() >= authorization.expires_monotonic:
            raise EngineeringRuntimeError("authorization_expired")
        if (not authorization.commands or len(authorization.commands) > 8
                or any(validate_command(command) != command for command in authorization.commands)
                or authorization.authorization_sha256 != _authorization_digest(
                    authorization.task_id, authorization.principal_id,
                    authorization.workspace_id, authorization.repository_id,
                    authorization.base_commit, authorization.manifest_sha256,
                    authorization.commands, authorization.expires_monotonic)):
            raise EngineeringRuntimeError("authorization_invalid")
        with self._authorization_lock:
            if authorization.authorization_sha256 in self._consumed_authorizations:
                raise EngineeringRuntimeError("authorization_replayed")
            self._consumed_authorizations.add(authorization.authorization_sha256)
        results: list[ExecutionResult] = []
        attempts = 0
        for command in authorization.commands:
            while True:
                if cancelled.is_set() or not permission_check(authorization):
                    raise EngineeringRuntimeError("task_cancelled_or_permission_revoked")
                result = self.backend.execute(task, command, self.limits, cancelled)
                results.append(result)
                if result.cancelled or result.exit_code == 0:
                    break
                if attempts >= self.max_repairs:
                    break
                failure = (result.stdout + "\n" + result.stderr)[:3000]
                self.model.analyze_failure(task, failure, cancelled)
                attempts += 1
                # Code generation must return to the proposal/review flow. The
                # supervisor never auto-applies a repair or silently reruns it.
                break
        return tuple(results)


__all__ = ["ArtifactEntry", "EngineeringRuntimeError", "EngineeringSupervisor",
           "ExecutionAuthorization", "ExecutionResult", "FakeExecutionBackend",
           "PythonCommand", "PythonCommandRequest", "ResourceLimits",
           "RestrictedDockerBackend", "authorize_execution", "validate_artifacts",
           "validate_command"]
