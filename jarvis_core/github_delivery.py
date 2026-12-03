"""Approval-bound GitHub delivery contract with a test-only adapter boundary.

The production GitHub service remains read-only. This module deliberately
executes delivery only through adapters explicitly marked test-only until
owner-approved GitHub permissions and independent security review exist.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import json
import re
import secrets
import time
from typing import Protocol


_DELIVERY_SECRET = secrets.token_bytes(32)
_FEATURE_BRANCH = re.compile(r"^feature/[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
_PROTECTED_BRANCHES = frozenset({"main", "master", "develop", "release"})


class GitHubDeliveryError(RuntimeError):
    """Stable fail-closed delivery error."""


@dataclass(frozen=True)
class GitHubDeliveryPlan:
    repository_id: str
    base_commit: str
    branch: str
    artifact_sha256: str
    commit_message: str
    pull_request_title: str
    pull_request_body: str

    def validate(self) -> None:
        if (not isinstance(self.repository_id, str) or not self.repository_id
                or not re.fullmatch(r"[0-9a-f]{40,64}", self.base_commit)
                or not _FEATURE_BRANCH.fullmatch(self.branch)
                or self.branch.casefold() in _PROTECTED_BRANCHES
                or not re.fullmatch(r"[0-9a-f]{64}", self.artifact_sha256)
                or not isinstance(self.commit_message, str) or not self.commit_message.strip()
                or len(self.commit_message) > 200
                or not isinstance(self.pull_request_title, str)
                or not self.pull_request_title.strip() or len(self.pull_request_title) > 200
                or not isinstance(self.pull_request_body, str)
                or len(self.pull_request_body) > 10_000):
            raise GitHubDeliveryError("github_delivery_plan_invalid")

    def digest(self) -> str:
        self.validate()
        encoded = json.dumps(self.__dict__, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class GitHubDeliveryAuthorization:
    plan_sha256: str
    principal_id: str
    expires_monotonic: float
    _signature: str


class GitHubDeliveryAdapter(Protocol):
    test_only: bool

    def create_feature_branch(self, plan: GitHubDeliveryPlan) -> str: ...
    def create_commit(self, plan: GitHubDeliveryPlan) -> str: ...
    def push_branch(self, plan: GitHubDeliveryPlan, commit_sha: str) -> None: ...
    def create_pull_request(
        self, plan: GitHubDeliveryPlan, commit_sha: str
    ) -> str: ...
    def get_ci_status(self, pull_request_url: str) -> dict[str, object]: ...


class MockGitHubDeliveryAdapter:
    """Deterministic, non-networked adapter for test and acceptance fixtures."""

    test_only = True

    def __init__(self) -> None:
        self.calls: list[str] = []

    def create_feature_branch(self, plan: GitHubDeliveryPlan) -> str:
        self.calls.append("create_branch")
        return plan.branch

    def create_commit(self, plan: GitHubDeliveryPlan) -> str:
        self.calls.append("create_commit")
        return plan.base_commit

    def push_branch(self, plan: GitHubDeliveryPlan, commit_sha: str) -> None:
        self.calls.append("push_branch")

    def create_pull_request(self, plan: GitHubDeliveryPlan, commit_sha: str) -> str:
        self.calls.append("create_pull_request")
        return f"https://example.invalid/{plan.repository_id}/pull/1"

    def get_ci_status(self, pull_request_url: str) -> dict[str, object]:
        self.calls.append("get_ci")
        return {"state": "pending", "checks": []}


class ApprovalControlledGitHubDelivery:
    """One-use exact-plan authorization; live adapter calls remain disabled."""

    def __init__(self, adapter: GitHubDeliveryAdapter) -> None:
        self.adapter = adapter
        self._consumed: set[str] = set()

    @staticmethod
    def authorize(
        plan: GitHubDeliveryPlan,
        principal_id: str,
        *,
        confirmed: bool,
        lifetime_seconds: int = 300,
    ) -> GitHubDeliveryAuthorization:
        if (confirmed is not True or not principal_id
                or type(lifetime_seconds) is not int or not 30 <= lifetime_seconds <= 600):
            raise GitHubDeliveryError("explicit_delivery_approval_required")
        plan_sha = plan.digest()
        expires = time.monotonic() + lifetime_seconds
        payload = f"{plan_sha}\0{principal_id}\0{expires:.6f}".encode("utf-8")
        signature = hmac.new(_DELIVERY_SECRET, payload, hashlib.sha256).hexdigest()
        return GitHubDeliveryAuthorization(plan_sha, principal_id, expires, signature)

    def deliver(
        self,
        plan: GitHubDeliveryPlan,
        authorization: GitHubDeliveryAuthorization,
        *,
        principal_id: str,
    ) -> dict[str, object]:
        plan_sha = plan.digest()
        payload = (
            f"{authorization.plan_sha256}\0{authorization.principal_id}\0"
            f"{authorization.expires_monotonic:.6f}"
        ).encode("utf-8")
        expected = hmac.new(_DELIVERY_SECRET, payload, hashlib.sha256).hexdigest()
        if (not hmac.compare_digest(expected, authorization._signature)
                or authorization.principal_id != principal_id
                or authorization.plan_sha256 != plan_sha
                or time.monotonic() >= authorization.expires_monotonic):
            raise GitHubDeliveryError("delivery_authorization_invalid")
        if plan_sha in self._consumed:
            raise GitHubDeliveryError("delivery_authorization_replayed")
        if type(self.adapter) is not MockGitHubDeliveryAdapter:
            raise GitHubDeliveryError("production_github_writes_disabled")
        self._consumed.add(plan_sha)
        branch = self.adapter.create_feature_branch(plan)
        if branch != plan.branch:
            raise GitHubDeliveryError("feature_branch_identity_mismatch")
        commit_sha = self.adapter.create_commit(plan)
        if not re.fullmatch(r"[0-9a-f]{40,64}", commit_sha):
            raise GitHubDeliveryError("commit_identity_invalid")
        self.adapter.push_branch(plan, commit_sha)
        pull_request_url = self.adapter.create_pull_request(plan, commit_sha)
        ci = self.adapter.get_ci_status(pull_request_url)
        return {
            "branch": branch,
            "commit_sha": commit_sha,
            "pull_request_url": pull_request_url,
            "ci": ci,
            "merged": False,
            "deployed": False,
            "adapter_test_only": True,
        }


__all__ = [
    "ApprovalControlledGitHubDelivery",
    "GitHubDeliveryAdapter",
    "GitHubDeliveryAuthorization",
    "GitHubDeliveryError",
    "GitHubDeliveryPlan",
    "MockGitHubDeliveryAdapter",
]
