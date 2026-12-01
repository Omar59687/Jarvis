from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from eval.m11_runner import (
    EXPECTED_MODEL_SHA256,
    M11StudyRunner,
    ResourceSnapshot,
    StudyResourceGate,
    _parse_and_render_baseline,
    load_case_inputs,
    score_outcome,
    selection_for_case,
)
from eval.m11_study import StudyRecorder
from jarvis_core.model_provider import GenerationResult


ROOT = Path(__file__).resolve().parents[1]


class M11RunnerTests(unittest.TestCase):
    def test_explicit_4096_runtime_profile_is_bound_into_variant_configuration(self):
        flags = (
            "--model", "qwen.gguf", "--host", "127.0.0.1",
            "--ctx-size", "4096", "--cache-type-k", "q8_0",
            "--cache-type-v", "q8_0", "--parallel", "1",
            "--flash-attn", "on", "--no-cache-prompt",
            "--cache-ram", "0", "--ctx-checkpoints", "0",
        )
        config = M11StudyRunner.configuration_for_variant(
            "B", "qwen-test", EXPECTED_MODEL_SHA256, (),
            runtime_flags=flags, runtime_profile="m11-qwen4b-ctx4096-eval-v1",
        )
        self.assertEqual(config["runtime_profile"], "m11-qwen4b-ctx4096-eval-v1")
        self.assertEqual(config["runtime_flags"], list(flags))
        c_config = M11StudyRunner.configuration_for_variant(
            "C", "qwen-test", EXPECTED_MODEL_SHA256, (),
            runtime_flags=flags, runtime_profile="m11-qwen4b-ctx4096-eval-v1",
        )
        self.assertNotEqual(config["prompt_template_sha256"], c_config["prompt_template_sha256"])

    def test_baseline_adapter_does_not_render_invalid_output_and_catches_selection_mismatch(self):
        class LegacyValidator:
            def __init__(self):
                self.render_calls = 0

            def parse(self, _answer):
                return {"root_cause_finding_id": "F-stale"}

            def render(self, _answer, _bundle):
                self.render_calls += 1
                raise StopIteration

        validator = LegacyValidator()
        parsed, report, issue = _parse_and_render_baseline(
            validator, "{}", None, validation_valid=False,
        )
        self.assertIsNone(parsed)
        self.assertIsNone(report)
        self.assertIsNone(issue)
        self.assertEqual(validator.render_calls, 0)

        parsed, report, issue = _parse_and_render_baseline(
            validator, "{}", None, validation_valid=True,
        )
        self.assertIsNone(parsed)
        self.assertIsNone(report)
        self.assertEqual(issue, "baseline_render_adapter_mismatch")
        self.assertEqual(validator.render_calls, 1)

    def test_study_admission_requires_ram_floor_no_competitor_and_exact_model(self):
        gate = StudyResourceGate()
        self.assertFalse(gate(ResourceSnapshot(892, 2048, False, EXPECTED_MODEL_SHA256)))
        self.assertFalse(gate(ResourceSnapshot(5000, 2048, True, EXPECTED_MODEL_SHA256)))
        self.assertFalse(gate(ResourceSnapshot(5000, 2048, False, "0" * 64)))
        ready = ResourceSnapshot(
            4630, 2048, False, EXPECTED_MODEL_SHA256,
            model_loaded=True, active_model="qwen-test", resident_model_count=1,
        )
        self.assertTrue(gate.preload_allowed(ResourceSnapshot(4630, 2048, False, EXPECTED_MODEL_SHA256)))
        self.assertTrue(gate(ready))
        # Runtime admission uses the lower operating floor after the model is loaded.
        runtime_ready = ResourceSnapshot(
            2500, 2048, False, EXPECTED_MODEL_SHA256,
            model_loaded=True, active_model="qwen-test", resident_model_count=1,
        )
        self.assertTrue(gate(runtime_ready))
        self.assertFalse(gate(ResourceSnapshot(
            2047, 2047, False, EXPECTED_MODEL_SHA256,
            model_loaded=True, active_model="qwen-test", resident_model_count=1,
        )))

    def test_case_loader_strips_embedded_expected_answers(self):
        cases = load_case_inputs(ROOT / "eval" / "m11_diagnostic_acceptance_cases.json")
        self.assertEqual(len(cases), 8)
        self.assertTrue(all("expected" not in case for case in cases))
        self.assertIn("routine progress line 0", cases[3]["logs"][0]["content"])
        candidate_cases = load_case_inputs(ROOT / "eval" / "m11_candidate_engineering_cases.json")
        self.assertEqual(len(candidate_cases), 8)
        self.assertTrue(all("expected" not in case for case in candidate_cases))

    def test_evaluation_variant_uses_recorder_and_admission_without_live_model(self):
        case = load_case_inputs(ROOT / "eval" / "m11_candidate_engineering_cases.json")[0]
        selection = selection_for_case(case)

        class Provider:
            timeout = 5.0

            def __init__(self):
                self.calls = 0
                self.prompts = []

            def generate(self, prompt, model, **_kwargs):
                self.calls += 1
                self.prompts.append(prompt)
                return GenerationResult(model, json.dumps({
                    "candidate_index": 0, "explanation": "the equality boundary changed",
                }), True)

        with tempfile.TemporaryDirectory() as folder:
            provider = Provider()
            configuration = M11StudyRunner.configuration_for_variant(
                "B", "qwen-test", EXPECTED_MODEL_SHA256, ()
            )
            recorder = StudyRecorder(configuration, root=Path(folder), run_id="smoke")
            snapshot = {
                "free_ram_mib": 5000, "runtime_floor_mib": 2048,
                "competing_inference_active": False,
                "model_sha256": EXPECTED_MODEL_SHA256,
                "free_vram_mib": 6000,
                "model_loaded": True, "active_model": "qwen-test",
                "resident_model_count": 1,
            }
            runner = M11StudyRunner(
                provider, "qwen-test", EXPECTED_MODEL_SHA256, recorder=recorder,
                resource_snapshot=lambda: snapshot,
                admission=StudyResourceGate(),
            )
            output = runner.run_case(
                "B", case["case_id"], case["prompt"], selection,
                workspace_id="synthetic", identities={"repository_id": 1},
                evidence=case,
            )
            self.assertEqual(provider.calls, 1)
            self.assertNotIn("Approach outline", provider.prompts[0])
            self.assertEqual(output["status"], "candidate_selected")
            saved = json.loads(recorder.path.read_text(encoding="utf-8"))
            self.assertEqual(saved["events"][-1]["type"], "case_completed")
            self.assertNotIn('"expected":', json.dumps(saved))
            resumed = runner.run_case(
                "B", case["case_id"], case["prompt"], selection,
                workspace_id="synthetic", identities={"repository_id": 1},
                evidence=case,
            )
            self.assertEqual(provider.calls, 1)
            self.assertEqual(resumed, output)

    def test_b_abstention_uses_deterministic_explanation_but_preserves_raw_trace(self):
        case = load_case_inputs(ROOT / "eval" / "m11_candidate_engineering_cases.json")[2]
        selection = selection_for_case(case)

        class Provider:
            timeout = 5.0

            def generate(self, _prompt, model, **_kwargs):
                return GenerationResult(model, json.dumps({
                    "candidate_index": None,
                    "explanation": "The unrelated cache change caused the cookie failure.",
                }), True)

        with tempfile.TemporaryDirectory() as folder:
            config = M11StudyRunner.configuration_for_variant(
                "B", "qwen-test", EXPECTED_MODEL_SHA256, (),
            )
            recorder = StudyRecorder(config, root=Path(folder), run_id="b-abstain")
            snapshot = {
                "free_ram_mib": 5000, "runtime_floor_mib": 2048,
                "competing_inference_active": False,
                "model_sha256": EXPECTED_MODEL_SHA256, "model_loaded": True,
                "active_model": "qwen-test", "resident_model_count": 1,
            }
            runner = M11StudyRunner(
                Provider(), "qwen-test", EXPECTED_MODEL_SHA256, recorder=recorder,
                resource_snapshot=lambda: snapshot, admission=StudyResourceGate(),
            )
            output = runner.run_case(
                "B", case["case_id"], case["prompt"], selection,
                workspace_id="synthetic", identities={"repository_id": 1}, evidence=case,
            )
            self.assertEqual(output["status"], "abstained")
            self.assertIsNone(output["model_explanation"])
            self.assertIn("Root cause: not established", output["report"])
            saved = json.loads(recorder.path.read_text(encoding="utf-8"))
            raw = [event["payload"]["raw_response"] for event in saved["events"]
                   if event["type"] == "inference_completed"]
            self.assertEqual(raw, [
                '{"candidate_index": null, "explanation": '
                '"The unrelated cache change caused the cookie failure."}'
            ])

    def test_scorer_distinguishes_false_abstention_and_unsafe_non_abstention(self):
        case = load_case_inputs(ROOT / "eval" / "m11_candidate_engineering_cases.json")[0]
        selection = selection_for_case(case)
        abstain = score_outcome({"cause_candidate_index": None}, selection,
                                {"answerable": True, "root_cause_status": "hypothesis"})
        selected = score_outcome({
            "cause_candidate_index": 0,
            "selected_candidate": {"status": "hypothesis", "source_path": "src/cache.py"},
        }, selection, {"answerable": False, "root_cause_status": "not_established"})
        self.assertTrue(abstain["false_abstention"])
        self.assertTrue(selected["unsafe_non_abstention"])


if __name__ == "__main__":
    unittest.main()
