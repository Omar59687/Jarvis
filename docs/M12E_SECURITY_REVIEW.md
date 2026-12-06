# M12-E Differential Security Review

**Review scope:** Changes from baseline `f2d8b6b59c4ad4348ed9ed06c3398d49ac396f84` on `feature/m12-e-personal-assistant`.

**Coverage:** Focused review of new schema, `PersonalAssistantService`, new authenticated routes, tests, and runner. This is not an independent security certification or review of the entire Jarvis codebase.

**Differential context:** The follow-up diff is additive (no existing permission
checks or production gates were removed). Blast radius for action dispatch is
one authenticated `/personal/actions/{id}/confirm` route, one trusted server
dispatcher injection point, and the two platform adapters; repository search
found one production `apply_action` caller. Mission proposal uses one existing
MissionService adapter and one authenticated route.

## Findings

### High — Application/UI adapters are usable only when injected by trusted server construction

`PersonalAssistantService.apply_action` accepts a Python callback. The HTTP
confirmation route now dispatches only through the server-injected
`WindowsPersonalActionDispatcher`, which accepts fixed application/UI operation
shapes and current digest approval. The trusted server must construct its
`ApplicationGrant` registry from owner-approved absolute executable paths; the
registry defaults to absent. Never expose callback names or app registration
from model output, and ensure a client renders the exact preview before posting
confirmation.

### Medium — Task completion and reminder acknowledgement are distinct state changes

Reminder acknowledgement clears `due_at`; it does not complete or delete the task. This is intentional in the current foundation, but callers must not represent reminder acknowledgement as task completion.

### Medium — Notifications are foreground-tab only

The preference controls opt-in browser Notification delivery from the active
dashboard. No scheduler, tray bridge, or background notification worker is
wired. Closing Jarvis stops delivery.

### Medium — Isolated browser, voice confirmation, and user-facing preview remain unavailable

The real runner requests an exact authorization phrase but then stops because
isolated browser automation and voice-bound confirmation are absent. The
dashboard does not yet provide an action preview/confirmation screen, and no
real desktop action was accepted or executed in this change.

### Medium — Reminder delivery is foreground-tab only

Browser notifications are polled while the authenticated dashboard tab remains
visible. Closing Jarvis or the tab stops delivery; this does not provide
background notifications or a durable scheduler.

## Positive controls observed

- Additive schema uses principal/workspace keys and checks current READ/WRITE permissions in service methods.
- HTTP entry points reuse paired-session, selected-workspace, same-origin, and CSRF enforcement.
- Mutating action records bind canonical request SHA-256 and are single-use; cancellation and restart interruption prevent automatic execution.
- Action approval expires after five minutes; dispatch rechecks current workspace permissions and holds a SQLite write transaction during the bounded adapter call so permission revocation cannot race the OS action.
- Audit metadata contains action kind/digest or due-time presence, not task details or request bodies.
- Voice intents are fixed-pattern and unsupported text maps to `unsupported`.
- Windows app launch uses registered `.exe` paths, fixed registration-time
  arguments, and `shell=False`; close uses `WM_CLOSE`.
- UI Automation calls only `invoke` and `toggle` for a unique
  AutomationId under a process owned by the app adapter. The fixed script uses
  JSON stdin, has an 8-second subprocess timeout, and does not accept source.
- No arbitrary command interface, credential access, model invocation, browser
  launch, or network code was added.

## Verification and remaining gaps

Focused unit, authenticated HTTP, and storage migration tests ran; see the
implementation acceptance report. No live UI/browser/Windows action was
performed. No isolated browser driver is present in repository dependencies;
no dependency was installed. Workspace/path symlink behavior for personal
folder mutation remains unverified because arbitrary approved-folder writes
are not implemented. M12-E remains partial.
