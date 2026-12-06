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
Production `apply_action` has two authenticated HTTP entry points (click-confirm
and voice-confirm) and focused service tests; both dispatch only via the trusted
server registry.

The focused acceptance suite covers browser isolation policy with injected
Playwright runtime, path validation/recovery with synthetic temp roots, voice
challenge replay denial, exact action confirmation, native-notifier payload
through a fake runner, and authenticated HTTP behavior. These tests do not
prove live Chromium/Windows sandboxing, same-user path race resistance, actual
microphone recognition, or native toast display. See
[M12-E implementation](M12E_PERSONAL_ASSISTANT.md) for current command results.
