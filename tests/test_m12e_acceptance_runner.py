"""Focused tests for resumable M12-E real acceptance orchestration."""
from __future__ import annotations

import hashlib
import inspect
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from jarvis_core.windows_automation import WindowsAutomationError
from scripts import m12e_acceptance


class M12EAcceptanceCoordinatorTests(unittest.TestCase):
    def test_fixture_registration_is_fixed_and_source_digest_bound(self):
        registration = m12e_acceptance._windows_fixture_registration()
        expected_source = (
            Path(m12e_acceptance.__file__).resolve().parent.parent
            / "acceptance" / "windows" / "M12EAcceptanceFixture.ps1"
        ).resolve(strict=True)
        expected_arguments = (
            "-NoLogo", "-NoProfile", "-NonInteractive", "-STA",
            "-ExecutionPolicy", "RemoteSigned", "-File", str(expected_source),
        )
        self.assertEqual(registration["source"], expected_source)
        self.assertEqual(registration["executable"].parts[-4:], (
            "System32", "WindowsPowerShell", "v1.0", "powershell.exe",
        ))
        if m12e_acceptance.os.name == "nt":
            self.assertTrue(registration["executable"].is_absolute())
        self.assertEqual(registration["arguments"], expected_arguments)
        self.assertEqual(
            registration["source_sha256"],
            hashlib.sha256(expected_source.read_bytes()).hexdigest(),
        )
        binding = m12e_acceptance._fixture_scenario_binding(registration)
        self.assertEqual(binding["fixture_path"], str(expected_source))
        self.assertEqual(binding["arguments"], list(expected_arguments))
        self.assertEqual(binding["source_sha256"], registration["source_sha256"])

    def test_real_runner_binds_fixture_registration_without_user_executable_input(self):
        registration = {
            "executable": Path(r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"),
            "arguments": ("-NoLogo", "-NoProfile", "-File", r"C:\repo\fixture.ps1"),
            "source": Path(r"C:\repo\fixture.ps1"),
            "source_sha256": "a" * 64,
        }
        captured = {}

        def capture(_evidence, _handlers, **kwargs):
            captured.update(kwargs)
            return {"result": "PASS"}

        with (
            patch.object(m12e_acceptance, "_windows_fixture_registration",
                         return_value=registration),
            patch.object(m12e_acceptance, "run_scenarios", side_effect=capture),
        ):
            self.assertEqual(m12e_acceptance.run_real(
                "https://example.test", "https://example.test/start",
                Path("unused.json"),
            ), 0)
        bindings = captured["bindings"]
        self.assertEqual(
            bindings["windows_app"],
            m12e_acceptance._fixture_scenario_binding(registration),
        )
        self.assertEqual(bindings["chromium"], {
            "origin": "https://example.test",
            "url": "https://example.test/start",
        })
        self.assertNotIn("application_executable", inspect.signature(
            m12e_acceptance.run_real,
        ).parameters)

    def test_fixture_source_change_after_approval_binding_fails_before_launch(self):
        registration = m12e_acceptance._windows_fixture_registration()
        changed = dict(registration, source_sha256="f" * 64)
        with patch.object(m12e_acceptance, "_windows_fixture_registration",
                          return_value=registration):
            with self.assertRaisesRegex(
                RuntimeError, "^windows_app_fixture_binding_changed$",
            ):
                m12e_acceptance._verify_fixture_registration(changed)

    def test_counter_reader_uses_fixed_powershell_command_and_pid_only_input(self):
        registration = m12e_acceptance._windows_fixture_registration()
        completed = type("Completed", (), {
            "returncode": 0,
            "stdout": json.dumps({
                "window_count": 1, "button_count": 1, "counter_count": 1,
                "counter_text": "Invocation count: 0",
            }),
        })()
        with (
            patch.object(m12e_acceptance, "_verify_fixture_registration"),
            patch.object(m12e_acceptance, "_windows_fixture_registration",
                         return_value=registration),
            patch.object(m12e_acceptance.subprocess, "run", return_value=completed) as run,
        ):
            state = m12e_acceptance._read_fixture_ui_state(2468, registration)
        self.assertEqual(state["counter_text"], "Invocation count: 0")
        command = run.call_args.args[0]
        self.assertEqual(command[0], str(registration["executable"]))
        self.assertEqual(command[-2:], [
            "-Command", m12e_acceptance._FIXTURE_UIA_INSPECTION_SCRIPT,
        ])
        self.assertEqual(run.call_args.kwargs["input"], '{"pid":2468}')
        self.assertIs(run.call_args.kwargs["shell"], False)
        self.assertEqual(command[-1], m12e_acceptance._FIXTURE_UIA_INSPECTION_SCRIPT)
        self.assertNotIn("2468", m12e_acceptance._FIXTURE_UIA_INSPECTION_SCRIPT)

    def test_fixture_registration_is_revalidated_after_action_approval_before_dispatch(self):
        events = []

        class FakeAssistant:
            def preview_action(self, _actor, _workspace, _kind, _request):
                return {"id": "action-1", "sha256": "b" * 64}

            def approve_action(self, *_args):
                events.append("action-approved")

            def apply_action(self, _actor, _workspace, _action_id, _digest, dispatch):
                return dispatch("application", {
                    "application_id": "m12e-acceptance-fixture",
                    "operation": "launch",
                })

        class FakeDispatcher:
            def dispatch(self, *_args, **_kwargs):
                events.append("launch-dispatched")
                return {"process_id": 4321}

        def verify(action_kind, request):
            self.assertEqual(action_kind, "application")
            self.assertEqual(request["operation"], "launch")
            events.append("fixture-digest-rechecked")

        with patch("builtins.input", return_value=(
            "AUTHORIZE EXACT M12E ACTION " + "b" * 64
        )):
            result = m12e_acceptance._approve_and_apply(
                FakeAssistant(), FakeDispatcher(), "application",
                {"application_id": "m12e-acceptance-fixture", "operation": "launch"},
                before_dispatch=verify,
            )
        self.assertEqual(result["process_id"], 4321)
        self.assertEqual(events, [
            "action-approved", "fixture-digest-rechecked", "launch-dispatched",
        ])

    def test_legacy_arbitrary_application_argument_is_rejected(self):
        with patch("sys.argv", [
            "m12e_acceptance", "--mode", "real", "--origin", "https://example.test",
            "--url", "https://example.test", "--output", "out.json",
            "--application-executable", "anything.exe",
        ]):
            with self.assertRaises(SystemExit) as raised:
                m12e_acceptance.main()
        self.assertEqual(raised.exception.code, 2)

    def test_voice_preview_failure_reports_status_and_only_sanitized_error_token(self):
        with self.assertRaises(RuntimeError) as raised:
            m12e_acceptance._require_voice_action_preview(
                400, {
                    "error": "personal_assistant_request_rejected",
                    "detail": "must not enter the sanitized code",
                },
            )
        self.assertEqual(
            str(raised.exception),
            "voice_preview_http_400_personal_assistant_request_rejected",
        )
        self.assertEqual(
            m12e_acceptance._safe_error_code(raised.exception),
            "voice_preview_http_400_personal_assistant_request_rejected",
        )
        self.assertEqual(
            m12e_acceptance._voice_preview_failure_code(
                502, {"error": "raw body contains private data"},
            ),
            "voice_preview_http_502_unclassified",
        )

    def test_voice_confirmation_failure_reports_status_and_sanitized_classification(self):
        with self.assertRaises(RuntimeError) as raised:
            m12e_acceptance._require_voice_confirmation(
                409, {
                    "error": "voice_confirmation_or_action_rejected",
                    "detail": "must not enter the sanitized code",
                },
            )
        self.assertEqual(
            str(raised.exception),
            "voice_confirmation_http_409_voice_confirmation_or_action_rejected",
        )
        self.assertEqual(
            m12e_acceptance._safe_error_code(raised.exception),
            "voice_confirmation_http_409_voice_confirmation_or_action_rejected",
        )
        self.assertEqual(
            m12e_acceptance._voice_confirmation_failure_code(
                504, {"error": "raw body contains private data"},
            ),
            "voice_confirmation_http_504_unclassified",
        )

    def test_fixture_ui_invocation_verifies_counter_then_gracefully_closes_owned_child(self):
        registration = m12e_acceptance._windows_fixture_registration()
        ui_states = iter((
            {"window_count": 1, "button_count": 1, "counter_count": 1,
             "counter_text": "Invocation count: 0"},
            {"window_count": 1, "button_count": 1, "counter_count": 1,
             "counter_text": "Invocation count: 1"},
        ))
        dispatched = []
        inspected_pids = []

        class FakeApps:
            seen_grants = None

            def __init__(self, grants):
                self.__class__.seen_grants = grants
                self.grants = grants
                self._statuses = iter(("running", "running", "stopped", "stopped"))

            def status(self, _app_id, _pid):
                return next(self._statuses)

        def approve(_assistant, _dispatcher, kind, request, **_kwargs):
            dispatched.append((kind, request))
            if kind == "application" and request["operation"] == "launch":
                _kwargs["before_dispatch"]("application", request)
                return {"process_id": 4321}
            if kind == "ui":
                return {"result": {"ok": True}}
            if kind == "application" and request["operation"] == "close":
                return {"close_requested": True}
            raise AssertionError((kind, request))

        with (
            patch.object(m12e_acceptance, "_verify_fixture_registration"),
            patch.object(m12e_acceptance, "_read_fixture_ui_state",
                         side_effect=lambda pid, _registration: (
                             inspected_pids.append(pid) or next(ui_states)
                         )),
            patch.object(m12e_acceptance, "WindowsApplicationAdapter", side_effect=FakeApps),
            patch.object(m12e_acceptance, "WindowsUIAutomationAdapter", return_value=object()),
            patch.object(m12e_acceptance, "PersonalActionDispatcher", return_value=object()),
            patch.object(m12e_acceptance, "_approve_and_apply", side_effect=approve),
            patch("builtins.input", side_effect=AssertionError("fixture flow must not prompt for target/operation")),
        ):
            outcome = m12e_acceptance._run_windows_app(registration)

        self.assertEqual(outcome["result"], "PASS")
        self.assertEqual(outcome["counter_before"], "Invocation count: 0")
        self.assertEqual(outcome["counter_after"], "Invocation count: 1")
        self.assertEqual(outcome["automation_id"], "JarvisM12EInvokeButton")
        self.assertTrue(outcome["close_requested"])
        self.assertEqual(inspected_pids, [4321, 4321])
        self.assertEqual([item[1]["operation"] for item in dispatched], [
            "launch", "invoke", "close",
        ])
        grant = FakeApps.seen_grants["m12e-acceptance-fixture"]
        self.assertEqual(grant.executable, registration["executable"])
        self.assertEqual(grant.arguments, registration["arguments"])

    def test_counter_mismatch_fails_and_still_requests_graceful_close(self):
        registration = m12e_acceptance._windows_fixture_registration()
        states = iter((
            {"window_count": 1, "button_count": 1, "counter_count": 1,
             "counter_text": "Invocation count: 0"},
            {"window_count": 1, "button_count": 1, "counter_count": 1,
             "counter_text": "Invocation count: 2"},
        ))
        dispatched = []

        class FakeApps:
            def __init__(self, _grants):
                self._statuses = iter(("running", "running", "stopped", "stopped"))

            def status(self, _app_id, _pid):
                return next(self._statuses)

        def approve(_assistant, _dispatcher, kind, request, **_kwargs):
            dispatched.append((kind, request))
            if kind == "application" and request["operation"] == "launch":
                return {"process_id": 4322}
            if kind == "application" and request["operation"] == "close":
                return {"close_requested": True}
            return {"result": {"ok": True}}

        with (
            patch.object(m12e_acceptance, "_verify_fixture_registration"),
            patch.object(m12e_acceptance, "_read_fixture_ui_state",
                         side_effect=lambda _pid, _registration: next(states)),
            patch.object(m12e_acceptance, "WindowsApplicationAdapter", side_effect=FakeApps),
            patch.object(m12e_acceptance, "WindowsUIAutomationAdapter", return_value=object()),
            patch.object(m12e_acceptance, "PersonalActionDispatcher", return_value=object()),
            patch.object(m12e_acceptance, "_approve_and_apply", side_effect=approve),
        ):
            with self.assertRaisesRegex(
                RuntimeError, "^windows_app_ui_windows_app_counter_not_incremented$",
            ):
                m12e_acceptance._run_windows_app(registration)
        self.assertEqual([request["operation"] for _, request in dispatched], [
            "launch", "invoke", "close",
        ])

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
                "windows_app": {"fixture_source_sha256": "1" * 64},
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
                "windows_app": {"fixture_source_sha256": "2" * 64},
            }
            resumed = m12e_acceptance.run_scenarios(
                evidence, make_handlers(True),
                resource_admission=lambda _name: {"admitted": True},
                approval_callback=lambda name, digest: approvals.append((name, digest)) or True,
                bindings=second_bindings,
            )
            self.assertEqual(resumed["result"], "PASS")
            self.assertNotIn("chromium", calls)
            self.assertEqual(resumed["scenarios"]["chromium"]["result"], "PASS")
            self.assertEqual(
                resumed["scenarios"]["chromium"]["approval_sha256"],
                first["scenarios"]["chromium"]["approval_sha256"],
            )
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
            registration = m12e_acceptance._windows_fixture_registration()
            registration["source"] = Path(temporary) / "fixture.ps1"
            registration["source"].write_text("fixture", encoding="utf-8")
            registration["source_sha256"] = hashlib.sha256(
                registration["source"].read_bytes(),
            ).hexdigest()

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
                patch.object(m12e_acceptance, "_verify_fixture_registration"),
                patch.object(m12e_acceptance, "WindowsApplicationAdapter", return_value=exited_apps),
                patch.object(m12e_acceptance, "WindowsUIAutomationAdapter", return_value=object()),
                patch.object(m12e_acceptance, "PersonalActionDispatcher", return_value=object()),
                patch.object(m12e_acceptance, "_approve_and_apply", side_effect=approve_stub),
                patch("builtins.input", side_effect=AssertionError("input should not be prompted")),
            ):
                with self.assertRaisesRegex(RuntimeError, r"^windows_app_launch_process_exited$"):
                    m12e_acceptance._run_windows_app(registration)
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
                patch.object(m12e_acceptance, "_verify_fixture_registration"),
                patch.object(m12e_acceptance, "_read_fixture_ui_state", return_value={
                    "window_count": 1, "button_count": 1, "counter_count": 1,
                    "counter_text": "Invocation count: 0",
                }),
                patch.object(m12e_acceptance, "WindowsApplicationAdapter", return_value=running_apps),
                patch.object(m12e_acceptance, "WindowsUIAutomationAdapter", return_value=object()),
                patch.object(m12e_acceptance, "PersonalActionDispatcher", return_value=object()),
                patch.object(m12e_acceptance, "_approve_and_apply", side_effect=approve_ui_and_close_fail),
                patch("builtins.input", side_effect=AssertionError("fixture flow must not prompt")),
            ):
                with self.assertRaisesRegex(RuntimeError, r"^windows_app_ui_ui_automation_failed$"):
                    m12e_acceptance._run_windows_app(registration)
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
                patch.object(m12e_acceptance, "_verify_fixture_registration"),
                patch.object(m12e_acceptance, "_read_fixture_ui_state", side_effect=[
                    {"window_count": 1, "button_count": 1, "counter_count": 1,
                     "counter_text": "Invocation count: 0"},
                    {"window_count": 1, "button_count": 1, "counter_count": 1,
                     "counter_text": "Invocation count: 1"},
                ]),
                patch.object(m12e_acceptance, "WindowsApplicationAdapter", return_value=exited_after_ui),
                patch.object(m12e_acceptance, "WindowsUIAutomationAdapter", return_value=object()),
                patch.object(m12e_acceptance, "PersonalActionDispatcher", return_value=object()),
                patch.object(m12e_acceptance, "_approve_and_apply", side_effect=approve_ui_ok),
                patch("builtins.input", side_effect=AssertionError("fixture flow must not prompt")),
            ):
                with self.assertRaisesRegex(RuntimeError, r"^windows_app_close_process_already_exited$"):
                    m12e_acceptance._run_windows_app(registration)
            self.assertEqual([op["operation"] for _, op in dispatched], ["launch", "invoke"])


if __name__ == "__main__":
    unittest.main()
