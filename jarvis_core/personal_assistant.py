"""Permission-scoped personal tasks and digest-bound action approvals.

Platform adapters are deliberately injected. This module never interprets model
output as authority and never executes a command or browser script.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from typing import Callable, Any
from uuid import uuid4

from .storage import AccessDenied, Database, Permission


_SENSITIVE_KEY = re.compile(r"(?:password|token|secret|cookie|credential)", re.I)
ACTION_APPROVAL_TTL_SECONDS = 300
MAX_ACTIVE_PERSONAL_ACTIONS = 25
_INTENTS = (
    (re.compile(r"^(?:show|list|view) my tasks$", re.I), "list_tasks"),
    (re.compile(r"^(?:remind me to|create a reminder to) (.{1,200})$", re.I), "create_reminder"),
    (re.compile(r"^(?:cancel|stop) action ([0-9a-f]{32})$", re.I), "cancel_action"),
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _action_digest(action_kind: str, request_json: str) -> str:
    return _digest(_canonical({"kind": action_kind, "request": json.loads(request_json)}))


class PersonalAssistantService:
    """Durable personal tasks and approval records, scoped to principal/workspace."""

    def __init__(self, database: Database):
        self.db = database
        self.recover_after_restart()

    def _require(self, actor_id: str, workspace_id: str, permission: Permission) -> None:
        self.db.require_access(actor_id, workspace_id, permission)

    def create_task(
        self, actor_id: str, workspace_id: str, title: str, *,
        details: str = "", due_at: str | None = None,
    ) -> dict[str, Any]:
        self._require(actor_id, workspace_id, Permission.WRITE)
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 200:
            raise ValueError("title must contain 1 to 200 characters")
        if not isinstance(details, str) or len(details) > 4000:
            raise ValueError("details exceed 4000 characters")
        if due_at is not None:
            if not isinstance(due_at, str) or len(due_at) > 64:
                raise ValueError("invalid due time")
            try:
                parsed = datetime.fromisoformat(due_at.replace("Z", "+00:00"))
            except ValueError:
                raise ValueError("due time must be ISO-8601") from None
            if parsed.tzinfo is None:
                raise ValueError("due time must include a timezone")
            due_at = parsed.astimezone(timezone.utc).isoformat(timespec="microseconds")
        task_id, now = uuid4().hex, _now()
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                connection.execute(
                    """INSERT INTO personal_assistant_tasks
                    (id,workspace_id,principal_id,title,details,due_at,state,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,'open',?,?)""",
                    (task_id, workspace_id, actor_id, title.strip(), details, due_at, now, now),
                )
                self.db._insert_audit(connection, workspace_id, actor_id, "personal.task.created",
                                      "personal_task", task_id, {"has_due_time": str(due_at is not None).lower()})
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        return self.get_task(actor_id, workspace_id, task_id)

    def get_task(self, actor_id: str, workspace_id: str, task_id: str) -> dict[str, Any]:
        self._require(actor_id, workspace_id, Permission.READ)
        with self.db._connection() as connection:
            row = connection.execute(
                """SELECT id,title,details,due_at,state,created_at,updated_at
                FROM personal_assistant_tasks WHERE id=? AND workspace_id=? AND principal_id=?""",
                (task_id, workspace_id, actor_id),
            ).fetchone()
        if row is None:
            raise AccessDenied("personal task unavailable")
        return dict(row)

    def list_tasks(self, actor_id: str, workspace_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
        self._require(actor_id, workspace_id, Permission.READ)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        with self.db._connection() as connection:
            rows = connection.execute(
                """SELECT id,title,details,due_at,state,created_at,updated_at
                FROM personal_assistant_tasks WHERE workspace_id=? AND principal_id=?
                ORDER BY CASE WHEN due_at IS NULL THEN 1 ELSE 0 END,due_at,created_at LIMIT ?""",
                (workspace_id, actor_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def complete_task(self, actor_id: str, workspace_id: str, task_id: str) -> dict[str, Any]:
        self._require(actor_id, workspace_id, Permission.WRITE)
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                cursor = connection.execute(
                    """UPDATE personal_assistant_tasks SET state='completed',updated_at=?
                    WHERE id=? AND workspace_id=? AND principal_id=? AND state='open'""",
                    (_now(), task_id, workspace_id, actor_id),
                )
                if cursor.rowcount != 1:
                    raise AccessDenied("personal task unavailable")
                self.db._insert_audit(connection, workspace_id, actor_id, "personal.task.completed",
                                      "personal_task", task_id, {})
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        return self.get_task(actor_id, workspace_id, task_id)

    def due_reminders(self, actor_id: str, workspace_id: str, *, now: str | None = None) -> list[dict[str, Any]]:
        """Return due reminders; delivery remains opt-in and is performed by an authenticated client."""
        self._require(actor_id, workspace_id, Permission.READ)
        cutoff = now or _now()
        with self.db._connection() as connection:
            rows = connection.execute(
                """SELECT id,title,due_at FROM personal_assistant_tasks
                WHERE workspace_id=? AND principal_id=? AND state='open'
                AND due_at IS NOT NULL AND due_at<=? ORDER BY due_at LIMIT 50""",
                (workspace_id, actor_id, cutoff),
            ).fetchall()
        return [dict(row) for row in rows]

    def acknowledge_reminder(self, actor_id: str, workspace_id: str, task_id: str) -> None:
        self._require(actor_id, workspace_id, Permission.WRITE)
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                cursor = connection.execute(
                    """UPDATE personal_assistant_tasks SET due_at=NULL,updated_at=?
                    WHERE id=? AND workspace_id=? AND principal_id=? AND state='open' AND due_at IS NOT NULL""",
                    (_now(), task_id, workspace_id, actor_id),
                )
                if cursor.rowcount != 1:
                    raise AccessDenied("reminder unavailable")
                self.db._insert_audit(connection, workspace_id, actor_id, "personal.reminder.acknowledged",
                                      "personal_task", task_id, {})
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise

    def set_preferences(
        self, actor_id: str, workspace_id: str, *,
        notifications_enabled: bool, timezone_name: str = "UTC",
    ) -> dict[str, Any]:
        self._require(actor_id, workspace_id, Permission.WRITE)
        if type(notifications_enabled) is not bool:
            raise ValueError("notifications_enabled must be boolean")
        if not isinstance(timezone_name, str) or not 1 <= len(timezone_name) <= 100:
            raise ValueError("invalid timezone")
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                connection.execute(
                    """INSERT INTO personal_assistant_preferences
                    (workspace_id,principal_id,notifications_enabled,timezone,updated_at)
                    VALUES (?,?,?,?,?) ON CONFLICT(workspace_id,principal_id) DO UPDATE SET
                    notifications_enabled=excluded.notifications_enabled,timezone=excluded.timezone,
                    updated_at=excluded.updated_at""",
                    (workspace_id, actor_id, int(notifications_enabled), timezone_name, _now()),
                )
                self.db._insert_audit(
                    connection, workspace_id, actor_id, "personal.preferences.updated",
                    "personal_preferences", f"{workspace_id}:{actor_id}",
                    {"notifications_enabled": str(notifications_enabled).lower()},
                )
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        return self.get_preferences(actor_id, workspace_id)

    def get_preferences(self, actor_id: str, workspace_id: str) -> dict[str, Any]:
        self._require(actor_id, workspace_id, Permission.READ)
        with self.db._connection() as connection:
            row = connection.execute(
                """SELECT notifications_enabled,timezone,updated_at FROM personal_assistant_preferences
                WHERE workspace_id=? AND principal_id=?""", (workspace_id, actor_id),
            ).fetchone()
        return dict(row) if row else {"notifications_enabled": 0, "timezone": "UTC", "updated_at": None}

    def preview_action(
        self, actor_id: str, workspace_id: str, action_kind: str, request: dict[str, Any],
    ) -> dict[str, str]:
        self._require(actor_id, workspace_id, Permission.WRITE)
        if action_kind not in {"application", "ui"} or not isinstance(request, dict) or len(request) > 8:
            raise ValueError("unsupported action request")
        app_id = request.get("application_id")
        if not isinstance(app_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", app_id):
            raise ValueError("application is not registered")
        if action_kind == "application":
            op = request.get("operation")
            allowed_keys = ({"application_id", "operation"}
                            if op == "launch" else
                            {"application_id", "operation", "process_id"}
                            if op == "close" else set())
            if set(request) != allowed_keys or (
                    op == "close" and (type(request.get("process_id")) is not int
                                       or request["process_id"] < 1)):
                raise ValueError("application operation is invalid")
        else:
            op = request.get("operation")
            required = {"application_id", "process_id", "operation", "automation_id"}
            if (op not in {"invoke", "toggle"} or set(request) != required
                    or type(request.get("process_id")) is not int
                    or request["process_id"] < 1
                    or not isinstance(request.get("automation_id"), str)
                    or not 1 <= len(request["automation_id"]) <= 128):
                raise ValueError("UI operation is invalid")
        if any(_SENSITIVE_KEY.search(str(key)) for key in request):
            raise ValueError("sensitive action fields are not accepted")
        encoded = _canonical(request)
        if len(encoded.encode("utf-8")) > 12_000:
            raise ValueError("action request too large")
        action_id, now = uuid4().hex, _now()
        expires = (datetime.now(timezone.utc) + timedelta(
            seconds=ACTION_APPROVAL_TTL_SECONDS)).isoformat(timespec="microseconds")
        digest = _action_digest(action_kind, encoded)
        with self.db._connection() as connection:
            self.db._begin(connection)
            active_count = connection.execute(
                """SELECT COUNT(*) FROM personal_assistant_actions
                WHERE workspace_id=? AND principal_id=? AND state IN ('pending','approved','applying')
                AND expires_at>?""",
                (workspace_id, actor_id, now),
            ).fetchone()[0]
            if active_count >= MAX_ACTIVE_PERSONAL_ACTIONS:
                self.db._rollback(connection)
                raise ValueError("too many pending personal actions")
            connection.execute(
                """INSERT INTO personal_assistant_actions
                (id,workspace_id,principal_id,action_kind,state,request_json,request_sha256,created_at,updated_at,expires_at)
                VALUES (?,?,?,?,'pending',?,?,?,?,?)""",
                (action_id, workspace_id, actor_id, action_kind, encoded, digest, now, now, expires),
            )
            self.db._insert_audit(connection, workspace_id, actor_id, "personal.action.previewed",
                                  "personal_action", action_id, {"kind": action_kind, "sha256": digest})
            self.db._commit(connection)
        return {"id": action_id, "kind": action_kind, "request": encoded, "sha256": digest, "state": "pending"}

    def approve_action(
        self, actor_id: str, workspace_id: str, action_id: str, request_sha256: str,
    ) -> dict[str, str]:
        self._require(actor_id, workspace_id, Permission.WRITE)
        with self.db._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """SELECT request_sha256,state,expires_at FROM personal_assistant_actions
                WHERE id=? AND workspace_id=? AND principal_id=?""",
                (action_id, workspace_id, actor_id),
            ).fetchone()
            if (row is None or row["state"] != "pending"
                    or row["request_sha256"] != request_sha256
                    or row["expires_at"] <= _now()):
                raise PermissionError("action approval is stale or unavailable")
            connection.execute(
                """UPDATE personal_assistant_actions SET state='approved',approval_sha256=?,updated_at=?
                WHERE id=? AND workspace_id=? AND principal_id=? AND state='pending'""",
                (request_sha256, _now(), action_id, workspace_id, actor_id),
            )
            self.db._insert_audit(connection, workspace_id, actor_id, "personal.action.approved",
                                  "personal_action", action_id, {"sha256": request_sha256})
            connection.commit()
        return {"id": action_id, "state": "approved", "sha256": request_sha256}

    def apply_action(
        self, actor_id: str, workspace_id: str, action_id: str, request_sha256: str,
        adapter: Callable[[dict[str, Any]], Any],
    ) -> Any:
        self._require(actor_id, workspace_id, Permission.WRITE)
        with self.db._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """SELECT action_kind,state,request_json,request_sha256,approval_sha256,expires_at
                FROM personal_assistant_actions WHERE id=? AND workspace_id=? AND principal_id=?""",
                (action_id, workspace_id, actor_id),
            ).fetchone()
            if (row is None or row["state"] != "approved" or
                    row["request_sha256"] != request_sha256 or row["approval_sha256"] != request_sha256
                    or row["expires_at"] <= _now()):
                raise PermissionError("action is not currently approved")
            if row["action_kind"] not in {"application", "ui"}:
                raise PermissionError("action kind is not dispatchable")
            request = json.loads(row["request_json"])
            if _action_digest(row["action_kind"], row["request_json"]) != request_sha256:
                raise PermissionError("action preview digest is invalid")
            if (row["action_kind"] == "application"
                    and request.get("operation") not in {"launch", "close"}):
                raise PermissionError("application operation does not match approval kind")
            if (row["action_kind"] == "ui"
                    and request.get("operation") not in {"invoke", "toggle"}):
                raise PermissionError("UI operation does not match approval kind")
            Database._require_access(connection, actor_id, workspace_id, Permission.READ)
            Database._require_access(connection, actor_id, workspace_id, Permission.WRITE)
            connection.execute(
                "UPDATE personal_assistant_actions SET state='applying',updated_at=? WHERE id=?",
                (_now(), action_id),
            )
            connection.commit()
        try:
            # Keep permission revocation serialized with the bounded platform
            # operation. The intent state is already durable, so a crash cannot
            # make the operation eligible for replay.
            with self.db._connection() as connection:
                self.db._begin(connection)
                Database._require_access(connection, actor_id, workspace_id, Permission.READ)
                Database._require_access(connection, actor_id, workspace_id, Permission.WRITE)
                current = connection.execute(
                    """SELECT state,request_sha256,approval_sha256,expires_at
                    FROM personal_assistant_actions
                    WHERE id=? AND workspace_id=? AND principal_id=?""",
                    (action_id, workspace_id, actor_id),
                ).fetchone()
                if (current is None or current["state"] != "applying"
                        or current["request_sha256"] != request_sha256
                        or current["approval_sha256"] != request_sha256
                        or current["expires_at"] <= _now()):
                    raise PermissionError("action authorization changed before dispatch")
                result = adapter(request)
                connection.execute(
                    "UPDATE personal_assistant_actions SET state='applied',updated_at=? WHERE id=? AND state='applying'",
                    (_now(), action_id),
                )
                self.db._insert_audit(connection, workspace_id, actor_id, "personal.action.applied",
                                      "personal_action", action_id, {"kind": row["action_kind"]})
                self.db._commit(connection)
        except BaseException:
            with self.db._connection() as connection:
                connection.execute("UPDATE personal_assistant_actions SET state='interrupted',updated_at=? WHERE id=?",
                                   (_now(), action_id))
                connection.commit()
            raise
        return result

    def cancel_action(self, actor_id: str, workspace_id: str, action_id: str) -> None:
        self._require(actor_id, workspace_id, Permission.WRITE)
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                result = connection.execute(
                    """UPDATE personal_assistant_actions SET state='cancelled',updated_at=?
                    WHERE id=? AND workspace_id=? AND principal_id=? AND state IN ('pending','approved')""",
                    (_now(), action_id, workspace_id, actor_id),
                )
                if result.rowcount != 1:
                    raise PermissionError("action cannot be cancelled")
                self.db._insert_audit(connection, workspace_id, actor_id, "personal.action.cancelled",
                                      "personal_action", action_id, {})
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise

    def recover_after_restart(self) -> int:
        with self.db._connection() as connection:
            cursor = connection.execute(
                "UPDATE personal_assistant_actions SET state='interrupted',updated_at=? WHERE state='applying'",
                (_now(),),
            )
            connection.commit()
            return cursor.rowcount

    @staticmethod
    def route_voice_intent(transcript: str) -> dict[str, str]:
        if not isinstance(transcript, str) or len(transcript) > 1000:
            return {"intent": "unsupported"}
        cleaned = " ".join(transcript.strip().split())
        for pattern, intent in _INTENTS:
            match = pattern.fullmatch(cleaned)
            if match:
                return {"intent": intent, **({"text": match.group(1)} if match.lastindex else {})}
        return {"intent": "unsupported"}


class PersonalMissionWorkflowAdapter:
    """Route personal multi-step workflows through MissionService, never a parallel engine."""

    def __init__(self, missions: Any, planner: Any) -> None:
        from .missions import MissionService
        from .mission_planning import MissionPlanningService
        if not isinstance(missions, MissionService):
            raise TypeError("missions must be MissionService")
        if not isinstance(planner, MissionPlanningService):
            raise TypeError("planner must be MissionPlanningService")
        self.missions = missions
        self.planner = planner

    def create_and_plan(
        self, actor_id: str, workspace_id: str, goal: str, *,
        idempotency_key: str, owner_confirmed: bool,
    ) -> dict[str, Any]:
        if owner_confirmed is not True:
            raise PermissionError("owner confirmation required")
        mission = self.missions.create(
            actor_id, workspace_id, goal, idempotency_key=idempotency_key,
            max_steps=10, max_requests=10, max_retries=0, max_duration_seconds=1800,
        )
        plan_key = hashlib.sha256((idempotency_key + ":plan").encode("utf-8")).hexdigest()
        plan = self.missions.propose_plan(
            actor_id, mission.id, self.planner,
            idempotency_key=plan_key,
        )
        # Planning produces a reviewable proposal; it neither approves nor runs it.
        return {
            "mission_id": mission.id,
            "state": self.missions.get(actor_id, mission.id).state,
            "plan_revision": plan.revision,
            "plan_sha256": plan.plan_sha256,
            "steps": [
                {"id": step.id, "title": step.title,
                 "goal": step.goal, "dependencies": list(step.dependencies)}
                for step in plan.subtasks
            ],
        }
