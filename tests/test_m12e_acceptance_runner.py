"""Focused tests for resumable M12-E real acceptance orchestration."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from jarvis_core.windows_automation import WindowsAutomationError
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

    def test_resume_replaces_failed_binding_with_fresh_approval_and_preserves_history(self):
        with tempfile.TemporaryDirectory() as temporary:
            evidence = Path(temporary) / "real.json"
            calls: list[str] = []
            approvals: list[tuple[str, str]] = []

            def make_handlers(win_should_pass: bool):
                def win_handler():
                    calls.append("windows_app")
                    if not win_should_pass:
                        raise RuntimeError("windows_app_launch_process_exited")
                    return {"result": "PASS", "close_requested": True}

                return {
                    "chromium": lambda: calls.append("chromium") or {"result": "PASS"},
                    "windows_app": win_handler,
                    "approved_folder": lambda: calls.append("approved_folder") or {"result": "PASS"},
                    "native_reminder": lambda: calls.append("native_reminder") or {"result": "PASS"},
                    "voice_confirmation": lambda: calls.append("voice_confirmation") or {"result": "PASS"},
                }

            first_bindings = {
                "chromium": {"origin": "https://one.example", "url": "https://one.example"},
                "windows_app": {"executable": r"C:\Windows\System32\notepad.exe"},
            }
            first = m12e_acceptance.run_scenarios(
                evidence, make_handlers(False),
                resource_admission=lambda _name: {"admitted": True},
                approval_callback=lambda name, digest: approvals.append((name, digest)) or True,
                bindings=first_bindings,
            )
            self.assertEqual(first["result"], "FAIL")
            self.assertEqual(calls, ["chromium", "windows_app"])
            old_digest = first["scenarios"]["windows_app"]["approval_sha256"]

            calls.clear()
            approvals.clear()
            second_bindings = {
                "chromium": {"origin": "https://one.example", "url": "https://one.example"},
                "windows_app": {"executable": r"C:\Windows\System32\direct.exe"},
            }
            resumed = m12e_acceptance.run_scenarios(
                evidence, make_handlers(True),
                resource_admission=lambda _name: {"admitted": True},
                approval_callback=lambda name, digest: approvals.append((name, digest)) or True,
                bindings=second_bindings,
            )
            self.assertEqual(resumed["result"], "PASS")
            self.assertNotIn("chromium", calls)
            self.assertEqual(calls[0], "windows_app")
            win_state = resumed["scenarios"]["windows_app"]
            self.assertEqual(win_state["result"], "PASS")
            self.assertNotEqual(win_state["approval_sha256"], old_digest)
            self.assertIn(("windows_app", win_state["approval_sha256"]), approvals)
            self.assertEqual(len(win_state["prior_attempts"]), 1)
            self.assertEqual(win_state["prior_attempts"][0]["approval_sha256"], old_digest)
            self.assertEqual(win_state["prior_attempts"][0]["failure_code"], "windows_app_launch_process_exited")
            self.assertEqual(win_state["prior_attempts"][0]["result"], "FAIL")

    def test_windows_app_lifecycle_distinguishes_stages_preserves_primary_error_and_skips_dead_close(self):
        with tempfile.TemporaryDirectory() as temporary:
            exe = Path(temporary) / "fixture.exe"
            exe.write_bytes(b"fixture")

            class FakeApps:
                def __init__(self, statuses, close_behavior):
                    self._statuses = list(statuses)
                    self._close_behavior = close_behavior
                    self.close_calls = 0

                def status(self, _app_id, _pid):
                    if len(self._statuses) > 1:
                        return self._statuses.pop(0)
                    return self._statuses[0]

            # 1. Process already exited right after launch -> launch failure, no close prompt.
            exited_apps = FakeApps(["stopped", "stopped"], lambda: {"close_requested": False})
            dispatched: list[tuple[str, dict]] = []

            def approve_stub(_assistant, _dispatcher, kind, req, **_kw):
                dispatched.append((kind, req))
                if kind == "application" and req["operation"] == "launch":
                    return {"operation": "launch", "process_id": 1234}
                raise AssertionError(f"unexpected action {kind} {req}")

            with (
                patch.object(m12e_acceptance, "WindowsApplicationAdapter", return_value=exited_apps),
                patch.object(m12e_acceptance, "WindowsUIAutomationAdapter", return_value=object()),
                patch.object(m12e_acceptance, "PersonalActionDispatcher", return_value=object()),
                patch.object(m12e_acceptance, "_approve_and_apply", side_effect=approve_stub),
                patch("builtins.input", side_effect=AssertionError("input should not be prompted")),
            ):
                with self.assertRaisesRegex(RuntimeError, r"^windows_app_launch_process_exited$"):
                    m12e_acceptance._run_windows_app(str(exe))
            self.assertEqual([op["operation"] for _, op in dispatched], ["launch"])

            # 2. UI fails while running AND cleanup close also fails -> original UI error preserved.
            running_apps = FakeApps(["running", "running"], None)
            dispatched.clear()

            def approve_ui_and_close_fail(_assistant, _dispatcher, kind, req, **_kw):
                dispatched.append((kind, req))
                if kind == "application" and req["operation"] == "launch":
                    return {"operation": "launch", "process_id": 1234}
                if kind == "ui":
                    raise WindowsAutomationError("ui_automation_failed")
                if kind == "application" and req["operation"] == "close":
                    raise WindowsAutomationError("application_close_failed")
                raise AssertionError(f"unexpected {kind}")

            with (
                patch.object(m12e_acceptance, "WindowsApplicationAdapter", return_value=running_apps),
                patch.object(m12e_acceptance, "WindowsUIAutomationAdapter", return_value=object()),
                patch.object(m12e_acceptance, "PersonalActionDispatcher", return_value=object()),
                patch.object(m12e_acceptance, "_approve_and_apply", side_effect=approve_ui_and_close_fail),
                patch("builtins.input", side_effect=["Btn1", "invoke"]),
            ):
                with self.assertRaisesRegex(RuntimeError, r"^windows_app_ui_ui_automation_failed$"):
                    m12e_acceptance._run_windows_app(str(exe))
            self.assertEqual([op["operation"] for _, op in dispatched], ["launch", "invoke", "close"])

            # 3. UI succeeds, process exits before close -> skip close prompt, fail closed (never close_requested=True).
            exited_after_ui = FakeApps(["running", "stopped"], None)
            dispatched.clear()

            def approve_ui_ok(_assistant, _dispatcher, kind, req, **_kw):
                dispatched.append((kind, req))
                if kind == "application" and req["operation"] == "launch":
                    return {"operation": "launch", "process_id": 1234}
                if kind == "ui":
                    return {"operation": "invoke", "result": {"ok": True}}
                raise AssertionError("close should not be prompted for an exited process")

            with (
                patch.object(m12e_acceptance, "WindowsApplicationAdapter", return_value=exited_after_ui),
                patch.object(m12e_acceptance, "WindowsUIAutomationAdapter", return_value=object()),
                patch.object(m12e_acceptance, "PersonalActionDispatcher", return_value=object()),
                patch.object(m12e_acceptance, "_approve_and_apply", side_effect=approve_ui_ok),
                patch("builtins.input", side_effect=["Btn1", "invoke"]),
            ):
                with self.assertRaisesRegex(RuntimeError, r"^windows_app_close_process_already_exited$"):
                    m12e_acceptance._run_windows_app(str(exe))
            self.assertEqual([op["operation"] for _, op in dispatched], ["launch", "invoke"])


if __name__ == "__main__":
    unittest.main()
