from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from jarvis_core.personal_assistant import PersonalAssistantService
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
        preview = self.service.preview_action("owner", "personal", "ui", {"control": "button-1"})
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

    def test_voice_intent_is_allowlisted_and_ambiguous_text_is_not_an_action(self):
        self.assertEqual(self.service.route_voice_intent("show my tasks")["intent"], "list_tasks")
        self.assertEqual(self.service.route_voice_intent("delete every file")["intent"], "unsupported")


if __name__ == "__main__":
    unittest.main()
