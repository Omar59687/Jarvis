# M12-C — Local-First Autonomous Software Engineering

**Status:** Scoped real local acceptance **PASSED** at implementation commit `950cb176a96e0ab3bbd3fe8ff2ed3974195d2f88` (evidence: `eval/.m12c-acceptance-real-5/evidence.json`). This closes the M12-C synthetic real-acceptance gate only. Production execution remains disabled.

**Preserved gates:** Normal M09 execution remains HTTP 423; M11-A workflow diagnosis remains HTTP 503; M12-B external delegation remains default-off; production GitHub remains read-only. The explicit M12-C live-acceptance switch is restricted to the pinned synthetic Qwen/test/source/command/resource scope below and is not production activation.

## Confirmed Architecture

M12-C composes the existing M12-A project/task records, M09 durable engineering jobs and isolated execution backend, M10 local model routing/lifecycle controls, and M12-B external-agent adapters. The engineering job remains the durable execution/progress record; a project binding in its approved plan pins the M12-A task revision, acceptance criteria, repository/base commit, selected local model, and writable path scope. No second task-status database or worker queue was added.

The existing bilingual developer/engineering dashboard now lets a user select local-only execution and a local model. The authenticated `POST /api/v1/engineering/jobs/from-project-task` foundation binds an engineering job to an existing project task; its M09 approval digest covers the embedded project binding and allowed paths. Approval, execution claim, and the active-worker authorization watcher recheck the project-task revision. Changes to unrelated or stale tasks fail closed.

## Local Model Routing

Implemented allowlisted local choices:

| Model | Routing behavior and evidence |
|---|---|
| `qwen3.5-4b` | Default and evidence-based route. M10 measured 21/25 (84%), faster than Bonsai 27B in the cited smoke slice. |
| `ternary-bonsai-2-9b-q2_0` | Explicit local selection only. M10 measured 20/25 (80%), below Qwen's 21/25; no parameter-count escalation. |
| `prism-ml/bonsai-27b` | Explicit selection or future evidence-based escalation only. Existing M10 six-case smoke results were 5/6 for both Qwen and Bonsai 27B, with Bonsai ~2.8× slower; no default escalation is justified. |

The router is constrained to local providers. External preference is rejected, and there is no external fallback on local-model failure. Existing `ModelLifecycleCoordinator` remains responsible for single-model residency, RAM/VRAM admission, and explicit switching; no thresholds or auto-load defaults were changed. The implementation does not load models during routing.

## Implemented Workflow Foundation

- Reuses M12-A requirements, acceptance criteria, repository identity, and revision-bound project tasks.
- Reuses M09 commit-pinned indexed source, persisted plan, exact human approval, one-use authorization, worker generations, command allowlist, bounded resources, cancellation, permission revocation, restart fencing/quarantine, artifact validation, and dashboard progress/results.
- Engineering stage, test results, bounded repair-attempt progress, resource admission, and M09 cgroup memory/CPU/process samples are persisted through existing job progress/results. The scoped real acceptance measured cgroup usage; see [Real acceptance closure](#real-acceptance-closure).
- Project-bound plans require an explicit writable path list. Test/verification files are kept out of planning and repair model context; only their commit-pinned digests and count are bound into the approved plan. Failure details from protected tests are withheld from the model. The Docker backend stages protected tests in root-owned read-only `/verification` and a post-implementation copy of the approved writable source artifact set in root-owned read-only `/verification-code`; tests run against that exact immutable copy.
- `AgentTaskInput.writable_paths` is included in authorization snapshot hashing; model proposal validation, backend changes, and exported artifacts are restricted to that list.
- The Docker backend uses `/workspace` for approved code edits, `/verification` for immutable tests, and `/verification-code` for an immutable snapshot of the implementation under test. It rejects zero-test discovery and a final artifact digest that differs from the tested snapshot. This code change is **not yet verified by a live Docker canary**.
- A successful, non-simulated run can produce a process-authenticated receipt only after the backend is the inspected `RestrictedDockerBackend`, resource admission and cgroup usage are observed, cleanup is verified, the protected-suite digest matches, the tested immutable source snapshot equals final exported artifacts, and actual unittest outcomes pass. The receipt binds task revision, repository/base commit, approved plan and authorization, source snapshot, resource-admission digest, final artifact-set digest, protected-suite digest, executed command identity, observed outcomes, and container containment attestation. Simulated results cannot receive this receipt.
- The persisted verification packet explicitly sets `trusted_completion=false`; it does not auto-complete the M12-A task. An owner-approved `criterion_command_map` binds criteria to the fixed test command; only mapped criteria with actual passing protected-test outcomes are written as `verified_execution` evidence with the full execution binding. Unmapped criteria remain unverified. Receipt authentication is process-local, and live Docker enforcement has not yet been verified.
- An approval-bound GitHub delivery contract and deterministic mock adapter cover feature-branch, commit, push, PR and CI-status call ordering. The adapter refuses non-test adapters. Production GitHub remains read-only; no GitHub permissions or app configuration changed.

## Evidence and Limitations

- **Unit-tested in this branch:** local-only routing and provider rejection; synthetic end-to-end project-task → plan → exact approval → mock execution → persisted review packet; stale task revision rejection; protected path rejection; proposal writes outside scope rejected; bounded repair; existing M09 approval, resource, cancellation, restart, quarantine, artifact and permission-revocation tests; and mock approval-controlled GitHub delivery.
- **Mocked only:** The synthetic engineering workflow uses a deterministic local-provider fixture and fake execution backend. It does not demonstrate actual Qwen/Bonsai inference, OS process execution, code changes applied in Docker, or real GitHub writes.
- **Existing tests/evidence reused:** M10 model benchmarks and lifecycle/resource tests; M09 Docker execution canary tests and normal execution `HTTP 423` gate; M12-A project/task/trusted-evidence controls; and M12-B external integration controls. Historical Docker canaries do not verify the new read-only `/verification` mount behavior.
- **Not enabled:** production execution, automatic project-task completion, local model auto-load, external provider dispatch, GitHub writes, merge, and deployment.

## Acceptance Scenarios

| Scenario | Current evidence/status |
|---|---|
| Local-only synthetic implementation path | Mocked end-to-end test passes; no external service needed. |
| Failed test then bounded repair | Existing `test_engineering_runtime` fake-supervisor coverage. |
| Repair budget exhaustion | Added deterministic bounded-loop regression. |
| Unauthorized/protected path edit | Scope and read-only verification asset unit tests; new Docker enforcement awaits live canary. |
| Insufficient RAM/VRAM and model-provider failure | Existing lifecycle/provider tests; no hardware/model loaded for this session. |
| Cancellation during command, stale task/repository, authorization revocation | Existing M09 worker/runtime tests plus project revision binding tests. |
| Restart recovery | Existing M09 recovery tests; no auto-resume. |
| Independent verification failure | Synthetic results are marked simulated; review packet stays untrusted and project task remains incomplete. |
| Local-only without external providers | Router and synthetic tests; external routing explicitly rejected. |
| GitHub delivery approval | Mock-only adapter tests; production writes fail closed. |

## Real Acceptance Closure

**Implemented evidence:** The owner-run real local acceptance completed with overall `PASS`. The run was bound to base commit `950cb176a96e0ab3bbd3fe8ff2ed3974195d2f88`, used provider `llamacpp` and real `qwen3.5-4b` inference, and completed one project/task-bound job. The plan was approved against its recorded digest; execution evidence is marked complete and has provenance `trusted_restricted_execution_observation`.

The generated, validated diff was exactly one file:

```diff
--- a/examples/m12c_live_acceptance/src/discounts.py
+++ b/examples/m12c_live_acceptance/src/discounts.py
@@ -9,4 +9,4 @@
     if price < 0 or percent < 0 or percent > 100:
         raise ValueError("price or percent is outside the supported range")

-    return (price - percent).quantize(Decimal("0.01"))
+    return (price - price * (percent / Decimal("100"))).quantize(Decimal("0.01"))
```

The first fixed `python_unittest` command exited `1`, triggering autonomous failure analysis and repair; the second exited `0`. Independent protected verification recorded **3 tests, 0 failures, 0 errors**, against the exact tested artifact digest. The final job state was `completed`. The evidence records `trusted_project_evidence_recorded=true`, a verified criterion result, and complete execution evidence. It also explicitly records `trusted_completion=false`: no M12-A task auto-completion or general completion authority is established.

Measured resource evidence:

| Measurement | Recorded value |
|---|---:|
| Admission free RAM / required | 4,970,852,352 / 4,831,838,208 bytes |
| Admission free VRAM / required | 4,625,268,736 / 4,294,967,296 bytes |
| Host RAM free before / after | 8,185,880,576 / 2,715,156,480 bytes |
| Host VRAM free before / after | 7,760,510,976 / 4,625,268,736 bytes |
| Container peak memory / configured cap | 37,244,928 / 536,870,912 bytes |
| Container peak processes / configured cap | 2 / 32 |
| Command limits | 60 CPU seconds; 120 wall seconds; 64 MiB writable; 256 KiB output |

The evidence reports clean cleanup and zero remaining owned containers. These measurements describe this one acceptance run and are not general capacity or performance guarantees. The evidence file, its accompanying local acceptance data, and evaluation holdouts are preserved locally and are not part of this documentation commit.

**Scope of closure:** This run demonstrates the pinned synthetic scenario only. It does not authorize production execution, broaden the live-acceptance allowlist, or prove restart/revocation/resource-pressure behavior beyond the evidence already described in their respective tests. Existing gates remain: normal M09 execution HTTP 423; M11-A workflow diagnosis HTTP 503; M12-B external delegation default-off; production GitHub read-only; no automatic task completion, merge, or deployment. Independent security review and all applicable M09 production gates remain required. M12-D is not started by this closure.

## Owner-Run Live Acceptance Procedure (Historical)

### Automated deterministic acceptance setup

Run this single command from the repository root in PowerShell:

```powershell
.\scripts\run_m12c_acceptance.ps1
```

It creates/reuses an isolated database at `eval/.m12c-acceptance/`, creates
separate bootstrap and minimum-permission synthetic principals, registers and
indexes the current repository commit, creates the pinned project/task, and
submits the complete source/protected-path/criterion mapping to the authenticated
planning endpoint using a deterministic provider. Re-running is safe: an
existing successful plan is reused and duplicate project/task/job counts fail
the acceptance. Failures produce bounded sanitized diagnostics; the prior
acceptance database is not opened or modified. This verifies planning only and
does not start Qwen, Docker, or execution.

### Automated real local acceptance (Completed; do not repeat for this closure)

When the owner explicitly approves a live acceptance session (and Docker Desktop Linux is already running with the cached M09 image and sufficient RAM/VRAM headroom), run this single command from the repository root in PowerShell:

```powershell
.\scripts\run_m12c_acceptance.ps1 -Mode real
```

This mode is strictly separated from the default deterministic mode (`.\scripts\run_m12c_acceptance.ps1`) and uses its own isolated state directory (`eval/.m12c-acceptance-real/`). It reuses the verified `llama.cpp` `b12843` runtime and pinned `Qwen3.5-4B-Q4_K_M.gguf` model defaults, runs the fail-closed RAM/VRAM/Docker/image preflight checks, starts the bounded `llama-server` router with `--no-models-autoload`, prepares the isolated database/principal/repository/project/task automatically without dashboard navigation or manual ID entry, generates the plan with live `qwen3.5-4b`, prints the exact commit-pinned plan for interactive `APPROVE` confirmation, executes the approved implementation through Jarvis in Docker with bounded repair, collects independent verification evidence, resource measurements, and the final unified diff into `eval/.m12c-acceptance-real/evidence.json`, and cleans up only the `llama-server` process, owned model residency, and task-labeled Docker containers it started.

The legacy interactive dashboard launcher (`scripts/start_m12c_live_acceptance.ps1`) remains available below for manual inspection if needed.

This is the single synthetic test-only scenario. The source has a realistic
percentage-vs-currency discount defect at
[`examples/m12c_live_acceptance/src/discounts.py`](../examples/m12c_live_acceptance/src/discounts.py).
Protected cases live at
[`verification/m12c_live_acceptance/test_discounts.py`](../verification/m12c_live_acceptance/test_discounts.py);
they are not part of model context. The approved task maps its one acceptance
criterion to the fixed `python_unittest` command. The verifier compares the
tested immutable code snapshot with final exported artifacts.

**Stop condition:** wait until the owner confirms the laptop is free. Do not run
the following during normal teaching or while resource headroom is insufficient.
The script does not start Docker Desktop, pull/build an image, change global
settings, or start model autoload. It checks the already-running Docker engine,
cached pinned image, model/runtime hashes, and initial memory/GPU headroom.

From the repository root in PowerShell, supply the already-installed local
paths and existing Jarvis principal/database:

```powershell
.\scripts\start_m12c_live_acceptance.ps1 `
  -LlamaServerExe "<verified llama.cpp b12843 llama-server.exe>" `
  -QwenModelPath "<verified Qwen3.5-4B-Q4_K_M.gguf>" `
  -PrincipalId "<existing Jarvis principal ID>" `
  -DatabasePath "<existing Jarvis SQLite database path>"
```

The launcher refuses an occupied `127.0.0.1:1236` and never stops an unknown
process. If Jarvis port 8765 is already occupied, pass an idle `-JarvisPort`
such as `8766`; it will not close the existing application.

The script checks the pinned Qwen SHA-256 and M09 Docker image digest, requires
Docker Desktop Linux to be **already running**, and refuses preflight below
4 GiB free system RAM, below 4 GiB free VRAM, or above 1536 MiB external VRAM
before Qwen is loaded. Before Docker execution the server rechecks Qwen
residency, idle inference, telemetry, at least 4 GiB runtime RAM plus the
512 MiB container allowance, and 4 GiB free VRAM. It uses the existing M10 b12843 profile (8K context,
single model, no autoload/download, bounded cache) and starts Jarvis with
`--m12c-live-acceptance`. The server then rechecks at least 4 GiB free RAM and
4 GiB free VRAM while Qwen is resident before dispatching the container.
These thresholds are fail-closed and unchanged. Model inference and fixed
isolated test commands run sequentially; Qwen is not generating while the
untrusted test process runs. Docker is CPU/network-isolated with a 512 MiB
container memory cap.

In the paired Jarvis dashboard:

1. Select the registered Jarvis repository at the pushed M12-C branch commit.
2. Click **Create synthetic M12-C project/task**. It creates an M12-A project
   and task with the pinned source/test paths and approved criterion mapping.
3. Keep **Qwen 3.5 4B** selected. Review the exact plan, task/base commit,
   source scope, protected-test digest, command and resource limits; approve
   that exact plan.
4. Click **Execute approved isolated local scope** and confirm.
   The server accepts only the pinned source digest, protected suite digest,
   task title/criteria, Qwen, and fixed unit-test command. Other jobs continue
   to receive HTTP 423. Maximum concurrency is one, repairs are bounded to two,
   and the command timeout is 120 seconds.
5. Refresh the job to see stage, failed initial test, repair attempt, final
   result and measured cgroup/resource admission fields. Then request
   **Review independent execution evidence**. A trusted receipt is issued only
   for real, non-simulated Docker execution, verified cleanup, immutable
   protected tests/code, passing observed unittest results, and a final
   artifact digest equal to the snapshot actually tested.
6. Inspect/export the validated patch. The project task is **not** automatically
   completed; its trusted criterion evidence is recorded for owner review.
   No changes are applied to the canonical repository and no GitHub write,
   merge, or deployment occurs.

If resource admission, Docker image checks, actual test summaries, immutable
snapshot checks, or cleanup fail, stop: the job fails/quarantines and no trusted
receipt is issued. Resource usage is recorded when the container exposes cgroup
v2 counters; missing measurements remain explicitly unavailable, not estimated.

## Deferred Live Acceptance and Production Gates

1. Owner-approved local Qwen inference and lifecycle admission; no model was loaded during preparation.
2. Live verification of the prepared Docker Desktop/WSL2 readonly-test/code snapshot canary, command restrictions, resource bounds, cancellation/process-tree cleanup, and artifact scope.
3. Successful local-model repair with the protected suite withheld from model context; measure actual RAM/VRAM and container cgroup usage.
4. Restart, authorization revocation, stale repository/task and resource-pressure acceptance in the scoped mode.
5. Independent security review before production execution activation. M09 HTTP 423 remains in force outside this narrowly scoped owner-run acceptance mode and until all M09 gates pass.
6. Owner-approved GitHub permission decision and independent review before any non-mock write adapter. Jarvis production GitHub access remains read-only.

M12-B external providers remain optional and disabled by default. T3 Code, Codex, OpenCode, and paid APIs are not required by the local workflow.
