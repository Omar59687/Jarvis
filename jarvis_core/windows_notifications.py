"""Native Windows reminder balloon notifications using the inbox WinForms bridge."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any, Callable


class WindowsNotificationError(RuntimeError):
    """A bounded native reminder notification could not be delivered."""


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class WindowsReminderNotifier:
    """Display a one-shot Windows notification without a persistent browser window."""

    def __init__(
        self, *, powershell_path: Path | None = None,
        runner: Callable[..., Any] | None = None,
        windows_platform: bool | None = None,
    ) -> None:
        self.powershell_path = powershell_path or Path(
            os.environ.get("SystemRoot", r"C:\Windows")
        ) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        self._runner = runner or subprocess.run
        self._windows_platform = os.name == "nt" if windows_platform is None else windows_platform

    @staticmethod
    def _text(value: object, maximum: int) -> str:
        if not isinstance(value, str):
            raise WindowsNotificationError("notification_text_invalid")
        clean = _CONTROL.sub(" ", value).strip()
        if not clean:
            raise WindowsNotificationError("notification_text_invalid")
        return clean[:maximum]

    def show(self, title: str, message: str) -> None:
        if not self._windows_platform:
            raise WindowsNotificationError("windows_only")
        title = self._text(title, 63)
        message = self._text(message, 240)
        payload = json.dumps({"title": title, "message": message},
                             ensure_ascii=True, separators=(",", ":"))
        # This fixed script takes only JSON on stdin; user text is never
        # interpolated into PowerShell source or command-line arguments.
        script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "Add-Type -AssemblyName System.Drawing; "
            "$d=[Console]::In.ReadToEnd() | ConvertFrom-Json; "
            "$n=New-Object System.Windows.Forms.NotifyIcon; "
            "$n.Icon=[System.Drawing.SystemIcons]::Information; "
            "$n.Visible=$true; $n.BalloonTipTitle=[string]$d.title; "
            "$n.BalloonTipText=[string]$d.message; "
            "$n.BalloonTipIcon=[System.Windows.Forms.ToolTipIcon]::Info; "
            "$n.ShowBalloonTip(5000); Start-Sleep -Milliseconds 5500; "
            "$n.Visible=$false; $n.Dispose(); [Console]::Out.Write('{\"shown\":true}')"
        )
        try:
            result = self._runner(
                [str(self.powershell_path), "-NoLogo", "-NoProfile", "-NonInteractive",
                 "-STA", "-ExecutionPolicy", "RemoteSigned", "-Command", script],
                input=payload, text=True, capture_output=True, timeout=8,
                shell=False, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            raise WindowsNotificationError("notification_delivery_failed") from None
        if result.returncode != 0 or result.stdout.strip() != '{"shown":true}':
            raise WindowsNotificationError("notification_delivery_failed")
