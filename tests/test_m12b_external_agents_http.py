"""Authenticated loopback HTTP tests for M12-B external-agent delegation routes."""
from __future__ import annotations

import http.client
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest

from jarvis_core.developer import DeveloperRepositoryService
from jarvis_core.external_agents import ExternalAgentProviderKind
from jarvis_core.model_provider import GenerationResult
from jarvis_core.storage import Database, WorkspaceKind
from jarvis_core.t3_code_adapter import (
    CommandOutcome,
    ExternalProviderRegistry,
    ProviderAvailabilityStatus,
    ProviderDescriptor,
    T3CodeCliAdapter,
)
from prototypes.m03_b1.service import LocalChatServer


class _FakeProvider:
    def generate(self, model: str, prompt: str, *, system: str | None = None, settings=None, timeout=None) -> GenerationResult:
        return GenerationResult(model=model, text="{}", done=True)


def _init_git_repo(repo_dir: Path) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True)
    (repo_dir / "app.py").write_text("print('hi')\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo_dir, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()


class M12BExternalAgentsHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.db = Database(self.root / "jarvis.sqlite3")
        self.db.initialize()
        self.ws = self.db.create_workspace("Engineering", WorkspaceKind.PROJECT, "alice")

        approved_root = self.root / "repos"
        repo_dir = approved_root / "demo"
        head = _init_git_repo(repo_dir)
        approved = self.db.register_approved_root("alice", self.ws.id, approved_root)
        dev = DeveloperRepositoryService(self.db)
        self.repo = dev.register("alice", self.ws.id, approved.id, repo_dir, confirmed=True)
        dev.index_confirmed("alice", self.ws.id, self.repo.id, head)

        fake_exe = self.root / "t3.cmd"
        fake_exe.write_text("", encoding="utf-8")
        adapter = T3CodeCliAdapter(
            executable_path=fake_exe,
            runner=lambda argv, stdin, timeout: (
                CommandOutcome(0, "t3 v0.1.12\n", "") if "--version" in argv
                else CommandOutcome(0, json.dumps({"threadId": "thr-http-001"}), "") if "start" in argv
                else CommandOutcome(0, json.dumps({"status": "completed", "summary": "OK"}), "")
            ),
        )
        reg = ExternalProviderRegistry()
        reg.register(
            ProviderDescriptor(
                provider_name="t3-code",
                provider_kind=ExternalAgentProviderKind.T3_CODE,
                status=ProviderAvailabilityStatus.AVAILABLE,
                is_live=True,
                models=("gpt-5",),
                supports_read_only=True,
                supports_mutating_isolated=False,
                billable=True,
                cost_tracking_available=False,
                privacy_boundary="external_authorized",
            ),
            adapter=adapter,
        )

        self.service = LocalChatServer(
            0,
            generator=_FakeProvider(),
            model="qwen3.5-4b",
            provider_name="stub",
            pairing_code="123456",
            database=self.db,
            actor_id="alice",
            live_external_agents_enabled=False,  # Default-off opt-in boundary
            external_provider_registry=reg,
        )
        self.port = self.service.server_address[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.service.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)
        self.cookie, self.csrf = self._pair_and_select_workspace()

    def _stop_server(self) -> None:
        self.service.shutdown()
        self.service.server_close()
        self.thread.join(timeout=3)

    def _req(self, method: str, path: str, body: dict | None = None, *, cookie: str | None = None, csrf: str | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Host": f"127.0.0.1:{self.port}", "Origin": self.origin}
        if cookie:
            headers["Cookie"] = cookie
        if csrf:
            headers["X-Jarvis-CSRF"] = csrf
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        set_cookie = resp.getheader("Set-Cookie")
        conn.close()
        return resp.status, json.loads(raw) if raw else {}, set_cookie

    def _pair_and_select_workspace(self) -> tuple[str, str]:
        st, data, set_cookie = self._req("POST", "/api/v1/session/pair", {"pairing_code": "123456"})
        self.assertEqual(st, 200)
        cookie = set_cookie.split(";", 1)[0]
        csrf = data["csrf_token"]
        st, _, _ = self._req("PUT", "/api/v1/session/workspace", {"workspace_id": self.ws.id}, cookie=cookie, csrf=csrf)
        self.assertEqual(st, 200)
        return cookie, csrf

    def test_external_delegation_http_flow_strict_validation_and_default_off_gate(self) -> None:
        # Unauthenticated rejected
        st, _, _ = self._req("GET", "/api/v1/external-agents/providers")
        self.assertEqual(st, 401)

        # List providers
        st, provs, _ = self._req("GET", "/api/v1/external-agents/providers", cookie=self.cookie)
        self.assertEqual(st, 200)
        self.assertEqual(provs["providers"][0]["provider_name"], "t3-code")
        self.assertFalse(provs["providers"][0]["live_external_agents_enabled"])

        # Strict boolean validation rejects string "true"
        st, _, _ = self._req(
            "POST", "/api/v1/external-agents/providers",
            {"provider_name": "t3-code", "enabled": "true"},
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 400)

        # Configure provider properly
        st, _, _ = self._req(
            "POST", "/api/v1/external-agents/providers",
            {"provider_name": "t3-code", "enabled": True, "allow_billable": True, "preferred_model": "gpt-5"},
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 200)

        # Create project & task
        st, pdata, _ = self._req(
            "POST", "/api/v1/projects",
            {"name": "Demo", "repository_id": self.repo.id},
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 201)
        pid = pdata["project"]["id"]
        st, _, _ = self._req(
            "POST", f"/api/v1/projects/{pid}/tasks",
            {"task_key": "T-001", "title": "Analyze app.py"},
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 201)

        # Conversational propose-next returns proposal only
        st, prop, _ = self._req(
            "POST", "/api/v1/external-agents/propose-next",
            {"project_id": pid, "preferred_provider": "t3-code"},
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 200)
        self.assertTrue(prop["proposal_only"])

        # Prepare delegation
        st, sdata, _ = self._req(
            "POST", "/api/v1/external-agents/sessions",
            {
                "project_id": pid, "task_key": "T-001", "provider_name": "t3-code",
                "idempotency_key": "http-idem-1", "model": "gpt-5", "allowed_paths": ["app.py"],
            },
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 201)
        sess = sdata["session"]

        # Authorize delegation
        st, auth_data, _ = self._req(
            "POST", f"/api/v1/external-agents/sessions/{sess['id']}/authorize",
            {
                "expected_contract_sha256": sess["contract_sha256"],
                "confirmed": True,
                "allow_billable_confirmed": True,
            },
            cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 200)
        self.assertEqual(auth_data["session"]["state"], "authorized")

        # Default-off live_external_agents_enabled=False returns HTTP 423
        st, err, _ = self._req(
            "POST", f"/api/v1/external-agents/sessions/{sess['id']}/start",
            {}, cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 423)
        self.assertEqual(err["error"], "live_external_agents_disabled")

        # Existing M09 execution gate remains HTTP 423
        st, err2, _ = self._req(
            "POST", f"/api/v1/engineering/jobs/{'a' * 32}/execute",
            {"confirmed": True}, cookie=self.cookie, csrf=self.csrf,
        )
        self.assertEqual(st, 423)
        self.assertEqual(err2["error"], "real_execution_disabled")


if __name__ == "__main__":
    unittest.main()
