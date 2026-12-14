# M13-C1 — Repository-Aware Engineering Foundation

**Status:** **Implemented and owner-accepted** on `feature/m13-c-local-engineering`
from `main` baseline `c40ff06` (merged PR #41; merge pending owner approval).
This package is strictly read-only regarding target repositories and does not
authorize code execution, repository mutations, automatic authorization, or
M13-C2 work.

## Scope and Architecture (**Implemented**)

M13-C1 extends the existing local engineering planning and M13-B
`WorkflowSupervisor` infrastructure without introducing new database tables,
services, or abstraction layers:

- **Strict repository engineering plan & digest-bound scope validator**
  (`jarvis_core/python_engineering.py`):
  - Adds `ProposedFileScope`, `RepositoryEngineeringPlan`,
    `REPOSITORY_ENGINEERING_PLAN_RESPONSE_FORMAT`, and
    `parse_repository_engineering_plan(...)`.
  - Validates strict schema-v1 JSON with `relevant_files`, `relevant_symbols`,
    `requirements`, `acceptance_criteria`, separate `proposed_scope`
    (`read_only_context_paths`, `writable_paths`, `creatable_paths`),
    concrete `implementation_changes` (`modify` / `create`), `testing_strategy`
    (`test_targets` accepting canonical relative paths or identifier-only `::`
    selectors, plus `verification_steps`), measurable `acceptance_conditions`,
    and `risks`.
  - Enforces canonical relative paths (`CodingTaskService._proposal_path`),
    case-insensitive disjointness across scope lists (preventing Windows
    case-collision bypasses), commit-snapshot existence for
    `read_only_context_paths`, `writable_paths`, and `relevant_files`,
    commit-snapshot non-existence for `creatable_paths`, protected-path
    exclusion (`tests/*`, `verification/*`, `eval/*`, `holdouts/*`,
    `.github/*`, etc.) on writable/creatable scopes, and symbol grounding
    against commit-pinned indexed symbols.
  - Binds validated scopes and plans with 64-hex SHA-256 digests
    (`scope_sha256`, `plan_sha256`) while explicitly recording
    `authorization_granted=False` and `execution_authorized=False`.
- **Commit-pinned, task-revision-bound, context-bounded workflow step**
  (`jarvis_core/workflow_executors.py`, `jarvis_core/workflow_supervisor.py`):
  - Adds `EngineeringPlanStepExecutor` (`step_kind="engineering.plan"`,
    `idempotent=True`, `requires_approval=False`,
    `required_permission=Permission.READ`) registered in
    `build_default_workflow_registry(...)` and routed via
    `WorkflowSupervisor._PLANNER_SYSTEM_PROMPT`.
  - Pins repository `commit_sha` and `snapshot_sha256` against live Git HEAD
    and prior `repository.analyze` steps; binds optional
    `project_id`/`task_key`/`task_revision` against
    `ProjectIntelligenceService` with pre-inference and post-inference TOCTOU
    re-checks.
  - Aligns context budgets to live
    `ModelLifecycleCoordinator.active_context_length(model)` (`8192` tokens
    default, `2048` output reserve, `6144` input budget), selects ranked
    commit-pinned excerpts via `DeveloperRepositoryService.search`/`source`,
    derives `detected_test_frameworks` from repository dependency evidence,
    and fails closed (`context_budget_exceeded`) if input capacity is exceeded.
  - Preserves `GatedCapabilityExecutor("local_engineering", gate_code="production_execution_disabled")`
    and all M09 production execution gates.

## Owner Acceptance and Live Verification Evidence (**Confirmed**, 2026-12-14)

1. **Owner browser acceptance (passed):**
   - Executed via `prototypes/m03_b1/service.py` against live Bionic
     `qwen3.5-4b` (`127.0.0.1:1235`, `ctx-size=8192`, `parallel=1`, `q8_0`) on
     the disposable `ledger_kit` multi-module Python Git fixture
     (`Ledger Kit` project, `REQ-FX-1`, `TASK-FX-1`).
   - **Workflow ID:** `510b977616c5a3ed3814719973fffdf6` — all three steps
     (`project.get → repository.analyze → engineering.plan`) succeeded using
     real `qwen3.5-4b` in `1` engineering planning attempt, `8192` context
     tokens, and `1540` estimated input tokens.
   - Two prompt-level planning quality inconsistencies were observed (recommending
     edits to protected `tests/test_ledger.py` and referencing `pytest` on a
     `unittest` fixture).
2. **Post-correction live Qwen3.5-4B re-acceptance (passed):**
   - Grounded `repository.detected_test_frameworks` in commit-pinned repository
     evidence and updated `_ENGINEERING_PLAN_SYSTEM_PROMPT` to forbid
     recommending protected-test modifications or unverified test runners.
   - **Workflow ID:** `8d2f3e4661571a95d7a214f273f80175` — `4/4` steps
     succeeded (`workspace.current → project.get → repository.analyze → engineering.plan`)
     in `28.061s` (`1` engineering planning attempt, `0` fallbacks,
     `4,212 MiB` VRAM pre/post, `5,603.0 → 5,698.6 MB` `llama-server.exe`
     private RAM, `41.71 → 47.09 MB` Jarvis Python WS).
   - Verified corrected `testing_strategy` uses `python -m unittest` with zero
     recommendation to edit `tests/test_ledger.py`, disjoint
     `read_only_context_paths` (`ledger_kit/models.py`, `tests/test_ledger.py`),
     `writable_paths` (`ledger_kit/ledger.py`), and `creatable_paths`
     (`ledger_kit/fx.py`), valid 64-hex `scope_sha256`/`plan_sha256`/`binding_sha256`,
     `approved=False`, `executed=False`, `execution_authorized=False`,
     `scope_grants_execution=False`, clean target repository
     (`git status --porcelain == ""`, `ledger_kit/fx.py` absent), and preserved
     M09 gate (`local_engineering` → `blocked_gated` / `production_execution_disabled`).
3. **Requirement confirmation boundary:**
   - **`REQ-FX-1` remained unconfirmed (`status="proposed"`) throughout
     acceptance and must not implicitly authorize M13-C2 execution.**

## Differential Security Review & Regression Suites

- **Focused differential review:**
  - Verified zero existing security checks or M09/M12-B/M12-D/M12-E/GitHub
    write gates were removed or weakened.
  - Caught and fixed a Windows case-insensitive path-collision bypass in
    `parse_repository_engineering_plan` (`creatable_paths` vs existing
    snapshot paths and cross-scope overlap checks).
  - Verified `test_targets` `::` selector support strictly validates the
    canonical relative file path via `CodingTaskService._proposal_path` and
    restricts optional selector segments to `[A-Za-z_][A-Za-z0-9_]{0,120}`
    (at most 2 selector segments).
- **Automated regression suites (fresh run on final code):**
  - Complete Python discovery (`python -m unittest discover -s tests -v`):
    **872 run, 857 passed, 15 platform-specific skips** (unprivileged Windows
    symlinks), **0 failures, 0 errors**.
  - Complete Node regression (`node --test tests/*.test.mjs`):
    **40/40 passed**, **0 failures**.

## Remaining Limitations

- Token budgeting uses the repository's existing UTF-8 byte/4 heuristic (no
  live tokenizer bound).
- Symbol grounding relies on static indexed symbols
  (`developer_files.symbols_json`), which are partial for non-Python languages.
- `EngineeringPlanStepExecutor` is strictly read-only; M13-C2 isolated editing
  and execution remain unimplemented and gated behind mandatory containment
  and security review.
