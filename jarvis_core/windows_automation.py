"""Narrow Windows application lifecycle adapter.

It launches only executables registered by trusted application construction,
with fixed registration-time arguments. It has no command interpreter surface.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
from typing import Callable, Mapping, Any


class WindowsAutomationError(RuntimeError):
    """A requested Windows operation could not be authorized or completed."""


@dataclass(frozen=True)
class ApplicationGrant:
    application_id: str
    executable: Path
    arguments: tuple[str, ...] = ()


class WindowsApplicationAdapter:
    """Launch and close specifically registered applications; no free-form argv."""
    MAX_ACTIVE_PROCESSES = 16

    def __init__(
        self,
        applications: Mapping[str, ApplicationGrant],
        *,
        process_factory: Callable[..., Any] | None = None,
        close_request: Callable[[Any], bool] | None = None,
        windows_platform: bool | None = None,
    ) -> None:
        self._applications = dict(applications)
        self._process_factory = process_factory or subprocess.Popen
        self._close_request = close_request or self._request_windows_close
        self._windows_platform = os.name == "nt" if windows_platform is None else windows_platform
        self._processes: dict[tuple[str, int], Any] = {}
        for key, grant in self._applications.items():
            if (key != grant.application_id or not key.isascii()
                    or not key.replace("-", "").replace("_", "").isalnum()):
                raise ValueError("application registration id is invalid")
            if not isinstance(grant.executable, Path):
                raise ValueError("registered executable must be a Path")
            if not grant.executable.is_absolute():
                raise ValueError("registered executable must be an absolute path")
            if (not isinstance(grant.arguments, tuple) or len(grant.arguments) > 16
                    or any(not isinstance(arg, str) or len(arg) > 256
                           or "\x00" in arg for arg in grant.arguments)):
                raise ValueError("registered application arguments are invalid")

    def _registered_executable(self, application_id: str) -> tuple[ApplicationGrant, Path]:
        if not isinstance(application_id, str):
            raise WindowsAutomationError("application_not_authorized")
        grant = self._applications.get(application_id)
        if grant is None:
            raise WindowsAutomationError("application_not_authorized")
        path = grant.executable
        try:
            resolved = path.resolve(strict=True)
            if (path.suffix.lower() != ".exe" or str(path).startswith("\\\\")
                    or not resolved.is_file()
                    or path.is_symlink() or resolved != path.absolute()):
                raise WindowsAutomationError("application_path_rejected")
        except (OSError, RuntimeError):
            raise WindowsAutomationError("application_unavailable") from None
        return grant, resolved

    def launch(self, application_id: str, *, owner_confirmed: bool) -> int:
        if owner_confirmed is not True:
            raise WindowsAutomationError("owner_confirmation_required")
        if not self._windows_platform:
            raise WindowsAutomationError("windows_only")
        for process_key, process in tuple(self._processes.items()):
            if process.poll() is not None:
                self._processes.pop(process_key, None)
        active = sum(1 for process in self._processes.values() if process.poll() is None)
        if active >= self.MAX_ACTIVE_PROCESSES:
            raise WindowsAutomationError("application_process_limit")
        grant, executable = self._registered_executable(application_id)
        try:
            process = self._process_factory(
                [str(executable), *grant.arguments],
                shell=False,
                cwd=str(executable.parent),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
        except OSError:
            raise WindowsAutomationError("application_launch_failed") from None
        process_id = int(process.pid)
        self._processes[(application_id, process_id)] = process
        return process_id

    def status(self, application_id: str, process_id: int) -> str:
        if not isinstance(application_id, str) or type(process_id) is not int or process_id < 1:
            raise WindowsAutomationError("application_process_unavailable")
        if (application_id, process_id) not in self._processes:
            raise WindowsAutomationError("application_process_unavailable")
        process = self._processes[(application_id, process_id)]
        return "running" if process.poll() is None else "stopped"

    def close(self, application_id: str, process_id: int, *, owner_confirmed: bool) -> bool:
        if owner_confirmed is not True:
            raise WindowsAutomationError("owner_confirmation_required")
        if not isinstance(application_id, str) or type(process_id) is not int or process_id < 1:
            raise WindowsAutomationError("application_process_unavailable")
        process = self._processes.get((application_id, process_id))
        if process is None:
            raise WindowsAutomationError("application_process_unavailable")
        if process.poll() is not None:
            return True
        try:
            closed = bool(self._close_request(process))
        except OSError:
            raise WindowsAutomationError("application_close_failed") from None
        return closed

    @staticmethod
    def _request_windows_close(process: Any) -> bool:
        if os.name != "nt":
            raise WindowsAutomationError("windows_only")
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        pid = int(process.pid)
        found = []
        enum_callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        @enum_callback
        def visit(hwnd, _):
            owner_pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner_pid))
            if owner_pid.value == pid and user32.IsWindowVisible(hwnd):
                found.append(hwnd)
            return True

        if not user32.EnumWindows(visit, 0):
            return False
        sent = False
        for hwnd in found:
            sent = bool(user32.PostMessageW(hwnd, 0x0010, 0, 0)) or sent  # WM_CLOSE
        return sent


class WindowsUIAutomationAdapter:
    """Bounded structured UI Automation over a fixed PowerShell runner.

    PowerShell receives JSON data on stdin and invokes only one of the enumerated
    UI Automation patterns. No input is interpreted as PowerShell source.
    """

    OPERATIONS = frozenset({"invoke", "toggle"})
    MAX_CONTROL_CHARS = 128

    def __init__(self, applications: WindowsApplicationAdapter, *,
                 powershell_path: Path | None = None,
                 runner: Callable[..., Any] | None = None,
                 windows_platform: bool | None = None):
        if not isinstance(applications, WindowsApplicationAdapter):
            raise TypeError("applications must be WindowsApplicationAdapter")
        self._applications = applications
        self.powershell_path = powershell_path or Path(
            os.environ.get("SystemRoot", r"C:\Windows")
        ) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        self._runner = runner or subprocess.run
        self._windows_platform = os.name == "nt" if windows_platform is None else windows_platform

    def operate(
        self, application_id: str, process_id: int, *, automation_id: str, operation: str,
        owner_confirmed: bool,
    ) -> dict[str, Any]:
        import json
        if not self._windows_platform:
            raise WindowsAutomationError("windows_only")
        if owner_confirmed is not True:
            raise WindowsAutomationError("owner_confirmation_required")
        if (type(process_id) is not int or process_id < 1
                or not isinstance(automation_id, str)
                or not 1 <= len(automation_id) <= self.MAX_CONTROL_CHARS
                or any(ord(c) < 32 for c in automation_id)
                or operation not in self.OPERATIONS):
            raise WindowsAutomationError("ui_request_invalid")
        if self._applications.status(application_id, process_id) != "running":
            raise WindowsAutomationError("application_process_unavailable")
        payload = json.dumps({
            "pid": process_id, "automation_id": automation_id,
            "operation": operation,
        }, ensure_ascii=True, separators=(",", ":"))
        # The script literal is fixed; all dynamic values arrive as JSON stdin.
        script = (
            "Add-Type -AssemblyName UIAutomationClient; "
            "$r=[Console]::In.ReadToEnd() | ConvertFrom-Json; "
            "$root=[System.Windows.Automation.AutomationElement]::RootElement; "
            "$cond=New-Object System.Windows.Automation.PropertyCondition("
            "[System.Windows.Automation.AutomationElement]::ProcessIdProperty,[int]$r.pid); "
            "$wins=$root.FindAll([System.Windows.Automation.TreeScope]::Children,$cond); "
            "if($wins.Count -ne 1){throw 'target_window_not_unique'}; "
            "$c=New-Object System.Windows.Automation.PropertyCondition("
            "[System.Windows.Automation.AutomationElement]::AutomationIdProperty,[string]$r.automation_id); "
            "$items=$wins.Item(0).FindAll([System.Windows.Automation.TreeScope]::Descendants,$c); "
            "if($items.Count -ne 1){throw 'control_not_unique'}; $e=$items.Item(0); "
            "switch([string]$r.operation){"
            "'invoke' {$p=$e.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern);$p.Invoke()}"
            "'toggle' {$p=$e.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern);$p.Toggle()}"
            "default {throw 'operation_denied'}}; "
            "[Console]::Out.Write('{\"ok\":true}')"
        )
        try:
            result = self._runner(
                [str(self.powershell_path), "-NoLogo", "-NoProfile", "-NonInteractive",
                 "-ExecutionPolicy", "RemoteSigned", "-Command", script],
                input=payload, text=True, capture_output=True, timeout=8,
                shell=False, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            raise WindowsAutomationError("ui_automation_failed") from None
        if result.returncode != 0 or len(result.stdout) > 4096:
            raise WindowsAutomationError("ui_automation_failed")
        try:
            response = json.loads(result.stdout)
        except (TypeError, ValueError):
            raise WindowsAutomationError("ui_automation_invalid_result") from None
        if response != {"ok": True}:
            raise WindowsAutomationError("ui_automation_invalid_result")
        return response


class ApprovedFileMutationAdapter:
    """Delegate all repository-file mutations to Jarvis's existing approval engine."""

    def __init__(self, approved_changes: Any) -> None:
        from .approved_changes import ApprovedFileChangeService
        if not isinstance(approved_changes, ApprovedFileChangeService):
            raise TypeError("approved_changes must be ApprovedFileChangeService")
        self._approved_changes = approved_changes

    def preview(
        self, actor_id: str, workspace_id: str, repository_id: str,
        operations: list[dict[str, object]], relative_path: str,
    ) -> dict[str, object]:
        if (not isinstance(relative_path, str)
                or not isinstance(operations, list)
                or relative_path not in [item.get("path") for item in operations
                                         if isinstance(item, dict)]):
            raise WindowsAutomationError("file_preview_path_must_be_in_proposal")
        proposal = self._approved_changes.propose(actor_id, workspace_id, repository_id, operations)
        return self._approved_changes.preview(
            actor_id, workspace_id, str(proposal["id"]), relative_path,
        )

    def approve_and_apply(
        self, actor_id: str, workspace_id: str, proposal_id: str, digest: str, *,
        confirmed: bool, delete_confirmed: bool = False,
    ) -> dict[str, object]:
        return self._approved_changes.approve_and_apply(
            actor_id, workspace_id, proposal_id, digest, confirmed=confirmed,
            delete_confirmed=delete_confirmed,
        )


class WindowsPersonalActionDispatcher:
    """Fixed action-kind registry for use only inside an approved action callback."""

    def __init__(self, applications: WindowsApplicationAdapter,
                 ui_automation: WindowsUIAutomationAdapter):
        if ui_automation._applications is not applications:
            raise ValueError("UI Automation must share the registered application set")
        self.applications = applications
        self.ui_automation = ui_automation

    def validate_preview(self, action_kind: str, request: dict[str, Any]) -> None:
        if not isinstance(request, dict):
            raise WindowsAutomationError("action_not_allowlisted")
        application_id = request.get("application_id")
        if not isinstance(application_id, str):
            raise WindowsAutomationError("application_not_authorized")
        self.applications._registered_executable(application_id)
        operation = request.get("operation")
        if action_kind == "application":
            if operation == "launch" and set(request) == {"application_id", "operation"}:
                return
            if (operation == "close"
                    and set(request) == {"application_id", "operation", "process_id"}
                    and type(request.get("process_id")) is int
                    and self.applications.status(application_id, request["process_id"]) == "running"):
                return
        if action_kind == "ui":
            required = {"application_id", "operation", "process_id", "automation_id"}
            if (operation in WindowsUIAutomationAdapter.OPERATIONS
                    and set(request) == required
                    and type(request.get("process_id")) is int
                    and self.applications.status(application_id, request["process_id"]) == "running"
                    and isinstance(request.get("automation_id"), str)
                    and 1 <= len(request["automation_id"]) <= WindowsUIAutomationAdapter.MAX_CONTROL_CHARS
                    ):
                return
        raise WindowsAutomationError("action_not_allowlisted")

    def dispatch(self, request: dict[str, Any], *, approval_verified: bool) -> dict[str, Any]:
        if approval_verified is not True or not isinstance(request, dict):
            raise WindowsAutomationError("approved_action_required")
        application_id = request.get("application_id")
        operation = request.get("operation")
        if operation == "launch" and set(request) == {"application_id", "operation"}:
            process_id = self.applications.launch(application_id, owner_confirmed=True)
            return {"operation": "launch", "application_id": application_id, "process_id": process_id}
        if operation == "close" and set(request) == {"application_id", "operation", "process_id"}:
            process_id = request["process_id"]
            if type(process_id) is not int:
                raise WindowsAutomationError("application_process_unavailable")
            accepted = self.applications.close(
                application_id, process_id, owner_confirmed=True,
            )
            return {"operation": "close", "application_id": application_id,
                    "process_id": process_id, "close_requested": accepted}
        ui_required = {"application_id", "operation", "process_id", "automation_id"}
        if (operation in WindowsUIAutomationAdapter.OPERATIONS
                and set(request) == ui_required):
            process_id = request.get("process_id")
            if type(process_id) is not int:
                raise WindowsAutomationError("application_process_unavailable")
            result = self.ui_automation.operate(
                application_id, process_id,
                automation_id=request.get("automation_id"),
                operation=operation,
                owner_confirmed=True,
            )
            return {"operation": operation, "application_id": application_id,
                    "process_id": process_id, "result": result}
        raise WindowsAutomationError("action_not_allowlisted")
