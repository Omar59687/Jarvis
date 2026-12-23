# Jarvis 2.0 — Decision Log

Decision status uses **Confirmed requirement**, **Proposed**, **Open**, or **Deferred**. A proposal becomes a project decision only after review and validation.

## Confirmed requirements

### C-01 — Local-first with optional cloud
Core storage and retrieval should not require paid APIs or subscriptions. Cloud model routing is optional and user configured.

### C-02 — Explicit memory consent
A model may suggest a durable memory, but it cannot permanently save it without explicit user approval.

### C-03 — Workspace isolation
Personal and project workspaces are separate. Cross-workspace retrieval requires permission.

### C-04 — Reversible deletion
Ordinary deletion should be recoverable. Permanent purge is a separate explicit operation.

### C-05 — Approved-folder sync
Automatic synchronization is limited to roots explicitly approved by the user and can be revoked.

### C-06 — Bilingual and Windows target
The product targets Arabic and English, Windows desktop, and a browser dashboard.

## Proposed architecture decisions

### P-01 — Enforce policy in a local application service
**Proposal:** a trusted service owns workspace checks, memory writes, tool approvals, and audit events. UI clients are not authorization authorities.  
**Reason:** desktop, browser, MCP, and agents must share one policy enforcement point.  
**Validation:** prototype local-session security and browser-origin protections before exposing an API.

### P-02 — SQLite for the initial local store
**Proposal:** begin with SQLite and migrations; evaluate FTS5 for initial full-text search.  
**Reason:** embedded storage fits a single-user local-first foundation and avoids requiring a database server.  
**Caveat:** confirm the shipped SQLite build includes FTS5; validate concurrency, backups, migration rollback/recovery, and expected data size.

### P-03 — Tauri desktop shell and shared web UI
**Proposal:** evaluate Tauri 2 with a TypeScript UI and Python local service.  
**Reason:** reuses browser UI and allows narrowly granted native desktop capabilities while Python aligns with local AI and integration libraries.  
**Trade-off:** multiple runtime boundaries, packaging, Windows WebView2/build prerequisites, and local-service lifecycle require a compatibility spike. This remains unselected until that spike.

### P-04 — Ollama as the first local model adapter
**Proposal:** evaluate Ollama behind a replaceable model interface.  
**Reason:** it supports local model serving and has an open-source runtime.  
**Caveat:** model-weight terms, Arabic quality, system RAM, context sizes, and MX450 performance are model-specific and unverified.

### P-05 — Defer vectors until retrieval evidence requires them
**Proposal:** start with scoped metadata and full-text retrieval; introduce vector indexing only after representative relevance evaluation.  
**Reason:** reduces M01 dependency and operational complexity.  
**Validation:** compare search quality on an approved bilingual corpus before choosing an embedding model or vector extension.

### P-06 — Keep autonomous execution out of the foundation
**Proposal:** M01-M07 support explicit user-directed operations; Mission Mode is deferred to M08.  
**Reason:** permissions, audit, stop controls, budgets, and recovery depend on earlier milestones.

### P-07 — Shared desktop and browser foundation
**Proposal:** keep Tauri 2 + a shared TypeScript UI + the existing Python service as the leading conditional direction for the confirmed Windows desktop and browser-dashboard target; use a browser-only Python implementation for the first low-cost contract spike. This is not an approval to build or package the production app.
**Reason:** a shared web UI can serve the two client surfaces, while Tauri offers a Windows shell and scoped native bridge. The extra Rust, C++ build, WebView2, Python-child lifecycle, and packaging surfaces are real costs. A browser-only app is simpler, but does not provide the intended native shell.
**Validation:** M03-A records the comparison and a mock health-only spike. Owner verification of Windows prerequisites, packaged service lifecycle, startup/resource measurements, and security tests is still required before selecting the stack. See [M03-A](M03A_DESKTOP_FOUNDATION.md).

### P-08 — Restricted local-chat development alpha
**Proposal:** M03-B1 may use a short-lived terminal-paired, process-local browser session to expose one bounded chat endpoint backed only by the existing Ollama adapter explicitly configured for installed `gemma3:4b`. The conversation is single-turn and ephemeral; it has no workspace, memory, file, browser, tool, or cloud access. This alpha is not the production dashboard authentication decision.
**Reason:** exercise the Knowledge Galaxy command dock with a real local model behind a small reviewable service boundary while preserving existing retrieval and authorization code.
**Validation:** deterministic tests use a fake generator. The owner must verify Ollama cloud routing is disabled and perform the real Windows conversation after code review. See [M03-B1](M03B1_LOCAL_CHAT.md).

### P-09 — Provider-neutral local chat with explicit Bionic option
**Proposal:** M03-B2 places a small common generation contract in front of the existing Ollama adapter and an optional LM Studio Bionic native API adapter. The operator must explicitly supply provider, model, and numeric loopback URL at startup; no provider/model is selected by default and there is no fallback or model discovery. Bionic requests default to `reasoning: "off"` and `store: false`.
**Reason:** keep the local chat UI and service independent of a specific runtime while allowing the owner to use the already available Bionic endpoint without installing Ollama.
**Security boundary:** adapters reject non-loopback URLs, bypass system proxies, do not follow redirects, bound requests/responses, and expose no tool or integration fields. The local runtime must itself be configured for local-only inference.
**Validation:** deterministic provider and service tests cover native request construction, response parsing, safe errors, and authenticated response delivery. Live Windows Bionic verification remains an owner task; see [M03-B2](M03B2_LOCAL_PROVIDER.md).

### P-10 — Single-workspace authenticated memory chat (P2-A design)
**Proposal:** bind each paired local browser session to a trusted, configured Jarvis principal; let the user select one workspace only after server-side READ authorization; route chat through existing document search, approved-memory search, and citation-validated RAG. Proposals remain pending until a separate authenticated WRITE-authorized human approval action bound to an exact candidate snapshot. Chat remains single-turn and non-persistent.
**Reason:** add memory-grounded assistance without creating a second permissions/retrieval stack or weakening user consent.
**Constraints:** no client-supplied actor authority, no cross-workspace default, no model-triggered writes, no tools/filesystem mutation/cloud, and no chat transcript table. P2-A1 through A4 reuse the existing lifecycle APIs and provider-neutral RAG contract.
**Implementation status:** P2-A1 through A4 are implemented on this task branch. The P2 closure report records owner live-acceptance gates that remain open; implementation is not equivalent to product acceptance.
**Validation:** temporary SQLite and deterministic fake-provider suites cover pairing, permissions, RAG citations, candidate lifecycle, and UI/API integration. See [P2 final acceptance](P2_FINAL_ENGINEERING_ACCEPTANCE.md), [design](P2A_AUTHENTICATED_MEMORY_CHAT_DESIGN.md), and [P2-A4](P2A4_CONNECTED_UI.md).

### P-11 — Read-only repository intelligence

**Proposal implemented as a first slice:** register local Git repositories only beneath existing approved roots, using the workspace's `MANAGE_SOURCES` permission and an interactive trusted-terminal confirmation. Index commit-pinned Git blobs into workspace-scoped tables and FTS5; expose authenticated search, source lines, and provider-backed source-grounded answers.
**Security constraints:** no execution of repository code or scripts, no browser registration, no arbitrary path scanning, no cross-workspace fallback, no tools/edits, bounded indexing, and citations bind to a commit/path/line. Python uses AST; other language extraction is explicitly partial lexical metadata. The derived graph and commit-diff evidence are bounded and permission-scoped.
**Status:** partial P3 vertical slice implemented. It includes a derived snapshot graph, recent commit selectors, bounded commit diffs, and line-overlap hints for indexed Python AST symbols. It does not provide comprehensive parsers, semantic call graphs, historical indexed snapshots, or tested Windows path-race resistance. See [P3 docs](P3_DEVELOPER_INTELLIGENCE.md).

### P-12 — P4 supervised coding agents (bounded foundation)
**Decision:** add repository-scoped capability grants independent of workspace and memory permissions, a read-only task supervisor, provider-neutral adapter contract with a deterministic fake, exact-diff human review receipts, audit/recovery, and a dry-run verification planner. No agent runtime or external dependency is included.
**Open gate:** target Windows 11 isolation has not been verified. Worktree creation, file mutation, command/network execution, commit, push, PR, merge, and deploy remain unavailable. Do not interpret proposal approval as permission for a subsequent operation.
**Status:** partial foundation implemented and tested on disposable synthetic repositories. See [P4 implementation status](P4_IMPLEMENTATION_STATUS.md), [P4 architecture](P4_SUPERVISED_CODING_AGENTS_DESIGN.md), and [P4 security and acceptance plan](P4_SECURITY_AND_ACCEPTANCE_PLAN.md).

### P-13 — M08-A mission facade and simulation-only authorization

**Decision:** M08-A uses a durable mission facade over `TaskOrchestrationService`, with separate mission authorization receipts and finite persistent budgets/checkpoints. A mission authorization binds the exact plan and budget digest and grants only deterministic simulation. Existing task-plan approval remains a separate receipt. No model, process, filesystem, network, or external action is enabled.
**Reason:** add mission-specific lifecycle and accounting without creating a second task engine or treating plan approval as execution authorization.
**Status:** merged to `main` via PR #24 at `a8e4c698719e6f9f8f042e3919dbe549535ecb9a` with additive schema v15. Proactivity remained disabled until M08-C, which was merged via PR #26 at `eca012ace5c1247d682c1821cef1598a5f8d5578`. See [M08-A specification](M08A_MISSION_FOUNDATION_SPEC.md) and [implementation status](M08A_IMPLEMENTATION_STATUS.md).

### P-14 — M08-B provider-neutral bounded planning

**Confirmed for M08-B:** Add optional local-model planning behind the existing
`ModelProvider` contract, retain a deterministic planner/fallback, and persist
bounded structured steps using the existing task-plan store. Planning remains
separate from task approval and mission authorization. Continue Python-first
development toward independent local Python coding as a future direction;
external coding agents remain optional. Java and other dedicated language
support are deferred.

**Decision:** Use standard-library JSON validation and SQLite mission events;
reuse existing capability/dependency validation and commit-pinned Developer
Intelligence. Context budget is an explicit heuristic with an output reserve,
not exact tokenizer accounting. Add no Aider, OpenHands, OpenCode, LangGraph,
runtime, paid service, or other package dependency. Model/provider choice is
explicit at trusted service construction; no discovery or remote fallback.

**Security:** Model plans cannot request capabilities; invalid content falls
back to deterministic planning. Repository content is untrusted. No planning
output authorizes task approval, file/process/network access, GitHub writes,
execution, promotion or deployment. M08-A simulation remains the only
execution boundary. M08-C was later implemented separately on
`feature/m08-c-proactivity`; see [M08-C implementation and acceptance](M08C_IMPLEMENTATION.md).

**Status:** Implemented and merged to `main` at
`debea200e0c9e205ff54e00ab290a2098b72d9f3`; see [M08-B mission planning](M08B_MISSION_PLANNING.md)
for source research, evidence and limitations. Model hardware fit and live
endpoint behavior require local acceptance and are not claimed by regression tests.

### Conversational context update — 2026-11-22

**Decision:** Keep a small recent conversation window in each authenticated, process-local chat session so follow-up questions can use prior turns. Use it only within the same session and selected workspace; clear it on workspace change, logout/revocation, or session expiry. Do not write conversational turns to SQLite, browser storage, or permanent memory. Any durable conversation retention remains an open consent and retention decision.

**Implemented:** The chat service holds at most six recent turns and 8 KiB per session, passes a bounded 3 KiB serialized context to general chat or workspace RAG, and retains a successful turn only after its response is delivered. Workspace factual claims remain subject to the existing evidence and citation rules; conversation context is explicitly untrusted and is not workspace evidence. Text and voice clients using the same authenticated chat endpoint share the same context.

**Evidence:** Session-store and HTTP regression coverage in `tests/test_m03_b1_local_chat.py` and `tests/test_m03_p2a_chat.py`.

### Persistent conversational memory — 2026-11-22

**Confirmed for this approved feature:** Add opt-in durable conversation turns to the existing SQLite database, scoped to one authenticated principal and authorized workspace. The opt-in is off by default; enabling it never migrates earlier process-local history. Text and recognized voice transcripts share the authenticated chat storage path; raw audio is not stored. A successful opt-out revokes consent, deletes saved turns in that scope, and clears active process-local context. Individual saved conversations are user-inspectable and deletable.

**Implemented:** New turns use a 30-day default retention, configurable from 1 through 365 days in service policy (the dashboard offers 7, 30, 90, 180, and 365 days). Retrieval is lexical, chronological on output, and bounded to six turns/3 KiB. Retrieved content is explicitly untrusted and is not evidence or instructions. Service-side authorization, consent revisions, expiry purge, and stale-response checks protect the storage boundary.

**Consequences and limits:** Existing SQLite is reused without a new dependency. Deletion is applied to the active database; prior SQLite backups or filesystem snapshots can retain older copies. Database encryption at rest is not added. This feature implementation does not rename or redefine the roadmap's M04 “Integration Platform” milestone; see [M04 persistent conversational memory](M04_PERSISTENT_CONVERSATIONAL_MEMORY.md) for behavior and limits.

**Evidence:** `tests/test_m04_persistent_conversation.py` plus the full regression results recorded with the feature commit.

### M05 Developer Intelligence 2.0 — 2026-11-23

**Confirmed for this approved milestone:** Extend the existing P3 repository intelligence rather than replacing it. Add incremental snapshot deltas, bounded Python references and partial JavaScript/TypeScript references, confidence-labeled cross-file graph candidates, source-grounded multi-file retrieval, and deterministic ranking. Add lightweight Python/Node CI on hosted Linux and Windows runners.

**Implemented:** Schema v13 stores bounded references. Existing snapshots become stale and require explicit re-indexing. Incomplete tree reads abort before replacing indexed state. Python call edges require unique indexed caller and callee symbols; uncertain calls are candidates, not proven runtime edges. Existing workspace authorization, terminal approval, no-execution rule, untrusted-source framing, and citation validation remain in force. See [M05 Developer Intelligence 2.0](M05_DEVELOPER_INTELLIGENCE_2.md).

**Limitations:** JavaScript/TypeScript references are lexical and partial. Dynamic dispatch, aliases, reflection, framework behavior, and unsupported languages are not semantically resolved. Graph cycles and call relationships are static candidates only. No repository code is executed.

## Open decisions

- Exact system RAM and supported Windows versions.
- Tauri/Python service packaging versus an alternative single-process app architecture.
- Authentication mechanism for browser dashboard access to the loopback service.
- Whether local database encryption is in scope and which Windows-backed key mechanism to use.
- Cloud provider adapters and explicit content disclosure/redaction behavior.
- Search quality benchmark and model choices for Arabic-English memory retrieval.
- Voice activity detection, wake-word, local speech recognition and speech output dependencies.
- What source snapshots are retained versus only source references and extracted evidence.
- Whether to adopt REA and at which version after reviewing exact third-party licenses and target isolation.
- How long deleted records remain recoverable and how purge propagates to backups.

## Change process

Update this log when a proposal is accepted, revised, or rejected. Record the decision owner, date, implementation evidence, and consequences; do not mark a decision “implemented” based only on this document.

### M06 Approval-Controlled File Changes — 2026-11-23

**Confirmed for this approved milestone:** Add a narrowly scoped approval workflow for bounded repository file changes. Authorization is a separate repository capability and still requires authenticated workspace READ and WRITE; neither workspace WRITE nor prior proposal permission alone authorizes application. Approval binds the principal, workspace, repository, base snapshot, exact patch digest, target paths, expiry, and single-use state. Deletes require an additional delete-specific confirmation.

**Implemented in this branch:** Proposals are reviewed before approval, and approved results are materialized only into a private per-proposal task workspace. The registered source repository remains unchanged. Task workspaces contain only affected files; application writes use staged atomic replacement with bounded rollback/recovery. Audit events record operation, targets, digest, and outcome without storing file content in audit metadata. No shell commands, repository code, verification commands, commits, pushes, PRs, merge, or deployment are executed or enabled.

**Security limit:** The private task workspace is application-level path scoping, not OS-enforced isolation. This workflow does not claim sandboxing against other same-user processes or Windows reparse-point races. Verification and promotion remain disabled until the Windows isolation gate in [P4 security and acceptance plan](P4_SECURITY_AND_ACCEPTANCE_PLAN.md) is independently satisfied. See [M06 implementation status](M06_APPROVAL_CONTROLLED_EXECUTION.md).

**Evidence:** `tests/test_approved_changes.py` and `tests/test_approved_changes_http.py`; full regression evidence is recorded with the implementation commit.
### M06-B Windows Execution Isolation — 2026-11-23

**Confirmed:** Evaluate a bounded Windows isolation foundation for possible future verification commands without enabling execution in this milestone.

**Proposed architecture:** Use Windows Sandbox as a disposable evaluation candidate on a supported, fully patched edition, with every host-integration channel explicitly disabled and all inputs/outputs treated as hostile. Fall back to a dedicated Hyper-V VM if requirements cannot be independently demonstrated. Restricted tokens/AppContainer and Job Objects are defense-in-depth only; Windows containers and WSL2 are not selected as the hostile-code boundary.

**Implemented:** A pure, non-executing assessment API checks supplied host, authorization, control, and resource-limit facts. Unknown or missing evidence blocks; even complete reported evidence cannot enable execution. No new grant, OS feature, runtime, dependency, shell, or command path is added.

**Open:** Actual target Windows edition/build, feature detection, VM configuration, network/filesystem/credential isolation, child-process containment, quota enforcement, audit integrity, cleanup, and reparse-point race resistance require independent Windows validation. Future command execution is **NO-GO** until those tests pass and a separate approval gate is granted. See [M06-B Windows Execution Isolation](M06B_WINDOWS_EXECUTION_ISOLATION.md).

### M07 Native Windows Desktop Assistant — 2026-11-23

**Confirmed:** Build a lightweight local-first Windows tray companion that opens the authenticated Jarvis dashboard, reports backend connectivity, provides an optional global shortcut, supports opt-in generic notifications, and links to existing English push-to-talk controls. No automatic startup, continuous listening, or new execution permission is allowed.

**Decision:** Use Python standard library and narrow Win32 tray, named-mutex, and `RegisterHotKey` APIs; keep the existing dashboard in the default browser to preserve its normal same-origin session. Do not adopt Tauri or PySide6 for this small shell. The companion owns only its own UI resources and never starts/stops the backend because the existing service has no authenticated lifecycle API.

**Implemented and merged to `main` via PR #22:** Windows tray menu, fixed numeric-loopback health check, browser actions for dashboard/voice panel, one-instance guard, configurable registered shortcut with conflict fallback, generic backend-transition notifications disabled by default, and cleanup of companion-owned resources. No external package, autostart, credentials, or process runner is added. See [M07 Native Windows Desktop Assistant](M07_NATIVE_WINDOWS_DESKTOP.md).

**Open:** Core interactive Windows tray/dashboard/shortcut checks passed manually on 2026-11-23; Voice Control (`#voice-panel`) rendering against the M07-compatible backend (including a pre-existing M06 `app.js` null-listener boot fix) and isolated Windows Win32 lifecycle checks (single-instance mutex, clean shutdown, OS hotkey conflict fallback, and opt-in generic notification payloads) passed via automated verification on 2026-11-26. Remaining non-blocking open items are tray recovery after Explorer restart (`TaskbarCreated`), Windows Focus Assist notification policy behavior, source-vs-packaged Python behavior, and a future signed installer/upgrade/uninstall strategy.

### M08-B Durable Planning Commit — 2026-11-27

**Confirmed for the targeted repair:** prevent concurrent same-key provider
calls, persist configured provider-attempt accounting, and atomically bind the
validated task plan to mission provenance and reservation completion.

**Decision:** use the existing SQLite database and `BEGIN IMMEDIATE` transactions.
Schema v16 adds a request-digest-bound, workspace/principal/mission/key scoped
reservation with an owner token, lease, attempt count, and completed plan digest.
The provider call runs outside write transactions. The existing orchestration
plan transaction accepts an internal callback so the task plan, mission state,
append-only provenance event, and reservation completion commit together. A
stale owner cannot commit. Expired work becomes interrupted and is never
automatically repeated.

**Limit:** no local database can make an external inference exactly-once across
a crash after provider acceptance but before recording its response. Jarvis
records the attempt first and conservatively requires explicit recovery for an
ambiguous interruption. This repair adds no dependency or execution authority.
See [M08-B mission planning](M08B_MISSION_PLANNING.md).

### M08-C01.1 Proactivity Database Foundation — 2026-11-27

**Confirmed scope:** Add only the SQLite foundation for workspace/principal
proactivity preferences, source-bound suggestions, and suggestion transition
events. Proactivity remains disabled by default. No scheduler, suggestion
service, model inference, notification, or mission action is introduced.

**Implemented:** Schema v17 adds three tables transactionally. Suggestion
sources reference an existing task and, for mission suggestions, the matching
mission under the same workspace and principal. Fixed suggestion types are
`mission_follow_up`, `task_follow_up`, `task_blocked`, and `task_completed`.
Deduplication and source revision values are SHA-256 digests. Suggestions hold
no goal, summary, model response, or free-form content. Event metadata is a
bounded JSON object.

**Database and service boundary:** SQLite enforces scope uniqueness, source
foreign keys, fixed types/states/events, digest formats, preference ranges,
30-day maximum suggestion lifetime, and append-only event updates. Event
deletion is permitted only when the existing confirmed task purge has written
its immutable tombstone. The later service must enforce authorization,
generation fencing, configured default lifetime, cooldown behavior, and the
100 active suggestion limit per workspace/principal. Metadata must remain
non-sensitive and its bounded size does not establish semantic privacy.

**Bounds selected for this foundation:** Check interval is 900–86400 seconds
with a 3600-second default. Cooldown is 0–2592000 seconds with an 86400-second
default. The 30-day lifetime is an upper bound in SQLite; service policy should
use the 30-day default. The active suggestion cap is service-enforced because
SQLite has no suitable declarative per-scope row-count constraint.

**Privacy and retention:** Existing manager-confirmed orchestration task purge
cascades task/mission suggestions and their event history only after inserting
the existing purge tombstone. This preserves M08-A/M08-B deletion semantics.
Historical backups may still contain deleted rows, as documented for existing
task and mission data; this change makes no secure-erasure claim.

### M08-C Deterministic Proactivity — 2026-11-27

**Confirmed:** Complete the remaining M08-C subdivisions in one implementation
session. Suggestions are explicit, disabled-by-default, scoped to the paired
principal and selected workspace, and based only on deterministic existing
mission/task state. They remain acknowledgments and must not grant or perform
mission actions.

**Decision:** Extend the existing SQLite schema additively to v18 with a fixed
reason code and a persistent claim/lease row per preference scope. Run bounded
scheduler ticks synchronously in the existing server loop so no additional
thread, startup mechanism, or model call is introduced. Persist only fixed
reason/state codes, scoped source identities, revision/deduplication digests,
and lifecycle timestamps. Source foreign keys cascade through the existing
manager-confirmed task purge after its immutable tombstone authorizes deletion
of otherwise append-only suggestion events.

**Security:** Permission revocation disables preferences and increments the
generation in the permission transaction; restored permission never silently
reenables proactivity. Each read/action validates current scope permissions and
source digest. The dashboard uses existing session, workspace, origin and CSRF
controls. Accept means acknowledgment only. No suggestion creates, authorizes,
resumes or executes a mission/task. No external service, model inference,
notification delivery, autostart or new dependency is added.

**Status:** Implemented and merged through PR #26 at
`eca012ace5c1247d682c1821cef1598a5f8d5578`. See [M08-C implementation and
acceptance](M08C_IMPLEMENTATION.md).

### M08-D Restart Recovery and Atomic Simulation — 2026-11-27

**Confirmed:** Complete reliability work within the existing M08-A/B/C
authorization and simulation boundaries. Restart may quarantine stale work;
it must never resume it automatically.

**Decision:** Run manager-authorized workspace recovery before the local
backend begins serving. In one SQLite transaction, move active tasks to
`interrupted`, move running/authorized missions to `interrupted`, expire
overdue missions, append bounded lifecycle events, and settle unresolved
mission simulation reservations as failed. Do not create a parallel recovery
service or new schema; schema v18 already has enough state and append-only
ledger semantics.

Mission steps reserve their finite budget before the deterministic worker
runs. A transaction hook now commits task progress, mission checkpoints,
budget consumption and mission events together. A single pending reservation
per mission fences concurrent steps; restart records an unresolved reservation
as failed and preserves consumed request/step budget. Failures block both task
and mission where authorization is still current. A stale worker cannot commit
after restart recovery changes the task/mission states.

Repository capabilities are checked again under the task progress transaction
after the worker returns. If a grant was revoked during the operation, progress
does not commit and the task is blocked. Existing retry, permission, idempotency
and audit vocabulary is reused; no raw provider exception or model output is
persisted. Provider timeout remains governed by the provider's bounded timeout
contract; no claim of hard process termination or exactly-once external
inference is made.

**Security:** Recovery requires current READ, WRITE and MANAGE_WORKSPACE in each
scope. Backend startup only recovers scopes where its configured principal has
all three permissions. No state is resumed; explicit operator authorization,
plan approval and mission authorization remain required. Simulation remains
deterministic and contains no real command, file, network, deployment or
promotion path.

**Status:** Implemented on `feature/m08-d-reliability`; evidence and limitations
are recorded in [M08-D implementation and acceptance](M08D_IMPLEMENTATION.md).
M08-E remains unstarted.

### M08-E Integrated Acceptance — 2026-11-27

**Confirmed:** Consolidate development in `C:\AI Projects\Jarvis` and
complete M08-E integration acceptance on `feature/m08-e-acceptance`, based on
verified `main` SHA `2c22f586c98641569a3bc7460c4eeae227444242`. Preserve the
experimental branch and all milestone worktrees. Keep the existing simulation,
approval, authorization, privacy, and local-only boundaries.

**Decision:** M08-E is an acceptance and integration milestone; no new
dependency, external service, execution authority, or database migration is
needed. Two genuine proactivity preference persistence defects uncovered during
interactive browser acceptance (missing `cooldown_seconds` update in the SQLite
upsert in `jarvis_core/proactivity.py` and premature DOM reset before reading
select values in `prototypes/m03_b1/app.js`) were fixed with regression
coverage, preserving all security, scheduling, and authorization boundaries.
Use isolated tests, document only observed results, and preserve reproducible
synthetic acceptance runners in `eval/`.

**Status:** Implemented and verified on `feature/m08-e-acceptance`. Live
local-model acceptance (`qwen3.5-4b` and `prism-ml/bonsai-27b`), interactive
Chrome browser acceptance (18/18 checks), and full Windows Python and Node
regression suites all passed. M08-E and final M08 acceptance are **GO** for
merge review. See [M08-E implementation and acceptance](M08E_IMPLEMENTATION.md).

### M09 Independent Python Engineering — 2026-11-27

**Confirmed:** The objective is one integrated, bounded engineering loop that
can inspect a registered Python repository, plan, receive task authorization,
edit an isolated copy, run approved Python checks, repair failures within
limits, and present a validated patch. It must preserve the M08 simulation-only
boundary and never automatically change the canonical checkout, commit, push,
open a PR, merge, or deploy.

**Decision:** Reuse `DeveloperRepositoryService`, `CodingTaskService`,
`CodingCapabilityPolicy`, `AgentAdapter`/`AgentTaskInput`/`AgentProposal`,
`ApprovedFileChangeService`, and `ModelProvider`. Do not create another
repository index, planner, or general-purpose agent runtime. Qwen 3.5 4B is the
default local model; Bonsai 27B is optional. Model output and repository
evidence remain untrusted and cannot select arbitrary commands or policy.

**Isolation decision:** The actual host reports Windows 11 Home, build 26300;
Windows Sandbox is unsupported on this edition. Sandbox feature inspection
required elevation and was unavailable. No system feature, hypervisor,
configuration, or security setting was changed. Mocked evidence and
host-process execution do not substitute for a verified OS boundary.
Therefore real code/test execution, iterative repair, and execution authority
remain disabled. M08 missions remain simulation-only.

**Status:** Partial planning and proposal adapter implemented on
`feature/m09-python-engineering`; live Qwen proposal acceptance is recorded in
[M09 implementation](M09_IMPLEMENTATION.md). Independent Python execution is
**NO-GO** and M09 is not complete. Do not enable execution until the complete
P4/M06-B isolation and task-authorization acceptance gate passes on a
supported Windows host.

### M09 follow-up — Docker and WSL2 remain proposed, not adopted

**Proposed:** evaluate Docker Desktop's WSL2 backend as a container manager
inside a separately validated disposable Linux execution environment. Keep
the daemon and supervisor outside model control; use a pinned image, no host
mounts or socket, network disabled, non-root, dropped capabilities,
no-new-privileges, read-only root, bounded writable storage and measured
resource limits.

**Rejected as sufficient isolation:** WSL2 alone and default Docker behavior.
They do not prove host profile/credential exclusion, loopback/network denial,
resource enforcement, process-tree termination, or safe artifact handling.
Current diagnostics show a stopped engine, no images, stopped distributions,
and conflicting virtualization signals. No runtime or image was installed or
started. The Docker backend remains fail-closed and is not an adopted runtime.

### M09 Docker acceptance update — 2026-11-28

**Decision:** retain the opt-in restricted Docker backend for synthetic M09
acceptance. The digest-pinned Python image runs without host mounts/socket or
network, as a non-root UID with dropped capabilities, no-new-privileges, a
read-only root, bounded tmpfs and resource limits. The supervisor accepts only
fixed Python compile/unittest commands and validated archive artifacts.
SQLite replay receipts and bounded analyze/propose/apply/retest behavior are
implemented.

**Evidence:** actual containment tests passed on Docker Desktop Linux engine
29.9.3, and live Qwen 3.5 4B acceptance generated and repaired synthetic code
inside the pinned container. The initial test failed; model analysis and a
repair proposal followed; the rerun and validated patch export passed.

**Limit:** this does not independently review the Windows/WSL2 host boundary.
No authenticated engineering UI, real human approval, repository execution
permission grant, revocation-driven termination, quarantine/rollback, or local
patch-promotion workflow is wired. Keep product execution disabled; M09 remains
**NO-GO** for merge and real execution enablement until those gates are
completed and reviewed. M08 mission execution remains simulation-only.

### M09 durable engineering job control — 2026-11-28

**Implemented:** M09 stores authenticated engineering jobs, plan snapshots, one-use approvals, fixed commands and resource policy, progress/results, cancellation, worker generations, cleanup/quarantine, and validated patch artifacts in Jarvis SQLite. Startup marks work interrupted or quarantined and never resumes execution. Approval is tied to the current principal, workspace, registered repository/base commit, exact plan digest, commands, resource limits, task and expiration; it does not grant the general repository execution capability. Cancellation and permission revocation signal the task worker and stale generations cannot publish results.

**Implemented with a hard gate:** The authenticated dashboard/API can create a commit-bound local model plan, display and authorize its digest, list/cancel jobs, and review/export validated artifacts when present. A fixed supervisor runner accepts an injected backend, while production service instances and the authenticated execute route keep execution disabled pending independent host security review. No arbitrary command interface or canonical checkout writes are added.

**Open:** Independent review of Docker Desktop/WSL2 as a host boundary and production worker-manager wiring behind the default-off gate remain required before enabling real execution. Integrated English/Arabic browser acceptance, authenticated patch review/export, and live Qwen 3.5 4B authenticated workflow acceptance passed on 2026-11-28.

### M09 approved acceptance revision — 2026-11-28

**Confirmed (project owner decision):** Revise M09 acceptance criteria to distinguish implementation completion, merge acceptance with production execution disabled, and production execution activation.

**Decision:**
1. **Implementation delivery (GO)** and **merge to `main` with production execution strictly disabled (GO, subject to CI and final owner approval)** are permitted. Independent human security review is deferred as a merge prerequisite, not waived.
2. **Production execution activation remains NO-GO.** `engineering_execution_enabled=False` remains the production default with no CLI flag, environment variable, dashboard control, or HTTP bypass (`POST /api/v1/engineering/jobs/<id>/execute` returns HTTP `423 real_execution_disabled`).
3. Independent human security review of the Docker Desktop/WSL2 host boundary, image supply-chain governance, operator activation policy, and quarantine-clearance policy remain mandatory prerequisites before production execution can be activated.
4. No later milestone may bypass these activation requirements without explicit approval and appropriate security evidence.

**Evidence (tested implementation SHA `c14d84c41df5ae84fcde7a1394ad5400492e463a`):** Full Python regression **504 run, 494 passed, 10 skipped, 0 failures, 0 errors** (287.182s); Node regression **28/28 passed**; targeted post-security-repair tests **13/13 passed**; focused execution-gate tests **5/5 passed**; live Qwen 3.5 4B coding/testing/repair workflow **passed**; authenticated EN/AR browser acceptance **passed**; Docker containment and cancellation acceptance (6 cases across 3 consecutive runs) **passed** with **0** residual `jarvis-m09-*` containers. Docker Desktop/WSL2 host containment is **not** independently certified.

### M10 exclusive local model lifecycle, routing, and bounded reasoning — 2026-11-28

**Confirmed:** Never intentionally load both local LLMs (`qwen3.5-4b` and `prism-ml/bonsai-27b`) simultaneously on 8 GB VRAM / 16 GB RAM hardware. Keep `qwen3.5-4b` as default and require measured per-category benchmark evidence before optional Bonsai escalation. Keep M09 production engineering execution strictly disabled (`HTTP 423 real_execution_disabled`).

**Implemented:**
- Centralized 9-step exclusive model lifecycle coordination (`jarvis_core/model_lifecycle.py`) with Bionic REST v1 residency verification, real RAM/VRAM telemetry (`GlobalMemoryStatusEx` + `nvidia-smi`), `auto_switch_enabled=False` by default, external-application conflict blocking, and honest `machine_wide_exclusivity_enforceable=False` disclosure.
- Deterministic task classification and evidence-based routing (`jarvis_core/intelligence_router.py`), task-aware workspace-isolated context assembly with explicitly labeled token estimates (`jarvis_core/context_intelligence.py`), deterministic validation with static Python `ast.parse` only (`jarvis_core/answer_validation.py`), and hard-bounded reasoning orchestration capped at 3 inference calls (`jarvis_core/reasoning.py`).
- Consolidated 100-case M10 benchmark (`eval/m10_benchmark.py`) fixing per-question model alternation, missing unload verification, checkpoint key mismatch, default endpoint/model IDs, weak substring scoring, missing VRAM telemetry, and non-atomic writes.
- Authenticated read-only `GET /api/v1/intelligence/status` and bilingual EN/AR dashboard panel without exposing unrestricted model-management endpoints.

**Evidence:** Full Python regression **530 run, 520 passed, 10 skipped, 0 failures, 0 errors**; Node regression **32/32 passed**; live sequential smoke evaluation verified exclusive load/unload of `qwen3.5-4b` (6.33 GiB peak VRAM, 5/6 accuracy, 1.81s–2.37s mean latency) and `prism-ml/bonsai-27b` (6.31 GiB peak VRAM, 5/6 accuracy, 5.00s–6.84s mean latency) with verified `idle` residency between batches. Full 70-dev / 30-held-out live evaluation remains a follow-up benchmark run; no intelligence gain over M09 is claimed from the 6-case smoke slice.

### M10 permanent inference foundation (opt-in direct `llama.cpp` adapter & RAM/GPU guards) — 2026-11-29

**Proposed / Implemented (offline foundation):** Add an opt-in, stdlib-only direct `llama.cpp` (`llama-server`) generation adapter (`jarvis_core/llamacpp.py`) and router-mode lifecycle adapter (`LlamaServerLifecycleAdapter`), plus optional fail-closed system RAM (`min_free_ram_bytes`) and external GPU occupancy (`max_external_vram_used_bytes`) admission guards in `jarvis_core/model_lifecycle.py`.

**Reason:** Live M10 telemetry established that Bionic spawns `llama-server.exe` with `--ctx-checkpoints 32`, `--parallel 4`, `--fit-ctx 16384`, `f16` KV cache, `mmap+mlock`, vision `mmproj`, and uncapped default `8192 MiB` `--cache-ram`, causing linear host-RAM growth (~104 MiB/req on Qwen3.5-4B, ~307–535 MiB/req on Bonsai-27B) while VRAM stayed flat. Bionic's `/api/v1/models/load` API does not expose cache/checkpoint/slot/`mlock` controls and Bionic is shared with MizanIQ. Direct `llama-server` (audited at upstream `ggml-org/llama.cpp` tag `b12843`, commit `918fe468dbaae80bcdaf975c1b368023f2578ead`, MIT) exposes all required controls on a dedicated loopback port while `ModelLifecycleCoordinator` enforces RAM/VRAM/external-GPU admission guards.

**Constraints & limits:** Existing `lmstudio` (Bionic) and `ollama` defaults are preserved unchanged. No runtime binary or model was installed or downloaded; no live inference was executed. Permanent bounded memory stability and general intelligence gains remain **Open** until live independent V2 and 200-request endurance evaluations pass.

### M10 closure — local engineering intelligence foundation and `llama.cpp` `b12843` validation — 2026-11-29

**Confirmed (project owner decision):** Close and squash-merge M10 as a local, review-controlled Python software engineering intelligence foundation, subject to complete final regression and required CI checks, without activating production code execution or permanently changing production inference defaults.

**Implemented & Verified:**
- Direct portable `llama.cpp` `b12843` (`win-cuda-12.4-x64`) integration, bounded opt-in `qwen4b_local_engineering_profile()` (`ctx=8192`, `kv=q8_0`, `parallel=1`, `cache-ram=0`, `ctx-checkpoints=0`, `no-cache-prompt=true`, `reasoning-budget=0`, `no-mmproj=true`, no automatic escalation, no hardcoded machine paths), and per-attempt remaining-deadline enforcement in `MissionPlanningService` (noting socket timeouts bound I/O on timeout-capable providers and do not provide an absolute OS-level wall-clock guarantee).
- Corrected 205-call zero-recycle endurance on `Qwen3.5-4B-Q4_K_M.gguf` measuring the full router + model-worker process tree (`+10.75 MiB` max aggregate private drift, `+0.0135 MiB/call`, `+2.0 MiB` VRAM drift, `2,323 MiB` min free RAM, `0` recycles/failures).
- Independent fresh-repository engineering acceptance (`INDEP_18`: `17/18 = 94.4%` M10 vs `12/18 = 66.7%` matched M09), live `qwen3.5-4b` isolated repair in the M09 disposable Docker sandbox (`m10-func-eviction`, `exit_codes=[0, 1, 0]`), and sequential 2-task `RestrictedDockerBackend` lifecycle verification using a deterministic adapter (`0` leftover containers).
- Original M10 v1 30-case held-out split (`eval/datasets/m10_benchmark_cases.json`) scored `17/30` M10 vs `12/30` M09; rigid exact-substring scoring rules and omitted raw responses prevented retrospective semantic classification. A separately prepared advanced V2 benchmark is **unavailable** in the current repository.

**Open / Preserved Gates:** Production code execution remains disabled (`HTTP 423 real_execution_disabled`) pending independent host-isolation security review; Zen + VS Code simultaneous multitasking remains pending; Jarvis is not hallucination-proof or fully autonomous in production; original 170 frozen checkpoints and backup remain preserved.

### M11-A limited-scope closure - 2026-12-01

**Confirmed by owner:** Close only the limited-scope M11-A integration. Preserve
the verified read-only GitHub capabilities and accepted prior Jarvis behavior;
stop diagnostic intelligence experiments; keep unaccepted automated
workflow-failure diagnosis unavailable in production; preserve research
artifacts locally; do not access or commit sealed answer keys.

**Implemented for closure:** The two production entry points accepting
workflow-run evidence (`/api/v1/github/analyze` and the `github_evidence`
selector on `/api/v1/coding/file-changes`) fail closed with an explicit
feature-unavailable response before workflow evidence retrieval or model
invocation. No public bypass or fallback is provided. Read operations,
authentication, permission checks, and engineering execution restrictions
remain in place.

**Acceptance outcome:** The original holdout was invalid due to the
snapshot-to-patch input-contract mismatch. Evaluation infrastructure was
corrected; the fresh holdout passed fixture verification, semantic review, and
integrity freezing. The final readiness gate stopped before inference after
all 20 candidate sets were empty despite selected source and log components;
ten cases reported evidence truncation. No final semantic accuracy was
established, the precise cause is undetermined, and Qwen intelligence failure
was not demonstrated. Automated diagnostic acceptance remains unachieved.

**Deferred:** Automated diagnostic intelligence is future research, not an
M11-A production capability. Operational local-model lifecycle verification
does not establish independent diagnostic accuracy. Production diagnosis and
engineering execution remain disabled pending their separate acceptance and
security gates. See [M11-A limited-scope closure](M11A_CLOSURE.md).
# M11-A GitHub engineering intelligence (2026-11-29)

**Confirmed by owner:** Python backend; read-only GitHub in M11-A; least-privilege GitHub App user authorization; Windows Credential Manager persistence with no plaintext fallback; GitHub metadata/logs ephemeral; VS Code first IDE (future M11-B TypeScript extension, private VSIX); local proposals bind to explicitly selected commits; remote evidence binds to fetched revisions; synthetic live acceptance; production execution remains disabled.

**Implemented:** Standard-library HTTPS client with fixed GitHub endpoints, redirects/proxies disabled for API requests, bounded reads/retries and validated short-lived Actions log download redirects; device flow without a client secret; additive workspace/principal-scoped metadata tables; existing Jarvis workspace authorization; read-only REST surface and provenance-aware local evidence/proposals. See [M11-A design](M11_A_GITHUB.md).

**Live acceptance update (2026-11-29):** Owner GitHub App authorization is confirmed for `Omar59687`; Windows Credential Manager retrieval and read-only core-service operations against `Omar59687/Jarvis` passed. The Actions log receiver is allowlisted only at the exact official `results-receiver.actions.githubusercontent.com` hostname, in addition to validated Azure Blob subdomains. See [M11-A live acceptance](M11_A_GITHUB.md) for measured results and the transport regression.

**Open:** Controlled restart, Windows Credential Manager persistence, authenticated HTTP reads, workflow-log retrieval, permission isolation, and HTTP 423 are confirmed. The general diagnostic evidence/claim-validation repair and full regressions pass. Live Qwen revalidation and the frozen eight-case set are pending because current RAM admission failed closed at 1,640 MiB free against a 4,630 MiB load reserve/floor; no inference process was started. See [M11-A live acceptance](M11_A_GITHUB.md). Discussion-specific GraphQL is not included. Independent human security review remains required before any production execution activation.

### M11-B VS Code integration (2026-12-01)

**Confirmed:** Use a TypeScript VS Code extension, distributed privately as a VSIX (`jarvis-private.jarvis-vscode@0.1.0`), as a client of the existing Python backend. Reuse backend authentication, workspace authorization, chat, developer-intelligence, GitHub and review-proposal contracts. No duplicate model runtime, server, repository index, or authority is introduced.

**Implemented and owner-accepted:** Activity-bar webview sidebar, secure paired session in VS Code `SecretStorage`, explicit authorized workspace selection, explicit general and selected-code chat routing, registered-repository search and source-grounded Q&A with validated file/line references, read-only GitHub/CI browsing routes, user-triggered coding proposals with native diff preview and explicit private-task-workspace apply confirmation, duplicate-apply prevention, `CoordinatedModelProvider` on-demand `llama.cpp` loading with separate preload (4,630 MiB) and resident (2,048 MiB) RAM floors (recommended ~5,200 MiB+ practical host preload headroom), actionable sanitized 503/504 errors, cancellation, disconnect, loopback-only transport, Workspace Trust checks, strict webview CSP/message checks, pinned build dependencies, and Windows/Ubuntu CI. An additive read-only snapshot endpoint supplies proposal preview content; it is scoped to the current authenticated workspace and exact proposal paths. Owner-performed live manual acceptance passed 14/14 checks against the installed extension and live local `qwen3.5-4b` backend.

**Open / preserved limitations:** Live authenticated GitHub browsing through the VS Code extension was not completed (acceptance backend lacked a GitHub App client ID), source-citation click navigation is not yet included, repository Q&A does not establish exhaustive call-site discovery, the UI is an initial functional integration, manual service startup and resource headroom remain usability considerations, production execution remains HTTP 423, and M11-A workflow diagnosis remains HTTP 503. See [M11-B VS Code integration](M11B_VSCODE.md).

### M12-E personal assistant implementation follow-up (2026-12-07)

**Confirmed scope:** Build on existing workspace/principal authorization,
audit, SQLite, authenticated loopback, local voice, and orchestration interfaces.
All consequential actions require an explicit preview and digest-bound owner
approval. No unrestricted shell, arbitrary control, credential access,
continuous monitoring, or automatic consequential action is allowed.

**Implemented (delivery; live acceptance deferred):** Add schema v26 voice
confirmation hashes, v27 native-notification delivery fencing, and v28 marking
browser fill payloads as in-memory-only. Playwright Python 1.65.3 with
greenlet 3.5.6 and matching Chromium Headless Shell are pinned and installed.
The dispatcher handles isolated origin-granted Chromium workflows, fixed
Windows app/UI adapters, and approved-root file/empty-folder operations after
digest-bound preview and click or one-use voice phrase confirmation. Native
reminders are opt-in and run while the operator-started service is active.
Workflow proposals reuse MissionService and remain authorization/simulation-only.

**Remaining gates:** Live Chromium, Windows UI, real local-STT voice confirmation,
filesystem reparse-point behavior, and native-toast acceptance were not run
because this task explicitly forbade live browser/UI sessions and model loading.
Same-user Windows reparse-point races are not OS-isolated; file changes are
limited to small UTF-8 files and single-level empty directories. App grants are
server-construction-only and default empty. Existing M09/M11/M12-B/C/D and
GitHub restrictions remain unchanged. See [M12-E](M12E_PERSONAL_ASSISTANT.md).

### M12-E Windows application direct-child ownership and packaged-app deferral (2026-12-07)

**Confirmed / Implemented:** `WindowsApplicationAdapter` strictly tracks only the
direct child PID spawned by `subprocess.Popen` and sends `WM_CLOSE` only to visible
top-level windows owned by that PID. Heuristic PID adoption and MSIX /
AppExecutionAlias process-handoff tracking are explicitly rejected because
stub-handoff and shared-host / single-instance applications (such as Windows 11
`Microsoft.WindowsNotepad` via `C:\Windows\System32\notepad.exe`) reuse a host
process across tabs/windows and could close pre-existing user documents.

**Unsupported / Deferred:** Stub-handoff, shared-host, and packaged (MSIX/UWP)
application lifecycles are unsupported in V1 and deferred until after V1. On
`-Resume`, a **failed** scenario's binding may be safely replaced with fresh
digest-bound owner approval while preserving historical `prior_attempts` evidence;
passed scenario bindings remain immutable.

### M12-E dedicated Windows UI Automation acceptance fixture (2026-12-08)

**Confirmed:** Do not use Character Map or personal/inbox Windows applications
as M12-E UI Automation targets when required patterns are unavailable. Use the
reproducible standalone fixture in
[M12E_WINDOWS_ACCEPTANCE_FIXTURE.md](M12E_WINDOWS_ACCEPTANCE_FIXTURE.md),
launched as one explicitly registered direct-child Windows PowerShell process.
The fixture presents one WinForms top-level window and a WPF-hosted button with
a stable `AutomationId` and `InvokePattern`, plus a visible invocation counter.
The existing adapter's exact-PID ownership, unique-window/control, owner
confirmation, operation allowlist, and graceful `WM_CLOSE` behavior remain
unchanged. The local fixture invocation and clean-exit evidence is recorded in
the fixture report; Chromium and full M12-E acceptance were not rerun.


### M12-A Project Intelligence, Persistent State, and Orchestration Foundation (2026-12-02)

**Confirmed:** Begin Milestone 12 on the revised M12/M13 roadmap by adding durable, workspace- and principal-isolated project intelligence, a requirements discussion workflow with deterministic fallback, controlled documentation generation via `ApprovedFileChangeService`, bounded project memory/context retrieval, external-agent contracts with deterministic mocks, and a bounded T3 Code integration feasibility study. Preserve all existing security gates.

**Implemented:** Additive SQLite schema `v21` (`projects`, `project_requirements`, `project_decisions`, `project_milestones`, `project_tasks`, `project_memories`, `project_doc_sync`), `jarvis_core/project_intelligence.py`, `jarvis_core/project_docs.py`, `jarvis_core/external_agents.py`, and authenticated `/api/v1/projects` endpoints in `prototypes/m03_b1/service.py`. Project tasks link optionally to existing `missions`, `orchestration_tasks`, and `coding_tasks` without duplicating state, and require passing verification evidence before transitioning to `completed`. Plan approval binds exact `plan_revision` and `plan_sha256` and explicitly grants zero execution, GitHub write, external disclosure, or deployment authority. No new external dependencies were added.

**T3 Code feasibility & M12-B direction:** Installed `t3 v0.1.12` exposes an official CLI (`t3 project`, `t3 thread start|send|show|list`, `t3 workflow start|show|cancel|signal|withdraw`) supporting `--worktree`, `--branch`, `--provider`, `--model`, `--output-schema`, and `--json`; `opencode v2.3.0` is also installed with `opencode acp`. M12-B should implement an opt-in, owner-authorized `T3CodeCliAdapter` (and optionally `OpenCodeAcpAdapter`) over the M12-A `ExternalAgentAdapter` contract. Live external-agent adapters remain deferred to M12-B. See [M12-A Project Intelligence](M12A_PROJECT_INTELLIGENCE.md).


### M12-B Live External Agent Integration & Trusted Verification Boundary (2026-12-02)

**Confirmed:** Connect M12-A project intelligence to real external coding agents prioritizing T3 Code (`t3 v0.1.12`) with strict CLI safety, durable session lifecycle, explicit authorization/disclosure, independent artifact validation, honest cancellation/quarantine semantics, restart recovery, and a closed trusted verification boundary. Preserve all existing M09 (`HTTP 423`), read-only GitHub, and M11-A (`HTTP 503`) gates.

**Implemented (integration foundation; limited closure):** Additive SQLite schema `v22` (`external_agent_providers`, `external_agent_sessions`, `external_agent_session_events`), T3 Code and containerized Codex adapters, direct Codex CLI feasibility/image foundation, native launcher hardening, Docker isolation/network/proxy infrastructure, provider registry, authorization/budget/session/progress/cancellation/quarantine/reconciliation controls, artifact validation, authenticated routes and dashboard, trusted execution verification, and OpenCode integration foundation. Focused and historical regression tests cover contracts and mocked/fail-closed behavior; prior live Docker canaries cover container isolation only. Authenticated provider execution, Live Tests A and C, and production activation remain unverified/blocked. Live external delegation is default-off (HTTP 423), live mutating execution is disabled, T3 Code isolation/cancellation and Codex subscription credential isolation remain blockers, and independent review is required before production activation. No credentials were requested or accessed. OpenCode remains non-live. See [M12-B External Agent Integration](M12B_EXTERNAL_AGENT_INTEGRATION.md).

**M12-C handoff (confirmed requirement; implementation foundation now in progress):** Local-first autonomous engineering is the next implementation priority. Preserve local Qwen and Bonsai for repository understanding, planning, controlled changes, isolated tests, bounded repair, and independent verification, with durable progress/recovery and an explicit local-only preference. External delegation is optional and must never be required for local engineering. Approval-controlled GitHub commits/PRs and any production execution remain subject to their security gates.

### M12-C Local-First Autonomous Engineering Foundation (2026-12-03)

**Confirmed:** Implement local-first engineering by composing the M12-A project/task records, M09 durable jobs and restricted execution backend, M10 local model router/lifecycle, and M12-B optional external adapters. Local execution is preferred and selectable as local-only; external providers are never a prerequisite. Preserve existing resource floors, single-model residency, command allowlists, approval and production gates.

**Implemented foundation:** `jarvis_core/autonomous_engineering.py` binds plans to project-task revisions, acceptance criteria, commit snapshots, explicit writable paths, and local-model route metadata. `engineering_jobs.py` persists these bindings in approved plan data, revalidates them on approval/claim/worker authorization, restricts proposals and artifacts to writable paths, and persists a verification packet that does not self-certify completion. `docker_execution.py` stages protected test/verification assets into a separate read-only area; live canary verification is deferred. The dashboard supports local model selection and project-task binding. `jarvis_core/github_delivery.py` implements an exact-plan, one-use approval contract with a mock adapter; production GitHub writes remain disabled/read-only.

**Evidence boundary:** Focused unit tests and a synthetic end-to-end path use deterministic provider/backend fixtures only. No model was loaded, no real Docker job ran, and no GitHub write occurred. See [M12-C Autonomous Engineering](M12C_AUTONOMOUS_ENGINEERING.md) for accepted scope, evidence and deferred gates.

### M12-D Advanced Repository and Website Intelligence (2026-12-05)

**Confirmed for this milestone:** Extend the existing commit-pinned repository
index with evidence-grounded architecture/dependency/framework/API findings;
support explicitly authorized website analysis; add persistent, provenance-aware
engineering skills; provide screenshot comparison; and integrate with M12-A/C
without beginning M12-E or the M13 frontend redesign.

**Decision:** Reuse `DeveloperRepositoryService` and existing authenticated
workspace authorization. Schema v23 adds scoped reports, Markdown-only
versioned skill revisions, and explicit website-origin grants. Analysis is
local and provider-neutral; no inference is needed to generate deterministic
reports. Website requests use only explicit HTTPS origins, public-address DNS
validation with connection pinning, same-origin bounded traversal, no redirects,
no credentials, and no script execution. Visual verification uses a bounded
stdlib PNG decoder and deterministic RGBA pixel deltas. No package dependency
or browser runtime is added.

**Trust and integration:** Model/repository/site/skill/screenshot content is
untrusted. Reports bind to source digests and may be linked to an M12-A project.
M12-C plan provenance binds only a report whose project/repository/base commit
all match; report content is not placed in model context and no approval or
execution authority is added. Skill approvals are digest-bound and only make
the skill available as untrusted reference knowledge; they do not install,
execute, or auto-inject it. Existing M09 HTTP 423, M11-A HTTP 503, M12-B
default-off delegation, and read-only GitHub gates remain.

**Evidence and limits:** Deterministic acceptance passed 26/26 on Windows
PowerShell 7 with no live target or inference. The owner-run real acceptance
command is documented in [M12-D Advanced Intelligence](M12D_ADVANCED_INTELLIGENCE.md)
and was not run in this implementation session. Static repository parsers and
website requirement/layout findings are candidates, not runtime truth; PNG
comparison is pixel-only. Independent security certification and cross-platform
real-target acceptance remain open.

### M12-E V1 voice interaction and authorization separation (2026-12-09)

**Confirmed:** Preserve natural push-to-talk through authenticated local STT
and conversational chat. Disable voice authorization for consequential actions
in trusted backend code; transcripts and model interpretations cannot approve
or dispatch. Retain authenticated click approval and its existing current
permission, CSRF, exact digest, expiry, one-use, audit, and replay protections.

**Implemented:** `PersonalAssistantService.approve_action_by_voice` fails
closed. The authenticated HTTP voice-confirm route rejects before STT or
dispatch. The dashboard no longer presents voice-confirm or Phase F UI.
Conversational typed/voice chat does not create action previews; existing
dedicated personal-assistant controls remain separate and unchanged.

**Deferred:** Phase F UI integration, the four-person acoustic pilot, acoustic
reliability research, and hands-free/voice-based action authorization are
post-V1 and require separate owner approval. Reusable Phase F evaluation
helpers/tests and a local UI source archive are retained, but the evaluation
panel is not shipped. The previous voice-authorization acceptance remains
failed/unpassed; other owner-reported M12-D/E acceptance evidence is preserved
without reruns or relabeling.

### M12-E General conversation and workspace knowledge modes (2026-12-09)

**Confirmed:** General conversation is the dashboard default regardless of
workspace selection. The workspace selector and conversation-mode selector are
independent. Both typed and voice chat send an explicit `general` or `evidence`
mode; voice mode adds persona behavior but does not select evidence retrieval.
Backend clients that omit `mode` retain the existing workspace-sensitive
default.

**Implemented:** General chat with an active workspace checks current READ
permission before using workspace-scoped conversation history and again before
returning a response. Workspace knowledge mode retains existing document and
approved-memory RAG, permission checks, citation validation, and no-evidence
abstention. No automatic intent classifier or model was added.

### M13-A Natural-language intent routing (2026-12-12)

**Confirmed:** M13-A adds a provider-neutral, strict JSON proposal contract to
the existing authenticated general-chat path. Typed requests and speech
transcripts use the same `/api/v1/chat` route and trusted dispatcher. The
server supplies only current-workspace project, repository, and (when WRITE is
present) approved-folder identifiers to the local intent classifier. The
classifier is not an authorization authority and cannot select tools or
resources outside that server-built allowlist.

**Implemented:** A normal conversation continues through the existing response
generation path. Authorized project reads and commit-pinned repository analysis
call their existing services. Planning returns a reviewable, unapproved plan
proposal without creating or executing a mission. Folder creation calls the
existing approved-root prepare/preview path only; the exact digest-bound action
is applied only through the existing authenticated click-confirm route. Ambiguous requests return a clarification and store a bounded, session-scoped
`PendingIntent` (180s TTL, max 2 turns) that preserves pending action
parameters across affirmative, negative, and corrective follow-ups, expires
automatically, and clears on workspace switch, cancellation, or permission
revocation; conversational confirmation prepares a preview only and never
authorizes filesystem mutation. Malformed/unavailable tool proposals fail
closed. Workspace permission checks, repository snapshot checks, strict
citations, voice-action denial, M09 execution denial, M12-B delegation denial,
and read-only GitHub policy remain unchanged.

**Deferred:** This routing slice does not add arbitrary tools, project writes,
repository edits, process execution, browser actions, GitHub writes, external
delegation, skill execution, or autonomous workflow execution. The additional
local intent-classification inference per general-chat turn is bounded by the
configured provider timeout; performance measurement remains part of later
acceptance.

### M13-B Durable WorkflowSupervisor and natural-language workflow routing (2026-12-14)

**Confirmed:** Multi-step natural-language requests in General conversation route
through `IntentRouter` (`IntentKind.WORKFLOW` / `ToolName.WORKFLOW_RUN`) into a
single SQLite-backed `WorkflowSupervisor` (`jarvis_core/workflow_supervisor.py`,
schema v29) reusing existing trusted domain services and the existing
authenticated click-approval UI. Single-call ordinary conversation and direct
single-step routing remain preserved.

**Implemented:** `DevelopmentPlanStepExecutor` connects `MissionPlanningService`
to the configured local provider/model and `DeveloperRepositoryService` with
bounded project and commit-pinned repository evidence, accounts for
`inference_calls_used`, aligns context budgets and output reserves to the live
loaded model context (`ModelLifecycleCoordinator.active_context_length()`,
defaulting to `8192`), and fails closed whenever deterministic fallback occurs.
Consequential steps (`folder.create`) pause at `awaiting_approval`, block
standalone personal-action bypass (`HTTP 409`), apply only after authenticated
workflow click approval with atomic `lease_generation` fencing, and
automatically continue downstream steps. Startup recovery quarantines in-flight
steps without replaying uncertain side effects, and terminal runs prune
in-memory cancellation events. Owner acceptance confirmed natural-language
routing from General conversation, real Qwen3.5-4B 16-step planning in 1
attempt with no fallback, `False` before approval / `True` afterward, and
`completed` final status; optimized Bionic settings (`ctx=8192`, `parallel=1`,
`q8_0` KV cache, `ctx-checkpoints=0`, `mmap` without `mlock`) reduced VRAM from
`6,631 MiB` to `4,320–4,330 MiB` and `llama-server.exe` private commit from
`9,754.5 MB` to `5,002.6–5,229.4 MB`. Production execution, external
delegation, voice-action authorization, and GitHub write gates remain disabled.
See [M13-B durable workflow supervisor](M13B_WORKFLOW_SUPERVISOR.md).

### M13-C1 Repository-Aware Engineering Foundation (2026-12-14)

**Confirmed:** M13-C1 extends existing local engineering planning and the M13-B
`WorkflowSupervisor` to produce task-specific, commit-pinned,
task-revision-bound, digest-bound engineering plans with separate
`read_only_context_paths`, `writable_paths`, and `creatable_paths` while
remaining strictly read-only regarding target repositories. Model-proposed
scopes never grant execution authorization.

**Implemented:** Added `ProposedFileScope`, `RepositoryEngineeringPlan`,
`REPOSITORY_ENGINEERING_PLAN_RESPONSE_FORMAT`, and
`parse_repository_engineering_plan(...)` in `jarvis_core/python_engineering.py`,
plus `EngineeringPlanStepExecutor` (`step_kind="engineering.plan"`) in
`jarvis_core/workflow_executors.py` and workflow routing in
`jarvis_core/workflow_supervisor.py` (zero new database tables or services).
Owner browser acceptance passed (`Workflow ID: 510b977616c5a3ed3814719973fffdf6`,
real Qwen3.5-4B, 1 engineering planning attempt, 8192 context tokens, 1540
estimated input tokens), and post-correction live re-acceptance passed
(`Workflow ID: 8d2f3e4661571a95d7a214f273f80175`, 4/4 steps, `python -m unittest`,
no protected-test edit recommendations, clean target repo, M09 gate
`blocked_gated`). `REQ-FX-1` remained unconfirmed (`status="proposed"`) during
acceptance and must not implicitly authorize M13-C2 execution. See
[M13-C1 repository-aware engineering foundation](M13C1_ENGINEERING_FOUNDATION.md).

### M13-C2 Autonomous Engineering — Offline Implementation (2026-12-23)

**Confirmed:** Extend the existing `EngineeringJobService`,
`RestrictedDockerBackend`, `LocalPythonEngineeringAdapter`, and
`WorkflowSupervisor` architecture to execute bounded, commit-pinned,
patch-only local engineering jobs after authenticated human approval while
preserving the default-off M09 production gate (`HTTP 423
real_execution_disabled`). Canonical repositories must remain unmodified;
automatic promotion, external delegation, and GitHub writes remain disabled.

**Implemented:** Added `LocalEngineeringStepExecutor`
(`step_kind="local_engineering"`, gated on both `execution_enabled=True` AND a
pinned `execution_scope`), extended snapshot and authorization digests for
`creatable_paths`, `read_only_context_paths`, and `implement_before_test`,
added root-owned read-only `/readonly-context` tmpfs isolation alongside
`/verification` and `/verification-code` with full `_inspect_and_validate()`
checking and `close()` state clearing, enforced casefolded cross-list
disjointness and forbidden-path rejection across `save_plan()` and
`_validate_snapshot()`, added paginated protected-test discovery covering all
`verification/*` files (failing closed past 50 protected files), required at
least one confirmed project requirement, failed closed on forbidden or unknown
context paths, pinned optional `creatable_paths`/`read_only_context_paths`/
`implement_before_test` in `_enforce_execution_scope()`, and decoded artifact
bytes as strict UTF-8 when generating unified diffs.

**Open gates (production execution remains strictly disabled):** Default
workflow wiring keeps `GatedCapabilityExecutor("local_engineering",
gate_code="production_execution_disabled")` active (`HTTP 423`). Live Docker
Desktop Linux engine acceptance, live Qwen3.5-4B end-to-end execution
acceptance, and independent human security review of the Docker Desktop/WSL2
host boundary remain required before production activation. Note that
`tests/test_docker_execution.py::DockerBackendUnitTests::test_start_imports_protected_verification_archive_into_readonly_verification_root`
requires its mocked `Tmpfs` map to include `"/readonly-context"` to match the
hardened `_inspect_and_validate()` contract. See
[M13-C2 autonomous engineering](M13C2_AUTONOMOUS_ENGINEERING.md).

### M13-E/F/G/H & V1 Shell Single-Integrator Wiring (2026-12-23)

**Confirmed:** Integrate M13-E (`workflow_personal_executors`), M13-F
(`workflow_delegation_executor`), M13-G (`workflow_github_executor`), M13-H
(`lifecycle`), and the CSP-clean V1 unified conversational shell
(`prototypes/v1_shell/`) into the live `LocalChatServer` and
`WorkflowSupervisor` while keeping all four production/write/delegation/voice
gates strictly disabled by default and preserving the legacy `/` dashboard.

**Implemented:** Extended `build_default_workflow_registry(...)` with
backward-compatible optional keyword arguments for `m12d`, `browser_adapter`,
`external_delegation`, `github_write_policy`, `github_delivery_adapter`, and
`github_receipt_store`; registered M13-E executors when `m12d` or `assistant` is
present; replaced the `external_delegation` and `github_delivery` stubs with
fail-closed `ExternalDelegationStepExecutor` and `GitHubDeliveryStepExecutor`
instances; kept `GatedCapabilityExecutor("local_engineering",
gate_code="production_execution_disabled")` unchanged; updated
`_PLANNER_SYSTEM_PROMPT` with M13-E step schemas; wired
`UnifiedLifecycleCoordinator` into `LocalChatServer.__init__`,
`server_close()` (unloading the active model only when a lifecycle backend is
attached), and `GET /health` (preserving existing keys and adding sanitized
`lifecycle`); and registered `/v1/*` static assets with `SECURITY_HEADERS`.
Verified with 131/131 Python tests and 57/57 Node tests.

**Open gates:** Independent human security review of the Docker Desktop/WSL2
host boundary (before lifting M09 `HTTP 423`), owner live external-agent and
GitHub-write activation/credentials, owner live browser/voice acceptance, and
the final end-to-end autonomous project challenge. See
[M13 production readiness](M13_PRODUCTION_READINESS.md).
