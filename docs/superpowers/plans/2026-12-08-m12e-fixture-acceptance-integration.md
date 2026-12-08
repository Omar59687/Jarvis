# M12-E Fixture Acceptance Integration Implementation Plan

> **For agentic workers:** implement natively in this session; do not delegate.

**Goal:** Replace the real acceptance runner's arbitrary Windows application prompt with the previously verified, digest-bound isolated fixture.

**Architecture:** Keep the existing scenario coordinator and `WindowsApplicationAdapter` ownership model. Register only the fixed inbox PowerShell executable and documented fixed arguments; include fixture path, arguments, and source SHA-256 in the `windows_app` scenario binding. Use a fixed UIA inspection command scoped to the returned PID to prove counter `0 → 1` before graceful adapter close.

**Tech Stack:** Python standard library, existing M12-E adapters, Windows PowerShell/.NET desktop components; no new dependencies.

**Spec:** User request “M12-E — Fixture Acceptance Integration” and [M12-E Windows acceptance fixture](../../M12E_WINDOWS_ACCEPTANCE_FIXTURE.md).

## Global Constraints

- Preserve Chromium PASS evidence and only rerun failed/incomplete Windows fixture scenarios on resume.
- Do not accept arbitrary PowerShell commands, application paths, or process arguments.
- Keep direct-child PID ownership and owner confirmations.
- Do not add production capabilities, dependencies, bypasses, or full acceptance runs.

## Review Focus

- Fixture source changes after approval: recompute and reject a source digest mismatch before launch.
- Changed fixture binding during resume: preserve Chromium PASS and request fresh approval only for failed Windows scenario.
- Missing/duplicate window, button, or counter: fail closed, then gracefully close the owned child.
- Counter not advancing after InvokePattern: fail the scenario and still close the child.
- Caller-supplied application executable/arguments: remove CLI/prompt surfaces and reject legacy option.

---

### Task 1: Bind trusted fixture registration to the owner-approved scenario

**Files:**
- Modify: `scripts/m12e_acceptance.py`
- Test: `tests/test_m12e_acceptance_runner.py`

- [x] Test fixed executable, argument tuple, fixture source path, and source digest in the scenario binding.
- [x] Verify a changed source digest changes approval scope and Chromium PASS remains skipped on resume.
- [x] Remove the arbitrary executable argument and register only the fixed fixture.

### Task 2: Verify invocation and lifecycle against the owned PID

**Files:**
- Modify: `scripts/m12e_acceptance.py`
- Modify: `acceptance/windows/M12EAcceptanceFixture.ps1`
- Test: `tests/test_m12e_acceptance_runner.py`

- [x] Test exact-PID UI inspection and counter `Invocation count: 0` → `Invocation count: 1`.
- [x] Test UI failure and counter mismatch still request graceful close of the registered child.
- [x] Implement fixed-command UIA counter inspection and adapter Invoke/close sequence.

### Task 3: Update real-mode inputs, evidence, and resume documentation

**Files:**
- Modify: `scripts/run_m12e_acceptance.ps1`
- Modify: `docs/M12E_PERSONAL_ASSISTANT.md`
- Modify: `docs/M12E_WINDOWS_ACCEPTANCE_FIXTURE.md`
- Test: `tests/test_m12e_acceptance_runner.py`

- [x] Remove the application path prompt and caller-supplied executable argument.
- [x] Document the exact `-Resume` command and remaining required target/model/approval inputs.
- [x] Run focused acceptance-runner tests and review the scoped diff; do not run full acceptance.
