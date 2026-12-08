"""Permission-scoped personal tasks and digest-bound action approvals.

Platform adapters are deliberately injected. This module never interprets model
output as authority and never executes a command or browser script.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import secrets
import threading
from typing import Callable, Any
from uuid import uuid4

from .storage import AccessDenied, Database, Permission


_SENSITIVE_KEY = re.compile(r"(?:password|token|secret|cookie|credential)", re.I)
ACTION_APPROVAL_TTL_SECONDS = 300
MAX_ACTIVE_PERSONAL_ACTIONS = 25
_VOICE_CONFIRM_WORDS = (
    "amber", "apricot", "birch", "canyon", "cedar", "cobalt", "comet", "delta",
    "dune", "ember", "fern", "flint", "forest", "frost", "garden", "harbor",
    "hazel", "indigo", "island", "jade", "juniper", "kestrel", "lagoon", "lemon",
    "maple", "meadow", "meteor", "navy", "nectar", "ocean", "olive", "orbit",
    "orchid", "panda", "pebble", "pencil", "pine", "plum", "quartz", "raven",
    "river", "robin", "saffron", "sage", "silver", "spruce", "summit", "thistle",
    "tulip", "umber", "valley", "violet", "willow", "winter", "zephyr", "zinnia",
)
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
        self._ephemeral_lock = threading.RLock()
        self._ephemeral_browser_requests: dict[str, dict[str, Any]] = {}
        self.recover_after_restart()
        self.expire_pending_actions()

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
        """Return due reminders to the authenticated workspace owner."""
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

    def pending_notifications(
        self, actor_id: str, workspace_id: str, *, now: str | None = None, limit: int = 10,
    ) -> list[dict[str, Any]]:
        self._require(actor_id, workspace_id, Permission.READ)
        self._require(actor_id, workspace_id, Permission.WRITE)
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("notification limit must be between 1 and 20")
        with self.db._connection() as connection:
            rows = connection.execute(
                """SELECT t.id,t.title,t.due_at FROM personal_assistant_tasks t
                JOIN personal_assistant_preferences p
                  ON p.workspace_id=t.workspace_id AND p.principal_id=t.principal_id
                WHERE t.workspace_id=? AND t.principal_id=? AND t.state='open'
                  AND t.due_at IS NOT NULL AND t.due_at<=? AND t.notification_sent_at IS NULL
                  AND p.notifications_enabled=1
                ORDER BY t.due_at,t.id LIMIT ?""",
                (workspace_id, actor_id, now or _now(), limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def notification_scopes(self, actor_id: str) -> tuple[str, ...]:
        """List only this principal's opted-in workspaces with current access."""
        with self.db._connection() as connection:
            rows = connection.execute(
                """SELECT p.workspace_id FROM personal_assistant_preferences p
                JOIN workspace_permissions r ON r.workspace_id=p.workspace_id
                  AND r.principal_id=p.principal_id AND r.permission=?
                JOIN workspace_permissions w ON w.workspace_id=p.workspace_id
                  AND w.principal_id=p.principal_id AND w.permission=?
                WHERE p.principal_id=? AND p.notifications_enabled=1
                ORDER BY p.workspace_id LIMIT 100""",
                (Permission.READ.value, Permission.WRITE.value, actor_id),
            ).fetchall()
        return tuple(row["workspace_id"] for row in rows)

    def mark_notification_delivered(self, actor_id: str, workspace_id: str, task_id: str) -> bool:
        self._require(actor_id, workspace_id, Permission.WRITE)
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                Database._require_access(connection, actor_id, workspace_id, Permission.READ)
                cursor = connection.execute(
                    """UPDATE personal_assistant_tasks SET notification_sent_at=?,updated_at=?
                    WHERE id=? AND workspace_id=? AND principal_id=? AND state='open'
                    AND due_at IS NOT NULL AND due_at<=? AND notification_sent_at IS NULL
                    AND EXISTS (SELECT 1 FROM personal_assistant_preferences p
                        WHERE p.workspace_id=? AND p.principal_id=? AND p.notifications_enabled=1)""",
                    (_now(), _now(), task_id, workspace_id, actor_id, _now(), workspace_id, actor_id),
                )
                if cursor.rowcount == 1:
                    self.db._insert_audit(
                        connection, workspace_id, actor_id, "personal.reminder.notified",
                        "personal_task", task_id, {"channel": "windows_native"},
                    )
                self.db._commit(connection)
                return cursor.rowcount == 1
            except Exception:
                self.db._rollback(connection)
                raise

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
        if action_kind not in {"application", "ui", "browser", "file"} or not isinstance(request, dict) or len(request) > 8:
            raise ValueError("unsupported action request")
        if action_kind == "browser":
            if (set(request) != {"origin", "url", "steps"}
                    or not isinstance(request.get("origin"), str)
                    or not isinstance(request.get("url"), str)
                    or not isinstance(request.get("steps"), list)):
                raise ValueError("browser action request is invalid")
        elif action_kind == "file":
            if (set(request) != {"root_id", "relative_path", "operation", "before_exists",
                                 "before_sha256", "before_content", "after_content"}
                    or not isinstance(request.get("root_id"), str)
                    or not re.fullmatch(r"[0-9a-f]{32}", request["root_id"])
                    or not isinstance(request.get("relative_path"), str)
                    or request.get("operation") not in {"write", "delete", "mkdir", "rmdir"}
                    or type(request.get("before_exists")) is not bool
                    or (request.get("before_sha256") is not None
                        and not re.fullmatch(r"[0-9a-f]{64}", str(request["before_sha256"])))
                    or (request.get("before_content") is not None
                        and not isinstance(request.get("before_content"), str))
                    or (request.get("after_content") is not None
                        and not isinstance(request.get("after_content"), str))):
                raise ValueError("approved-folder action request is invalid")
        elif action_kind in {"application", "ui"}:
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
        elif action_kind == "ui":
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
        ephemeral_payload = action_kind == "browser" and any(
            isinstance(step, dict) and "value" in step
            for step in request["steps"]
        )
        stored_request = request
        if ephemeral_payload:
            stored_request = json.loads(encoded)
            for step in stored_request["steps"]:
                if "value" in step:
                    step["value"] = ""
        stored_encoded = _canonical(stored_request)
        action_id, now = uuid4().hex, _now()
        expires = (datetime.now(timezone.utc) + timedelta(
            seconds=ACTION_APPROVAL_TTL_SECONDS)).isoformat(timespec="microseconds")
        digest = _action_digest(action_kind, encoded)
        voice_phrase = "confirm action " + " ".join(secrets.choice(_VOICE_CONFIRM_WORDS) for _ in range(6))
        voice_phrase_sha256 = _digest(f"{action_id}:{voice_phrase}")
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
                (id,workspace_id,principal_id,action_kind,state,request_json,request_sha256,created_at,updated_at,expires_at,voice_confirmation_sha256,ephemeral_payload)
                VALUES (?,?,?,?,'pending',?,?,?,?,?,?,?)""",
                (action_id, workspace_id, actor_id, action_kind, stored_encoded, digest, now, now, expires,
                 voice_phrase_sha256, int(ephemeral_payload)),
            )
            self.db._insert_audit(connection, workspace_id, actor_id, "personal.action.previewed",
                                  "personal_action", action_id, {"kind": action_kind, "sha256": digest})
            self.db._commit(connection)
        if ephemeral_payload:
            with self._ephemeral_lock:
                self._ephemeral_browser_requests[action_id] = json.loads(encoded)
        return {
            "id": action_id, "kind": action_kind, "request": encoded,
            "sha256": digest, "state": "pending",
            "voice_confirmation_phrase": voice_phrase,
        }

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
                """UPDATE personal_assistant_actions SET state='approved',approval_sha256=?,
                voice_confirmation_sha256=NULL,updated_at=?
                WHERE id=? AND workspace_id=? AND principal_id=? AND state='pending'""",
                (request_sha256, _now(), action_id, workspace_id, actor_id),
            )
            self.db._insert_audit(connection, workspace_id, actor_id, "personal.action.approved",
                                  "personal_action", action_id, {"sha256": request_sha256})
            connection.commit()
        return {"id": action_id, "state": "approved", "sha256": request_sha256}

    def approve_action_by_voice(
        self, actor_id: str, workspace_id: str, action_id: str, transcript: str,
    ) -> dict[str, str]:
        self._require(actor_id, workspace_id, Permission.WRITE)
        if not isinstance(transcript, str) or len(transcript) > 256:
            raise PermissionError("voice confirmation did not match")
        normalized = " ".join(re.findall(r"[a-z0-9]+", transcript.casefold()))
        transcript_digest = _digest(f"{action_id}:{normalized}")
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                Database._require_access(connection, actor_id, workspace_id, Permission.READ)
                Database._require_access(connection, actor_id, workspace_id, Permission.WRITE)
                row = connection.execute(
                    """SELECT request_sha256,voice_confirmation_sha256,expires_at,state
                    FROM personal_assistant_actions
                    WHERE id=? AND workspace_id=? AND principal_id=?""",
                    (action_id, workspace_id, actor_id),
                ).fetchone()
                if (row is None or row["state"] != "pending"
                        or not row["voice_confirmation_sha256"]
                        or not secrets.compare_digest(row["voice_confirmation_sha256"], transcript_digest)
                        or row["expires_at"] <= _now()):
                    raise PermissionError("voice confirmation did not match")
                cursor = connection.execute(
                    """UPDATE personal_assistant_actions SET state='approved',approval_sha256=?,
                    voice_confirmation_sha256=NULL,updated_at=?
                    WHERE id=? AND workspace_id=? AND principal_id=? AND state='pending'""",
                    (row["request_sha256"], _now(), action_id, workspace_id, actor_id),
                )
                if cursor.rowcount != 1:
                    raise PermissionError("voice confirmation is stale")
                self.db._insert_audit(
                    connection, workspace_id, actor_id, "personal.action.voice_approved",
                    "personal_action", action_id, {"sha256": row["request_sha256"]},
                )
                self.db._commit(connection)
            except Exception:
                self.db._rollback(connection)
                raise
        return {"id": action_id, "state": "approved", "sha256": row["request_sha256"]}

    def apply_action(
        self, actor_id: str, workspace_id: str, action_id: str, request_sha256: str,
        adapter: Callable[[str, dict[str, Any]], Any],
    ) -> Any:
        self._require(actor_id, workspace_id, Permission.WRITE)
        with self.db._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """SELECT action_kind,state,request_json,request_sha256,approval_sha256,expires_at,ephemeral_payload
                FROM personal_assistant_actions WHERE id=? AND workspace_id=? AND principal_id=?""",
                (action_id, workspace_id, actor_id),
            ).fetchone()
            if (row is None or row["state"] != "approved" or
                    row["request_sha256"] != request_sha256 or row["approval_sha256"] != request_sha256
                    or row["expires_at"] <= _now()):
                raise PermissionError("action is not currently approved")
            if row["action_kind"] not in {"application", "ui", "browser", "file"}:
                raise PermissionError("action kind is not dispatchable")
            if row["ephemeral_payload"]:
                with self._ephemeral_lock:
                    request = self._ephemeral_browser_requests.get(action_id)
                if request is None:
                    raise PermissionError("ephemeral browser action is unavailable after recovery")
            else:
                request = json.loads(row["request_json"])
            if _action_digest(row["action_kind"], _canonical(request)) != request_sha256:
                raise PermissionError("action preview digest is invalid")
            if (row["action_kind"] == "application"
                    and request.get("operation") not in {"launch", "close"}):
                raise PermissionError("application operation does not match approval kind")
            if (row["action_kind"] == "ui"
                    and request.get("operation") not in {"invoke", "toggle"}):
                raise PermissionError("UI operation does not match approval kind")
            if (row["action_kind"] == "browser"
                    and set(request) != {"origin", "url", "steps"}):
                raise PermissionError("browser request does not match approval kind")
            if (row["action_kind"] == "file"
                    and set(request) != {"root_id", "relative_path", "operation", "before_exists",
                                         "before_sha256", "before_content", "after_content"}):
                raise PermissionError("file request does not match approval kind")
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
                result = adapter(row["action_kind"], request)
                connection.execute(
                    """UPDATE personal_assistant_actions SET state='applied',request_json='{}',
                    voice_confirmation_sha256=NULL,updated_at=? WHERE id=? AND state='applying'""",
                    (_now(), action_id),
                )
                self.db._insert_audit(connection, workspace_id, actor_id, "personal.action.applied",
                                      "personal_action", action_id, {"kind": row["action_kind"]})
                self.db._commit(connection)
        except BaseException:
            with self._ephemeral_lock:
                self._ephemeral_browser_requests.pop(action_id, None)
            with self.db._connection() as connection:
                if row["action_kind"] == "file":
                    connection.execute(
                        """UPDATE personal_assistant_actions SET state='interrupted',updated_at=?
                        WHERE id=?""", (_now(), action_id),
                    )
                else:
                    connection.execute(
                        """UPDATE personal_assistant_actions SET state='interrupted',
                        request_json='{}',voice_confirmation_sha256=NULL,updated_at=? WHERE id=?""",
                        (_now(), action_id),
                    )
                connection.commit()
            raise
        if row["ephemeral_payload"]:
            with self._ephemeral_lock:
                self._ephemeral_browser_requests.pop(action_id, None)
        return result

    def cancel_action(self, actor_id: str, workspace_id: str, action_id: str) -> None:
        self._require(actor_id, workspace_id, Permission.WRITE)
        with self.db._connection() as connection:
            self.db._begin(connection)
            try:
                result = connection.execute(
                    """UPDATE personal_assistant_actions SET state='cancelled',request_json='{}',
                    voice_confirmation_sha256=NULL,updated_at=?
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
        with self._ephemeral_lock:
            self._ephemeral_browser_requests.pop(action_id, None)

    def recover_after_restart(self) -> int:
        with self.db._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            ephemeral_rows = connection.execute(
                """SELECT id FROM personal_assistant_actions WHERE ephemeral_payload=1
                AND state IN ('pending','approved','applying')"""
            ).fetchall()
            ephemeral = connection.execute(
                """UPDATE personal_assistant_actions SET state='interrupted',request_json='{}',
                voice_confirmation_sha256=NULL,updated_at=?
                WHERE ephemeral_payload=1 AND state IN ('pending','approved','applying')""",
                (_now(),),
            )
            cursor = connection.execute(
                """UPDATE personal_assistant_actions SET state='interrupted',updated_at=?
                WHERE state='applying' AND ephemeral_payload=0""",
                (_now(),),
            )
            connection.commit()
        with self._ephemeral_lock:
            for row in ephemeral_rows:
                self._ephemeral_browser_requests.pop(row["id"], None)
        return cursor.rowcount + ephemeral.rowcount

    def expire_pending_actions(self, *, now: str | None = None, limit: int = 100) -> int:
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("expiry batch limit is invalid")
        cutoff = now or _now()
        with self.db._connection() as connection:
            self.db._begin(connection)
            rows = connection.execute(
                """SELECT id,workspace_id,principal_id,action_kind,request_sha256
                FROM personal_assistant_actions
                WHERE state IN ('pending','approved') AND expires_at<=?
                ORDER BY expires_at,id LIMIT ?""",
                (cutoff, limit),
            ).fetchall()
            for row in rows:
                connection.execute(
                    """UPDATE personal_assistant_actions SET state='rejected',request_json='{}',
                    voice_confirmation_sha256=NULL,updated_at=? WHERE id=? AND state IN ('pending','approved')""",
                    (cutoff, row["id"]),
                )
                self.db._insert_audit(
                    connection, row["workspace_id"], row["principal_id"],
                    "personal.action.expired", "personal_action", row["id"],
                    {"kind": row["action_kind"], "sha256": row["request_sha256"]},
                )
            self.db._commit(connection)
        with self._ephemeral_lock:
            for row in rows:
                self._ephemeral_browser_requests.pop(row["id"], None)
        return len(rows)

    def get_interrupted_action(
        self, actor_id: str, workspace_id: str, action_id: str,
    ) -> dict[str, Any]:
        self._require(actor_id, workspace_id, Permission.READ)
        with self.db._connection() as connection:
            row = connection.execute(
                """SELECT id,action_kind,state,request_json,request_sha256,updated_at
                FROM personal_assistant_actions
                WHERE id=? AND workspace_id=? AND principal_id=? AND state='interrupted'""",
                (action_id, workspace_id, actor_id),
            ).fetchone()
        if row is None or row["action_kind"] != "file":
            raise AccessDenied("interrupted file action unavailable")
        return {
            "id": row["id"], "action_kind": row["action_kind"], "state": row["state"],
            "request": json.loads(row["request_json"]), "sha256": row["request_sha256"],
            "updated_at": row["updated_at"],
        }

    def list_interrupted_file_actions(
        self, actor_id: str, workspace_id: str, *, limit: int = 20,
    ) -> list[dict[str, Any]]:
        self._require(actor_id, workspace_id, Permission.READ)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("limit must be between 1 and 50")
        with self.db._connection() as connection:
            rows = connection.execute(
                """SELECT id,request_json,request_sha256,updated_at
                FROM personal_assistant_actions
                WHERE workspace_id=? AND principal_id=? AND action_kind='file'
                AND state='interrupted' ORDER BY updated_at DESC,id LIMIT ?""",
                (workspace_id, actor_id, limit),
            ).fetchall()
        return [
            {"id": row["id"], "request": json.loads(row["request_json"]),
             "sha256": row["request_sha256"], "updated_at": row["updated_at"]}
            for row in rows
        ]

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
