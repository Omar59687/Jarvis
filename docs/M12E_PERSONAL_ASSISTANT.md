# M12-E — Personal Assistant

**Status:** The owner reports that all M12-D/E real acceptance scenarios other
than voice authorization passed. The previous voice-authorization scenario
remains failed/unpassed and is not relabeled as passed. By the V1 architecture
decision below, voice authorization is disabled and the acoustic pilot is
deferred; no acceptance evidence was rerun or replaced for this decision.
Historical runner records and evidence remain unchanged.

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
  session, CSRF, exact preview digest, and explicit confirmation. The historical
  `POST /api/v1/personal/actions/{id}/voice-confirm` route is disabled for V1;
  the authenticated route rejects before STT or dispatch.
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
- The dashboard renders exact browser/file action previews with a digest,
  click confirmation, cancellation control, approved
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
- Existing local voice transcription remains the only speech-to-text path and
  does not load a model automatically. Voice-based action confirmation is
  disabled for V1 (see [V1 voice authorization decision](#v1-voice-authorization-decision-2026-12-09));
  ordinary push-to-talk reaches conversational chat only.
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
- Voice-based action confirmation is disabled in trusted code for V1;
  authenticated click confirmation is the only action-approval path. Any future
  post-V1 voice phrase mechanism would not be speaker biometric verification and
  would require separate owner approval and security review.
- Ordinary push-to-talk transcription is unavailable when the existing local STT
  backend is not configured/ready; this work did not load or install a speech
  model. Audible spoken replies (TTS) are implemented in M03-C1
  (`--tts-backend piper|chatterbox`). The owner subsequently heard Arabic
  Piper playback and English playback when English was explicitly requested.
  Automatic language switching and final voice-quality acceptance remain open.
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
lifecycles remain unsupported and deferred until after V1. The historical
runner still contains a voice-authorization scenario requiring local STT and
an owner-provided 16 kHz mono WAV recording. V1 now rejects that scenario at
the backend; its result remains failed/unpassed and must not be relabeled as
passed. No prior acceptance evidence is changed.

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

### Phase F voice reliability evaluation workflow (implemented, deferred 2026-12-09)

An opt-in local evaluation panel was implemented to reuse the existing
authenticated browser microphone capture and `/api/v1/voice/transcribe` route.
It kept expected text,
transcripts, samples, and optional consented WAV bytes in page memory; it does
not use action-preview, voice-confirm, click-confirm, chat, or dispatch routes.
The archived workflow proposed an explicit evaluation header for transcription
latency and before/after system RAM/VRAM snapshots. The current route does not
implement that header. The archived panel offered explicit report downloads;
transcripts are omitted unless the participant consents. Audio is saved only
after explicit consent and a separate save action.

The panel recorded positive exact-match and negative false-accept samples in
separate development/held-out partitions. It does not generate production
challenges or modify vocabulary; challenge comparison remains Phase A and
requires separate owner approval. The small pilot instructions and measurement
limitations are in [M12-E Voice Reliability Pilot](M12E_VOICE_RELIABILITY_PILOT.md).
No real-audio pilot was run as part of implementing this workflow; recognition
reliability remains unmeasured. The panel was subsequently removed from the
shipped dashboard; its reusable helper/tests and archived source are retained.

### V1 voice authorization decision (2026-12-09)

**Confirmed:** Ordinary push-to-talk continues through the authenticated local
`/api/v1/voice/transcribe` endpoint and conversational `/api/v1/chat` pipeline.
Transcripts are input to conversation only; neither transcripts nor model
interpretations can authorize or dispatch an action. The trusted
`PersonalAssistantService.approve_action_by_voice` entry point fails closed,
and the authenticated `POST /api/v1/personal/actions/{id}/voice-confirm`
endpoint rejects with HTTP 409 (`voice_action_authorization_disabled`) before
transcription or dispatch. Existing authenticated click approval remains the
only action-approval route.

The dashboard no longer presents voice-confirm controls or the unfinished
Phase F evaluation panel. The Phase F helper module and its focused pure
function tests are retained, the prior UI integration is preserved in the
[archived dashboard JavaScript patch](deferred/M12E_PHASE_F_UI.patch) and
[`M12E_PHASE_F_PANEL.html`](deferred/M12E_PHASE_F_PANEL.html), and the original
plan and pilot procedure remain as deferred records. The evaluation UI defect
is therefore not claimed fixed; the UI is not shipped or used.

Ordinary typed chat and voice chat do **not** currently create personal-action
previews. The model/chat response is conversational only. Task and reminder
forms call their existing authenticated endpoints; browser, file, and
application operations require their dedicated structured preview controls.
Natural-language-to-preview integration remains unavailable and is not added
by this decision. No execution permission is expanded.

Deferred beyond V1: hands-free or voice-based action authorization, acoustic
reliability research, Phase F UI integration, and the four-person pilot. No
recording collection or vocabulary experimentation is authorized here.

### General conversation routing correction (2026-12-09)

The dashboard now defaults to **General conversation** independently of
workspace selection and explicitly sends the selected `general` or `evidence`
mode for typed and voice turns. General chat does not retrieve workspace
documents or approved memories; if a workspace is selected, current READ
permission is checked before workspace-scoped conversation context is read and
again before a reply is returned. **Workspace knowledge** retains the existing
RAG and citation-validation path and still abstains when authorized evidence is
missing. API clients omitting `mode` retain the previous backend default.
Natural-language intent routing was not added.

**Implemented:** Workspace knowledge permits one corrective attempt after
missing or invalid citations, with fresh authorized evidence and the same
validator. Retry admission checks the active session, selected workspace,
history generation, connection, and remaining request budget (`120s` provider
timeout within the `300s` request budget).

### Final dashboard acceptance and citation/voice corrections (2026-12-12)

**Implemented:**
- Fixed a false positive in `_UNBRACKETED_CITATION_PATTERN` (`jarvis_core/rag.py`)
  where hyphenated alphanumeric identifiers (such as `M12-E` and `M03-B1`) matched
  the bare `[DM][0-9]+` citation check even alongside a valid `[D1]`/`[M1]`
  citation. Strict rejection remains in place for bare citations (`D1`, `M1`,
  `M12`), ranges (`D1-D2`, `D1-2`, `M12-D1`), prose references (`document D1`,
  `source 2`), and malformed or unissued brackets.
- Added static, server-authored failure-category codes (`unbracketed_reference`,
  `malformed_bracket`, `unissued_citation`, `missing_citation`) to guide the
  single corrective retry without echoing rejected model output.
- Updated `SPOKEN_REPLY_GUIDANCE` (`jarvis_core/voice.py`) to request concise
  spoken replies without unnecessary introductions and to handle misheard name
  transcripts (such as `Dorvis`) without refusing or correcting the user,
  preserving `sanitize_speech_text` normalization and all safety/authorization
  guarantees.

**Confirmed (Owner final dashboard acceptance passed — 2026-12-12):**
- Arabic and English local voice playback (Piper TTS).
- Automatic bilingual language switching.
- Explicit language override.
- Correct `teal` workspace knowledge answer with `[D1]`, both before and after
  bilingual conversation.
- Approved-folder creation (`mkdir`) and deletion (`rmdir`) via authenticated
  click confirmation, including disk verification.
- Independent workspace and conversation-mode selection.

**Deferred to M13:** Voice response brevity remains imperfect; further voice
quality and conversational refinement are deferred to M13 rather than claimed
as fully resolved. Speech normalization and existing safety/authorization
guarantees remain preserved.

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

## Consolidated M12 closure checklist

Distinguish **M12-E PR merge** (landing the M12-E implementation on `main` with
all fail-closed V1 security gates preserved) from **integrated M12 acceptance**
(verifying the M12-A through M12-E capabilities working together before closing
M12 as a whole).

### Stage A — M12-E merge readiness (`feature/m12-e-personal-assistant` → `main`)

| Gate | Status | Evidence / Remaining Action |
|---|---|---|
| Deterministic M12-E + RAG/memory/voice Python suites | **Passed (2026-12-12)** | Final regression verified on `feature/m12-e-personal-assistant`: M12-E + voice + RAG + memory + P2A chat suites pass with 0 failures (Windows symlink skips noted; Linux CI verifies those). |
| Dashboard Node UI suite & syntax checks | **Passed (2026-12-12)** | `node --test tests/*.test.mjs` passes; `node --check`, `py_compile`, and `git diff --check` exit 0. |
| Prior M12-D/E real acceptance evidence | **Preserved** | Owner reported Chromium, Windows fixture, approved-folder, and reminder scenarios passed; voice-authorization scenario remains failed/unpassed and is not relabeled. |
| Owner final dashboard acceptance (V1 voice + chat-mode routing + citations + folder actions) | **Passed (2026-12-12)** | Confirmed Arabic/English playback, automatic bilingual switching, explicit language override, cited `teal` `[D1]` before and after bilingual conversation, authenticated `mkdir`/`rmdir` with disk verification, and independent workspace/mode selection. Voice brevity refinement deferred to M13. |
| Explicit-file Git commit, PR #37 & CI | **Prepared (2026-12-12)** | Explicit reviewed M12-E manifest staged and pushed to `feature/m12-e-personal-assistant` (PR #37); CI verified on exact head SHA; merge awaits explicit owner authorization. |

### Stage B — Integrated M12 package status (M12-A through M12-E)

| Package | Merge Status | Current evidence / remaining gate |
|---|---|---|
| M12-A | Merged (`#33`) | Implemented project state/documentation and scoped permissions; see [M12-A](M12A_PROJECT_INTELLIGENCE.md). |
| M12-B | Merged (`#34`) | **Limited closure only.** Foundation implemented; live external delegation default-off (`HTTP 423`), live mutating execution disabled. Authenticated live provider execution, Codex credential isolation, live cancellation/termination verification, and independent security review remain blocked before production activation. See [M12-B](M12B_EXTERNAL_AGENT_INTEGRATION.md). |
| M12-C | Merged (`#35`) | **Scoped synthetic real acceptance passed.** Production execution remains disabled (`HTTP 423`), automatic task completion off, GitHub read-only/mock-only; all M09 production gates apply. See [M12-C](M12C_AUTONOMOUS_ENGINEERING.md). |
| M12-D | Merged (`#36`) | **Limited-scope merge GO** (27/27 deterministic). Synchronous DNS availability risk, owner real website acceptance (if not already satisfied in the M12-D/E run), and independent transport security review remain open before broader exposure. See [M12-D](M12D_ADVANCED_INTELLIGENCE.md) and [M12-D security review](M12D_SECURITY_REVIEW.md). |
| M12-E | Merged (`#37`, `a2df0023`) | Owner final dashboard acceptance and the post-merge integrated M12 acceptance passed. Voice authorization remains disabled for V1; authenticated click approval retained; voice brevity and performance refinement deferred to M13. See [M12-E Windows acceptance fixture](M12E_WINDOWS_ACCEPTANCE_FIXTURE.md). |

## Integrated M12 End-to-End Acceptance Plan (M12-A through M12-E)

Reuse verified per-package evidence rather than repeating expensive runs; execute
only the remaining cross-package owner checks needed to close M12 honestly:

1. **M12-A + M12-D + M12-C provenance chain (reused + light cross-check):**
   - *Reused:* M12-D deterministic acceptance (27/27, verifying M12-A project linking and commit-pinned M12-C plan provenance) and M12-C scoped real local acceptance (`PASS` at `950cb176`, `eval/.m12c-acceptance-real-5/evidence.json`).
   - *Remaining check:* None for M12 limited closure unless the owner wants one live dashboard walkthrough linking a synthetic repository report to a project; do not rerun Docker/Qwen M12-C acceptance.
2. **M12-B fail-closed boundary (reused):**
   - *Reused:* Unit/HTTP `HTTP 423` gate tests and live Docker Codex image canaries (`all_passed=True`).
   - *Remaining check:* Confirm default-off `HTTP 423` remains enforced during the integrated server run; do not attempt unisolated live external provider auth or paid delegation.
3. **M12-D + M12-E authorized browser/file/app/reminder flows (reused):**
   - *Reused:* Prior owner-reported M12-D/E real acceptance passes (Chromium origin-scoped inspect/action, isolated Windows WinForms fixture, approved-folder mutation, native reminder).
   - *Remaining check:* Do not rerun already-passed scenarios or the disabled voice-authorization scenario.
4. **M12-E natural conversation, workspace knowledge, audible TTS, and click approval (Passed — 2026-12-12):**
   - Owner confirmed on the live dashboard (`qwen3.5-4b`, Faster-Whisper Small, offline bilingual Piper TTS):
     1. Arabic and English local voice playback.
     2. Automatic bilingual language switching and explicit language override.
     3. **Workspace knowledge** cited retrieval (`teal` with `[D1]`), both before and after bilingual conversation.
     4. Independent workspace and conversation-mode selection.
     5. Structured preview + authenticated click confirmation (`mkdir` → `rmdir`), including disk verification.
   - *Deferred to M13:* Further voice brevity and conversational quality refinement.
5. **Post-merge integrated M12 cross-package acceptance (passed on merged `main`):**
   - **Offline integration:** On `a2df0023d3d2b957bdaae0c657ffebe54869053e`, the disposable single-session HTTP scenario passed **17/17** checks. It covered M12-A project/task creation and persistence; M12-D repository analysis linked to the project and digest-bound skill approval; M12-C execution and M12-B external delegation returning `HTTP 423`; M12-E cited `[D1]` retrieval and missing-evidence abstention without model calls; voice-action authorization returning `HTTP 409`; authenticated click-confirmed folder `mkdir`/`rmdir` with disk verification; and permission revocation failing closed across project and chat APIs. The owner acceptance database was not used.
   - **Live owner acceptance on merged `main`:** The owner confirmed conversational STT → Qwen3.5-4B → Piper TTS passed, authenticated click-confirmed `mkdir` passed, and disk verification of `m12-final-check` returned `True`.
   - **Historical evidence reused:** M12-C scoped real local acceptance passed at `950cb176`; M12-D deterministic acceptance passed 27/27; M12-E prior Chromium, Windows fixture, approved-folder, reminder, bilingual voice, citation, and folder-action evidence remains recorded above and in the package reports. These were not needlessly repeated for closure.
   - **Uninstrumented observation:** The owner observed approximately 10 seconds of initial voice response latency. This is not a failed acceptance criterion; record it for future M13 performance optimization. Voice brevity and conversational refinement remain deferred to M13.
   - **Closure boundary:** This integrated acceptance does not lift any production or external-service gate. Production execution remains `HTTP 423 real_execution_disabled`; live external delegation remains `HTTP 423 live_external_agents_disabled`; voice action authorization remains disabled (`HTTP 409`); M12-D independent transport review and broader-exposure requirements, same-user Windows reparse-race limitations, and other package-specific security gates remain open. M13 implementation and unrestricted production activation are outside this closure.

## Official limited-scope closure

**Status: Closed at limited scope (2026-12-12), on merged `main`
`a2df0023d3d2b957bdaae0c657ffebe54869053e`.** Integrated offline acceptance
passed 17/17 checks, and the owner completed the remaining live conversational
voice and authenticated folder-action checks on that same merged commit.
Historical package acceptance evidence is reused as identified above; expensive
model, Docker, and browser scenarios were not repeated unnecessarily.

The observed approximately 10-second initial voice response latency is
uninstrumented and deferred to M13 performance optimization. Voice brevity and
conversational refinement also remain deferred. Closure preserves, and does
not authorize bypassing, the M09/M12-C production execution gate, M12-B
external delegation gate, disabled voice-action authorization, M12-D website
exposure and independent-review restrictions, Windows reparse-race
limitations, or other package-specific security requirements. No M13
implementation or unrestricted production activation is included.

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
