# M12-E Dedicated Windows Acceptance Fixture

This is a small standalone WinForms target for the M12-E Windows lifecycle and
UI Automation acceptance path. It replaces personal/inbox application targets
for this specific check; do not use Character Map or other personal Windows
applications as targets.

## Source and launch

- Source: [`acceptance/windows/M12EAcceptanceFixture.ps1`](../acceptance/windows/M12EAcceptanceFixture.ps1)
- Toolchain: inbox Windows PowerShell, .NET WinForms, and the inbox WPF UIA
  provider hosted inside the WinForms form; no SDK/package installation is
  required.

Register the inbox Windows PowerShell executable as the application, with
these fixed grant-time arguments (the adapter does not accept caller-supplied
arguments):

```powershell
$powershell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
$fixture = (Resolve-Path .\acceptance\windows\M12EAcceptanceFixture.ps1).Path
$arguments = @("-NoLogo", "-NoProfile", "-NonInteractive", "-STA",
  "-ExecutionPolicy", "RemoteSigned", "-File", $fixture)
```

The directly launched PowerShell process hosts one top-level WinForms window
with a WPF button hosted inside it. The button uses the stable AutomationId
`JarvisM12EInvokeButton` and exposes UI Automation `InvokePattern`; each actual
click increments the visible `Invocation count` label. The fixture performs no
network, personal-file, credential, privilege, or shared-process operations.
Normal `WM_CLOSE` exits the directly launched process.

The real acceptance runner constructs only this registration. It includes the
canonical fixture path, exact argument vector, source SHA-256, button/counter
AutomationIds, and `invoke` operation in the owner-approved `windows_app`
scenario digest. It rechecks the fixture binding after launch authorization and
before UI inspection. The fixed inspection command reads UIA data from stdin
scoped to the adapter-returned PID; it does not accept a command, script, target
path, or arguments from the caller.

## Acceptance procedure

1. Register the inbox Windows PowerShell executable with the fixed fixture
   script arguments above as the explicit `WindowsApplicationAdapter` grant;
   launch it through that adapter.
2. Verify there is exactly one visible top-level window owned by the returned
   direct-child PID.
3. Use `WindowsUIAutomationAdapter.operate(..., automation_id="JarvisM12EInvokeButton",
   operation="invoke", owner_confirmed=True)`.
4. Read the fixture's counter through UI Automation and verify it changed from
   `Invocation count: 0` to `Invocation count: 1`.
5. Call the adapter's owner-confirmed `close` and verify that exact child exits
   cleanly. Do not terminate it forcibly.

The fixture itself grants no authority to Jarvis; existing registration,
owner-confirmation, PID ownership, unique-window/control, and operation
allowlist checks remain authoritative. Compiled executables and runtime
acceptance evidence are not committed.

## Local run record

**Verified locally (2026-12-08):** executable
`C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe`; fixed arguments
`-NoLogo -NoProfile -NonInteractive -STA -ExecutionPolicy RemoteSigned -File
<fixture path>`; fixture source
`acceptance\windows\M12EAcceptanceFixture.ps1`; source SHA-256
`bb32606e86547ce1c3dc2a08c916c9ac7fbee91bc0d19799e1773de480204c9c`; direct-child
PID `30040`; one visible top-level window; button AutomationId
`JarvisM12EInvokeButton`, `ControlType.Button`; operation `invoke` through
`WindowsUIAutomationAdapter`; counter changed from `Invocation count: 0` to
`Invocation count: 1`; owner-confirmed `WM_CLOSE` accepted; child exit code `0`;
cleanup confirmed (no forced termination). This is isolated fixture evidence,
not a full real-acceptance scenario.

A successful adapter response alone is not proof of invocation; the visible
counter change is required. This check is limited to the fixture and does not
rerun Chromium or full M12-E acceptance.
