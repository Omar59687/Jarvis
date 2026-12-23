"""Unified startup recovery, graceful shutdown, health, and backup checks for Jarvis M13-H.

Coordinates existing subsystem lifecycle hooks without duplicating domain state
machines and without auto-resuming interrupted work. All services remain local
and loopback-only; production execution, external delegation, GitHub writes,
and voice action authorization remain disabled.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import inspect
import ipaddress
import logging
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from typing import Any, Callable, Sequence

from .storage import Database, Permission, SCHEMA_VERSION


LOGGER = logging.getLogger(__name__)

RECOVERY_ORDER: tuple[str, ...] = (
    "engineering_jobs",
    "external_delegation",
    "workflow_supervisor",
    "missions",
    "personal_assistant",
    "conversation_memory_purge",
)

DEFAULT_SAFETY_GATES: dict[str, bool] = {
    "production_execution_enabled": False,
    "external_delegation_enabled": False,
    "github_write_enabled": False,
    "voice_action_authorization_enabled": False,
}


def _utc_now_iso(clock: Callable[[], datetime] | None = None) -> str:
    now = clock() if clock is not None else datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _safe_error_label(exc: BaseException) -> str:
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code.strip():
        cleaned = "".join(ch for ch in code.strip() if ch.isalnum() or ch in "_-:.")
        if cleaned:
            return cleaned[:80]
    return type(exc).__name__


def _is_numeric_loopback(host: str) -> bool:
    if not isinstance(host, str):
        return False
    stripped = host.strip()
    if stripped.startswith("[") and stripped.endswith("]"):
        stripped = stripped[1:-1]
    try:
        return ipaddress.ip_address(stripped).is_loopback
    except ValueError:
        return False


def _sanitize_telemetry(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    allowed_keys = (
        "measured_at",
        "ram_total_bytes",
        "ram_used_bytes",
        "ram_free_bytes",
        "vram_total_bytes",
        "vram_used_bytes",
        "vram_free_bytes",
        "gpu_name",
        "gpu_utilization_pct",
        "ram_telemetry_available",
        "vram_telemetry_available",
    )
    return {key: raw.get(key) for key in allowed_keys}


@dataclass(frozen=True)
class StartupRecoveryReport:
    """Immutable summary of restart recovery across Jarvis subsystems."""

    recovered_at: str
    engineering_jobs_count: int = 0
    engineering_job_ids: tuple[str, ...] = ()
    external_delegation_count: int = 0
    external_delegation_ids: tuple[str, ...] = ()
    workflow_runs_count: int = 0
    workflow_interrupted_idempotent: int = 0
    workflow_interrupted_uncertain: int = 0
    missions_count: int = 0
    mission_ids: tuple[str, ...] = ()
    personal_actions_count: int = 0
    expired_conversation_turns_purged: int = 0
    quarantine_summary: tuple[tuple[str, int], ...] = ()
    subsystem_order: tuple[str, ...] = ()
    subsystem_errors: tuple[tuple[str, str], ...] = ()
    never_resumed: bool = True

    def __post_init__(self) -> None:
        if self.never_resumed is not True:
            raise ValueError("StartupRecoveryReport requires never_resumed=True")

    @property
    def total_recovered(self) -> int:
        return (
            self.engineering_jobs_count
            + self.external_delegation_count
            + self.workflow_runs_count
            + self.missions_count
            + self.personal_actions_count
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "recovered_at": self.recovered_at,
            "never_resumed": self.never_resumed,
            "total_recovered": self.total_recovered,
            "engineering_jobs": {
                "count": self.engineering_jobs_count,
                "ids": list(self.engineering_job_ids),
            },
            "external_delegation": {
                "count": self.external_delegation_count,
                "ids": list(self.external_delegation_ids),
            },
            "workflow_supervisor": {
                "recovered_runs": self.workflow_runs_count,
                "interrupted_idempotent": self.workflow_interrupted_idempotent,
                "interrupted_uncertain": self.workflow_interrupted_uncertain,
            },
            "missions": {
                "count": self.missions_count,
                "ids": list(self.mission_ids),
            },
            "personal_assistant": {
                "interrupted_actions": self.personal_actions_count,
            },
            "conversation_memory_purge": {
                "expired_turns_purged": self.expired_conversation_turns_purged,
            },
            "quarantine_summary": dict(self.quarantine_summary),
            "subsystem_order": list(self.subsystem_order),
            "subsystem_errors": dict(self.subsystem_errors),
        }


@dataclass(frozen=True)
class ShutdownReport:
    """Immutable summary of graceful shutdown across threads, workers, and model."""

    shut_down_at: str
    threads_stopped: tuple[str, ...] = ()
    threads_timed_out: tuple[str, ...] = ()
    engineering_workers_stopped: bool = False
    model_unload_attempted: bool = False
    model_unloaded: bool = False
    model_unload_duration_seconds: float | None = None
    model_unload_error: str | None = None
    external_sessions_cancelled: tuple[str, ...] = ()
    external_sessions_cancel_errors: tuple[tuple[str, str], ...] = ()
    errors: tuple[tuple[str, str], ...] = ()

    @property
    def clean(self) -> bool:
        return (
            not self.threads_timed_out
            and self.model_unload_error is None
            and not self.external_sessions_cancel_errors
            and not self.errors
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "shut_down_at": self.shut_down_at,
            "clean": self.clean,
            "threads_stopped": list(self.threads_stopped),
            "threads_timed_out": list(self.threads_timed_out),
            "engineering_workers_stopped": self.engineering_workers_stopped,
            "model_unload": {
                "attempted": self.model_unload_attempted,
                "unloaded": self.model_unloaded,
                "duration_seconds": self.model_unload_duration_seconds,
                "error": self.model_unload_error,
            },
            "external_sessions_cancelled": list(self.external_sessions_cancelled),
            "external_sessions_cancel_errors": dict(self.external_sessions_cancel_errors),
            "errors": dict(self.errors),
        }


class UnifiedLifecycleCoordinator:
    """Coordinates startup recovery, shutdown, health snapshots, and backup verification."""

    def __init__(
        self,
        *,
        database: Database | None = None,
        actor_id: str | None = None,
        engineering_jobs: Any | None = None,
        engineering_workers: Any | None = None,
        external_delegation: Any | None = None,
        workflow_supervisor: Any | None = None,
        missions: Any | None = None,
        personal_assistant: Any | None = None,
        model_lifecycle: Any | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.database = database
        self.actor_id = actor_id
        self.engineering_jobs = engineering_jobs
        self.engineering_workers = engineering_workers
        self.external_delegation = external_delegation
        self.workflow_supervisor = workflow_supervisor
        self.missions = missions
        self.personal_assistant = personal_assistant
        self.model_lifecycle = model_lifecycle
        self._clock = clock
        self._last_recovery_report: StartupRecoveryReport | None = None
        self._last_shutdown_report: ShutdownReport | None = None

    @property
    def last_recovery_report(self) -> StartupRecoveryReport | None:
        return self._last_recovery_report

    @property
    def last_shutdown_report(self) -> ShutdownReport | None:
        return self._last_shutdown_report

    def _discover_mission_recovery_scopes(self, actor_id: str) -> tuple[str, ...]:
        if self.database is None:
            return ()
        with self.database._connection() as connection:
            rows = connection.execute(
                "SELECT DISTINCT manager.workspace_id FROM workspace_permissions manager "
                "JOIN workspace_permissions reader ON reader.workspace_id=manager.workspace_id "
                "AND reader.principal_id=manager.principal_id AND reader.permission=? "
                "JOIN workspace_permissions writer ON writer.workspace_id=manager.workspace_id "
                "AND writer.principal_id=manager.principal_id AND writer.permission=? "
                "WHERE manager.principal_id=? AND manager.permission=? "
                "ORDER BY manager.workspace_id",
                (
                    Permission.READ.value,
                    Permission.WRITE.value,
                    actor_id,
                    Permission.MANAGE_WORKSPACE.value,
                ),
            ).fetchall()
        return tuple(str(row["workspace_id"]) for row in rows)

    def _query_quarantined_counts(
        self,
        table: str,
        ids: tuple[str, ...],
    ) -> tuple[int, int]:
        if self.database is None or not ids:
            return (0, len(ids))
        allowed_tables = {"engineering_jobs", "external_agent_sessions"}
        if table not in allowed_tables:
            return (0, len(ids))
        placeholders = ",".join("?" for _ in ids)
        try:
            with self.database._connection() as connection:
                rows = connection.execute(
                    f"SELECT state, COUNT(*) AS cnt FROM {table} WHERE id IN ({placeholders}) GROUP BY state",
                    ids,
                ).fetchall()
            quarantined = 0
            interrupted = 0
            for row in rows:
                if row["state"] == "quarantined":
                    quarantined += int(row["cnt"])
                else:
                    interrupted += int(row["cnt"])
            return (quarantined, interrupted)
        except Exception:
            return (0, len(ids))

    def run_startup_recovery(
        self,
        *,
        actor_id: str | None = None,
        workspace_ids: Sequence[str] | None = None,
        conversation_memory_lock: threading.RLock | threading.Lock | None = None,
    ) -> StartupRecoveryReport:
        """Run deterministic restart recovery across all present subsystems.

        Interrupted or in-flight work is fenced/quarantined and never auto-resumed.
        """
        effective_actor = actor_id if actor_id is not None else self.actor_id
        order_ran: list[str] = []
        errors: list[tuple[str, str]] = []

        eng_ids: tuple[str, ...] = ()
        if self.engineering_jobs is not None:
            order_ran.append("engineering_jobs")
            try:
                recovered = self.engineering_jobs.recover_after_restart()
                eng_ids = tuple(str(item) for item in (recovered or ()))
                if eng_ids:
                    LOGGER.warning(
                        "Startup quarantined or interrupted %d engineering job(s); none resumed",
                        len(eng_ids),
                    )
            except Exception as exc:
                errors.append(("engineering_jobs", _safe_error_label(exc)))

        ext_ids: tuple[str, ...] = ()
        if self.external_delegation is not None:
            order_ran.append("external_delegation")
            try:
                recovered = self.external_delegation.recover_after_restart()
                ext_ids = tuple(str(item) for item in (recovered or ()))
                if ext_ids:
                    LOGGER.warning(
                        "Startup reconciled/quarantined %d external agent session(s); none resumed",
                        len(ext_ids),
                    )
            except Exception as exc:
                errors.append(("external_delegation", _safe_error_label(exc)))

        wf_runs = 0
        wf_idem = 0
        wf_uncertain = 0
        if self.workflow_supervisor is not None:
            order_ran.append("workflow_supervisor")
            try:
                wf_result = self.workflow_supervisor.recover_after_restart()
                if isinstance(wf_result, dict):
                    wf_runs = int(wf_result.get("recovered_runs", 0))
                    wf_idem = int(wf_result.get("interrupted_idempotent", 0))
                    wf_uncertain = int(wf_result.get("interrupted_uncertain", 0))
                if wf_runs:
                    LOGGER.info(
                        "Startup recovery quarantined %d workflow run(s); none resumed",
                        wf_runs,
                    )
            except Exception as exc:
                errors.append(("workflow_supervisor", _safe_error_label(exc)))

        mission_ids_list: list[str] = []
        if self.missions is not None and effective_actor is not None:
            order_ran.append("missions")
            try:
                scopes = (
                    tuple(dict.fromkeys(str(w) for w in workspace_ids))
                    if workspace_ids is not None
                    else self._discover_mission_recovery_scopes(effective_actor)
                )
                for ws_id in scopes:
                    recovered = self.missions.recover_after_restart(effective_actor, ws_id)
                    mission_ids_list.extend(str(item) for item in (recovered or ()))
                if mission_ids_list:
                    LOGGER.info(
                        "Startup recovery processed %d active mission(s); none resumed",
                        len(mission_ids_list),
                    )
            except Exception as exc:
                errors.append(("missions", _safe_error_label(exc)))
        mission_ids = tuple(mission_ids_list)

        personal_actions_count = 0
        if self.personal_assistant is not None:
            order_ran.append("personal_assistant")
            try:
                personal_actions_count = int(self.personal_assistant.recover_after_restart() or 0)
                if personal_actions_count:
                    LOGGER.info(
                        "Startup recovery interrupted %d personal action(s); none resumed",
                        personal_actions_count,
                    )
            except Exception as exc:
                errors.append(("personal_assistant", _safe_error_label(exc)))

        purged_turns = 0
        if self.database is not None and effective_actor is not None:
            order_ran.append("conversation_memory_purge")
            try:
                if conversation_memory_lock is not None:
                    with conversation_memory_lock:
                        purged_turns = int(
                            self.database.purge_expired_conversation_memory(effective_actor) or 0
                        )
                else:
                    purged_turns = int(
                        self.database.purge_expired_conversation_memory(effective_actor) or 0
                    )
            except Exception as exc:
                errors.append(("conversation_memory_purge", _safe_error_label(exc)))

        eng_quarantined, eng_interrupted = self._query_quarantined_counts("engineering_jobs", eng_ids)
        ext_quarantined, ext_interrupted = self._query_quarantined_counts(
            "external_agent_sessions", ext_ids
        )
        total_quarantined = eng_quarantined + ext_quarantined + wf_uncertain
        total_interrupted = eng_interrupted + ext_interrupted + wf_idem + len(mission_ids) + personal_actions_count

        quarantine_summary: tuple[tuple[str, int], ...] = (
            ("engineering_jobs_quarantined", eng_quarantined),
            ("engineering_jobs_interrupted", eng_interrupted),
            ("external_delegation_quarantined", ext_quarantined),
            ("external_delegation_interrupted", ext_interrupted),
            ("workflow_interrupted_uncertain", wf_uncertain),
            ("workflow_interrupted_idempotent", wf_idem),
            ("missions_interrupted", len(mission_ids)),
            ("personal_actions_interrupted", personal_actions_count),
            ("total_quarantined", total_quarantined),
            ("total_interrupted", total_interrupted),
        )

        report = StartupRecoveryReport(
            recovered_at=_utc_now_iso(self._clock),
            engineering_jobs_count=len(eng_ids),
            engineering_job_ids=eng_ids,
            external_delegation_count=len(ext_ids),
            external_delegation_ids=ext_ids,
            workflow_runs_count=wf_runs,
            workflow_interrupted_idempotent=wf_idem,
            workflow_interrupted_uncertain=wf_uncertain,
            missions_count=len(mission_ids),
            mission_ids=mission_ids,
            personal_actions_count=personal_actions_count,
            expired_conversation_turns_purged=purged_turns,
            quarantine_summary=quarantine_summary,
            subsystem_order=tuple(order_ran),
            subsystem_errors=tuple(errors),
            never_resumed=True,
        )
        self._last_recovery_report = report
        return report

    def _discover_active_external_sessions(self) -> tuple[tuple[str, str, str | None], ...]:
        if self.database is None:
            return ()
        sql = (
            "SELECT id, principal_id, workspace_id FROM external_agent_sessions "
            "WHERE state IN ('submitting','running','waiting_for_provider','cancelling')"
        )
        params: tuple[Any, ...] = ()
        if self.actor_id is not None:
            sql += " AND principal_id=?"
            params = (self.actor_id,)
        sql += " ORDER BY id"
        try:
            with self.database._connection() as connection:
                rows = connection.execute(sql, params).fetchall()
            return tuple(
                (str(row["principal_id"]), str(row["id"]), str(row["workspace_id"]))
                for row in rows
            )
        except Exception:
            return ()

    def _invoke_model_unload(
        self,
        *,
        allow_unload_external: bool,
        timeout: float,
    ) -> float | None:
        unload_fn = self.model_lifecycle.unload_active_model
        kwargs: dict[str, Any] = {}
        try:
            sig = inspect.signature(unload_fn)
            params = sig.parameters
            accepts_var_kw = any(
                p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
            if allow_unload_external and (accepts_var_kw or "allow_unload_external" in params):
                kwargs["allow_unload_external"] = True
            if accepts_var_kw or "timeout" in params:
                kwargs["timeout"] = timeout
        except (TypeError, ValueError):
            pass
        result = unload_fn(**kwargs)
        if isinstance(result, (int, float)) and not isinstance(result, bool):
            return float(result)
        return None

    def graceful_shutdown(
        self,
        *,
        stop_events: Sequence[tuple[str, threading.Event]] = (),
        threads: Sequence[tuple[str, threading.Thread | None]] = (),
        thread_join_timeout: float = 2.0,
        worker_shutdown_timeout: float = 5.0,
        unload_model: bool = True,
        model_unload_timeout: float = 30.0,
        allow_unload_external: bool = False,
        cancel_external_sessions: bool = False,
        external_session_targets: Sequence[tuple[str, str, str | None]] = (),
    ) -> ShutdownReport:
        """Stop background threads, worker managers, optional delegations, and active model."""
        errors: list[tuple[str, str]] = []
        stopped_threads: list[str] = []
        timed_out_threads: list[str] = []

        for event_name, event in stop_events:
            if event is None:
                continue
            try:
                event.set()
            except Exception as exc:
                errors.append((f"stop_event:{event_name}", _safe_error_label(exc)))

        current = threading.current_thread()
        deadline = time.monotonic() + max(0.0, float(thread_join_timeout))
        for thread_name, thread in threads:
            if thread is None or thread is current:
                continue
            try:
                remaining = max(0.0, deadline - time.monotonic())
                thread.join(timeout=remaining)
                if thread.is_alive():
                    timed_out_threads.append(thread_name)
                else:
                    stopped_threads.append(thread_name)
            except Exception as exc:
                errors.append((f"thread:{thread_name}", _safe_error_label(exc)))

        workers_stopped = False
        if self.engineering_workers is not None:
            try:
                self.engineering_workers.shutdown(timeout=float(worker_shutdown_timeout))
                workers_stopped = True
            except Exception as exc:
                errors.append(("engineering_workers", _safe_error_label(exc)))

        ext_cancelled: list[str] = []
        ext_cancel_errors: list[tuple[str, str]] = []
        if cancel_external_sessions and self.external_delegation is not None:
            targets = (
                tuple(external_session_targets)
                if external_session_targets
                else self._discover_active_external_sessions()
            )
            for actor_id, session_id, workspace_id in targets:
                try:
                    self.external_delegation.cancel_session(
                        actor_id,
                        session_id,
                        reason="graceful_shutdown",
                        workspace_id=workspace_id,
                    )
                    ext_cancelled.append(session_id)
                except Exception as exc:
                    ext_cancel_errors.append((session_id, _safe_error_label(exc)))

        model_unload_attempted = False
        model_unloaded = False
        model_unload_duration: float | None = None
        model_unload_error: str | None = None
        if unload_model and self.model_lifecycle is not None:
            model_unload_attempted = True
            try:
                model_unload_duration = self._invoke_model_unload(
                    allow_unload_external=allow_unload_external,
                    timeout=float(model_unload_timeout),
                )
                model_unloaded = True
            except Exception as exc:
                model_unload_error = _safe_error_label(exc)
                LOGGER.warning("Graceful shutdown model unload failed: %s", model_unload_error)

        report = ShutdownReport(
            shut_down_at=_utc_now_iso(self._clock),
            threads_stopped=tuple(stopped_threads),
            threads_timed_out=tuple(timed_out_threads),
            engineering_workers_stopped=workers_stopped,
            model_unload_attempted=model_unload_attempted,
            model_unloaded=model_unloaded,
            model_unload_duration_seconds=model_unload_duration,
            model_unload_error=model_unload_error,
            external_sessions_cancelled=tuple(ext_cancelled),
            external_sessions_cancel_errors=tuple(ext_cancel_errors),
            errors=tuple(errors),
        )
        self._last_shutdown_report = report
        return report

    def _read_schema_version(self) -> int | None:
        if self.database is None:
            return None
        try:
            with self.database._connection() as connection:
                row = connection.execute("PRAGMA user_version").fetchone()
                return int(row[0]) if row is not None else SCHEMA_VERSION
        except Exception:
            return None

    def health_summary(
        self,
        *,
        refresh_telemetry: bool = False,
        host: str = "127.0.0.1",
        port: int | None = None,
        uptime_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Return a sanitized, loopback-safe runtime health and resource snapshot."""
        loopback_ok = _is_numeric_loopback(host)
        safe_host = host.strip() if loopback_ok else "non_loopback_rejected"

        ml_summary: dict[str, Any] | None = None
        resources: dict[str, Any] | None = None
        if self.model_lifecycle is not None:
            snap: dict[str, Any] | None = None
            try:
                if refresh_telemetry and hasattr(self.model_lifecycle, "refresh_status"):
                    snap = self.model_lifecycle.refresh_status(timeout=3.0)
                elif hasattr(self.model_lifecycle, "status_snapshot"):
                    snap = self.model_lifecycle.status_snapshot()
            except Exception as exc:
                ml_summary = {
                    "state": "unavailable",
                    "error": _safe_error_label(exc),
                }
            if isinstance(snap, dict):
                raw_telemetry = snap.get("telemetry")
                resources = _sanitize_telemetry(raw_telemetry)
                ml_summary = {
                    "state": snap.get("state"),
                    "active_model": snap.get("active_model"),
                    "default_model": snap.get("default_model"),
                    "auto_switch_enabled": bool(snap.get("auto_switch_enabled", False)),
                    "switching_in_progress": bool(snap.get("switching_in_progress", False)),
                    "active_inference_count": int(snap.get("active_inference_count", 0) or 0),
                    "machine_wide_exclusivity_enforceable": False,
                }
            elif resources is None and hasattr(self.model_lifecycle, "current_telemetry"):
                try:
                    tel = self.model_lifecycle.current_telemetry()
                    if tel is not None and hasattr(tel, "to_dict"):
                        resources = _sanitize_telemetry(tel.to_dict())
                except Exception:
                    pass

        degraded = False
        if self._last_recovery_report is not None and self._last_recovery_report.subsystem_errors:
            degraded = True
        if self._last_shutdown_report is not None and not self._last_shutdown_report.clean:
            degraded = True
        if not loopback_ok:
            degraded = True

        return {
            "status": "degraded" if degraded else "ok",
            "checked_at": _utc_now_iso(self._clock),
            "loopback_only": loopback_ok,
            "host": safe_host,
            "port": port,
            "uptime_seconds": (
                round(max(0.0, float(uptime_seconds)), 3)
                if uptime_seconds is not None
                else None
            ),
            "database_configured": self.database is not None,
            "schema_version": self._read_schema_version(),
            "gates": dict(DEFAULT_SAFETY_GATES),
            "model_lifecycle": ml_summary,
            "resources": resources,
            "recovery_report": (
                self._last_recovery_report.to_dict()
                if self._last_recovery_report is not None
                else None
            ),
            "shutdown_report": (
                self._last_shutdown_report.to_dict()
                if self._last_shutdown_report is not None
                else None
            ),
        }

    def verify_memory_revocation_and_backup(
        self,
        actor_id: str,
        workspace_id: str,
        target_path: str | Path,
        *,
        database: Database | None = None,
        revoke_live: bool = False,
    ) -> dict[str, Any]:
        """Verify SQLite backup/restore integrity and opt-in conversation memory revocation.

        By default, the revocation probe runs against the restored backup copy so
        live user data is never wiped unexpectedly. Pass ``revoke_live=True`` to
        also revoke persistent conversation memory in the live database.
        """
        db = database if database is not None else self.database
        if db is None:
            raise ValueError("database is required to verify backup and memory revocation")

        target = Path(target_path).expanduser()
        if target.exists() and target.is_dir():
            backup_path = target / "jarvis-backup.sqlite3"
            restore_path = target / "jarvis-restored.sqlite3"
        elif target.suffix:
            backup_path = target
            restore_path = target.with_name(f"{target.stem}.restored{target.suffix}")
        else:
            target.mkdir(parents=True, exist_ok=True)
            backup_path = target / "jarvis-backup.sqlite3"
            restore_path = target / "jarvis-restored.sqlite3"

        if backup_path.exists():
            raise FileExistsError(f"backup destination already exists: {backup_path}")
        if restore_path.exists():
            raise FileExistsError(f"restore destination already exists: {restore_path}")

        live_settings_before = db.conversation_memory_settings(actor_id, workspace_id)

        # 1. Online SQLite backup and offline restore integrity verification.
        created_backup = db.backup_to(backup_path, actor_id)
        restored_file = Database.restore_from_backup(created_backup, restore_path)

        conn = sqlite3.connect(restored_file)
        try:
            integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
            fk_violations = len(conn.execute("PRAGMA foreign_key_check").fetchall())
            user_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        finally:
            conn.close()

        # 2. Probe opt-in conversation memory revocation on an isolated copy of the restored DB.
        with tempfile.TemporaryDirectory(prefix="jarvis-revoke-probe-") as tmpdir:
            probe_path = Path(tmpdir) / "probe.sqlite3"
            Database.restore_from_backup(created_backup, probe_path)
            probe_db = Database(probe_path)
            enabled_settings = probe_db.set_conversation_memory_settings(
                actor_id, workspace_id, enabled=True, retention_days=7,
            )
            probe_db.save_persistent_conversation_turn(
                actor_id,
                workspace_id,
                conversation_id=None,
                expected_revision=int(enabled_settings["revision"]),
                user_text="m13h verification prompt",
                assistant_text="m13h verification response",
            )
            with probe_db._connection() as pconn:
                conv_before = int(
                    pconn.execute(
                        "SELECT COUNT(*) FROM persistent_conversations WHERE actor_id=? AND workspace_id=?",
                        (actor_id, workspace_id),
                    ).fetchone()[0]
                )
                turns_before = int(
                    pconn.execute(
                        "SELECT COUNT(*) FROM persistent_conversation_turns WHERE actor_id=? AND workspace_id=?",
                        (actor_id, workspace_id),
                    ).fetchone()[0]
                )

            revoked_settings = probe_db.set_conversation_memory_settings(
                actor_id, workspace_id, enabled=False,
            )
            listed_after = probe_db.list_persistent_conversations(actor_id, workspace_id)
            with probe_db._connection() as pconn:
                conv_after = int(
                    pconn.execute(
                        "SELECT COUNT(*) FROM persistent_conversations WHERE actor_id=? AND workspace_id=?",
                        (actor_id, workspace_id),
                    ).fetchone()[0]
                )
                turns_after = int(
                    pconn.execute(
                        "SELECT COUNT(*) FROM persistent_conversation_turns WHERE actor_id=? AND workspace_id=?",
                        (actor_id, workspace_id),
                    ).fetchone()[0]
                )

        live_revocation_applied = False
        live_turns_after: int | None = None
        if revoke_live:
            db.set_conversation_memory_settings(actor_id, workspace_id, enabled=False)
            live_revocation_applied = True
            with db._connection() as lconn:
                live_turns_after = int(
                    lconn.execute(
                        "SELECT COUNT(*) FROM persistent_conversation_turns WHERE actor_id=? AND workspace_id=?",
                        (actor_id, workspace_id),
                    ).fetchone()[0]
                )

        revocation_verified = (
            conv_before >= 1
            and turns_before >= 1
            and revoked_settings["enabled"] is False
            and listed_after == []
            and conv_after == 0
            and turns_after == 0
            and (not revoke_live or live_turns_after == 0)
        )
        backup_verified = created_backup.exists() and created_backup.stat().st_size > 0
        restore_verified = (
            restored_file.exists()
            and integrity == "ok"
            and fk_violations == 0
            and user_version == SCHEMA_VERSION
        )

        return {
            "backup_path": str(created_backup),
            "restore_path": str(restored_file),
            "backup_verified": backup_verified,
            "restore_verified": restore_verified,
            "integrity_check": integrity,
            "foreign_key_violations": fk_violations,
            "schema_version": user_version,
            "live_memory_enabled_before": bool(live_settings_before.get("enabled", False)),
            "conversations_before_revocation": conv_before,
            "turns_before_revocation": turns_before,
            "conversations_after_revocation": conv_after,
            "turns_after_revocation": turns_after,
            "live_revocation_applied": live_revocation_applied,
            "live_turns_after_revocation": live_turns_after,
            "revocation_verified": revocation_verified,
            "ok": backup_verified and restore_verified and revocation_verified,
        }


__all__ = [
    "DEFAULT_SAFETY_GATES",
    "RECOVERY_ORDER",
    "ShutdownReport",
    "StartupRecoveryReport",
    "UnifiedLifecycleCoordinator",
]
