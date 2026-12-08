# M12-E — Personal Assistant

**Status:** The real acceptance runner now sequences independent Chromium,
Windows application/UI, approved-folder, native reminder, and authenticated
local voice scenarios with digest-bound owner approvals, resource admission,
per-scenario evidence, and resume support. No real scenario was launched during
this change. Current Python is 3.14 and does not have `faster-whisper`; the
documented model files exist at `C:\AI Models\whisper\faster-whisper-small`,
but the prior Python 3.12 `.venv-voice` is absent. Real local voice acceptance
therefore remains blocked pending locating the already-installed runtime; no
dependency was installed.

## Confirmed scope and implemented behavior

- Additive schema v24 stores personal tasks/reminders/preferences and action
  lifecycle records; v25 adds five-minute action-preview expiry; v26 binds a
  one-use voice challenge hash to each action preview; v27 tracks one-time
  native reminder delivery; v28 marks browser payloads that are held only in
  memory pending approval.
- Core reads/writes enforce current workspace READ/WRITE permissions. Task
  creation, completion, and reminder acknowledgement append metadata-only audit
  events. Native notification enablement is opt-in and defaults off.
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
  application/UI/browser actions. Confirmation requires the paired
  session, CSRF, exact preview digest, and explicit confirmation. A separate
  `POST /api/v1/personal/actions/{id}/voice-confirm` accepts bounded WAV, uses
  the existing local STT, checks the preview's one-use phrase hash server-side,
  and never stores audio/transcripts.
- `POST /api/v1/personal/browser/inspect` opens a confirmed, read-only isolated
  Chromium context for a registered M12-D HTTPS origin and returns a clearly
  untrusted text snapshot.
- `POST /api/v1/personal/files/preview`, `GET /api/v1/personal/folders`, and
  `GET /api/v1/personal/files/recovery` plus
  `POST /api/v1/personal/files/recovery/{id}/preview` provide approved-root
  previews, empty-folder operations, and interrupted-write recovery previews.
  The voice acceptance runner uses this dedicated file-preview route rather
  than the application/UI/browser action-preview route.
  Recovery requires a new approval; no automatic rollback/resume occurs.
- `POST /api/v1/personal/workflows` creates a confirmed, bounded M08 mission
  and deterministic reviewable plan; it remains `awaiting_authorization`.
- The dashboard now renders exact browser/file action previews with a digest,
  click confirmation, one-time voice phrase, cancellation control, approved
  application selection when trusted grants are configured, folder selection,
  and personal mission-plan proposals.
- The local backend delivers due reminders through a native Windows notification
  balloon while the backend is running. A bounded worker checks only scopes
  whose persisted preferences opted in; normal delivery is deduplicated and
  audited. A crash after Windows displays the balloon but before SQLite records
  delivery can cause one duplicate after restart.
  The dashboard is not required to remain open.
- The notifier uses the inbox Windows Forms `NotifyIcon` bridge from a fixed
  PowerShell script, passes all title/body data through JSON stdin, uses
  `shell=False`, and does not enable general shell commands.
- `jarvis_core/windows_automation.py` contains a real Windows executable
  launcher/lifecycle adapter (fixed registered executable and argv, `shell=False`,
  graceful `WM_CLOSE`) plus bounded Windows UI Automation using the inbox
  `UIAutomationClient` assembly through a fixed, non-interactive PowerShell
  runner. UI Automation targets only process IDs owned by the registered
  application adapter and supports `invoke` and `toggle` by unique
  `AutomationId`.
- The dedicated standalone WinForms acceptance target and reproducible source
  and launch instructions are documented in [M12-E Windows acceptance fixture](M12E_WINDOWS_ACCEPTANCE_FIXTURE.md).
- `jarvis_core/personal_files.py` supports bounded UTF-8 write/delete and
  one-level empty-folder create/remove under currently approved roots. It rejects
  traversal, reparse components, secret-like paths/content, and oversized files;
  file writes use same-directory atomic replacement. Interrupted writes expose
  before/after digests and an explicitly reviewed restoration proposal.
- The existing `ApprovedFileMutationAdapter` still delegates registered
  repository edits to M06's `ApprovedFileChangeService`.
- `PersonalMissionWorkflowAdapter` creates bounded mission records and plans
  through existing `MissionService` / `MissionPlanningService`. Creation is
  explicitly confirmed; a returned plan remains `awaiting_authorization` and
  is never run automatically. Existing missions remain simulation-only.
- Voice intent routing recognizes only deterministic task-list, reminder
  creation language, and explicit action-cancel patterns. It does not execute
  actions from a transcript; unsupported input is rejected.
- Existing local voice transcription remains the only speech-to-text path.
  Voice confirmation uses that configured local STT but does not load a model
  automatically.
- Playwright Python 1.65.3 and its pinned `greenlet` dependency are recorded in
  [`requirements-m12e-browser.txt`](../requirements-m12e-browser.txt). The
  matching Chromium Headless Shell is installed locally, starts only on demand,
  creates a fresh context, and releases the context/browser after every request.
  It admits one browser job at a time and requires at least 1.5 GiB free physical
  RAM before launch; Chromium renderer/JS heaps are conservatively bounded.
  The installed Playwright Python site package uses its bundled 1.65.2 protocol
  driver (the 1.65.3 Python patch release updates bundled dependencies); browser
  version is the matching Chromium 159.0.8154.6. Measured local footprint is
  116.61 MiB for Playwright+greenlet and 290.81 MiB for Chromium Headless Shell
  plus ffmpeg/Winldd helpers (407.42 MiB total). These binaries are outside Git
  under Playwright's own cache; no Zen Browser profile was read or used.
- Browser form values are held in the current service process only; SQLite
  stores empty placeholders plus the digest. The request body is redacted on
  terminal action state. A restart interrupts volatile previews and never
  resumes them.

## Remaining limitations and security findings

The following limits remain:

- Application registration remains server-construction-only and empty by
  default. The dashboard cannot add executable paths.
- Personal-folder changes are limited to small UTF-8 files and single-level
  empty folders. Path/reparse checks run before preview and immediately before
  write, but Python path-based Windows operations cannot eliminate a same-user
  junction replacement race. This is not an OS-enforced sandbox.
- A voice phrase is not speaker biometric verification; it is a one-use
  snapshot-bound phrase checked after authenticated local transcription.
- Voice confirmation is unavailable when the existing local STT backend is not
  configured/ready; this work did not load or install a speech model.
- Browser form values are held in process memory, not stored in SQLite. A restart
  interrupts pending/approved browser actions with transient values; the owner
  must review and create a new preview.
- Cancellation is guaranteed before dispatch. Once a bounded browser/UI action
  or filesystem operation has entered `applying`, cancellation cannot safely
  undo an already-issued OS effect; process/network timeouts and interrupted
  recovery are the stop/recovery controls.
- Notifications are delivered only while the Jarvis backend is running; they
  are disabled by default and processed from authorized scopes only.
- Multi-step plans stay `awaiting_authorization` and use existing
  simulation-only Mission Mode; no real workflow action execution is enabled.

The browser uses the exact origin already registered under M12-D. Every
navigation, subresource and WebSocket is constrained to that HTTPS origin;
  DNS is validated public and pinned for Chromium. Browser contexts have no
  storage state/cookies, permissions, downloads, service workers, or cross-origin
requests. URLs containing credentials, query strings, fragments, private
addresses, or non-HTTPS schemes are rejected; authenticated browser state is
not imported, and the automation has no saved login/cookie transfer. Page
content, accessible names, and workflow inputs remain untrusted. The M12-D
synchronous DNS resolver availability limitation still applies.
The approved action is the only source of adapter selection; models cannot call
the dispatcher. Existing M09 HTTP 423,
M11-A HTTP 503, M12-B default-off, M12-C production restrictions, M12-D real-use
restrictions, and read-only GitHub policy remain unchanged.

The real runner requires an initial exact authorization, previously approved
HTTPS target, local STT model directory, and a separate exact digest-bound
approval for every scenario and action. Its Windows application scenario uses
only the fixed Windows PowerShell executable, fixed fixture arguments, and
fixture source SHA-256 shown by the runner; arbitrary executable paths and
arguments are not accepted. The source path, fixed argument vector, source
digest, AutomationIds, and Invoke operation are included in the scenario
approval binding. It runs
scenarios sequentially, performs an admission check before each, saves evidence
after each state transition, and resumes by skipping successful scenarios.
Target/model bindings are digest-bound to prevent resuming passed scenarios against
changed targets; a failed scenario binding may be replaced on `-Resume` only with
fresh digest-bound owner approval and preserved `prior_attempts` history. The
Windows fixture must stay in its directly spawned PID, own exactly one visible
`ControlType.Window`, expose the unique `JarvisM12EInvokeButton` `InvokePattern`,
change its UIA counter from zero to one, and exit after adapter-requested
`WM_CLOSE`. Stub-handoff, shared-host, and packaged (MSIX/UWP) application
lifecycles remain unsupported and deferred until after V1. The voice scenario
requires an already-installed faster-whisper runtime
and an owner-provided 16 kHz mono WAV recording; audio and transcripts are not
written to evidence or SQLite. No full real-acceptance scenario was run during
this voice-preview correction.

### Voice acceptance preview route correction (2026-12-08)

An authenticated request from the existing synthetic workspace to
`POST /api/v1/personal/actions/preview` with `action_kind: "file"` reproduced
HTTP **400** with sanitized error `personal_assistant_request_rejected`. The
route allowlist deliberately covers application, UI, and browser actions; file
previews are provided by `POST /api/v1/personal/files/preview`. The voice
acceptance runner now uses that existing dedicated route with the same
authenticated workspace/CSRF session and approved-root adapter. It retains
digest-bound preview and one-use voice confirmation. No API permission or
production capability was expanded, no Whisper runtime was installed, and the
saved real-acceptance evidence was not changed.

### Voice confirmation vocabulary correction (2026-12-08)

Two local read-only diagnostic transcriptions exposed acoustic recognition
failures: expected `yarrow` and `coral` were transcribed as `yaro` and `color`;
expected `mint` was transcribed as `meant`. The approved replacements are
`yarrow` → `lemon`, `coral` → `pencil`, and `mint` → `garden`.

The vocabulary remains 56 unique words and each phrase remains six independent
`secrets.choice` draws (34.844 bits of phrase entropy). Exact normalized
matching, action-ID-bound confirmation hashes, the five-minute expiration, and
one-use/replay protections are unchanged. Broader multilingual and accent
vocabulary evaluation is deferred until after V1.

## Deterministic verification

From the repository root:

```powershell
.\scripts\run_m12e_acceptance.ps1
```

It runs focused tests using synthetic SQLite data and does not launch a model,
Docker, desktop automation, Chromium, or external service. Browser and native
platform tests use deterministic injected drivers. Evidence is written
under ignored `eval/.m12e-acceptance-m12e-complete/`.

The real owner-run command is:

```powershell
pwsh -NoProfile -File scripts/run_m12e_acceptance.ps1 -Mode real
```

Resume the existing real acceptance with:

```powershell
pwsh -NoProfile -File scripts/run_m12e_acceptance.ps1 -Mode real -Resume
```

Resume requires the existing evidence file at
`eval/.m12e-acceptance-m12e-complete/real-scenarios.json`, the exact global
authorization phrase, the same previously approved M12-D origin and URL (so a
Chromium PASS binding remains unchanged), and the same local STT model directory
if the voice scenario was already passed. The Windows fixture path, fixed
argument vector, and source digest are displayed and bound into its scenario
approval; no application path or PowerShell command/argument is requested from
the caller. The owner must still approve each incomplete scenario and each
digest-bound action, including fixture launch, Invoke, and graceful close.
Existing Chromium PASS evidence is skipped, not rewritten. A previously failed
Windows application binding may be replaced by the fixture only through fresh
scenario approval, with the old attempt preserved in `prior_attempts`; a
previously passed binding is immutable. Later incomplete folder, reminder, or
voice scenarios still require their respective owner observations/inputs. Do
not run unattended.

## Consolidated M12 acceptance checklist

| Package | Current evidence / remaining gate |
|---|---|
| M12-A | Implemented project state/documentation and scoped permissions; see [M12-A](M12A_PROJECT_INTELLIGENCE.md). |
| M12-B | Foundation implemented; authenticated live provider execution, safe owner auth, cancellation/isolation verification, and independent security review remain outstanding. See [M12-B](M12B_EXTERNAL_AGENT_INTEGRATION.md). |
| M12-C | Scoped synthetic real local acceptance passed; production execution remains disabled and all M09 gates apply. See [M12-C](M12C_AUTONOMOUS_ENGINEERING.md). |
| M12-D | Deterministic acceptance 27/27 passed; owner real website acceptance and independent transport security review remain outstanding; synchronous DNS availability limitation remains. See [M12-D](M12D_ADVANCED_INTELLIGENCE.md) and [M12-D security review](M12D_SECURITY_REVIEW.md). |
| M12-E | Deterministic implementation includes Playwright/Chromium, authenticated browser/file/app review, voice-bound approval, approved-root operations, native Windows notifications, and MissionService plan proposals. Dedicated isolated Windows fixture lifecycle/UI acceptance is verified; other real targets/OS scenarios and full M12-E acceptance were not run. See [M12-E Windows acceptance fixture](M12E_WINDOWS_ACCEPTANCE_FIXTURE.md). |

## Focused tests

- `pwsh -NoProfile -File scripts/run_m12e_acceptance.ps1 -Mode deterministic`
- `python -m unittest tests.test_m12e_acceptance_runner -v`
- Focused modules: `tests.test_m12e_browser`, `tests.test_m12e_personal_files`,
  `tests.test_m12e_personal_assistant`, `tests.test_m12e_http`,
  `tests.test_m12e_acceptance_runner`

These tests establish only the stated deterministic service and HTTP contracts.
They are not OS isolation, browser, owner acceptance, or independent security
review. The focused differential findings are in
[M12-E security review](M12E_SECURITY_REVIEW.md).

Latest deterministic acceptance (2026-12-07): **37 tests, 36 passed, 1 platform
skip, 0 failures**. The storage migration suite separately ran **23 tests, 21 passed,
2 symlink-availability skips**. `node --check prototypes/m03_b1/app.js` and
`python -m py_compile` on changed Python modules passed. A dedicated isolated
Windows fixture lifecycle/UI operation was subsequently verified as recorded in
[the fixture report](M12E_WINDOWS_ACCEPTANCE_FIXTURE.md). No Chromium session,
voice model, system notification, other real app, or full M12-E acceptance was
run. Multi-step workflow execution remains simulation-only and is an
outstanding capability.
