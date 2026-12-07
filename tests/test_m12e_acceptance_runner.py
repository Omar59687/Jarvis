"""Focused tests for resumable M12-E real acceptance orchestration."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from scripts import m12e_acceptance


class M12EAcceptanceCoordinatorTests(unittest.TestCase):
    def test_runs_sequentially_records_evidence_and_skips_success_on_resume(self):
        with tempfile.TemporaryDirectory() as temporary:
            evidence = Path(temporary) / "real.json"
            order: list[str] = []

            def handler(name):
                def run():
                    order.append(name)
                    return {"result": "PASS", "evidence": f"{name}-evidence"}
                return run

            admission_calls: list[str] = []
            approval_calls: list[str] = []

            def admit(name):
                admission_calls.append(name)
                return {"admitted": True, "free_memory_bytes": 4 * 1024**3}

            def approve(name, digest):
                approval_calls.append(name)
                return True

            scenarios = {
                name: handler(name)
                for name in m12e_acceptance.REAL_SCENARIOS
            }
            first = m12e_acceptance.run_scenarios(
                evidence, scenarios, resource_admission=admit,
                approval_callback=approve,
            )
            self.assertEqual(first["result"], "PASS")
            self.assertEqual(order, list(m12e_acceptance.REAL_SCENARIOS))
            self.assertEqual(admission_calls, list(m12e_acceptance.REAL_SCENARIOS))
            self.assertEqual(approval_calls, list(m12e_acceptance.REAL_SCENARIOS))

            order.clear()
            admission_calls.clear()
            approval_calls.clear()
            resumed = m12e_acceptance.run_scenarios(
                evidence, scenarios, resource_admission=admit,
                approval_callback=approve,
            )
            self.assertEqual(resumed["result"], "PASS")
            self.assertEqual(order, [])
            self.assertEqual(admission_calls, [])
            self.assertEqual(approval_calls, [])
            saved = json.loads(evidence.read_text(encoding="utf-8"))
            self.assertTrue(all(
                saved["scenarios"][name]["result"] == "PASS"
                for name in m12e_acceptance.REAL_SCENARIOS
            ))

    def test_resource_denial_stops_before_approval_and_later_scenarios(self):
        with tempfile.TemporaryDirectory() as temporary:
            order: list[str] = []
            approvals: list[str] = []
            calls = 0

            def admit(_name):
                nonlocal calls
                calls += 1
                return {"admitted": calls != 1, "reason": "insufficient_memory"}

            report = m12e_acceptance.run_scenarios(
                Path(temporary) / "real.json",
                {name: lambda name=name: order.append(name) or {"result": "PASS"}
                 for name in m12e_acceptance.REAL_SCENARIOS},
                resource_admission=admit,
                approval_callback=lambda name, digest: approvals.append(name) or True,
            )
            self.assertEqual(report["result"], "BLOCKED")
            self.assertEqual(order, [])
            self.assertEqual(approvals, [])
            self.assertEqual(report["blocked_scenario"], m12e_acceptance.REAL_SCENARIOS[0])

    def test_nonexact_scenario_approval_does_not_run_action(self):
        with tempfile.TemporaryDirectory() as temporary:
            order: list[str] = []
            report = m12e_acceptance.run_scenarios(
                Path(temporary) / "real.json",
                {name: lambda name=name: order.append(name) or {"result": "PASS"}
                 for name in m12e_acceptance.REAL_SCENARIOS},
                resource_admission=lambda _name: {"admitted": True},
                approval_callback=lambda _name, _digest: False,
            )
            self.assertEqual(report["result"], "DECLINED")
            self.assertEqual(order, [])

    def test_resume_rejects_changed_scenario_binding(self):
        with tempfile.TemporaryDirectory() as temporary:
            evidence = Path(temporary) / "real.json"
            handlers = {
                name: (lambda: {"result": "PASS"})
                for name in m12e_acceptance.REAL_SCENARIOS
            }
            m12e_acceptance.run_scenarios(
                evidence, handlers,
                resource_admission=lambda _name: {"admitted": True},
                approval_callback=lambda _name, _digest: True,
                bindings={"chromium": {"origin": "https://one.example"}},
            )
            with self.assertRaisesRegex(RuntimeError, "acceptance_resume_scope_mismatch"):
                m12e_acceptance.run_scenarios(
                    evidence, handlers,
                    resource_admission=lambda _name: {"admitted": True},
                    approval_callback=lambda _name, _digest: True,
                    bindings={"chromium": {"origin": "https://two.example"}},
                )

    def test_incomplete_scenario_is_retried_after_successful_scenarios_are_skipped(self):
        with tempfile.TemporaryDirectory() as temporary:
            evidence = Path(temporary) / "real.json"
            calls: list[str] = []

            def first_pass():
                calls.append("first")
                return {"result": "PASS"}

            def incomplete():
                calls.append("incomplete")
                raise RuntimeError("owner_setup_incomplete")

            handlers = {
                name: first_pass if name == m12e_acceptance.REAL_SCENARIOS[0]
                else incomplete if name == m12e_acceptance.REAL_SCENARIOS[1]
                else (lambda: {"result": "PASS"})
                for name in m12e_acceptance.REAL_SCENARIOS
            }
            kwargs = {
                "resource_admission": lambda _name: {"admitted": True},
                "approval_callback": lambda _name, _digest: True,
            }
            first = m12e_acceptance.run_scenarios(evidence, handlers, **kwargs)
            self.assertEqual(first["result"], "FAIL")
            self.assertEqual(calls, ["first", "incomplete"])

            calls.clear()
            resumed = m12e_acceptance.run_scenarios(evidence, handlers, **kwargs)
            self.assertEqual(resumed["result"], "FAIL")
            self.assertEqual(calls, ["incomplete"])


if __name__ == "__main__":
    unittest.main()
