# M12-E — Personal Assistant

**Status:** Partial implementation; M12-E is not acceptance-complete. Some
concrete platform adapters now exist, but not all are connected to a trusted
owner-confirmation surface. Do not treat direct adapter availability as product
acceptance.

## Confirmed scope and implemented behavior

- Additive SQLite schema v24 stores personal tasks/reminders, principal-scoped
  preferences, and action lifecycle records; v25 adds five-minute approval
  expiry for action previews.
- Core reads/writes enforce current workspace READ/WRITE permissions. Task
  creation, completion, and reminder acknowledgement append metadata-only audit
  events. Notification enablement is opt-in and defaults off.
- Action approval binds an exact canonical request digest, is single use, and
  expires after five minutes; at most 25 active previews are allowed per
  principal/workspace. Cancellation is terminal before apply. Startup recovery
  marks an in-progress action interrupted and never resumes it.
- Authenticated routes use the existing paired session, selected workspace,
  Host/Origin and CSRF controls. Implemented endpoints:
  - `GET/POST /api/v1/personal/tasks`
  - `GET /api/v1/personal/reminders`
  - `POST /api/v1/personal/preferences`
- `POST /api/v1/personal/voice-intent`
- `POST /api/v1/personal/actions/preview` and digest-bound
  `POST /api/v1/personal/actions/{id}/confirm` for configured trusted
  application/UI adapters. The latter requires the paired session, CSRF, exact
  preview digest, and explicit confirmation; the application adapter registry
  must be injected by trusted server construction and is empty by default.
- `POST /api/v1/personal/workflows` creates a confirmed, bounded M08 mission
  and deterministic reviewable plan; it remains `awaiting_authorization`.
- Minimal dashboard task listing and creation; no consequential-action controls.
- The dashboard offers opt-in browser notification permission and polls due
  reminders every 60 seconds while the authenticated dashboard remains visible.
  This is browser-tab delivery, not a background service.
- `jarvis_core/windows_automation.py` contains a real Windows executable
  launcher/lifecycle adapter (fixed registered executable and argv, `shell=False`,
  graceful `WM_CLOSE`) plus bounded Windows UI Automation using the inbox
  `UIAutomationClient` assembly through a fixed, non-interactive PowerShell
  runner. UI Automation targets only process IDs owned by the registered
  application adapter and supports `invoke` and `toggle` by unique
  `AutomationId`.
- File proposals can be routed through `ApprovedFileMutationAdapter`, which
  delegates to the existing `ApprovedFileChangeService` exact-diff, permission,
  approval, task-workspace, and recovery semantics. It does not add arbitrary
  personal-folder writes.
- `PersonalMissionWorkflowAdapter` creates bounded mission records and plans
  through existing `MissionService` / `MissionPlanningService`. Creation is
  explicitly confirmed; a returned plan remains `awaiting_authorization` and
  is never run automatically. Existing missions remain simulation-only.
- Voice intent routing recognizes only deterministic task-list, reminder
  creation language, and explicit action-cancel patterns. It does not execute
  actions from a transcript; unsupported input is rejected.
- Existing local voice transcription remains the only speech-to-text path.
  This change adds no model load, package, browser runtime, or external service.

## Unsupported capabilities and security findings

The following requested scope is **not implemented** and cannot be claimed as
supported:

- A user-facing review screen for displaying action details and exact file
  diffs before confirmation. API clients must render the returned preview
  faithfully; model output cannot call confirmation.
- Isolated browser-context automation, approved-origin browsing, and
  consequential-action confirmation.
- Notification delivery while Jarvis/dashboard is closed; browser notifications
  require a visible authenticated dashboard, explicit persisted opt-in, and
  browser permission.
- Voice-audio confirmation and dispatch. The current voice-intent endpoint
  accepts text and does not transcribe audio, bind confirmation to a reviewed
  action snapshot, or dispatch an action.

The repository contains no approved browser automation runtime/driver. A
real isolated browser adapter requires a matching Microsoft Edge WebDriver
(`msedgedriver`) or an explicitly approved equivalent, an isolated profile,
and a reviewed protocol adapter; none is declared in the repository dependency
manifests. No driver/package was installed or downloaded. Consequently this
capability remains blocked. The authenticated HTTP layer does not expose
voice-bound confirmation or a rendered action-review screen. An adapter callback
can be injected by trusted code; never accept callback selection from clients or
models. Browser/model/memory content remains untrusted. Existing M09 HTTP 423,
M11-A HTTP 503, M12-B default-off, M12-C production restrictions, M12-D real-use
restrictions, and read-only GitHub policy remain unchanged.

The acceptance runner deliberately rejects real mode after an exact
authorization phrase because browser isolation and voice-bound confirmation
remain unavailable. This is a safety stop, not completion of real acceptance.
Deterministic tests cover authenticated action confirmation, fixed adapter
dispatch, request bounds, mission creation, reminder APIs, and injected platform
runners; they do not launch a Windows application, automate a real window, or
deliver a real OS notification.

## Deterministic verification

From the repository root:

```powershell
.\scripts\run_m12e_acceptance.ps1
```

It runs focused tests using synthetic SQLite data and does not launch a model,
Docker, desktop automation, browser, or external service. Evidence is written
under ignored `eval/.m12e-acceptance/`. The real-mode command is
`.\scripts\run_m12e_acceptance.ps1 -Mode real`; it will request the exact
authorization phrase and then fail closed because isolated browser automation
and voice-bound confirmation remain unimplemented.

## Consolidated M12 acceptance checklist

| Package | Current evidence / remaining gate |
|---|---|
| M12-A | Implemented project state/documentation and scoped permissions; see [M12-A](M12A_PROJECT_INTELLIGENCE.md). |
| M12-B | Foundation implemented; authenticated live provider execution, safe owner auth, cancellation/isolation verification, and independent security review remain outstanding. See [M12-B](M12B_EXTERNAL_AGENT_INTEGRATION.md). |
| M12-C | Scoped synthetic real local acceptance passed; production execution remains disabled and all M09 gates apply. See [M12-C](M12C_AUTONOMOUS_ENGINEERING.md). |
| M12-D | Deterministic acceptance 27/27 passed; owner real website acceptance and independent transport security review remain outstanding; synchronous DNS availability limitation remains. See [M12-D](M12D_ADVANCED_INTELLIGENCE.md) and [M12-D security review](M12D_SECURITY_REVIEW.md). |
| M12-E | Partial: scoped task/reminder APIs, authenticated app/UI dispatch, Windows adapters, foreground notifications, and mission plan proposals. Isolated browser, voice-bound confirmation, action-review UI, arbitrary-folder writes, background notifications, and real acceptance remain open. |

## Focused tests

- `python -m unittest tests.test_m12e_personal_assistant tests.test_m12e_http -v`

These tests establish only the stated deterministic service and HTTP contracts.
They are not OS isolation, browser, owner acceptance, or independent security
review. The focused differential findings are in
[M12-E security review](M12E_SECURITY_REVIEW.md).

Latest deterministic runner result on 2026-12-06: **15 tests, 15 passed, 0
failures, 0 skipped**. The separate focused storage migration run had **23
tests, 21 passed, 2 symlink-availability skips**. `node --check
prototypes/m03_b1/app.js` and `python -m py_compile` on the changed Python
modules passed. No real app launch, UI Automation, browser session, or system
notification was performed.
