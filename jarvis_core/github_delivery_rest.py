"""Approval-bound GitHub REST delivery adapter (M13-G).

Provides an explicit, default-off write policy, a durable SQLite-backed one-use
delivery receipt store, and a fixed-host REST adapter implementing the
``GitHubDeliveryAdapter`` protocol without mutating ``GitHubService`` or
``GitHubClient``'s read-only posture.

Merging and deploying are permanently disabled in code.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Iterator
from urllib.parse import quote

from .github_client import (
    API_ROOT,
    API_VERSION,
    GitHubClient,
    GitHubError,
    HTTPResponse,
    MAX_JSON_RESPONSE,
    Transport,
    UrllibTransport,
)
from .github_delivery import (
    _FEATURE_BRANCH,
    _PROTECTED_BRANCHES,
    GitHubDeliveryError,
    GitHubDeliveryPlan,
)


_REPO_FULL_NAME_RE = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\Z"
)
_SHA_HEX_RE = re.compile(r"[0-9a-f]{40,64}\Z")
_SHA256_HEX_RE = re.compile(r"[0-9a-f]{64}\Z")
_SAFE_REF_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,254}\Z")
_PR_HTML_URL_RE = re.compile(
    r"https://github\.com/([A-Za-z0-9][A-Za-z0-9_.-]{0,99})/"
    r"([A-Za-z0-9][A-Za-z0-9_.-]{0,99})/pull/([1-9][0-9]{0,18})\Z"
)
_ALLOWED_FILE_OPERATIONS = frozenset({"create", "modify", "delete"})
_MAX_FILES_PER_DELIVERY = 100
_MAX_FILE_BYTES = 1 * 1024 * 1024
_MAX_ID_CHARS = 256
_MAX_RESULT_JSON_BYTES = 16 * 1024

_RECEIPTS_DDL = """
CREATE TABLE IF NOT EXISTS github_delivery_receipts (
    workspace_id TEXT NOT NULL,
    principal_id TEXT NOT NULL,
    plan_digest TEXT NOT NULL,
    auth_id TEXT NOT NULL,
    repository_id TEXT NOT NULL DEFAULT '',
    branch TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'consumed',
    consumed_at TEXT NOT NULL,
    result_json TEXT,
    PRIMARY KEY (workspace_id, principal_id, plan_digest, auth_id)
)
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _validate_repo_full_name(repository_id: str) -> tuple[str, str]:
    if not isinstance(repository_id, str) or not _REPO_FULL_NAME_RE.fullmatch(repository_id):
        raise GitHubDeliveryError("github_repository_invalid")
    owner, repo = repository_id.split("/", 1)
    if ".." in owner or ".." in repo or owner.endswith(".") or repo.endswith("."):
        raise GitHubDeliveryError("github_repository_invalid")
    return owner, repo


def _validate_branch_name(branch: str, *, require_feature: bool = True) -> None:
    if not isinstance(branch, str) or not branch or "\x00" in branch:
        raise GitHubDeliveryError("github_delivery_plan_invalid")
    if branch.casefold() in _PROTECTED_BRANCHES:
        raise GitHubDeliveryError("github_protected_branch_rejected")
    if ".." in branch or branch.endswith(".") or branch.endswith(".lock"):
        raise GitHubDeliveryError("github_delivery_plan_invalid")
    if require_feature and not _FEATURE_BRANCH.fullmatch(branch):
        raise GitHubDeliveryError("github_feature_branch_required")
    if not _SAFE_REF_RE.fullmatch(branch):
        raise GitHubDeliveryError("github_delivery_plan_invalid")


def _validate_nonempty_id(value: str, error_code: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > _MAX_ID_CHARS
        or "\x00" in value
        or value.strip() != value
    ):
        raise GitHubDeliveryError(error_code)
    return value


def _validate_relative_path(path: str) -> str:
    if (
        not isinstance(path, str)
        or not path
        or len(path) > 512
        or "\x00" in path
        or "\\" in path
        or path.startswith("/")
        or ":" in path
    ):
        raise GitHubDeliveryError("github_delivery_file_invalid")
    parts = path.split("/")
    if any(p in {"", ".", ".."} for p in parts):
        raise GitHubDeliveryError("github_delivery_file_invalid")
    if parts[0].casefold() == ".git":
        raise GitHubDeliveryError("github_delivery_file_invalid")
    return path


def _validate_token(token: object) -> str:
    if (
        not isinstance(token, str)
        or not token
        or len(token) > 4096
        or any(ch.isspace() or ord(ch) < 33 for ch in token)
    ):
        raise GitHubDeliveryError("github_write_token_unavailable")
    return token


def _validate_sha(value: object, error_code: str = "github_invalid_response") -> str:
    if not isinstance(value, str) or not _SHA_HEX_RE.fullmatch(value):
        raise GitHubDeliveryError(error_code)
    return value


def _bounded_result_json(payload: Mapping[str, object] | None) -> str | None:
    if payload is None:
        return None
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) <= _MAX_RESULT_JSON_BYTES:
        return encoded
    summary = {"truncated": True, "merged": False, "deployed": False}
    return json.dumps(summary, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class DeliveryFileChange:
    """Validated file change payload included in a GitHub delivery commit."""

    path: str
    content: str = ""
    operation: str = "modify"
    sha256: str = ""

    def validate(self) -> None:
        _validate_relative_path(self.path)
        if self.operation not in _ALLOWED_FILE_OPERATIONS:
            raise GitHubDeliveryError("github_delivery_file_invalid")
        if not isinstance(self.content, str):
            raise GitHubDeliveryError("github_delivery_file_invalid")
        encoded = self.content.encode("utf-8")
        if len(encoded) > _MAX_FILE_BYTES:
            raise GitHubDeliveryError("github_delivery_file_too_large")
        if self.sha256:
            if not isinstance(self.sha256, str) or not _SHA256_HEX_RE.fullmatch(self.sha256):
                raise GitHubDeliveryError("github_delivery_file_digest_invalid")
            if self.operation != "delete":
                actual = hashlib.sha256(encoded).hexdigest()
                if actual != self.sha256:
                    raise GitHubDeliveryError("github_delivery_file_digest_mismatch")


@dataclass(frozen=True)
class GitHubWritePolicy:
    """Explicit, default-off policy governing real GitHub PR delivery writes.

    ``allow_merge`` and ``allow_deploy`` are permanently locked to ``False``;
    passing ``True`` raises ``ValueError``.
    """

    write_enabled: bool = False
    allowed_repositories: frozenset[str] = frozenset()
    require_feature_branch: bool = True
    allow_merge: bool = False
    allow_deploy: bool = False

    def __post_init__(self) -> None:
        if type(self.write_enabled) is not bool:
            raise ValueError("write_enabled must be a bool")
        if type(self.require_feature_branch) is not bool:
            raise ValueError("require_feature_branch must be a bool")
        if type(self.allow_merge) is not bool or self.allow_merge is not False:
            raise ValueError("github_merge_permanently_disabled")
        if type(self.allow_deploy) is not bool or self.allow_deploy is not False:
            raise ValueError("github_deploy_permanently_disabled")
        if not isinstance(self.allowed_repositories, frozenset):
            raise ValueError("allowed_repositories must be a frozenset")
        for repo in self.allowed_repositories:
            if not isinstance(repo, str) or not _REPO_FULL_NAME_RE.fullmatch(repo):
                raise ValueError(f"invalid allowlisted repository: {repo!r}")
            owner, name = repo.split("/", 1)
            if ".." in owner or ".." in name or owner.endswith(".") or name.endswith("."):
                raise ValueError(f"invalid allowlisted repository: {repo!r}")

    def validate_plan(self, plan: GitHubDeliveryPlan) -> tuple[str, str]:
        if not self.write_enabled:
            raise GitHubDeliveryError("github_write_disabled")
        if self.allow_merge or self.allow_deploy:
            raise GitHubDeliveryError("github_merge_or_deploy_disabled")
        plan.validate()
        owner, repo = _validate_repo_full_name(plan.repository_id)
        if plan.repository_id not in self.allowed_repositories:
            raise GitHubDeliveryError("github_repository_not_allowed")
        _validate_branch_name(plan.branch, require_feature=True)
        return owner, repo


class DurableDeliveryReceiptStore:
    """SQLite-backed one-use delivery receipt store bound to
    ``(workspace_id, principal_id, plan_digest, auth_id)``.

    Receipts survive restarts and atomically reject duplicate/replayed
    consumption attempts.
    """

    def __init__(self, database: Any) -> None:
        if isinstance(database, (str, Path)):
            path_str = str(database)
            if not path_str or path_str == ":memory:":
                raise ValueError("delivery_receipt_store_path_invalid")
            self._db_path: str | None = os.path.abspath(path_str)
            self._database: Any = None
            os.makedirs(os.path.dirname(self._db_path), exist_ok=True)
        elif hasattr(database, "_connection"):
            self._db_path = None
            self._database = database
        else:
            raise ValueError("delivery_receipt_store_database_invalid")
        self.initialize()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        if self._database is not None:
            with self._database._connection() as conn:
                yield conn
            return
        assert self._db_path is not None
        conn = sqlite3.connect(self._db_path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA secure_delete = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        try:
            yield conn
        finally:
            conn.close()

    def initialize(self) -> None:
        with self._connection() as conn:
            conn.execute(_RECEIPTS_DDL)
            conn.commit()

    def consume(
        self,
        workspace_id: str,
        principal_id: str,
        plan_digest: str,
        auth_id: str,
        *,
        repository_id: str = "",
        branch: str = "",
    ) -> bool:
        """Atomically record a one-use delivery receipt.

        Returns ``True`` only on the very first consumption for the given
        ``(workspace_id, principal_id, plan_digest)`` scope and exact
        ``(workspace_id, principal_id, plan_digest, auth_id)`` key.
        Returns ``False`` on any replay attempt.
        """
        ws = _validate_nonempty_id(workspace_id, "delivery_receipt_invalid")
        principal = _validate_nonempty_id(principal_id, "delivery_receipt_invalid")
        auth = _validate_nonempty_id(auth_id, "delivery_receipt_invalid")
        if not isinstance(plan_digest, str) or not _SHA256_HEX_RE.fullmatch(plan_digest):
            raise GitHubDeliveryError("delivery_receipt_invalid")

        now = _now_iso()
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(_RECEIPTS_DDL)
                existing = conn.execute(
                    "SELECT 1 FROM github_delivery_receipts "
                    "WHERE workspace_id=? AND principal_id=? AND plan_digest=? LIMIT 1",
                    (ws, principal, plan_digest),
                ).fetchone()
                if existing is not None:
                    conn.rollback()
                    return False
                cursor = conn.execute(
                    "INSERT OR IGNORE INTO github_delivery_receipts "
                    "(workspace_id, principal_id, plan_digest, auth_id, "
                    "repository_id, branch, status, consumed_at, result_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'consumed', ?, NULL)",
                    (ws, principal, plan_digest, auth, repository_id[:200], branch[:200], now),
                )
                conn.commit()
                return cursor.rowcount == 1
            except BaseException:
                if conn.in_transaction:
                    conn.rollback()
                raise

    def consume_or_raise(
        self,
        workspace_id: str,
        principal_id: str,
        plan_digest: str,
        auth_id: str,
        *,
        repository_id: str = "",
        branch: str = "",
    ) -> None:
        if not self.consume(
            workspace_id,
            principal_id,
            plan_digest,
            auth_id,
            repository_id=repository_id,
            branch=branch,
        ):
            raise GitHubDeliveryError("delivery_authorization_replayed")

    def is_consumed(
        self,
        workspace_id: str,
        principal_id: str,
        plan_digest: str,
        auth_id: str | None = None,
    ) -> bool:
        with self._connection() as conn:
            if auth_id is not None:
                row = conn.execute(
                    "SELECT 1 FROM github_delivery_receipts "
                    "WHERE workspace_id=? AND principal_id=? AND plan_digest=? AND auth_id=? LIMIT 1",
                    (workspace_id, principal_id, plan_digest, auth_id),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT 1 FROM github_delivery_receipts "
                    "WHERE workspace_id=? AND principal_id=? AND plan_digest=? LIMIT 1",
                    (workspace_id, principal_id, plan_digest),
                ).fetchone()
            return row is not None

    def record_result(
        self,
        workspace_id: str,
        principal_id: str,
        plan_digest: str,
        auth_id: str,
        *,
        status: str,
        result: Mapping[str, object] | None = None,
    ) -> None:
        if status not in {"consumed", "succeeded", "failed"}:
            raise ValueError("invalid receipt status")
        encoded = _bounded_result_json(result)
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "UPDATE github_delivery_receipts SET status=?, result_json=? "
                    "WHERE workspace_id=? AND principal_id=? AND plan_digest=? AND auth_id=?",
                    (status, encoded, workspace_id, principal_id, plan_digest, auth_id),
                )
                conn.commit()
            except BaseException:
                if conn.in_transaction:
                    conn.rollback()
                raise

    def get_receipt(
        self,
        workspace_id: str,
        principal_id: str,
        plan_digest: str,
        auth_id: str,
    ) -> dict[str, object] | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT workspace_id, principal_id, plan_digest, auth_id, "
                "repository_id, branch, status, consumed_at, result_json "
                "FROM github_delivery_receipts "
                "WHERE workspace_id=? AND principal_id=? AND plan_digest=? AND auth_id=?",
                (workspace_id, principal_id, plan_digest, auth_id),
            ).fetchone()
        if row is None:
            return None
        return {
            "workspace_id": row["workspace_id"],
            "principal_id": row["principal_id"],
            "plan_digest": row["plan_digest"],
            "auth_id": row["auth_id"],
            "repository_id": row["repository_id"],
            "branch": row["branch"],
            "status": row["status"],
            "consumed_at": row["consumed_at"],
            "result": json.loads(row["result_json"]) if row["result_json"] else None,
        }


def _encode_ref_path(ref_suffix: str) -> str:
    return "/".join(quote(segment, safe="") for segment in ref_suffix.split("/"))


class GitHubRestDeliveryAdapter:
    """Fixed-host GitHub REST adapter implementing ``GitHubDeliveryAdapter``.

    Uses a dedicated write-scoped token callback and an injected ``Transport``
    (or ``GitHubClient``'s underlying transport) targeting only
    ``https://api.github.com`` with redirects and proxies disabled.
    Never modifies ``GitHubService`` or ``GitHubClient``'s read-only posture.
    """

    test_only = False

    def __init__(
        self,
        *,
        policy: GitHubWritePolicy,
        token_provider: Callable[[], str],
        transport: Transport | None = None,
        client: GitHubClient | None = None,
        receipt_store: DurableDeliveryReceiptStore | None = None,
        timeout: float = 15.0,
        max_bytes: int = MAX_JSON_RESPONSE,
    ) -> None:
        if not isinstance(policy, GitHubWritePolicy):
            raise TypeError("policy must be a GitHubWritePolicy")
        if not callable(token_provider):
            raise TypeError("token_provider must be callable")
        if not 1 <= timeout <= 60:
            raise ValueError("invalid GitHub delivery timeout")
        if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_JSON_RESPONSE:
            raise ValueError("invalid GitHub delivery response limit")
        self.policy = policy
        self._token_provider = token_provider
        if transport is not None:
            self.transport: Transport = transport
        elif client is not None:
            self.transport = client.transport
            timeout = client.timeout
        else:
            self.transport = UrllibTransport()
        self.receipt_store = receipt_store
        self.timeout = float(timeout)
        self.max_bytes = max_bytes

    def _api_url(self, path: str) -> str:
        if (
            not isinstance(path, str)
            or not path.startswith("/repos/")
            or path.startswith("//")
            or ".." in path.split("/")
            or "\\" in path
            or "#" in path
            or "?" in path
            or any(ord(ch) < 32 for ch in path)
        ):
            raise GitHubDeliveryError("github_path_invalid")
        return API_ROOT + path

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        body: Mapping[str, object] | None = None,
        expected_statuses: tuple[int, ...] = (200, 201),
    ) -> dict[str, object]:
        if method not in {"GET", "POST", "PATCH"}:
            raise GitHubDeliveryError("github_method_not_allowed")
        url = self._api_url(path)
        token = _validate_token(self._token_provider())
        headers: dict[str, str] = {
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": "Jarvis-Local-Engineering",
        }
        payload: bytes | None = None
        if body is not None:
            payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(payload))
        try:
            response: HTTPResponse = self.transport.request(
                method,
                url,
                headers,
                payload,
                timeout=self.timeout,
                max_bytes=self.max_bytes,
            )
        except GitHubError as exc:
            raise GitHubDeliveryError(exc.code) from None
        if len(response.body) > self.max_bytes:
            raise GitHubDeliveryError("github_response_too_large")
        if 300 <= response.status < 400:
            raise GitHubDeliveryError("github_redirect_rejected")
        if response.status == 401:
            raise GitHubDeliveryError("github_write_credential_revoked")
        if response.status == 403:
            raise GitHubDeliveryError("github_write_permission_denied")
        if response.status == 404:
            raise GitHubDeliveryError("github_repository_unavailable")
        if response.status in (409, 422):
            raise GitHubDeliveryError("github_write_conflict_or_rejected")
        if response.status == 429:
            raise GitHubDeliveryError("github_rate_limited")
        if response.status not in expected_statuses:
            raise GitHubDeliveryError("github_api_error")
        try:
            parsed = json.loads(response.body.decode("utf-8"))
        except (UnicodeError, ValueError):
            raise GitHubDeliveryError("github_invalid_response") from None
        if not isinstance(parsed, dict):
            raise GitHubDeliveryError("github_invalid_response")
        return parsed

    @staticmethod
    def _validate_files(files: Sequence[DeliveryFileChange]) -> tuple[DeliveryFileChange, ...]:
        if len(files) > _MAX_FILES_PER_DELIVERY:
            raise GitHubDeliveryError("github_delivery_too_many_files")
        seen: set[str] = set()
        validated: list[DeliveryFileChange] = []
        for item in files:
            if not isinstance(item, DeliveryFileChange):
                raise GitHubDeliveryError("github_delivery_file_invalid")
            item.validate()
            if item.path in seen:
                raise GitHubDeliveryError("github_delivery_duplicate_file")
            seen.add(item.path)
            validated.append(item)
        return tuple(validated)

    def create_feature_branch(self, plan: GitHubDeliveryPlan) -> str:
        owner, repo = self.policy.validate_plan(plan)
        path = f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/git/refs"
        expected_ref = f"refs/heads/{plan.branch}"
        payload = self._request_json(
            "POST",
            path,
            body={"ref": expected_ref, "sha": plan.base_commit},
            expected_statuses=(201,),
        )
        returned_ref = payload.get("ref")
        if returned_ref is not None and returned_ref != expected_ref:
            raise GitHubDeliveryError("feature_branch_identity_mismatch")
        return plan.branch

    def create_commit(
        self,
        plan: GitHubDeliveryPlan,
        *,
        files: Sequence[DeliveryFileChange] = (),
    ) -> str:
        owner, repo = self.policy.validate_plan(plan)
        validated_files = self._validate_files(files)
        base_path = f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/git"

        base_commit_obj = self._request_json(
            "GET",
            f"{base_path}/commits/{plan.base_commit}",
            expected_statuses=(200,),
        )
        base_tree = base_commit_obj.get("tree")
        if not isinstance(base_tree, dict):
            raise GitHubDeliveryError("github_invalid_response")
        base_tree_sha = _validate_sha(base_tree.get("sha"))

        if validated_files:
            tree_entries: list[dict[str, object]] = []
            for change in validated_files:
                if change.operation == "delete":
                    tree_entries.append({
                        "path": change.path,
                        "mode": "100644",
                        "type": "blob",
                        "sha": None,
                    })
                else:
                    blob = self._request_json(
                        "POST",
                        f"{base_path}/blobs",
                        body={"content": change.content, "encoding": "utf-8"},
                        expected_statuses=(201,),
                    )
                    blob_sha = _validate_sha(blob.get("sha"))
                    tree_entries.append({
                        "path": change.path,
                        "mode": "100644",
                        "type": "blob",
                        "sha": blob_sha,
                    })
            tree_obj = self._request_json(
                "POST",
                f"{base_path}/trees",
                body={"base_tree": base_tree_sha, "tree": tree_entries},
                expected_statuses=(201,),
            )
            tree_sha = _validate_sha(tree_obj.get("sha"))
        else:
            tree_sha = base_tree_sha

        commit_obj = self._request_json(
            "POST",
            f"{base_path}/commits",
            body={
                "message": plan.commit_message,
                "tree": tree_sha,
                "parents": [plan.base_commit],
            },
            expected_statuses=(201,),
        )
        return _validate_sha(commit_obj.get("sha"), "commit_identity_invalid")

    def push_branch(self, plan: GitHubDeliveryPlan, commit_sha: str) -> None:
        owner, repo = self.policy.validate_plan(plan)
        _validate_sha(commit_sha, "commit_identity_invalid")
        ref_suffix = _encode_ref_path(f"heads/{plan.branch}")
        path = f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/git/refs/{ref_suffix}"
        self._request_json(
            "PATCH",
            path,
            body={"sha": commit_sha, "force": False},
            expected_statuses=(200,),
        )

    def _create_pull_request_with_metadata(
        self,
        plan: GitHubDeliveryPlan,
        commit_sha: str,
        *,
        base_branch: str = "main",
        draft: bool = True,
    ) -> tuple[str, int]:
        owner, repo = self.policy.validate_plan(plan)
        _validate_sha(commit_sha, "commit_identity_invalid")
        if (
            not isinstance(base_branch, str)
            or not _SAFE_REF_RE.fullmatch(base_branch)
            or ".." in base_branch
        ):
            raise GitHubDeliveryError("github_base_branch_invalid")
        path = f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/pulls"
        pr_obj = self._request_json(
            "POST",
            path,
            body={
                "title": plan.pull_request_title,
                "head": plan.branch,
                "base": base_branch,
                "body": plan.pull_request_body,
                "draft": bool(draft),
            },
            expected_statuses=(201,),
        )
        pr_url = pr_obj.get("html_url")
        pr_number = pr_obj.get("number")
        match = _PR_HTML_URL_RE.fullmatch(pr_url) if isinstance(pr_url, str) else None
        if match is None or type(pr_number) is not int or pr_number <= 0:
            raise GitHubDeliveryError("github_invalid_response")
        if f"{match.group(1)}/{match.group(2)}".casefold() != plan.repository_id.casefold():
            raise GitHubDeliveryError("github_pr_repository_mismatch")
        return pr_url, pr_number

    def create_pull_request(
        self,
        plan: GitHubDeliveryPlan,
        commit_sha: str,
        *,
        base_branch: str = "main",
        draft: bool = True,
    ) -> str:
        pr_url, _ = self._create_pull_request_with_metadata(
            plan, commit_sha, base_branch=base_branch, draft=draft
        )
        return pr_url

    def get_ci_status(self, pull_request_url: str) -> dict[str, object]:
        if not self.policy.write_enabled:
            raise GitHubDeliveryError("github_write_disabled")
        match = _PR_HTML_URL_RE.fullmatch(pull_request_url or "")
        if match is None:
            raise GitHubDeliveryError("github_pull_request_url_invalid")
        owner, repo, number_str = match.groups()
        full_name = f"{owner}/{repo}"
        if full_name not in self.policy.allowed_repositories:
            raise GitHubDeliveryError("github_repository_not_allowed")
        pr_obj = self._request_json(
            "GET",
            f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/pulls/{number_str}",
            expected_statuses=(200,),
        )
        head = pr_obj.get("head")
        if not isinstance(head, dict):
            raise GitHubDeliveryError("github_invalid_response")
        head_sha = _validate_sha(head.get("sha"))
        checks_obj = self._request_json(
            "GET",
            f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/commits/{head_sha}/check-runs",
            expected_statuses=(200,),
        )
        raw_runs = checks_obj.get("check_runs")
        if not isinstance(raw_runs, list):
            raise GitHubDeliveryError("github_invalid_response")
        checks = [
            {
                "name": str(run.get("name", ""))[:300],
                "status": str(run.get("status", ""))[:64],
                "conclusion": str(run.get("conclusion", ""))[:64]
                if run.get("conclusion") is not None
                else None,
            }
            for run in raw_runs[:50]
            if isinstance(run, dict)
        ]
        state = "pending"
        if checks:
            conclusions = {c["conclusion"] for c in checks}
            statuses = {c["status"] for c in checks}
            if statuses == {"completed"}:
                state = "success" if conclusions <= {"success", "neutral", "skipped"} else "failure"
        return {
            "state": state,
            "head_sha": head_sha,
            "checks": checks,
            "trust": "untrusted_remote_metadata",
        }

    def deliver(
        self,
        plan: GitHubDeliveryPlan,
        *,
        workspace_id: str,
        principal_id: str,
        auth_id: str,
        files: Sequence[DeliveryFileChange] = (),
        base_branch: str = "main",
        draft: bool = True,
        include_ci_status: bool = False,
    ) -> dict[str, object]:
        """Execute one approved, non-replayable branch -> commit -> PR delivery.

        Always returns ``merged=False`` and ``deployed=False``.
        """
        self.policy.validate_plan(plan)
        validated_files = self._validate_files(files)
        plan_digest = plan.digest()

        if self.receipt_store is not None:
            self.receipt_store.consume_or_raise(
                workspace_id,
                principal_id,
                plan_digest,
                auth_id,
                repository_id=plan.repository_id,
                branch=plan.branch,
            )

        try:
            branch = self.create_feature_branch(plan)
            if branch != plan.branch:
                raise GitHubDeliveryError("feature_branch_identity_mismatch")
            commit_sha = self.create_commit(plan, files=validated_files)
            self.push_branch(plan, commit_sha)
            pr_url, pr_number = self._create_pull_request_with_metadata(
                plan, commit_sha, base_branch=base_branch, draft=draft
            )
            result: dict[str, object] = {
                "repository_id": plan.repository_id,
                "branch": branch,
                "commit_sha": commit_sha,
                "pr_url": pr_url,
                "pull_request_url": pr_url,
                "pr_number": pr_number,
                "plan_digest": plan_digest,
                "base_branch": base_branch,
                "draft": bool(draft),
                "merged": False,
                "deployed": False,
                "adapter_test_only": False,
            }
            if include_ci_status:
                result["ci"] = self.get_ci_status(pr_url)
        except Exception as exc:
            if self.receipt_store is not None:
                error_code = str(exc) if isinstance(exc, GitHubDeliveryError) else "github_delivery_failed"
                self.receipt_store.record_result(
                    workspace_id,
                    principal_id,
                    plan_digest,
                    auth_id,
                    status="failed",
                    result={"error_code": error_code[:120], "merged": False, "deployed": False},
                )
            raise

        if self.receipt_store is not None:
            self.receipt_store.record_result(
                workspace_id,
                principal_id,
                plan_digest,
                auth_id,
                status="succeeded",
                result=result,
            )
        return result


__all__ = [
    "DeliveryFileChange",
    "DurableDeliveryReceiptStore",
    "GitHubRestDeliveryAdapter",
    "GitHubWritePolicy",
]
