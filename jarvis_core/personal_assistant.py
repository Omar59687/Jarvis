"""Permission-scoped personal tasks and digest-bound action approvals.

Platform adapters are deliberately injected. This module never interprets model
output as authority and never executes a command or browser script.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Callable, Any
from uuid import uuid4

from .storage import AccessDenied, Database, Permission


_KINDS = frozenset({"application", "file", "ui", "browser", "workflow"})
_SENSITIVE_KEY = re.compile(r"(?:password|token|secret|cookie|credential)", re.I)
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
        task_id, now = uuid4().hex, _now()
        with self.db._connection() as connection:
            connection.execute(
                """INSERT INTO personal_assistant_tasks
                (id,workspace_id,principal_id,title,details,due_at,state,created_at,updated_at)
                VALUES (?,?,?,?,?,?,'open',?,?)""",
                (task_id, workspace_id, actor_id, title.strip(), details, due_at, now, now),
            )
            self.db._insert_audit(connection, workspace_id, actor_id, "personal.task.created",
                                  "personal_task", task_id, {"has_due_time": str(due_at is not None).lower()})
            connection.commit()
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
            cursor = connection.execute(
                """UPDATE personal_assistant_tasks SET state='completed',updated_at=?
                WHERE id=? AND workspace_id=? AND principal_id=? AND state='open'""",
                (_now(), task_id, workspace_id, actor_id),
            )
            if cursor.rowcount != 1:
                raise AccessDenied("personal task unavailable")
            self.db._insert_audit(connection, workspace_id, actor_id, "personal.task.completed",
                                  "personal_task", task_id, {})
            connection.commit()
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
            cursor = connection.execute(
                """UPDATE personal_assistant_tasks SET due_at=NULL,updated_at=?
                WHERE id=? AND workspace_id=? AND principal_id=? AND state='open' AND due_at IS NOT NULL""",
                (_now(), task_id, workspace_id, actor_id),
            )
            if cursor.rowcount != 1:
                raise AccessDenied("reminder unavailable")
            self.db._insert_audit(connection, workspace_id, actor_id, "personal.reminder.acknowledged",
                                  "personal_task", task_id, {})
            connection.commit()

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
            connection.execute(
                """INSERT INTO personal_assistant_preferences
                (workspace_id,principal_id,notifications_enabled,timezone,updated_at)
                VALUES (?,?,?,?,?) ON CONFLICT(workspace_id,principal_id) DO UPDATE SET
                notifications_enabled=excluded.notifications_enabled,timezone=excluded.timezone,
                updated_at=excluded.updated_at""",
                (workspace_id, actor_id, int(notifications_enabled), timezone_name, _now()),
            )
            connection.commit()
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
        if action_kind not in _KINDS or not isinstance(request, dict) or len(request) > 32:
            raise ValueError("unsupported action request")
        if any(_SENSITIVE_KEY.search(str(key)) for key in request):
            raise ValueError("sensitive action fields are not accepted")
        encoded = _canonical(request)
        if len(encoded.encode("utf-8")) > 12_000:
            raise ValueError("action request too large")
        action_id, now = uuid4().hex, _now()
        digest = _digest(encoded)
        with self.db._connection() as connection:
            connection.execute(
                """INSERT INTO personal_assistant_actions
                (id,workspace_id,principal_id,action_kind,state,request_json,request_sha256,created_at,updated_at)
                VALUES (?,?,?,?,'pending',?,?,?,?)""",
                (action_id, workspace_id, actor_id, action_kind, encoded, digest, now, now),
            )
            self.db._insert_audit(connection, workspace_id, actor_id, "personal.action.previewed",
                                  "personal_action", action_id, {"kind": action_kind, "sha256": digest})
            connection.commit()
        return {"id": action_id, "kind": action_kind, "request": encoded, "sha256": digest, "state": "pending"}

    def approve_action(
        self, actor_id: str, workspace_id: str, action_id: str, request_sha256: str,
    ) -> dict[str, str]:
        self._require(actor_id, workspace_id, Permission.WRITE)
        with self.db._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """SELECT request_sha256,state FROM personal_assistant_actions
                WHERE id=? AND workspace_id=? AND principal_id=?""",
                (action_id, workspace_id, actor_id),
            ).fetchone()
            if row is None or row["state"] != "pending" or row["request_sha256"] != request_sha256:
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
                """SELECT action_kind,state,request_json,request_sha256,approval_sha256
                FROM personal_assistant_actions WHERE id=? AND workspace_id=? AND principal_id=?""",
                (action_id, workspace_id, actor_id),
            ).fetchone()
            if (row is None or row["state"] != "approved" or
                    row["request_sha256"] != request_sha256 or row["approval_sha256"] != request_sha256):
                raise PermissionError("action is not currently approved")
            self._require(actor_id, workspace_id, Permission.WRITE)
            connection.execute(
                "UPDATE personal_assistant_actions SET state='applying',updated_at=? WHERE id=?",
                (_now(), action_id),
            )
            connection.commit()
        try:
            result = adapter(json.loads(row["request_json"]))
        except BaseException:
            with self.db._connection() as connection:
                connection.execute("UPDATE personal_assistant_actions SET state='interrupted',updated_at=? WHERE id=?",
                                   (_now(), action_id))
                connection.commit()
            raise
        with self.db._connection() as connection:
            connection.execute("UPDATE personal_assistant_actions SET state='applied',updated_at=? WHERE id=?",
                               (_now(), action_id))
            self.db._insert_audit(connection, workspace_id, actor_id, "personal.action.applied",
                                  "personal_action", action_id, {"kind": row["action_kind"]})
            connection.commit()
        return result

    def cancel_action(self, actor_id: str, workspace_id: str, action_id: str) -> None:
        self._require(actor_id, workspace_id, Permission.WRITE)
        with self.db._connection() as connection:
            result = connection.execute(
                """UPDATE personal_assistant_actions SET state='cancelled',updated_at=?
                WHERE id=? AND workspace_id=? AND principal_id=? AND state IN ('pending','approved')""",
                (_now(), action_id, workspace_id, actor_id),
            )
            if result.rowcount != 1:
                raise PermissionError("action cannot be cancelled")
            connection.commit()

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
