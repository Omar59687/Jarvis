# M12-E Differential Security Review

**Review scope:** Follow-up changes from `6da1f00c12e4e2b55322444e3c80cfade97c1179` on `feature/m12-e-personal-assistant`, compared against baseline `f2d8b6b59c4ad4348ed9ed06c3398d49ac396f84`.

**Coverage:** Focused review of Playwright, action dispatch/voice challenge, approved-root files, native notifications, authenticated routes, and acceptance scripts. This is not independent security certification. No live browser/UI/toast action was performed.

## Findings

### High — Approved-root operations are not an OS-enforced same-user sandbox

`ApprovedFolderMutationAdapter` resolves an active approved root, rejects
traversal and reparse components, rechecks the target immediately before use,
limits content to small UTF-8 text, and replaces files atomically in the same
directory. The checks are still Python path-based; a same-user process can race
a Windows reparse-point replacement between the final check and filesystem
operation. Operations are limited to write/delete and one-level empty-directory
create/remove, never recursive deletion. Do not treat this as protection from a
hostile process under the same Windows account.

### High — Playwright site JavaScript runs in Chromium

The adapter restricts all HTTP(S) requests and WebSockets to the exact approved
M12-D HTTPS origin, validates/pins a public DNS address, enables Chromium's
sandbox, creates a fresh context without cookies/storage/permissions/downloads
or service workers, limits structured steps/requests/time, and closes the
browser/context in `finally`. The target site's JavaScript still executes as
ordinary browser content. This is not a separately verified OS sandbox.

### Medium — Live Chromium and Windows platform behavior remain unverified

The owner explicitly prohibited live browser sessions in this task. Browser
acceptance uses injected runtime fakes; Windows launch/UIA and notification
tests use fake process/runner seams. The Playwright package/Chromium runtime
were installed, but neither Chromium nor a real app/window/notification was
launched. The M12-D synchronous DNS resolver can also outlast request deadlines.

### Medium — App grants are trusted-construction only

The app catalog is empty by default. Registered absolute executable paths and
fixed arguments must be injected by trusted server construction. Client/model
input cannot register an executable or select a callback. Action review binds
the exact request digest and click/one-use voice phrase; voice phrase is not
speaker biometric verification.

### Medium — Native toast depends on Windows PowerShell/WinForms availability

The notifier uses a fixed non-interactive PowerShell script, passes title/body
as JSON stdin, and uses `shell=False`. It is called only after persisted
workspace/principal opt-in and due-time checks. The actual tray balloon display
was not tested on this host, and notification processing stops when the Jarvis
backend stops.

Because the Windows shell and SQLite do not share a transaction, a crash after
the balloon is displayed but before `notification_sent_at` commits can produce
one duplicate reminder after restart. Delivery is at-least-once across that
failure window; it does not mark a task completed.

## Positive controls

- Schema migrations v26/v27 bind one-use voice confirmation hashes and
  deduplicate native reminder delivery; v28 keeps browser fill values
  process-local and marks affected previews non-resumable after restart.
- Confirmation/dispatch rechecks READ/WRITE in the trusted service; bounded
  action execution is serialized against permission revocation.
- Browser routing validates current workspace/principal origin grants for
  browser requests and WebSockets; snapshots are returned as explicitly
  untrusted text and dashboard code uses `textContent`.
- Folder mutation requires an active `approved_roots` record, exact before
  snapshot, secret-pattern filtering, small file/empty-directory bounds, and
  explicit digest-bound approval. Recovery is inspection plus a new approval,
  never automatic replay/rollback.
- Voice WAV and transcript are not persisted. Only a one-use phrase digest is
  retained, and cleared upon approval/cancellation/expiry.
- No model, external agent, arbitrary shell, credential extraction, or personal
  browser profile access was added. M09, M11, M12-B/C/D, and GitHub gates remain.

## Differential context and verification

The follow-up adds the browser adapter, file adapter, native notifier, and
authenticated routes; no pre-existing execution restrictions were removed.
The original implementation exposed click-confirm and voice-confirm.
The V1 follow-up below disables voice confirmation. Click-confirm dispatches
only via the trusted server registry.

The focused acceptance suite covers browser isolation policy with injected
Playwright runtime, path validation/recovery with synthetic temp roots, voice
challenge replay denial, exact action confirmation, native-notifier payload
through a fake runner, and authenticated HTTP behavior. These tests do not
prove live Chromium/Windows sandboxing, same-user path race resistance, actual
microphone recognition, or native toast display. See
[M12-E implementation](M12E_PERSONAL_ASSISTANT.md) for current command results.

## V1 voice authorization follow-up (2026-12-09)

The V1 decision disables voice authorization at both the trusted
`PersonalAssistantService` method and authenticated HTTP route. The route
requires the existing authenticated WRITE context, consumes/discards only the
bounded request body, then returns HTTP 409 before invoking STT or dispatch.
Ordinary voice transcription remains on the authenticated conversational path.
Click confirmation remains the only action-approval route. Focused regression
tests cover the disabled voice path and retained click path; they do not
establish acoustic reliability. The previous real voice-authorization
scenario remains failed/unpassed.

## Owner acceptance defect correction

The dashboard chat route opts into one corrective generation for a missing or
invalid citation. Document-only RAG and other callers retain their existing
single-attempt behavior. Each attempt retrieves authorized evidence for the
same workspace, checks workspace READ before and after inference, and uses
the existing strict citation parser. The retry supplies no rejected answer
text to the provider. Regression coverage includes a second invalid answer,
access revoked during retry, and a source removed before retry.

The final review reproduced a second inference after workspace deselection
and a retry without a full provider timeout remaining. The HTTP route now
checks the live session, workspace, history generation and socket before
admitting another inference. It starts a retry only when the configured
provider timeout fits in the remaining 300-second budget. This is an admission
check. Active inference still follows the provider's timeout and cancellation
semantics.

The language hint is derived from the current user message. It carries no
authority over workspace selection, retrieval, sessions, or action approval.
The Piper encoding setting applies only to its child process. The existing
authenticated synthesis and click-confirmation routes retain their existing
authorization checks.

The principal residual risks are a second provider wait on citation failure
and a model that still fails the citation or language instruction. Citation
validation checks the form and origin of each label. Evaluating whether a
claim follows from its cited passage and listening to Arabic synthesis remain
part of live acceptance.

The review also confirmed that the digest covers the requested file operation
and its preview state. The existing approved-root, empty-directory and
reparse-point checks remain in place. Same-user path replacement between
validation and filesystem mutation remains a documented Windows limitation.

### Citation validator and voice guidance update (2026-12-12)

Differential review of the 2026-12-12 follow-up (`jarvis_core/rag.py`,
`jarvis_core/voice.py`, `tests/test_rag.py`, `tests/test_voice.py`):

- `_UNBRACKETED_CITATION_PATTERN` excludes only trailing hyphenated
  alphabetic suffixes (`-[A-Za-z]`) on the `[DM]\s*#?\s*[0-9]+` branch so
  hyphenated domain identifiers (`M12-E`, `M03-B1`) no longer trigger false
  rejections alongside valid `[D#]`/`[M#]` citations. Bare labels (`D1`,
  `M1`, `M12`), citation ranges (`D1-D2`, `D1-2`, `M12-D1`), prose source
  references (`document D1`, `source 2`), and malformed/unissued brackets
  remain strictly rejected.
- `InvalidCitationError.reason_code` carries only static server-authored
  categories (`unbracketed_reference`, `malformed_bracket`,
  `unissued_citation`, `missing_citation`) to select targeted corrective retry
  guidance without echoing rejected model output.
- `SPOKEN_REPLY_GUIDANCE` carries no authorization authority. Speech
  normalization (`sanitize_speech_text`) and all workspace READ/WRITE,
  session, CSRF, voice-authorization-disabled (`HTTP 409`), and
  execution-disabled (`HTTP 423`) boundaries remain intact.
- LM Studio `/api/v1/chat` rejects `response_format` (`HTTP 400`), so
  provider-side structured output is not relied upon. Voice response brevity
  remains imperfect and further voice/conversational refinement is deferred to
  M13.

### Intended M12-E commit files

Stage the M12-E, voice-diagnostic and holdout ignore rules in `.gitignore`.
The added `eval/.m12c-acceptance-real-*/` rule belongs to M12-C and can stay
outside this commit. The Phase F files listed here are historical source
and test support, with the dashboard integration deferred.

```text
.gitignore
docs/ARCHITECTURE.md
docs/DECISIONS.md
docs/M12E_PERSONAL_ASSISTANT.md
docs/M12E_SECURITY_REVIEW.md
docs/M12E_VOICE_RELIABILITY_PILOT.md
docs/P2A2_EVIDENCE_CHAT.md
docs/P2A4_CONNECTED_UI.md
docs/ROADMAP.md
docs/deferred/M12E_PHASE_F_PANEL.html
docs/deferred/M12E_PHASE_F_UI.patch
docs/superpowers/plans/2026-12-08-m12e-voice-reliability.md
jarvis_core/personal_assistant.py
jarvis_core/personal_files.py
jarvis_core/rag.py
jarvis_core/voice.py
prototypes/m03_b1/app.js
prototypes/m03_b1/chat-ui-state.mjs
prototypes/m03_b1/chat.css
prototypes/m03_b1/index.html
prototypes/m03_b1/service.py
prototypes/m03_b1/voice-evaluation.mjs
prototypes/m03_b1/voice-ui-state.mjs
tests/chat_ui_state.test.mjs
tests/test_m03_b1_local_chat.py
tests/test_m03_c1_local_voice.py
tests/test_m03_p2a_chat.py
tests/test_m12e_http.py
tests/test_m12e_personal_assistant.py
tests/test_rag.py
tests/test_voice.py
tests/voice_ui_state.test.mjs
```

**Status (2026-12-12):** Owner final dashboard acceptance passed. Post-commit
CI verification on PR #37 and explicit owner merge approval remain. No
acceptance artifacts, local databases, recordings, model assets or evaluation
fixtures belong in the commit.
