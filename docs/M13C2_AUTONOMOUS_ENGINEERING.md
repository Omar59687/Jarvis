# M13-C2 — Local Autonomous Engineering (Offline Implementation)

**Status:** **Implemented offline; production execution strictly gated (`HTTP 423 real_execution_disabled`).**
Branch: `feature/m13-c2-autonomous-engineering` (based on M13-C1 baseline `c9c0cb3`).
Live Docker Desktop acceptance, live Qwen3.5-4B end-to-end execution acceptance, and
independent human security review of the Docker Desktop/WSL2 host boundary remain **Open**
before any production activation.

## Scope and Architecture (**Implemented**)

M13-C2 extends the existing M09/M12-C/M13-B/M13-C1 services without introducing new
database tables, parallel job engines, or automatic canonical-repository mutation:

- **Approval-gated workflow executor** (`jarvis_core/workflow_executors.py`):
  - `LocalEngineeringStepExecutor` (`step_kind="local_engineering"`,
    `requires_approval=True`, `required_permission=Permission.WRITE`,
    `idempotent=False`) delegates to `EngineeringJobService`.
  - Default wiring in `build_default_workflow_registry(...)` keeps
    `GatedCapabilityExecutor("local_engineering", gate_code="production_execution_disabled")`
    active (`HTTP 423`). Activation requires **both** `execution_enabled=True` **and** a
    non-empty pinned `execution_scope` dictionary.
  - Enforces strict engineering resource admission (`>= 2 GiB` free RAM and `>= 4 GiB`
    free VRAM) independently of the general workflow scheduler.
  - Requires at least one confirmed project requirement
    (`not reqs or any(r.status != "confirmed" for r in reqs)` fails closed with
    `project_requirement_unconfirmed`) and matching repository `head_commit` and
    `task_revision`.
  - Partitions `read_only_context_paths` explicitly: forbidden paths (`.github`,
    `eval`, `holdouts`, `.git`, `.env`) fail closed immediately with
    `forbidden_context_path_rejected`; casefolded overlap across writable, creatable,
    and read-only lists fails closed with `scope_overlap`; protected test/verification
    paths named in `read_only_context_paths` are verified against discovered repository
    protected assets (unknown entries fail closed with `protected_context_path_invalid`).
  - Paginates `developer_files` (`ORDER BY relative_path LIMIT ? OFFSET ?`, page size
    200) to remove the prior silent `LIMIT 100` truncation when discovering protected
    tests, includes all `verification/*` and `verifications/*` files, and fails closed
    with `protected_test_suite_limit_exceeded` if more than 50 protected files exist.
  - Decodes stored artifact `bytes` strictly as UTF-8
    (`decode("utf-8", errors="strict")`) when building unified diffs (failing closed
    with `engineering_artifact_encoding_invalid` on invalid UTF-8) and returns
    `patch_only=True`, `canonical_repository_modified=False`,
    `trusted_completion=False`.

- **Scoped durable job & approval enforcement** (`jarvis_core/engineering_jobs.py`):
  - `_test_source_path()` classifies all `test`, `tests`, `verification`, and
    `verifications` paths (excluding `_FORBIDDEN_SCOPE_PARTS`: `.github`, `eval`,
    `holdouts`, `.git`, `.env`) as protected assets; `_is_forbidden_write_path()`
    rejects both `_FORBIDDEN_SCOPE_PARTS` and `_PROTECTED_TEST_PARTS` (plus `test_*`,
    `*_test.py`, `conftest.py`, `pytest.ini`, `tox.ini`) from `allowed_paths` and
    `creatable_paths`.
  - `save_plan()` rejects forbidden paths in `allowed_paths`, `creatable_paths`, and
    `read_only_context_paths`, enforces casefolded intra-list uniqueness, and enforces
    casefolded cross-list disjointness across `allowed_paths`, `creatable_paths`,
    `read_only_context_paths`, and `protected_test_paths`.
  - `_enforce_execution_scope()` (and `__init__` type validation) additionally pins
    optional `creatable_paths`, `read_only_context_paths`, and `implement_before_test`
    when specified in `execution_scope`.
  - Carries the exact persisted project-task contract (`task_title`, `task_description`,
    `acceptance_criteria`, plan `steps`, `test_targets`) into execution requests.

- **Restricted Docker containment hardening** (`jarvis_core/docker_execution.py`):
  - `_validate_snapshot()` rejects `_forbidden_snapshot_path()` entries in
    `writable_paths` (`writable_scope_invalid`), rejects non-empty
    `read_only_context_paths` when `writable_paths is None` (`read_only_scope_invalid`),
    and enforces disjoint casefolded `writable_paths`, `creatable_paths`, and
    `read_only_context_paths`.
  - `_inspect_and_validate()` validates `/readonly-context` tmpfs presence
    (`container_storage_config_invalid`) plus `size <= 16 MiB`, `uid=0`, `gid=0`, and
    `mode=755` (`readonly_context_storage_invalid`) alongside `/workspace`, `/tmp`,
    `/verification`, and `/verification-code`.
  - `start()` imports read-only sibling context into root-owned `/readonly-context`
    and merges host-verified read-only context with exported writable/creatable
    artifacts when rebuilding immutable `/verification-code/workspace`.
  - `close()` clears `self._readonly_context_entries = ()` alongside
    `self._allowed_paths = set()` so source bytes are not retained across task lifetimes.

- **Structured proposal & bounded repair** (`jarvis_core/python_engineering.py`,
  `jarvis_core/engineering_runtime.py`):
  - Supports disjoint `creatable_paths` and `read_only_context_paths` in snapshot and
    authorization digests while preserving legacy digest format when both are empty.
  - Enforces 8192-token context budgeting without silent truncation, strict JSON schema
    `response_format` with Bionic fallback, implement-before-test sequencing, mandatory
    final full `python_unittest` verification, `max_repairs=2`, and redacted
    protected-test failure feedback.

## Security Invariants (**Confirmed** / **Implemented**)

- **Default-off M09 gate preserved:** Production API and default workflow registry keep
  `local_engineering` blocked with `HTTP 423` / `production_execution_disabled`.
- **No bare-boolean activation:** `execution_enabled=True` without a pinned
  `execution_scope` remains `blocked_gated`.
- **Patch-only delivery:** Canonical registered repositories are never modified on disk;
  validated artifacts are persisted in `engineering_job_artifacts` with SHA-256 checks
  and returned as UTF-8 unified diffs.
- **No replay or privilege escalation:** One-use exact-digest approvals, permission
  revocation checks before approval and during execution, and strict separation of
  read-only, writable, creatable, and protected verification scopes.
- **No external delegation / GitHub writes:** Deferred M12-B and GitHub write gates
  remain unchanged (`blocked_gated`).

## Offline Verification Evidence (**Implemented**)

Ran on Windows (`feature/m13-c2-autonomous-engineering`, deterministic providers,
mocked Docker boundaries, zero model loading, zero eval holdout access):

- `python -m unittest tests.test_m13c2_autonomous_engineering tests.test_m13c1_engineering_planning tests.test_llamacpp -v`:
  **59 run, 59 passed, 0 failures, 0 errors** (`139.415s`).
  - Strengthened unified diff assertions verify `--- /dev/null`, `--- a/ledger_kit/ledger.py`,
    actual added/removed diff body lines, no `b'...'` bytes repr, and fail-closed
    handling for invalid UTF-8 artifact bytes (`engineering_artifact_encoding_invalid`).
  - Regression coverage for `/readonly-context` tmpfs validation, `close()` clearing
    `_readonly_context_entries`, forbidden `writable_paths` rejection,
    `read_only_context_paths` with `writable_paths=None` rejection, `save_plan()`
    forbidden-path and casefolded cross-list overlap rejection,
    `_enforce_execution_scope()` pinning of `creatable_paths` /
    `read_only_context_paths` / `implement_before_test`, zero-requirement fail-closed
    denial, forbidden/unknown context-path rejection, paginated protected-test discovery
    past 100 files (including `verification/helpers.py`), and `>50` protected-test cap
    rejection (`protected_test_suite_limit_exceeded`).
- Diagnostic check `python -m unittest tests.test_docker_execution tests.test_engineering_jobs -v`:
  **21 run, 17 passed, 3 skipped** (Docker Desktop Linux engine unavailable), **1 error**
  (0 errors in `tests.test_engineering_jobs`, 9/9 passed).
  - The single error is `tests.test_docker_execution.DockerBackendUnitTests.test_start_imports_protected_verification_archive_into_readonly_verification_root`
    raising `container_storage_config_invalid` because its mocked `Tmpfs` dict does not
    yet include `"/readonly-context": "rw,nosuid,nodev,noexec,size=16777216,uid=0,gid=0,mode=755"`.
    That file was outside this task's strict file ownership and should be updated before
    running the full repository discovery suite.

## Remaining Gates (**Open**)

1. Update the mocked `Tmpfs` dict in `tests/test_docker_execution.py` to include
   `"/readonly-context"` and re-run full `python -m unittest discover -s tests -v`.
2. **Live Docker Desktop Linux engine acceptance** (`JARVIS_REQUIRE_DOCKER_ACCEPTANCE=1`):
   real container containment probes for `/readonly-context`, `/verification`, and
   `/verification-code`, cancellation process-tree cleanup, and artifact export.
3. **Live Qwen3.5-4B end-to-end acceptance** on the synthetic `ledger_kit` fixture with
   explicitly confirmed requirements and authenticated click approval.
4. **Independent human security review** of the Docker Desktop/WSL2 host boundary, image
   supply-chain governance, operator activation policy, and quarantine-clearance policy
   (mandatory M09 gate before removing `HTTP 423`).
