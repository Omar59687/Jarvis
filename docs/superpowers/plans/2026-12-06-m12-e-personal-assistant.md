# M12-E Personal Assistant Implementation Plan

> **For agentic workers:** Implement natively in this session; do not delegate.

**Goal:** Add a permission-fenced personal-assistant foundation for authorized Windows actions, bounded browser/UI workflows, durable personal tasks/reminders/preferences, authenticated voice intent routing, and mission/orchestration links.

**Architecture:** Add a focused `jarvis_core.personal_assistant` module over existing `Database`, `ApprovedFileChangeService`, `VoiceService`, mission/orchestration, and authenticated loopback session services. UI and OS/browser adapters remain untrusted clients; capability authorization, approvals, audit, persistence, and restart recovery stay in trusted service code. Integrate only minimal dashboard affordances; do not redesign the UI.

**Tech Stack:** Python standard library, SQLite additive migration, existing Python HTTP service/dashboard, PowerShell acceptance runner. No new runtime dependency.

**Spec:** M12-E request in the owner task; constraints in `AGENTS.md`, `docs/ROADMAP.md`, and M12-A/B/C/D documentation.

## Global Constraints

- Preserve local-first operation and all existing M09, M11, M12-B/C/D, and GitHub gates.
- Never expose unrestricted shell, arbitrary computer control, credential extraction, continuous screen monitoring, or unattended consequential actions.
- Treat browser pages, model outputs, retrieved memories, and tool responses as untrusted.
- Use approved roots, canonical-path checks, current workspace/principal permissions, audit, preview, explicit approval, and cancellation.
- Keep deterministic acceptance isolated; real acceptance requires genuine owner authorization.
- Do not load models, start Docker, launch browser automation, install heavy dependencies, or run full local regression suites.

## Review Focus

- Permission revocation or workspace/principal substitution between preview and apply; test reauthorization at mutation.
- Symlinks/junctions and path traversal at approved-root edges; test fail-closed canonical containment.
- Replay, restart, and stale approvals; test one-use digest binding and recovery that never resumes actions.
- Prompt-injection-like browser/memory/model content; test it remains inert and cannot expand capabilities.
- Cancellation and consequential confirmation; test cancellation is terminal and missing confirmation denies.

---

### Task 1: Durable personal assistant core

**Files:**
- Create `jarvis_core/personal_assistant.py`
- Modify `jarvis_core/storage.py` with an additive schema migration
- Test `tests/test_m12e_personal_assistant.py`

**Interfaces:**
- Reuse `Database` workspace/principal permission checks and audit events.
- Persist scoped tasks, reminders, preferences, notification state, and approval-bound action records; recover in-flight actions as interrupted.

- [ ] Add focused tests for scope isolation, CRUD limits, reminder due/ack lifecycle, restart recovery, and audit redaction.
- [ ] Implement the minimal SQLite-backed service and rerun those tests.

### Task 2: Authorized action adapters

**Files:**
- Modify `jarvis_core/personal_assistant.py`
- Test `tests/test_m12e_personal_assistant.py`

**Interfaces:**
- Expose preview → exact digest-bound approval → apply for file mutations and consequential actions.
- Accept only named application registrations and structured UI controls; use injected platform adapters with deterministic fakes.
- Provide an isolated-browser adapter contract with exact approved origins and per-action confirmation; fail closed when no isolated browser runtime is configured.

- [ ] Test allowlist denial, traversal/reparse rejection, stale/replayed approval denial, cancellation, and inert hostile content.
- [ ] Implement bounded adapters and rerun focused tests without launching real automation.

### Task 3: Authenticated HTTP, voice, and workflow integration

**Files:**
- Modify `prototypes/m03_b1/service.py`, `prototypes/m03_b1/app.js`, and `prototypes/m03_b1/index.html`
- Test `tests/test_m12e_http.py` and `tests/test_m12e_personal_assistant.py`

**Interfaces:**
- Add authenticated, CSRF-protected personal task/reminder/preference/action routes using the existing paired principal and selected workspace.
- Route voice transcripts through an explicit deterministic intent parser; unsupported or consequential intents require preview and confirmation.
- Link authorized multi-step workflows to existing mission/orchestration records; do not create a second workflow engine.

- [ ] Test route authorization, voice intent routing, cancellation, and workflow binding with deterministic fakes.
- [ ] Implement minimal dashboard/conversational entry points and run focused tests.

### Task 4: Deterministic acceptance and milestone records

**Files:**
- Create `scripts/run_m12e_acceptance.ps1`
- Create `docs/M12E_PERSONAL_ASSISTANT.md`
- Modify `docs/ARCHITECTURE.md`, `docs/DECISIONS.md`, `docs/ROADMAP.md`
- Create/modify consolidated M12 A–E acceptance checklist documentation

- [ ] Add deterministic mode covering supported capability contracts, permissions, cancel/restart, reminders, voice routing, and multi-step linkage; test the runner's fail-closed real-mode gate.
- [ ] Add a separate real mode requiring an exact owner authorization phrase, isolated setup, bounded evidence, and cleanup; do not execute it here.
- [ ] Record measured limitations, outstanding M12-B/M12-D gates, and exact owner-run command.

### Task 5: Security review and delivery

**Files:**
- Review full diff and focused tests; add `docs/M12E_SECURITY_REVIEW.md`

- [ ] Run focused Python/Node checks and deterministic acceptance only.
- [ ] Review authorization callsites, migration/recovery, mutation approval, audit redaction, and blast radius.
- [ ] Commit and push the feature branch; do not merge or start M13.
