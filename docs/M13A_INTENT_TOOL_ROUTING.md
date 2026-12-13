# M13-A — Natural-Language Intent and Tool Routing

**Status:** Implemented and owner-accepted on `feature/m13-a-intent-tool-routing`
from baseline `89b54ad0d20ed350c079b74edf7a06f3f1e001ee` (PR review and merge
pending). Automated regression suites, automated live Qwen3.5-4B multi-turn
clarification verification, and owner live dashboard + physical microphone
acceptance passed. This document does not authorize production execution,
external delegation, or GitHub writes.

## Scope and contract

M13-A adds one typed intent proposal layer to the existing authenticated
general-chat flow. The local model returns strict schema-v1 JSON with intent
(`conversation`, `information_retrieval`, `planning`, or `action`), a fixed
tool name or `null`, typed arguments, and an optional clarification. Duplicate
JSON keys, extra fields, invalid values, tool/intent mismatches, and
server-unlisted resource IDs are rejected. The proposal is data, not authority;
trusted service code owns dispatch and repeats permission/snapshot checks.

The server-derived tool catalog contains only authorized project/repository
identifiers and approved folder-root names. Folder roots are included only
while the active principal currently has workspace WRITE. The model never
supplies actor/workspace identity, filesystem absolute paths, shell commands,
URLs, or arbitrary tool names.

## Implemented routes through existing services

| Intent/tool | Behavior | Authority/evidence |
|---|---|---|
| `conversation` | Existing general chat response path; no tool call. | Existing session/workspace and local provider checks remain. |
| `workspace.current` | Returns only the currently selected workspace metadata. | `Database.get_workspace` rechecks current READ; no other workspace is searched. |
| `project.list`, `project.get` | Calls `ProjectIntelligenceService` and returns bounded project/task information. | Current READ; project service enforces workspace, principal/manager scope. |
| `repository.analyze` | Calls `RepositoryIntelligenceService.analyze` directly and returns a bounded summary with current commit, snapshot digest, and source evidence. | Current READ and repository snapshot checks. Does not persist an M12-D report and does not execute repository code. |
| `mission.plan` | Calls the existing mission planner and returns a typed, reviewable plan proposal. | No mission is created; plan is explicitly not approved or executed. |
| `personal.folder.create_preview` | Calls existing `ApprovedFolderMutationAdapter.prepare` and `PersonalAssistantService.preview_action`; returns the exact pending digest-bound preview for the dashboard. | Current READ+WRITE and approved root. No mutation occurs here. Only existing authenticated click confirmation can apply it. |

Planning and action proposals are not implicit approvals. Voice confirmation
remains rejected by trusted code. Evidence/RAG and selected-code modes retain
their existing behavior; general typed chat and spoken transcripts use the same
router contract.

### Bounded pending-intent clarification state

When the router returns a non-conversation clarification (`tool: null`,
`clarification != null`), `SessionStore` stores one bounded, generation-fenced
`PendingIntent` (`PENDING_INTENT_TTL_SECONDS = 180.0`,
`MAX_PENDING_INTENT_TURNS = 2`) with the workspace scope, original request,
clarification prompt, and optional validated candidate action parameters
(extracted only when a single non-ambiguous authorized folder root matches).

- **Affirmative follow-ups** (e.g., `"Yes, that's correct."`, `"Yes, do it"`,
  `"نعم"`) re-validate any candidate against the current live `IntentCatalog`
  and dispatch through the same preview-only `IntentToolDispatcher` path (or
  pass bounded `pending_intent_untrusted` context to the router when no
  deterministic candidate was extracted). Conversational confirmation never
  authorizes filesystem mutation; authenticated click approval remains mandatory.
- **Negative / cancellation follow-ups** (e.g., `"No"`, `"No, cancel"`, `"لا"`)
  clear the pending intent immediately without creating a preview.
- **Corrective follow-ups** (e.g., `"No, name it voice-corrected instead."`)
  pass bounded `pending_intent_untrusted` context to the router to update
  parameters while preserving the turn and TTL bounds.
- **Invalidation:** Pending intents expire automatically after TTL or turn
  budget exhaustion and are cleared on workspace switch/clear, persistent-memory
  revision change, session revocation, cancellation, conversation topic switch,
  and before candidate validation/dispatch so revoked permissions can never be
  replayed or resurrected.

## Dependency order

This is the first dependency in the accepted M13 sequence from the capability
gap audit:

1. **M13-A — Intent and typed proposals (this milestone):** READ-only project/
   repository dispatch and exact action previews; no execution.
2. **M13-B — Durable workflow supervisor:** compose existing project/task and
   engineering-job state, idempotency, cancellation and restart quarantine.
3. **M13-C — Local read-only engineering:** use pinned repository evidence,
   local model lifecycle and measured resources without code writes.
4. **M13-D — Isolated local implementation/testing/repair:** only after
   repository-write authorization, target-OS containment tests and independent
   security gates.
5. **M13-E — Consequential computer tools and curated skills:** reuse approved
   preview/approval adapters and M12-D digest-bound skill storage.
6. **M13-F — Live delegation, then specialized multi-agent coordination:**
   activate providers individually after isolation, credential, cost,
   cancellation and trusted-verification gates.
7. **M13-G — Real GitHub delivery:** a real write adapter only after separate
   GitHub permissions, exact-payload approval and CI acceptance; no default
   merge/deploy.
8. **M13-H — Persistent memory/recovery and release gate:** validate opt-in
   memory, revocation, resource budgets and full workflow before resuming the
   frontend redesign.

## Measurable acceptance requirements

| Scenario | Required observable result |
|---|---|
| Normal conversation | A conversational question returns the existing conversational answer and no tool proposal or side effect. |
| Project information | A natural-language request resolves only an authorized project and returns project/task fields from the project service. |
| Repository analysis | A natural-language request invokes the existing read-only analysis module; response identifies the repository, indexed commit and snapshot digest, and includes bounded source evidence. No report write or code execution. |
| Folder creation | Chat returns a pending exact preview/digest. The filesystem target is absent before approval; authenticated click applies the exact preview once; replay/stale approval fails. |
| Authorization | Missing READ, missing WRITE for folder preview, revoked permission, or unlisted resource returns a safe denial/clarification and no tool result or preview. |
| Ambiguity | Duplicate case-insensitive project, repository, or folder labels are not guessed; Jarvis asks the owner to disambiguate. |
| Malformed proposal | Duplicate keys, extra schema fields, malformed JSON, unknown tool, wrong argument types, or resource IDs outside the current catalog dispatch nothing. |
| Ambiguity/unavailable capability | A clarification is returned without a tool result. Unknown capabilities fail closed with a bounded unavailable error. |
| Typed/spoken parity | The same typed text and spoken transcript produce the same proposal and permission/approval path. Voice does not authorize an action. |
| Existing restrictions | Normal M09 execution remains disabled; external agents remain disabled; production GitHub remains read-only. |

## Verification evidence

### 1. Automated regression suites (synthetic providers and disposable workspaces)

```powershell
python -m unittest tests.test_intent_routing tests.test_m13a_intent_chat `
  tests.test_m03_p2a_chat tests.test_m03_b1_local_chat `
  tests.test_m03_c1_local_voice tests.test_m04_persistent_conversation `
  tests.test_m12e_http tests.test_m12e_personal_assistant tests.test_m12d_http `
  tests.test_m12a_projects_http tests.test_rag tests.test_memory_search `
  tests.test_developer_intelligence -v
```

Result: **226 run, 223 passed, 3 Windows symlink-privilege skips, 0 failures**
(`OK (skipped=3)`, including 34 M13-A parser, pending-intent, and synthetic HTTP
acceptance tests).

```powershell
node --test tests/*.test.mjs
node --check prototypes/m03_b1/app.js
python -m py_compile jarvis_core/intent_routing.py jarvis_core/intent_tool_dispatcher.py `
  prototypes/m03_b1/service.py tests/test_intent_routing.py tests/test_m13a_intent_chat.py
git diff --check
```

Node result: **40/40 passed**. Syntax, compilation and diff hygiene checks
passed.

### 2. Automated live Qwen3.5-4B HTTP verification (disposable DB copy, `voice_mode=True`)

Verified against live Qwen3.5-4B (`http://127.0.0.1:1235`) through isolated
temporary Jarvis HTTP servers on a disposable copy of the `m13a-acceptance`
database:

- **STT transcript resolution:** `"We end a folder named voice test inside approved route."` → `HTTP 200`, `approval_required` (`approved-root: voice test`).
- **Multi-turn clarification → affirmative:** Clarification (`clarification_required`) followed by `"Yes, that's correct."` → `HTTP 200`, `approval_required` (`voice-test`).
- **Multi-turn clarification → negative/cancel:** Clarification followed by `"No, cancel"` → `HTTP 200`, `status: "cancelled"`, no preview created.
- **Multi-turn clarification → corrective:** Clarification followed by `"No, name it voice-corrected instead."` → updated clarification preserving `voice-corrected` → `"Use approved-root."` → `HTTP 200`, `approval_required` (`voice-corrected`).
- **Disk verification:** `approved-root` contents were unchanged before and after all 4 live scenarios (`['atlas-service', 'owner-check']`); zero unauthorized filesystem mutation occurred.

### 3. Owner live dashboard and physical microphone acceptance (Qwen3.5-4B)

Confirmed by the repository owner on the live dashboard with Qwen3.5-4B and the
disposable `m13a-acceptance` workspace:

- **Project retrieval** (`Atlas Platform` status): **PASS**.
- **Repository analysis** (`atlas-service`): **PASS**.
- **Physical microphone folder creation:** Spoken transcript `"Yet a folder named final voice test inside approved route"` resolved `approved-root`, generated the `personal.folder.create_preview` for `"final voice test"` without pre-approval mutation, and created the folder on disk after authenticated click approval (**PASS**).

## Remaining limitations and deferred scope

- **Live microphone vs. automated clarification scope:** Physical microphone
  acceptance verified direct single-turn resolution and click-confirmed folder
  creation (`"Yet a folder named final voice test inside approved route"`).
  Multi-turn clarification follow-ups (affirmative, negative, corrective) were
  verified via automated live Qwen3.5-4B HTTP runs and deterministic unit/HTTP
  tests rather than a separate multi-turn physical microphone session.
- **Missing required arguments:** If a user omits a required argument (e.g.,
  asking to create a folder inside `approved-root` without naming the folder),
  Qwen3.5-4B can still emit `"relative_path": null`, which the strict parser
  fails closed on (`HTTP 502 intent_routing_invalid`) rather than loosening
  schema validation.
- **Latency and deferred packages:** General-mode intent classification adds
  one bounded local inference call per turn; latency optimization and
  autonomous multi-step supervision remain deferred to M13-B+. Production
  execution (M09), external delegation (M12-B), and GitHub writes remain gated
  for their dedicated M13 packages.
