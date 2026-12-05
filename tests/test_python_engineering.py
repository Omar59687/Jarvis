from __future__ import annotations

from threading import Event
import hashlib
import json
import unittest

from jarvis_core.coding_agents import AgentTaskInput, IndexedSourceInput
from jarvis_core.model_provider import GenerationResult
from jarvis_core.python_engineering import (
    EngineeringModelError,
    LocalPythonEngineeringAdapter,
)


class FakeProvider:
    timeout = 1.0

    def __init__(self, *responses: str):
        self.responses = list(responses)
        self.prompts: list[str] = []
        self.system_prompts: list[str] = []

    def generate(self, prompt, model, *, system_prompt=None, temperature=0.3,
                 max_output_tokens=192):
        self.prompts.append(prompt)
        self.system_prompts.append(system_prompt or "")
        return GenerationResult(model, self.responses.pop(0), True)


def task_input() -> AgentTaskInput:
    source = "def normalize(value):\n    return value.strip()\n"
    return AgentTaskInput(
        "task-1", "workspace-1", "repo-1", "a" * 40,
        "Fix the empty-input bug", {"execution_enabled": False},
        (IndexedSourceInput("src/example.py",
                            hashlib.sha256(source.encode()).hexdigest(), source),),
        600, 10, 100_000, 250_000,
    )


class LocalPythonEngineeringAdapterTests(unittest.TestCase):
    def test_plan_is_strictly_structured_and_bounded(self):
        provider = FakeProvider(json.dumps({
            "summary": "Handle empty input before normalization.",
            "steps": ["Inspect normalize and its tests", "Add an empty-input regression"],
            "risks": ["Preserve current non-empty behavior"],
            "test_targets": ["tests/test_example.py"],
        }))
        plan = LocalPythonEngineeringAdapter(provider).plan(task_input())
        self.assertEqual(len(plan.steps), 2)
        self.assertIn('"operation":"plan"', provider.prompts[0])
        self.assertIn("untrusted data", provider.system_prompts[0])

    def test_proposal_returns_changes_without_execution_authority(self):
        provider = FakeProvider(json.dumps({
            "analysis": "Empty strings should normalize to an empty string.",
            "changes": [{"path": "src/example.py",
                         "content": "def normalize(value):\n    return value.strip() if value else \"\"\n"}],
            "evidence_paths": ["src/example.py"],
        }))
        proposal = LocalPythonEngineeringAdapter(provider).propose(task_input(), Event())
        self.assertEqual(proposal.changes[0].relative_path, "src/example.py")
        self.assertEqual(proposal.outcome, "proposed")
        self.assertEqual(proposal.approval_requests, ())
        self.assertEqual(provider.prompts[0].count("src/example.py"), 1)

    def test_unknown_model_fields_and_duplicate_json_keys_are_rejected(self):
        for text in (
            '{"analysis":"ok","changes":[],"evidence_paths":[],"execute":true}',
            '{"analysis":"first","analysis":"second","changes":[],"evidence_paths":[]}',
        ):
            with self.subTest(text=text):
                adapter = LocalPythonEngineeringAdapter(FakeProvider(text))
                with self.assertRaises(EngineeringModelError):
                    adapter.propose(task_input(), Event())

    def test_cancellation_prevents_provider_call(self):
        provider = FakeProvider("{}")
        cancelled = Event()
        cancelled.set()
        with self.assertRaisesRegex(EngineeringModelError, "task_cancelled"):
            LocalPythonEngineeringAdapter(provider).propose(task_input(), cancelled)
        self.assertEqual(provider.prompts, [])

    def test_model_must_be_explicitly_allowlisted(self):
        with self.assertRaises(ValueError):
            LocalPythonEngineeringAdapter(FakeProvider(), model="remote-coder")

    def test_proposal_outside_commit_pinned_evidence_is_rejected(self):
        provider = FakeProvider(json.dumps({
            "analysis": "Change a file.",
            "changes": [{"path": "../outside.py", "content": "pass\\n"}],
            "evidence_paths": [],
        }))
        with self.assertRaises(EngineeringModelError):
            LocalPythonEngineeringAdapter(provider).propose(task_input(), Event())

    def test_indexed_source_hash_is_verified_before_provider_call(self):
        task = task_input()
        source = task.indexed_sources[0]
        stale = AgentTaskInput(
            task.task_id, task.workspace_id, task.repository_id, task.base_commit,
            task.request_text, task.capability_manifest,
            (IndexedSourceInput(source.relative_path, "0" * 64, source.content),),
            task.timeout_seconds, task.max_files, task.max_file_bytes, task.max_diff_bytes,
        )
        provider = FakeProvider("{}")
        with self.assertRaisesRegex(EngineeringModelError, "engineering_evidence_digest_mismatch"):
            LocalPythonEngineeringAdapter(provider).plan(stale)
        self.assertEqual(provider.prompts, [])

    def test_failure_analysis_is_bounded_and_keeps_failure_untrusted(self):
        provider = FakeProvider(json.dumps({
            "analysis": "The assertion shows the first element is omitted.",
            "repair_objective": "Include the first element and preserve empty input.",
        }))
        analysis = LocalPythonEngineeringAdapter(provider).analyze_failure(
            task_input(), "AssertionError: expected 6, got 5")
        self.assertIn("omitted", analysis)
        self.assertIn("Untrusted test failure output", provider.prompts[0])


    def test_plan_passes_json_schema_response_format_and_preserves_duplicate_key_error(self):
        captured: list[dict[str, object]] = []

        class SchemaProvider:
            timeout = 10.0

            def generate(self, prompt, model, **kwargs):
                captured.append(kwargs)
                return GenerationResult(model, '{"summary":"a","summary":"b","steps":["s"],"risks":[],"test_targets":[]}', True)

        with self.assertRaisesRegex(EngineeringModelError, "^duplicate_json_key$"):
            LocalPythonEngineeringAdapter(SchemaProvider()).plan(task_input())
        self.assertEqual(len(captured), 1)
        rf = captured[0].get("response_format")
        self.assertIsInstance(rf, dict)
        self.assertEqual(rf["type"], "json_schema")
        self.assertEqual(rf["json_schema"]["name"], "engineering_plan")
        self.assertTrue(rf["json_schema"]["strict"])
        self.assertFalse(rf["json_schema"]["schema"]["additionalProperties"])


    def test_plan_enforces_save_plan_bounds_and_retries_oversized_fields(self):
        provider = FakeProvider(
            json.dumps({
                "summary": "Valid summary",
                "steps": [f"Step {i}" for i in range(9)],
                "risks": [],
                "test_targets": ["tests/test_example.py"],
            }),
            json.dumps({
                "summary": "Valid summary",
                "steps": ["Step 1"],
                "risks": [],
                "test_targets": ["t" * 201],
            }),
            json.dumps({
                "summary": "Valid summary",
                "steps": ["Inspect normalize", "Add regression test"],
                "risks": ["Preserve non-empty input handling"],
                "test_targets": ["tests/test_example.py"],
            }),
        )
        plan = LocalPythonEngineeringAdapter(provider, max_attempts=3).plan(task_input())
        self.assertEqual(len(provider.prompts), 3)
        self.assertIn("plan_list_invalid", provider.prompts[1])
        self.assertIn("plan_item_invalid", provider.prompts[2])
        self.assertLessEqual(len(plan.summary), 1000)
        self.assertLessEqual(len(plan.steps), 8)
        self.assertTrue(all(len(s) <= 500 for s in plan.steps))
        self.assertTrue(all(len(t) <= 200 for t in plan.test_targets))


if __name__ == "__main__":
    unittest.main()
