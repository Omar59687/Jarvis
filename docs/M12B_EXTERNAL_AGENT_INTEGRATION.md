# M12-B — External Agent Integration Foundation

**Status:** **Implemented as an integration foundation; limited closure only.** This milestone does not claim authenticated live provider execution. Branch `feature/m12-b-external-agent-integration` is based on `main` commit `a378fdbfa18c331e04e4a6ef9f3af44ebce621fa`.

## Closure Scope and Evidence

- **Implemented:** Native T3 Code launcher hardening and `T3CodeCliAdapter`; containerized Codex adapter and direct Codex CLI feasibility/image foundation; digest-pinned Codex image definition; Docker isolation runner, internal network and allowlist proxy; external provider registry; durable authorization/budget/session lifecycle, progress, cancellation, quarantine and trusted reconciliation; artifact validation; trusted execution verification boundary; OpenCode integration foundation; and the external-agent dashboard. These capabilities remain in the codebase for future activation.
- **Unit-tested:** Adapter contracts and fail-closed behavior, provider authorization and budget controls, artifact validation, quarantine/reconciliation, HTTP gates, dashboard/service behavior, and mocked container controls have focused and historical regression evidence in the repository. Unit/mocked tests do not establish production isolation or authenticated provider behavior.
- **Previously Docker-verified:** The documented M09 and M12-B container canaries verified non-root execution, read-only roots, no host mounts, internal-only networking, proxy allowlisting, cleanup, and the pinned Codex image's basic isolation probes. These are canary results, not authenticated delegation tests.
- **Unverified:** Authenticated provider dispatch, live progress/result persistence and dashboard flow, and live cancellation/remote termination under actual provider execution.
- **Blocked for production activation:** T3 Code filesystem isolation and reliable cancellation; Codex subscription credential isolation; a restricted owner authentication launcher; live Test A (authenticated external delegation); live Test C (cancellation and termination verification); and independent security review before production activation. No real provider credentials were requested or accessed, and no unsupported authentication mechanism is approved.

**Final gates remain enforced:** live external delegation is opt-in and disabled by default (HTTP 423); live mutating external execution is disabled; external `agent_report` evidence cannot establish trusted completion; unresolved quarantined sessions retain their concurrency restriction until trusted reconciliation; M09 production execution remains HTTP 423; M11-A workflow diagnosis remains HTTP 503; and GitHub access remains read-only. No automatic completion, merge, deployment, or unauthorized spending is enabled.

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

## 6. Blocker Remediation, Direct Codex Feasibility & Live Acceptance Status

- **Remediation 1 — Native PE Windows Launcher (COMPLETED & VERIFIED LIVE):**
  - `T3CodeCliAdapter` now unconditionally rejects `.cmd`, `.bat`, `.ps1`, `.vbs`, `.wsf`, and `.hta` wrappers (eliminating Windows `cmd.exe` batch metacharacter-injection risk).
  - Auto-resolves and validates the native PE executable `C:\Users\omar2\AppData\Local\Programs\t3code\T3 Code (Beta).exe` with pinned `resources\server.asar\apps\server\dist\bin.mjs` inside the same installation boundary, `shell=False`, stdin (`-`) prompt delivery, and a narrowly controlled subprocess environment (`_SAFE_ENV_KEYS` + `ELECTRON_RUN_AS_NODE=1` + `T3CODE_HOME`, stripping unrelated host secrets such as `GH_TOKEN`).
  - Verified live (non-billable): `detect_version()` -> `t3 v0.1.12` (`native_pe_launcher=True`), `probe_status()` -> `returncode=0`, `probe_help()` -> `returncode=0`, malformed option-injection probe -> rejected.
- **Remediation 2 — Concurrency & Unconfirmed-Cancellation Hardening (COMPLETED):**
  - `ExternalDelegationService.start_session()` now re-verifies `authorization_sha256` before submission and counts `quarantined` sessions toward the single-session concurrency cap, blocking additional live submissions while an unconfirmed-cancelled session may remain active remotely.
  - Added `reconcile_quarantined_session()` and `POST /api/v1/external-agents/sessions/<id>/reconcile` requiring explicit owner confirmation before releasing the concurrency reservation (artifacts remain `rejected`).
- **T3 Code Managed Policy & Direct Codex (`codex-cli 0.172.0`) Feasibility Findings:**
  - **T3 Code (`v0.1.12`):** `t3 policy show` confirms no managed policy is installed; `defaultRuntimeMode = "full-access"`; `workflowsEnabled = false`; `t3 thread start` has no `--sandbox` or `--read-only` flag; and T3's runtime modes (`approval-required`, `auto-accept-edits`, `auto`, `full-access`) do not enforce an OS read-only isolation boundary on Windows 11 Home.
  - **Direct Codex (`codex-cli 0.172.0`):** `codex.exe` is present inside T3's managed tool directory (`~/.t3/tools/codex/0.172.0/bin/codex.exe`), supports `codex exec -s read-only -C <dir> --output-schema <file> --ignore-user-config --ephemeral -`. However, on **Microsoft Windows 11 Home** (which lacks Windows Sandbox and Hyper-V), Codex's `--sandbox read-only` restricts filesystem **writes**, not **reads** of unrelated host files owned by the same user (`eval/holdouts/`, other repositories); additionally, invoking direct Codex requires separate owner authorization and independent authentication without extracting T3's credentials.
- **Remediation 3 — Containerized Isolation Stack & Live Canary Verification (COMPLETED & VERIFIED ON DOCKER DESKTOP `29.9.3`):**
  - Implemented `jarvis_core/container_agents.py` (`ContainerIsolationSpec`, `ContainerizedAgentRunner`, `ContainerizedCodexAdapter`, `validate_outbound_allowlist`) reusing M09's `PINNED_PYTHON_IMAGE` (`sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b`), `_validate_snapshot()` PAX tar stream (zero host bind mounts), `_docker_env()`, and non-root/read-only/cap-drop/no-new-privileges containment.
  - Enforces outbound network isolation using an `--internal` Docker bridge network (no default gateway) paired with a non-root, read-only, `64 MiB`-capped stdlib CONNECT allowlist proxy sidecar that permits only exact HTTPS (`:443`) allowlisted hosts (`api.openai.com`) and rejects private/loopback/link-local IPs.
  - **Live Docker Desktop Canary Evidence (2026-12-03, zero external provider calls, zero paid quota consumed):**
    - `non_root_uid=65532`, `read_only_root=True`, `zero_host_mounts=True`, `root_write_blocked=True`, `host_canary_inaccessible=True`, `direct_internet_blocked=True`, `proxy_disallowed_host_blocked=True` (`github.com:443` → `403`), `proxy_host_loopback_blocked=True` (`127.0.0.1:443` → `403`), `cleanup_verified=True` (`0` residual containers, `0` residual networks), `all_passed=True`.
    - **Measured resource usage:** Agent container `6.47 MiB` (`6,783,238` bytes); Docker Desktop + WSL2 engine startup reduced host free RAM from `5,959 MiB` to `3,127 MiB` (`~2,832 MiB` WSL2 VM overhead); canary execution delta was `72 MiB` (`3,127 MiB` → `3,055 MiB` free on `15,676 MiB` host).
  - Hardened `ExternalDelegationService.reconcile_quarantined_session()` to require structured `termination_evidence` (`local_container_terminated=True`, `container_cleanup_verified=True`, `remote_execution_stopped=True`, valid `evidence_source`, and 64-char hex `evidence_digest`) rather than a bare confirmation flag.
- **Remediation 4 — Digest-Pinned Linux Codex Image, Live Codex Image Canaries & Trusted Reconciliation Receipts (COMPLETED):**
  - Added `docker/codex-sandbox/Dockerfile` pinning:
    - Base image: `node@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb` (`node:22-slim`)
    - Package: `@openai/codex@0.173.0` (`Apache-2.0`, npm provenance attestations verified, integrity `sha512-DmeLXq5gNEktKqi4k3/VolB8oS5g36gtGbd5Oovuwj7wk5pRbtRb90KOvtUz4+2nZPh2GKC0apNxkVyYz/OD1A==`)
    - Built image tag & immutable ID: `jarvis-codex-sandbox:0.173.0` (`sha256:7afc7e6647fc10a3290435dfbb9aab4b9e1c828c58a2cc9237f9ac3639c5c56f`).
  - **Live Codex Image Canary Evidence (`ContainerizedAgentRunner.run_codex_image_canaries()`, zero provider calls, zero paid quota):**
    - `codex_version="codex-cli 0.173.0"`, `non_root_uid=65532`, `read_only_root=True`, `zero_host_mounts=True`, `root_write_blocked=True`, `host_canary_inaccessible=True`, `auth_separate_from_workspace=True`, `direct_internet_blocked=True`, `proxy_disallowed_host_blocked=True`, `proxy_host_loopback_blocked=True`, `cleanup_verified=True` (`0` residual containers, `0` residual networks), `measured_memory_bytes=10165944` (`~9.69 MiB`), `all_passed=True`.
  - **Quarantine Reconciliation Hardening:** Replaced caller-supplied `termination_evidence` with process-local HMAC-signed `TrustedReconciliationReceipt` (`jarvis_core/external_delegation.py`). HTTP `/reconcile` now calls `verify_and_reconcile_quarantined_session()`, which actively queries the adapter and retains quarantine (`HTTP 409`) whenever remote termination cannot be independently confirmed.
  - **Subscription Authentication (ChatGPT Device Auth — Zero API Key Needed):**
    - Verified `codex login --device-auth` is natively supported in `codex-cli 0.173.0`.
    - Created dedicated isolated Docker volume `jarvis-m12b-codex-auth` (mounted at `/codex-auth`, separate from `/workspace`; never touches T3 Code's credentials).
    - Exact allowlisted outbound HTTPS endpoints for subscription auth & inference: `auth.openai.com:443`, `chatgpt.com:443`, `api.openai.com:443` (all other hosts and private/loopback IPs remain blocked `403`).
- **Authentication boundary (not yet safe for owner login):**
  - The earlier standalone login command is superseded: it omitted the internal-only network and restricted proxy.
  - The current live runner mounts `/codex-auth` as a writable tmpfs, not the dedicated auth volume, and does not yet establish a boundary preventing model-controlled shell commands from reading credentials when the auth volume is mounted. Separate paths alone are not credential isolation.
  - Codex CLI 0.173.0's verified capability here is the interactive `codex login --device-auth` flow. The available evidence does not establish a supported way to keep that CLI's subscription session inaccessible to shell commands it launches, nor compatibility of an independently supplied token with ChatGPT subscription authentication. Codex's CLI process and its delegated command-execution container are currently the same trust domain; read-only sandboxing does not establish a secret-read boundary.
  - Do not authenticate until a reviewed launcher/runtime design mounts credentials only into a trusted credential broker (not the agent process), runs on the verified internal network with the allowlist proxy, and verifies that synthetic credentials are inaccessible to agent-controlled commands. No replacement owner login command is approved yet.
- **Mandatory M12-C Local-First Architecture Requirement (confirmed; not implemented in M12-B):**
  - Jarvis must remain an autonomous engineering system, not a wrapper around Codex or T3 Code. Preserve local Qwen and Bonsai implementation, planning, reasoning, review, testing, and repair capabilities.
  - Prefer a local model when it can reasonably accomplish the task. Route selection must account for task complexity, demonstrated capability, user preference, privacy, available resources, authorization, and usage budgets.
  - Users must be able to explicitly select local-only execution or an authorized external agent. External delegation is optional, not a prerequisite for engineering work.
  - Preserve the existing adapter architecture for Codex, future T3 Code delegation (disabled until isolation and cancellation blockers are resolved), and additional providers. Preserve local-model resource admission thresholds.
  - This is an acceptance requirement for M12-C; no M12-C implementation is authorized by this documentation update.
- **M12-C handoff (next implementation priority; not started):** Build local-first autonomous engineering with local Qwen and Bonsai; repository understanding and engineering planning; controlled file modifications; isolated command/test execution; failure analysis and bounded repair loops; independent verification; durable progress and recovery; and local-only execution preference. Add approval-controlled GitHub commits and pull requests while preserving read-only GitHub permissions until their applicable gates are met. Optional external delegation is available only when a provider is safely activated; provider availability must never be a prerequisite for local engineering. Preserve M09 execution safety and do not activate production execution without its security gates.
- **Deferred to M12-C:** Autonomous implementation/test/repair loop, independent trusted sandbox verifier integration, approval-controlled GitHub writes, and live OpenCode ACP client.
