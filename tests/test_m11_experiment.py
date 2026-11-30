from __future__ import annotations

import threading
import json
import unittest

from eval.m11_experiment import (
    AgentBudget,
    BUDGET,
    CompactDiagnosticDecision,
    LogicalAgentDispatcher,
    activate_skills,
)
from jarvis_core.diagnostic_evidence import DiagnosticEvidenceSelector
from jarvis_core.context_intelligence import ContextCandidate, ContextIntelligenceEngine
from jarvis_core.intelligence_router import TaskCategory
from jarvis_core.model_provider import GenerationResult


def selection_and_bundle():
    selection = DiagnosticEvidenceSelector().select(
        repository_id=1, run_id=2, run_revision="a" * 40,
        logs=[{"path": "test.log", "content":
               "FAIL: test_deadline\nAssertionError: 2 != 1", "truncated": False}],
        source_files=[{"filename": "src/retry.py", "head_sha": "b" * 40,
            "patch": "\n".join(["@@ -1,2 +1,2 @@", "-    if timeout > remaining:",
                               "+    if timeout >= remaining:", "        break"])}],
        query="diagnose retry timeout comparison",
    )
    candidates = [ContextCandidate(
        item_id=c.component_id, source_type=c.component_type, workspace_id="w",
        content=c.content, relative_path=c.source_path, start_line=c.start_line,
        end_line=c.end_line, source_sha256=c.content_sha256,
        source_namespace="github", source_revision=c.source_revision,
        source_identifier=c.source_identifier,
    ) for c in selection.components]
    bundle = ContextIntelligenceEngine(max_chars=5_500).assemble(
        workspace_id="w", query="diagnose retry timeout comparison",
        category=TaskCategory.PYTHON_DEBUGGING, candidates=candidates,
    )
    return selection, bundle


class M11ExperimentTests(unittest.TestCase):
    def test_curated_skills_activate_progressively_and_verify_integrity(self):
        skills = activate_skills("Diagnose this workflow failure using source evidence")
        self.assertEqual({skill.name for skill in skills},
                         {"systematic-debugging", "source-grounded-engineering"})
        self.assertTrue(all(len(skill.instructions) <= 2_500 for skill in skills))
        self.assertFalse(any(skill.reference for skill in skills))
        with self.assertRaises(ValueError):
            activate_skills("debug failure", root="eval/skills/does-not-exist")

    def test_compact_decision_maps_ordinal_not_internal_finding_ids(self):
        selection, bundle = selection_and_bundle()
        decision = CompactDiagnosticDecision(selection, bundle)
        self.assertNotIn(selection.findings[0].finding_id, decision.prompt("diagnose failure"))
        selected = decision.parse('{"candidate_index":0,"explanation":"guard changes equality behavior"}')
        self.assertEqual(selected, 0)
        self.assertNotIn("deployment succeeded", decision.render(0))
        self.assertIn("Supported causal hypothesis", decision.render(0))
        self.assertIn("diagnostic_candidate_unissued",
                      decision.validate('{"candidate_index":9,"explanation":"x"}'))

    def test_b_output_contract_and_repair_feedback_match_strict_validator(self):
        selection, bundle = selection_and_bundle()
        decision = CompactDiagnosticDecision(selection, bundle)
        prompt = decision.prompt("diagnose failure", include_evidence=False,
                                 include_output_contract=True)
        self.assertIn("at most 500 characters", prompt)
        self.assertIn("candidate_index must be null or an integer from 0 through 0", prompt)
        self.assertIn("exactly two fields", prompt)
        self.assertIn("do not introduce an unissued cause", prompt)
        self.assertNotIn(
            "at most 500 characters",
            decision.prompt("diagnose failure", include_evidence=False),
        )

        too_long = json.dumps({"candidate_index": 0, "explanation": "x" * 501})
        code, message = decision.feedback(too_long, precise=True)[0]
        self.assertEqual(code, "diagnostic_schema_invalid")
        self.assertIn("501 characters", message)
        self.assertIn("maximum is 500", message)

        wrong_type = json.dumps({"candidate_index": 0, "explanation": None})
        code, message = decision.feedback(wrong_type, precise=True)[0]
        self.assertEqual(code, "diagnostic_schema_invalid")
        self.assertIn('"explanation" must be a string', message)

        bad_index = json.dumps({"candidate_index": 7, "explanation": "short"})
        code, message = decision.feedback(bad_index, precise=True)[0]
        self.assertEqual(code, "diagnostic_candidate_unissued")
        self.assertIn("0 through 0", message)

        empty_selection = DiagnosticEvidenceSelector().select(
            repository_id=1, run_id=5, run_revision="e" * 40, logs=[],
        )
        empty_bundle = ContextIntelligenceEngine(max_chars=5_500).assemble(
            workspace_id="w", query="diagnose failure",
            category=TaskCategory.PYTHON_DEBUGGING, candidates=[],
        )
        empty = CompactDiagnosticDecision(empty_selection, empty_bundle)
        self.assertIn("candidate_index must be null", empty.output_contract())
        abstention = '{"candidate_index":null,"explanation":"No issued cause is supported."}'
        self.assertEqual(empty.validate(abstention), ())
        self.assertIsNone(empty.parse(abstention))
        code, message = empty.feedback(
            '{"candidate_index":0,"explanation":"not issued"}', precise=True
        )[0]
        self.assertEqual(code, "diagnostic_candidate_unissued")
        self.assertIn("must be null", message)
        self.assertIn("0 to -1", empty.feedback(
            '{"candidate_index":0,"explanation":"not issued"}'
        )[0][1])

    def test_logical_agents_are_sequential_bounded_and_fail_closed(self):
        selection, bundle = selection_and_bundle()

        class Provider:
            timeout = 5.0

            def __init__(self):
                self.calls = []

            def generate(self, prompt, model, **kwargs):
                self.calls.append((prompt, model, kwargs))
                role = kwargs["system_prompt"]
                index = None if "source_analyst" in role else 0
                return GenerationResult(model, json.dumps({
                    "candidate_index": index, "observations": [],
                    "concerns": [], "abstain": False,
                }), True)

        provider = Provider()
        dispatcher = LogicalAgentDispatcher(provider, "qwen-test", budget=AgentBudget())
        result = dispatcher.run(selection, bundle, "Diagnose retry failure",
                                admit_call=lambda: True)
        self.assertLessEqual(result.calls, BUDGET.max_calls)
        self.assertEqual(len(provider.calls), result.calls)
        self.assertTrue(result.roles)
        self.assertEqual(len({call[1] for call in provider.calls}), 1)
        blocked = LogicalAgentDispatcher(provider, "qwen-test").run(
            selection, bundle, "Diagnose retry failure", cancelled=threading.Event(),
        )
        self.assertIsNone(blocked.candidate_index)
        self.assertTrue(blocked.abstained)

    def test_logical_agent_rejects_unissued_candidate_ordinal(self):
        selection, bundle = selection_and_bundle()

        class BadProvider:
            timeout = 5.0

            def generate(self, prompt, model, **kwargs):
                return GenerationResult(model, '{"candidate_index":999,"observations":[],"concerns":[],"abstain":false}', True)

        result = LogicalAgentDispatcher(BadProvider(), "qwen-test").run(
            selection, bundle, "Diagnose retry failure", admit_call=lambda: True,
        )
        self.assertTrue(result.abstained)
        self.assertIsNone(result.candidate_index)
        self.assertIn("agent_output_invalid", result.issue_codes)


if __name__ == "__main__":
    unittest.main()
