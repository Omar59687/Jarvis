from __future__ import annotations

import http.client
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest

from jarvis_core import Database, GenerationResult, Permission, WorkspaceKind
from prototypes.m03_b1.service import LocalChatServer


class SequenceProvider:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []
        self.on_generate = None

    def generate(self, prompt, model, *, system_prompt=None, temperature=0.3,
                 max_output_tokens=192):
        self.calls.append((prompt, model, system_prompt, temperature, max_output_tokens))
        if self.on_generate is not None:
            self.on_generate()
        if not self.responses:
            raise AssertionError("unexpected provider call")
        return GenerationResult(model, self.responses.pop(0), True)


def route(intent, tool, arguments, clarification=None):
    return json.dumps({
        "schema_version": 1,
        "intent": intent,
        "tool": tool,
        "arguments": arguments,
        "clarification": clarification,
    })


class M13AIntentChatTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = Database(self.root / "state.sqlite")
        self.db.initialize()
        self.workspace = self.db.create_workspace(
            "M13-A synthetic", WorkspaceKind.PROJECT, "alice",
        )
        approved = self.root / "approved"
        approved.mkdir()
        self.approved_root = self.db.register_approved_root(
            "alice", self.workspace.id, approved,
        )
        self.provider = SequenceProvider()
        self.server = LocalChatServer(
            0, generator=self.provider, model="synthetic-local",
            provider_name="test", pairing_code="pair-code",
            database=self.db, actor_id="alice",
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)
        self.port = self.server.server_address[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        status, paired, headers = self.request(
            "POST", "/api/v1/session/pair", {"pairing_code": "pair-code"},
        )
        self.assertEqual(status, 200, paired)
        self.cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.csrf = paired["csrf_token"]
        status, _, _ = self.request(
            "PUT", "/api/v1/session/workspace",
            {"workspace_id": self.workspace.id},
        )
        self.assertEqual(status, 200)

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def request(self, method, path, payload=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        headers = {"Host": f"127.0.0.1:{self.server.server_address[1]}",
                   "Origin": self.origin}
        if hasattr(self, "cookie"):
            headers["Cookie"] = self.cookie
            headers["X-Jarvis-CSRF"] = self.csrf
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        if body is not None:
            headers["Content-Type"] = "application/json"
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        raw = response.read().decode("utf-8")
        headers_out = dict(response.getheaders())
        result = (response.status, json.loads(raw) if raw else {}, headers_out)
        connection.close()
        return result

    def _make_repository(self):
        repository_path = Path(self.approved_root.canonical_path) / "fixture"
        repository_path.mkdir()
        for args in (
            ("init", "-q"),
            ("config", "user.email", "m13a@example.invalid"),
            ("config", "user.name", "M13-A"),
        ):
            subprocess.run(
                ["git", "-C", str(repository_path), *args],
                check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
        (repository_path / "app.py").write_text(
            '@app.get("/status")\ndef status():\n    return "ready"\n',
            encoding="utf-8",
        )
        subprocess.run(
            ["git", "-C", str(repository_path), "add", "."],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        subprocess.run(
            ["git", "-C", str(repository_path), "commit", "-qm", "synthetic fixture"],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        registered = self.server.developer.register(
            "alice", self.workspace.id, self.approved_root.id,
            repository_path, confirmed=True,
        )
        return self.server.developer.index(
            "alice", self.workspace.id, registered.id,
        )

    def _chat(self, message, *, voice_mode=False):
        return self.request("POST", "/api/v1/chat", {
            "message": message,
            "mode": "general",
            "voice_mode": voice_mode,
        })

    def test_normal_conversation_stays_conversational_without_tool_dispatch(self):
        self.provider.responses.extend((
            route("conversation", None, {}),
            "Hello. I can help with that.",
        ))
        status, result, _ = self._chat("Hello Jarvis, how are you?")
        self.assertEqual(status, 200)
        self.assertEqual(result["reply"], "Hello. I can help with that.")
        self.assertNotIn("action_preview", result)
        self.assertEqual(len(self.provider.calls), 2)
        self.assertIn("conversation", self.provider.calls[0][2])
        self.assertIn("Hello Jarvis, how are you?", self.provider.calls[-1][0])

    def test_project_request_reads_authorized_project_service(self):
        project = self.server.projects.create_project(
            "alice", self.workspace.id, "Atlas", description="Synthetic project",
        )
        self.provider.responses.append(route(
            "information_retrieval", "project.get", {"project_id": project.id},
        ))
        status, result, _ = self._chat("Show me the Atlas project status")
        self.assertEqual(status, 200)
        self.assertEqual(result["tool_result"]["project"]["id"], project.id)
        self.assertEqual(result["tool_result"]["project"]["name"], "Atlas")
        self.assertEqual(result["tool_result"]["provenance"]["workspace_id"], self.workspace.id)
        self.assertEqual(len(self.provider.calls), 1)

    def test_explicit_reply_language_is_preserved_for_routed_results(self):
        project = self.server.projects.create_project(
            "alice", self.workspace.id, "Atlas",
        )
        self.provider.responses.append(route(
            "information_retrieval", "project.get", {"project_id": project.id},
        ))
        status, result, _ = self._chat("In English, show me the Atlas project status.")
        self.assertEqual(status, 200)
        self.assertIn("tasks", result["reply"])
        self.assertNotIn("عدد المهام", result["reply"])

    def test_project_list_uses_bounded_authorized_project_service(self):
        project = self.server.projects.create_project(
            "alice", self.workspace.id, "Atlas",
        )
        self.provider.responses.append(route(
            "information_retrieval", "project.list", {},
        ))
        status, result, _ = self._chat("List my projects")
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["id"] for item in result["tool_result"]["projects"]],
            [project.id],
        )

    def test_project_identifier_from_another_workspace_is_not_dispatched(self):
        other = self.db.create_workspace(
            "Other", WorkspaceKind.PROJECT, "alice",
        )
        private_project = self.server.projects.create_project(
            "alice", other.id, "Other Atlas",
        )
        self.provider.responses.append(route(
            "information_retrieval", "project.get",
            {"project_id": private_project.id},
        ))
        status, result, _ = self._chat("Show me Other Atlas")
        self.assertEqual(status, 403)
        self.assertEqual(result["error"], "intent_resource_unavailable")
        self.assertNotIn("tool_result", result)

    def test_duplicate_authorized_project_names_are_not_guessed(self):
        first = self.server.projects.create_project(
            "alice", self.workspace.id, "Duplicate", slug="duplicate-one",
        )
        self.server.projects.create_project(
            "alice", self.workspace.id, "duplicate", slug="duplicate-two",
        )
        self.provider.responses.append(route(
            "information_retrieval", "project.get",
            {"project_id": first.id},
        ))
        status, result, _ = self._chat("Show me the Duplicate project")
        self.assertEqual(status, 409)
        self.assertEqual(result["error"], "intent_resource_ambiguous")
        self.assertNotIn("tool_result", result)

    def test_workspace_request_uses_current_selected_workspace_only(self):
        self.provider.responses.append(route(
            "information_retrieval", "workspace.current", {},
        ))
        status, result, _ = self._chat("Which workspace is selected?")
        self.assertEqual(status, 200)
        self.assertEqual(result["tool_result"]["workspace"]["id"], self.workspace.id)
        self.assertEqual(result["tool_result"]["workspace"]["name"], "M13-A synthetic")

    def test_read_revocation_during_routing_prevents_tool_dispatch(self):
        project = self.server.projects.create_project(
            "alice", self.workspace.id, "Private Atlas",
        )
        self.provider.responses.append(route(
            "information_retrieval", "project.get", {"project_id": project.id},
        ))
        self.provider.on_generate = lambda: self.db.revoke_permission(
            "alice", self.workspace.id, "alice", Permission.READ,
        )
        status, result, _ = self._chat("Show me Private Atlas")
        self.assertEqual(status, 404)
        self.assertEqual(result["error"], "workspace_unavailable")
        self.assertNotIn("tool_result", result)

    def test_ambiguous_request_asks_for_clarification_without_dispatch(self):
        self.provider.responses.append(route(
            "information_retrieval", None, {},
            clarification="Which authorized project do you mean?",
        ))
        status, result, _ = self._chat("Show me the project status")
        self.assertEqual(status, 200)
        self.assertEqual(result["reply"], "Which authorized project do you mean?")
        self.assertEqual(result["tool_proposal"]["status"], "clarification_required")
        self.assertNotIn("tool_result", result)
        self.assertEqual(len(self.provider.calls), 1)

    def test_planning_request_returns_reviewable_plan_without_creating_or_running_mission(self):
        self.provider.responses.append(route(
            "planning", "mission.plan",
            {"goal": "Inspect the repository; summarize its architecture"},
        ))
        status, result, _ = self._chat("Plan an architecture review")
        self.assertEqual(status, 200)
        self.assertEqual(result["tool_proposal"]["status"], "proposal_only")
        self.assertGreaterEqual(len(result["tool_result"]["steps"]), 2)
        self.assertFalse(result["tool_result"]["approved"])
        self.assertFalse(result["tool_result"]["executed"])
        with self.db._connection() as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM missions").fetchone()[0], 0)

    def test_repository_analysis_returns_read_only_commit_pinned_evidence(self):
        repository = self._make_repository()
        self.provider.responses.append(route(
            "information_retrieval", "repository.analyze",
            {"repository_id": repository.id},
        ))
        status, result, _ = self._chat("Analyze the Jarvis repository")
        self.assertEqual(status, 200)
        report = result["tool_result"]
        self.assertEqual(report["repository_id"], repository.id)
        self.assertEqual(report["commit_sha"], repository.head_commit)
        self.assertTrue(report["snapshot_sha256"])
        self.assertIn("app.py", json.dumps(report["evidence"]))
        self.assertNotIn("report_id", report)
        self.assertEqual(len(self.server.m12d.list_reports("alice", self.workspace.id)), 0)

    def test_folder_request_creates_preview_only_until_authenticated_click(self):
        target = Path(self.approved_root.canonical_path) / "from-chat"
        self.provider.responses.append(route(
            "action", "personal.folder.create_preview",
            {"root_id": self.approved_root.id, "relative_path": "from-chat"},
        ))
        status, result, _ = self._chat("Create a folder named from-chat")
        self.assertEqual(status, 200)
        self.assertFalse(target.exists())
        action_preview = result["action_preview"]
        self.assertEqual(action_preview["file_preview"]["operation"], "mkdir")
        self.assertEqual(action_preview["preview"]["state"], "pending")
        self.assertEqual(result["tool_proposal"]["status"], "approval_required")

        preview = action_preview["preview"]
        status, applied, _ = self.request(
            "POST", f"/api/v1/personal/actions/{preview['id']}/confirm",
            {"sha256": preview["sha256"], "confirmed": True},
        )
        self.assertEqual(status, 200, applied)
        self.assertTrue(target.is_dir())

    def test_voice_transcript_uses_identical_action_routing_contract(self):
        response = route(
            "action", "personal.folder.create_preview",
            {"root_id": self.approved_root.id, "relative_path": "spoken"},
        )
        self.provider.responses.extend((response, response))
        status_typed, typed, _ = self._chat("Create a folder named spoken")
        status_spoken, spoken, _ = self._chat(
            "Create a folder named spoken", voice_mode=True,
        )
        self.assertEqual((status_typed, status_spoken), (200, 200))
        self.assertEqual(typed["tool_proposal"], spoken["tool_proposal"])
        self.assertNotEqual(
            typed["action_preview"]["preview"]["id"],
            spoken["action_preview"]["preview"]["id"],
        )
        self.assertFalse((Path(self.approved_root.canonical_path) / "spoken").exists())

    def test_missing_write_permission_and_malformed_output_fail_closed(self):
        self.db.revoke_permission(
            "alice", self.workspace.id, "alice", Permission.WRITE,
        )
        self.provider.responses.append(route(
            "action", "personal.folder.create_preview",
            {"root_id": self.approved_root.id, "relative_path": "denied"},
        ))
        status, result, _ = self._chat("Create folder denied")
        self.assertEqual(status, 403)
        self.assertEqual(result["error"], "intent_resource_unavailable")
        self.assertFalse((Path(self.approved_root.canonical_path) / "denied").exists())

        self.provider.responses.append(
            '{"schema_version":1,"intent":"action","tool":"os.exec",'
            '"arguments":{"command":"whoami"},"clarification":null}'
        )
        status, result, _ = self._chat("Run a command")
        self.assertEqual(status, 422)
        self.assertEqual(result["error"], "intent_capability_unavailable")
        self.assertFalse((Path(self.approved_root.canonical_path) / "denied").exists())

    def test_dispatched_tool_responses_include_configured_model_and_provider_for_dashboard(self):
        project = self.server.projects.create_project(
            "alice", self.workspace.id, "Atlas Platform",
        )
        self.provider.responses.append(route(
            "information_retrieval", "project.get", {"project_id": project.id},
        ))
        status, result, _ = self._chat("Show me the status of the Atlas Platform project.")
        self.assertEqual(status, 200)
        self.assertEqual(result.get("model"), "synthetic-local")
        self.assertEqual(result.get("provider"), "test")
        self.assertEqual(result.get("workspace_id"), self.workspace.id)

    def test_clarification_followup_receives_recent_turn_context_and_creates_preview_only(self):
        target = Path(self.approved_root.canonical_path) / "owner-check"
        self.provider.responses.extend((
            route(
                "action", None, {},
                clarification="Did you mean to create owner-check inside approved-root?",
            ),
            route(
                "action", "personal.folder.create_preview",
                {"root_id": self.approved_root.id, "relative_path": "owner-check"},
            ),
        ))
        st1, res1, _ = self._chat("Create a folder named owner check inside approved route.", voice_mode=True)
        self.assertEqual(st1, 200)
        self.assertEqual(res1["tool_proposal"]["status"], "clarification_required")
        self.assertFalse(target.exists())

        st2, res2, _ = self._chat("Yes, I approve it", voice_mode=True)
        self.assertEqual(st2, 200)
        self.assertEqual(res2["tool_proposal"]["status"], "approval_required")
        self.assertEqual(res2["action_preview"]["file_preview"]["relative_path"], "owner-check")
        # Conversational confirmation must NEVER mutate disk before click approval.
        self.assertFalse(target.exists())
        second_prompt = json.loads(self.provider.calls[1][0])
        self.assertEqual(second_prompt["user_request_untrusted"], "Yes, I approve it")
        self.assertTrue(
            any("owner check" in turn["text"] for turn in second_prompt.get("recent_conversation_untrusted", [])),
        )

    def test_clarification_followup_fails_closed_if_write_revoked_before_confirmation(self):
        target = Path(self.approved_root.canonical_path) / "owner-check"
        self.provider.responses.extend((
            route(
                "action", None, {},
                clarification="Did you mean to create owner-check inside approved-root?",
            ),
            route(
                "action", "personal.folder.create_preview",
                {"root_id": self.approved_root.id, "relative_path": "owner-check"},
            ),
        ))
        st1, _, _ = self._chat("Create a folder named owner check inside approved route.")
        self.assertEqual(st1, 200)
        self.db.revoke_permission("alice", self.workspace.id, "alice", Permission.WRITE)

        st2, res2, _ = self._chat("Yes, do it")
        self.assertEqual(st2, 403)
        self.assertEqual(res2["error"], "intent_resource_unavailable")
        self.assertFalse(target.exists())

    def test_pending_intent_affirmative_resolves_to_preview_without_model_reclassification(self):
        target = Path(self.approved_root.canonical_path) / "voice-test"
        self.provider.responses.append(route(
            "action", None, {},
            clarification="Please confirm if you intend to create a new folder at 'approved/voice-test'.",
        ))
        st1, res1, _ = self._chat(
            "We end a folder named voice test inside approved route.", voice_mode=True,
        )
        self.assertEqual(st1, 200)
        self.assertEqual(res1["tool_proposal"]["status"], "clarification_required")
        self.assertFalse(target.exists())

        # Provider has NO more responses queued; explicit pending intent resolves directly to preview.
        st2, res2, _ = self._chat("Yes, that's correct.", voice_mode=True)
        self.assertEqual(st2, 200, res2)
        self.assertEqual(res2["tool_proposal"]["status"], "approval_required")
        self.assertEqual(res2["action_preview"]["file_preview"]["relative_path"], "voice-test")
        self.assertEqual(len(self.provider.calls), 1)
        # Conversational confirmation must NEVER mutate disk.
        self.assertFalse(target.exists())

        # Authenticated click confirmation still executes the approved preview.
        preview = res2["action_preview"]["preview"]
        st3, res3, _ = self.request(
            "POST",
            f"/api/v1/personal/actions/{preview['id']}/confirm",
            {"sha256": preview["sha256"], "confirmed": True},
        )
        self.assertEqual(st3, 200, res3)
        self.assertTrue(target.is_dir())

    def test_pending_intent_negative_cancels_and_clears_state(self):
        target = Path(self.approved_root.canonical_path) / "voice-test"
        self.provider.responses.extend((
            route(
                "action", None, {},
                clarification="Please confirm if you intend to create a new folder at 'approved/voice-test'.",
            ),
            route("conversation", None, {}),
            "Nothing pending.",
        ))
        st1, _, _ = self._chat("We end a folder named voice test inside approved route.", voice_mode=True)
        self.assertEqual(st1, 200)

        st2, res2, _ = self._chat("No, cancel", voice_mode=True)
        self.assertEqual(st2, 200, res2)
        self.assertEqual(res2["tool_proposal"]["status"], "cancelled")
        self.assertFalse(target.exists())

        # Subsequent affirmative must NOT resurrect cancelled pending intent.
        st3, res3, _ = self._chat("Yes, that's correct.", voice_mode=True)
        self.assertEqual(st3, 200, res3)
        self.assertNotIn("action_preview", res3)
        self.assertEqual(res3["reply"], "Nothing pending.")
        self.assertFalse(target.exists())

    def test_pending_intent_corrective_response_updates_parameters_and_creates_preview_only(self):
        target = Path(self.approved_root.canonical_path) / "voice-check"
        self.provider.responses.extend((
            route(
                "action", None, {},
                clarification="Please confirm if you intend to create a new folder at 'approved/voice-test'.",
            ),
            route(
                "action", "personal.folder.create_preview",
                {"root_id": self.approved_root.id, "relative_path": "voice-check"},
            ),
        ))
        st1, _, _ = self._chat("We end a folder named voice test inside approved route.", voice_mode=True)
        self.assertEqual(st1, 200)

        st2, res2, _ = self._chat("No, name it voice-check instead", voice_mode=True)
        self.assertEqual(st2, 200, res2)
        self.assertEqual(res2["tool_proposal"]["status"], "approval_required")
        self.assertEqual(res2["action_preview"]["file_preview"]["relative_path"], "voice-check")
        self.assertFalse(target.exists())
        second_prompt = json.loads(self.provider.calls[1][0])
        self.assertIn("pending_intent_untrusted", second_prompt)
        self.assertEqual(
            second_prompt["pending_intent_untrusted"]["candidate_arguments"]["relative_path"],
            "voice-test",
        )

    def test_pending_intent_expires_after_ttl(self):
        import time
        base = time.monotonic()
        offset = [0.0]
        self.server.sessions._clock = lambda: base + offset[0]

        self.provider.responses.extend((
            route(
                "action", None, {},
                clarification="Please confirm if you intend to create a new folder at 'approved/voice-test'.",
            ),
            route("conversation", None, {}),
            "Expired reply.",
        ))
        st1, _, _ = self._chat("We end a folder named voice test inside approved route.", voice_mode=True)
        self.assertEqual(st1, 200)

        offset[0] += 181.0
        st2, res2, _ = self._chat("Yes, that's correct.", voice_mode=True)
        self.assertEqual(st2, 200, res2)
        self.assertNotIn("action_preview", res2)
        self.assertEqual(res2["reply"], "Expired reply.")

    def test_pending_intent_cleared_on_workspace_change(self):
        other = self.db.create_workspace("Other Workspace", WorkspaceKind.PROJECT, "alice")
        self.provider.responses.extend((
            route(
                "action", None, {},
                clarification="Please confirm if you intend to create a new folder at 'approved/voice-test'.",
            ),
            route("conversation", None, {}),
            "Fresh workspace reply.",
        ))
        st1, _, _ = self._chat("We end a folder named voice test inside approved route.", voice_mode=True)
        self.assertEqual(st1, 200)

        st_sw, _, _ = self.request("PUT", "/api/v1/session/workspace", {"workspace_id": other.id})
        self.assertEqual(st_sw, 200)
        st_back, _, _ = self.request("PUT", "/api/v1/session/workspace", {"workspace_id": self.workspace.id})
        self.assertEqual(st_back, 200)

        st2, res2, _ = self._chat("Yes, that's correct.", voice_mode=True)
        self.assertEqual(st2, 200, res2)
        self.assertNotIn("action_preview", res2)
        self.assertEqual(res2["reply"], "Fresh workspace reply.")

    def test_pending_intent_cleared_on_permission_revocation_and_never_resurrected(self):
        target = Path(self.approved_root.canonical_path) / "voice-test"
        self.provider.responses.extend((
            route(
                "action", None, {},
                clarification="Please confirm if you intend to create a new folder at 'approved/voice-test'.",
            ),
            route("conversation", None, {}),
            "No pending action.",
        ))
        st1, _, _ = self._chat("We end a folder named voice test inside approved route.", voice_mode=True)
        self.assertEqual(st1, 200)

        self.db.revoke_permission("alice", self.workspace.id, "alice", Permission.WRITE)
        st2, res2, _ = self._chat("Yes, that's correct.", voice_mode=True)
        self.assertEqual(st2, 403, res2)
        self.assertFalse(target.exists())

        # Re-granting WRITE must NOT resurrect the previously cleared pending intent.
        self.db.grant_permission("alice", self.workspace.id, "alice", Permission.WRITE)
        st3, res3, _ = self._chat("Yes, that's correct.", voice_mode=True)
        self.assertEqual(st3, 200, res3)
        self.assertNotIn("action_preview", res3)
        self.assertEqual(res3["reply"], "No pending action.")
        self.assertFalse(target.exists())

    def test_ordinary_conversation_completes_in_single_model_call_with_telemetry(self):
        self.provider.responses.append(json.dumps({
            "schema_version": 1,
            "intent": "conversation",
            "tool": None,
            "arguments": {},
            "clarification": None,
            "reply": "Hello! I am ready to help.",
        }))
        st, body, _ = self._chat("Hello Jarvis", voice_mode=True)
        self.assertEqual(st, 200, body)
        self.assertEqual(body["reply"], "Hello! I am ready to help.")
        self.assertNotIn("tool_proposal", body)
        self.assertEqual(len(self.provider.calls), 1)

        st_info, info, _ = self.request("GET", "/api/v1/intelligence/status")
        self.assertEqual(st_info, 200)
        self.assertEqual(info["last_turn"]["inference_budget"]["used_calls"], 1)
        self.assertEqual(info["last_turn"]["validation_status"], "valid")

    def test_single_call_conversation_with_arithmetic_error_falls_back_to_reasoning_repair(self):
        self.provider.responses.extend((
            json.dumps({
                "schema_version": 1,
                "intent": "conversation",
                "tool": None,
                "arguments": {},
                "clarification": None,
                "reply": "6 * 7 = 48.",
            }),
            "6 * 7 = 42.",
        ))
        st, body, _ = self._chat("Calculate 6 * 7")
        self.assertEqual(st, 200, body)
        self.assertEqual(body["reply"], "6 * 7 = 42.")
        self.assertEqual(len(self.provider.calls), 2)
        st_info, info, _ = self.request("GET", "/api/v1/intelligence/status")
        self.assertEqual(st_info, 200)
        self.assertEqual(info["last_turn"]["inference_budget"]["used_calls"], 2)
        self.assertEqual(info["last_turn"]["inference_budget"]["correction_attempts"], 1)

    def test_free_text_chat_mentioning_json_does_not_trigger_json_repair_retries(self):
        self.provider.responses.extend((
            route("conversation", None, {}),
            "JSON is a lightweight text format for structured data exchange.",
        ))
        st, body, _ = self._chat("What is JSON and why do developers use it?")
        self.assertEqual(st, 200, body)
        self.assertEqual(body["reply"], "JSON is a lightweight text format for structured data exchange.")
        # 1 intent classification + 1 prose answer, 0 spurious JSON repair retries.
        self.assertEqual(len(self.provider.calls), 2)
        st_info, info, _ = self.request("GET", "/api/v1/intelligence/status")
        self.assertEqual(st_info, 200)
        self.assertEqual(info["last_turn"]["inference_budget"]["correction_attempts"], 0)
        self.assertEqual(info["last_turn"]["validation_status"], "valid")

    def test_missing_required_folder_name_returns_clarification_and_resolves_followup_to_preview(self):
        target = Path(self.approved_root.canonical_path) / "demo-folder"
        self.provider.responses.extend((
            route(
                "action", "personal.folder.create_preview",
                {"root_id": self.approved_root.id, "relative_path": None},
            ),
            route(
                "action", "personal.folder.create_preview",
                {"root_id": self.approved_root.id, "relative_path": "demo-folder"},
            ),
        ))
        st1, res1, _ = self._chat("Create a new folder inside approved.")
        self.assertEqual(st1, 200, res1)
        self.assertEqual(res1["tool_proposal"]["status"], "clarification_required")
        self.assertIn("approved", res1["reply"])
        self.assertFalse(target.exists())

        st2, res2, _ = self._chat("Name it demo-folder.")
        self.assertEqual(st2, 200, res2)
        self.assertEqual(res2["tool_proposal"]["status"], "approval_required")
        self.assertEqual(res2["action_preview"]["file_preview"]["relative_path"], "demo-folder")
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
