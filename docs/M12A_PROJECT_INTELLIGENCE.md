# M12-A — Project Intelligence, Persistent Project State, and Orchestration Foundation

**Status:** **Implemented** on branch `feature/m12-a-project-intelligence` (based on verified `main` commit `91ddc0df4f6a57252fbf1cfc1915f7a4c8ccee54`).

## 1. Implemented Scope

### Persistent Project State (Schema v21)

Additive SQLite migration `v21` in `jarvis_core/storage.py` adds seven workspace- and principal-isolated tables:

- `projects`: project identity, slug, description, status, complexity (`small`, `standard`, `complex`), registered `developer_repositories` link, goals/non-goals, and digest-bound plan approval state.
- `project_requirements`: functional, non-functional, and constraint requirements with `proposed`, `confirmed`, `rejected`, and `superseded` states.
- `project_decisions`: architecture, technology, security, process, and engineering decisions with explicit owner approval state.
- `project_milestones`: ordered milestones with DAG dependency validation, acceptance criteria, and optional links to existing `missions.id`.
- `project_tasks`: tasks with DAG dependency validation, blocker tracking, optional links to existing `orchestration_tasks.id` and `coding_tasks.id`, source/commit/PR references, and provenance-bound verification evidence. Tasks cannot transition to `completed` unless current trusted verification evidence (`human_attestation` or `verified_execution`) satisfies every defined acceptance criterion and every verification `kind` has a passing latest result for the task's current revision digest (`task_revision`) and commit/artifact bindings. Untrusted `agent_report` claims, legacy unprovenanced entries, stale commit/artifact digests, and earlier passes overridden by a subsequent failure all fail closed; changing implementation references (`commit_refs`, `pr_refs`, `source_refs`) or recording a subsequent trusted failure on a completed task automatically demotes the task to `in_review`.
- `project_memories`: durable, secret-filtered project-specific memories with inspection, correction, retention expiry, soft/hard deletion, and opt-in deterministic daily/weekly summaries (zero background inference).
- `project_doc_sync`: per-file generated digest tracking for conflict and stale-proposal detection.

### Requirements Discussion Workflow

Implemented in `jarvis_core/project_intelligence.py` (`ProjectIntelligenceService.discuss_project_idea` and `persist_discussion_draft`):

- Accepts a project idea and optional clarifying answers.
- Identifies missing/ambiguous requirements via clarifying questions and generates proposed goals, requirements, decisions, milestones, and tasks.
- Supports optional local `ModelProvider` structured JSON generation with strict validation and deterministic fallback when the local model is absent, times out, or emits invalid JSON.
- All generated items remain `status="proposed"` until explicitly confirmed or approved by the owner.
- Plan approval (`approve_plan`) binds exact `plan_revision` and `plan_sha256` and explicitly asserts `grants_execution=False`, `grants_github_write=False`, `grants_external_disclosure=False`, and `grants_deployment=False`.

### Controlled Project Documentation Management

Implemented in `jarvis_core/project_docs.py` (`ProjectDocumentationService`):

- Supports `README.md`, `AGENTS.md`, `docs/PROJECT.md`, `docs/REQUIREMENTS.md`, `docs/ARCHITECTURE.md`, `docs/ROADMAP.md`, `docs/TASKS.md`, `docs/DECISIONS.md`, `docs/PROGRESS.md`, `docs/TEST_PLAN.md`, `docs/SECURITY.md`, `docs/DESIGN_SYSTEM.md`, and `docs/RESEARCH.md`, adapting the default subset to project complexity (`small`, `standard`, `complex`).
- Deterministically renders managed sections from persisted project state and associates progress claims with recorded verification evidence.
- Preserves existing user-authored documentation outside `<!-- jarvis:managed:start -->` / `<!-- jarvis:managed:end -->` markers.
- Detects conflicting external edits and stale base commits prior to proposal submission.
- Submits all file modifications exclusively through the existing `ApprovedFileChangeService.propose(...)` pipeline; canonical repositories are never written directly.

### External-Agent Orchestration Foundation

Implemented in `jarvis_core/external_agents.py`:

- Defines structured, capability-checked contracts (`ExternalAgentTaskContract`, `ExternalAgentBudget`, `ExternalAgentSession`, `ExternalAgentProgressEvent`, `ExternalAgentArtifact`, `ExternalAgentVerificationEvidence`, `ExternalAgentFailure`, `ExternalAgentResult`, `ExternalAgentAdapter`, `ExternalAgentRegistry`) accommodating `local_qwen`, `local_bonsai`, `t3_code`, `codex`, `gemini_compatible`, `opencode`, and future providers.
- Reuses `CodingCapability` and `GRANTABLE_CODING_CAPABILITIES` from `jarvis_core/coding_agents.py`, denying non-grantable capabilities (such as `push_branch` or `merge_or_deploy`) fail-closed.
- Includes deterministic `MockExternalAgentAdapter` (`is_live=False`) for contract verification only. No live external-agent adapter is implemented or claimed in M12-A.

### Authenticated Loopback HTTP API

Wired into `prototypes/m03_b1/service.py` behind existing pairing, session cookie, CSRF, Host/Origin, and workspace/principal authorization controls:

- `GET/POST /api/v1/projects`
- `POST /api/v1/projects/discuss`
- `GET /api/v1/projects/<id>`
- `POST /api/v1/projects/<id>/requirements`
- `POST /api/v1/projects/<id>/decisions`
- `POST /api/v1/projects/<id>/milestones`
- `POST /api/v1/projects/<id>/tasks`
- `POST /api/v1/projects/<id>/plan/propose`
- `POST /api/v1/projects/<id>/plan/approve`
- `GET /api/v1/projects/<id>/context`
- `GET/POST/DELETE /api/v1/projects/<id>/memories`
- `POST /api/v1/projects/<id>/docs/preview`
- `POST /api/v1/projects/<id>/docs/propose`

## 2. Preserved Security Boundaries

- Production engineering execution remains disabled (`HTTP 423 real_execution_disabled`).
- GitHub integration remains strictly read-only; automated workflow-failure diagnosis remains disabled (`HTTP 503`).
- Workspace and principal isolation, permission revocation, secret-material rejection, and isolated file-proposal boundaries remain enforced.
- No new external Python or Node dependencies, vector databases, Docker requirements, or additional resident AI models were introduced.

## 3. Bounded T3 Code Integration Feasibility Report (for M12-B)

### Inspected Local Environment

- **Installed T3 Code CLI:** `t3 v0.1.12` (`t3.cmd` under `C:\Users\omar2\.t3\`).
- **Installed OpenCode CLI:** `opencode v2.3.0` (`opencode.ps1`).
- Inspection was restricted to public CLI `--version` and `--help` metadata; no credentials, cookies, tokens, or undocumented private endpoints were inspected or accessed.

### Supported T3 Code Integration Surface (`t3 v0.1.12`)

| Capability | Supported via Official `t3` CLI? | Notes |
|---|---|---|
| Supported CLI | Yes (`t3.cmd`) | Connects to the user's running local T3 Code server. |
| Project registration | Yes (`t3 project add\|remove\|rename`) | Maps a local directory to a T3 project. |
| Session/thread creation | Yes (`t3 thread start <project> <message>`) | Supports `--title`, `--worktree <ref>`, `--branch <name>`, stdin `-`, and `--json`. |
| Provider & model selection | Yes (`--provider`, `--model`, `--option id=value`) | Uses provider instances already configured by the user in T3 Code. |
| Structured output contract | Yes (`--output-schema <file> --wait --json`) | Enforces JSON Schema output from the agent run. |
| Follow-up task submission | Yes (`t3 thread send <thread> <message>`) | Queues next turn without interrupting an active run. |
| Result retrieval | Yes (`t3 thread show <thread> --messages N --json`, `t3 thread list`) | Returns JSON thread state and recent messages. |
| Progress events | Partial (polling via `t3 thread show --json`) | `--wait` blocks until completion/failure/question; no streaming CLI progress subcommand. |
| Cancellation | Partial (`t3 workflow cancel` exists; no `t3 thread cancel` CLI subcommand) | Workflow runs support `cancel`, `signal`, and `withdraw`; thread interruption is exposed in T3's MCP surface (`t3_thread_interrupt`) rather than `t3 thread`. |
| Authentication & usage boundaries | Delegated to user's T3 Code provider configuration | Jarvis must never extract credentials, bypass provider limits, or assume consumer subscriptions permit unrestricted programmatic automation. |

### Recommended M12-B Integration Approach

1. **Primary adapter (`T3CodeCliAdapter`):** Implement an opt-in, explicitly authorized adapter over the official `t3 v0.1.12` CLI (`t3 thread start --worktree <base_commit> --branch <name> --output-schema <schema> --json`, `t3 thread show --json`, `t3 thread send`) using `subprocess` with `shell=False`, fixed argument lists, explicit timeout enforcement, and worktree-isolated execution. For cancellable multi-step runs, prefer `t3 workflow` (`start`/`show`/`cancel`) or track CLI child process + explicit user notice when thread-level CLI cancel is unavailable.
2. **Secondary / complementary adapter (`OpenCodeAcpAdapter`):** Because `opencode v2.3.0` is already installed and exposes a standard Agent Client Protocol (`opencode acp`) plus `opencode run`, M12-B can cleanly support OpenCode as a direct structured-protocol adapter using the exact same `ExternalAgentAdapter` contract defined in M12-A.
3. **Mandatory M12-B governance:** Require explicit per-task owner approval before dispatching to any external agent, disclose the exact provider/model and repository scope being shared, enforce `ExternalAgentBudget` timeouts/limits, treat all returned patches/logs as untrusted data, and verify deliverables independently before marking any project task complete.
