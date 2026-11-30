from __future__ import annotations

import io
import json
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
import zipfile
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from jarvis_core.github_client import (GitHubClient, GitHubError, HTTPResponse,
                                       MAX_LOG_ARCHIVE, UrllibTransport)
from jarvis_core.github_service import GitHubService
from jarvis_core.model_provider import GenerationResult
from jarvis_core.storage import Database, WorkspaceKind
from prototypes.m03_b1.service import API_PREFIX, make_server


class Credentials:
    def __init__(self):
        self.values = {}

    def put(self, reference, value): self.values[reference] = value
    def get(self, reference): return self.values.get(reference)
    def delete(self, reference): self.values.pop(reference, None)


class Transport:
    def __init__(self):
        self.responses = []
        self.calls = []
    def request(self, method, url, headers, body, *, timeout, max_bytes):
        self.calls.append((method, url, dict(headers), body, max_bytes))
        if not self.responses: raise AssertionError(url)
        return self.responses.pop(0)


class Provider:
    def generate(self, prompt, model, **kwargs):
        return GenerationResult(model, "The pull request updates the parser [D1].", True)


class GitHubHTTPTests(unittest.TestCase):
    def test_urllib_transport_preserves_redirect_and_http_error_responses(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "https://abc.blob.core.windows.net/log.zip")
                    self.end_headers()
                else:
                    self.send_response(404)
                    self.end_headers()
                    self.wfile.write(b"missing")

            def log_message(self, *_args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        transport = UrllibTransport()
        base = f"http://127.0.0.1:{server.server_port}"

        redirect = transport.request("GET", base + "/redirect", {}, None,
                                     timeout=2, max_bytes=128)
        self.assertEqual(redirect.status, 302)
        self.assertEqual(redirect.headers["Location"],
                         "https://abc.blob.core.windows.net/log.zip")
        missing = transport.request("GET", base + "/missing", {}, None,
                                    timeout=2, max_bytes=128)
        self.assertEqual(missing.status, 404)
        self.assertEqual(missing.body, b"missing")

    def test_urllib_transport_rejects_oversized_success_body(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"123456")

            def log_message(self, *_args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        with self.assertRaisesRegex(GitHubError, "github_response_too_large"):
            UrllibTransport().request("GET", f"http://127.0.0.1:{server.server_port}/",
                                      {}, None, timeout=2, max_bytes=4)

    def test_workflow_log_redirect_download_is_bounded_and_drops_bearer(self):
        archive_out = io.BytesIO()
        with zipfile.ZipFile(archive_out, "w") as archive:
            archive.writestr("job/step.log", "bounded log")
        archive_bytes = archive_out.getvalue()
        transport = Transport()
        transport.responses = [
            HTTPResponse(302, {
                "Location": "https://abc.blob.core.windows.net/logs?sig=temporary",
                "Content-Type": "application/zip",
            }, b""),
            HTTPResponse(200, {"Content-Type": "application/zip"}, archive_bytes),
        ]
        client = GitHubClient(transport)
        url, content_type = client.request_log_redirect(
            "/repos/owner/repo/actions/runs/1/logs", "ghu_not-for-output")
        fetched = client.fetch_log_archive(url, content_type=content_type)
        self.assertEqual(fetched, archive_bytes)
        self.assertLessEqual(len(fetched), MAX_LOG_ARCHIVE)
        self.assertEqual(transport.calls[0][2]["Authorization"],
                         "Bearer ghu_not-for-output")
        self.assertNotIn("Authorization", transport.calls[1][2])
        self.assertEqual(transport.calls[1][4], MAX_LOG_ARCHIVE)
        logs = GitHubService._extract_zip_logs(fetched)
        self.assertEqual(logs[0]["content"], "bounded log")

    def test_workflow_log_invalid_redirect_and_api_redirect_are_rejected(self):
        transport = Transport()
        transport.responses = [HTTPResponse(302, {
            "Location": "https://evil.example/log.zip",
        }, b"")]
        client = GitHubClient(transport)
        with self.assertRaisesRegex(GitHubError, "unsafe_download_url"):
            client.request_log_redirect(
                "/repos/owner/repo/actions/runs/1/logs", "ghu_not-for-output")
        transport.responses = [HTTPResponse(302, {"Location": "https://evil.example/"}, b"")]
        with self.assertRaises(GitHubError) as caught:
            client.request_json("GET", "/user", "ghu_not-for-output")
        self.assertEqual(caught.exception.status, 302)

    def test_malformed_log_archive_fails_closed(self):
        with self.assertRaisesRegex(GitHubError, "github_log_archive_invalid"):
            GitHubService._extract_zip_logs(b"not a zip archive")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Database(Path(self.temp.name) / "db.sqlite3")
        self.db.initialize()
        self.db.create_workspace("One", WorkspaceKind.PROJECT, "alice", "w1")
        self.db.create_workspace("Two", WorkspaceKind.PROJECT, "alice", "w2")
        self.creds = Credentials()
        self.transport = Transport()
        self.client = GitHubClient(self.transport)
        self.server = make_server(0, generator=Provider(), model="local-test",
            actor_id="alice", database=self.db, pairing_code="pair-code",
            github_client=self.client, github_credentials=self.creds)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.cookie = None
        self.csrf = None
        status, headers, body = self.request(f"{API_PREFIX}/session/pair", method="POST",
                                             payload={"pairing_code": "pair-code"})
        self.assertEqual(status, 200)
        self.cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.csrf = json.loads(body)["csrf_token"]
        self.request(f"{API_PREFIX}/session/workspace", method="PUT",
                     payload={"workspace_id": "w1"}, csrf=self.csrf)
        self.seed_connection()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp.cleanup()

    def seed_connection(self):
        ref = "jarvis/github/" + "b" * 48
        self.creds.put(ref, {"access_token": "ghu_test", "refresh_token": "ghr_test",
            "access_expires_at": 9999999999, "refresh_expires_at": 9999999999})
        with self.db._connection() as con:
            con.execute("""INSERT INTO github_connections
                (id,workspace_id,principal_id,github_user_id,login,credential_ref,
                 granted_permissions_json,access_expires_at,refresh_expires_at,state,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,NULL,NULL,'active','now','now')""",
                ("2" * 32, "w1", "alice", 123, "synthetic", ref, "{}"))
            con.commit()

    def request(self, path, *, method="GET", payload=None, csrf=None):
        headers = {"Host": self.server.expected_host, "Origin": self.server.expected_origin}
        if self.cookie: headers["Cookie"] = self.cookie
        if csrf: headers["X-Jarvis-CSRF"] = csrf
        data = None if payload is None else json.dumps(payload).encode()
        if data is not None: headers["Content-Type"] = "application/json"
        request = Request("http://" + self.server.expected_host + path,
                          data=data, headers=headers, method=method)
        try:
            with urlopen(request, timeout=15) as response:
                return response.status, response.headers, response.read()
        except HTTPError as response:
            with response:
                return response.code, response.headers, response.read()

    def test_github_status_is_authenticated_workspace_scoped_and_redacted(self):
        status, _, body = self.request(f"{API_PREFIX}/github/status")
        self.assertEqual(status, 200)
        encoded = body.decode()
        self.assertIn("synthetic", encoded)
        self.assertNotIn("ghu_test", encoded)
        self.assertNotIn("jarvis/github/", encoded)
        status, _, _ = self.request(f"{API_PREFIX}/github/status", method="POST", payload={})
        self.assertNotEqual(status, 200)

    def test_workspace_switch_cannot_reuse_another_workspaces_connection(self):
        status, _, _ = self.request(f"{API_PREFIX}/session/workspace", method="PUT",
                                    payload={"workspace_id": "w2"}, csrf=self.csrf)
        self.assertEqual(status, 200)
        status, _, body = self.request(f"{API_PREFIX}/github/repositories")
        self.assertEqual(status, 401, body.decode())

    def test_reads_require_auth_and_github_mutation_routes_are_not_exposed(self):
        old_cookie, self.cookie = self.cookie, None
        status, _, _ = self.request(f"{API_PREFIX}/github/repositories")
        self.assertEqual(status, 401)
        self.cookie = old_cookie
        status, _, _ = self.request(f"{API_PREFIX}/github/merge", method="POST",
                                    payload={}, csrf=self.csrf)
        self.assertEqual(status, 404)

    def test_repository_discovery_is_bounded_and_uses_only_fixed_api_host(self):
        self.transport.responses = [HTTPResponse(200, {}, json.dumps([{
            "id": 77, "full_name": "owner/private-repo", "private": True,
            "default_branch": "main", "updated_at": "now", "permissions": {"pull": True},
        }]).encode())]
        status, _, body = self.request(f"{API_PREFIX}/github/repositories")
        self.assertEqual(status, 200, body.decode())
        self.assertIn("owner/private-repo", body.decode())

    def test_github_analysis_uses_local_reasoning_and_reports_remote_revision(self):
        sha = "a" * 40
        self.transport.responses = [
            HTTPResponse(200, {}, json.dumps({"id": 77, "full_name": "owner/repo", "private": True,
                "default_branch": "main", "updated_at": "now", "permissions": {}}).encode()),
            HTTPResponse(200, {}, json.dumps({"id": 901, "number": 13, "title": "Fix parser",
                "state": "open", "base": {"sha": "b" * 40}, "head": {"sha": sha},
                "html_url": "https://github.com/owner/repo/pull/13", "updated_at": "now",
                "body": "Update parser behavior"}).encode()),
            HTTPResponse(200, {}, json.dumps({"id": 77, "full_name": "owner/repo", "private": True,
                "default_branch": "main", "updated_at": "now", "permissions": {}}).encode()),
            HTTPResponse(200, {}, b"[]"),
            HTTPResponse(200, {}, json.dumps({"id": 77, "full_name": "owner/repo", "private": True,
                "default_branch": "main", "updated_at": "now", "permissions": {}}).encode()),
        ]
        status, _, body = self.request(f"{API_PREFIX}/github/analyze", method="POST", csrf=self.csrf,
            payload={"github_repository_id": 77, "kind": "pull_request", "identifier": "13",
                     "prompt": "Summarize the changes"})
        self.assertEqual(status, 200, body.decode())
        result = json.loads(body)
        self.assertIn("[D1]", result["analysis"])
        self.assertEqual(result["evidence"]["provenance"][0]["source_revision"], sha)
        self.assertFalse(result["remote_content_retained"])

    def test_workflow_diagnostic_http_rejects_unissued_root_cause(self):
        sha = "c" * 40
        archive_out = io.BytesIO()
        with zipfile.ZipFile(archive_out, "w") as archive:
            archive.writestr("job/windows.log",
                "FAIL: test_retry\nTraceback (most recent call last):\nAssertionError: 2 != 1\n")
        run = {"id": 123, "name": "CI", "event": "pull_request", "status": "completed",
               "conclusion": "failure", "head_branch": "feature/retry", "head_sha": sha,
               "html_url": "https://github.com/owner/repo/actions/runs/123",
               "pull_requests": [{"number": 13, "head": {"sha": sha}, "base": {"sha": "b" * 40}}]}
        pull = {"id": 901, "number": 13, "title": "Retry guard", "state": "open",
                "base": {"sha": "b" * 40}, "head": {"sha": sha},
                "html_url": "https://github.com/owner/repo/pull/13", "updated_at": "now"}
        patch_text = ("@@ -1,2 +1,2 @@\n-    if timeout > remaining:\n"
                      "+    if timeout >= remaining:\n         break\n")
        unified_diff = "\n".join(["diff --git a/src/retry.py b/src/retry.py",
            "--- a/src/retry.py", "+++ b/src/retry.py", patch_text])
        repo = {"id": 77, "full_name": "owner/repo", "private": True,
                "default_branch": "main", "updated_at": "now", "permissions": {}}
        def ok(value):
            return HTTPResponse(200, {}, json.dumps(value).encode())
        self.transport.responses = [
            ok(repo), ok({"workflow_runs": [run]}),
            ok(repo),
            HTTPResponse(302, {"Location": "https://abc.blob.core.windows.net/logs?sig=x",
                               "Content-Type": "application/zip"}, b""),
            HTTPResponse(200, {"Content-Type": "application/zip"}, archive_out.getvalue()),
            ok(repo), ok(pull),
            ok(repo), HTTPResponse(200, {}, unified_diff.encode()),
            ok(repo), ok({"sha":sha,"commit":{"message":"synthetic"},"files":[{
                "filename":"src/retry.py","sha":"d"*40,"status":"modified","patch":patch_text}]}),
            ok(repo),
        ]

        class InvalidDiagnosticProvider:
            def __init__(self): self.calls = 0
            def generate(self, prompt, model, **kwargs):
                self.calls += 1
                return GenerationResult(model, json.dumps({
                    "observed_failure_ids": [], "source_component_ids": [],
                    "root_cause_finding_id": "fabricated-finding",
                    "root_cause_source_component_id": "fabricated-source",
                    "citations": [], "uncertainty": [],
                    "recommended_source_component_ids": [], "comparison_checks": [],
                }), True)

        invalid = InvalidDiagnosticProvider()
        self.server.generator = invalid
        self.server.reasoning_orchestrator.provider = invalid
        status, _, body = self.request(f"{API_PREFIX}/github/analyze", method="POST",
            payload={"github_repository_id":77,"kind":"workflow_run","identifier":"123",
                     "prompt":"Diagnose the failed retry test."}, csrf=self.csrf)
        self.assertEqual(status, 422, body.decode())
        result = json.loads(body)
        self.assertEqual(result["error"], "diagnostic_validation_failed")
        self.assertGreaterEqual(invalid.calls, 1)
        self.assertFalse(self.service_retains_remote_content(result))

    @staticmethod
    def service_retains_remote_content(value):
        return value.get("remote_content_retained") is True or "content" in value


if __name__ == "__main__":
    unittest.main()
