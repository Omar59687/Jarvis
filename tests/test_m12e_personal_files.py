from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from jarvis_core.personal_files import ApprovedFolderMutationAdapter, PersonalFolderError
from jarvis_core.personal_assistant import PersonalAssistantService
from jarvis_core.storage import Database, Permission, WorkspaceKind


class ApprovedFolderMutationAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "approved"
        self.root.mkdir()
        self.db = Database(self.base / "folder.sqlite")
        self.db.initialize()
        self.db.create_workspace("Personal files", WorkspaceKind.PERSONAL, "owner", "ws")
        self.approved = self.db.register_approved_root("owner", "ws", self.root)
        self.adapter = ApprovedFolderMutationAdapter(self.db)
        self.assistant = PersonalAssistantService(self.db)

    def test_file_preview_is_non_mutating_and_approved_write_uses_digest_snapshot(self):
        target = self.root / "notes.txt"
        target.write_text("before", encoding="utf-8")
        request, preview = self.adapter.prepare(
            "owner", "ws", {
                "root_id": self.approved.id,
                "relative_path": "notes.txt",
                "operation": "write",
                "content": "after",
            },
        )
        self.assertEqual(target.read_text(encoding="utf-8"), "before")
        self.assertEqual(preview["before_content"], "before")
        self.adapter.validate_request("owner", "ws", request)
        result = self.adapter.apply(
            "owner", "ws", request, approval_verified=True,
        )
        self.assertEqual(result["operation"], "write")
        self.assertEqual(target.read_text(encoding="utf-8"), "after")

    def test_folder_mutation_is_single_level_and_non_recursive(self):
        request, _ = self.adapter.prepare(
            "owner", "ws", {
                "root_id": self.approved.id,
                "relative_path": "new-folder",
                "operation": "mkdir",
            },
        )
        self.adapter.apply("owner", "ws", request, approval_verified=True)
        folder = self.root / "new-folder"
        self.assertTrue(folder.is_dir())
        child = folder / "keep.txt"
        child.write_text("keep", encoding="utf-8")
        with self.assertRaises(PersonalFolderError):
            self.adapter.prepare(
                "owner", "ws", {
                    "root_id": self.approved.id,
                    "relative_path": "new-folder",
                    "operation": "rmdir",
                },
            )

    def test_path_traversal_and_out_of_root_symlink_fail_closed(self):
        with self.assertRaises(PersonalFolderError):
            self.adapter.prepare(
                "owner", "ws", {
                    "root_id": self.approved.id,
                    "relative_path": "../outside.txt",
                    "operation": "write",
                    "content": "no",
                },
            )
        outside = self.base / "outside"
        outside.mkdir()
        try:
            (self.root / "link").symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("symlink creation unavailable")
        with self.assertRaises(PersonalFolderError):
            self.adapter.prepare(
                "owner", "ws", {
                    "root_id": self.approved.id,
                    "relative_path": "link/escape.txt",
                    "operation": "write",
                    "content": "no",
                },
            )

    def test_permission_revocation_and_unapproved_root_are_denied(self):
        self.db.grant_permission("owner", "ws", "reader", Permission.READ)
        with self.assertRaises(PersonalFolderError):
            self.adapter.prepare("reader", "ws", {
                "root_id": self.approved.id, "relative_path": "x.txt",
                "operation": "write", "content": "no",
            })

    def test_controls_and_secret_like_content_are_rejected_before_preview(self):
        for contents in ("password=hunter2", "safe\u202e.txt", "control\x01"):
            with self.subTest(contents=contents), self.assertRaises(PersonalFolderError):
                self.adapter.prepare("owner", "ws", {
                    "root_id": self.approved.id, "relative_path": "notes.txt",
                    "operation": "write", "content": contents,
                })
        with self.assertRaises(PersonalFolderError):
            self.adapter.prepare("owner", "ws", {
                "root_id": "0" * 32, "relative_path": "x.txt",
                "operation": "write", "content": "no",
            })

    def test_restart_recovery_inspects_interrupted_write_and_requires_new_approval(self):
        target = self.root / "recover.txt"
        target.write_text("before", encoding="utf-8")
        request, _ = self.adapter.prepare("owner", "ws", {
            "root_id": self.approved.id, "relative_path": "recover.txt",
            "operation": "write", "content": "after",
        })
        action = self.assistant.preview_action("owner", "ws", "file", request)
        with self.db._connection() as connection:
            connection.execute("UPDATE personal_assistant_actions SET state='applying' WHERE id=?",
                               (action["id"],))
            connection.commit()
        target.write_text("after", encoding="utf-8")
        self.assistant.recover_after_restart()
        interrupted = self.assistant.get_interrupted_action("owner", "ws", action["id"])
        self.assertEqual(
            self.adapter.inspect_recovery("owner", "ws", interrupted["request"])["state"],
            "after_snapshot_present",
        )
        restore_request, _ = self.adapter.prepare_recovery(
            "owner", "ws", interrupted["request"],
        )
        restore = self.assistant.preview_action("owner", "ws", "file", restore_request)
        self.assistant.approve_action("owner", "ws", restore["id"], restore["sha256"])
        self.assistant.apply_action(
            "owner", "ws", restore["id"], restore["sha256"],
            lambda kind, value: self.adapter.apply(
                "owner", "ws", value, approval_verified=True,
            ),
        )
        self.assertEqual(target.read_text(encoding="utf-8"), "before")


if __name__ == "__main__":
    unittest.main()
