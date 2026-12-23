# Jarvis 2.0 — Roadmap

**Status:** M01-A through M01-E, M02-A through M02-D, Q01, M03-A, P2-A, M05, M06, and M07 implementation are present in project history. P2 owner acceptance remains open. M06-A provides approval-controlled file changes in private per-proposal task workspaces. M06-B adds only a non-executing Windows isolation assessment and architecture; neither changes registered repositories nor enables command execution, verification, or promotion. M07 is complete on `main` via PR #22; it delivers a local tray companion and does not add desktop automation.

## Phase gates

For each milestone:

1. Approve a written scope and acceptance criteria.
2. Implement only that milestone on a feature branch.
3. Run its targeted checks, relevant earlier-milestone regression checks, and integration checks.
4. Review security, privacy, permissions, dependencies, and license changes.
5. Record evidence and unresolved limitations.
6. Do not proceed to the next milestone until the user approves the gate.

## Milestones

| ID | Name | Intended outcome | Gate examples |
|---|---|---|---|
| M01 | Second Brain Foundation | Local workspaces, durable evidence-linked memories, approved-folder sync, scoped search, approval and reversible deletion | M01 criteria in [M01_SPEC.md](M01_SPEC.md); local-only operation; isolation; migration/restore checks |
| M02 | AI Intelligence Engine | M02-A through M02-D and Q01 merged; later work requires separate approval | Loopback/model allowlist; separate indexes; single-workspace authorization; evidence selection, context limits, citation diagnostics and reproducible evaluation |
| M03 | Desktop, Dashboard and Voice | M03-A synthetic Knowledge Galaxy prototype merged; M03-B1 proposes bounded local single-turn chat alpha; production desktop/dashboard and voice remain future work | Windows compatibility; accessibility/RTL; secure local sessions; local audio processing; permission-bound native APIs |
| M04 | Integration Platform | Versioned APIs and reviewed MCP/API connectors, GitHub and OpenCode integration | Per-tool authorization; secrets handling; connector isolation; approval for writes |
| M05 | Developer Intelligence 2.0 | Incremental, source-grounded cross-file repository understanding reusing the existing P3 infrastructure | Snapshot safety; bounded symbols/references/graph; workspace isolation; validated file/line evidence; honest parser coverage; Python and Node CI |
| M06 | AI Software Factory | Approval-controlled bounded file-change proposals in private task workspaces | M06-A: separate apply capability, exact-diff approval, stale/replay denial, atomic writes/recovery; M06-B: Windows isolation assessment only; execution/verification/promotion remain gated |
| M07 | Native Windows Desktop Assistant | Local tray companion for the existing authenticated dashboard, backend status, optional shortcut, opt-in notifications, and existing push-to-talk UI; no computer automation | Single-instance and graceful companion lifecycle; numeric-loopback-only health; no autostart; preserve browser session and M04/M06 permissions |
| M08 | Mission Mode, Proactivity and Reliability | Opt-in proactive suggestions and bounded multi-step missions | Explicit goals, permission policy, budget/time limits, audit, stop control, failure recovery |
| M11-A | Read-only GitHub engineering intelligence | Workspace-scoped GitHub App device authorization, credential-vault storage, repository/PR/issue/CI evidence, provenance-aware local planning and proposals | Mocked security/permission tests; owner-configured live acceptance on a synthetic repository; no GitHub writes; preserve HTTP 423 execution gate |
| M12 | Autonomous Intelligence & Engineering | Evolution into a persistent, resource-aware software engineering manager across five logical packages (M12-A through M12-E) | Workspace/principal isolation; human-approved plans and writes; controlled external coding-agent contracts; bounded retrieval; preserved security gates |
| M13 | Production Readiness | Unified lifecycle, Windows installer/onboarding, refined UI/voice/companion, resource optimization, durable recovery, independent security review, and Jarvis V1 release | End-to-end autonomous project challenge; independent security review; packaging and V1 release criteria |
| P2-A | Authenticated Memory and Evidence Chat | Proposed first memory-powered chat using one authorized workspace, citations, and explicit memory approval | Server-derived actor identity; READ/WRITE checks; one-workspace RAG; citation provenance; no transcript persistence; approval snapshot/replay tests |
| P2-A1 | Trusted Principal and Workspace Session Binding | Bind paired sessions to one explicitly configured principal; expose READ-filtered workspace listing and validated session selection | Identity spoof rejection; exact Host/Origin/CSRF; cross-workspace denial; revocation clears selection; existing chat regressions |
| P2-A2 | Evidence-backed Chat | Reuse provider-neutral RAG and permission-filtered documents plus approved memories | READ rechecks; strict citation validation; bounded provenance; abstention; no cross-workspace access |
| P2-A3 | Human-approved Memory | Create editable pending candidates and explicit review/approval/rejection actions | Current WRITE; exact source/content snapshot; explicit UI confirmation; replay/stale/cross-workspace rejection |
| P2-A4 | Connected Knowledge Galaxy UI | Bind workspace selection, evidence cards, candidate editing/review, and bilingual RTL to the local APIs | Same-origin CSRF; ephemeral transcript; general-chat mode; accessible controls; no automatic model action |
| P3 | Developer Intelligence | Understand explicitly registered local repositories through commit-bound, permission-filtered evidence | Explicit terminal approval; no code execution; bounded index; source citations; stale snapshot invalidation; local provider only |
| P4 | Supervised Coding Agents | Future supervised coding tasks in isolated, disposable repository workspaces | M06 adds private application-scoped task workspaces only; OS isolation, command execution, verification, promotion, and agent runtimes remain gated and unavailable |

## Dependency notes

- M01 precedes model and agent features because workspace and memory permissions are foundational.
- M02 depends on M01 evidence and retrieval interfaces.
- M03 can proceed after stable local service interfaces exist; voice and 3D visualization must not bypass authorization.
- M04/M05/M06/M07 should use one shared permission/audit model rather than inventing per-integration authority.
- M08 depends on tested reliability and stop/recovery behavior across earlier milestones; it is not a shortcut around their approval gates.

## M08-A status

M08-A scope was approved for the `feature/m08-a-mission-foundation` branch at
baseline `94b056732038e9cdf1d106aa4fa9838508800da6` and merged to `main` as
PR #24 at `a8e4c698719e6f9f8f042e3919dbe549535ecb9a`. The concurrent mission
creation recovery validates both goal and limits digests. See [M08-A
specification](M08A_MISSION_FOUNDATION_SPEC.md) and [implementation
status](M08A_IMPLEMENTATION_STATUS.md).

## M08-B status

**Confirmed scope:** bounded, provider-neutral mission planning with an
optional local model, deterministic fallback, structured dependency-validated
steps, repository context from approved commit-pinned Developer Intelligence,
and append-only provenance. Planning cannot authorize execution; M08-A's
simulation-only boundary remains in force. Python is the primary development
language. Independent local Python coding is a future direction; T3 Code and
other external coding agents remain optional integrations. Dedicated Java and
other language support is deferred.

**Implemented and merged to `main` at `debea200e0c9e205ff54e00ab290a2098b72d9f3`:** the `MissionPlanningService`
offers deterministic and optional local-model proposals, strict JSON
validation, bounded attempts and provider timeout contracts, estimated context
budgeting with output reserve, repository context retrieval and mission audit
provenance. This does not implement autonomous coding, execution, M08-C,
provider selection UI, or exact token accounting. See [M08-B mission planning](M08B_MISSION_PLANNING.md).

## M08-C status

M08-C is merged through PR #26 at
`eca012ace5c1247d682c1821cef1598a5f8d5578`. It adds opt-in workspace/principal preferences,
permission-fenced deterministic evidence suggestions, bounded synchronous
scheduling while the explicitly started backend is serving, and an
authenticated bilingual dashboard inbox. It adds no model calls, mission
execution authority, autostart, external service, or notification delivery.
See [M08-C implementation and acceptance](M08C_IMPLEMENTATION.md).

## M08-D status

M08-D was accepted at feature commit
`ecd40afd42588bbb3c26418a31d22933cd1b513a` and squash-merged by PR #27 to
`main` at `2c22f586c98641569a3bc7460c4eeae227444242`. Its merged tree matches
the accepted feature tree. It reconciles safe startup recovery with the
existing manager/workspace authorization model, atomically commits mission
simulation progress with task progress and checkpoints, fences concurrent
operations and permission revocation, settles ambiguous simulation
reservations on recovery, and expires overdue missions. Recovery never
resumes work. Schema remains v18; no migration or new dependency was needed.
See [M08-D implementation and acceptance](M08D_IMPLEMENTATION.md).

## M08-E status

M08-E integration, live local-model, and interactive browser acceptance are
complete on `feature/m08-e-acceptance` from verified `main` SHA
`2c22f586c98641569a3bc7460c4eeae227444242`. The permanent development
directory is `C:\AI Projects\Jarvis`; existing milestone worktrees remain
registered as recoverable archives. Live local-model acceptance completed for
both `qwen3.5-4b` (5/5 structured local-model plans) and `prism-ml/bonsai-27b`
(3/5 structured local-model plans, 2/5 safe deterministic fallbacks on
`malformed_json`, 0 failures) with repository evidence, capability denial,
authorization separation, and idempotent replay verified. Interactive headless
Chrome browser acceptance passed 18/18 checks against an isolated synthetic
database and loopback backend, uncovering and verifying fixes for two
proactivity preference persistence defects (`jarvis_core/proactivity.py`
cooldown upsert and `prototypes/m03_b1/app.js` pre-render input capture). Full
Windows Python and Node regression suites passed after those fixes. See
[M08-E implementation and acceptance](M08E_IMPLEMENTATION.md).

## M10 status

**Implemented and closure-verified on `feature/m10-inference-foundation` (from `main` `95ff600a2e4e0975da41b940be484afbdb5595e6`; original `feature/m10-local-intelligence` preserved at `874dcccccd032c00f59e05ce5c3f1f9a0247453b`):**

- **Direct `llama.cpp` `b12843` integration & opt-in local engineering profile:** Implemented loopback-only `LlamaServerClient` (with optional per-call `timeout`), `LlamaServerLifecycleAdapter`, and portable opt-in `qwen4b_local_engineering_profile()` (`ctx=8192`, `kv=q8_0`, `parallel=1`, `cache-ram=0`, `ctx-checkpoints=0`, `no-cache-prompt=true`, `reasoning-budget=0`, `no-mmproj=true`, `models-max=1`, `auto_escalation=False`, `auto_load=False`) in `jarvis_core/llamacpp.py` and [LOCAL_ENGINEERING_PROFILE.md](LOCAL_ENGINEERING_PROFILE.md). Production inference defaults remain unchanged; Bionic and Bonsai models remain compatible.
- **Selected candidate & corrected 205-call full process-tree endurance:** `Qwen3.5-4B-Q4_K_M.gguf` (`qwen3.5-4b`, SHA-256 `25082A7DD3776CC3C741C6347D3BD04523F05796607B3FBC32FA3A25DFA1418C`) passed 205 consecutive engineering inference calls (164 tasks, 0 recycles, 0 provider failures, 0 OOM/resource stops) with full router + model-worker process-tree accounting (`+10.75 MiB` max post-warmup aggregate private drift, `+0.0135 MiB/call` slope, `+2.0 MiB` VRAM drift, `2,323 MiB` min free RAM, `0.534s` clean unload to `0` workers / `201 MiB` VRAM).
- **Engineering intelligence & matched M09 vs M10 results:** On fresh unfamiliar Python repositories (`INDEP_18`: `cache_store` + `url_router`), M10 scored **`17/18` (`94.4%`)** vs matched M09 **`12/18` (`66.7%`, `+27.7 pp`)**, verifying local mission planning (`2/2`), Python AST/unclosed-fence bounded repair (`2/2`), `analyze_failure` repair, and 1536-token complex reasoning budgets. On the `30`-case held-out split of the **original frozen M10 v1 dataset** (`eval/datasets/m10_benchmark_cases.json`, SHA-256 `a2df9013...`), M10 scored `17/30` (`56.7%`) vs M09 `12/30` (`40.0%`), with rigid exact-substring scoring limitations (`"not supplied"`, `["follow", "system"]`) and missing saved raw responses preventing retrospective semantic classification. A separately prepared advanced V2 benchmark is **unavailable** in the current repository and is not claimed as completed.
- **Isolated functional repair & sequential Docker lifecycle:** Live `qwen3.5-4b` end-to-end repair passed inside the M09 disposable Docker sandbox (`m10-func-eviction`, `exit_codes=[0, 1, 0]`, 5/5 containment probes); sequential 2-task `RestrictedDockerBackend` lifecycle and `backend.close(task_id)` cleanup were verified (`0` leftover containers) using a deterministic stub adapter over real Docker.
- **Remaining limitations & gates:** Production code execution remains strictly disabled (`HTTP 423 real_execution_disabled`) pending independent human security review of the Docker Desktop/WSL2 host boundary. Jarvis is **not** hallucination-proof or fully autonomous in production. Everyday multitasking with both Zen and VS Code simultaneously open remains **pending** (VS Code was not open, and a `3.52 GiB` Zen session + WSL2 VM left `2.47 GiB` free RAM on the 15.31 GiB host). All original 170 frozen benchmark checkpoints and verified backup remain preserved. See [M10 implementation and acceptance](M10_IMPLEMENTATION.md) and [LOCAL_ENGINEERING_PROFILE.md](LOCAL_ENGINEERING_PROFILE.md).

## Current state and next task

### M11-A limited-scope closure (2026-12-01)

**Implemented and verified:** Retain the authenticated, workspace/principal
isolated read-only GitHub integration and its bounded evidence/provenance
collection. No GitHub write API is exposed. Previously accepted Jarvis
capabilities outside M11-A are preserved.

**Deferred:** Automated workflow-failure diagnosis is unavailable through
production APIs. Both GitHub analysis and coding-proposal workflow-evidence
entry points fail closed with an explicit unavailable response before evidence
retrieval or model invocation. Diagnostic implementation and evaluation
artifacts are retained locally, not removed or staged. The fresh holdout passed
fixture verification, semantic review, and integrity freezing, but final
readiness stopped before inference: 20 empty candidate sets, ten with reported
truncation. No final semantic accuracy was established and the internal cause
is undetermined. Qwen intelligence failure was not demonstrated. See
[M11-A limited-scope closure](M11A_CLOSURE.md).

Operational local-model lifecycle verification does not establish independent
diagnostic accuracy. Production diagnostic activation and engineering execution
remain disabled behind separate acceptance/security gates. Do not expand
M11-B as part of this closure.

### M11-B VS Code client (2026-12-01)

**Implemented and owner-accepted (PR #32 merge-ready):** TypeScript private-VSIX
client (`jarvis-private.jarvis-vscode@0.1.0`), loopback-only backend connection,
paired `SecretStorage` session, authorized workspace selection, explicit general
and selected-code chat routing, registered-repository search and grounded Q&A,
read-only GitHub/CI browsing routes, user-triggered coding proposals with native
diff preview and isolated task-workspace apply confirmation, `CoordinatedModelProvider`
on-demand `llama.cpp` loading with separate preload (4,630 MiB) and resident
(2,048 MiB) RAM floors, actionable sanitized 503/504 errors, cancellation, and
disconnect. Owner-performed live manual acceptance passed 14/14 checks against
the installed extension and live local `qwen3.5-4b` backend; automated Python
3.12 (653 run, 640 passed, 13 skipped, 0 failures), dashboard Node (32/32), and
VS Code extension (10/10 + VSIX packaging) suites passed. See
[M11-B VS Code integration](M11B_VSCODE.md).

**Preserved limitations & gates:** Live authenticated GitHub browsing in VS Code
was not completed (acceptance backend had no GitHub App client ID), source
citation click-navigation is not yet included, repository Q&A does not establish
exhaustive call-site discovery, the UI is an initial functional integration,
M11-A workflow diagnosis remains HTTP 503, and production engineering execution
remains HTTP 423.

## Approved Jarvis V1 Roadmap (M12–M13)

**Confirmed:** The project owner has approved the revised M12/M13 direction for
evolving Jarvis from a local AI assistant into a persistent, resource-aware
software engineering manager capable of understanding projects, planning
development, coordinating external coding agents, reviewing implementation, and
eventually delivering tested applications through GitHub. These are logical
implementation packages, not separate micro-milestones.

### M12 — Autonomous Intelligence & Engineering

- **M12-A:** Project intelligence, persistent project state, documentation management, and improved memory. *(Merged to `main` via PR #33 at `a378fdbfa18c331e04e4a6ef9f3af44ebce621fa`; see [M12-A Project Intelligence](M12A_PROJECT_INTELLIGENCE.md).)*
- **M12-B:** T3 Code and external coding-agent integration foundation. *(Implemented on `feature/m12-b-external-agent-integration`; limited closure does not claim authenticated live provider execution. Live external delegation remains default-off, live mutating execution disabled, and production activation blocked by the documented isolation, authentication, live acceptance, and independent-review requirements; see [M12-B External Agent Integration](M12B_EXTERNAL_AGENT_INTEGRATION.md).)*
- **M12-C:** Local-first autonomous engineering *(scoped real local acceptance PASSED at `950cb176a96e0ab3bbd3fe8ff2ed3974195d2f88`; closure evidence and exact scope in [M12-C Autonomous Engineering](M12C_AUTONOMOUS_ENGINEERING.md))*: the pinned Qwen 3.5 4B synthetic task completed with bounded repair, passing independent protected tests, trusted project evidence, measured resource use, and clean owned-container cleanup. This closes only that acceptance scenario—not production readiness. M09 production execution protections remain; automatic task completion and production GitHub writes remain disabled/read-only, and GitHub delivery remains mock-only.
- **M12-D:** Advanced repository and authorized website intelligence, reusable skills, and visual verification *(limited-scope merge GO on `feature/m12-d-reverse-engineering`; deterministic acceptance 27/27 passed; owner real website acceptance not run)*. Live crawling remains restricted to explicitly authorized use through the paired loopback API, with principal/workspace-scoped origin registration and separate per-crawl confirmation; remote and unattended crawling are not approved. The synchronous DNS resolver can outlast request/crawl deadlines and remains an availability risk. Owner real website acceptance and independent transport security review remain outstanding gates before broader exposure or production-readiness claims. The minimal dashboard exposes commit-bound repository reports and approved skills; reports link to M12-A projects and matching M12-C plans. M12-E does not clear these M12-D or other production gates. See [M12-D Advanced Intelligence](M12D_ADVANCED_INTELLIGENCE.md) and [M12-D Security Review](M12D_SECURITY_REVIEW.md).
- **M12-E:** Implementation includes pinned Playwright/Chromium isolated origin-scoped workflows, authenticated action-review and click confirmation, approved-root bounded file and empty-folder mutation with recovery preview, native Windows reminder notifications, Windows app/UI adapters, and M08 MissionService plans. **V1 voice decision:** ordinary authenticated local voice remains conversational; voice action authorization is disabled in trusted code; authenticated click approval is the only action-approval path. Owner final dashboard acceptance passed (2026-12-12: Arabic/English playback, automatic bilingual switching, explicit language override, cited `teal` `[D1]` before and after bilingual conversation, authenticated `mkdir`/`rmdir` with disk verification, and independent workspace/mode selection); the prior voice-authorization scenario remains failed/unpassed and is not relabeled. Voice response brevity remains imperfect and further voice/conversational refinement is deferred to M13. Phase F and the four-person acoustic pilot are deferred. Conversational voice/text does not currently create action previews; dedicated structured UI controls are required. Multi-step execution remains simulation-only; same-user Windows reparse races and M12-B/M12-D gates remain outstanding. See [M12-E](M12E_PERSONAL_ASSISTANT.md).

### M12 limited-scope closure (2026-12-12)

**Closed at limited scope:** M12-A through M12-E integrated acceptance is
complete on merged `main` at `a2df0023d3d2b957bdaae0c657ffebe54869053e`.
The disposable, single-session offline integration scenario passed 17/17
checks across project/task persistence, commit-pinned repository analysis
linked to a project, approved skill review, evidence-grounded `[D1]` retrieval
and no-evidence abstention, authenticated folder previews/click confirmation
with disk verification, permission revocation, and fail-closed production
execution, external delegation, and voice-action authorization gates.

The owner additionally confirmed on merged `main` that live conversational
STT → Qwen3.5-4B → Piper TTS passed, authenticated click-confirmed `mkdir`
passed, and disk verification of `m12-final-check` returned `True`.
Approximately 10 seconds of initial voice response latency was an
uninstrumented owner observation, not a failed acceptance criterion; retain
it as a future M13 performance-optimization item.

This closure does not enable production execution or external delegation.
Voice action authorization remains disabled; authenticated click approval
remains required. M12-B live provider execution, M12-C/M09 production
execution, M12-D broader website exposure and independent transport review,
same-user Windows reparse-race protections, and deferred M12-E voice quality
work remain restricted or open as documented in their package reports.
M13 implementation and unrestricted production activation are not authorized
by this closure. See [M12-E acceptance and closure evidence](M12E_PERSONAL_ASSISTANT.md#official-limited-scope-closure).

### M13 — Production Readiness

**M13-A (first implementation slice):** Natural-language intent, typed
tool-routing, and bounded pending-intent clarification are implemented and
owner-accepted on `feature/m13-a-intent-tool-routing` (PR review and merge
pending). It reuses existing authenticated project, repository,
mission-planning, and approved-folder preview services. No arbitrary model tool
invocation, pre-approval mutation, production execution, external delegation,
or GitHub write is enabled. See
[M13-A intent and tool routing](M13A_INTENT_TOOL_ROUTING.md) for the dependency
order, acceptance requirements, owner acceptance evidence, and remaining
limitations.

**M13-B (second implementation slice):** Durable single-lifecycle
`WorkflowSupervisor` (schema v29), real local-model `development.plan` with
fail-closed fallback rejection, automatic multi-step routing from normal chat
(`IntentKind.WORKFLOW` / `ToolName.WORKFLOW_RUN`) into the existing approval UI,
and live model-context budget alignment (`8192` default + dynamic
`loaded_context_length`) are implemented and owner-accepted on
`feature/m13-b-workflow-supervisor` (PR review and merge pending). Existing
production execution, external delegation, voice-action authorization, and
GitHub write gates remain unchanged. See
[M13-B durable workflow supervisor](M13B_WORKFLOW_SUPERVISOR.md) for owner
acceptance evidence, optimized Bionic measurements, and differential review
results.

**M13-C1 (repository-aware engineering foundation):** Read-only,
commit-pinned, task-revision-bound `engineering.plan` workflow step with
validated, digest-bound `read_only_context_paths` / `writable_paths` /
`creatable_paths`, symbol grounding, 8192-token Qwen context budgeting, and
evidence-grounded test-framework guidance is implemented and owner-accepted on
`feature/m13-c-local-engineering` (PR review and merge pending). Model-proposed
scopes do not grant execution authorization, `REQ-FX-1` remained unconfirmed
during acceptance and does not implicitly authorize C2 execution, and M09
production execution gates remain preserved. M13-C2 offline implementation is
complete on `feature/m13-c2-autonomous-engineering` with production execution
strictly gated (`HTTP 423 real_execution_disabled`) pending live Docker/Qwen
acceptance and mandatory human security review. See
[M13-C1 repository-aware engineering foundation](M13C1_ENGINEERING_FOUNDATION.md)
and [M13-C2 autonomous engineering](M13C2_AUTONOMOUS_ENGINEERING.md).

**M13-C2 (local autonomous engineering — offline implementation complete,
production gated):** Extends `WorkflowSupervisor`, `EngineeringJobService`,
`RestrictedDockerBackend`, and `LocalPythonEngineeringAdapter` to support
commit-pinned, approval-gated, patch-only autonomous engineering across
disjoint `read_only_context_paths`, `writable_paths`, and `creatable_paths`
with immutable `/readonly-context`, `/verification`, and `/verification-code`
tmpfs isolation, implement-before-test bounded repair (`max_repairs=2`),
redacted protected-test failure feedback, strict 2 GiB RAM / 4 GiB VRAM
engineering admission, and UTF-8 unified diff patch delivery without modifying
canonical repositories. Offline audit remediation and regression tests are
complete on `feature/m13-c2-autonomous-engineering`; **production execution
remains strictly disabled (`HTTP 423 real_execution_disabled`)** and live
Docker Desktop acceptance, live Qwen3.5-4B end-to-end acceptance, and
independent human security review remain **Open** activation gates. See
[M13-C2 autonomous engineering](M13C2_AUTONOMOUS_ENGINEERING.md).

**M13-E through M13-H & V1 shell integration (offline/contract-verified,
production gated):** Integrated on `feature/m13-v1-production-readiness`:
- **M13-E (`skill.list`, `skill.get`, `file.mutate`, `browser.action`, `app.action`)** registered in `build_default_workflow_registry(...)` and described in `_PLANNER_SYSTEM_PROMPT`; skills stay read-only untrusted reference data and consequential actions require workflow-fenced authenticated click approval.
- **M13-F (`external_delegation`)** wired to `ExternalDelegationStepExecutor`, failing closed (`blocked_gated` / `external_delegation_disabled`) by default.
- **M13-G (`github_delivery`)** wired to `GitHubDeliveryStepExecutor`, failing closed (`blocked_gated` / `github_write_disabled`) by default.
- **M13-H (`UnifiedLifecycleCoordinator`)** wired into `LocalChatServer` for deterministic `never_resumed=True` startup recovery (including `personal_assistant`), sanitized `lifecycle` reporting on `GET /health`, and graceful shutdown in `server_close()`.
- **V1 Unified Conversational Frontend Shell (`prototypes/v1_shell/`)** served under `/v1/` with strict CSP and `SECURITY_HEADERS` while keeping `/` intact.
- **Remaining Open gates:** independent human security review of Docker Desktop/WSL2 host boundary before lifting M09 `HTTP 423`, owner live external-agent/GitHub-write activation and credentials, owner live browser/voice acceptance, and final end-to-end autonomous project challenge. See [M13 production readiness](M13_PRODUCTION_READINESS.md).

- **Confirmed Jarvis V1 product requirement:** Complete frontend redesign before V1 release, replacing the current dashboard/VS Code/companion interaction model with a unified, accessible conversational engineering workflow. The user should describe a project goal in ordinary language; Jarvis should guide project/task understanding, show grounded plans and scope for review, request only necessary approvals, and report progress/results conversationally. Do not require users to manually enter project IDs, task keys, source paths, or protected test paths. This is a product/UI requirement, not authorization to weaken backend permission checks or execute work without approval.
- Unified startup and shutdown.
- Windows installer and onboarding.
- Improved dashboard, VS Code, voice (including further voice response brevity and conversational quality refinement deferred from M12-E), and companion experience.
- Resource optimization and reliable model lifecycle.
- Durable workflow recovery.
- Credential management, security, and privacy.
- Independent security review.
- Final end-to-end autonomous project challenge.
- Packaging and Jarvis V1 release.

### Post-V1 — Architecture Simplification and Code-Reduction Audit

**Deferred; not active and not started.** After Jarvis V1 has been accepted and
the owner explicitly authorizes this follow-on, audit architecture and code
volume for unnecessary abstractions, duplicated paths, excessive coupling, and
dead or superseded code. Propose evidence-backed removals or consolidations,
preserve observable behavior and security boundaries, and require focused
regression evidence for each accepted reduction. This is an audit, not a
runtime redesign or permission to begin implementation before that approval.

### Post-V1 — Voice authorization research

**Deferred; not active or authorized.** Any later proposal for hands-free or
voice-based consequential-action authorization must first obtain explicit owner
approval and separately define the threat model, action binding, replay/spoofing
controls, acoustic evaluation protocol, and acceptance thresholds. Acoustic
reliability research and the Phase F evaluation UI/four-person pilot are also
deferred. Existing local push-to-talk conversation remains separate from action
authorization. No later voice research may expand production execution
permissions or treat the prior failed/unpassed voice-authorization scenario as
passed.

M01's acceptance report retains unresolved cross-workspace consent and other documented limitations; aggregation remains unsupported and denied by default. P2-A1 through A4 are implemented, with owner live acceptance and independent review still required. P3 includes terminal-approved repositories under existing approved roots, commit-pinned Git-object indexing, multi-language partial metadata, a bounded permission-scoped graph, commit changes, source citations, and the developer dashboard. M05 extends that foundation; it is not a complete semantic analyzer and never executes repository code. **M09 implementation delivery is complete; merge with production execution strictly disabled is GO (subject to CI and final owner approval); production execution activation remains NO-GO:** it includes a digest-pinned opt-in Docker acceptance backend, durable replay receipts, bounded automatic repair, schema-v19 durable scoped engineering jobs, authenticated plan/approval/cancellation/patch-review routes, a bilingual English/Arabic dashboard workflow, and a bounded `EngineeringJobWorkerManager` wired behind the default-off `engineering_execution_enabled=False` gate (HTTP `423 real_execution_disabled`). Full Python regression (504 run, 494 passed, 10 platform/privilege skips, 0 failures), Node regression (28/28), live Qwen 3.5 4B authenticated coding/testing/repair workflow, authenticated browser acceptance, and Docker containment/cancellation acceptance passed within their documented test scopes with zero residual containers. Per the project owner's approved acceptance revision (2026-11-28), independent human security review of the Docker Desktop/WSL2 host boundary is deferred as a merge prerequisite and remains mandatory before production execution can be activated, along with image supply-chain governance, operator activation policy, and quarantine-clearance policy; no later milestone may bypass these activation gates. See [M09 implementation status](M09_IMPLEMENTATION.md), [M09 security review handoff](M09_SECURITY_REVIEW_HANDOFF.md), [M06 approval-controlled execution](M06_APPROVAL_CONTROLLED_EXECUTION.md), [P3 implementation and limits](P3_DEVELOPER_INTELLIGENCE.md), [M05 Developer Intelligence 2.0](M05_DEVELOPER_INTELLIGENCE_2.md), [P4 architecture](P4_SUPERVISED_CODING_AGENTS_DESIGN.md), and [P4 acceptance plan](P4_SECURITY_AND_ACCEPTANCE_PLAN.md).
