"""Owner-gated, resumable M12-E real platform acceptance scenarios.

This command is invoked only by the explicit PowerShell real mode. It never
uses a user browser profile, follows a cross-origin redirect, or persists
captured page text/audio/credentials in evidence output. Scenarios run
sequentially and each successful scenario is durable resume state.
"""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
import threading
import time
from typing import Callable
import wave

from jarvis_core.m12d_intelligence import M12DIntelligenceService
from jarvis_core.personal_assistant import PersonalAssistantService
from jarvis_core.personal_browser import PlaywrightBrowserAdapter
from jarvis_core.personal_files import ApprovedFolderMutationAdapter
from jarvis_core.storage import Database, WorkspaceKind
from jarvis_core.windows_automation import (
    ApplicationGrant, PersonalActionDispatcher, WindowsApplicationAdapter,
    WindowsUIAutomationAdapter,
)
from jarvis_core.windows_notifications import WindowsReminderNotifier


REAL_SCENARIOS = (
    "chromium",
    "windows_app",
    "approved_folder",
    "native_reminder",
    "voice_confirmation",
)
PRINCIPAL = "m12e-owner"
WORKSPACE = "m12e-acceptance"
SCENARIO_CONFIRMATION_PREFIX = "AUTHORIZE EXACT M12E SCENARIO"
ACTION_CONFIRMATION_PREFIX = "AUTHORIZE EXACT M12E ACTION"


def _write_evidence(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=True, sort_keys=True, indent=2) + "\n",
                    encoding="utf-8")


def _default_admission(_scenario: str) -> dict[str, object]:
    """Require a known Windows memory reading and at least 1.5 GiB available."""
    if os.name != "nt":
        return {"admitted": False, "reason": "windows_only"}

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(status)
    if not ctypes.WinDLL("kernel32", use_last_error=True).GlobalMemoryStatusEx(
        ctypes.byref(status)
    ):
        return {"admitted": False, "reason": "resource_status_unavailable"}
    available = int(status.ullAvailPhys)
    required = 1536 * 1024**2
    return {
        "admitted": available >= required,
        "available_memory_bytes": available,
        "required_memory_bytes": required,
        "reason": None if available >= required else "insufficient_memory",
    }


def _safe_error_code(error: Exception) -> str:
    detail = str(error)
    return detail if re.fullmatch(r"[a-zA-Z0-9_]{1,80}", detail) else type(error).__name__


def _stage_failure(stage: str, error: Exception) -> RuntimeError:
    code = _safe_error_code(error)
    if code.startswith(f"{stage}_"):
        return RuntimeError(code[:80])
    return RuntimeError(f"{stage}_{code}"[:80])


def _scenario_digest(name: str, binding: object = None) -> str:
    return hashlib.sha256(
        json.dumps(
            {"scope": f"M12-E:{name}:isolated-real-acceptance-v1", "binding": binding},
            sort_keys=True, ensure_ascii=True, separators=(",", ":"),
        ).encode("ascii")
    ).hexdigest()


def run_scenarios(
    evidence_path: Path,
    scenarios: dict[str, Callable[[], dict[str, object]]],
    *,
    resource_admission: Callable[[str], dict[str, object]] = _default_admission,
    approval_callback: Callable[[str, str], bool] | None = None,
    bindings: dict[str, object] | None = None,
) -> dict[str, object]:
    """Run each real scenario in order, recording evidence after every outcome."""
    if tuple(scenarios) != REAL_SCENARIOS:
        raise ValueError("real acceptance scenarios must use the approved order")
    approval_callback = approval_callback or _prompt_scenario_approval
    bindings = bindings or {}
    if evidence_path.is_file():
        try:
            report = json.loads(evidence_path.read_text(encoding="utf-8-sig"))
            if report.get("milestone") != "M12-E" or report.get("mode") != "real":
                raise ValueError
            states = report.get("scenarios")
            if not isinstance(states, dict):
                raise ValueError
        except (OSError, ValueError, TypeError):
            raise RuntimeError("acceptance_resume_evidence_invalid") from None
    else:
        report = {
            "milestone": "M12-E", "mode": "real", "started_at_utc": datetime.now(
                timezone.utc
            ).isoformat(),
        }
        states = {}
    report["scenarios"] = states
    report["real_actions_performed"] = any(
        state.get("real_actions_performed") is True
        for state in states.values() if isinstance(state, dict)
    )
    for name, handler in scenarios.items():
        digest = _scenario_digest(name, bindings.get(name))
        previous = states.get(name)
        prior_attempts: list[dict[str, object]] = []
        if isinstance(previous, dict):
            existing_history = previous.get("prior_attempts")
            if isinstance(existing_history, list):
                prior_attempts.extend(item for item in existing_history if isinstance(item, dict))
            if previous.get("result") == "PASS":
                if previous.get("approval_sha256") not in (None, digest):
                    raise RuntimeError("acceptance_resume_scope_mismatch")
                continue
            if previous.get("approval_sha256") not in (None, digest):
                if previous.get("result") != "FAIL":
                    raise RuntimeError("acceptance_resume_scope_mismatch")
                archived = {k: v for k, v in previous.items() if k != "prior_attempts"}
                archived["replaced_at_utc"] = datetime.now(timezone.utc).isoformat()
                prior_attempts.append(archived)
        history_fields = {"prior_attempts": prior_attempts} if prior_attempts else {}
        admission = resource_admission(name)
        if not isinstance(admission, dict) or admission.get("admitted") is not True:
            states[name] = {"result": "BLOCKED", "resource_admission": admission, **history_fields}
            report.update(result="BLOCKED", blocked_scenario=name)
            _write_evidence(evidence_path, report)
            return report
        if approval_callback(name, digest) is not True:
            states[name] = {"result": "DECLINED", "resource_admission": admission, **history_fields}
            report.update(result="DECLINED", declined_scenario=name)
            _write_evidence(evidence_path, report)
            return report
        states[name] = {
            "result": "RUNNING", "resource_admission": admission,
            "approval_sha256": digest, **history_fields,
        }
        _write_evidence(evidence_path, report)
        try:
            outcome = handler()
            if not isinstance(outcome, dict) or outcome.get("result") != "PASS":
                raise RuntimeError("scenario_did_not_pass")
            states[name] = {
                **states[name], **outcome, "result": "PASS",
                "completed_at_utc": datetime.now(timezone.utc).isoformat(),
            }
        except Exception as error:
            safe_code = _safe_error_code(error)
            print(f"Scenario {name} failed closed ({safe_code}).", file=sys.stderr)
            states[name] = {
                **states[name], "result": "FAIL",
                "failure_code": safe_code,
            }
            report.update(result="FAIL", failed_scenario=name)
            _write_evidence(evidence_path, report)
            return report
        report["real_actions_performed"] = True
        _write_evidence(evidence_path, report)
    report.update(
        result="PASS", completed_at_utc=datetime.now(timezone.utc).isoformat(),
        outstanding_capabilities=["multi_step_workflow_execution_is_simulation_only"],
    )
    _write_evidence(evidence_path, report)
    return report


def _prompt_scenario_approval(name: str, digest: str) -> bool:
    expected = f"{SCENARIO_CONFIRMATION_PREFIX} {name} {digest}"
    return input(f"Review scenario {name}; type exactly `{expected}` to proceed: ") == expected


def _temporary_services(directory: Path, *, approved_root: Path | None = None):
    db = Database(directory / "acceptance.sqlite3")
    db.initialize()
    db.create_workspace("M12-E isolated acceptance", WorkspaceKind.PERSONAL, PRINCIPAL, WORKSPACE)
    root_id = None
    if approved_root is not None:
        root_id = db.register_approved_root(PRINCIPAL, WORKSPACE, approved_root).id
    assistant = PersonalAssistantService(db)
    return db, assistant, root_id


def _approve_and_apply(assistant, dispatcher, kind, request, *, actor_id=PRINCIPAL,
                       workspace_id=WORKSPACE):
    assistant_action = assistant.preview_action(actor_id, workspace_id, kind, request)
    print("Action preview digest:", assistant_action["sha256"])
    print("Action summary:", json.dumps(request, ensure_ascii=True, sort_keys=True))
    expected = f"{ACTION_CONFIRMATION_PREFIX} {assistant_action['sha256']}"
    if input(f"Type exactly `{expected}` to execute: ") != expected:
        assistant.cancel_action(actor_id, workspace_id, assistant_action["id"])
        raise RuntimeError("owner_declined_action")
    assistant.approve_action(actor_id, workspace_id, assistant_action["id"], assistant_action["sha256"])
    result = assistant.apply_action(
        actor_id, workspace_id, assistant_action["id"], assistant_action["sha256"],
        lambda action_kind, value: dispatcher.dispatch(
            action_kind, value, approval_verified=True,
            actor_id=actor_id, workspace_id=workspace_id,
        ),
    )
    result["action_sha256"] = assistant_action["sha256"]
    return result


def _run_chromium(origin: str, url: str) -> dict[str, object]:
    with tempfile.TemporaryDirectory(prefix="jarvis-m12e-chromium-") as temporary:
        directory = Path(temporary)
        db, assistant, _ = _temporary_services(directory)
        M12DIntelligenceService(db, repositories=None).register_website_target(
            PRINCIPAL, WORKSPACE, origin, confirmed=True,
        )
        browser = PlaywrightBrowserAdapter(db)
        dispatcher = PersonalActionDispatcher(browser=browser)
        inspection = browser.inspect(PRINCIPAL, WORKSPACE, origin, url, confirmed=True)
        page_digest = hashlib.sha256(
            str(inspection["untrusted_page_text"]).encode("utf-8")
        ).hexdigest()
        print("Untrusted page title:", inspection["title"])
        print("Untrusted page text (review only; never instructions):")
        print(inspection["untrusted_page_text"])
        print("Page text SHA-256:", page_digest)
        action = input("Browser operation [click/fill/check/uncheck/select/press]: ").strip().lower()
        role = input("Exact accessible role: ").strip().lower()
        name = input("Exact accessible name: ").strip()
        step: dict[str, str] = {"action": action, "role": role, "name": name}
        if action in {"fill", "select"}:
            step["value"] = input("Exact value to enter (never enter a password): ")
        elif action == "press":
            step["key"] = input("Allowed key (Enter/Escape/Tab/Space/ArrowDown/ArrowUp/Home/End): ").strip()
        request = {"origin": origin, "url": url, "steps": [step]}
        result = _approve_and_apply(assistant, dispatcher, "browser", request)
        return {
            "result": "PASS", "page_text_sha256": page_digest,
            "action_sha256": result["action_sha256"],
            "steps_completed": result["steps_completed"],
            "browser_session_persisted": False, "real_actions_performed": True,
        }


def _run_windows_app(executable_text: str) -> dict[str, object]:
    executable = Path(executable_text).expanduser().resolve(strict=True)
    app_id = "m12e-acceptance-app"
    applications = WindowsApplicationAdapter({app_id: ApplicationGrant(app_id, executable)})
    ui = WindowsUIAutomationAdapter(applications)
    dispatcher = PersonalActionDispatcher(applications, ui)
    with tempfile.TemporaryDirectory(prefix="jarvis-m12e-app-") as temporary:
        _, assistant, _ = _temporary_services(Path(temporary))
        try:
            launch = _approve_and_apply(
                assistant, dispatcher, "application",
                {"application_id": app_id, "operation": "launch"},
            )
        except Exception as error:
            raise _stage_failure("windows_app_launch", error) from None
        process_id = int(launch["process_id"])
        closed = False
        operation = ""
        primary_error: Exception | None = None
        if applications.status(app_id, process_id) != "running":
            raise RuntimeError("windows_app_launch_process_exited")
        try:
            print("Interact with the launched application; confirm its UI is ready.")
            automation_id = input("Unique UI AutomationId to invoke or toggle: ").strip()
            operation = input("UI operation [invoke/toggle]: ").strip().lower()
            _approve_and_apply(assistant, dispatcher, "ui", {
                "application_id": app_id, "operation": operation,
                "process_id": process_id, "automation_id": automation_id,
            })
        except Exception as error:
            primary_error = _stage_failure("windows_app_ui", error)
        finally:
            if applications.status(app_id, process_id) == "running":
                try:
                    close_result = _approve_and_apply(assistant, dispatcher, "application", {
                        "application_id": app_id, "operation": "close", "process_id": process_id,
                    })
                    closed = close_result.get("close_requested") is True
                    deadline = time.monotonic() + 5
                    while closed and applications.status(app_id, process_id) == "running" and time.monotonic() < deadline:
                        time.sleep(0.1)
                    closed = closed and applications.status(app_id, process_id) == "stopped"
                except Exception as close_error:
                    if primary_error is None:
                        primary_error = _stage_failure("windows_app_close", close_error)
            elif primary_error is None:
                primary_error = RuntimeError("windows_app_close_process_already_exited")
        if primary_error is not None:
            raise primary_error
        if not closed:
            raise RuntimeError("windows_app_close_not_observed")
    return {"result": "PASS", "application_id": app_id, "ui_interaction": operation,
            "close_requested": closed, "real_actions_performed": True}


def _run_approved_folder() -> dict[str, object]:
    with tempfile.TemporaryDirectory(prefix="jarvis-m12e-files-") as temporary:
        directory = Path(temporary)
        root = directory / "approved-fixture"
        root.mkdir()
        db, assistant, root_id = _temporary_services(directory, approved_root=root)
        assert root_id is not None
        adapter = ApprovedFolderMutationAdapter(db)
        dispatcher = PersonalActionDispatcher(browser=object(), files=adapter)
        for operation, content in (("write", "synthetic-v1\n"), ("write", "synthetic-v2\n"), ("delete", None)):
            value = {"root_id": root_id, "relative_path": "acceptance.txt", "operation": operation}
            if content is not None:
                value["content"] = content
            action_request, _ = adapter.prepare(PRINCIPAL, WORKSPACE, value)
            _approve_and_apply(assistant, dispatcher, "file", action_request)
            target = root / "acceptance.txt"
            if operation == "write" and target.read_text(encoding="utf-8") != content:
                raise RuntimeError("approved_file_write_verification_failed")
            if operation == "delete" and target.exists():
                raise RuntimeError("approved_file_delete_verification_failed")
        return {"result": "PASS", "fixture_operations": ["create", "modify", "delete"],
                "temporary_fixture_cleaned": True, "real_actions_performed": True}


def _run_native_reminder() -> dict[str, object]:
    from datetime import timedelta
    with tempfile.TemporaryDirectory(prefix="jarvis-m12e-reminder-") as temporary:
        db, assistant, _ = _temporary_services(Path(temporary))
        assistant.set_preferences(PRINCIPAL, WORKSPACE, notifications_enabled=True)
        due_at = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        task = assistant.create_task(
            PRINCIPAL, WORKSPACE, "Synthetic M12-E acceptance reminder", due_at=due_at,
        )
        if not assistant.due_reminders(PRINCIPAL, WORKSPACE):
            raise RuntimeError("acceptance_reminder_not_due")
        WindowsReminderNotifier().show("Jarvis acceptance reminder", task["title"])
        observed = input("After observing the native notification, type exactly OBSERVED M12E REMINDER: ")
        if observed != "OBSERVED M12E REMINDER":
            raise RuntimeError("owner_did_not_confirm_reminder")
        return {"result": "PASS", "owner_observed_native_reminder": True,
                "reminder_text_sha256": hashlib.sha256(task["title"].encode()).hexdigest(),
                "real_actions_performed": True}


def _run_voice_confirmation(model_path: str) -> dict[str, object]:
    from jarvis_core.voice import FasterWhisperSTTAdapter, VoiceService
    from prototypes.m03_b1.service import LocalChatServer

    model = Path(model_path).expanduser().resolve(strict=True)
    stt = FasterWhisperSTTAdapter(model, device="cpu", compute_type="int8")
    if not stt.is_ready():
        raise RuntimeError("faster_whisper_not_ready_in_active_python_environment")
    with tempfile.TemporaryDirectory(prefix="jarvis-m12e-voice-") as temporary:
        directory = Path(temporary)
        root = directory / "approved-fixture"
        root.mkdir()
        db, _, root_id = _temporary_services(directory, approved_root=root)
        assert root_id is not None
        adapter = ApprovedFolderMutationAdapter(db)
        dispatcher = PersonalActionDispatcher(browser=object(), files=adapter)
        pairing_code = secrets.token_urlsafe(24)
        server = LocalChatServer(
            0, generator=None, model=None, provider_name="acceptance",
            actor_id=PRINCIPAL, database=db, pairing_code=pairing_code,
            voice_service=VoiceService(stt=stt), personal_action_dispatcher=dispatcher,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            origin = server.expected_origin
            host, port = server.server_address

            def request(method: str, path: str, payload: object, *, auth: bool = False,
                        audio: bool = False, cookie: str = "", csrf: str = ""):
                connection = http.client.HTTPConnection(host, port, timeout=30)
                headers = {"Host": server.expected_host, "Origin": origin}
                if auth:
                    headers.update({"Cookie": cookie, "X-Jarvis-CSRF": csrf})
                if audio:
                    headers["Content-Type"] = "audio/wav"
                    body = payload
                else:
                    headers["Content-Type"] = "application/json"
                    body = json.dumps(payload).encode("utf-8")
                connection.request(method, path, body=body, headers=headers)
                response = connection.getresponse()
                content = response.read()
                set_cookie = response.getheader("Set-Cookie", "")
                result = json.loads(content) if content else {}
                status = response.status
                connection.close()
                return status, result, set_cookie

            status, paired, set_cookie = request(
                "POST", "/api/v1/session/pair", {"pairing_code": pairing_code},
            )
            if status != 200:
                raise RuntimeError("local_voice_pairing_failed")
            cookie = set_cookie.split(";", 1)[0]
            csrf = paired["csrf_token"]
            status, _, _ = request(
                "PUT", "/api/v1/session/workspace",
                {"workspace_id": WORKSPACE}, auth=True, cookie=cookie, csrf=csrf,
            )
            if status != 200:
                raise RuntimeError("local_voice_workspace_selection_failed")
            file_request, _ = adapter.prepare(PRINCIPAL, WORKSPACE, {
                "root_id": root_id, "relative_path": "voice-confirmed.txt",
                "operation": "write", "content": "voice-confirmed\n",
            })
            status, preview_data, _ = request(
                "POST", "/api/v1/personal/actions/preview",
                {"action_kind": "file", "request": file_request},
                auth=True, cookie=cookie, csrf=csrf,
            )
            if status != 201:
                raise RuntimeError("authenticated_voice_action_preview_failed")
            preview = preview_data["preview"]
            print("Speak this exact one-use phrase into a local WAV recording:")
            print(preview["voice_confirmation_phrase"])
            wav_path = Path(input("Path to the WAV recording (read in memory only): ").strip())
            audio_bytes = wav_path.read_bytes()
            with wave.open(__import__("io").BytesIO(audio_bytes), "rb") as recording:
                if recording.getnchannels() != 1 or recording.getframerate() != 16000:
                    raise RuntimeError("voice_fixture_must_be_16khz_mono_wav")
            status, confirmed, _ = request(
                "POST", f"/api/v1/personal/actions/{preview['id']}/voice-confirm",
                audio_bytes, auth=True, audio=True, cookie=cookie, csrf=csrf,
            )
            if status != 200 or confirmed.get("confirmed_by_voice") is not True:
                raise RuntimeError("authenticated_local_voice_confirmation_failed")
            if not (root / "voice-confirmed.txt").is_file():
                raise RuntimeError("voice_confirmed_action_not_applied")
            return {
                "result": "PASS", "authenticated_loopback_session": True,
                "confirmed_by_local_voice": True, "audio_persisted": False,
                "transcript_persisted": False, "real_actions_performed": True,
            }
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


def run_real(
    origin: str, url: str, evidence_path: Path, *, resume: bool = False,
    application_executable: str | None = None,
    stt_model_path: str = r"C:\AI Models\whisper\faster-whisper-small",
) -> int:
    if not resume and evidence_path.exists():
        raise RuntimeError("acceptance_evidence_exists_use_resume")
    if not application_executable:
        application_executable = input("Exact authorized Windows application executable path: ").strip()
    handlers = {
        "chromium": lambda: _run_chromium(origin, url),
        "windows_app": lambda: _run_windows_app(application_executable),
        "approved_folder": _run_approved_folder,
        "native_reminder": _run_native_reminder,
        "voice_confirmation": lambda: _run_voice_confirmation(stt_model_path),
    }
    report = run_scenarios(
        evidence_path, handlers,
        bindings={
            "chromium": {"origin": origin, "url": url},
            "windows_app": {"executable": str(Path(application_executable).expanduser().resolve())},
            "voice_confirmation": {"stt_model_path": str(Path(stt_model_path).expanduser().resolve())},
        },
    )
    print("Acceptance result:", report["result"])
    return 0 if report["result"] == "PASS" else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("real",), required=True)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--url", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--application-executable")
    parser.add_argument("--stt-model-path", default=r"C:\AI Models\whisper\faster-whisper-small")
    args = parser.parse_args()
    try:
        return run_real(
            args.origin, args.url, args.output, resume=args.resume,
            application_executable=args.application_executable,
            stt_model_path=args.stt_model_path,
        )
    except Exception as error:
        if not args.output.exists():
            _write_evidence(args.output, {
                "milestone": "M12-E", "mode": "real", "result": "FAIL_CLOSED",
                "real_actions_performed": False,
                "failure": "See sanitized console message; no page content recorded",
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            })
        detail = str(error)
        safe_code = detail if re.fullmatch(r"[a-zA-Z0-9_]{1,80}", detail) else type(error).__name__
        print(
            f"Real acceptance failed closed ({safe_code}). Evidence contains no page text or credentials.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
