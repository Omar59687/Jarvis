"""Single-file/empty-folder mutations below explicitly approved Jarvis roots."""
from __future__ import annotations

from contextlib import suppress
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import tempfile
import unicodedata
from typing import Any
from uuid import uuid4

from .developer import (
    RepositoryError, _contains_secret_material, _path_has_link_component,
    _safe_relative, _SECRET_NAME,
)
from .storage import AccessDenied, Database, Permission


MAX_PERSONAL_FILE_BYTES = 2048
_OPERATIONS = frozenset({"write", "delete", "mkdir", "rmdir"})
_WIN_RESERVED = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", re.I)
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)(?:password|passwd|api[_-]?key|access[_-]?token|client[_-]?secret)\s*[:=]",
)


def _has_secret_material(text: str) -> bool:
    return _contains_secret_material(text) or bool(_SECRET_ASSIGNMENT.search(text))


class PersonalFolderError(RuntimeError):
    """Safe error code for a rejected approved-folder file operation."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ApprovedFolderMutationAdapter:
    """Preview and atomically apply bounded text-file/empty-folder changes."""

    def __init__(self, database: Database) -> None:
        self.db = database

    def _root(self, actor_id: str, workspace_id: str, root_id: str) -> Path:
        if (not isinstance(root_id, str) or len(root_id) != 32
                or any(char not in "0123456789abcdef" for char in root_id)):
            raise PersonalFolderError("approved_root_unavailable")
        try:
            with self.db._connection() as connection:
                Database._require_access(connection, actor_id, workspace_id, Permission.READ)
                Database._require_access(connection, actor_id, workspace_id, Permission.WRITE)
                row = connection.execute(
                    """SELECT canonical_path FROM approved_roots
                    WHERE id=? AND workspace_id=? AND revoked_at IS NULL""",
                    (root_id, workspace_id),
                ).fetchone()
        except AccessDenied:
            raise PersonalFolderError("approved_root_unavailable") from None
        if row is None:
            raise PersonalFolderError("approved_root_unavailable")
        root = Path(row["canonical_path"])
        try:
            resolved = root.resolve(strict=True)
            if not resolved.is_dir() or root.is_symlink() or resolved != root.absolute():
                raise PersonalFolderError("approved_root_invalid")
            if bool(getattr(root, "is_junction", lambda: False)()):
                raise PersonalFolderError("approved_root_invalid")
        except (OSError, RuntimeError):
            raise PersonalFolderError("approved_root_invalid") from None
        return resolved

    def _target(self, actor_id: str, workspace_id: str, root_id: str,
                relative_path: str) -> tuple[Path, Path, str]:
        root = self._root(actor_id, workspace_id, root_id)
        try:
            safe = _safe_relative(relative_path)
        except (RepositoryError, TypeError):
            raise PersonalFolderError("personal_path_invalid") from None
        parts = PurePosixPath(safe).parts
        if (not parts or _SECRET_NAME.search(parts[-1])
                or any(":" in part or part.endswith((".", " "))
                       or _WIN_RESERVED.match(part) for part in parts)):
            raise PersonalFolderError("personal_path_denied")
        target = root.joinpath(*parts)
        if _path_has_link_component(target, root):
            raise PersonalFolderError("personal_path_reparse_point_denied")
        try:
            resolved_parent = target.parent.resolve(strict=True)
            resolved_parent.relative_to(root)
            if resolved_parent != target.parent.absolute():
                raise PersonalFolderError("personal_path_invalid")
            if target.exists():
                resolved = target.resolve(strict=True)
                resolved.relative_to(root)
                if resolved != target.absolute():
                    raise PersonalFolderError("personal_path_invalid")
        except (OSError, RuntimeError, ValueError):
            raise PersonalFolderError("personal_path_invalid") from None
        return root, target, safe

    @staticmethod
    def _read_text(target: Path) -> tuple[str | None, str | None]:
        if not target.exists():
            return None, None
        if not target.is_file() or target.is_symlink():
            raise PersonalFolderError("personal_file_type_denied")
        try:
            if target.stat().st_size > MAX_PERSONAL_FILE_BYTES:
                raise PersonalFolderError("personal_file_size_limit")
            with target.open("rb") as stream:
                data = stream.read(MAX_PERSONAL_FILE_BYTES + 1)
            if len(data) > MAX_PERSONAL_FILE_BYTES:
                raise PersonalFolderError("personal_file_size_limit")
            text = data.decode("utf-8", errors="strict")
        except (OSError, UnicodeDecodeError):
            raise PersonalFolderError("personal_file_read_failed") from None
        if (_has_secret_material(text)
                or any((ord(char) < 32 and char not in "\t\r\n")
                       or unicodedata.category(char) == "Cf" for char in text)):
            raise PersonalFolderError("personal_file_secret_material_denied")
        return text, _sha(data)

    def prepare(
        self, actor_id: str, workspace_id: str, value: object,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if not isinstance(value, dict) or set(value) - {
            "root_id", "relative_path", "operation", "content",
        }:
            raise PersonalFolderError("personal_file_request_invalid")
        root_id, path, operation = value.get("root_id"), value.get("relative_path"), value.get("operation")
        if operation not in _OPERATIONS or not isinstance(path, str):
            raise PersonalFolderError("personal_file_request_invalid")
        _, target, safe = self._target(actor_id, workspace_id, root_id, path)
        before_content, before_sha = self._read_text(target) if target.exists() else (None, None)
        before_exists = target.exists()
        after_content = None
        if operation == "write":
            after_content = value.get("content")
            if (not isinstance(after_content, str)
                    or len(after_content.encode("utf-8")) > MAX_PERSONAL_FILE_BYTES
                    or any((ord(char) < 32 and char not in "\t\r\n")
                           or unicodedata.category(char) == "Cf" for char in after_content)
                    or _has_secret_material(after_content)):
                raise PersonalFolderError("personal_file_content_denied")
        elif operation == "delete":
            if not before_exists or not target.is_file():
                raise PersonalFolderError("personal_file_unavailable")
        elif operation == "mkdir":
            if before_exists:
                raise PersonalFolderError("personal_folder_exists")
        elif operation == "rmdir":
            if not before_exists or not target.is_dir():
                raise PersonalFolderError("personal_folder_unavailable")
            try:
                if next(target.iterdir(), None) is not None:
                    raise PersonalFolderError("personal_folder_not_empty")
            except OSError:
                raise PersonalFolderError("personal_folder_unavailable") from None
        action_request = {
            "root_id": root_id,
            "relative_path": safe,
            "operation": operation,
            "before_exists": before_exists,
            "before_sha256": before_sha,
            "before_content": before_content,
            "after_content": after_content,
        }
        after_sha = _sha(after_content.encode("utf-8")) if after_content is not None else None
        return action_request, {
            "root_id": root_id, "relative_path": safe, "operation": operation,
            "before_content": before_content, "after_content": after_content,
            "before_sha256": before_sha, "after_sha256": after_sha,
        }

    def validate_request(
        self, actor_id: str, workspace_id: str, request: dict[str, Any],
    ) -> None:
        if not isinstance(request, dict):
            raise PersonalFolderError("personal_file_request_invalid")
        value = {
            "root_id": request.get("root_id"),
            "relative_path": request.get("relative_path"),
            "operation": request.get("operation"),
        }
        if request.get("operation") == "write":
            value["content"] = request.get("after_content")
        expected, _ = self.prepare(actor_id, workspace_id, value)
        if expected != request:
            raise PersonalFolderError("personal_file_changed_since_preview")

    def validate_request(self, actor_id: str, workspace_id: str,
                         request: dict[str, Any]) -> None:
        if (not isinstance(request, dict)
                or set(request) != {"root_id", "relative_path", "operation", "before_exists",
                                    "before_sha256", "before_content", "after_content"}):
            raise PersonalFolderError("personal_file_request_invalid")
        _, target, _ = self._target(
            actor_id, workspace_id, request["root_id"], request["relative_path"],
        )
        current_content, current_sha = self._read_text(target) if target.exists() else (None, None)
        if (target.exists() != request["before_exists"]
                or current_sha != request["before_sha256"]
                or current_content != request["before_content"]):
            raise PersonalFolderError("personal_file_changed_since_preview")
        # Re-apply all operation/content validation to reject forged previews.
        expected, _ = self.prepare(actor_id, workspace_id, {
            "root_id": request["root_id"], "relative_path": request["relative_path"],
            "operation": request["operation"], "content": request["after_content"],
        })
        if expected != request:
            raise PersonalFolderError("personal_file_preview_invalid")

    def apply(
        self, actor_id: str, workspace_id: str, request: dict[str, Any], *,
        approval_verified: bool,
    ) -> dict[str, Any]:
        if approval_verified is not True:
            raise PersonalFolderError("personal_file_approval_required")
        self.validate_request(actor_id, workspace_id, request)
        root, target, _ = self._target(
            actor_id, workspace_id, request["root_id"], request["relative_path"],
        )
        operation = request["operation"]
        if operation == "write":
            data = request["after_content"].encode("utf-8")
            temp_path = None
            try:
                fd, raw_temp = tempfile.mkstemp(prefix=".jarvis-", suffix=".tmp", dir=target.parent)
                temp_path = Path(raw_temp)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                self.validate_request(actor_id, workspace_id, request)
                # Recheck all reparse points and containment immediately before
                # the atomic directory-entry replacement.
                self._target(actor_id, workspace_id, request["root_id"], request["relative_path"])
                os.replace(temp_path, target)
                temp_path = None
            except PersonalFolderError:
                raise
            except OSError:
                raise PersonalFolderError("personal_file_write_failed") from None
            finally:
                if temp_path is not None:
                    with suppress(OSError):
                        temp_path.unlink()
            final_sha = _sha(data)
        elif operation == "delete":
            self.validate_request(actor_id, workspace_id, request)
            try:
                target.unlink()
            except OSError:
                raise PersonalFolderError("personal_file_delete_failed") from None
            final_sha = None
        elif operation == "mkdir":
            self._target(actor_id, workspace_id, request["root_id"], request["relative_path"])
            if target.exists():
                raise PersonalFolderError("personal_folder_changed_since_preview")
            try:
                target.mkdir()
            except OSError:
                raise PersonalFolderError("personal_folder_create_failed") from None
            final_sha = None
        else:  # rmdir_empty
            self.validate_request(actor_id, workspace_id, request)
            try:
                target.rmdir()
            except OSError:
                raise PersonalFolderError("personal_folder_remove_failed") from None
            final_sha = None
        return {
            "operation": operation, "root_id": request["root_id"],
            "relative_path": request["relative_path"], "after_sha256": final_sha,
            "recovery": "atomic_file_replace_or_single_empty_directory_operation",
        }

    def inspect_recovery(
        self, actor_id: str, workspace_id: str, request: dict[str, Any],
    ) -> dict[str, Any]:
        _, target, _ = self._target(
            actor_id, workspace_id, request["root_id"], request["relative_path"],
        )
        _, current_sha = self._read_text(target) if target.exists() and target.is_file() else (None, None)
        expected_after = (_sha(request["after_content"].encode("utf-8"))
                          if request["after_content"] is not None else None)
        exists = target.exists()
        if request["operation"] == "write":
            state = ("after_snapshot_present" if current_sha == expected_after else
                     "before_snapshot_present" if current_sha == request["before_sha256"] else
                     "manual_review_required")
        elif request["operation"] == "delete":
            state = ("after_snapshot_present" if not exists else
                     "before_snapshot_present" if current_sha == request["before_sha256"] else
                     "manual_review_required")
        elif request["operation"] == "mkdir":
            state = ("after_snapshot_present" if target.is_dir() else
                     "before_snapshot_present" if not exists else
                     "manual_review_required")
        else:
            state = ("after_snapshot_present" if not exists else
                     "before_snapshot_present" if target.is_dir() and not any(target.iterdir()) else
                     "manual_review_required")
        return {
            "state": state, "operation": request["operation"],
            "root_id": request["root_id"], "relative_path": request["relative_path"],
            "before_sha256": request["before_sha256"], "current_sha256": current_sha,
            "after_sha256": expected_after, "content_returned": False,
        }

    def prepare_recovery(
        self, actor_id: str, workspace_id: str, request: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        status = self.inspect_recovery(actor_id, workspace_id, request)
        if status["state"] != "after_snapshot_present":
            raise PersonalFolderError("recovery_requires_owner_inspection")
        operation = request["operation"]
        if operation == "write":
            restore_operation = "write" if request["before_exists"] else "delete"
            content = request["before_content"] if request["before_exists"] else None
        elif operation == "delete":
            restore_operation, content = "write", request["before_content"]
        elif operation == "mkdir":
            restore_operation, content = "rmdir", None
        else:  # rmdir_empty
            restore_operation, content = "mkdir", None
        rollback_request = {
            "root_id": request["root_id"],
            "relative_path": request["relative_path"],
            "operation": restore_operation,
        }
        if content is not None:
            rollback_request["content"] = content
        return self.prepare(actor_id, workspace_id, rollback_request)
