# M12-C — Local-First Autonomous Software Engineering

**Status:** Implementation foundation in progress on `feature/m12-c-autonomous-engineering`. No local model or Docker acceptance was run in this implementation session. Production execution remains disabled.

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
- Engineering stage, test results, and bounded repair-attempt progress are persisted through existing job events/results. Authorized resource limits are durable; per-job measured RAM/CPU/VRAM usage is not yet reported by the backend and remains a follow-up.
- Project-bound plans require an explicit writable path list. Test/verification paths are denied as writable paths. The local model may inspect indexed test files as read-only evidence.
- `AgentTaskInput.writable_paths` is included in authorization snapshot hashing; model proposal validation, backend changes, and exported artifacts are restricted to that list.
- The Docker backend now stages verification assets separately in `/verification` as root-owned read-only files, uses `/workspace` for approved code edits, and fails fixed test discovery when zero tests are found. This code change is **not yet verified by a live Docker canary**.
- Successful job execution produces a persisted, digest-bound verification packet with task revision, repository/base commit, command identity, test-result digest, artifact-set digest, and per-criterion review status. It explicitly sets `trusted_completion=false`; a model or job result cannot mark the M12-A task complete. Independent criterion mapping and trusted verification remain required.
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

## Deferred Live Acceptance and Production Gates

1. Owner-approved local Qwen/Bonsai inference and local model routing with the configured provider and explicit model lifecycle admission.
2. Docker Desktop/WSL2 verification of separate writable code and immutable verification assets, command restrictions, resource bounds, cancellation/process-tree cleanup, and artifact scope.
3. Complete repair and acceptance-criterion verification using actual isolated test results and an independent trusted verifier.
4. Restart, authorization revocation, stale repository/task, and resource-pressure acceptance under controlled execution.
5. Independent security review before any production execution activation. M09 HTTP 423 remains in force until all M09 gates pass.
6. Owner-approved GitHub permission decision and independent review before any non-mock write adapter. Jarvis production GitHub access remains read-only.

M12-B external providers remain optional and disabled by default. T3 Code, Codex, OpenCode, and paid APIs are not required by the local workflow.
