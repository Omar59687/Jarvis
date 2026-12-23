"""M13-E workflow step executors for curated skills and consequential computer tools.

Wraps existing trusted Jarvis domain services without duplicating approval,
origin-grant, approved-root, or application-allowlist logic:
- Curated skills are read-only, SHA-256 verified, and always framed as untrusted
  non-executable reference data.
- File, browser, and desktop application/UI steps always preview through
  PersonalAssistantService, require authenticated click approval bound to the
  exact preview digest, and fence execution to the owning workflow step.
- Voice confirmation remains disabled.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Mapping

from .intent_routing import (
    IntentCatalog,
    IntentRoutingError,
    MAX_INTENT_PATH_CHARS,
)
from .m12d_intelligence import M12DIntelligenceService
from .personal_assistant import PersonalAssistantService
from .personal_browser import (
    MAX_BROWSER_STEPS,
    MAX_BROWSER_URL_CHARS,
    PersonalBrowserError,
    PlaywrightBrowserAdapter,
)
from .personal_files import (
    ApprovedFolderMutationAdapter,
    MAX_PERSONAL_FILE_BYTES,
    PersonalFolderError,
)
from .storage import AccessDenied, Database, Permission
from .windows_automation import (
    PersonalActionDispatcher,
    WindowsAutomationError,
    WindowsUIAutomationAdapter,
)
from .workflow_supervisor import (
    ExecutorRegistry,
    StepExecutionContext,
    StepOutcome,
)


MAX_SKILL_LIST_ITEMS = 50
MAX_SKILL_LIST_JSON_BYTES = 12_000
MAX_SKILL_CONTENT_CHARS = 8_000
MAX_BROWSER_STEPS_JSON_BYTES = 12_000
MAX_BROWSER_SNAPSHOT_RESULT_CHARS = 8_000
MAX_PROCESS_ID = 2_147_483_647

_HEX32_RE = re.compile(r"[0-9a-f]{32}\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_APP_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_POSITIVE_INT_RE = re.compile(r"[1-9][0-9]{0,9}\Z")
_SAFE_CODE_RE = re.compile(r"[a-z0-9_]{1,64}\Z")
_FILE_OPERATIONS = frozenset({"write", "delete", "mkdir", "rmdir"})
_APP_OPERATIONS = frozenset({"launch", "close"})
_UI_OPERATIONS = frozenset(WindowsUIAutomationAdapter.OPERATIONS)

_PERMISSION_ERROR_CODES = {
    "voice action authorization is disabled": "voice_confirmation_disabled",
    "action approval is stale or unavailable": "action_approval_stale_or_unavailable",
    "action is not currently approved": "action_not_approved",
    "ephemeral browser action is unavailable after recovery": "ephemeral_browser_action_unavailable",
    "action preview digest is invalid": "approval_digest_mismatch",
    "action authorization changed before dispatch": "action_authorization_changed",
}


def _safe_error_code(exc: Exception, default: str) -> str:
    raw = str(exc).strip()
    if raw in _PERMISSION_ERROR_CODES:
        return _PERMISSION_ERROR_CODES[raw]
    if _SAFE_CODE_RE.fullmatch(raw):
        return raw
    return default


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise IntentRoutingError("arguments_invalid")
        out[key] = value
    return out


def _reject_json_constant(_value: str) -> None:
    raise IntentRoutingError("arguments_invalid")


def _parse_steps_json(raw: object) -> list[dict[str, Any]]:
    if (not isinstance(raw, str) or not raw.strip() or "\x00" in raw
            or len(raw.encode("utf-8")) > MAX_BROWSER_STEPS_JSON_BYTES):
        raise IntentRoutingError("arguments_invalid")
    try:
        parsed = json.loads(
            raw,
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except IntentRoutingError:
        raise
    except (json.JSONDecodeError, TypeError, ValueError):
        raise IntentRoutingError("arguments_invalid") from None
    if not isinstance(parsed, list) or not 1 <= len(parsed) <= MAX_BROWSER_STEPS:
        raise IntentRoutingError("arguments_invalid")
    if any(not isinstance(item, dict) for item in parsed):
        raise IntentRoutingError("arguments_invalid")
    return parsed


def _parse_process_id(value: object) -> int:
    if type(value) is int:
        if 1 <= value <= MAX_PROCESS_ID:
            return value
        raise IntentRoutingError("arguments_invalid")
    if isinstance(value, str) and _POSITIVE_INT_RE.fullmatch(value):
        parsed = int(value)
        if 1 <= parsed <= MAX_PROCESS_ID:
            return parsed
    raise IntentRoutingError("arguments_invalid")


def _verify_workflow_action_ownership(
    database: Database,
    context: StepExecutionContext,
    *,
    action_id: str,
    sha256: str,
) -> str | None:
    """Ensure the approved personal action belongs to this exact workflow step and digest."""
    if (not isinstance(action_id, str) or not _HEX32_RE.fullmatch(action_id)
            or not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256)):
        return "approval_digest_mismatch"
    with database._connection() as connection:
        row = connection.execute(
            """SELECT s.personal_action_id, s.approval_sha256, s.state,
                      r.workspace_id, r.principal_id
               FROM workflow_steps s
               JOIN workflow_runs r ON r.id = s.run_id
               WHERE s.id = ? AND s.run_id = ?""",
            (context.step_id, context.run_id),
        ).fetchone()
    if row is None:
        return "workflow_action_ownership_mismatch"
    if (row["workspace_id"] != context.workspace_id
            or row["principal_id"] != context.actor_id
            or row["personal_action_id"] != action_id
            or row["approval_sha256"] != sha256):
        return "workflow_action_ownership_mismatch"
    if row["state"] not in {"running", "awaiting_approval"}:
        return "action_replay_denied"
    return None


def _workflow_ownership_metadata(context: StepExecutionContext) -> dict[str, object]:
    return {
        "workflow_run_id": context.run_id,
        "workflow_step_id": context.step_id,
        "workflow_step_key": context.step_key,
        "standalone_confirm_allowed": False,
    }


def _sanitize_preview(
    preview: Mapping[str, Any],
    *,
    ephemeral_payload: bool = False,
    redact_browser_values: bool = False,
) -> dict[str, object]:
    """Strip voice confirmation phrases and ephemeral browser fill values from stored results."""
    sanitized: dict[str, object] = {
        "id": preview["id"],
        "kind": preview["kind"],
        "sha256": preview["sha256"],
        "state": preview["state"],
        "ephemeral_payload": bool(ephemeral_payload),
        "voice_confirmation_allowed": False,
        "approval_mode": "authenticated_click_only",
    }
    raw_request = preview.get("request")
    if isinstance(raw_request, str):
        try:
            parsed = json.loads(raw_request)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            if redact_browser_values and isinstance(parsed.get("steps"), list):
                redacted_steps = []
                for step in parsed["steps"]:
                    if isinstance(step, dict):
                        item = dict(step)
                        if "value" in item:
                            item["value"] = ""
                        redacted_steps.append(item)
                parsed = {**parsed, "steps": redacted_steps}
            sanitized["request_summary"] = parsed
    return sanitized


def _build_file_recovery_preview(
    file_request: Mapping[str, Any],
    file_preview: Mapping[str, Any],
) -> dict[str, object]:
    operation = str(file_request["operation"])
    before_exists = bool(file_request["before_exists"])
    if operation == "write":
        restore_operation = "write" if before_exists else "delete"
    elif operation == "delete":
        restore_operation = "write"
    elif operation == "mkdir":
        restore_operation = "rmdir"
    else:
        restore_operation = "mkdir"
    return {
        "reversible": True,
        "operation": operation,
        "restore_operation": restore_operation,
        "before_exists": before_exists,
        "before_sha256": file_preview.get("before_sha256"),
        "after_sha256": file_preview.get("after_sha256"),
        "recovery_mechanism": "atomic_file_replace_or_single_empty_directory_operation",
    }


def _bound_file_preview(file_preview: Mapping[str, Any]) -> dict[str, object]:
    out: dict[str, object] = {
        "root_id": file_preview.get("root_id"),
        "relative_path": file_preview.get("relative_path"),
        "operation": file_preview.get("operation"),
        "before_sha256": file_preview.get("before_sha256"),
        "after_sha256": file_preview.get("after_sha256"),
    }
    for key in ("before_content", "after_content"):
        val = file_preview.get(key)
        if isinstance(val, str):
            out[key] = val[:MAX_PERSONAL_FILE_BYTES]
        else:
            out[key] = None
    return out


class SkillListStepExecutor:
    """Read-only listing of approved curated skills framed as untrusted reference data."""

    step_kind = "skill.list"
    idempotent = True
    requires_approval = False
    required_permission = Permission.READ

    def __init__(self, m12d: M12DIntelligenceService | None) -> None:
        self._m12d = m12d

    def validate_arguments(
        self, arguments: Mapping[str, Any], catalog: IntentCatalog,
    ) -> dict[str, str]:
        if not isinstance(arguments, Mapping) or arguments:
            raise IntentRoutingError("arguments_invalid")
        return {}

    def execute(self, context: StepExecutionContext) -> StepOutcome:
        if self._m12d is None:
            return StepOutcome(status="failed", error_code="skill_service_unavailable")
        self._m12d.db.require_access(context.actor_id, context.workspace_id, Permission.READ)
        raw_skills = self._m12d.list_skills(
            context.actor_id, context.workspace_id, include_pending=False,
        )
        items: list[dict[str, object]] = []
        used_bytes = 0
        truncated = len(raw_skills) > MAX_SKILL_LIST_ITEMS
        for entry in raw_skills[:MAX_SKILL_LIST_ITEMS]:
            if entry.get("status") != "approved":
                continue
            item: dict[str, object] = {
                "id": entry["id"],
                "skill_key": entry["skill_key"],
                "version": entry["version"],
                "name": str(entry["name"])[:160],
                "summary": str(entry["summary"])[:240],
                "content_sha256": entry["content_sha256"],
                "provenance": entry.get("provenance", {}),
                "status": "approved",
                "trusted_instructions": False,
                "executable": False,
            }
            encoded_len = len(
                json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            )
            if used_bytes + encoded_len > MAX_SKILL_LIST_JSON_BYTES:
                truncated = True
                break
            items.append(item)
            used_bytes += encoded_len
        return StepOutcome(
            status="succeeded",
            linked_entity_id=context.workspace_id,
            result={
                "skills": items,
                "count": len(items),
                "total_count": len(raw_skills),
                "truncated": truncated,
                "trusted_instructions": False,
                "executable": False,
                "reference_data_only": True,
                "summary": (
                    f"Listed {len(items)} approved skill(s) as untrusted non-executable reference data."
                ),
            },
        )

    def apply_approval(
        self, context: StepExecutionContext, *, action_id: str, sha256: str,
    ) -> StepOutcome:
        raise NotImplementedError("read-only skill listing step does not accept approval")


class SkillGetStepExecutor:
    """Read-only SHA-256 verified retrieval of an approved skill as untrusted reference data."""

    step_kind = "skill.get"
    idempotent = True
    requires_approval = False
    required_permission = Permission.READ

    def __init__(self, m12d: M12DIntelligenceService | None) -> None:
        self._m12d = m12d

    def validate_arguments(
        self, arguments: Mapping[str, Any], catalog: IntentCatalog,
    ) -> dict[str, str]:
        if not isinstance(arguments, Mapping) or set(arguments) != {"skill_id"}:
            raise IntentRoutingError("arguments_invalid")
        skill_id = arguments["skill_id"]
        if not isinstance(skill_id, str) or not _HEX32_RE.fullmatch(skill_id):
            raise IntentRoutingError("arguments_invalid")
        return {"skill_id": skill_id}

    def execute(self, context: StepExecutionContext) -> StepOutcome:
        if self._m12d is None:
            return StepOutcome(status="failed", error_code="skill_service_unavailable")
        self._m12d.db.require_access(context.actor_id, context.workspace_id, Permission.READ)
        skill_id = context.arguments["skill_id"]
        try:
            skill = self._m12d.get_skill(context.actor_id, context.workspace_id, skill_id)
        except AccessDenied:
            if not self._m12d.db.check_access(
                context.actor_id, context.workspace_id, Permission.READ,
            ):
                raise
            return StepOutcome(status="failed", error_code="skill_unavailable")
        except ValueError as exc:
            return StepOutcome(
                status="failed",
                error_code=_safe_error_code(exc, "skill_digest_mismatch"),
            )

        status = skill.get("status")
        if status == "revoked":
            return StepOutcome(status="failed", error_code="skill_revoked")
        if status != "approved":
            return StepOutcome(status="failed", error_code="skill_not_approved")

        content = skill.get("content_markdown")
        expected_sha = skill.get("content_sha256")
        if (not isinstance(content, str) or not isinstance(expected_sha, str)
                or not _SHA256_RE.fullmatch(expected_sha)
                or hashlib.sha256(content.encode("utf-8")).hexdigest() != expected_sha):
            return StepOutcome(status="failed", error_code="skill_digest_mismatch")

        bounded_content = content[:MAX_SKILL_CONTENT_CHARS]
        content_truncated = len(content) > MAX_SKILL_CONTENT_CHARS
        return StepOutcome(
            status="succeeded",
            linked_entity_id=str(skill["id"]),
            result={
                "id": skill["id"],
                "skill_key": skill["skill_key"],
                "version": skill["version"],
                "name": str(skill["name"])[:160],
                "summary": str(skill["summary"])[:240],
                "status": "approved",
                "content_sha256": expected_sha,
                "content_markdown_untrusted": bounded_content,
                "content_truncated": content_truncated,
                "content_length_chars": len(content),
                "provenance": skill.get("provenance", {}),
                "integrity_verified": True,
                "trusted_instructions": False,
                "executable": False,
                "reference_data_only": True,
            },
        )

    def apply_approval(
        self, context: StepExecutionContext, *, action_id: str, sha256: str,
    ) -> StepOutcome:
        raise NotImplementedError("read-only skill get step does not accept approval")


class ConsequentialFileStepExecutor:
    """Approval-gated approved-root file/folder mutation (write, delete, mkdir, rmdir)."""

    step_kind = "file.mutate"
    idempotent = False
    requires_approval = True
    required_permission = Permission.WRITE

    def __init__(
        self,
        *,
        assistant: PersonalAssistantService | None,
        folder_adapter: ApprovedFolderMutationAdapter | None,
        action_dispatcher: PersonalActionDispatcher | None = None,
    ) -> None:
        self._assistant = assistant
        self._folder_adapter = folder_adapter
        self._action_dispatcher = action_dispatcher

    def validate_arguments(
        self, arguments: Mapping[str, Any], catalog: IntentCatalog,
    ) -> dict[str, str]:
        if not isinstance(arguments, Mapping):
            raise IntentRoutingError("arguments_invalid")
        operation = arguments.get("operation")
        if operation not in _FILE_OPERATIONS:
            raise IntentRoutingError("arguments_invalid")
        expected_keys = (
            {"root_id", "relative_path", "operation", "content"}
            if operation == "write"
            else {"root_id", "relative_path", "operation"}
        )
        if set(arguments) != expected_keys:
            raise IntentRoutingError("arguments_invalid")
        root_id = arguments["root_id"]
        rel = arguments["relative_path"]
        if not isinstance(root_id, str) or root_id not in catalog.folder_roots:
            raise IntentRoutingError("resource_not_authorized")
        if root_id in catalog.ambiguous_folder_roots:
            raise IntentRoutingError("resource_ambiguous")
        if (not isinstance(rel, str) or not rel.strip()
                or len(rel) > MAX_INTENT_PATH_CHARS or "\x00" in rel):
            raise IntentRoutingError("arguments_invalid")
        cleaned: dict[str, str] = {
            "root_id": root_id,
            "relative_path": rel.strip(),
            "operation": operation,
        }
        if operation == "write":
            content = arguments["content"]
            if (not isinstance(content, str) or "\x00" in content
                    or len(content.encode("utf-8")) > MAX_PERSONAL_FILE_BYTES):
                raise IntentRoutingError("arguments_invalid")
            cleaned["content"] = content
        return cleaned

    def execute(self, context: StepExecutionContext) -> StepOutcome:
        if self._assistant is None or self._folder_adapter is None:
            return StepOutcome(status="failed", error_code="file_service_unavailable")
        self._assistant.db.require_access(context.actor_id, context.workspace_id, Permission.WRITE)
        prepare_input: dict[str, Any] = {
            "root_id": context.arguments["root_id"],
            "relative_path": context.arguments["relative_path"],
            "operation": context.arguments["operation"],
        }
        if context.arguments["operation"] == "write":
            prepare_input["content"] = context.arguments["content"]
        try:
            file_request, file_preview = self._folder_adapter.prepare(
                context.actor_id, context.workspace_id, prepare_input,
            )
            preview = self._assistant.preview_action(
                context.actor_id, context.workspace_id, "file", file_request,
            )
        except PersonalFolderError as exc:
            return StepOutcome(
                status="failed",
                error_code=_safe_error_code(exc, "personal_file_request_invalid"),
            )
        except ValueError:
            return StepOutcome(status="failed", error_code="personal_file_preview_rejected")

        recovery_preview = _build_file_recovery_preview(file_request, file_preview)
        op = context.arguments["operation"]
        rel = file_preview["relative_path"]
        return StepOutcome(
            status="awaiting_approval",
            personal_action_id=preview["id"],
            approval_sha256=preview["sha256"],
            result={
                "preview": _sanitize_preview(preview),
                "file_preview": _bound_file_preview(file_preview),
                "recovery_preview": recovery_preview,
                "workflow_ownership": _workflow_ownership_metadata(context),
                "summary": (
                    f"Awaiting authenticated click approval to {op} '{rel}'."
                ),
            },
        )

    def apply_approval(
        self, context: StepExecutionContext, *, action_id: str, sha256: str,
    ) -> StepOutcome:
        if (self._assistant is None
                or (self._action_dispatcher is None and self._folder_adapter is None)):
            return StepOutcome(status="failed", error_code="file_service_unavailable")
        self._assistant.db.require_access(context.actor_id, context.workspace_id, Permission.WRITE)
        ownership_error = _verify_workflow_action_ownership(
            self._assistant.db, context, action_id=action_id, sha256=sha256,
        )
        if ownership_error is not None:
            return StepOutcome(status="failed", error_code=ownership_error)

        def _apply_cb(kind: str, request: dict[str, Any]) -> dict[str, Any]:
            if (self._action_dispatcher is not None
                    and self._action_dispatcher.files is not None):
                return self._action_dispatcher.dispatch(
                    kind,
                    request,
                    approval_verified=True,
                    actor_id=context.actor_id,
                    workspace_id=context.workspace_id,
                )
            if self._folder_adapter is None:
                raise PersonalFolderError("personal_file_adapter_unavailable")
            return self._folder_adapter.apply(
                context.actor_id, context.workspace_id, request, approval_verified=True,
            )

        try:
            self._assistant.approve_action(
                context.actor_id, context.workspace_id, action_id, sha256,
            )
            applied = self._assistant.apply_action(
                context.actor_id, context.workspace_id, action_id, sha256, _apply_cb,
            )
        except AccessDenied:
            raise
        except PermissionError as exc:
            return StepOutcome(
                status="failed",
                error_code=_safe_error_code(exc, "action_approval_rejected"),
            )
        except (PersonalFolderError, WindowsAutomationError) as exc:
            return StepOutcome(
                status="failed",
                error_code=_safe_error_code(exc, "personal_file_operation_rejected"),
            )

        op = context.arguments["operation"]
        rel = context.arguments["relative_path"]
        return StepOutcome(
            status="succeeded",
            linked_entity_id=action_id,
            result={
                "applied": applied,
                "operation": op,
                "relative_path": rel,
                "workflow_ownership": _workflow_ownership_metadata(context),
                "summary": f"Applied file operation '{op}' on '{rel}' after authenticated approval.",
            },
        )


class ConsequentialBrowserStepExecutor:
    """Approval-gated origin-authorized browser workflow step with ephemeral fill payloads."""

    step_kind = "browser.action"
    idempotent = False
    requires_approval = True
    required_permission = Permission.WRITE

    def __init__(
        self,
        *,
        assistant: PersonalAssistantService | None,
        browser_adapter: PlaywrightBrowserAdapter | None,
        action_dispatcher: PersonalActionDispatcher | None = None,
    ) -> None:
        self._assistant = assistant
        self._browser_adapter = browser_adapter
        self._action_dispatcher = action_dispatcher

    def validate_arguments(
        self, arguments: Mapping[str, Any], catalog: IntentCatalog,
    ) -> dict[str, str]:
        if (not isinstance(arguments, Mapping)
                or set(arguments) != {"origin", "url", "steps_json"}):
            raise IntentRoutingError("arguments_invalid")
        origin = arguments["origin"]
        url = arguments["url"]
        if (not isinstance(origin, str) or not origin.strip()
                or len(origin) > 512 or "\x00" in origin):
            raise IntentRoutingError("arguments_invalid")
        if (not isinstance(url, str) or not url.strip()
                or len(url) > MAX_BROWSER_URL_CHARS or "\x00" in url):
            raise IntentRoutingError("arguments_invalid")
        steps = _parse_steps_json(arguments["steps_json"])
        canonical_steps = json.dumps(steps, ensure_ascii=False, separators=(",", ":"))
        return {
            "origin": origin.strip(),
            "url": url.strip(),
            "steps_json": canonical_steps,
        }

    def execute(self, context: StepExecutionContext) -> StepOutcome:
        if self._assistant is None or self._browser_adapter is None:
            return StepOutcome(status="failed", error_code="browser_service_unavailable")
        self._assistant.db.require_access(context.actor_id, context.workspace_id, Permission.WRITE)
        try:
            raw_steps = _parse_steps_json(context.arguments["steps_json"])
        except IntentRoutingError:
            return StepOutcome(status="failed", error_code="browser_step_invalid")
        raw_request = {
            "origin": context.arguments["origin"],
            "url": context.arguments["url"],
            "steps": raw_steps,
        }
        try:
            origin, canonical_url, validated_steps = self._browser_adapter.validate_request(
                context.actor_id, context.workspace_id, raw_request,
            )
        except AccessDenied:
            if not self._assistant.db.check_access(
                context.actor_id, context.workspace_id, Permission.READ,
            ):
                raise
            return StepOutcome(status="failed", error_code="browser_origin_not_approved")
        except PersonalBrowserError as exc:
            return StepOutcome(
                status="failed",
                error_code=_safe_error_code(exc, "browser_request_rejected"),
            )

        browser_request: dict[str, Any] = {
            "origin": origin,
            "url": canonical_url,
            "steps": [dict(step) for step in validated_steps],
        }
        ephemeral = any("value" in step for step in validated_steps)
        try:
            preview = self._assistant.preview_action(
                context.actor_id, context.workspace_id, "browser", browser_request,
            )
        except ValueError:
            return StepOutcome(status="failed", error_code="browser_action_preview_rejected")

        return StepOutcome(
            status="awaiting_approval",
            personal_action_id=preview["id"],
            approval_sha256=preview["sha256"],
            result={
                "preview": _sanitize_preview(
                    preview,
                    ephemeral_payload=ephemeral,
                    redact_browser_values=True,
                ),
                "origin": origin,
                "url": canonical_url,
                "step_count": len(validated_steps),
                "ephemeral_payload": ephemeral,
                "workflow_ownership": _workflow_ownership_metadata(context),
                "summary": (
                    f"Awaiting authenticated click approval for {len(validated_steps)} browser step(s) on {origin}."
                ),
            },
        )

    def apply_approval(
        self, context: StepExecutionContext, *, action_id: str, sha256: str,
    ) -> StepOutcome:
        if (self._assistant is None
                or (self._action_dispatcher is None and self._browser_adapter is None)):
            return StepOutcome(status="failed", error_code="browser_service_unavailable")
        self._assistant.db.require_access(context.actor_id, context.workspace_id, Permission.WRITE)
        ownership_error = _verify_workflow_action_ownership(
            self._assistant.db, context, action_id=action_id, sha256=sha256,
        )
        if ownership_error is not None:
            return StepOutcome(status="failed", error_code=ownership_error)

        def _apply_cb(kind: str, request: dict[str, Any]) -> dict[str, Any]:
            if (self._action_dispatcher is not None
                    and self._action_dispatcher.browser is not None):
                return self._action_dispatcher.dispatch(
                    kind,
                    request,
                    approval_verified=True,
                    actor_id=context.actor_id,
                    workspace_id=context.workspace_id,
                )
            if self._browser_adapter is None:
                raise PersonalBrowserError("browser_action_unavailable")
            return self._browser_adapter.execute(
                context.actor_id, context.workspace_id, request, approval_verified=True,
            )

        try:
            self._assistant.approve_action(
                context.actor_id, context.workspace_id, action_id, sha256,
            )
            applied = self._assistant.apply_action(
                context.actor_id, context.workspace_id, action_id, sha256, _apply_cb,
            )
        except AccessDenied:
            raise
        except PermissionError as exc:
            return StepOutcome(
                status="failed",
                error_code=_safe_error_code(exc, "action_approval_rejected"),
            )
        except (PersonalBrowserError, WindowsAutomationError) as exc:
            return StepOutcome(
                status="failed",
                error_code=_safe_error_code(exc, "browser_workflow_rejected"),
            )

        bounded_applied: dict[str, object] = (
            dict(applied) if isinstance(applied, Mapping) else {"result": str(applied)[:500]}
        )
        if isinstance(bounded_applied.get("untrusted_page_text"), str):
            text = str(bounded_applied["untrusted_page_text"])
            bounded_applied["untrusted_page_text"] = text[:MAX_BROWSER_SNAPSHOT_RESULT_CHARS]
            bounded_applied["snapshot_truncated"] = len(text) > MAX_BROWSER_SNAPSHOT_RESULT_CHARS
        bounded_applied["snapshot_is_untrusted"] = True
        bounded_applied["browser_session_persisted"] = False
        return StepOutcome(
            status="succeeded",
            linked_entity_id=action_id,
            result={
                "applied": bounded_applied,
                "workflow_ownership": _workflow_ownership_metadata(context),
                "summary": (
                    f"Completed browser action on {bounded_applied.get('origin', context.arguments['origin'])} "
                    "after authenticated approval."
                ),
            },
        )


class ConsequentialAppStepExecutor:
    """Approval-gated allowlisted Windows application and UI Automation step."""

    step_kind = "app.action"
    idempotent = False
    requires_approval = True
    required_permission = Permission.WRITE

    def __init__(
        self,
        *,
        assistant: PersonalAssistantService | None,
        action_dispatcher: PersonalActionDispatcher | None,
    ) -> None:
        self._assistant = assistant
        self._action_dispatcher = action_dispatcher

    def _app_automation_available(self) -> bool:
        return (
            self._action_dispatcher is not None
            and self._action_dispatcher.applications is not None
            and self._action_dispatcher.ui_automation is not None
        )

    def validate_arguments(
        self, arguments: Mapping[str, Any], catalog: IntentCatalog,
    ) -> dict[str, str]:
        if not isinstance(arguments, Mapping):
            raise IntentRoutingError("arguments_invalid")
        operation = arguments.get("operation")
        if operation == "launch":
            expected_keys = {"application_id", "operation"}
        elif operation == "close":
            expected_keys = {"application_id", "operation", "process_id"}
        elif operation in _UI_OPERATIONS:
            expected_keys = {"application_id", "operation", "process_id", "automation_id"}
        else:
            raise IntentRoutingError("arguments_invalid")
        if set(arguments) != expected_keys:
            raise IntentRoutingError("arguments_invalid")

        app_id = arguments["application_id"]
        if not isinstance(app_id, str) or not _APP_ID_RE.fullmatch(app_id):
            raise IntentRoutingError("arguments_invalid")

        cleaned: dict[str, str] = {
            "application_id": app_id,
            "operation": str(operation),
        }
        if "process_id" in expected_keys:
            cleaned["process_id"] = str(_parse_process_id(arguments["process_id"]))
        if "automation_id" in expected_keys:
            automation_id = arguments["automation_id"]
            if (not isinstance(automation_id, str)
                    or not 1 <= len(automation_id) <= WindowsUIAutomationAdapter.MAX_CONTROL_CHARS
                    or any(ord(ch) < 32 for ch in automation_id)):
                raise IntentRoutingError("arguments_invalid")
            cleaned["automation_id"] = automation_id
        return cleaned

    @staticmethod
    def _build_request(arguments: Mapping[str, str]) -> tuple[str, dict[str, Any]]:
        operation = arguments["operation"]
        app_id = arguments["application_id"]
        if operation == "launch":
            return "application", {"application_id": app_id, "operation": "launch"}
        if operation == "close":
            return "application", {
                "application_id": app_id,
                "operation": "close",
                "process_id": int(arguments["process_id"]),
            }
        return "ui", {
            "application_id": app_id,
            "operation": operation,
            "process_id": int(arguments["process_id"]),
            "automation_id": arguments["automation_id"],
        }

    def execute(self, context: StepExecutionContext) -> StepOutcome:
        if self._assistant is None or not self._app_automation_available():
            return StepOutcome(status="failed", error_code="app_automation_unavailable")
        self._assistant.db.require_access(context.actor_id, context.workspace_id, Permission.WRITE)
        assert self._action_dispatcher is not None
        try:
            action_kind, request = self._build_request(context.arguments)
            self._action_dispatcher.validate_preview(
                action_kind,
                request,
                actor_id=context.actor_id,
                workspace_id=context.workspace_id,
            )
            preview = self._assistant.preview_action(
                context.actor_id, context.workspace_id, action_kind, request,
            )
        except WindowsAutomationError as exc:
            return StepOutcome(
                status="failed",
                error_code=_safe_error_code(exc, "action_not_allowlisted"),
            )
        except ValueError:
            return StepOutcome(status="failed", error_code="app_action_preview_rejected")

        return StepOutcome(
            status="awaiting_approval",
            personal_action_id=preview["id"],
            approval_sha256=preview["sha256"],
            result={
                "preview": _sanitize_preview(preview),
                "action_kind": action_kind,
                "application_id": context.arguments["application_id"],
                "operation": context.arguments["operation"],
                "workflow_ownership": _workflow_ownership_metadata(context),
                "summary": (
                    f"Awaiting authenticated click approval for {action_kind} "
                    f"'{context.arguments['operation']}' on '{context.arguments['application_id']}'."
                ),
            },
        )

    def apply_approval(
        self, context: StepExecutionContext, *, action_id: str, sha256: str,
    ) -> StepOutcome:
        if self._assistant is None or not self._app_automation_available():
            return StepOutcome(status="failed", error_code="app_automation_unavailable")
        self._assistant.db.require_access(context.actor_id, context.workspace_id, Permission.WRITE)
        ownership_error = _verify_workflow_action_ownership(
            self._assistant.db, context, action_id=action_id, sha256=sha256,
        )
        if ownership_error is not None:
            return StepOutcome(status="failed", error_code=ownership_error)
        assert self._action_dispatcher is not None

        def _apply_cb(kind: str, request: dict[str, Any]) -> dict[str, Any]:
            assert self._action_dispatcher is not None
            return self._action_dispatcher.dispatch(
                kind,
                request,
                approval_verified=True,
                actor_id=context.actor_id,
                workspace_id=context.workspace_id,
            )

        try:
            self._assistant.approve_action(
                context.actor_id, context.workspace_id, action_id, sha256,
            )
            applied = self._assistant.apply_action(
                context.actor_id, context.workspace_id, action_id, sha256, _apply_cb,
            )
        except AccessDenied:
            raise
        except PermissionError as exc:
            return StepOutcome(
                status="failed",
                error_code=_safe_error_code(exc, "action_approval_rejected"),
            )
        except WindowsAutomationError as exc:
            return StepOutcome(
                status="failed",
                error_code=_safe_error_code(exc, "app_action_rejected"),
            )

        action_kind, _ = self._build_request(context.arguments)
        return StepOutcome(
            status="succeeded",
            linked_entity_id=action_id,
            result={
                "applied": applied,
                "action_kind": action_kind,
                "application_id": context.arguments["application_id"],
                "operation": context.arguments["operation"],
                "workflow_ownership": _workflow_ownership_metadata(context),
                "summary": (
                    f"Completed {action_kind} '{context.arguments['operation']}' on "
                    f"'{context.arguments['application_id']}' after authenticated approval."
                ),
            },
        )


def register_m13e_executors(
    registry: ExecutorRegistry,
    *,
    m12d: M12DIntelligenceService | None,
    personal_assistant: PersonalAssistantService | None,
    folder_adapter: ApprovedFolderMutationAdapter | None,
    browser_adapter: PlaywrightBrowserAdapter | None,
    dispatcher: PersonalActionDispatcher | None,
) -> ExecutorRegistry:
    """Register all five M13-E skill and consequential computer-tool step executors."""
    registry.register(SkillListStepExecutor(m12d))
    registry.register(SkillGetStepExecutor(m12d))
    registry.register(
        ConsequentialFileStepExecutor(
            assistant=personal_assistant,
            folder_adapter=folder_adapter,
            action_dispatcher=dispatcher,
        )
    )
    registry.register(
        ConsequentialBrowserStepExecutor(
            assistant=personal_assistant,
            browser_adapter=browser_adapter,
            action_dispatcher=dispatcher,
        )
    )
    registry.register(
        ConsequentialAppStepExecutor(
            assistant=personal_assistant,
            action_dispatcher=dispatcher,
        )
    )
    return registry


__all__ = [
    "ConsequentialAppStepExecutor",
    "ConsequentialBrowserStepExecutor",
    "ConsequentialFileStepExecutor",
    "SkillGetStepExecutor",
    "SkillListStepExecutor",
    "register_m13e_executors",
]
