# M12-E — Personal Assistant

**Status:** Partial foundation only. The complete approved capability scope is
not implemented, and M12-E is not acceptance-complete. Do not interpret
approval-record primitives as executable desktop/browser capabilities.

## Confirmed scope and implemented behavior

- Additive SQLite schema v24 stores personal tasks/reminders, principal-scoped
  preferences, and preview/approval/action lifecycle records.
- Core reads/writes enforce current workspace READ/WRITE permissions. Task
  creation, completion, and reminder acknowledgement append metadata-only audit
  events. Notification enablement is opt-in and defaults off.
- Action approval binds an exact canonical request digest, is single use, and
  cancellation is terminal before apply. Startup recovery marks an in-progress
  action interrupted and never resumes it.
- Authenticated routes use the existing paired session, selected workspace,
  Host/Origin and CSRF controls. Implemented endpoints:
  - `GET/POST /api/v1/personal/tasks`
  - `GET /api/v1/personal/reminders`
  - `POST /api/v1/personal/preferences`
- `POST /api/v1/personal/voice-intent`
- Minimal dashboard task listing and creation; no consequential-action controls.
- Voice intent routing recognizes only deterministic task-list, reminder
  creation language, and explicit action-cancel patterns. It does not execute
  actions from a transcript; unsupported input is rejected.
- Existing local voice transcription remains the only speech-to-text path.
  This change adds no model load, package, browser runtime, or external service.

## Unsupported capabilities and security findings

The following requested scope is **not implemented** and cannot be claimed as
supported:

- Launching/managing approved Windows applications.
- File/folder preview plus approved mutation workflow integration.
- Structured Windows UI Automation controls.
- Isolated browser context, approved-origin browsing, and consequential-action
  confirmation.
- Notification delivery; only a persisted opt-in preference exists.
- Full dashboard reminder/notification settings or consequential-action review.
- Persistent workflow execution or linkage to existing Mission Mode.

`PersonalAssistantService.preview_action` and approval methods only persist
metadata; they do not ship executable OS/browser adapters. An adapter callback
can be injected by trusted code, so callers must not expose arbitrary callback
selection to clients or models. The authenticated HTTP layer currently exposes
no action-apply route. Browser/model/memory content remains untrusted and is not
used as authority. No unrestricted shell or credential extraction path was
added. Existing M09 HTTP 423, M11-A HTTP 503, M12-B default-off, M12-C
production restrictions, M12-D real-use restrictions, and read-only GitHub
policy remain unchanged.

The acceptance runner deliberately rejects real mode after an exact
authorization phrase because platform/browser adapters are unavailable. This
is a safety stop, not completion of real acceptance.

## Deterministic verification

From the repository root:

```powershell
.\scripts\run_m12e_acceptance.ps1
```

It runs focused tests using synthetic SQLite data and does not launch a model,
Docker, desktop automation, browser, or external service. Evidence is written
under ignored `eval/.m12e-acceptance/`. The real-mode command is
`.\scripts\run_m12e_acceptance.ps1 -Mode real`; it will request the exact
authorization phrase and then fail closed until real adapters and acceptance
coverage have been implemented.

## Consolidated M12 acceptance checklist

| Package | Current evidence / remaining gate |
|---|---|
| M12-A | Implemented project state/documentation and scoped permissions; see [M12-A](M12A_PROJECT_INTELLIGENCE.md). |
| M12-B | Foundation implemented; authenticated live provider execution, safe owner auth, cancellation/isolation verification, and independent security review remain outstanding. See [M12-B](M12B_EXTERNAL_AGENT_INTEGRATION.md). |
| M12-C | Scoped synthetic real local acceptance passed; production execution remains disabled and all M09 gates apply. See [M12-C](M12C_AUTONOMOUS_ENGINEERING.md). |
| M12-D | Deterministic acceptance 27/27 passed; owner real website acceptance and independent transport security review remain outstanding; synchronous DNS availability limitation remains. See [M12-D](M12D_ADVANCED_INTELLIGENCE.md) and [M12-D security review](M12D_SECURITY_REVIEW.md). |
| M12-E | Partial persistence/authorization/intent foundation only; Windows, browser, mutation, notification delivery, UI, and full workflow capabilities are unsupported. No real acceptance performed. |

## Focused tests

- `python -m unittest tests.test_m12e_personal_assistant tests.test_m12e_http -v`

These tests establish only the stated deterministic service and HTTP contracts.
They are not OS isolation, browser, owner acceptance, or independent security
review. The focused differential findings are in
[M12-E security review](M12E_SECURITY_REVIEW.md).
