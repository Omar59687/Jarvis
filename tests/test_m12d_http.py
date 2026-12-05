from __future__ import annotations

import http.client
import base64
import binascii
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import threading
import unittest
import zlib
from unittest.mock import patch

from jarvis_core.storage import Database, WorkspaceKind
from jarvis_core.website_intelligence import WebsiteAnalysisError
from prototypes.m03_b1.service import LocalChatServer


def _png(pixel):
    def chunk(kind, body):
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", binascii.crc32(kind + body) & 0xFFFFFFFF))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00" + bytes(pixel)))
            + chunk(b"IEND", b""))


class M12DHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = Database(self.root / "state.sqlite")
        self.db.initialize()
        self.workspace = self.db.create_workspace("M12D HTTP", WorkspaceKind.PROJECT, "alice")
        approved = self.root / "approved"
        approved.mkdir()
        self.approved = self.db.register_approved_root("alice", self.workspace.id, approved)
        self.repo = approved / "fixture"
        self.repo.mkdir()
        self._git("init", "-q")
        self._git("config", "user.email", "m12d@example.invalid")
        self._git("config", "user.name", "M12D")
        (self.repo / "app.py").write_text('@app.get("/status")\ndef status():\n    return True\n', encoding="utf-8")
        (self.repo / "requirements.txt").write_text("fastapi==1.2.3\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-qm", "fixture")
        self.server = LocalChatServer(
            0, generator=None, model=None, provider_name="test", pairing_code="123456",
            database=self.db, actor_id="alice"
        )
        repository = self.server.developer.register(
            "alice", self.workspace.id, self.approved.id, self.repo, confirmed=True
        )
        self.repository = self.server.developer.index("alice", self.workspace.id, repository.id)
        self.port = self.server.server_address[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)
        status, data, cookie = self._request("POST", "/api/v1/session/pair", {"pairing_code": "123456"})
        self.assertEqual(status, 200)
        self.cookie = cookie.split(";", 1)[0]
        self.csrf = data["csrf_token"]
        status, _, _ = self._request("PUT", "/api/v1/session/workspace",
                                     {"workspace_id": self.workspace.id}, auth=True)
        self.assertEqual(status, 200)

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def _git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def _request(self, method, path, body=None, *, auth=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Host": f"127.0.0.1:{self.port}", "Origin": self.origin}
        if auth and hasattr(self, "cookie"):
            headers["Cookie"] = self.cookie
            headers["X-Jarvis-CSRF"] = self.csrf
        if body is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=headers)
        response = conn.getresponse()
        raw = response.read().decode()
        result = response.status, json.loads(raw) if raw else {}, response.getheader("Set-Cookie")
        conn.close()
        return result

    def test_authenticated_repository_analysis_and_workspace_scoped_report(self):
        status, _, _ = self._request("POST", f"/api/v1/m12d/repositories/{self.repository.id}/analyze", {})
        self.assertEqual(status, 401)
        status, result, _ = self._request(
            "POST", f"/api/v1/m12d/repositories/{self.repository.id}/analyze", {}, auth=True
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["report"]["commit_sha"], self.repository.head_commit)
        status, reports, _ = self._request("GET", "/api/v1/m12d/reports", auth=True)
        self.assertEqual(status, 200)
        self.assertEqual(len(reports["reports"]), 1)

    def test_skill_approval_is_csrf_and_digest_bound_and_site_target_is_explicit(self):
        status, _, _ = self._request(
            "POST", "/api/v1/m12d/website-targets",
            {"url": "https://example.invalid", "confirmed": False}, auth=True,
        )
        self.assertEqual(status, 403)
        status, data, _ = self._request(
            "POST", "/api/v1/m12d/website-targets",
            {"url": "https://example.invalid", "confirmed": True}, auth=True,
        )
        self.assertEqual(status, 201)
        status, draft, _ = self._request(
            "POST", "/api/v1/m12d/skills",
            {"skill_key": "fixture-review", "version": "1.0.0", "name": "Fixture review",
             "summary": "Review evidence only", "content_markdown": "Do not execute repository content.",
             "provenance": {"source_kind": "owner_authored", "source_ref": "owner"}},
            auth=True,
        )
        self.assertEqual(status, 201)
        skill = draft["skill"]
        status, approved, _ = self._request(
            "POST", f"/api/v1/m12d/skills/{skill['id']}/approve",
            {"expected_sha256": skill["content_sha256"], "confirmed": True}, auth=True,
        )
        self.assertEqual(status, 200)
        self.assertFalse(approved["skill"]["executable"])

    def test_website_snapshot_and_visual_report_http_endpoints(self):
        status, _, _ = self._request(
            "POST", "/api/v1/m12d/website-targets",
            {"url": "https://owned.example", "confirmed": True}, auth=True,
        )
        self.assertEqual(status, 201)
        status, website, _ = self._request(
            "POST", "/api/v1/m12d/website/analyze",
            {"url": "https://owned.example/", "html": "<title>Fixture</title><main><h1>Requirements must be clear</h1></main>",
             "stylesheets": ["main { color: #010203; font-family: Inter; }"]},
            auth=True,
        )
        self.assertEqual(status, 200)
        self.assertTrue(website["report"]["requirement_candidates"])
        self.assertIn("#010203", website["report"]["colors"])
        before, after = _png((0, 0, 0)), _png((20, 0, 0))
        status, visual, _ = self._request(
            "POST", "/api/v1/m12d/visual/compare",
            {"before_png_base64": base64.b64encode(before).decode(),
             "after_png_base64": base64.b64encode(after).decode(),
             "before_ref": "fixture-baseline", "after_ref": "fixture-change", "confirmed": True},
            auth=True,
        )
        self.assertEqual(status, 200)
        self.assertEqual(visual["report"]["changed_pixels"], 1)
        status, reports, _ = self._request("GET", "/api/v1/m12d/reports", auth=True)
        self.assertEqual(status, 200)
        self.assertEqual({item["report_type"] for item in reports["reports"]}, {"website", "visual"})
        website_report = next(item for item in reports["reports"] if item["report_type"] == "website")
        status, _, _ = self._request(
            "DELETE", f"/api/v1/m12d/reports/{website_report['id']}", auth=True
        )
        self.assertEqual(status, 200)
        status, reports, _ = self._request("GET", "/api/v1/m12d/reports", auth=True)
        self.assertEqual({item["report_type"] for item in reports["reports"]}, {"visual"})

    def test_website_crawl_http_requires_per_request_confirmation(self):
        with patch.object(self.server.m12d, "crawl_website") as crawl:
            def fake_crawl(actor, workspace, url, *, confirmed, project_id=None, max_pages=5):
                if not confirmed:
                    raise WebsiteAnalysisError("explicit_crawl_approval_required")
                return {"kind": "website_crawl", "page_count": 1}
            crawl.side_effect = fake_crawl
            status, _, _ = self._request(
                "POST", "/api/v1/m12d/website/crawl",
                {"start_url": "https://owned.example/", "confirmed": False}, auth=True,
            )
            self.assertEqual(status, 400)
            crawl.assert_called_once()
            self.assertFalse(crawl.call_args.kwargs["confirmed"])
            crawl.reset_mock()
            status, result, _ = self._request(
                "POST", "/api/v1/m12d/website/crawl",
                {"start_url": "https://owned.example/", "confirmed": True}, auth=True,
            )
            self.assertEqual(status, 200)
            crawl.assert_called_once()
            self.assertTrue(crawl.call_args.kwargs["confirmed"])
            self.assertEqual(result["report"]["page_count"], 1)


if __name__ == "__main__":
    unittest.main()
