from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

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
        self.assertEqual(launched[0][0], [str(executable.resolve()), "--safe-mode"])
        self.assertFalse(launched[0][1]["shell"])
        self.assertEqual(adapter.status("editor", process_id), "running")
        self.assertTrue(adapter.close("editor", process_id, owner_confirmed=True))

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
            lambda request: dispatcher.dispatch(request, approval_verified=True),
        )
        self.assertEqual(result["process_id"], 405)
        with self.assertRaises(WindowsAutomationError):
            dispatcher.dispatch({"application_id": "editor", "operation": "arbitrary"},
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
