# M12-B — Live External Agent Integration & Orchestration

**Status:** **Implemented** on branch `feature/m12-b-external-agent-integration` (based on verified `main` commit `a378fdbfa18c331e04e4a6ef9f3af44ebce621fa`).

## 1. Verified T3 Code Version & Interface

Verified directly against the locally installed CLI (`C:\Users\omar2\.t3\bin\t3.cmd`, `t3 v0.1.12`):

- **Supported subcommands:** `t3 project add|remove|rename`, `t3 thread start|send|show|list`, `t3 workflow start|show|cancel|signal|withdraw`, `t3 status`.
- **Prompt delivery:** `t3 thread start [flags] <project> -` reads the structured task prompt from **stdin**, avoiding sensitive project data in command-line arguments.
- **Structured output:** `--output-schema <file>` and `--json` are supported on `t3 thread start` and `t3 thread send`; `--json` is supported on `t3 thread show`, `t3 workflow start`, `t3 workflow show`, and `t3 workflow cancel`.
- **Idempotency:** `t3 workflow start --key <idempotency_key>` provides native run idempotency.
- **Verified limitations:**
  1. `t3 thread` exposes **no** CLI cancellation or interrupt subcommand (`thread_cancel_cli=False`); `t3 workflow cancel` + `t3 workflow show --json` is required for independently confirmed CLI cancellation.
  2. Neither `t3 thread start` nor `t3 workflow start` enforces an OS-level security sandbox via CLI flags; `--worktree` creates a Git worktree only (`os_sandbox_enforced_by_cli=False`).
  3. Provider authentication and billing/quota enforcement remain under the user's configured T3 Code provider instances; unknown monetary cost is represented as `None` (never `0.0`).

## 2. Adapter & Orchestration Architecture

- **`jarvis_core/t3_code_adapter.py`**:
  - `T3CodeCliAdapter`: allowlisted executable resolution (`t3`, `t3.cmd`, `t3.exe`, `t3.ps1`), `shell=False` subprocess execution, strict option-injection rejection, bounded output (`512 KiB`) and timeouts, structured failure classification (`auth_failure`, `quota_exhausted`, `context_length_exceeded`, `provider_unavailable`, `invalid_json`, `missing_session_id`, `timeout`, `cli_error`), and honest cancellation reporting.
  - `ExternalProviderRegistry`: tracks provider availability states (`installed`, `configured`, `authenticated`, `available`, `unavailable`, `rate_limited`, `disabled_by_policy`) and deterministic policy-bound routing (`recommend_provider`) that never silently falls back to an unapproved external destination.
  - `OpenCodeAdapterFoundation`: detects installed `opencode v2.3.0` (`is_live=False`, `status="installed"`); live bidirectional ACP integration and isolation verification remain deferred.
- **`jarvis_core/external_delegation.py`**:
  - `ExternalDelegationService`: opt-in (`live_external_agents_enabled=False` by default -> HTTP 423), single active session by default (`max_concurrent_sessions=1`), live mutating mode disabled by default (`live_mutating_enabled=False` without verified OS sandbox).
  - Full durable lifecycle persisted in additive SQLite schema `v22` (`external_agent_providers`, `external_agent_sessions`, `external_agent_session_events`): `pending_approval`, `authorized`, `submitting`, `running`, `waiting_for_provider`, `cancelling`, `cancelled`, `result_received`, `failed`, `timed_out`, `interrupted`, `quarantined`, `awaiting_verification`.

## 3. Authorization, Isolation, Cancellation & Recovery

- **Authorization binding:** `authorize_delegation` requires explicit owner confirmation (`confirmed=True`), exact `contract_sha256` match, current `task_revision`, enabled owner provider policy, explicit `allow_billable_confirmed=True` for billable providers, and bounded expiry (`60..3600s`). All checks are re-verified immediately before submission.
- **Context disclosure policy:** Context packages are built via M12-A bounded retrieval (`untrusted_data=True`), explicitly excluding `eval/holdouts/`, `.git/`, `.env`, unrelated projects, personal memories, and full conversation histories.
- **Artifact validation:** `validate_and_record_artifacts` independently verifies allowed file scope, SHA-256 digests, path traversal/absolute paths, symlinks/junctions, binary files, secret-like material, and size/count caps. Canonical repositories are never mutated.
- **Cancellation:** Distinguishes `requested`, `acknowledged`, `confirmed`, and `unconfirmed`. Unconfirmed cancellation (including `t3 thread` mode) automatically **quarantines** the session and blocks artifact ingestion.
- **Restart recovery:** `recover_after_restart()` runs automatically at `LocalChatServer` startup, moving `submitting`/`cancelling` sessions to `quarantined` and `running`/expired-`authorized` sessions to `interrupted`. Expired authorizations are never reused and no task is automatically resumed or resubmitted.

## 4. Trusted Verification Boundary

- `ProjectIntelligenceService.record_task_verification` now rejects `provenance="verified_execution"` (`AccessDenied` / HTTP 403 over HTTP).
- `verified_execution` records can only be created via the dedicated internal `record_trusted_execution_verification(verifier: TrustedExecutionVerifier, ...)` path with a process-local non-exportable verifier handle and explicit `task_revision` binding.
- External-agent results always enter as untrusted `agent_report` evidence and keep the session in `awaiting_verification`; external agents can never mark a project task `completed`.

## 5. HTTP API & Dashboard Integration

Authenticated, workspace-scoped, CSRF-protected routes in `prototypes/m03_b1/service.py`:

- `GET/POST /api/v1/external-agents/providers`
- `POST /api/v1/external-agents/propose-next`
- `GET/POST /api/v1/external-agents/sessions`
- `GET /api/v1/external-agents/sessions/<id>`
- `POST /api/v1/external-agents/sessions/<id>/authorize`
- `POST /api/v1/external-agents/sessions/<id>/start`
- `POST /api/v1/external-agents/sessions/<id>/cancel`
- `POST /api/v1/external-agents/sessions/<id>/revoke`

A minimal bilingual External Agent Delegation panel (`#external-delegation-panel`) is integrated into `prototypes/m03_b1/index.html` and `prototypes/m03_b1/app.js` for project/task/provider selection, disclosure preview, authorization, start, cancellation, and session inspection.

## 6. Live Acceptance Evidence & Deferred M12-C Work

- **Verified live without paid quota consumption:**
  - `T3CodeCliAdapter().detect_version()` verified `t3 v0.1.12` at `C:\Users\omar2\.t3\bin\t3.cmd`.
  - `OpenCodeAdapterFoundation().detect_status()` verified `opencode v2.3.0` (`is_live=False`).
  - Live failure probe (`t3 thread show --json nonexistent-m12b-probe-id`) cleanly classified as `cli_error`.
  - Controlled restart recovery verified via automated tests.
- **Mandatory Safety Preflight (2026-12-02) — Live Tests A & C Blocked Fail-Closed (Zero Sessions Dispatched):**
  - Owner authorized up to 2 bounded synthetic Codex sessions through T3 Code subject to a mandatory safety preflight requiring an enforced read-only execution boundary and verified Windows subprocess safety.
  - **Blocker 1 (No enforced read-only execution boundary):** Inspected `t3 policy show`, `t3 policy settings`, `t3 thread start --help`, and `orchestrator_capabilities`. No managed policy is installed; the running T3 Code server uses `defaultRuntimeMode = "full-access"`; `t3 thread start` exposes no `--runtime-mode`, `--sandbox`, or `--read-only` flag; and T3 Code does not enforce an OS-level sandbox preventing a Codex thread from accessing unrelated host files, credentials, or repositories.
  - **Blocker 2 (Windows `.cmd` batch-launcher subprocess hazard):** Inspected `C:\Users\omar2\.t3\bin\t3.cmd`. It is a `.cmd` batch wrapper that invokes `T3 Code (Beta).exe` with `ELECTRON_RUN_AS_NODE=1` and `resources\server.asar\apps\server\dist\bin.mjs`. On Windows, `subprocess.run(..., shell=False)` still delegates `.cmd`/`.bat` scripts to `cmd.exe /c` (batch metacharacter-interpretation risk).
  - **Blocker 3 (Workflow cancellation unavailable in current server config):** `t3 policy settings` reports `workflowsEnabled = false`, and `t3 thread` has no CLI cancellation subcommand, so independent CLI cancellation confirmation is unavailable on the current server configuration.
  - **Result:** Per fail-closed preflight rules, **0 live sessions were dispatched** and **0 subscription/API usage was consumed**. Default-off configuration (`live_external_agents_enabled=False`, `live_mutating_enabled=False`) remains intact.
- **Live Test B (Controlled mutating implementation):** Remains **NO-GO / disabled** until an independently verified OS sandbox wraps external-agent execution.
- **Minimum Safe Remediation before Live Acceptance:**
  1. Harden `T3CodeCliAdapter` on Windows to reject `.cmd`/`.bat`/`.ps1` batch wrappers and invoke the verified native PE executable (`T3 Code (Beta).exe` with `ELECTRON_RUN_AS_NODE=1` and pinned `bin.mjs` entrypoint, or a native `t3.exe`) directly via `shell=False`.
  2. Run the external coding agent inside an independently enforced OS isolation boundary (e.g., Windows Sandbox / Hyper-V VM / verified restricted container with read-only mount of only the synthetic target repo and zero host credential access) OR wait for an upstream T3 Code CLI release with an independently verified read-only OS sandbox flag and managed policy enforcement.
  3. Enable `workflowsEnabled = true` with a registered bounded workflow (or upstream `t3 thread interrupt` CLI support) if confirmed CLI cancellation is required.
- **Deferred to M12-C:** Full autonomous implementation/test/repair loop, controlled GitHub write operations (commits/PRs), independent trusted sandbox runner integration, and live OpenCode ACP client.
