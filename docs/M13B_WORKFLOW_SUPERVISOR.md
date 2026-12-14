# M13-B — Durable Multi-Step Workflow Supervisor

**Status:** Implemented and owner-accepted on `feature/m13-b-workflow-supervisor`
from baseline `65fa981` (PR open against `main`; merge pending owner approval).
Automated regression suites, live Qwen3.5-4B Atlas workflow verification, and
final owner dashboard acceptance passed. This package does not authorize
production code execution, external delegation, GitHub writes, or M13-C work.

## Scope and Architecture

M13-B introduces a single authoritative, SQLite-backed `WorkflowSupervisor`
(`jarvis_core/workflow_supervisor.py`, schema v29: `workflow_runs`,
`workflow_steps`, `workflow_events`) with trusted operational `StepExecutor`
adapters (`jarvis_core/workflow_executors.py`) that reuse existing Jarvis domain
services without duplicating mission, project-task, or engineering-job state
machines:

- **Read-only steps (`ReadOnlyToolStepExecutor`)**: `workspace.current`,
  `project.list`, `project.get`, `repository.analyze` (via `IntentToolDispatcher`).
- **Real local-model development planning (`DevelopmentPlanStepExecutor`)**:
  connects `MissionPlanningService` to the configured local provider/model and
  `DeveloperRepositoryService`, seeds bounded project and commit-pinned
  repository evidence from prior steps, accounts for `inference_calls_used = plan.attempts`,
  aligns `MissionPlanningConfig` to the live loaded model context length, and
  fails closed (`status="failed"`) if the planner falls back to deterministic
  splitting rather than reporting deterministic fallback as successful
  intelligent planning. Never creates or mutates an independent `missions` row.
- **Approval-gated consequential step (`ConsequentialFolderStepExecutor`)**:
  `folder.create` prepares a digest-bound preview via `ApprovedFolderMutationAdapter`
  and `PersonalAssistantService.preview_action`, pauses the workflow at
  `awaiting_approval`, and applies only after authenticated workflow approval
  (`POST /api/v1/workflows/{run_id}/steps/{step_id}/approve` with `confirmed=true`
  and matching 64-hex `sha256`), then automatically continues downstream steps.
- **Automatic multi-step routing from normal chat**: `IntentRouter`
  (`jarvis_core/intent_routing.py`) adds `IntentKind.WORKFLOW` /
  `ToolName.WORKFLOW_RUN` so multi-step typed or spoken requests in General
  conversation automatically enter `WorkflowSupervisor.create_from_goal(...)`
  and populate the existing `#workflow-supervisor-panel` approval UI
  (`prototypes/m03_b1/chat-ui-state.mjs`, `prototypes/m03_b1/app.js`), while
  preserving single-call ordinary conversation and direct single-step routing.
- **Preserved production gates (`GatedCapabilityExecutor`)**: `local_engineering`
  (`production_execution_disabled`), `external_delegation`
  (`external_delegation_disabled`), and `github_delivery`
  (`github_write_disabled`) fail closed (`blocked_gated`) and propagate
  `blocked_upstream` to transitive dependents.

## Concurrency, Recovery, Budget, and Approval Invariants

- **Concurrency & lease fencing**: `BEGIN IMMEDIATE` transactions enforce at
  most one running step per workflow run, atomic `lease_generation` claiming,
  and run `generation` fencing on commit and cancellation.
- **Approval fencing**: Standalone `/api/v1/personal/actions/{id}/confirm` and
  `/cancel` reject workflow-owned actions with HTTP `409`
  (`workflow_action_requires_workflow_approval`). Concurrent approvals on the
  same step allow at most one winner (`409` for losers); wrong workspace or
  revoked `Permission.WRITE` fails closed (`404`/`403`).
- **Restart recovery**: `WorkflowSupervisor.recover_after_restart()` runs at
  startup and quarantines in-flight steps (`interrupted` for idempotent steps,
  `interrupted_uncertain` for non-idempotent steps, which blocks `resume()` with
  HTTP `409 uncertain_action_requires_inspection`); uncertain side effects are
  never auto-replayed.
- **Budgets & resource floors**: Enforces `max_inference_calls` (default `12`),
  `max_duration_seconds` (default `300s`), `LogicalAgentScheduler` single-slot
  serialization (`parallel=1`) with RAM (`512 MiB`) and VRAM floors,
  `context_window_tokens - output_reserve` input budgets aligned to live
  `ModelLifecycleCoordinator.active_context_length()`, bounded `16 KiB` step
  results, and terminal `_cancel_events` cleanup.

## Owner Acceptance Evidence (Confirmed, 2026-12-14)

Final owner acceptance passed on the live dashboard with real Qwen3.5-4B:
- Natural-language multi-step Atlas workflow routed automatically from General
  conversation into `WorkflowSupervisor` (`intent="workflow"`, `tool="workflow.run"`).
- Real Qwen3.5-4B development planning succeeded with **16 steps**, **1 attempt**,
  and **no deterministic fallback** (`planner="local_model"`, `fallback_reason=null`).
- Consequential folder creation paused at `awaiting_approval` with filesystem
  verification returning **`False` before authenticated approval** and **`True`
  afterward**.
- Automatic continuation completed downstream steps, reaching final workflow
  status **`completed`**.

## Optimized Bionic Configuration and Measured Resource Improvements

Applied by owner in Bionic for `qwen3.5-4b` on `127.0.0.1:1235` (verified via
`GET /api/v1/models` and live `llama-server.exe` process inspection):
- `--ctx-size 8192` (`config.context_length: 8192`, detected live by Jarvis)
- `--parallel 1` (`config.parallel: 1`)
- `--cache-type-k q8_0 --cache-type-v q8_0 --flash-attn on --kv-offload --kv-unified`
- `--ctx-checkpoints 0` (down from `32`)
- `--load-mode mmap` (`mlock` removed)
- Single loaded model residency (`Loaded count = 1`)
- Note: Bionic still auto-attaches co-located `mmproj-Qwen3.5-4B-BF16.gguf` and
  omits `--cache-ram 0` (observed `+226.8 MB` private commit across 4 live calls);
  neither caused any Jarvis compatibility issue.

| Metric | Prior Bionic Defaults | Optimized Bionic (`ctx=8192, p=1, q8_0`) | Delta |
|---|---|---|---|
| GPU VRAM (RTX 5060 8 GB) | `6,631 / 8,151 MiB` | `4,320 MiB` pre / `4,330 MiB` post (`3,481 MiB` free) | `-2,301 MiB` (-34.7%) |
| `llama-server.exe` Private RAM | `9,754.5 MB` | `5,002.6 MB` pre / `5,229.4 MB` post | `-4,525 to -4,752 MB` (-46% to -49%) |
| Jarvis Python Process RAM | `47.37 → 48.27 MB` WS | `47.64 → 48.37 MB` WS (`+0.73 MB`, `cancel_events=0`) | Bounded |
| 5-Step Atlas Chat Latency | `~35s` total | `24.19s` (`POST /api/v1/chat`, 3 model calls total) | Faster |
| Approve + Auto-Continue Latency | — | `0.654s` (`folder.create` + `workspace.current`, 0 calls) | Sub-second |
| Ordinary Chat Latency (`2 + 2`) | — | `1.61s` (single call, `has_workflow=False`) | Preserved |
| 8192 Context Headroom (`development.plan`) | `16384` static default | `415 / 6,144` input tokens (`2,048` output reserve, 2 repo files) | 6.8% used |

## Differential Security Review & Regression Verification

- **Differential review finding fixed**: Removed a stray duplicate
  `if path == f"{API_PREFIX}/workflows" ... self._workflows_get(...)` branch
  inside `LocalChatHandler.do_POST` (`prototypes/m03_b1/service.py`) so
  `POST /api/v1/workflows` cannot invoke the GET handler without body discard or
  CSRF enforcement.
- **Unchanged production gates confirmed**: M09 local execution (`HTTP 423`),
  M12-B external delegation, M12-D crawl confirmation, M12-E voice-action
  denial, and GitHub read-only policy remain intact.
- **Automated regression suites**:
  - Complete Python discovery (`python -m unittest discover -s tests -v`): **862 run, 847 passed, 15 platform-specific skips** (e.g. unprivileged Windows symlinks), **0 failures, 0 errors**.
  - Complete Node regression (`node --test tests/*.test.mjs`): **40/40 passed** (`0` failures).
