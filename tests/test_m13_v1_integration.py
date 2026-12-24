"""End-to-end HTTP integration tests for Jarvis V1 shell, lifecycle, and M13-E/F/G wiring."""
from __future__ import annotations

import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest

from jarvis_core import Database, GenerationResult, WorkspaceKind
from prototypes.m03_b1.service import LocalChatServer


class _SeqProvider:
    timeout = 60.0

    def __init__(self, *responses: str) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    def generate(
        self,
        prompt,
        model,
        *,
        system_prompt=None,
        temperature=0.0,
        max_output_tokens=1024,
        timeout=None,
    ) -> GenerationResult:
        self.calls.append((prompt, model))
        if not self.responses:
            raise AssertionError("unexpected provider call")
        return GenerationResult(model, self.responses.pop(0), True)


class M13V1IntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db_path = self.root / "state.sqlite3"
        self.db = Database(self.db_path)
        self.db.initialize()
        self.workspace = self.db.create_workspace(
            "V1 Integration WS", WorkspaceKind.PROJECT, "alice"
        )
        self.provider = _SeqProvider()
        self.server = LocalChatServer(
            0,
            generator=self.provider,
            model="synthetic-local",
            provider_name="test",
            actor_id="alice",
            database=self.db,
            pairing_code="v1-pair-code",
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self._closed = False
        self.addCleanup(self._cleanup_server)

        self.cookie = ""
        self.csrf = ""
        st, paired, headers = self._request(
            "POST", "/api/v1/session/pair", {"pairing_code": "v1-pair-code"},
            with_auth=False, with_csrf=False,
        )
        self.assertEqual(st, 200, paired)
        self.cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.csrf = paired["csrf_token"]
        st, _, _ = self._request(
            "PUT", "/api/v1/session/workspace", {"workspace_id": self.workspace.id}
        )
        self.assertEqual(st, 200)

    def _cleanup_server(self) -> None:
        if not self._closed:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=3.0)
            self._closed = True

    def _request_raw(
        self,
        method: str,
        path: str,
        payload=None,
        *,
        with_auth: bool = True,
        with_csrf: bool = True,
    ) -> tuple[int, bytes, dict[str, str]]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10.0)
        try:
            headers = {
                "Host": f"127.0.0.1:{self.port}",
                "Origin": f"http://127.0.0.1:{self.port}",
            }
            if with_auth and self.cookie:
                headers["Cookie"] = self.cookie
            if with_csrf and self.csrf and method in {"POST", "PUT", "DELETE"}:
                headers["X-Jarvis-CSRF"] = self.csrf
            body = None
            if payload is not None:
                body = json.dumps(payload).encode("utf-8")
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            resp_headers = {k: v for k, v in resp.getheaders()}
            return resp.status, raw, resp_headers
        finally:
            conn.close()

    def _request(
        self,
        method: str,
        path: str,
        payload=None,
        *,
        with_auth: bool = True,
        with_csrf: bool = True,
    ) -> tuple[int, dict, dict[str, str]]:
        status, raw, headers = self._request_raw(
            method, path, payload, with_auth=with_auth, with_csrf=with_csrf
        )
        return status, json.loads(raw.decode("utf-8")), headers

    def test_health_reports_lifecycle_recovery_and_closed_gates(self) -> None:
        self.assertIsNotNone(self.server.lifecycle)
        status, body, headers = self._request(
            "GET", "/health", with_auth=False, with_csrf=False
        )
        self.assertEqual(status, 200)
        self.assertEqual(set(body.keys()), {"status", "service", "data_connected", "lifecycle"})
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["service"], "m03-b2")
        self.assertIs(body["data_connected"], False)
        self.assertNotIn("Access-Control-Allow-Origin", headers)

        minimal = body["lifecycle"]
        self.assertIsInstance(minimal, dict)
        self.assertEqual(set(minimal.keys()), {"loopback_only", "gates", "recovery_never_resumed"})
        self.assertIs(minimal["loopback_only"], True)
        self.assertIs(minimal["recovery_never_resumed"], True)
        expected_gates = {
            "production_execution_enabled": False,
            "external_delegation_enabled": False,
            "github_write_enabled": False,
            "voice_action_authorization_enabled": False,
        }
        self.assertEqual(minimal["gates"], expected_gates)
        for forbidden in (
            "model_lifecycle",
            "resources",
            "subsystem_errors",
            "recovery_report",
            "shutdown_report",
            "schema_version",
            "port",
            "uptime_seconds",
            "host",
        ):
            self.assertNotIn(forbidden, minimal)

        # Unauthenticated access to full lifecycle health must fail closed with 401.
        st_unauth, body_unauth, _ = self._request(
            "GET", "/api/v1/lifecycle/health", with_auth=False, with_csrf=False
        )
        self.assertEqual(st_unauth, 401)
        self.assertEqual(body_unauth.get("error"), "authentication_required")

        # Authenticated paired session receives full sanitized lifecycle health_summary.
        st_auth, full, auth_headers = self._request(
            "GET", "/api/v1/lifecycle/health", with_auth=True, with_csrf=False
        )
        self.assertEqual(st_auth, 200)
        self.assertNotIn("Access-Control-Allow-Origin", auth_headers)
        self.assertEqual(full["status"], "ok")
        self.assertIs(full["loopback_only"], True)
        self.assertEqual(full["host"], "127.0.0.1")
        self.assertEqual(full["port"], self.port)
        self.assertIn("schema_version", full)
        self.assertIn("uptime_seconds", full)
        self.assertIn("model_lifecycle", full)
        self.assertIn("resources", full)
        self.assertEqual(full["gates"], expected_gates)
        recovery = full["recovery_report"]
        self.assertIsInstance(recovery, dict)
        self.assertIs(recovery["never_resumed"], True)
        self.assertIn("personal_assistant", recovery["subsystem_order"])

    def test_v1_shell_assets_served_with_strict_security_headers(self) -> None:
        expected_assets = {
            "/v1/": "text/html; charset=utf-8",
            "/v1/index.html": "text/html; charset=utf-8",
            "/v1/shell.css": "text/css; charset=utf-8",
            "/v1/v1-state.mjs": "application/javascript; charset=utf-8",
            "/v1/v1-api.mjs": "application/javascript; charset=utf-8",
            "/v1/v1-app.mjs": "application/javascript; charset=utf-8",
            "/v1/galaxy-stage.mjs": "application/javascript; charset=utf-8",
            "/v1/galaxy-webgl.mjs": "application/javascript; charset=utf-8",
            "/v1/v1-voice.mjs": "application/javascript; charset=utf-8",
            "/v1/v1-views.mjs": "application/javascript; charset=utf-8",
            "/vendor/three.module.js": "text/javascript; charset=utf-8",
        }
        for path, expected_ct in expected_assets.items():
            status, raw, headers = self._request_raw(
                "GET", path, with_auth=False, with_csrf=False
            )
            self.assertEqual(status, 200, f"GET {path} failed with {status}")
            self.assertTrue(len(raw) > 0, f"GET {path} returned empty body")
            self.assertEqual(headers.get("Content-Type"), expected_ct, path)
            self.assertEqual(headers.get("X-Frame-Options"), "DENY", path)
            self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff", path)
            csp = headers.get("Content-Security-Policy", "")
            self.assertIn("script-src 'self'", csp, path)
            self.assertIn("style-src 'self'", csp, path)
            self.assertIn("frame-ancestors 'none'", csp, path)

        # Existing root dashboard stays intact.
        status, root_raw, _ = self._request_raw(
            "GET", "/", with_auth=False, with_csrf=False
        )
        self.assertEqual(status, 200)
        self.assertIn(b"Knowledge galaxy", root_raw)

    def test_authenticated_workflow_runs_m13e_skills_and_gates_fail_closed(self) -> None:
        assert self.server.m12d is not None
        skill = self.server.m12d.register_skill(
            "alice",
            self.workspace.id,
            skill_key="v1-review-checklist",
            version="1.0.0",
            name="V1 Review Checklist",
            summary="Checklist for safe V1 verification",
            content_markdown="# V1 Checklist\n- Verify SHA-256 digests.",
            provenance={"source_kind": "owner_authored", "source_ref": "docs/v1.md"},
        )
        self.server.m12d.approve_skill(
            "alice",
            self.workspace.id,
            str(skill["id"]),
            expected_sha256=str(skill["content_sha256"]),
            confirmed=True,
        )

        # 1. M13-E skill.list and skill.get run end-to-end via authenticated HTTP.
        skill_plan = json.dumps({
            "schema_version": 1,
            "steps": [
                {"step_key": "list_skills", "step_kind": "skill.list", "arguments": {}, "depends_on": []},
                {
                    "step_key": "get_skill",
                    "step_kind": "skill.get",
                    "arguments": {"skill_id": str(skill["id"])},
                    "depends_on": ["list_skills"],
                },
            ],
        })
        self.provider.responses.append(skill_plan)
        st, body, _ = self._request(
            "POST",
            "/api/v1/workflows/from-message",
            {"goal": "List and read the approved V1 review checklist skill"},
        )
        self.assertEqual(st, 201, body)
        wf = body["workflow"]
        self.assertEqual(wf["state"], "completed", wf)
        by_key = {s["step_key"]: s for s in wf["steps"]}
        self.assertEqual(by_key["list_skills"]["state"], "succeeded")
        self.assertEqual(by_key["list_skills"]["result"]["count"], 1)
        self.assertIs(by_key["list_skills"]["result"]["trusted_instructions"], False)
        self.assertEqual(by_key["get_skill"]["state"], "succeeded")
        self.assertIs(by_key["get_skill"]["result"]["integrity_verified"], True)
        self.assertIs(by_key["get_skill"]["result"]["trusted_instructions"], False)
        self.assertIs(by_key["get_skill"]["result"]["executable"], False)

        # 2. All three gated execution/delegation/delivery capabilities fail closed.
        for step_kind, expected_code in (
            ("local_engineering", "production_execution_disabled"),
            ("external_delegation", "external_delegation_disabled"),
            ("github_delivery", "github_write_disabled"),
        ):
            gated_plan = json.dumps({
                "schema_version": 1,
                "steps": [
                    {
                        "step_key": "gated_step",
                        "step_kind": step_kind,
                        "arguments": {"goal": f"Attempt {step_kind}"},
                        "depends_on": [],
                    }
                ],
            })
            self.provider.responses.append(gated_plan)
            st_g, body_g, _ = self._request(
                "POST",
                "/api/v1/workflows/from-message",
                {"goal": f"Attempt gated {step_kind}"},
            )
            self.assertEqual(st_g, 201, body_g)
            step = body_g["workflow"]["steps"][0]
            self.assertEqual(step["state"], "blocked_gated", (step_kind, step))
            self.assertEqual(step["error_code"], expected_code, (step_kind, step))

    def test_server_close_completes_with_clean_shutdown_report(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3.0)
        self._closed = True
        report = self.server.last_shutdown_report
        self.assertIsNotNone(report)
        self.assertIs(report.clean, True, report.to_dict())
        self.assertEqual(report.threads_timed_out, ())
        self.assertEqual(report.errors, ())


if __name__ == "__main__":
    unittest.main()
