from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from jarvis_core import Database, GenerationResult, Permission, WorkspaceKind
from jarvis_core.ingestion import FolderSynchronizer
from jarvis_core.retrieval import SearchIndex
from prototypes.m03_b1.service import API_PREFIX, make_server


class FakeProvider:
    def __init__(self, text="The code is Amber-7 [D1]."):
        self.text = text
        self.calls = []
        self.on_generate = None

    def generate(self, prompt, model, *, system_prompt=None, temperature=0.3,
                 max_output_tokens=192):
        if isinstance(system_prompt, str) and system_prompt.startswith("Classify one Jarvis user request"):
            return GenerationResult(
                model, '{"schema_version":1,"intent":"conversation","tool":null,"arguments":{},'
                       '"clarification":null}', True,
            )
        self.calls.append((prompt, model, system_prompt, temperature, max_output_tokens))
        if self.on_generate:
            self.on_generate()
        return GenerationResult(model, self.text, True)


class P2AWorkspaceChatTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.db = Database(self.base / "jarvis.sqlite3")
        self.db.initialize()
        self.db.create_workspace("Synthetic Atlas", WorkspaceKind.PROJECT, "alice", "ws-a")
        self.db.create_workspace("Private", WorkspaceKind.PERSONAL, "bob", "ws-b")
        self.db.grant_permission("alice", "ws-a", "alice", Permission.WRITE)
        self.root_path = self.base / "source"
        self.root_path.mkdir()
        self.root = self.db.register_approved_root("alice", "ws-a", self.root_path)
        (self.root_path / "facts.txt").write_text("Fictional room code Amber-7", encoding="utf-8")
        FolderSynchronizer(self.db).sync("alice", "ws-a", self.root.id)
        self.provider = FakeProvider()
        self.server = make_server(0, generator=self.provider, model="test-model",
                                  actor_id="alice", database=self.db, pairing_code="one-time")
        self.server._test_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server._test_thread.start()
        status, headers, body = self.request("POST", f"{API_PREFIX}/session/pair",
                                             {"pairing_code": "one-time"})
        self.assertEqual(status, 200, body)
        self.cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.csrf = json.loads(body)["csrf_token"]
        self.request("PUT", f"{API_PREFIX}/session/workspace", {"workspace_id": "ws-a"})

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.server._test_thread.join(timeout=2)
        self.temp.cleanup()

    def request(self, method, path, payload=None, *, include_csrf=True):
        headers = {"Host": self.server.expected_host, "Origin": self.server.expected_origin,
                   "Cookie": getattr(self, "cookie", "")}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
            if include_csrf:
                headers["X-Jarvis-CSRF"] = getattr(self, "csrf", "")
        elif method == "DELETE" and include_csrf:
            headers["X-Jarvis-CSRF"] = getattr(self, "csrf", "")
        request = Request(f"http://{self.server.expected_host}{path}", data=data,
                          headers=headers, method=method)
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, response.headers, response.read()
        except HTTPError as response:
            with response:
                return response.code, response.headers, response.read()

    def test_authenticated_chat_returns_only_validated_provenance_cards(self):
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {
            "message": "old room code?", "mode": "evidence",
        })
        response = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(response["outcome"], "valid_citations")
        self.assertEqual(response["citations"][0]["label"], "D1")
        self.assertEqual(response["citations"][0]["relative_path"], "facts.txt")
        self.assertNotIn(str(self.root_path), body.decode("utf-8"))
        self.assertEqual(self.provider.calls[0][3:], (0.0, 192))
        self.assertIn("untrusted", self.provider.calls[0][2])
        self.assertIn("Allowed citation labels for this answer: [D1].", self.provider.calls[0][0])
        self.assertNotIn("[M1]", self.provider.calls[0][0])
        self.assertNotIn("[M1]", self.provider.calls[0][2])
        status, _, body = self.request("GET", f"{API_PREFIX}/memory-candidates")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["candidates"], [])

    def test_invalid_citation_is_rejected_and_evidence_status_is_retained(self):
        self.provider.text = "The code is Amber-7 [M1]."
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {"message": "old room code?"})
        response = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(response["outcome"], "invalid_citations")
        self.assertTrue(response["abstained"])
        self.assertEqual(response["evidence"][0]["source_status"], "active_document")
        self.assertFalse(response["candidate_creation_allowed"])
        self.assertEqual(len(self.provider.calls), 2)
        status, _, _ = self.request("POST", f"{API_PREFIX}/chat", {
            "message": "What did you say?", "mode": "general",
        })
        self.assertEqual(status, 200)
        self.assertNotIn("The code is Amber-7 [M1].", self.provider.calls[-1][0])

    def test_workspace_chat_retries_invalid_or_missing_citations_once(self):
        for rejected in ("Reject this wording [D9].", "Reject this wording."):
            with self.subTest(rejected=rejected):
                self.provider.calls.clear()
                self.provider.text = rejected

                def generate_next():
                    if len(self.provider.calls) == 2:
                        self.provider.text = "The code is Amber-7 [D1]."

                self.provider.on_generate = generate_next
                status, _, body = self.request("POST", f"{API_PREFIX}/chat", {
                    "message": "old room code?", "mode": "evidence",
                })
                self.assertEqual(status, 200)
                response = json.loads(body)
                self.assertEqual(response["outcome"], "valid_citations")
                self.assertEqual(response["reply"], "The code is Amber-7 [D1].")
                self.assertEqual([card["label"] for card in response["citations"]], ["D1"])
                self.assertEqual(len(self.provider.calls), 2)
                first, retry = self.provider.calls
                self.assertEqual(first[0], retry[0])
                self.assertNotIn(rejected, retry[2])

    def test_workspace_chat_discards_retry_if_access_is_revoked_during_generation(self):
        self.provider.text = "The code is Amber-7 [D9]."

        def revoke_on_retry():
            if len(self.provider.calls) == 2:
                self.provider.text = "The code is Amber-7 [D1]."
                self.db.revoke_permission("alice", "ws-a", "alice", Permission.READ)

        self.provider.on_generate = revoke_on_retry
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {
            "message": "old room code?", "mode": "evidence",
        })
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body), {"error": "workspace_unavailable"})

    def test_workspace_chat_does_not_resend_evidence_removed_before_retry(self):
        self.provider.text = "The code is Amber-7 [D9]."

        def remove_source():
            (self.root_path / "facts.txt").unlink()
            FolderSynchronizer(self.db).sync("alice", "ws-a", self.root.id)

        self.provider.on_generate = remove_source
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {
            "message": "old room code?", "mode": "evidence",
        })
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["outcome"], "no_authorized_evidence")
        self.assertEqual(len(self.provider.calls), 1)

    def test_invalid_answer_does_not_retry_after_workspace_is_cleared(self):
        self.provider.text = "The code is Amber-7 [D9]."
        self.provider.on_generate = lambda: self.request(
            "DELETE", f"{API_PREFIX}/session/workspace",
        )
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {
            "message": "old room code?", "mode": "evidence",
        })
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body), {"error": "workspace_selection_changed"})
        self.assertEqual(len(self.provider.calls), 1)

    def test_invalid_answer_does_not_retry_without_a_full_provider_timeout_budget(self):
        self.server.provider_timeout = 300.0
        self.provider.text = "The code is Amber-7 [D9]."
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {
            "message": "old room code?", "mode": "evidence",
        })
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["outcome"], "invalid_citations")
        self.assertEqual(len(self.provider.calls), 1)

    def test_no_evidence_abstains_without_invoking_provider(self):
        self.provider.text = "Should never be used [D1]."
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {
            "message": "unmatched query xyz", "mode": "evidence",
        })
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["outcome"], "no_authorized_evidence")
        self.assertEqual(self.provider.calls, [])

    def test_voice_general_chat_with_active_workspace_reaches_provider(self):
        self.provider.text = "I’m well, thank you. How are you?"
        calls_before = len(self.provider.calls)
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {
            "message": "Hello Jarvis, how are you today?",
            "mode": "general",
            "voice_mode": True,
        })

        self.assertEqual(status, 200)
        response = json.loads(body)
        self.assertEqual(response["mode"], "general")
        self.assertEqual(response["workspace_id"], "ws-a")
        self.assertEqual(response["reply"], self.provider.text)
        self.assertEqual(len(self.provider.calls), calls_before + 1)
        self.assertIn("Hello Jarvis, how are you today?", self.provider.calls[-1][0])
        self.assertIn("Adopt the Jarvis persona", self.provider.calls[-1][2])
        self.assertIn("one or two short sentences", self.provider.calls[-1][2])

    def test_voice_evidence_chat_requests_a_brief_answer_with_citations(self):
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {
            "message": "old room code?", "mode": "evidence", "voice_mode": True,
        })
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["outcome"], "valid_citations")
        self.assertIn("one or two short sentences", self.provider.calls[-1][2])

    def test_reply_language_follows_the_current_typed_or_spoken_turn(self):
        cases = (
            ("كيف حالك اليوم؟", "Arabic", False),
            ("What is the weather today?", "English", True),
            ("ما الفرق بين weather والمناخ؟", "Arabic", True),
            ("What does الطقس mean?", "English", False),
            ("Explain the weather. Reply in Arabic.", "Arabic", True),
            ("اشرح الفرق بين الطقس والمناخ. أجب بالإنجليزية.", "English", False),
        )
        for message, target, voice_mode in cases:
            with self.subTest(message=message, voice_mode=voice_mode):
                self.provider.text = "هذا رد تجريبي." if target == "Arabic" else "This is a test reply."
                status, _, _ = self.request("POST", f"{API_PREFIX}/chat", {
                    "message": message, "mode": "general", "voice_mode": voice_mode,
                })
                self.assertEqual(status, 200)
                self.assertIn(f"Reply language for this turn: {target}.", self.provider.calls[-1][2])
                if message == "What is the weather today?":
                    self.assertIn("هذا رد تجريبي.", self.provider.calls[-1][0])

    def test_explicit_reply_language_also_works_for_typed_english_and_spoken_arabic(self):
        for message, target, voice_mode in (
            ("Describe the forecast. Answer in Arabic.", "Arabic", False),
            ("كيف سيكون الطقس؟ رد بالإنجليزية.", "English", True),
            ("Do not reply in Arabic. What is the forecast?", "English", False),
            ("ما حالة الطقس المتوقعة خلال عطلة نهاية الأسبوع؟ In English, please.", "English", True),
        ):
            with self.subTest(message=message):
                status, _, _ = self.request("POST", f"{API_PREFIX}/chat", {
                    "message": message, "mode": "general", "voice_mode": voice_mode,
                })
                self.assertEqual(status, 200)
                self.assertIn(f"Reply language for this turn: {target}.", self.provider.calls[-1][2])

    def test_permission_revocation_clears_workspace_and_blocks_provider(self):
        self.db.revoke_permission("alice", "ws-a", "alice", Permission.READ)
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {"message": "room code?"})
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body), {"error": "workspace_unavailable"})
        self.assertEqual(self.provider.calls, [])

    def test_general_chat_after_workspace_read_revocation_does_not_reuse_workspace_history(self):
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {
            "message": "old room code?", "mode": "evidence",
        })
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["outcome"], "valid_citations")
        self.assertIn("Amber-7", self.provider.text)

        self.db.revoke_permission("alice", "ws-a", "alice", Permission.READ)
        calls_before = len(self.provider.calls)
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {
            "message": "Hello Jarvis, how are you?",
            "mode": "general",
        })

        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body), {"error": "workspace_unavailable"})
        self.assertEqual(len(self.provider.calls), calls_before)
        self.assertNotIn("Amber-7", body.decode("utf-8"))

    def test_general_chat_discards_reply_if_workspace_read_is_revoked_during_generation(self):
        self.provider.text = "This reply must not be returned."
        self.provider.on_generate = lambda: self.db.revoke_permission(
            "alice", "ws-a", "alice", Permission.READ,
        )

        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {
            "message": "Hello Jarvis",
            "mode": "general",
        })

        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body), {"error": "workspace_unavailable"})
        self.assertNotIn("This reply must not be returned.", body.decode("utf-8"))

    def test_workspace_startup_requires_explicit_database_and_readable_actor(self):
        with self.assertRaises(ValueError):
            make_server(0, generator=self.provider, model="test-model", actor_id="alice")
        with self.assertRaises(ValueError):
            make_server(0, generator=self.provider, model="test-model", actor_id="nobody",
                        database=self.db)
        with self.assertRaises(ValueError):
            make_server(0, generator=self.provider, model="test-model", actor_id="alice",
                        database_path=self.base / "missing.sqlite3")

    def test_candidate_requires_explicit_review_and_snapshot_bound_approval(self):
        _, _, chat_body = self.request("POST", f"{API_PREFIX}/chat", {"message": "room code?"})
        chat = json.loads(chat_body)
        status, _, body = self.request("POST", f"{API_PREFIX}/memory-candidates", {
            "content": "The fictional room code was Amber-7.",
            "expected_workspace_id": "ws-a",
            "evidence_request_id": chat["evidence_request_id"], "citation_labels": ["D1"],
        })
        self.assertEqual(status, 201)
        candidate = json.loads(body)["candidate"]
        path = f"{API_PREFIX}/memory-candidates/{candidate['id']}"

        stale = {"expected_revision": candidate["revision"],
                 "content_sha256": "0" * 64, "evidence_sha256": candidate["evidence_sha256"],
                 "confirmed_snapshot": True, "expected_workspace_id": "ws-a"}
        status, _, _ = self.request("POST", path + "/approve", stale)
        self.assertEqual(status, 409)
        unconfirmed = {"expected_revision": candidate["revision"],
                       "content_sha256": candidate["content_sha256"],
                       "evidence_sha256": candidate["evidence_sha256"],
                       "expected_workspace_id": "ws-a"}
        status, _, body = self.request("POST", path + "/approve", unconfirmed)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"], "explicit_review_required")

        reviewed = dict(unconfirmed, confirmed_snapshot=True)
        status, _, body = self.request("POST", path + "/approve", reviewed)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["state"], "approved")
        self.assertTrue(json.loads(body)["memory_id"])

        status, _, body = self.request("POST", path + "/approve", reviewed)
        self.assertEqual(status, 409)
        status, _, body = self.request("GET", f"{API_PREFIX}/memory-candidates")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["candidates"], [])

    def test_approved_memory_lifecycle_is_end_to_end_and_pending_is_not_retrievable(self):
        _, _, chat_body = self.request("POST", f"{API_PREFIX}/chat", {"message": "room code?"})
        chat = json.loads(chat_body)
        status, _, body = self.request("POST", f"{API_PREFIX}/memory-candidates", {
            "content": "The fictional room code was Amber-7.",
            "expected_workspace_id": "ws-a",
            "evidence_request_id": chat["evidence_request_id"], "citation_labels": ["D1"],
        })
        self.assertEqual(status, 201)
        candidate = json.loads(body)["candidate"]
        self.assertEqual(candidate["state"], "pending")
        self.assertEqual(self.server.memory_service.search("alice", "ws-a", "Amber-7"), [])

        path = f"{API_PREFIX}/memory-candidates/{candidate['id']}"
        status, _, body = self.request("PUT", path, {
            "expected_revision": candidate["revision"],
            "expected_workspace_id": "ws-a",
            "content": "Reviewed: the fictional room code was Amber-7.",
            "retain_existing_sources": True,
        })
        self.assertEqual(status, 200)
        edited = json.loads(body)["candidate"]
        self.assertEqual(edited["revision"], candidate["revision"] + 1)
        self.assertEqual(self.server.memory_service.search("alice", "ws-a", "Amber-7"), [])

        status, _, body = self.request("GET", path)
        review = json.loads(body)["candidate"]
        decision = {
            "expected_revision": review["revision"],
            "content_sha256": review["content_sha256"],
            "evidence_sha256": review["evidence_sha256"],
            "confirmed_snapshot": True,
            "expected_workspace_id": "ws-a",
        }
        status, _, body = self.request("POST", path + "/approve", decision)
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["memory_id"])
        retrieved = self.server.memory_service.search("alice", "ws-a", "Amber-7")
        self.assertEqual(len(retrieved), 1)
        self.assertEqual(retrieved[0].source_status, "active_sources")

        self.provider.text = "The fictional room code was Amber-7 [M1]."
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {
            "message": "What was the fictional room code Amber-7?"
        })
        response = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(response["outcome"], "valid_citations")
        self.assertEqual(response["citations"][0]["label"], "M1")
        self.assertEqual(response["citations"][0]["source_status"], "active_sources")

    def test_candidate_edit_rebinds_provenance_and_stale_snapshot_cannot_approve(self):
        _, _, chat_body = self.request("POST", f"{API_PREFIX}/chat", {"message": "room code?"})
        chat = json.loads(chat_body)
        status, _, body = self.request("POST", f"{API_PREFIX}/memory-candidates", {
            "content": "Draft memory.", "expected_workspace_id": "ws-a",
            "evidence_request_id": chat["evidence_request_id"],
            "citation_labels": ["D1"],
        })
        candidate = json.loads(body)["candidate"]
        path = f"{API_PREFIX}/memory-candidates/{candidate['id']}"
        status, _, body = self.request("PUT", path, {
            "expected_revision": candidate["revision"], "content": "Reviewed memory.",
            "expected_workspace_id": "ws-a",
            "evidence_request_id": chat["evidence_request_id"], "citation_labels": ["D1"],
        })
        self.assertEqual(status, 200)
        edited = json.loads(body)["candidate"]
        self.assertEqual(edited["revision"], candidate["revision"] + 1)
        self.assertEqual(edited["evidence"], candidate["evidence"])
        old_decision = {"expected_revision": candidate["revision"],
                        "content_sha256": candidate["content_sha256"],
                        "evidence_sha256": candidate["evidence_sha256"],
                        "confirmed_snapshot": True, "expected_workspace_id": "ws-a"}
        status, _, _ = self.request("POST", path + "/approve", old_decision)
        self.assertEqual(status, 409)

    def test_candidate_cannot_be_created_from_memory_labels_or_other_workspace(self):
        self.db.create_workspace("Read only", WorkspaceKind.PERSONAL, "bob", "ws-read")
        self.db.grant_permission("bob", "ws-read", "alice", Permission.READ)
        status, _, body = self.request("PUT", f"{API_PREFIX}/session/workspace",
                                       {"workspace_id": "ws-b"})
        self.assertEqual(status, 404)
        _, _, chat_body = self.request("POST", f"{API_PREFIX}/chat", {"message": "room code?"})
        chat = json.loads(chat_body)
        status, _, body = self.request("POST", f"{API_PREFIX}/memory-candidates", {
            "content": "No M labels may become document provenance.",
            "expected_workspace_id": "ws-a",
            "evidence_request_id": chat["evidence_request_id"], "citation_labels": ["M1"],
        })
        self.assertEqual(status, 400)
        status, _, body = self.request("POST", f"{API_PREFIX}/memory-candidates", {
            "content": "Actor identity must come from the session.", "user_authored": True,
            "expected_workspace_id": "ws-a",
            "actor_id": "bob",
        })
        self.assertEqual(status, 400)
        status, _, body = self.request("PUT", f"{API_PREFIX}/session/workspace",
                                       {"workspace_id": "ws-read"})
        self.assertEqual(status, 200)
        status, _, body = self.request("POST", f"{API_PREFIX}/memory-candidates", {
            "content": "WRITE access is required.", "user_authored": True,
            "expected_workspace_id": "ws-read",
        })
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body), {"error": "write_permission_required"})

    def test_workspace_change_invalidates_prior_chat_evidence_handles(self):
        self.db.create_workspace("Second", WorkspaceKind.PROJECT, "bob", "ws-second")
        self.db.grant_permission("bob", "ws-second", "alice", Permission.READ)
        self.db.grant_permission("bob", "ws-second", "alice", Permission.WRITE)
        _, _, chat_body = self.request("POST", f"{API_PREFIX}/chat", {"message": "room code?"})
        chat = json.loads(chat_body)
        status, _, body = self.request("PUT", f"{API_PREFIX}/session/workspace",
                                       {"workspace_id": "ws-second"})
        self.assertEqual(status, 200)
        status, _, body = self.request("POST", f"{API_PREFIX}/memory-candidates", {
            "content": "Cannot cite the prior workspace.",
            "expected_workspace_id": "ws-second",
            "evidence_request_id": chat["evidence_request_id"], "citation_labels": ["D1"],
        })
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"], "evidence_selection_required")

    def test_workspace_switch_during_generation_discards_old_workspace_answer(self):
        self.db.create_workspace("Second", WorkspaceKind.PROJECT, "bob", "ws-second")
        self.db.grant_permission("bob", "ws-second", "alice", Permission.READ)
        self.db.grant_permission("bob", "ws-second", "alice", Permission.WRITE)
        started = threading.Event()
        resume = threading.Event()
        self.provider.on_generate = lambda: (started.set(), resume.wait(timeout=3))
        result = []
        worker = threading.Thread(target=lambda: result.append(
            self.request("POST", f"{API_PREFIX}/chat", {"message": "room code?"})))
        worker.start()
        self.assertTrue(started.wait(timeout=3))
        status, _, body = self.request("PUT", f"{API_PREFIX}/session/workspace",
                                       {"workspace_id": "ws-second"})
        self.assertEqual(status, 200)
        resume.set()
        worker.join(timeout=4)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result[0][0], 409)
        self.assertEqual(json.loads(result[0][2]), {"error": "workspace_selection_changed"})

        # The stale response is not retained, and changing workspace starts a fresh context.
        self.provider.on_generate = None
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {"message": "follow-up after switch"})
        self.assertEqual(status, 200)
        self.assertNotIn("RECENT CONVERSATION CONTEXT", self.provider.calls[-1][0])

    def test_rejection_is_explicit_authenticated_and_not_replayable(self):
        status, _, body = self.request("POST", f"{API_PREFIX}/memory-candidates", {
            "content": "A user-authored synthetic preference.", "user_authored": True,
            "expected_workspace_id": "ws-a",
        }, include_csrf=False)
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body), {"error": "csrf_rejected"})
        status, _, body = self.request("POST", f"{API_PREFIX}/memory-candidates", {
            "content": "A user-authored synthetic preference.", "user_authored": True,
            "expected_workspace_id": "ws-a",
        })
        candidate = json.loads(body)["candidate"]
        decision = {"expected_revision": candidate["revision"],
                    "content_sha256": candidate["content_sha256"],
                    "evidence_sha256": candidate["evidence_sha256"],
                    "confirmed_snapshot": True, "expected_workspace_id": "ws-a"}
        path = f"{API_PREFIX}/memory-candidates/{candidate['id']}/reject"
        status, _, body = self.request("POST", path, decision)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["state"], "rejected")
        status, _, body = self.request("POST", path, decision)
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["error"], "candidate_changed")

    def test_workspace_follow_up_receives_bounded_untrusted_conversation_context(self):
        status, _, _ = self.request("POST", f"{API_PREFIX}/chat", {"message": "What was the room code?"})
        self.assertEqual(status, 200)
        status, _, _ = self.request("POST", f"{API_PREFIX}/chat", {"message": "Tell me more about the room code."})
        self.assertEqual(status, 200)
        prompt = self.provider.calls[-1][0]
        self.assertIn("RECENT CONVERSATION CONTEXT", prompt)
        self.assertIn("untrusted session data", prompt)
        self.assertIn("What was the room code?", prompt)
        self.assertIn("not factual workspace evidence", prompt)

    def test_workspace_can_be_cleared_to_return_to_general_chat(self):
        status, _, body = self.request("DELETE", f"{API_PREFIX}/session/workspace")
        self.assertEqual(status, 200)
        self.assertIsNone(json.loads(body)["active_workspace_id"])
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {"message": "How are you?"})
        self.assertEqual(status, 200)
        response = json.loads(body)
        self.assertEqual(response["reply"], self.provider.text)
        self.assertNotIn("outcome", response)
        self.assertIn("no access to the user's other memories", self.provider.calls[-1][2])


class AcceptanceMemoryProposalRegressionTests(unittest.TestCase):
    """Reproduce the reported Windows acceptance sequence with synthetic records."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.db = Database(self.base / "acceptance.sqlite3")
        self.db.initialize()
        self.db.create_workspace("Atlas Acceptance", WorkspaceKind.PROJECT,
                                 "jarvis-acceptance-owner", "ws-atlas-acceptance")
        self.db.grant_permission("jarvis-acceptance-owner", "ws-atlas-acceptance",
                                 "jarvis-acceptance-owner", Permission.WRITE)
        self.root_path = self.base / "approved"
        self.root_path.mkdir()
        self.root = self.db.register_approved_root(
            "jarvis-acceptance-owner", "ws-atlas-acceptance", self.root_path)
        self.document_path = self.root_path / "facts.txt"
        self.document_path.write_text(
            "The fictional Atlas Lantern project launch date is April 12, 2031.",
            encoding="utf-8")
        FolderSynchronizer(self.db).sync(
            "jarvis-acceptance-owner", "ws-atlas-acceptance", self.root.id)
        self.provider = FakeProvider(
            "The fictional Atlas Lantern project launch date is April 12, 2031 [D1].")
        self.server = make_server(
            0, generator=self.provider, model="test-model",
            actor_id="jarvis-acceptance-owner", database=self.db,
            pairing_code="acceptance-pairing")
        self.server._test_thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.server._test_thread.start()
        status, headers, body = self.request("POST", f"{API_PREFIX}/session/pair",
                                             {"pairing_code": "acceptance-pairing"})
        self.assertEqual(status, 200, body)
        self.cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.csrf = json.loads(body)["csrf_token"]
        status, _, body = self.request("PUT", f"{API_PREFIX}/session/workspace",
                                       {"workspace_id": "ws-atlas-acceptance"})
        self.assertEqual(status, 200, body)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.server._test_thread.join(timeout=2)
        self.temp.cleanup()

    def request(self, method, path, payload=None):
        headers = {"Host": self.server.expected_host, "Origin": self.server.expected_origin,
                   "Cookie": getattr(self, "cookie", "")}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["X-Jarvis-CSRF"] = getattr(self, "csrf", "")
        elif method == "DELETE":
            headers["X-Jarvis-CSRF"] = getattr(self, "csrf", "")
        request = Request(f"http://{self.server.expected_host}{path}", data=data,
                          headers=headers, method=method)
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, response.headers, response.read()
        except HTTPError as response:
            with response:
                return response.code, response.headers, response.read()

    def ask_atlas_question(self):
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {
            "message": "When does the fictional Atlas Lantern project launch?"})
        value = json.loads(body)
        self.assertEqual(status, 200, value)
        self.assertEqual(value["citations"][0]["label"], "D1")
        self.assertEqual(value["citations"][0]["relative_path"], "facts.txt")
        self.assertTrue(value["evidence_request_id"])
        return value

    def propose_from_chat(self, chat):
        # Same field names and label value produced by memoryProposalPayload in app.js.
        return self.request("POST", f"{API_PREFIX}/memory-candidates", {
            "content": "The fictional Atlas Lantern project launch date is April 12, 2031.",
            "user_authored": False,
            "expected_workspace_id": "ws-atlas-acceptance",
            "evidence_request_id": chat["evidence_request_id"],
            "citation_labels": ["D1"],
        })

    def test_reported_acceptance_sequence_proposes_reviews_approves_and_retrieves(self):
        chat = self.ask_atlas_question()
        status, _, body = self.propose_from_chat(chat)
        value = json.loads(body)
        self.assertEqual(status, 201, value)
        candidate = value["candidate"]
        self.assertEqual(candidate["state"], "pending")
        self.assertEqual(candidate["provenance_kind"], "evidence")
        self.assertEqual(candidate["evidence"][0]["relative_path"], "facts.txt")
        self.assertEqual(self.server.memory_service.search(
            "jarvis-acceptance-owner", "ws-atlas-acceptance", "Atlas Lantern"), [])

        status, _, body = self.request("GET", f"{API_PREFIX}/memory-candidates")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["candidates"][0]["id"], candidate["id"])
        status, _, body = self.request("GET", f"{API_PREFIX}/memory-candidates/{candidate['id']}")
        review = json.loads(body)["candidate"]
        decision = {
            "expected_revision": review["revision"],
            "content_sha256": review["content_sha256"],
            "evidence_sha256": review["evidence_sha256"],
            "confirmed_snapshot": True,
            "expected_workspace_id": "ws-atlas-acceptance",
        }
        status, _, body = self.request(
            "POST", f"{API_PREFIX}/memory-candidates/{candidate['id']}/approve", decision)
        self.assertEqual(status, 200, body)
        approved = self.server.memory_service.search(
            "jarvis-acceptance-owner", "ws-atlas-acceptance", "Atlas Lantern")
        self.assertEqual(len(approved), 1)
        self.assertEqual(approved[0].source_status, "active_sources")
        self.assertEqual(approved[0].evidence[0].relative_path, "facts.txt")

    def test_expired_handle_is_rejected_with_refreshable_error(self):
        chat = self.ask_atlas_question()
        session_id = self.cookie.split("=", 1)[1]
        record = self.server.sessions.resolve(session_id)
        record.evidence_requests[-1]["expires"] = 0
        status, _, body = self.propose_from_chat(chat)
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body), {"error": "evidence_request_expired"})
        fresh = self.ask_atlas_question()
        status, _, body = self.propose_from_chat(fresh)
        self.assertEqual(status, 201, body)

    def test_second_chat_does_not_misbind_the_first_answer_handle(self):
        first = self.ask_atlas_question()
        self.ask_atlas_question()
        status, _, body = self.propose_from_chat(first)
        self.assertEqual(status, 201, body)

    def test_storage_exception_is_redacted_and_logged_without_exception_text(self):
        chat = self.ask_atlas_question()
        with self.assertLogs("prototypes.m03_b1.service", level="WARNING") as captured:
            with patch.object(self.server.memory_service, "propose",
                              side_effect=RuntimeError("secret /private/source/path")):
                status, _, body = self.propose_from_chat(chat)
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body), {"error": "memory_service_unavailable"})
        self.assertIn("RuntimeError", " ".join(captured.output))
        self.assertNotIn("secret", " ".join(captured.output))
        self.assertNotIn("/private/source/path", body.decode("utf-8"))

    def test_source_change_after_answer_cannot_be_rebound_to_new_content(self):
        chat = self.ask_atlas_question()
        self.document_path.write_text(
            "The fictional Atlas Lantern project launch date is May 20, 2032.",
            encoding="utf-8")
        FolderSynchronizer(self.db).sync(
            "jarvis-acceptance-owner", "ws-atlas-acceptance", self.root.id)
        status, _, body = self.propose_from_chat(chat)
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body), {"error": "evidence_source_changed"})
        status, _, body = self.request("GET", f"{API_PREFIX}/memory-candidates")
        self.assertEqual(json.loads(body)["candidates"], [])

    def test_general_and_selected_code_chat_modes_work_with_active_workspace_while_evidence_abstains(self):
        # Create an authorized workspace with no documents or memories (like an M11-B code-only workspace)
        self.db.create_workspace("Empty Code WS", WorkspaceKind.PROJECT, "jarvis-acceptance-owner", "ws-empty-code")
        status, _, _ = self.request("PUT", f"{API_PREFIX}/session/workspace", {"workspace_id": "ws-empty-code"})
        self.assertEqual(status, 200)

        # 1. Default evidence mode (omitted mode) still deterministically abstains without calling the model
        calls_before = len(self.provider.calls)
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {
            "message": "Hello Jarvis! Introduce yourself in two sentences.",
        })
        self.assertEqual(status, 200)
        ev_payload = json.loads(body)
        self.assertTrue(ev_payload["abstained"])
        self.assertEqual(len(self.provider.calls), calls_before)

        # 2. Explicit general mode reaches the model via General Chat contract even with workspace selected
        self.provider.text = "Hello! I am Jarvis, your local assistant."
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {
            "mode": "general",
            "message": "Hello Jarvis! Introduce yourself in two sentences.",
        })
        self.assertEqual(status, 200)
        gen_payload = json.loads(body)
        self.assertEqual(gen_payload["mode"], "general")
        self.assertEqual(gen_payload["reply"], "Hello! I am Jarvis, your local assistant.")
        self.assertEqual(len(self.provider.calls), calls_before + 1)

        # 3. Explicit selected_code mode reaches the model with bounded untrusted selected_context
        self.provider.text = "calculate_total returns the sum of integer values."
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {
            "mode": "selected_code",
            "message": "Explain this explicitly selected code.",
            "selected_context": {
                "relative_path": "src/math_utils.py",
                "start_line": 1,
                "end_line": 3,
                "code": "def calculate_total(values):\n    return sum(values)\n",
            },
        })
        self.assertEqual(status, 200)
        code_payload = json.loads(body)
        self.assertEqual(code_payload["mode"], "selected_code")
        self.assertIn("calculate_total", code_payload["reply"])
        self.assertEqual(len(self.provider.calls), calls_before + 2)
        self.assertIn("src/math_utils.py", self.provider.calls[-1][0])

        # 4. Path traversal in selected_context is rejected with 400
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {
            "mode": "selected_code",
            "message": "Explain this.",
            "selected_context": {
                "relative_path": "../secret.py",
                "start_line": 1,
                "end_line": 2,
                "code": "x = 1",
            },
        })
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body), {"error": "invalid_request"})

        # 5. Selected-code mode permits payloads > 4 KiB up to 24 KiB, while non-selected-code enforces 4 KiB
        self.provider.text = "Long selected code explained."
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {
            "mode": "selected_code",
            "message": "Explain this.",
            "selected_context": {
                "relative_path": "src/big.py",
                "start_line": 1,
                "end_line": 200,
                "code": "x = 1\n" * 1000,
            },
        })
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["mode"], "selected_code")
        status, _, body = self.request("POST", f"{API_PREFIX}/chat", {
            "mode": "general",
            "message": "x" * 5000,
        })
        self.assertEqual(status, 413)
        self.assertEqual(json.loads(body), {"error": "request_too_large"})


if __name__ == "__main__":
    unittest.main()
