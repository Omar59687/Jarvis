from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from eval.m11_study import StudyRecorder, sanitize, verify_case_digests


class M11StudyRecorderTests(unittest.TestCase):
    def test_recorder_redacts_secrets_and_atomically_resumes_by_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = {"variant": "B", "model_sha256": "a" * 64}
            recorder = StudyRecorder(config, root=root, run_id="case-1")
            recorder.event("inference_completed", {
                "raw_response": 'Bearer ghp_abcdefghijklmnopqrstuvwxyz0123456789',
                "authorization": "hidden",
                "latency_seconds": 0.25,
            })
            hashes = recorder.begin_case(
                "pr30", request={"task": "diagnose"},
                evidence={"content": "AssertionError: 2 != 1"},
                identities={"repository_id": 1, "pull_number": 30,
                            "workflow_run_id": 42, "commit_sha": "a" * 40},
                selected_components=[{"component_id": "L1", "content": "safe excerpt"}],
                budgets={"calls": 3, "tokens": 768},
            )
            recorder.finish_case("pr30", final_result={"status": "abstain"},
                                metrics={"calls": 1, "latency_seconds": 0.2})
            saved = json.loads(recorder.path.read_text(encoding="utf-8"))
            self.assertEqual(saved["configuration_sha256"], recorder.configuration_sha256)
            self.assertEqual(len(hashes["evidence_sha256"]), 64)
            case_started = next(
                event for event in saved["events"] if event["type"] == "case_started"
            )
            self.assertTrue(verify_case_digests(case_started))
            tampered = json.loads(json.dumps(case_started))
            tampered["payload"]["evidence_canonical"]["evidence"]["content"] = "changed"
            self.assertFalse(verify_case_digests(tampered))
            self.assertIn("[REDACTED]", json.dumps(saved))
            self.assertNotIn("ghp_abcdefghijklmnopqrstuvwxyz", json.dumps(saved))
            resumed = StudyRecorder(config, root=root, run_id="case-1")
            self.assertEqual(len(resumed.data["events"]), 3)
            with self.assertRaises(ValueError):
                resumed.begin_case(
                    "pr30", request={"task": "changed"},
                    evidence={"content": "AssertionError: 2 != 1"},
                    identities={"repository_id": 1, "pull_number": 30,
                                "workflow_run_id": 42, "commit_sha": "a" * 40},
                    selected_components=[{"component_id": "L1", "content": "safe excerpt"}],
                    budgets={"calls": 3, "tokens": 768},
                )
            with self.assertRaises(ValueError):
                StudyRecorder({"variant": "C"}, root=root, run_id="../escape")

    def test_sanitizer_redacts_cookie_session_and_private_key_fields(self):
        value = sanitize({
            "cookie": "sid=private",
            "safe": "session_id=secret-value; Authorization: Bearer private-token",
            "nested": {"private_key": "key bytes"},
        })
        text = json.dumps(value)
        self.assertNotIn("sid=private", text)
        self.assertNotIn("secret-value", text)
        self.assertNotIn("private-token", text)
        self.assertNotIn("key bytes", text)


if __name__ == "__main__":
    unittest.main()
