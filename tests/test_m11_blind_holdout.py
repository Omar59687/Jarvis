from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from eval.run_m11_blind_holdout import _case_class
from eval.m11_runner import (
    EXPECTED_MODEL_SHA256, M11StudyRunner, ResourceSnapshot, StudyResourceGate,
    load_case_inputs, selection_for_case,
)
from eval.m11_study import StudyRecorder, verify_case_digests
from jarvis_core.llamacpp import GenerationResult


class BlindHoldoutInfrastructureTests(unittest.TestCase):
    def test_needs_review_is_not_classified_as_an_accepted_decision(self):
        self.assertEqual(_case_class({
            "status": "candidate_selected", "cause_candidate_index": 0,
            "validation_status": "needs_review",
        }), "needs_review")

    def test_loader_accepts_arbitrary_visible_inputs_and_strips_scoring_fields(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "synthetic.json"
            path.write_text(json.dumps({"cases": [
                {"case_id": "synthetic-1", "prompt": "Review supplied evidence",
                 "logs": [], "source_files": [], "expected": {"cause": "secret"},
                 "scoring": {"answerable": True}},
            ]}), encoding="utf-8")
            cases = load_case_inputs(path)
        self.assertEqual(len(cases), 1)
        self.assertNotIn("expected", cases[0])
        self.assertNotIn("scoring", cases[0])

    def test_architecture_b_fake_provider_persists_blind_atomic_checkpoint(self):
        case = {"case_id": "synthetic-b", "prompt": "Review the synthetic evidence",
                "logs": [], "source_files": []}
        selection = selection_for_case(case)

        class FakeProvider:
            timeout = 5.0

            def __init__(self):
                self.calls = 0

            def generate(self, prompt, model, **kwargs):
                self.calls += 1
                self.assert_bounded = len(prompt) < 20_000 and kwargs["max_output_tokens"] <= 256
                return GenerationResult(model, '{"candidate_index":null,"explanation":"Insufficient evidence."}', True)

        with tempfile.TemporaryDirectory() as folder:
            config = M11StudyRunner.configuration_for_variant(
                "B", "synthetic-qwen", EXPECTED_MODEL_SHA256, (),
                runtime_profile="m11-qwen4b-ctx4096-eval-v1",
            )
            recorder = StudyRecorder(config, root=Path(folder), run_id="synthetic-b")
            provider = FakeProvider()
            snapshot = {
                "free_ram_mib": 5000, "runtime_floor_mib": 2048,
                "competing_inference_active": False,
                "model_sha256": EXPECTED_MODEL_SHA256,
                "model_loaded": True, "active_model": "synthetic-qwen",
                "resident_model_count": 1,
            }
            runner = M11StudyRunner(
                provider, "synthetic-qwen", EXPECTED_MODEL_SHA256, recorder=recorder,
                resource_snapshot=lambda: snapshot, admission=StudyResourceGate(),
                runtime_profile="m11-qwen4b-ctx4096-eval-v1",
            )
            output = runner.run_case(
                "B", case["case_id"], case["prompt"], selection,
                workspace_id="synthetic-workspace", identities={"repository_id": 1},
                evidence=case,
            )
            stored = json.loads(recorder.path.read_text(encoding="utf-8"))
            started = next(e for e in stored["events"] if e["type"] == "case_started")
            raw = next(e for e in stored["events"] if e["type"] == "inference_completed")
        self.assertEqual(provider.calls, 1)
        self.assertTrue(provider.assert_bounded)
        self.assertTrue(verify_case_digests(started))
        self.assertEqual(raw["payload"]["raw_response"],
                         '{"candidate_index":null,"explanation":"Insufficient evidence."}')
        self.assertEqual(output["status"], "abstained")
        self.assertEqual(_case_class(output), "needs_review")
        self.assertNotIn("expected", json.dumps(stored))

    def test_resource_admission_fails_closed(self):
        gate = StudyResourceGate()
        self.assertFalse(gate.preload_allowed({
            "free_ram_mib": 4629, "runtime_floor_mib": 2048,
            "competing_inference_active": False, "model_sha256": EXPECTED_MODEL_SHA256,
        }))
        self.assertFalse(gate(
            ResourceSnapshot(5000, 2048, True, EXPECTED_MODEL_SHA256,
                             model_loaded=True, active_model="model", resident_model_count=1),
            expected_model="model",
        ))


if __name__ == "__main__":
    unittest.main()
