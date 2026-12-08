from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import jarvis_core.personal_assistant as personal_assistant_module
from jarvis_core.personal_assistant import PersonalAssistantService
from jarvis_core.mission_planning import MissionPlanningService
from jarvis_core.missions import MissionService
from jarvis_core.orchestration import TaskOrchestrationService
from jarvis_core.personal_assistant import PersonalMissionWorkflowAdapter
from jarvis_core.windows_automation import (
    ApplicationGrant,
    WindowsApplicationAdapter,
    WindowsPersonalActionDispatcher,
    WindowsUIAutomationAdapter,
    WindowsAutomationError,
)
from jarvis_core.storage import AccessDenied, Database, Permission, WorkspaceKind
from jarvis_core.windows_notifications import WindowsReminderNotifier


class PersonalAssistantServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Database(Path(self.temp.name) / "assistant.sqlite3")
        self.db.initialize()
        self.db.create_workspace("Personal", WorkspaceKind.PERSONAL, "owner", "personal")
        self.service = PersonalAssistantService(self.db)

    def test_tasks_and_reminders_are_persistent_and_principal_scoped(self):
        task = self.service.create_task("owner", "personal", "Pay rent", due_at="2030-01-01T09:00:00+00:00")
        self.assertEqual(task["state"], "open")
        self.assertEqual(task["due_at"], "2030-01-01T09:00:00.000000+00:00")
        self.assertEqual(self.service.list_tasks("owner", "personal")[0]["id"], task["id"])
        with self.assertRaises(AccessDenied):
            self.service.list_tasks("other", "personal")

    def test_due_reminder_acknowledgement_and_task_completion(self):
        task = self.service.create_task("owner", "personal", "Call clinic", due_at="2020-01-01T09:00:00+00:00")
        self.assertEqual(self.service.due_reminders("owner", "personal")[0]["id"], task["id"])
        self.service.acknowledge_reminder("owner", "personal", task["id"])
        self.assertEqual(self.service.due_reminders("owner", "personal"), [])
        completed = self.service.complete_task("owner", "personal", task["id"])
        self.assertEqual(completed["state"], "completed")

    def test_native_notification_claim_is_opt_in_and_deduplicated(self):
        self.service.create_task(
            "owner", "personal", "Synthetic native reminder",
            due_at="2020-01-01T09:00:00+00:00",
        )
        self.assertEqual(self.service.pending_notifications("owner", "personal"), [])
        self.service.set_preferences("owner", "personal", notifications_enabled=True)
        pending = self.service.pending_notifications("owner", "personal")
        self.assertEqual(len(pending), 1)
        self.assertTrue(self.service.mark_notification_delivered(
            "owner", "personal", pending[0]["id"],
        ))
        self.assertEqual(self.service.pending_notifications("owner", "personal"), [])
        self.assertFalse(self.service.mark_notification_delivered(
            "owner", "personal", pending[0]["id"],
        ))

    def test_windows_native_notifier_uses_fixed_script_and_json_stdin(self):
        calls = []

        class Result:
            returncode = 0
            stdout = '{"shown":true}'

        def runner(argv, **kwargs):
            calls.append((argv, kwargs))
            return Result()

        notifier = WindowsReminderNotifier(runner=runner, windows_platform=True)
        notifier.show("Jarvis reminder", "Synthetic reminder text")
        self.assertFalse(calls[0][1]["shell"])
        self.assertEqual(json.loads(calls[0][1]["input"]), {
            "title": "Jarvis reminder", "message": "Synthetic reminder text",
        })
        self.assertNotIn("Synthetic reminder text", calls[0][0][-1])

    def test_restart_interrupts_inflight_action_without_resuming(self):
        preview = self.service.preview_action(
            "owner", "personal", "ui",
            {"application_id": "editor", "process_id": 2,
             "automation_id": "save", "operation": "invoke"},
        )
        with self.db._connection() as connection:
            connection.execute("UPDATE personal_assistant_actions SET state='applying' WHERE id=?", (preview["id"],))
            connection.commit()
        restarted = PersonalAssistantService(self.db)
        with self.db._connection() as connection:
            state = connection.execute("SELECT state FROM personal_assistant_actions WHERE id=?",
                                       (preview["id"],)).fetchone()[0]
        self.assertEqual(state, "interrupted")
        self.assertEqual(restarted.recover_after_restart(), 0)

    def test_action_requires_digest_bound_approval_and_cancellation_is_terminal(self):
        preview = self.service.preview_action(
            "owner", "personal", "application",
            {"application_id": "editor", "operation": "launch"},
        )
        with self.assertRaises(PermissionError):
            self.service.apply_action("owner", "personal", preview["id"], preview["sha256"], lambda _: None)
        approved = self.service.approve_action("owner", "personal", preview["id"], preview["sha256"])
        self.assertEqual(approved["state"], "approved")
        self.service.cancel_action("owner", "personal", preview["id"])
        with self.assertRaises(PermissionError):
            self.service.apply_action("owner", "personal", preview["id"], preview["sha256"], lambda _: None)

    def test_action_approval_expires_and_cannot_be_replayed_later(self):
        preview = self.service.preview_action(
            "owner", "personal", "application",
            {"application_id": "editor", "operation": "launch"},
        )
        with self.db._connection() as connection:
            connection.execute("UPDATE personal_assistant_actions SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?",
                               (preview["id"],))
            connection.commit()
        with self.assertRaises(PermissionError):
            self.service.approve_action("owner", "personal", preview["id"], preview["sha256"])

    def test_voice_confirmation_is_snapshot_bound_single_use_and_not_persisted(self):
        preview = self.service.preview_action(
            "owner", "personal", "application",
            {"application_id": "editor", "operation": "launch"},
        )
        phrase = preview["voice_confirmation_phrase"]
        self.assertEqual(phrase.count(" "), 7)
        approved = self.service.approve_action_by_voice("owner", "personal", preview["id"], phrase.upper() + ".")
        self.assertEqual(approved["sha256"], preview["sha256"])
        with self.assertRaises(PermissionError):
            self.service.approve_action_by_voice("owner", "personal", preview["id"], phrase)
        with self.db._connection() as connection:
            row = connection.execute(
                "SELECT request_json,voice_confirmation_sha256,state FROM personal_assistant_actions WHERE id=?",
                (preview["id"],),
            ).fetchone()
        self.assertNotIn(phrase, row["request_json"])
        self.assertIsNone(row["voice_confirmation_sha256"])
        self.assertEqual(row["state"], "approved")

    def test_voice_confirmation_vocabulary_is_unique_and_generates_six_secure_draws(self):
        words = personal_assistant_module._VOICE_CONFIRM_WORDS
        self.assertEqual(len(words), 56)
        self.assertEqual(len(set(words)), 56)
        self.assertNotIn("mint", words)
        self.assertNotIn("yarrow", words)
        self.assertNotIn("coral", words)
        self.assertTrue({"garden", "lemon", "pencil"}.issubset(words))

        selected = iter(("garden", "pencil", "lemon", "garden", "pencil", "lemon"))
        seen_pools = []

        def choose(pool):
            seen_pools.append(tuple(pool))
            return next(selected)

        with patch.object(personal_assistant_module.secrets, "choice", side_effect=choose):
            preview = self.service.preview_action(
                "owner", "personal", "application",
                {"application_id": "editor", "operation": "launch"},
            )
        self.assertEqual(
            preview["voice_confirmation_phrase"],
            "confirm action garden pencil lemon garden pencil lemon",
        )
        self.assertEqual(len(seen_pools), 6)
        self.assertTrue(all(pool == words for pool in seen_pools))

    def test_voice_confirmation_remains_exact_action_bound_and_expiring(self):
        choices = iter(("garden",) * 6 + ("lemon",) * 6)
        with patch.object(
            personal_assistant_module.secrets, "choice",
            side_effect=lambda _pool: next(choices),
        ):
            first = self.service.preview_action(
                "owner", "personal", "application",
                {"application_id": "editor", "operation": "launch"},
            )
            second = self.service.preview_action(
                "owner", "personal", "application",
                {"application_id": "editor", "operation": "launch"},
            )
        self.assertEqual(
            first["voice_confirmation_phrase"],
            "confirm action garden garden garden garden garden garden",
        )
        self.assertEqual(
            second["voice_confirmation_phrase"],
            "confirm action lemon lemon lemon lemon lemon lemon",
        )
        with self.assertRaises(PermissionError):
            self.service.approve_action_by_voice(
                "owner", "personal", first["id"],
                first["voice_confirmation_phrase"].replace("garden", "gardener", 1),
            )
        with self.assertRaises(PermissionError):
            self.service.approve_action_by_voice(
                "owner", "personal", second["id"], first["voice_confirmation_phrase"],
            )
        with self.db._connection() as connection:
            connection.execute(
                "UPDATE personal_assistant_actions SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?",
                (first["id"],),
            )
            connection.commit()
        with self.assertRaises(PermissionError):
            self.service.approve_action_by_voice(
                "owner", "personal", first["id"], first["voice_confirmation_phrase"],
            )

    def test_browser_fill_value_is_volatile_and_not_persisted_in_action_store(self):
        preview = self.service.preview_action(
            "owner", "personal", "browser",
            {"origin": "https://example.com", "url": "https://example.com/form",
             "steps": [{"action": "fill", "role": "textbox", "name": "Reference",
                        "value": "synthetic-sensitive-value"}]},
        )
        with self.db._connection() as connection:
            stored = connection.execute(
                "SELECT request_json FROM personal_assistant_actions WHERE id=?",
                (preview["id"],),
            ).fetchone()["request_json"]
        self.assertNotIn("synthetic-sensitive-value", stored)
        self.service.approve_action("owner", "personal", preview["id"], preview["sha256"])
        received = []
        self.service.apply_action(
            "owner", "personal", preview["id"], preview["sha256"],
            lambda _kind, request: received.append(request["steps"][0]["value"]),
        )
        self.assertEqual(received, ["synthetic-sensitive-value"])
        self.assertNotIn(preview["id"], self.service._ephemeral_browser_requests)

    def test_restart_interrupts_browser_action_with_volatile_fill_data(self):
        preview = self.service.preview_action(
            "owner", "personal", "browser",
            {"origin": "https://example.com", "url": "https://example.com/form",
             "steps": [{"action": "fill", "role": "textbox", "name": "Reference",
                        "value": "volatile-value"}]},
        )
        self.service.approve_action("owner", "personal", preview["id"], preview["sha256"])
        restarted = PersonalAssistantService(self.db)
        with self.db._connection() as connection:
            row = connection.execute(
                "SELECT state,request_json FROM personal_assistant_actions WHERE id=?",
                (preview["id"],),
            ).fetchone()
        self.assertEqual(row["state"], "interrupted")
        self.assertNotIn("volatile-value", row["request_json"])
        with self.assertRaises(PermissionError):
            restarted.apply_action(
                "owner", "personal", preview["id"], preview["sha256"],
                lambda _kind, _request: self.fail("interrupted browser action must not resume"),
            )

    def test_voice_intent_is_allowlisted_and_ambiguous_text_is_not_an_action(self):
        self.assertEqual(self.service.route_voice_intent("show my tasks")["intent"], "list_tasks")
        self.assertEqual(self.service.route_voice_intent("delete every file")["intent"], "unsupported")

    def test_authorized_application_launch_uses_registered_executable_and_fixed_arguments(self):
        executable = Path(self.temp.name) / "editor.exe"
        executable.write_bytes(b"fixture")
        launched = []

        class Process:
            pid = 401

            def poll(self):
                return None

        adapter = WindowsApplicationAdapter(
            {"editor": ApplicationGrant("editor", executable, ("--safe-mode",))},
            process_factory=lambda argv, **kwargs: (launched.append((argv, kwargs)) or Process()),
            close_request=lambda process: True,
            windows_platform=True,
        )
        with self.assertRaises(WindowsAutomationError):
            adapter.launch("editor", owner_confirmed=False)
        process_id = adapter.launch("editor", owner_confirmed=True)
        self.assertEqual(process_id, 401)
        self.assertTrue(Path(launched[0][0][0]).samefile(executable))
        self.assertEqual(launched[0][0][1:], ["--safe-mode"])
        self.assertFalse(launched[0][1]["shell"])
        self.assertEqual(adapter.status("editor", process_id), "running")
        self.assertTrue(adapter.close("editor", process_id, owner_confirmed=True))

    def test_close_returns_false_when_process_already_exited_without_sending_close(self):
        executable = Path(self.temp.name) / "stub.exe"
        executable.write_bytes(b"fixture")
        close_calls = []

        class ExitedProcess:
            pid = 402

            def poll(self):
                return 0

        adapter = WindowsApplicationAdapter(
            {"stub": ApplicationGrant("stub", executable)},
            process_factory=lambda *args, **kwargs: ExitedProcess(),
            close_request=lambda process: close_calls.append(process) or True,
            windows_platform=True,
        )
        process_id = adapter.launch("stub", owner_confirmed=True)
        self.assertEqual(adapter.status("stub", process_id), "stopped")
        self.assertFalse(adapter.close("stub", process_id, owner_confirmed=True))
        self.assertEqual(close_calls, [])

    def test_windows_application_availability_does_not_depend_on_resolve_canonicalization(self):
        executable = Path(self.temp.name) / "canonicalization.exe"
        executable.write_bytes(b"synthetic executable")

        class Process:
            pid = 408

            def poll(self):
                return None

        adapter = WindowsApplicationAdapter(
            {"fixture": ApplicationGrant("fixture", executable)},
            process_factory=lambda *args, **kwargs: Process(),
            windows_platform=True,
        )
        with patch.object(Path, "resolve", side_effect=OSError("canonical path lookup unsupported")):
            process_id = adapter.launch("fixture", owner_confirmed=True)
        self.assertEqual(process_id, 408)

    def test_windows_application_rejects_unc_and_device_paths_without_masking_code(self):
        paths = (
            r"\\server\share\editor.exe",
            r"\\?\UNC\server\share\editor.exe",
            r"\\.\GLOBALROOT\Device\HarddiskVolume1\editor.exe",
        )
        for raw_path in paths:
            path = Path(raw_path)
            with self.subTest(path=raw_path):
                if os.name != "nt":
                    # POSIX Path does not parse Windows UNC/device syntax as
                    # absolute. Verify the native registration boundary rejects
                    # it before the Windows-specific launch checks.
                    with self.assertRaises(ValueError):
                        WindowsApplicationAdapter(
                            {"fixture": ApplicationGrant("fixture", path)},
                            windows_platform=True,
                        )
                    continue
                adapter = WindowsApplicationAdapter(
                    {"fixture": ApplicationGrant("fixture", path)},
                    windows_platform=True,
                )
                with self.assertRaises(WindowsAutomationError) as raised:
                    adapter.launch("fixture", owner_confirmed=True)
                self.assertEqual(str(raised.exception), "application_path_rejected")

    def test_windows_application_rejects_symlink_executable(self):
        executable = Path(self.temp.name) / "real.exe"
        executable.write_bytes(b"synthetic executable")
        linked_executable = Path(self.temp.name) / "linked.exe"
        try:
            linked_executable.symlink_to(executable)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation is unavailable on this host")
        adapter = WindowsApplicationAdapter(
            {"fixture": ApplicationGrant("fixture", linked_executable)},
            windows_platform=True,
        )
        with self.assertRaises(WindowsAutomationError) as raised:
            adapter.launch("fixture", owner_confirmed=True)
        self.assertEqual(str(raised.exception), "application_path_rejected")

    @unittest.skipUnless(os.name == "nt", "extended local paths are Windows-only")
    def test_windows_application_accepts_extended_local_path_and_preserves_identity(self):
        executable = Path(self.temp.name) / "extended.exe"
        executable.write_bytes(b"synthetic executable")
        extended_executable = Path("\\\\?\\" + str(executable))
        launched = []
        process = type("Process", (), {"pid": 409, "poll": lambda self: None})()
        adapter = WindowsApplicationAdapter(
            {"fixture": ApplicationGrant("fixture", extended_executable)},
            process_factory=lambda argv, **kwargs: (launched.append(argv) or process),
            windows_platform=True,
        )
        self.assertEqual(adapter.launch("fixture", owner_confirmed=True), 409)
        self.assertTrue(Path(launched[0][0]).samefile(executable))

    def test_approved_action_dispatcher_routes_only_fixed_registered_app_operations(self):
        executable = Path(self.temp.name) / "editor.exe"
        executable.write_bytes(b"fixture")

        class Process:
            pid = 405

            def poll(self):
                return None

        apps = WindowsApplicationAdapter(
            {"editor": ApplicationGrant("editor", executable)},
            process_factory=lambda *args, **kwargs: Process(),
            windows_platform=True,
        )
        ui = WindowsUIAutomationAdapter(apps, runner=lambda *args, **kwargs: None,
                                        windows_platform=True)
        dispatcher = WindowsPersonalActionDispatcher(apps, ui)
        preview = self.service.preview_action(
            "owner", "personal", "application",
            {"application_id": "editor", "operation": "launch"},
        )
        self.service.approve_action("owner", "personal", preview["id"], preview["sha256"])
        result = self.service.apply_action(
            "owner", "personal", preview["id"], preview["sha256"],
            lambda kind, request: dispatcher.dispatch(
                kind, request, approval_verified=True,
            ),
        )
        self.assertEqual(result["process_id"], 405)
        with self.assertRaises(WindowsAutomationError):
            dispatcher.dispatch("application", {"application_id": "editor", "operation": "arbitrary"},
                                approval_verified=True)

    def test_windows_ui_automation_uses_structured_stdin_not_interpolated_control_code(self):
        calls = []

        class Process:
            pid = 401

            def poll(self):
                return None

        class Result:
            returncode = 0
            stdout = '{"ok":true}'

        def runner(argv, **kwargs):
            calls.append((argv, kwargs))
            return Result()

        apps = WindowsApplicationAdapter(
            {"editor": ApplicationGrant("editor", Path(self.temp.name) / "editor.exe")},
            process_factory=lambda *args, **kwargs: Process(),
            close_request=lambda _: True,
            windows_platform=True,
        )
        executable = Path(self.temp.name) / "editor.exe"
        executable.write_bytes(b"fixture")
        apps.launch("editor", owner_confirmed=True)
        adapter = WindowsUIAutomationAdapter(apps, runner=runner, windows_platform=True)
        result = adapter.operate("editor", 401, automation_id="save-button", operation="invoke",
                                 owner_confirmed=True)
        self.assertEqual(result, {"ok": True})
        self.assertEqual(calls[0][1]["shell"], False)
        self.assertEqual(json.loads(calls[0][1]["input"])["automation_id"], "save-button")
        self.assertNotIn("save-button", calls[0][0][-1])

    def test_windows_ui_automation_rejects_arbitrary_operations_before_dispatch(self):
        calls = []
        executable = Path(self.temp.name) / "editor.exe"
        executable.write_bytes(b"fixture")
        apps = WindowsApplicationAdapter(
            {"editor": ApplicationGrant("editor", executable)},
            process_factory=lambda *args, **kwargs: type("Process", (), {"pid": 402, "poll": lambda self: None})(),
            windows_platform=True,
        )
        apps.launch("editor", owner_confirmed=True)
        adapter = WindowsUIAutomationAdapter(apps, runner=lambda *args, **kwargs: calls.append(args),
                                             windows_platform=True)
        with self.assertRaises(WindowsAutomationError):
            adapter.operate("editor", 402, automation_id="button", operation="execute_script",
                            owner_confirmed=True)
        self.assertEqual(calls, [])
        with self.assertRaises(ValueError):
            self.service.preview_action(
                "owner", "personal", "ui",
                {"application_id": "editor", "process_id": 402,
                 "automation_id": "password-field", "operation": "set_value",
                 "value": "not-persisted"},
            )

    def test_personal_workflow_uses_existing_mission_and_remains_unapproved(self):
        missions = MissionService(self.db, TaskOrchestrationService(self.db))
        workflow = PersonalMissionWorkflowAdapter(missions, MissionPlanningService())
        with self.assertRaises(PermissionError):
            workflow.create_and_plan(
                "owner", "personal", "Plan a weekly household review",
                idempotency_key="m12e-workflow-denied", owner_confirmed=False,
            )
        result = workflow.create_and_plan(
            "owner", "personal", "Plan a weekly household review",
            idempotency_key="m12e-workflow-create", owner_confirmed=True,
        )
        self.assertEqual(result["state"], "awaiting_authorization")
        self.assertTrue(result["steps"])


if __name__ == "__main__":
    unittest.main()
