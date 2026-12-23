"""Offline unit and workflow-integration tests for M13-G GitHub REST delivery."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
from threading import Event
from typing import Any, Mapping
import unittest

from jarvis_core.github_client import GitHubClient, GitHubError, HTTPResponse
from jarvis_core.github_delivery import GitHubDeliveryError, GitHubDeliveryPlan
from jarvis_core.github_delivery_rest import (
    DeliveryFileChange,
    DurableDeliveryReceiptStore,
    GitHubRestDeliveryAdapter,
    GitHubWritePolicy,
)
from jarvis_core.intent_routing import IntentCatalog
from jarvis_core.storage import Database, Permission, WorkspaceKind
from jarvis_core.workflow_github_executor import (
    GitHubDeliveryStepExecutor,
    compute_delivery_approval_sha256,
)
from jarvis_core.workflow_supervisor import (
    ExecutorRegistry,
    StepExecutionContext,
    WorkflowError,
    WorkflowStepSpec,
    WorkflowSupervisor,
)


_BASE_COMMIT = "a" * 40
_BASE_TREE = "b" * 40
_BLOB_SHA_1 = "c" * 40
_NEW_TREE = "d" * 40
_NEW_COMMIT = "e" * 40
_ARTIFACT_SHA = "f" * 64
_FAKE_TOKEN = "ghp_synthetic_write_token_never_logged_0123456789"
_REPO = "octo-org/demo-repo"


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _make_plan(
    *,
    repository_id: str = _REPO,
    base_commit: str = _BASE_COMMIT,
    branch: str = "feature/m13g-test",
    artifact_sha256: str = _ARTIFACT_SHA,
    commit_message: str = "Apply verified patch",
    pull_request_title: str = "Draft: Apply verified patch",
    pull_request_body: str = "Automated draft delivery for review.",
) -> GitHubDeliveryPlan:
    return GitHubDeliveryPlan(
        repository_id=repository_id,
        base_commit=base_commit,
        branch=branch,
        artifact_sha256=artifact_sha256,
        commit_message=commit_message,
        pull_request_title=pull_request_title,
        pull_request_body=pull_request_body,
    )


class _FakeGitHubTransport:
    """Deterministic fake transport simulating GitHub REST API endpoints."""

    def __init__(
        self,
        *,
        override_responses: dict[tuple[str, str], HTTPResponse] | None = None,
    ) -> None:
        self.requests: list[dict[str, Any]] = []
        self.override_responses = dict(override_responses or {})
        self.blob_counter = 0

    def request(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
        *,
        timeout: float,
        max_bytes: int,
    ) -> HTTPResponse:
        parsed_body = json.loads(body.decode("utf-8")) if body else None
        self.requests.append({
            "method": method,
            "url": url,
            "headers": dict(headers),
            "body": parsed_body,
            "timeout": timeout,
            "max_bytes": max_bytes,
        })

        for (m, suffix), resp in self.override_responses.items():
            if method == m and url.endswith(suffix):
                return resp

        if method == "POST" and url.endswith("/git/refs"):
            return HTTPResponse(
                201,
                {"Content-Type": "application/json"},
                json.dumps({"ref": parsed_body["ref"], "object": {"sha": parsed_body["sha"]}}).encode(),
            )
        if method == "GET" and url.endswith(f"/git/commits/{_BASE_COMMIT}"):
            return HTTPResponse(
                200,
                {"Content-Type": "application/json"},
                json.dumps({"sha": _BASE_COMMIT, "tree": {"sha": _BASE_TREE}}).encode(),
            )
        if method == "POST" and url.endswith("/git/blobs"):
            self.blob_counter += 1
            sha = f"{self.blob_counter:040x}" if self.blob_counter > 1 else _BLOB_SHA_1
            return HTTPResponse(
                201,
                {"Content-Type": "application/json"},
                json.dumps({"sha": sha}).encode(),
            )
        if method == "POST" and url.endswith("/git/trees"):
            return HTTPResponse(
                201,
                {"Content-Type": "application/json"},
                json.dumps({"sha": _NEW_TREE}).encode(),
            )
        if method == "POST" and url.endswith("/git/commits"):
            return HTTPResponse(
                201,
                {"Content-Type": "application/json"},
                json.dumps({"sha": _NEW_COMMIT}).encode(),
            )
        if method == "PATCH" and "/git/refs/heads/feature/" in url:
            return HTTPResponse(
                200,
                {"Content-Type": "application/json"},
                json.dumps({"ref": "refs/heads/" + url.split("/git/refs/heads/", 1)[1], "object": {"sha": parsed_body["sha"]}}).encode(),
            )
        if method == "POST" and url.endswith("/pulls"):
            return HTTPResponse(
                201,
                {"Content-Type": "application/json"},
                json.dumps({
                    "number": 42,
                    "html_url": f"https://github.com/{_REPO}/pull/42",
                    "draft": parsed_body.get("draft", True),
                    "head": {"sha": _NEW_COMMIT, "ref": parsed_body["head"]},
                    "base": {"ref": parsed_body["base"]},
                }).encode(),
            )
        if method == "GET" and url.endswith("/pulls/42"):
            return HTTPResponse(
                200,
                {"Content-Type": "application/json"},
                json.dumps({"number": 42, "head": {"sha": _NEW_COMMIT}}).encode(),
            )
        if method == "GET" and url.endswith(f"/commits/{_NEW_COMMIT}/check-runs"):
            return HTTPResponse(
                200,
                {"Content-Type": "application/json"},
                json.dumps({
                    "total_count": 1,
                    "check_runs": [
                        {"name": "unittest", "status": "completed", "conclusion": "success"}
                    ],
                }).encode(),
            )
        return HTTPResponse(404, {}, b'{"message":"not found"}')


class _FakeIntentDispatcher:
    def __init__(self, catalog: IntentCatalog | None = None) -> None:
        self._catalog = catalog or IntentCatalog(
            projects={},
            repositories={},
            folder_roots={},
        )

    def catalog(self, actor_id: str, workspace_id: str) -> IntentCatalog:
        return self._catalog


def _empty_catalog(workspace_id: str) -> IntentCatalog:
    del workspace_id
    return IntentCatalog(
        projects={},
        repositories={},
        folder_roots={},
    )


class GitHubWritePolicyTests(unittest.TestCase):
    def test_defaults_are_strictly_disabled(self) -> None:
        policy = GitHubWritePolicy()
        self.assertFalse(policy.write_enabled)
        self.assertEqual(policy.allowed_repositories, frozenset())
        self.assertTrue(policy.require_feature_branch)
        self.assertFalse(policy.allow_merge)
        self.assertFalse(policy.allow_deploy)
        with self.assertRaisesRegex(GitHubDeliveryError, "github_write_disabled"):
            policy.validate_plan(_make_plan())

    def test_merge_and_deploy_cannot_be_enabled(self) -> None:
        with self.assertRaisesRegex(ValueError, "github_merge_permanently_disabled"):
            GitHubWritePolicy(write_enabled=True, allow_merge=True)
        with self.assertRaisesRegex(ValueError, "github_deploy_permanently_disabled"):
            GitHubWritePolicy(write_enabled=True, allow_deploy=True)

    def test_allowlist_validation_and_enforcement(self) -> None:
        with self.assertRaises(ValueError):
            GitHubWritePolicy(allowed_repositories=frozenset({"invalid-repo"}))
        with self.assertRaises(ValueError):
            GitHubWritePolicy(allowed_repositories=frozenset({"owner/../evil"}))
        with self.assertRaises(ValueError):
            GitHubWritePolicy(allowed_repositories=["octo-org/demo-repo"])  # type: ignore[arg-type]

        policy = GitHubWritePolicy(
            write_enabled=True,
            allowed_repositories=frozenset({"octo-org/other-repo"}),
        )
        with self.assertRaisesRegex(GitHubDeliveryError, "github_repository_not_allowed"):
            policy.validate_plan(_make_plan(repository_id=_REPO))

    def test_protected_and_malformed_branches_rejected(self) -> None:
        policy = GitHubWritePolicy(
            write_enabled=True,
            allowed_repositories=frozenset({_REPO}),
        )
        for bad_branch in ("main", "master", "develop", "release", "MAIN", "feature/../main", "feature/a/b", "feature/bad.lock"):
            with self.subTest(branch=bad_branch), self.assertRaises(GitHubDeliveryError):
                policy.validate_plan(_make_plan(branch=bad_branch))


class DurableDeliveryReceiptStoreTests(unittest.TestCase):
    def test_memory_path_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "delivery_receipt_store_path_invalid"):
            DurableDeliveryReceiptStore(":memory:")

    def test_replay_denied_across_store_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "receipts.sqlite"
            digest = "1" * 64

            store1 = DurableDeliveryReceiptStore(db_path)
            self.assertTrue(
                store1.consume("ws-1", "owner", digest, "auth-1", repository_id=_REPO, branch="feature/a")
            )
            self.assertFalse(
                store1.consume("ws-1", "owner", digest, "auth-1")
            )
            store1.record_result(
                "ws-1", "owner", digest, "auth-1", status="succeeded",
                result={"pr_number": 42, "merged": False, "deployed": False},
            )

            # Re-open against the same SQLite file (simulating process restart).
            store2 = DurableDeliveryReceiptStore(db_path)
            self.assertTrue(store2.is_consumed("ws-1", "owner", digest, "auth-1"))
            self.assertFalse(store2.consume("ws-1", "owner", digest, "auth-1"))
            # Same (workspace, principal, plan_digest) with a fresh auth_id is also blocked.
            self.assertFalse(store2.consume("ws-1", "owner", digest, "auth-2"))

            # Different workspace, principal, or plan digest remain isolated.
            self.assertTrue(store2.consume("ws-2", "owner", digest, "auth-3"))
            self.assertTrue(store2.consume("ws-1", "other", digest, "auth-4"))
            self.assertTrue(store2.consume("ws-1", "owner", "2" * 64, "auth-5"))

            receipt = store2.get_receipt("ws-1", "owner", digest, "auth-1")
            assert receipt is not None
            self.assertEqual(receipt["status"], "succeeded")
            self.assertEqual(receipt["result"]["pr_number"], 42)
            self.assertFalse(receipt["result"]["merged"])
            self.assertFalse(receipt["result"]["deployed"])

    def test_works_with_jarvis_database_instance(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db = Database(Path(tmpdir) / "jarvis.db")
            db.initialize()
            store = DurableDeliveryReceiptStore(db)
            digest = "3" * 64
            store.consume_or_raise("ws-1", "owner", digest, "auth-1")
            with self.assertRaisesRegex(GitHubDeliveryError, "delivery_authorization_replayed"):
                store.consume_or_raise("ws-1", "owner", digest, "auth-1")


class GitHubRestDeliveryAdapterTests(unittest.TestCase):
    def test_full_rest_sequence_and_replay_denial(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "receipts.db"
            store = DurableDeliveryReceiptStore(db_path)
            transport = _FakeGitHubTransport()
            policy = GitHubWritePolicy(
                write_enabled=True,
                allowed_repositories=frozenset({_REPO}),
            )
            adapter = GitHubRestDeliveryAdapter(
                policy=policy,
                token_provider=lambda: _FAKE_TOKEN,
                transport=transport,
                receipt_store=store,
            )
            self.assertFalse(adapter.test_only)

            content = "def answer() -> int:\n    return 42\n"
            files = (
                DeliveryFileChange(
                    path="src/answer.py",
                    content=content,
                    operation="modify",
                    sha256=_sha256_text(content),
                ),
                DeliveryFileChange(path="src/old.py", content="", operation="delete"),
            )
            plan = _make_plan()
            result = adapter.deliver(
                plan,
                workspace_id="ws-1",
                principal_id="owner",
                auth_id="auth-1",
                files=files,
                include_ci_status=True,
            )

            self.assertEqual(result["branch"], plan.branch)
            self.assertEqual(result["commit_sha"], _NEW_COMMIT)
            self.assertEqual(result["pr_url"], f"https://github.com/{_REPO}/pull/42")
            self.assertEqual(result["pull_request_url"], f"https://github.com/{_REPO}/pull/42")
            self.assertEqual(result["pr_number"], 42)
            self.assertEqual(result["plan_digest"], plan.digest())
            self.assertTrue(result["draft"])
            self.assertFalse(result["merged"])
            self.assertFalse(result["deployed"])
            self.assertFalse(result["adapter_test_only"])
            self.assertEqual(result["ci"]["state"], "success")

            expected_sequence = [
                ("POST", f"https://api.github.com/repos/{_REPO}/git/refs"),
                ("GET", f"https://api.github.com/repos/{_REPO}/git/commits/{_BASE_COMMIT}"),
                ("POST", f"https://api.github.com/repos/{_REPO}/git/blobs"),
                ("POST", f"https://api.github.com/repos/{_REPO}/git/trees"),
                ("POST", f"https://api.github.com/repos/{_REPO}/git/commits"),
                ("PATCH", f"https://api.github.com/repos/{_REPO}/git/refs/heads/{plan.branch}"),
                ("POST", f"https://api.github.com/repos/{_REPO}/pulls"),
                ("GET", f"https://api.github.com/repos/{_REPO}/pulls/42"),
                ("GET", f"https://api.github.com/repos/{_REPO}/commits/{_NEW_COMMIT}/check-runs"),
            ]
            actual_sequence = [(r["method"], r["url"]) for r in transport.requests]
            self.assertEqual(actual_sequence, expected_sequence)

            # Verify no force-push and draft PR enforced.
            patch_req = transport.requests[5]
            self.assertEqual(patch_req["body"], {"sha": _NEW_COMMIT, "force": False})
            pr_req = transport.requests[6]
            self.assertTrue(pr_req["body"]["draft"])
            self.assertEqual(pr_req["body"]["head"], plan.branch)
            self.assertEqual(pr_req["body"]["base"], "main")

            # Verify delete entry uses sha: None.
            tree_entries = transport.requests[3]["body"]["tree"]
            self.assertEqual(tree_entries[1], {"path": "src/old.py", "mode": "100644", "type": "blob", "sha": None})

            # Verify Authorization header and fixed API version.
            for req in transport.requests:
                self.assertTrue(req["url"].startswith("https://api.github.com/repos/"))
                self.assertEqual(req["headers"]["Authorization"], f"Bearer {_FAKE_TOKEN}")
                self.assertEqual(req["headers"]["X-GitHub-Api-Version"], "2026-03-10")

            # Re-open receipt store and verify replay fails with zero extra HTTP calls.
            reopened_store = DurableDeliveryReceiptStore(db_path)
            reopened_adapter = GitHubRestDeliveryAdapter(
                policy=policy,
                token_provider=lambda: _FAKE_TOKEN,
                transport=transport,
                receipt_store=reopened_store,
            )
            calls_before = len(transport.requests)
            with self.assertRaisesRegex(GitHubDeliveryError, "delivery_authorization_replayed"):
                reopened_adapter.deliver(
                    plan, workspace_id="ws-1", principal_id="owner", auth_id="auth-1", files=files
                )
            self.assertEqual(len(transport.requests), calls_before)

    def test_client_compatibility_preserves_read_only_github_client(self) -> None:
        transport = _FakeGitHubTransport()
        client = GitHubClient(transport=transport)
        policy = GitHubWritePolicy(write_enabled=True, allowed_repositories=frozenset({_REPO}))
        adapter = GitHubRestDeliveryAdapter(
            policy=policy,
            token_provider=lambda: _FAKE_TOKEN,
            client=client,
        )
        branch = adapter.create_feature_branch(_make_plan())
        self.assertEqual(branch, "feature/m13g-test")
        # GitHubClient itself remains strictly read-only.
        with self.assertRaisesRegex(GitHubError, "github_read_only"):
            client.request_json("POST", f"/repos/{_REPO}/git/refs", _FAKE_TOKEN, body={})

    def test_redirect_and_error_mapping_and_token_redaction(self) -> None:
        policy = GitHubWritePolicy(write_enabled=True, allowed_repositories=frozenset({_REPO}))
        cases = [
            (HTTPResponse(302, {"Location": "https://evil.invalid/steal"}, b""), "github_redirect_rejected"),
            (HTTPResponse(401, {}, _FAKE_TOKEN.encode()), "github_write_credential_revoked"),
            (HTTPResponse(403, {}, _FAKE_TOKEN.encode()), "github_write_permission_denied"),
            (HTTPResponse(404, {}, b"{}"), "github_repository_unavailable"),
            (HTTPResponse(422, {}, b"{}"), "github_write_conflict_or_rejected"),
            (HTTPResponse(429, {}, b"{}"), "github_rate_limited"),
        ]
        for resp, expected_code in cases:
            with self.subTest(status=resp.status):
                transport = _FakeGitHubTransport(override_responses={("POST", "/git/refs"): resp})
                adapter = GitHubRestDeliveryAdapter(
                    policy=policy, token_provider=lambda: _FAKE_TOKEN, transport=transport
                )
                with self.assertRaises(GitHubDeliveryError) as ctx:
                    adapter.create_feature_branch(_make_plan())
                self.assertEqual(str(ctx.exception), expected_code)
                self.assertNotIn(_FAKE_TOKEN, str(ctx.exception))

    def test_missing_or_invalid_token_fails_closed(self) -> None:
        policy = GitHubWritePolicy(write_enabled=True, allowed_repositories=frozenset({_REPO}))
        transport = _FakeGitHubTransport()
        for bad_token in ("", "token with spaces", "bad\ntoken"):
            adapter = GitHubRestDeliveryAdapter(
                policy=policy, token_provider=lambda t=bad_token: t, transport=transport
            )
            with self.assertRaisesRegex(GitHubDeliveryError, "github_write_token_unavailable"):
                adapter.create_feature_branch(_make_plan())
        self.assertEqual(transport.requests, [])

    def test_file_validation_rejects_traversal_and_digest_mismatch(self) -> None:
        for bad in (
            DeliveryFileChange(path="../secret.py", content="x"),
            DeliveryFileChange(path="/abs/path.py", content="x"),
            DeliveryFileChange(path=".git/config", content="x"),
            DeliveryFileChange(path="a\\b.py", content="x"),
            DeliveryFileChange(path="ok.py", content="actual", sha256="0" * 64),
        ):
            with self.subTest(path=bad.path), self.assertRaises(GitHubDeliveryError):
                bad.validate()

    def test_ci_status_rejects_non_allowlisted_or_non_github_urls(self) -> None:
        policy = GitHubWritePolicy(write_enabled=True, allowed_repositories=frozenset({_REPO}))
        transport = _FakeGitHubTransport()
        adapter = GitHubRestDeliveryAdapter(
            policy=policy, token_provider=lambda: _FAKE_TOKEN, transport=transport
        )
        with self.assertRaisesRegex(GitHubDeliveryError, "github_pull_request_url_invalid"):
            adapter.get_ci_status("https://evil.invalid/octo-org/demo-repo/pull/1")
        with self.assertRaisesRegex(GitHubDeliveryError, "github_repository_not_allowed"):
            adapter.get_ci_status("https://github.com/other/repo/pull/1")
        self.assertEqual(transport.requests, [])


class GitHubDeliveryStepExecutorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "jarvis.db"
        self.db = Database(self.db_path)
        self.db.initialize()
        self.ws = self.db.create_workspace("Test", WorkspaceKind.PROJECT, "owner")
        self.transport = _FakeGitHubTransport()
        self.policy = GitHubWritePolicy(
            write_enabled=True,
            allowed_repositories=frozenset({_REPO}),
        )
        self.store = DurableDeliveryReceiptStore(self.db)
        self.adapter = GitHubRestDeliveryAdapter(
            policy=self.policy,
            token_provider=lambda: _FAKE_TOKEN,
            transport=self.transport,
            receipt_store=self.store,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_ctx(
        self,
        arguments: dict[str, str],
        prior_results: dict[str, dict[str, object]] | None = None,
        actor_id: str = "owner",
    ) -> StepExecutionContext:
        return StepExecutionContext(
            actor_id=actor_id,
            workspace_id=self.ws.id,
            run_id="run-1",
            step_id="step-1",
            step_key="deliver",
            arguments=arguments,
            prior_results=prior_results or {},
            cancel_event=Event(),
        )

    def test_default_off_returns_blocked_gated(self) -> None:
        for policy in (None, GitHubWritePolicy(write_enabled=False)):
            executor = GitHubDeliveryStepExecutor(database=self.db, write_policy=policy)
            outcome = executor.execute(self._make_ctx({"goal": "Ship feature"}))
            self.assertEqual(outcome.status, "blocked_gated")
            self.assertEqual(outcome.error_code, "github_write_disabled")
            apply_out = executor.apply_approval(
                self._make_ctx({"goal": "Ship feature"}), action_id="a1", sha256="0" * 64
            )
            self.assertEqual(apply_out.status, "blocked_gated")
            self.assertEqual(apply_out.error_code, "github_write_disabled")
        self.assertEqual(self.transport.requests, [])

    def test_workflow_supervisor_end_to_end_and_replay_protection(self) -> None:
        executor = GitHubDeliveryStepExecutor(
            database=self.db,
            write_policy=self.policy,
            delivery_adapter=self.adapter,
            receipt_store=self.store,
        )
        registry = ExecutorRegistry((executor,))
        supervisor = WorkflowSupervisor(
            database=self.db,
            registry=registry,
            intent_dispatcher=_FakeIntentDispatcher(_empty_catalog(self.ws.id)),
        )
        plan = _make_plan()
        run = supervisor.create_run(
            "owner",
            self.ws.id,
            "Deliver approved patch to GitHub",
            (
                WorkflowStepSpec(
                    step_key="deliver",
                    step_kind="github_delivery",
                    arguments={
                        "goal": "Deliver approved patch",
                        "repository_id": plan.repository_id,
                        "base_commit": plan.base_commit,
                        "branch": plan.branch,
                        "artifact_sha256": plan.artifact_sha256,
                        "commit_message": plan.commit_message,
                        "pull_request_title": plan.pull_request_title,
                        "pull_request_body": plan.pull_request_body,
                    },
                ),
            ),
        )
        expected_approval_sha = compute_delivery_approval_sha256(
            plan, base_branch="main", draft=True, files=()
        )
        paused = supervisor.run_until_pause("owner", self.ws.id, run["id"])
        self.assertEqual(paused["state"], "awaiting_approval")
        step = paused["steps"][0]
        self.assertEqual(step["state"], "awaiting_approval")
        self.assertEqual(step["approval_sha256"], expected_approval_sha)
        self.assertEqual(self.transport.requests, [])

        # Wrong digest rejected with zero HTTP calls.
        with self.assertRaisesRegex(WorkflowError, "approval_digest_mismatch"):
            supervisor.approve_step(
                "owner", self.ws.id, run["id"], step["id"],
                sha256="0" * 64, confirmed=True,
            )
        self.assertEqual(self.transport.requests, [])

        # Exact digest succeeds and returns PR metadata with merged=False/deployed=False.
        completed = supervisor.approve_step(
            "owner", self.ws.id, run["id"], step["id"],
            sha256=expected_approval_sha, confirmed=True,
        )
        self.assertEqual(completed["state"], "completed")
        done_step = completed["steps"][0]
        self.assertEqual(done_step["state"], "succeeded")
        result = done_step["result"]
        self.assertEqual(result["pr_url"], f"https://github.com/{_REPO}/pull/42")
        self.assertEqual(result["pr_number"], 42)
        self.assertEqual(result["commit_sha"], _NEW_COMMIT)
        self.assertEqual(result["branch"], plan.branch)
        self.assertEqual(result["plan_digest"], plan.digest())
        self.assertFalse(result["merged"])
        self.assertFalse(result["deployed"])

        # Re-open store & create a second run with the exact same plan -> replay blocked.
        calls_after_first = len(self.transport.requests)
        reopened_store = DurableDeliveryReceiptStore(self.db_path)
        reopened_adapter = GitHubRestDeliveryAdapter(
            policy=self.policy,
            token_provider=lambda: _FAKE_TOKEN,
            transport=self.transport,
            receipt_store=reopened_store,
        )
        reopened_executor = GitHubDeliveryStepExecutor(
            database=self.db,
            write_policy=self.policy,
            delivery_adapter=reopened_adapter,
            receipt_store=reopened_store,
        )
        ctx = self._make_ctx({
            "goal": "Deliver approved patch",
            "repository_id": plan.repository_id,
            "base_commit": plan.base_commit,
            "branch": plan.branch,
            "artifact_sha256": plan.artifact_sha256,
            "commit_message": plan.commit_message,
            "pull_request_title": plan.pull_request_title,
            "pull_request_body": plan.pull_request_body,
        })
        replay_outcome = reopened_executor.apply_approval(
            ctx, action_id="ghdel_new_attempt", sha256=expected_approval_sha
        )
        self.assertEqual(replay_outcome.status, "failed")
        self.assertEqual(replay_outcome.error_code, "delivery_authorization_replayed")
        self.assertEqual(len(self.transport.requests), calls_after_first)

    def test_builds_plan_from_prior_local_engineering_result_and_separate_store(self) -> None:
        separate_store = DurableDeliveryReceiptStore(Path(self._tmp.name) / "separate.db")
        stateless_adapter = GitHubRestDeliveryAdapter(
            policy=self.policy,
            token_provider=lambda: _FAKE_TOKEN,
            transport=self.transport,
            receipt_store=None,
        )
        executor = GitHubDeliveryStepExecutor(
            database=self.db,
            write_policy=self.policy,
            delivery_adapter=stateless_adapter,
            receipt_store=separate_store,
        )
        content = "x = 1\n"
        prior = {
            "eng": {
                "artifact_set_sha256": _ARTIFACT_SHA,
                "binding": {"commit_sha": _BASE_COMMIT, "repository_id": "a" * 32},
                "artifacts": [
                    {
                        "path": "src/x.py",
                        "content": content,
                        "sha256": _sha256_text(content),
                        "operation": "modify",
                    }
                ],
            }
        }
        ctx = self._make_ctx({"goal": "Ship fix", "repository_id": _REPO}, prior_results=prior)
        prep = executor.execute(ctx)
        self.assertEqual(prep.status, "awaiting_approval")
        self.assertEqual(prep.result["file_count"], 1)
        self.assertTrue(prep.result["plan"]["branch"].startswith("feature/"))
        self.assertFalse(prep.result["merged"])
        self.assertFalse(prep.result["deployed"])

        applied = executor.apply_approval(
            ctx, action_id=str(prep.personal_action_id), sha256=str(prep.approval_sha256)
        )
        self.assertEqual(applied.status, "succeeded")
        self.assertFalse(applied.result["merged"])
        self.assertFalse(applied.result["deployed"])

        # Replay rejected via separate store even after re-open.
        calls = len(self.transport.requests)
        executor2 = GitHubDeliveryStepExecutor(
            database=self.db,
            write_policy=self.policy,
            delivery_adapter=stateless_adapter,
            receipt_store=DurableDeliveryReceiptStore(Path(self._tmp.name) / "separate.db"),
        )
        replayed = executor2.apply_approval(
            ctx, action_id=str(prep.personal_action_id), sha256=str(prep.approval_sha256)
        )
        self.assertEqual(replayed.status, "failed")
        self.assertEqual(replayed.error_code, "delivery_authorization_replayed")
        self.assertEqual(len(self.transport.requests), calls)

    def test_executor_enforces_repo_allowlist_branch_permission_and_receipt_store(self) -> None:
        executor = GitHubDeliveryStepExecutor(
            database=self.db,
            write_policy=self.policy,
            delivery_adapter=self.adapter,
            receipt_store=self.store,
        )
        # Non-allowlisted repo.
        bad_repo = executor.execute(self._make_ctx({
            "goal": "Ship",
            "repository_id": "evil/repo",
            "base_commit": _BASE_COMMIT,
            "branch": "feature/ok",
            "artifact_sha256": _ARTIFACT_SHA,
        }))
        self.assertEqual(bad_repo.status, "failed")
        self.assertEqual(bad_repo.error_code, "github_repository_not_allowed")

        # Protected branch.
        bad_branch = executor.execute(self._make_ctx({
            "goal": "Ship",
            "repository_id": _REPO,
            "base_commit": _BASE_COMMIT,
            "branch": "main",
            "artifact_sha256": _ARTIFACT_SHA,
        }))
        self.assertEqual(bad_branch.status, "failed")

        # Reader without Permission.WRITE denied.
        self.db.grant_permission("owner", self.ws.id, "reader", Permission.READ)
        no_write = executor.execute(self._make_ctx({
            "goal": "Ship",
            "repository_id": _REPO,
            "base_commit": _BASE_COMMIT,
            "branch": "feature/ok",
            "artifact_sha256": _ARTIFACT_SHA,
        }, actor_id="reader"))
        self.assertEqual(no_write.status, "failed")
        self.assertEqual(no_write.error_code, "permission_revoked")

        # Missing receipt store fails closed on apply_approval.
        no_store_adapter = GitHubRestDeliveryAdapter(
            policy=self.policy, token_provider=lambda: _FAKE_TOKEN, transport=self.transport
        )
        no_store_exec = GitHubDeliveryStepExecutor(
            database=self.db, write_policy=self.policy, delivery_adapter=no_store_adapter
        )
        plan = _make_plan()
        ctx = self._make_ctx({
            "goal": "Ship",
            "repository_id": plan.repository_id,
            "base_commit": plan.base_commit,
            "branch": plan.branch,
            "artifact_sha256": plan.artifact_sha256,
        })
        missing_store = no_store_exec.apply_approval(
            ctx,
            action_id="a1",
            sha256=compute_delivery_approval_sha256(plan, base_branch="main", draft=True, files=()),
        )
        self.assertEqual(missing_store.status, "failed")
        self.assertEqual(missing_store.error_code, "receipt_store_required")
        self.assertEqual(self.transport.requests, [])

    def test_validate_arguments_rejects_unknown_keys(self) -> None:
        executor = GitHubDeliveryStepExecutor(database=self.db, write_policy=self.policy)
        with self.assertRaises(Exception):
            executor.validate_arguments({"goal": "ok", "allow_merge": True}, _empty_catalog(self.ws.id))

    def test_approval_digest_binds_files_base_branch_and_draft(self) -> None:
        executor = GitHubDeliveryStepExecutor(
            database=self.db,
            write_policy=self.policy,
            delivery_adapter=self.adapter,
            receipt_store=self.store,
        )
        plan = _make_plan()
        base_args = {
            "goal": "Ship fix",
            "repository_id": plan.repository_id,
            "base_commit": plan.base_commit,
            "branch": plan.branch,
            "base_branch": "main",
            "artifact_sha256": plan.artifact_sha256,
            "commit_message": plan.commit_message,
            "pull_request_title": plan.pull_request_title,
            "pull_request_body": plan.pull_request_body,
        }
        orig_content = "x = 1\n"
        orig_prior = {
            "eng": {
                "files": [
                    {
                        "path": "src/x.py",
                        "content": orig_content,
                        "operation": "modify",
                    }
                ]
            }
        }
        prep = executor.execute(self._make_ctx(base_args, prior_results=orig_prior))
        self.assertEqual(prep.status, "awaiting_approval")
        approval_sha = str(prep.approval_sha256)
        action_id = str(prep.personal_action_id)

        # Draft flag must change the digest.
        self.assertNotEqual(
            compute_delivery_approval_sha256(
                plan,
                base_branch="main",
                draft=True,
                files=(DeliveryFileChange(path="src/x.py", content=orig_content, operation="modify"),),
            ),
            compute_delivery_approval_sha256(
                plan,
                base_branch="main",
                draft=False,
                files=(DeliveryFileChange(path="src/x.py", content=orig_content, operation="modify"),),
            ),
        )

        # Tampering file content must fail approval_digest_mismatch with zero HTTP calls.
        tampered_file_prior = {
            "eng": {
                "files": [
                    {
                        "path": "src/x.py",
                        "content": "x = 999  # injected\n",
                        "operation": "modify",
                    }
                ]
            }
        }
        bad_file = executor.apply_approval(
            self._make_ctx(base_args, prior_results=tampered_file_prior),
            action_id=action_id,
            sha256=approval_sha,
        )
        self.assertEqual(bad_file.status, "failed")
        self.assertEqual(bad_file.error_code, "approval_digest_mismatch")
        self.assertEqual(self.transport.requests, [])

        # Tampering base_branch must fail approval_digest_mismatch with zero HTTP calls.
        tampered_base_args = {**base_args, "base_branch": "release-hotfix"}
        bad_base = executor.apply_approval(
            self._make_ctx(tampered_base_args, prior_results=orig_prior),
            action_id=action_id,
            sha256=approval_sha,
        )
        self.assertEqual(bad_base.status, "failed")
        self.assertEqual(bad_base.error_code, "approval_digest_mismatch")
        self.assertEqual(self.transport.requests, [])

    def test_mismatched_pr_url_repository_fails_closed(self) -> None:
        mismatched_resp = HTTPResponse(
            201,
            {"Content-Type": "application/json"},
            json.dumps({
                "number": 42,
                "html_url": "https://github.com/other-org/other-repo/pull/42",
                "draft": True,
            }).encode(),
        )
        transport = _FakeGitHubTransport(override_responses={("POST", "/pulls"): mismatched_resp})
        adapter = GitHubRestDeliveryAdapter(
            policy=self.policy,
            token_provider=lambda: _FAKE_TOKEN,
            transport=transport,
        )
        with self.assertRaisesRegex(GitHubDeliveryError, "github_pr_repository_mismatch"):
            adapter.create_pull_request(_make_plan(), _NEW_COMMIT, base_branch="main", draft=True)


if __name__ == "__main__":
    unittest.main()
