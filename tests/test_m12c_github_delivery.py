from __future__ import annotations

import unittest

from jarvis_core.github_delivery import (
    ApprovalControlledGitHubDelivery,
    GitHubDeliveryError,
    GitHubDeliveryPlan,
    MockGitHubDeliveryAdapter,
)


class GitHubDeliveryFoundationTests(unittest.TestCase):
    def setUp(self):
        self.plan = GitHubDeliveryPlan(
            repository_id="repo-123",
            base_commit="a" * 40,
            branch="feature/synthetic",
            artifact_sha256="b" * 64,
            commit_message="Implement synthetic change",
            pull_request_title="Synthetic change",
            pull_request_body="Test-only pull request.",
        )

    def test_mock_adapter_requires_exact_one_use_approval(self):
        adapter = MockGitHubDeliveryAdapter()
        delivery = ApprovalControlledGitHubDelivery(adapter)
        authorization = delivery.authorize(
            self.plan, "owner", confirmed=True
        )
        result = delivery.deliver(self.plan, authorization, principal_id="owner")
        self.assertTrue(result["adapter_test_only"])
        self.assertFalse(result["merged"])
        self.assertFalse(result["deployed"])
        self.assertEqual(
            adapter.calls,
            ["create_branch", "create_commit", "push_branch", "create_pull_request", "get_ci"],
        )
        with self.assertRaisesRegex(GitHubDeliveryError, "replayed"):
            delivery.deliver(self.plan, authorization, principal_id="owner")

    def test_tampered_plan_and_non_test_adapter_fail_closed(self):
        delivery = ApprovalControlledGitHubDelivery(MockGitHubDeliveryAdapter())
        authorization = delivery.authorize(
            self.plan, "owner", confirmed=True
        )
        tampered = GitHubDeliveryPlan(
            **{**self.plan.__dict__, "branch": "feature/other"}
        )
        with self.assertRaisesRegex(GitHubDeliveryError, "authorization_invalid"):
            delivery.deliver(tampered, authorization, principal_id="owner")

        class LiveAdapter:
            test_only = False

        live = ApprovalControlledGitHubDelivery(LiveAdapter())
        auth = live.authorize(self.plan, "owner", confirmed=True)
        with self.assertRaisesRegex(GitHubDeliveryError, "production_github_writes_disabled"):
            live.deliver(self.plan, auth, principal_id="owner")

    def test_protected_or_pathological_branch_is_rejected(self):
        for branch in ("main", "feature/../main", "feature/a/b", "release"):
            with self.subTest(branch=branch), self.assertRaises(GitHubDeliveryError):
                GitHubDeliveryPlan(
                    **{**self.plan.__dict__, "branch": branch}
                ).validate()


if __name__ == "__main__":
    unittest.main()
