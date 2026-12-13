# M13-A Natural-Language Intent and Tool Routing Implementation Plan

> **For agentic workers:** Implement natively in this session; do not delegate.

**Goal:** Route typed and spoken dashboard turns through one strictly validated intent contract to authorized read-only project/repository tools or existing review-and-approval paths.

**Architecture:** Add a focused provider-neutral intent schema/parser and an allowlisted dispatcher. The authenticated chat handler supplies only currently authorized resource references, rechecks workspace state around inference and dispatch, invokes existing project/repository/personal-file services, and never treats model output as authorization. Existing conversational chat remains the conversation route; spoken transcripts already use the same `/api/v1/chat` path. Consequential requests produce the existing digest-bound preview and require the existing authenticated click confirmation.

**Tech Stack:** Python standard library, existing `ModelProvider`, SQLite-backed Jarvis services, existing authenticated HTTP/dashboard, Node tests. No new runtime dependency or schema migration.

**Spec:** Owner-approved M13-A request; dependency roadmap and acceptance scenarios in this plan.

## Global Constraints

- Preserve local-first operation and all existing M09, M11, M12-B/C/D and GitHub gates.
- No frontend redesign, model download, dependency addition, production execution enablement, external delegation activation, or GitHub write.
- Treat user text, model output, project/repository names, repository contents and tool output as untrusted data.
- Only trusted service code derives actor/workspace and enforces current permissions.
- Model output can select only a fixed known tool and resource references from the server-built authorized catalog.
- Invalid/ambiguous proposals fail closed; never fall back from malformed tool JSON to tool execution.
- Folder creation only creates a digest-bound preview. The only mutation path remains authenticated click confirmation.
- Typed text and transcribed speech use the same intent contract and authorization path. Voice action authorization remains disabled.

## Review Focus

- Exact JSON schema violations, duplicate keys, unexpected fields and prompt-injected tool names: reject with zero dispatch.
- Workspace switch or permission revocation during inference: recheck and deny before returning data or creating a preview.
- Ambiguous duplicate project/repository/folder names and unlisted resource IDs: clarify or reject; never guess across scopes.
- Malformed/unsupported provider response or timeout: return a bounded error and perform no tool call.
- Folder path traversal, unavailable approved root and unauthorized WRITE: existing file adapter denies; no disk mutation before click.

## Public seams and module map

- `IntentProposalParser.parse(text, catalog)` is the schema/allowlist seam: accepts one model response and a server-derived catalog; returns one typed proposal or a stable rejection.
- `IntentRouter.propose(message, catalog)` is the provider seam: one bounded local model call, strict parse, no tools or side effects.
- The authenticated `/api/v1/chat` handler is the integration seam: preserves conversational/evidence behavior and sends only valid typed proposals to fixed dispatcher branches.
- Existing `ProjectIntelligenceService`, `RepositoryIntelligenceService`, `ApprovedFolderMutationAdapter`, and `PersonalAssistantService` remain the authority for scoped reads/previews.
- Existing chat UI is the presentation seam: show grounded result/clarification and reuse the pending personal-action review plus authenticated click confirmation.
- Existing voice transcription feeds the same chat endpoint; no separate voice tool authority is introduced.

## Dependency roadmap and measurable acceptance

M13 sequence from the capability-gap audit:

1. **M13-A (this slice):** typed intent proposals; READ-only project/repository dispatch; exact personal-action preview. No implementation execution.
2. **M13-B:** durable workflow supervisor composing existing project/task and engineering-job records, idempotent steps, cancellation and restart quarantine.
3. **M13-C:** general local read-only engineering workflow and resource/lifecycle acceptance.
4. **M13-D:** write-capable local engineering only after target-OS isolation, repository-write authorization and independent security gates.
5. **M13-E:** supervised computer tools, recovery and curated skills lifecycle.
6. **M13-F:** each live external provider separately, then bounded multi-agent coordination.
7. **M13-G:** approval-controlled real GitHub delivery after separate auth/write review; merge/deploy remain disabled by default.
8. **M13-H:** opt-in memory/workflow recovery acceptance and release gate; frontend redesign resumes only after backend capabilities pass.

M13-A acceptance:

| Scenario | Pass criteria |
|---|---|
| Conversation | A normal question is classified `conversation`, reaches existing answer generation, and creates no tool proposal/side effect. |
| Project retrieval | Natural-language request resolves only a uniquely matched authorized project and returns project/task data from `ProjectIntelligenceService`; no model-authored facts. |
| Repository analysis | Request calls existing read-only `RepositoryIntelligenceService.analyze`, returns its current commit SHA and bounded static-evidence summary; no report write or repository execution. |
| Folder creation | Request returns a real pending `/personal/files/preview`-equivalent action with the exact root/path/digest; disk remains unchanged until click confirmation. |
| Approval | Existing authenticated click endpoint applies only the exact preview digest once; replay/stale preview fails. Voice confirmation remains denied. |
| Authorization | Missing READ, missing WRITE for folder preview, unselected workspace, revoked access, or cross-workspace resource all fail closed with no result/preview. |
| Malformed output | Unknown tool, wrong intent/tool pairing, duplicate JSON key, extra field, invalid type, unlisted ID, malformed/truncated JSON or provider error produces zero tool calls. |
| Typed/spoken parity | Identical transcript text and workspace produce equivalent route/tool proposal and same permission/approval behavior; speech only changes response playback. |
| Existing contracts | Focused chat/RAG, personal assistant/HTTP, project, repository, citation and Node UI suites remain green. |

## Files and task sequence

- Create `jarvis_core/intent_routing.py`: schema, strict parser, bounded local-provider prompt and fixed tool catalog validation.
- Create `jarvis_core/intent_tool_dispatcher.py`: current-scope catalog construction and fixed dispatch through existing domain services.
- Create `tests/test_intent_routing.py`: schema and adversarial parser tests.
- Create `tests/test_m13a_intent_chat.py`: synthetic authenticated service integration tests.
- Modify `prototypes/m03_b1/service.py`: create authorized catalog, invoke router, dispatch only fixed project/repository reads or folder preview, recheck permission/session after inference; otherwise preserve current chat path.
- Modify `tests/test_m03_p2a_chat.py` and `tests/test_m12e_http.py` (or focused existing module): authenticated end-to-end chat routing, permission and no-mutation checks with synthetic DB/provider.
- Modify `prototypes/m03_b1/app.js`: display tool outcome and pass real action preview into existing review/click-confirm UI; voice transcript continues through shared send function.
- Modify `tests/chat_ui_state.test.mjs` or add focused Node test: tool proposal response rendering/clearing and typed/spoken shared payload.
- Create `docs/M13A_INTENT_TOOL_ROUTING.md` or update this plan with final implementation evidence and deferred dependencies.

### Task 1 — Strict typed proposal contract

- [x] Add tests first for valid conversation/project/repository/action/planning proposals; require exact schema, enum tool names, exact argument fields, valid scalar bounds and resource-catalog membership.
- [x] Add negative tests for duplicate keys, additional JSON fields, code fences/extra prose, unknown tools, mismatched intent/tool, malformed JSON and unauthorized resource IDs.
- [x] Run `python -m unittest tests.test_intent_routing -v` and confirm red.
- [x] Implement only the typed parser/catalog validator in `jarvis_core/intent_routing.py`; do not dispatch tools in this module.
- [x] Rerun focused tests and confirm green.

### Task 2 — Authenticated read-only dispatch

- [x] Add failing HTTP tests for normal conversation, natural-language project info, and repository analysis using a sequenced fake local provider.
- [x] Prove project retrieval returns service-owned fields, repository result includes pinned commit/evidence, and report persistence is not invoked.
- [x] Add negative tests for malformed model response, ambiguous/unlisted resource and permission/workspace revocation during routing; assert zero dispatch/result leakage.
- [x] Add bounded `IntentRouter` provider call and trusted server catalog to `/api/v1/chat`; preserve general/evidence/selected-code mode contracts.
- [x] Dispatch only `workspace.current`, `projects.list`, unique `projects.get`, and `repository.analyze`; use existing database/project/repository intelligence modules, not model-generated SQL/path access.
- [x] Recheck workspace, READ permission and session generation immediately before result delivery.

### Task 3 — Consequential folder preview

- [x] Add failing service test for folder-creation intent: preview is pending, root/path/digest match the request, and target does not exist.
- [x] Add tests that unauthorized WRITE, invalid root/path, malformed model output, and revoked permission create no preview and do not mutate disk.
- [x] Route only the fixed `personal.folder.create_preview` tool to `ApprovedFolderMutationAdapter.prepare` and `PersonalAssistantService.preview_action`.
- [x] Return only the genuine existing pending preview contract; never call apply/dispatch from the router.
- [x] Run focused personal assistant/HTTP tests as part of the expanded regression command.

### Task 4 — Dashboard and typed/spoken parity

- [x] Add Node test for typed and voice messages sharing the same chat request contract and safe display/clearing of a returned action preview.
- [x] Update the existing chat handler UI to show bounded service results and activate the existing action-review panel using DOM text APIs; do not add a new confirmation endpoint.
- [x] Verify click confirmation still uses the existing `id + sha256 + confirmed` payload and cancellation remains existing behavior.
- [x] Run `node --test tests/*.test.mjs` and `node --check prototypes/m03_b1/app.js`.

### Task 5 — Final evidence and review

- [x] Run targeted Python integration/regression modules for chat/RAG, project, repository intelligence, M12-E personal assistant/HTTP and citation validation.
- [x] Run relevant Node tests and Python compilation for changed files; run `git diff --check`.
- [x] Review complete diff for prompt/data boundaries, actor/workspace derivation, current permission checks, exact tool allowlist, no pre-approval mutation, strict voice denial, and unchanged execution/delegation/GitHub gates.
- [x] Record test output, baseline SHA, changed files, security boundaries and minimum live owner retest in M13-A documentation.
- [x] Do not commit, push, merge, load a model, or run live owner acceptance without separate approval.
