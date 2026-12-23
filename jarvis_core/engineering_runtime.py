"""Fail-closed supervisor contracts for bounded Python engineering.

Only :class:`FakeExecutionBackend` is runnable. Docker configuration is an
explicit proposal; the backend refuses calls until independent containment
acceptance has been recorded by a trusted deployment process.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from enum import Enum
import hashlib
import inspect
import json
import os
import sqlite3
import re
import time
from threading import Event, Lock, Thread
from typing import Protocol

from .coding_agents import AgentTaskInput, IndexedSourceInput
from .python_engineering import EngineeringModelError, LocalPythonEngineeringAdapter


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
    tested_artifact_sha256: str | None = None
    resource_usage: dict[str, int] | None = None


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

    def apply_changes(self, task_id: str, changes) -> None:
        self.changes = tuple(changes)


class AuthorizationReplayStore:
    """SQLite-backed durable one-use authorization receipts."""
    def __init__(self, database_path: str) -> None:
        if not isinstance(database_path, str) or not database_path or database_path == ":memory:":
            raise ValueError("authorization_store_path_invalid")
        self.database_path = os.path.abspath(database_path)
        os.makedirs(os.path.dirname(self.database_path), exist_ok=True)
        connection = sqlite3.connect(self.database_path)
        try:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS consumed_authorizations ("
                "digest TEXT PRIMARY KEY, consumed_at REAL NOT NULL, expires_at REAL NOT NULL)"
            )
            connection.commit()
        finally:
            connection.close()

    def consume(self, digest: str, expires_monotonic: float) -> bool:
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            return False
        remaining = expires_monotonic - time.monotonic()
        if remaining <= 0:
            return False
        now = time.time()
        connection = sqlite3.connect(self.database_path, timeout=5)
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("DELETE FROM consumed_authorizations WHERE expires_at<=?", (now,))
            cursor = connection.execute(
                "INSERT OR IGNORE INTO consumed_authorizations(digest,consumed_at,expires_at) "
                "VALUES(?,?,?)", (digest, now, now + remaining),
            )
            connection.commit()
            return cursor.rowcount == 1
        finally:
            connection.close()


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
    source_snapshot_sha256: str
    resource_policy_sha256: str
    commands: tuple[PythonCommandRequest, ...]
    expires_monotonic: float
    authorization_sha256: str
    implement_before_test: bool = False


def authorize_execution(*, confirmed: bool, task_id: str, principal_id: str,
                        task: AgentTaskInput, manifest_sha256: str,
                        commands: tuple[PythonCommandRequest, ...],
                        expires_monotonic: float,
                        limits: ResourceLimits | None = None,
                        implement_before_test: bool = False) -> ExecutionAuthorization:
    """Bind trusted confirmation to task identity, exact source, commands and limits."""
    if confirmed is not True or not all(isinstance(x, str) and x for x in (task_id, principal_id)):
        raise EngineeringRuntimeError("trusted_confirmation_required")
    if type(implement_before_test) is not bool:
        raise EngineeringRuntimeError("authorization_invalid")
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
    limits = limits or ResourceLimits()
    limits.validate()
    source_digest = _source_snapshot_digest(task)
    policy_digest = _resource_policy_digest(limits)
    if (type(expires_monotonic) not in (float, int)
            or not time.monotonic() < expires_monotonic <= time.monotonic() + 600):
        raise EngineeringRuntimeError("authorization_invalid")
    digest = _authorization_digest(task_id, principal_id, task.workspace_id,
                                   task.repository_id, task.base_commit,
                                   manifest_sha256, source_digest, policy_digest,
                                   commands, float(expires_monotonic),
                                   implement_before_test=implement_before_test)
    return ExecutionAuthorization(task_id, principal_id, task.workspace_id, task.repository_id,
                                  task.base_commit, manifest_sha256, source_digest,
                                  policy_digest, commands,
                                  float(expires_monotonic), digest,
                                  implement_before_test=implement_before_test)


def _authorization_digest(task_id: str, principal_id: str, workspace_id: str,
                           repository_id: str, base_commit: str, manifest_sha256: str,
                           source_snapshot_sha256: str, resource_policy_sha256: str,
                           commands: tuple[PythonCommandRequest, ...], expires: float,
                           *, implement_before_test: bool = False) -> str:
    payload: dict[str, object] = {
        "task": task_id, "principal": principal_id, "workspace": workspace_id,
        "repository": repository_id, "base": base_commit,
        "manifest": manifest_sha256,
        "source_snapshot": source_snapshot_sha256,
        "resource_policy": resource_policy_sha256,
        "commands": [[c.command.value, *c.arguments] for c in commands],
        "expires": expires,
    }
    if implement_before_test:
        payload["implement_before_test"] = True
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _source_snapshot_digest(task: AgentTaskInput) -> str:
    if not isinstance(task, AgentTaskInput) or not (
        task.indexed_sources or task.verification_sources
    ):
        raise EngineeringRuntimeError("source_snapshot_missing")
    snapshot = []
    seen = set()
    for source in (*task.indexed_sources, *task.verification_sources):
        if (not _safe_repo_path(source.relative_path) or source.relative_path.casefold() in seen
                or not isinstance(source.content, str)):
            raise EngineeringRuntimeError("source_snapshot_invalid")
        encoded = source.content.encode("utf-8", errors="strict")
        digest = hashlib.sha256(encoded).hexdigest()
        if digest != source.content_sha256:
            raise EngineeringRuntimeError("source_snapshot_digest_mismatch")
        seen.add(source.relative_path.casefold())
        snapshot.append((source.relative_path, digest))
    snapshot_paths = {source.relative_path for source in task.indexed_sources}
    snapshot_fold = {p.casefold() for p in snapshot_paths}
    writable = task.writable_paths
    creatable = task.creatable_paths
    read_only = task.read_only_context_paths
    if type(creatable) is not tuple or len(creatable) > 50:
        raise EngineeringRuntimeError("creatable_scope_invalid")
    if type(read_only) is not tuple or len(read_only) > 50:
        raise EngineeringRuntimeError("read_only_scope_invalid")
    if writable is not None:
        if (type(writable) is not tuple or (not writable and not creatable) or len(writable) > 50
                or len({p.casefold() for p in writable}) != len(writable)
                or any(not _safe_repo_path(path) or path not in snapshot_paths for path in writable)):
            raise EngineeringRuntimeError("writable_scope_invalid")
    if creatable:
        if (len({p.casefold() for p in creatable}) != len(creatable)
                or any(not _safe_repo_path(path) or path.casefold() in snapshot_fold for path in creatable)):
            raise EngineeringRuntimeError("creatable_scope_invalid")
    if read_only:
        if (len({p.casefold() for p in read_only}) != len(read_only)
                or any(not _safe_repo_path(path) or path not in snapshot_paths for path in read_only)):
            raise EngineeringRuntimeError("read_only_scope_invalid")
    wr_fold = {p.casefold() for p in (writable or ())}
    cr_fold = {p.casefold() for p in creatable}
    ro_fold = {p.casefold() for p in read_only}
    if (wr_fold & cr_fold) or (wr_fold & ro_fold) or (cr_fold & ro_fold):
        raise EngineeringRuntimeError("scope_overlap")
    verification_paths = {source.relative_path for source in task.verification_sources}
    verif_fold = {p.casefold() for p in verification_paths}
    if (wr_fold & verif_fold) or (cr_fold & verif_fold):
        raise EngineeringRuntimeError("verification_asset_write_scope_rejected")
    payload: dict[str, object] = {
        "sources": sorted(snapshot),
        "writable_paths": sorted(writable) if writable is not None else None,
        "verification_paths": sorted(verification_paths),
    }
    if creatable:
        payload["creatable_paths"] = sorted(creatable)
    if read_only:
        payload["read_only_context_paths"] = sorted(read_only)
    canonical = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _protected_test_failure_summary(result: ExecutionResult) -> str:
    """Share bounded aggregate diagnostics without exposing hidden test details."""
    marker = re.findall(
        r"^JARVIS_TEST_RESULT:(\{[^\r\n]+\})\s*$",
        result.stdout + "\n" + result.stderr,
        re.M,
    )
    summary = "Protected verification suite failed."
    if len(marker) == 1:
        try:
            item = json.loads(marker[0])
            if (type(item) is dict and type(item.get("tests_run")) is int
                    and type(item.get("failures")) is int and type(item.get("errors")) is int):
                summary = (
                    "Protected verification suite failed: "
                    f"{item['tests_run']} tests, {item['failures']} failures, "
                    f"{item['errors']} errors."
                )
        except ValueError:
            pass
    return (
        f"{summary} Exit code {result.exit_code}. "
        "Test names, assertion values, and case details are withheld from model context."
    )


def _resource_policy_digest(limits: ResourceLimits) -> str:
    limits.validate()
    return hashlib.sha256(json.dumps(asdict(limits), sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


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
                 *, max_repairs: int = 2, limits: ResourceLimits | None = None,
                 replay_store: AuthorizationReplayStore | None = None) -> None:
        if type(max_repairs) is not int or not 0 <= max_repairs <= 3:
            raise ValueError("repair_budget_invalid")
        self.model, self.backend, self.max_repairs = model, backend, max_repairs
        self.limits = limits or ResourceLimits()
        self.limits.validate()
        self._consumed_authorizations: set[str] = set()
        self._replay_store = replay_store
        self._authorization_lock = Lock()

    @staticmethod
    def _permission_monitor(authorization: ExecutionAuthorization, cancelled: Event,
                           permission_check):
        stop = Event()

        def monitor() -> None:
            while not stop.wait(0.1):
                try:
                    if permission_check(authorization) is not True:
                        cancelled.set()
                        return
                except Exception:
                    cancelled.set()
                    return

        worker = Thread(target=monitor, name="jarvis-engineering-permission-watch", daemon=True)
        worker.start()
        return stop, worker

    def run(self, task: AgentTaskInput, authorization: ExecutionAuthorization,
            cancelled: Event, permission_check,
            progress_callback=None) -> tuple[ExecutionResult, ...]:
        if (authorization.task_id != task.task_id or authorization.workspace_id != task.workspace_id
                or authorization.repository_id != task.repository_id
                or authorization.base_commit != task.base_commit
                or authorization.source_snapshot_sha256 != _source_snapshot_digest(task)
                or authorization.resource_policy_sha256 != _resource_policy_digest(self.limits)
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
                    authorization.source_snapshot_sha256,
                    authorization.resource_policy_sha256,
                    authorization.commands, authorization.expires_monotonic,
                    implement_before_test=authorization.implement_before_test)):
            raise EngineeringRuntimeError("authorization_invalid")
        if task.verification_sources:
            unittest_cmds = [c for c in authorization.commands if c.command is PythonCommand.UNITTEST]
            if unittest_cmds and any(c.arguments for c in unittest_cmds) and unittest_cmds[-1].arguments:
                raise EngineeringRuntimeError("independent_verification_suite_required")
        with self._authorization_lock:
            if self._replay_store is not None:
                fresh = self._replay_store.consume(
                    authorization.authorization_sha256, authorization.expires_monotonic)
            else:
                fresh = authorization.authorization_sha256 not in self._consumed_authorizations
                self._consumed_authorizations.add(authorization.authorization_sha256)
            if not fresh:
                raise EngineeringRuntimeError("authorization_replayed")
        try:
            allowed = permission_check(authorization) is True
        except Exception:
            allowed = False
        if not allowed or cancelled.is_set():
            cancelled.set()
            raise EngineeringRuntimeError("task_cancelled_or_permission_revoked")
        monitor_stop, monitor_thread = self._permission_monitor(
            authorization, cancelled, permission_check)
        results: list[ExecutionResult] = []
        attempts = 0
        ro_paths = set(task.read_only_context_paths)
        allowed_write_paths = (
            (set(task.writable_paths) | set(task.creatable_paths))
            if task.writable_paths is not None
            else ({source.relative_path for source in task.indexed_sources} | set(task.creatable_paths))
        ) - ro_paths
        try:
            supports_failure_context = "failure_context" in inspect.signature(self.model.propose).parameters
        except (TypeError, ValueError):
            supports_failure_context = False

        def _propose_and_apply(current_task: AgentTaskInput, failure_context: str | None = None) -> tuple[AgentTaskInput, bool]:
            model_task = replace(current_task, verification_sources=())
            if failure_context is not None and not supports_failure_context:
                self.model.analyze_failure(model_task, failure_context, cancelled)
            if cancelled.is_set():
                raise EngineeringRuntimeError("task_cancelled_or_permission_revoked")
            propose_kwargs = {"failure_context": failure_context} if (failure_context is not None and supports_failure_context) else {}
            try:
                proposal = self.model.propose(model_task, cancelled, **propose_kwargs)
            except EngineeringModelError as exc:
                if str(exc) not in {"model_output_invalid", "model_output_schema_invalid"}:
                    raise
                if cancelled.is_set():
                    raise EngineeringRuntimeError("task_cancelled_or_permission_revoked") from None
                proposal = self.model.propose(model_task, cancelled, **propose_kwargs)
            if cancelled.is_set():
                raise EngineeringRuntimeError("task_cancelled_or_permission_revoked")
            if not proposal.changes:
                return current_task, False
            apply_changes = getattr(self.backend, "apply_changes", None)
            if not callable(apply_changes):
                return current_task, False
            entries = tuple(
                ArtifactEntry(change.relative_path, change.new_content.encode("utf-8"))
                for change in proposal.changes
            )
            validate_artifacts(
                entries, allowed_paths=allowed_write_paths,
                max_files=50, max_file_bytes=262144,
                max_total_bytes=2 * 1024 * 1024,
            )
            if cancelled.is_set():
                raise EngineeringRuntimeError("task_cancelled_or_permission_revoked")
            apply_changes(current_task.task_id, proposal.changes)
            source_by_path = {source.relative_path: source for source in current_task.indexed_sources}
            for change in proposal.changes:
                encoded = change.new_content.encode("utf-8")
                source_by_path[change.relative_path] = IndexedSourceInput(
                    change.relative_path,
                    hashlib.sha256(encoded).hexdigest(),
                    change.new_content,
                )
            return replace(current_task, indexed_sources=tuple(source_by_path.values())), True

        try:
            if authorization.implement_before_test:
                if callable(progress_callback):
                    progress_callback({
                        "phase": "initial_implementation",
                        "percent": 10,
                        "detail": "implement_before_test",
                    })
                task, _ = _propose_and_apply(task, failure_context=None)
            for command_index, command in enumerate(authorization.commands):
                while True:
                    if cancelled.is_set():
                        raise EngineeringRuntimeError("task_cancelled_or_permission_revoked")
                    if callable(progress_callback):
                        progress_callback({
                            "phase": "command_running",
                            "percent": min(60, 10 + command_index * 50 // len(authorization.commands)),
                            "detail": command.command.value,
                        })
                    tested_artifact_sha256 = None
                    if command.command is PythonCommand.UNITTEST and task.verification_sources:
                        export = getattr(self.backend, "export_artifacts", None)
                        prepare = getattr(self.backend, "prepare_verification_snapshot", None)
                        if not callable(export) or not callable(prepare):
                            raise EngineeringRuntimeError("independent_verification_backend_unavailable")
                        entries = export(task.task_id)
                        validate_artifacts(
                            entries, allowed_paths=allowed_write_paths,
                            max_files=50, max_file_bytes=262144,
                            max_total_bytes=2 * 1024 * 1024,
                        )
                        tested_artifact_sha256 = hashlib.sha256(json.dumps(
                            sorted(
                                (entry.path, hashlib.sha256(entry.content).hexdigest())
                                for entry in entries
                            ),
                            separators=(",", ":"),
                        ).encode("utf-8")).hexdigest()
                        prepared_digest = prepare(task.task_id, entries)
                        if prepared_digest != tested_artifact_sha256:
                            raise EngineeringRuntimeError("independent_verification_snapshot_mismatch")
                    result = self.backend.execute(task, command, self.limits, cancelled)
                    if tested_artifact_sha256 is not None:
                        result = replace(result, tested_artifact_sha256=tested_artifact_sha256)
                    if cancelled.is_set():
                        raise EngineeringRuntimeError("task_cancelled_or_permission_revoked")
                    results.append(result)
                    if callable(progress_callback):
                        progress_callback({
                            "phase": "command_result",
                            "percent": min(65, 15 + command_index * 50 // len(authorization.commands)),
                            "detail": f"{command.command.value}:exit={result.exit_code}",
                            "result": result,
                        })
                    if result.cancelled or result.exit_code == 0:
                        break
                    if attempts >= self.max_repairs:
                        break
                    failure = (
                        _protected_test_failure_summary(result)
                        if task.verification_sources
                        else (result.stdout + "\n" + result.stderr)[:3000]
                    )
                    if callable(progress_callback):
                        progress_callback({
                            "phase": "failure_analysis",
                            "percent": min(70, 20 + attempts * 10),
                            "detail": f"repair_attempt={attempts + 1}/{self.max_repairs}",
                        })
                    attempts += 1
                    task, applied = _propose_and_apply(task, failure_context=failure)
                    if not applied:
                        break
                    if callable(progress_callback):
                        progress_callback({
                            "phase": "repair_applied",
                            "percent": min(75, 25 + attempts * 10),
                            "detail": f"repair_attempt={attempts}/{self.max_repairs}",
                        })
            if cancelled.is_set():
                raise EngineeringRuntimeError("task_cancelled_or_permission_revoked")
            try:
                allowed = permission_check(authorization) is True
            except Exception:
                allowed = False
            if not allowed:
                cancelled.set()
                raise EngineeringRuntimeError("task_cancelled_or_permission_revoked")
            return tuple(results)
        finally:
            monitor_stop.set()
            monitor_thread.join(timeout=0.5)


__all__ = ["ArtifactEntry", "EngineeringRuntimeError", "EngineeringSupervisor",
           "AuthorizationReplayStore", "ExecutionAuthorization", "ExecutionResult", "FakeExecutionBackend",
           "PythonCommand", "PythonCommandRequest", "ResourceLimits",
           "RestrictedDockerBackend", "authorize_execution", "validate_artifacts",
           "validate_command"]
