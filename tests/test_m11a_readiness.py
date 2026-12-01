from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from eval.m11a_readiness import (
    ACCEPTANCE_CRITERIA, inspect_case, prepare_readiness,
    selection_for_holdout_case, validate_acceptance_manifest,
)
from eval.m11_experiment import CompactDiagnosticDecision
from eval.m11_runner import EXPECTED_MODEL_SHA256, M11StudyRunner, StudyResourceGate
from eval.m11_study import StudyRecorder
from jarvis_core.context_intelligence import ContextIntelligenceEngine
from jarvis_core.diagnostic_evidence import DiagnosticEvidenceSelector
from jarvis_core.intelligence_router import TaskCategory
from jarvis_core.llamacpp import GenerationResult


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


class M11AReadinessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temp = tempfile.TemporaryDirectory()
        cls.repo = Path(cls.temp.name) / "synthetic-github-fixture"
        cls.repo.mkdir()
        _git(cls.repo, "init", "-q")
        _git(cls.repo, "config", "user.name", "M11 readiness fixture")
        _git(cls.repo, "config", "user.email", "m11-fixture@example.invalid")
        source = cls.repo / "src" / "cache_policy.py"
        source.parent.mkdir()
        source.write_text(
            "def is_expiry(age, ttl):\n    if age > ttl:\n        return True\n    return False\n",
            encoding="utf-8",
        )
        _git(cls.repo, "add", ".")
        _git(cls.repo, "commit", "-qm", "synthetic fixture base")
        cls.base_sha = _git(cls.repo, "rev-parse", "HEAD")
        source.write_text(
            "def is_expiry(age, ttl):\n    if age >= ttl:\n        return True\n    return False\n",
            encoding="utf-8",
        )
        _git(cls.repo, "add", ".")
        _git(cls.repo, "commit", "-qm", "synthetic fixture head")
        cls.head_sha = _git(cls.repo, "rev-parse", "HEAD")
        cls.patch = _git(
            cls.repo, "diff", "--no-ext-diff", cls.base_sha, cls.head_sha,
            "--", "src/cache_policy.py",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temp.cleanup()

    def make_case(self, case_id: str = "synthetic-ready-01") -> dict:
        run_id = 7001
        return {
            "case_id": case_id,
            "prompt": "Why did the expiry age ttl boundary check fail?",
            "provenance": {
                "repository_id": 77,
                "workflow_run_id": run_id,
                "workflow_run_sha": self.head_sha,
                "workflow_run_metadata": {
                    "id": run_id, "name": "synthetic fixture test",
                    "head_sha": self.head_sha,
                },
            },
            "logs": [{
                "path": "tests/test_cache.py",
                "content": "FAIL: test_expiry_boundary\nAssertionError: 1 != 0",
                "truncated": False,
            }],
            "source_files": [{
                "filename": "src/cache_policy.py",
                "patch": self.patch,
                "base_sha": self.base_sha,
                "head_sha": self.head_sha,
                "source_identifier": f"repo:77:pull:19:head:{self.head_sha}",
                "patch_truncated": False,
            }],
        }

    def test_authentic_patch_and_log_reach_frozen_model_contract(self):
        case = self.make_case()
        selection = selection_for_holdout_case(case)
        source = next(c for c in selection.components if c.component_type == "source_diff")
        self.assertEqual(source.source_revision, self.head_sha)
        self.assertEqual(source.source_identifier, case["source_files"][0]["source_identifier"])
        self.assertIn("src/cache_policy.py", source.content)
        self.assertFalse(source.truncated)
        report = inspect_case(case)
        self.assertGreater(report["issued_candidate_count"], 0)
        self.assertGreater(report["model_visible_source_components"], 0)
        self.assertGreater(report["selected_log_components"], 0)
        self.assertTrue(report["model_facing_contract_verified"])
        self.assertEqual(len(report["request_sha256"]), 64)
        self.assertEqual(len(report["evidence_sha256"]), 64)

    def test_full_snapshots_and_hidden_answer_labels_are_rejected(self):
        case = self.make_case()
        case["source_files"][0] = {
            "filename": "src/cache_policy.py", "content": "return age >= ttl",
        }
        with self.assertRaisesRegex(ValueError, "full snapshots"):
            inspect_case(case)
        case = self.make_case()
        case["answerability"] = True
        with self.assertRaisesRegex(ValueError, "exactly case_id"):
            inspect_case(case)

    def test_captured_log_truncation_is_preserved_in_readiness_report(self):
        case = self.make_case()
        case["logs"][0]["truncated"] = True
        selection = selection_for_holdout_case(case)
        log_component = next(c for c in selection.components if c.component_type == "workflow_log")
        self.assertTrue(log_component.truncated)
        self.assertTrue(inspect_case(case)["evidence_truncated"])

    def test_fake_provider_receives_issued_cause_and_selected_provenance(self):
        case = self.make_case()
        selection = selection_for_holdout_case(case)

        class FakeProvider:
            timeout = 5.0

            def __init__(self):
                self.prompt = ""

            def generate(self, prompt, model, **kwargs):
                self.prompt = prompt
                return GenerationResult(
                    model, '{"candidate_index":0,"explanation":"The changed boundary guard is supported."}',
                    True,
                )

        with tempfile.TemporaryDirectory() as folder:
            config = M11StudyRunner.configuration_for_variant(
                "B", "synthetic-model", EXPECTED_MODEL_SHA256, (),
                runtime_profile="m11-qwen4b-ctx4096-eval-v1",
            )
            recorder = StudyRecorder(config, root=Path(folder), run_id="synthetic-patch")
            provider = FakeProvider()
            snapshot = {
                "free_ram_mib": 5000, "runtime_floor_mib": 2048,
                "competing_inference_active": False, "model_sha256": EXPECTED_MODEL_SHA256,
                "model_loaded": True, "active_model": "synthetic-model",
                "resident_model_count": 1,
            }
            runner = M11StudyRunner(
                provider, "synthetic-model", EXPECTED_MODEL_SHA256,
                recorder=recorder, resource_snapshot=lambda: snapshot,
                admission=StudyResourceGate(), runtime_profile="m11-qwen4b-ctx4096-eval-v1",
            )
            provenance = case["provenance"]
            result = runner.run_case(
                "B", case["case_id"], case["prompt"], selection,
                workspace_id="synthetic-patch-workspace",
                identities={
                    "repository_id": provenance["repository_id"],
                    "run_id": provenance["workflow_run_id"],
                    "run_revision": provenance["workflow_run_sha"],
                    "source_revision": provenance["workflow_run_sha"],
                },
                evidence=case,
            )
        self.assertIn("possible_causes", provider.prompt)
        self.assertIn("src/cache_policy.py", provider.prompt)
        self.assertEqual(result["status"], "candidate_selected")
        self.assertEqual(result["selected_candidate"]["source_path"], "src/cache_policy.py")
        self.assertEqual(result["validation_status"], "valid")

    def test_insufficient_evidence_can_still_be_a_valid_abstention(self):
        selection = DiagnosticEvidenceSelector().select(
            repository_id=77, run_id=7001, run_revision=self.head_sha,
            logs=[], source_files=[], query="diagnose failure",
        )
        bundle = ContextIntelligenceEngine(max_chars=5_500).assemble(
            workspace_id="synthetic-empty", query="diagnose failure",
            category=TaskCategory.PYTHON_DEBUGGING, candidates=[],
        )
        decision = CompactDiagnosticDecision(selection, bundle)
        self.assertEqual(decision.candidates, ())
        self.assertEqual(
            decision.validate('{"candidate_index":null,"explanation":"No cause is supported."}'),
            (),
        )

    def test_preflight_checks_frozen_digest_and_reports_each_case_without_labels(self):
        cases = [self.make_case(f"synthetic-ready-{i:02d}") for i in range(1, 21)]
        cases[-1]["logs"][0]["content"] = (
            "ERROR: deployment failed; no traceback captured"
        )
        payload = {"dataset_id": "m11-a-readiness-synthetic-fixture-v1", "cases": cases}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "model-visible.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            readiness = prepare_readiness(path, digest)
            self.assertTrue(readiness["ready_for_inference"])
            self.assertFalse(readiness["inference_performed"])
            self.assertFalse(readiness["answer_key_accessed"])
            self.assertEqual(len(readiness["case_reports"]), 20)
            self.assertEqual(readiness["empty_candidate_case_count"], 1)
            self.assertGreater(readiness["total_issued_candidates"], 0)
            self.assertNotIn("expected", json.dumps(readiness).casefold())
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                prepare_readiness(path, "0" * 64)

            manifest = {
                "record_type": "m11-a-fresh-holdout-freeze",
                "candidate_commit": "c424c01ee28298cedc4deb345bb76b2296c0ebc9",
                "dataset_sha256": digest,
                "acceptance_criteria": dict(ACCEPTANCE_CRITERIA),
                "semantic_review_sha256": "a" * 64,
            }
            manifest_path = Path(folder) / "freeze.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            self.assertEqual(
                validate_acceptance_manifest(manifest_path, digest)["dataset_sha256"],
                digest,
            )
            manifest["acceptance_criteria"]["supported_diagnoses_minimum"] = "9/12"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "criteria differ"):
                validate_acceptance_manifest(manifest_path, digest)


if __name__ == "__main__":
    unittest.main()
