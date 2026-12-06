# M12-E Differential Security Review

**Review scope:** Changes from baseline `f2d8b6b59c4ad4348ed9ed06c3398d49ac396f84` on `feature/m12-e-personal-assistant`.

**Coverage:** Focused review of new schema, `PersonalAssistantService`, new authenticated routes, tests, and runner. This is not an independent security certification or review of the entire Jarvis codebase.

## Findings

### High — Real action adapter contract is not safe for client exposure

`PersonalAssistantService.apply_action` accepts a Python callback and executes it after digest/permission checks. The current HTTP API does not expose this method, which prevents direct model/client callback selection. Any future endpoint must dispatch to a server-owned fixed adapter registry, recheck authorization immediately before mutation, bind approval to the exact rendered preview and trusted user confirmation, and never deserialize callback names from a request.

### Medium — Task completion and reminder acknowledgement are distinct state changes

Reminder acknowledgement clears `due_at`; it does not complete or delete the task. This is intentional in the current foundation, but callers must not represent reminder acknowledgement as task completion.

### Medium — Notification preferences do not deliver notifications

The preference records consent only. No scheduler, tray bridge, background worker, or OS notification delivery is wired. Treating it as delivery would be misleading.

### Medium — “Real acceptance” is a fail-closed placeholder

The real runner requests an exact authorization phrase but then stops because isolated browser and Windows UI adapters are absent. No real action can be tested or accepted by this implementation.

## Positive controls observed

- Additive schema uses principal/workspace keys and checks current READ/WRITE permissions in service methods.
- HTTP entry points reuse paired-session, selected-workspace, same-origin, and CSRF enforcement.
- Mutating action records bind canonical request SHA-256 and are single-use; cancellation and restart interruption prevent automatic execution.
- Audit metadata contains action kind/digest or due-time presence, not task details or request bodies.
- Voice intents are fixed-pattern and unsupported text maps to `unsupported`.
- No arbitrary command, credential access, model-invocation, browser launch, or network code was added.

## Verification and remaining gaps

Focused unit, HTTP, and storage migration tests ran; see the implementation acceptance report. No live UI/browser/Windows action was performed. Workspace/path symlink behavior for new file operations is not applicable because file operations are not implemented. The broad M12-E acceptance criteria are not met; M12-E remains partial.
