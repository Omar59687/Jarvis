# M09 — Independent Python Software Engineering

**Status: Implementation delivery GO; Merge (with production execution strictly disabled) GO, subject to CI and final owner approval; Production execution activation NO-GO.** Per the project owner's explicit acceptance revision (2026-11-28), M09's implemented engineering functionality may be merged to `main` while production execution remains strictly disabled (`engineering_execution_enabled=False`, HTTP `423 real_execution_disabled`). Independent human security review of the Docker Desktop/WSL2 host boundary is deferred as a merge prerequisite and remains **mandatory** before production execution can be activated.

## Baseline and environment

- M08-E PR #28 is merged; its accepted commit is `bc213d8ee9975fd0dc17b27b7d1ffe08dfed7b67`.
- Merge commit: `f076f275e29470c5905204547bdd1d7e29f12c23`.
- Required Python and Node GitHub Actions jobs passed on Ubuntu and Windows.
- `origin/main` is the squash merge; a tree comparison confirmed it exactly
  matches the accepted M08-E tree.
- Development branch: `feature/m09-python-engineering`, created from the
  merged `origin/main` in the permanent repository directory.
- Conda `jarvis-ai`: Python 3.12.16.
- Actual host reported Microsoft Windows 11 Home, build 26300, 64-bit.
- Follow-up read-only diagnostics on 2026-11-27: WSL 3.0.5.0 and WSL kernel
  6.1.8.58.1; installed Ubuntu, docker-desktop, and Ubuntu-Old distributions,
  all stopped and WSL version 2. Docker CLI 29.9.3 exists with `desktop-linux`
  context, but its Linux engine named pipe is absent. No images were listed.
  WslService and HNS were running; vmcompute was stopped. Firmware
  virtualization was reported enabled and HypervisorPresent true, but the
  processor query reported SLAT and VM monitor extensions false. The
  contradictory signals require investigation and do not establish a usable
  guest boundary. No `vmrun`, `VBoxManage`, QEMU, or Hyper-V `Get-VM` was
  available. RAM: 15.31 GiB total, 2.31 GiB free. C: 951.46 GiB total,
  620.32 GiB free.
- `Get-WindowsOptionalFeature -Online -FeatureName Containers-DisposableClientVM`
  could not inspect feature state because the command requires elevation.
  No elevation, feature enablement, reboot, hypervisor installation, or system
  security change was attempted. Windows Sandbox does not support Home edition.
- Virtualization state, effective Sandbox configuration, filesystem/network
  isolation, host credential exclusion, resource enforcement, process-tree
  containment, and cleanup therefore remain **unverified**.

## Implemented in this branch

`jarvis_core/python_engineering.py` adds `LocalPythonEngineeringAdapter` on the
existing `ModelProvider` and `AgentAdapter` contracts. Qwen 3.5 4B is the
default; Bonsai 27B is an explicit optional alternative. Its fixed structured
operations produce bounded plans, proposed source changes, and failure
analysis. JSON must match exact schemas; duplicate keys, extra authority-like
fields, malformed output, oversized input/output, unapproved model names,
stale evidence hashes, and changes outside the supplied indexed paths are
rejected. Repository source and test output are sent as untrusted data to an
explicit local loopback model endpoint. The adapter cannot run commands,
approve itself, change policy, or write files. `CodingTaskService` remains the
host-side validator for proposal paths, file/diff limits, capabilities, and
commit freshness.

The M09 live acceptance runner uses only synthetic source and tests. Qwen
produced a bounded three-step plan and two evidence-bound changes (`src/summary.py`
and `tests/test_summary.py`); syntax parsing passed. It did **not** execute the
generated code or run the tests. This is live planning and code-proposal
evidence, not completion of the independent debugging/repair workflow.

The following capabilities are still **not implemented**: one execution
authorization binding a plan and command/resource policy; a task stateful
iterative repair supervisor; a disposable writable OS-isolated source copy;
fixed command launch; enforced resource limits; process-tree cancellation;
permission-revocation termination; hostile artifact import; cleanup
quarantine; authenticated browser UX for engineering tasks. Existing coding
task proposal/review records and `ApprovedFileChangeService` are not substitutes
for those capabilities. Existing M08 mission execution remains simulation-only.

## Isolation decision and results

**Decision: execution disabled.** Windows 11 Home is not a supported Windows
Sandbox edition. The feature probe required elevation and could not establish
Sandbox availability. No actual boundary was available to test. No subprocess,
venv, temporary directory, or mocked assessment is treated as containment.

None of the mandatory execution invariants have passed on this host: checkout
separation; user-profile and credential denial; filesystem and reparse-point
escape resistance; network and host-loopback denial; Git configuration/hook
containment; CPU, memory, disk, process, time, and output enforcement; complete
descendant termination; or safe artifact export/import. Mocked/fake tests do
not satisfy these requirements. Real code/test execution and automatic repair
must remain disabled until a supported Windows host is independently tested
and the existing P4/M06-B security gates are satisfied.

## Acceptance evidence

## Follow-up implementation (2026-11-27)

`jarvis_core/engineering_runtime.py` defines a provider-independent
`ExecutionBackend` protocol, fixed `python_compile` and `python_unittest`
identifiers with strict arguments, bounded resource-limit values, one-use
task/workspace/repository/base/manifest-bound authorization records, a bounded
supervisor shell, a deterministic `FakeExecutionBackend`, Docker configuration
that fails closed, and validation for exported regular-file records. The
supervisor checks the supplied permission callback before every command, and
cancellation is checked before backend calls. Simulated results are explicitly
marked `simulated=True`.

Authorization replay tracking currently lives in the supervisor process and is
not durable across process restart; this is contract/testing scaffolding, not
release-grade authorization persistence.

These contracts do not satisfy P4 Gate 1 acceptance yet. The current task
capability policy intentionally cannot grant process execution, so authorization
rejects current task manifests. `confirmed=True` is only a trusted-service
contract; it is not a human-authenticated UI decision. The Docker backend does
not build or run a container; it fails closed even if its acceptance flag is
set. No claims are made for non-root UID, dropped capabilities,
no-new-privileges, network/loopback isolation, mount exclusion, read-only root,
cgroups/quotas, output streaming limits, process-tree kill, or container
cleanup. Resource values are validated but not enforced by the fake backend.
Artifacts are validated as records only; archive parsing, trusted snapshot
revalidation, patch conversion/import, secret scanning, quarantine/rollback,
and approved-file-change integration remain open. The repair bound and
failure-analysis contract exist, but proposal regeneration, review and repeated
execute/repair are not wired. No authenticated engineering API/UI was added;
existing authenticated task review remains proposal review only.

### Isolation recommendation and gate

**Proposed:** use a maintained Linux VM managed by Docker Desktop's WSL2 backend,
with a digest-pinned minimal image and containers configured without network,
bind mounts, Docker socket, added capabilities, or privilege escalation. Use a
read-only root and explicitly bounded temporary/workspace storage and resource
limits. Keep Docker and its supervisor outside the model-controlled execution
environment. WSL2 alone is not an adversarial-code boundary. Docker Desktop's
daemon was unavailable in this diagnostic; no image exists locally, and no
restricted profile has been implemented or containment-tested. Windows 11 Home
cannot use the unsupported Sandbox route; current free RAM is low and the
virtualization capability signals conflict. Do not install/configure, start
Docker, enable features, or download images without separate approval. A
managed Linux VM may provide a stronger boundary if independently administered
and observed; none was identified by local tool checks.

| Required property | Actual result |
|---|---|
| Host checkout/profile/credentials/socket denied | Not tested; engine unavailable |
| Network and host loopback denied | Not tested |
| Non-root, dropped capabilities, no privilege escalation | Not tested |
| Read-only root and bounded writable storage | Not configured or tested |
| CPU/memory/process/disk/time/output quotas | Schema only; no enforcement |
| Reliable cancellation/process-tree termination | Fake pre-call check only |
| Safe artifact import and cleanup quarantine | Record validation only; no import |

Next platform work is to investigate the contradictory virtualization
diagnostics, select and configure a disposable Linux execution host, pin and
review its runtime and image, and independently test every P4 invariant.
Installation, feature enablement, service startup, image download, reboot, and
security-setting changes were not performed.

### Authorized Docker acceptance setup (2026-11-27)

Per the user's explicit approval, the existing Docker Desktop 4.99.0 Linux
engine 29.9.3 was started using its WSL2 backend. Docker reports 16 host CPUs
and an 8 GiB Linux VM; an in-VM `free` probe showed 6.5 GiB free / 6.6 GiB
available. Windows reported only 0.13 GiB free after startup. `docker ps`
showed no running containers, and no unrelated containers were stopped. The
existing WSL `docker-desktop` distribution is now running; Ubuntu distributions
remain stopped. The official `python:3.12-slim` image was pulled and resolved
to `python@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b`.
It must be referenced by that digest for acceptance. See
[OPEN_SOURCE_STACK](OPEN_SOURCE_STACK.md) for source, licensing caveat, and
adoption status. No global Docker or WSL resource settings changed.

- Focused deterministic adapter suite: **8/8 passed**, included in the
  recovery full-suite run (local synthetic inputs; no repository execution).
- Qwen 3.5 4B live synthetic plan and code proposal: **PASSED** per the
  previous session's recorded result: 3 plan steps, 2 changed-file proposals,
  syntax parsing passed. The runner and this status report are present, but no
  standalone result log was recovered. Generated code and tests were not run.
- Bonsai 27B: **BLOCKED** during live plan/proposal acceptance with a bounded
  model-contract/provider failure. It is not counted as a coding success or
  fallback.
- Windows isolation: **NOT READY / UNVERIFIED** as described above.
- Recovery full Python regression: **469 passed, 10 skipped, 0 failures**;
  479 tests in 316.281 seconds using Conda `jarvis-ai`, Python 3.12.16, on
  Windows 11 Home build 26300. Skips were platform/permission-dependent,
  including symlink checks unavailable without the required privilege and a
  POSIX-only race check. Full output is outside the repository at
  `C:\Temp\jarvis-m09-python-regression-20261127.log`.
- New targeted suite `python -m unittest tests.test_engineering_runtime
  tests.test_python_engineering -v`: **13 passed**; all execution tests used a
  deterministic fake backend and synthetic source.
- Final full Python regression after the last runtime change:
  `python -m unittest discover -s tests -v`: **484 run, 474 passed, 10 skipped,
  0 failures** (268.667 seconds). Skips were platform/permission dependent.
- Full Node regression: `node --test tests/*.test.mjs`: **28/28 passed**.
- Full Node regression: **28/28 passed** per the previous session report.
  This branch changes no Node implementation or Node tests; no standalone log
  was recovered, so the result was not rerun.
- No dependency, runtime, Windows feature, or system security setting added.
- No user database opened or migrated; acceptance uses synthetic data.

## Architecture decisions

1. Reuse `DeveloperRepositoryService` commit-pinned indexed evidence and
   `CodingTaskService`/`CodingCapabilityPolicy` proposal validation rather than
   adding another repository or approval authority.
2. Reuse `ModelProvider` and the existing numeric-loopback LM Studio/Bionic
   adapter; do not add model runtimes or route to a remote provider.
3. Model output remains a proposal only. It cannot create execution policy,
   choose arbitrary commands, write to the host, or claim tests passed.
4. Keep the M08 mission simulator unchanged. Keep M06-B `execution_enabled`
   false and do not grant worktree mutation or verification capabilities.
5. Do not add a partially functional UI or pretend task authorization equals
   OS isolation. Add the authenticated engineering UX with the runnable
   end-to-end workflow once the isolation gate can pass.

## Remaining gate for M09

M09 cannot be marked complete or enabled until a supported Windows host and
independent review demonstrate the P4/M06-B boundary end to end. Then the
integrated implementation must add task-bound authorization, supervised
isolated edits and fixed Python/test commands, bounded automatic repair,
resource and process-tree controls, revocation/cancellation, hostile artifact
validation/import, rollback/quarantine, and authenticated English/Arabic task
review. Acceptance must include actual live local coding and a test-failure
repair on synthetic repositories, separate from proposal-only success.

It must also show exact diffs and verification evidence; leave the canonical
checkout unchanged; reject malicious instructions, stale/replayed authority,
path escapes, quota excess, cancellation and cleanup faults; run full Python and
Node regressions; and retain no push, PR, merge, deployment, or automatic
canonical-repository writes.

## Current implementation and verification (2026-11-28)

The dated sections above record earlier recovery state and are superseded by
this current verification. `AuthorizationReplayStore` persists consumed
authorization digests in SQLite across supervisor instances. The supervisor
checks the trusted permission callback before commands and repairs, performs
bounded failure analysis and proposal generation, validates proposed artifact
paths/content, applies through the backend, and reruns only fixed commands.

The opt-in Docker backend uses the pinned image, no mounts/socket, disabled
network, UID/GID 65532, dropped capabilities, no-new-privileges, read-only root,
bounded tmpfs and resource limits. It transfers only validated synthetic
snapshot bytes, executes fixed isolated Python compile/unittest commands, and
validates archive artifacts without extracting them on the host. Actual tests
observed the configured containment properties, cancellation of a descendant,
and container removal. Docker acceptance is not independent review of the
Windows/WSL2 host boundary.

Actual Qwen 3.5 4B live acceptance passed on 2026-11-28. The plan/proposal-only
runner generated two files and passed syntax parsing. The end-to-end runner
produced actual container command exit codes `[0, 1, 0]`: compile passed, the
initial synthetic unittest failed, Qwen analyzed the failure and generated a
bounded repair, and the rerun passed. The exact allowed-file patch export was
validated. Logs are `C:\Temp\jarvis-m09-docker-containment-20261128.log`,
`C:\Temp\jarvis-m09-live-qwen-proposal-20261128.log`, and
`C:\Temp\jarvis-m09-live-qwen-docker-20261128.log`.

Final verification after code changes:

- Targeted security and adapter suite:
  `python -m unittest tests.test_docker_execution tests.test_engineering_runtime tests.test_python_engineering -v`
  — **17 passed**, including actual Docker containment, repair/export, and
  descendant cancellation. Log:
  `C:\Temp\jarvis-m09-security-targeted-20261128.log`.
- Full Python regression:
  `python -m unittest discover -s tests -v` — **488 run, 478 passed,
  10 skipped, 0 failures** in 381.929 seconds. The skips remain platform or
  permission dependent. Log:
  `C:\Temp\jarvis-m09-python-regression-20261128.log`.
- Full Node regression: `node --test tests/*.test.mjs` — **28/28 passed**.
  Log: `C:\Temp\jarvis-m09-node-regression-20261128.log`.
- Docker Desktop Linux engine version 29.9.3 was available for acceptance;
  no `jarvis-m09-*` containers remain. No system security settings changed.

**Remaining NO-GO gates:** no authenticated engineering API/UI currently
obtains a real human confirmation, binds it to current repository permission
and source snapshot, and supplies the durable replay store. Execution grant,
revocation-to-container termination, quarantine/rollback, approved patch
promotion, and independent Docker Desktop/WSL2 host review are not integrated
or accepted. The backend remains opt-in for synthetic acceptance; production
execution stays disabled. Do not merge M09 or enable product execution yet.

## Integrated engineering jobs and cancellation repair (2026-11-28)

The prior cancellation test mixed Linux PIDs returned by docker top with /proc observations from a separate wsl -d docker-desktop process view. During targeted reproduction, one PID from docker top was already absent from that /proc view before cancellation. Therefore the recorded “process 468 survived” assertion did not establish survival of the container process; it could observe a different PID namespace or a reused numeric PID. The test also accepted creation of child.pid before its contents were complete. Acceptance now waits until the synthetic child PID is parseable and proves that exact child is alive with docker exec before cancellation. It then requires the owned container to be absent from the Docker engine and its task label to match no remaining container. The backend force-removes the task-owned container on cancellation, verifies absence within a ten-second cleanup deadline, and retains/quarantines ownership if termination cannot be confirmed. Repeated Docker acceptance passed three consecutive runs (two cancellation cases per run); see C:\Temp\jarvis-m09-cancellation-repeat.log and its .exit.json record.

Schema v19 adds scoped engineering_jobs, append-only job events, and validated artifact rows to the existing Jarvis SQLite database. The service persists owner, workspace, registered repository and base commit, objective, plan digest, fixed commands, resource limits, authorization digest and expiration, one-use consumption, progress/results, cancellation/revocation, cleanup/quarantine, worker generation, and validated patch content. State changes use SQLite immediate transactions and worker-generation fencing. Startup recovery marks planning/authorized jobs interrupted and running jobs quarantined; it never resumes execution. A permission watcher cancels active workers when workspace/repository read permission is revoked or approval expires. Cancelled or unclean workers cannot publish successful results.

The authenticated /api/v1/engineering/jobs routes use existing session, active-workspace authorization, origin, CSRF, and workspace write checks. The human approval endpoint binds the authenticated principal, exact plan digest, workspace, registered repository/base commit, fixed command list, bounded resource policy, task identity, and short expiration. It consumes no general repository execution grant. Approval is one-use and replay-checked in the job transaction. The dashboard adds repository-bound planning, plan/digest review, explicit approval, progress/result/repair history, cancellation, and validated patch review/export controls. It does not expose shell commands.

EngineeringJobService.execute_authorized connects the durable claim and revocation checks to the fixed EngineeringSupervisor and injected execution backend, but it is gated by execution_enabled=False. The HTTP execute route therefore returns real_execution_disabled; no task from the product dashboard can start a container until independent host security review is accepted and the service is deliberately configured.

### Browser acceptance and live Qwen authenticated workflow (2026-11-28)

- **Dashboard UI fixes:** Fixed `prototypes/m03_b1/app.js` so `renderProactivity()` no longer wipes the engineering job panel on language switch or proactivity refresh (moved cleanup to `resetEngineeringPanel()` on workspace/session reset), and preserved loaded job events across re-renders after `engineeringBusy` clears. Scoped `EngineeringJobService.artifacts()` to return 404 for jobs outside the active workspace.
- **Integrated browser acceptance (English + Arabic):** Verified against a local `make_server` instance on `127.0.0.1:62505` (confirmed `localhost:62505` is rejected with HTTP 421 `host_not_allowed`). Exercised pairing, workspace selection, repository selection, seeded completed job validated patch artifact review (`math.py` + SHA-256) and visible export control, commit-pinned planning (`plan_ready` with events and enabled approval button), switching to Arabic RTL (`dir="rtl"`, `lang="ar"`) without losing job state, explicit Arabic `window.confirm` approval (`authorized` with `Execution disabled` still disabled), and explicit cancellation (`cancelled`).
- **Live Qwen 3.5 4B authenticated workflow acceptance (`eval/run_m09_live_authenticated_workflow_acceptance.py`):** **PASSED** (exit code 0; log `C:\Temp\jarvis-m09-live-auth-workflow-20261128.log`, exit record `C:\Temp\jarvis-m09-live-auth-workflow-20261128.exit.json`). Paired and selected workspace over authenticated HTTP, generated a 3-step commit-pinned plan via live `qwen3.5-4b` on `http://127.0.0.1:1235`, recorded explicit human approval (`production_execution_enabled: false`), confirmed product `POST /execute` returned 423 `real_execution_disabled`, ran the approved job through opt-in `EngineeringJobService(..., execution_enabled=True)` + `RestrictedDockerBackend(PINNED_PYTHON_IMAGE, enabled=True)`, observed command exit codes `[1, 0]` (initial unittest failure, live Qwen analysis and repair, passing rerun), confirmed `cleanup_state: "clean"` and zero remaining `jarvis-m09-*` containers, retrieved the validated patch (`src/summary.py` containing `sum(values)`) via authenticated `GET /api/v1/engineering/jobs/<id>/artifacts`, confirmed the canonical synthetic repository on disk stayed unchanged, and confirmed no broad `EXECUTE_VERIFICATION` grant was created.
- **Targeted Python verification:** `tests.test_engineering_jobs` + `tests.test_engineering_jobs_http` — **8/8 passed** (including authenticated artifact review/export and cross-workspace 404 rejection). Prior recovered targeted suite (`tests.test_developer_intelligence`, `tests.test_engineering_jobs`, `tests.test_engineering_jobs_http`, `tests.test_engineering_runtime`, `tests.test_python_engineering`, `tests.test_docker_execution`) — **64 run, 62 passed, 2 skipped, 0 failures** (`C:\Temp\jarvis-m09-targeted-suite.log`).
- **Node regression:** `node --test tests/*.test.mjs` — **28/28 passed** (139.5ms).
- **Full Python regression (`python -m unittest discover -s tests -v`):**
  - Full run on `6e2bdda` (`C:\Temp\jarvis-m09-python-regression-final-20261128.log`, `.exit.json`, exit code `1`): **502 run, 488 passed, 10 skipped, 3 failures, 1 error** (270.287s). All 4 failures/errors were hardcoded schema-version `18` / negative-slice migration assertions in `tests/test_proactivity_storage.py` (3) and `tests/test_missions.py` (1) left over from before schema v19; all M09, Docker, cancellation, HTTP, security, and other suites passed.
  - Repaired those 4 migration assertions to use `SCHEMA_VERSION` and explicit `DEFAULT_MIGRATIONS[:15]` / `[:17]` slices (`939f5ca`); re-ran `tests.test_proactivity_storage` and `tests.test_missions` — **27/27 passed** (5.381s).
  - Final security-review repairs (`c14d84c`, fixing fast-exit output-limit enforcement in `jarvis_core/docker_execution.py` and claim/watcher repository revocation & `head_commit` freshness in `jarvis_core/engineering_jobs.py` with 2 new regression tests) followed by complete Python regression (`C:\Temp\jarvis-m09-security-review-regression-20261128.log`, `.exit.json`, runner exit code `0`): **504 run, 494 passed, 10 skipped, 0 failures, 0 errors** in 287.182s (Conda `jarvis-ai`, Python 3.12.16). All 10 skips were platform/privilege dependent (Windows symlink privilege `WinError 1314`, POSIX descriptor race check, non-Windows host check); zero `jarvis-m09-*` Docker containers remained.
- **Production worker-manager integration (default-disabled):** Added `EngineeringJobWorkerManager` in `jarvis_core/engineering_jobs.py` and wired it into `LocalChatServer` / `make_server` and `POST /api/v1/engineering/jobs/<id>/execute` behind the default-off `engineering_execution_enabled=False` gate (not exposed as a production CLI flag). Enforces bounded concurrency (`max_concurrent_jobs=1`), explicit human-bound one-use approval, permission revocation, cancellation, quarantine, shutdown cleanup, and patch-only delivery.
- **Security review handoff:** Prepared [M09_SECURITY_REVIEW_HANDOFF.md](M09_SECURITY_REVIEW_HANDOFF.md) with implementation map, threat model, recorded acceptance evidence, and unresolved security questions for an independent reviewer.

### Approved Acceptance Revision and Final Delivery (2026-11-28)

**Confirmed (project owner decision):**

- **Implementation delivery:** **GO.** M09 delivers durable schema-v19 engineering jobs, authenticated plan/approval/cancellation/patch-review routes, bilingual EN/AR dashboard controls, bounded `EngineeringJobWorkerManager` wired behind the default-off execution lock, opt-in restricted Docker acceptance backend, and validated patch-only delivery.
- **Merge acceptance (production execution disabled):** **GO**, subject to CI and final owner PR approval. Independent human security review is deferred as a merge prerequisite while production execution remains strictly disabled (`engineering_execution_enabled=False`, no CLI flag/env var/UI/HTTP bypass, `POST /execute` returns HTTP `423 real_execution_disabled`).
- **Production execution activation:** **NO-GO.** Independent human security review remains mandatory before activating production execution. Docker Desktop/WSL2 host containment is not independently certified; image supply-chain governance, operator activation policy, and quarantine-clearance policy remain outstanding activation requirements. No later milestone may bypass these requirements without explicit approval and appropriate security evidence.
- **Preserved verification evidence (tested implementation SHA `c14d84c41df5ae84fcde7a1394ad5400492e463a`):**
  - Full Python regression: **504 run, 494 passed, 10 skipped, 0 failures, 0 errors** in 287.182s (runner exit code `0`; PowerShell 5.1 `Start-Process` serialized `exit_code: null` in `C:\Temp\jarvis-m09-security-review-regression-20261128.exit.json` without a cached `.Handle`, while the runner exited `0` and the full log confirmed `OK (skipped=10)`). All 10 skips were platform/privilege dependent (`WinError 1314` Windows symlink privilege, POSIX descriptor race check, non-Windows host guard).
  - Node regression: **28/28 passed**.
  - Targeted post-security-repair tests: **13/13 passed**.
  - Focused execution-gate verification: **5/5 passed** (`engineering_execution_enabled=False`, restart quarantine/no auto-resume, HTTP 423 lock, fail-closed Docker backend, capability manifest gate).
  - Live Qwen 3.5 4B authenticated workflow (coding, testing, failure analysis, automatic repair, patch-only export): **PASSED** (`exit_code: 0`).
  - Authenticated EN/AR browser acceptance: **PASSED**.
  - Docker containment acceptance (within documented synthetic test scope) and cancellation acceptance (6 cases across 3 consecutive runs): **PASSED**; residual `jarvis-m09-*` containers: **0**.

### CI reliability and mandatory Docker acceptance prerequisites

- **Mandatory local Docker acceptance command (PowerShell):**
  - `$env:JARVIS_REQUIRE_DOCKER_ACCEPTANCE="1"; python -m unittest tests.test_docker_execution -v`
  - **Prerequisites:** Docker Desktop Linux engine running under the `desktop-linux` context and the exact digest-pinned image `python@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b` already cached locally (never auto-pulled at runtime).
  - When `JARVIS_REQUIRE_DOCKER_ACCEPTANCE=1` is set, missing prerequisites **fail explicitly** instead of skipping. In ordinary CI (`JARVIS_REQUIRE_DOCKER_ACCEPTANCE` unset), only the three live-container acceptance tests skip when those prerequisites are absent; mocked security and archive tests always run.
