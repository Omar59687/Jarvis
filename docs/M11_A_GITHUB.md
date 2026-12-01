# M11-A — Read-only GitHub intelligence

**Status:** Read-only GitHub integration is implemented and verified within the acceptance scope below. Automated workflow-failure diagnosis is deferred and fail-closed in production; see [M11-A limited-scope closure](M11A_CLOSURE.md). Independent security review and production activation restrictions remain.

## Authentication setup

Register a GitHub App under the owning GitHub account or organization. Enable **Device Flow** and configure only read permissions: **Metadata: read**, **Contents: read**, **Pull requests: read**, **Issues: read**, and **Actions: read**. Install/authorize the app for the intended repositories. Supply the public App Client ID to the backend using `--github-app-client-id <CLIENT_ID>` (or the deployment's protected configuration mechanism). Never configure a client secret: device flow is used as a public client, and no client secret belongs in Jarvis or a distributed desktop application. The workspace manager starts authorization; the user completes GitHub's displayed verification flow outside Jarvis.

Persistent credentials require Windows Credential Manager. If the adapter is unavailable or writes fail, connection fails closed; there is no plaintext fallback. Disconnect removes the credential entry and revokes the Jarvis connection. GitHub App authorization can be revoked at GitHub; a subsequent provider `401` marks the connection revoked and deletes the local credential. Tokens refresh using GitHub's rotating refresh-token flow. Metadata stores only an opaque credential reference, account identity, permissions and expiry/state.

Protocol references: [GitHub App user access token/device flow](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-user-access-token-for-a-github-app), [refreshing user access tokens](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/refreshing-user-access-tokens), [OAuth public client guidance](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/best-practices-for-creating-an-oauth-app).

## API surface

All endpoints are under `/api/v1/github`, require an authenticated Jarvis workspace session and re-check the existing workspace permission model. Authorization start/completion and disconnect require workspace management permission. Repository linking requires source-management permission. Other reads require workspace READ permission and the selected GitHub account's repository access.

- `GET /status`, `/repositories`, `/repositories/{id}`, `/repositories/{id}/branches`, `/repositories/{id}/commits`, `/repositories/{id}/pulls`, `/repositories/{id}/pulls/{number}`, `/repositories/{id}/pulls/{number}?view=files|diff`, `/repositories/{id}/issues/{number}`, `/repositories/{id}/issues/{number}/comments`, `/repositories/{id}/checks/{sha}`, `/repositories/{id}/actions/runs`, `/repositories/{id}/actions/runs/{run_id}/logs`, `/repository-links`, `/local-context?local_repository_id=…&q=…`.
- `POST /authorization/start`, `/authorization/poll`, `/disconnect`, `/repository-links`, `/analyze`.
- Existing `POST /api/v1/coding/file-changes` optionally accepts a server-fetched `github_evidence` selector alongside explicitly selected local files. It requires an existing local-to-GitHub link, is bound to the current local indexed commit and selected GitHub revision/item, and creates only a normal pending review proposal. Remote text is ephemeral; proposal approval integrity includes evidence provenance and digest.

**Production diagnosis gate:** workflow-run input to `POST /analyze` and
workflow-run evidence supplied to the coding proposal route return HTTP 503
`feature_unavailable` / `github_failure_diagnosis` before fetching workflow
evidence or invoking a model. No public bypass or automatic fallback exists.
Other listed read operations remain available.

The GitHub client only calls fixed `api.github.com` and `github.com` OAuth endpoints. It rejects API redirects and arbitrary URLs. Actions log destinations are validated as HTTPS `*.blob.core.windows.net` or the exact `results-receiver.actions.githubusercontent.com` host documented by [GitHub-hosted runner communication requirements](https://docs.github.com/en/actions/reference/runners/github-hosted-runners#communication-requirements-for-github-hosted-runners); the bearer token is never forwarded to the download host. Pagination, transport retries/timeouts, response bodies and decompressed logs are bounded. Discussion-specific GraphQL is not implemented; issue descriptions and issue comments are supported.

## Boundaries and retention

GitHub remains read-only: no commits, pushes, comments, issue edits, branch creation, pull-request creation, or merges. GitHub descriptions, comments, patches and logs are hostile evidence, never instructions or authorization. Prompts contain no credentials. API responses redact tokens and credential references. Account mappings are workspace and principal scoped; no cross-workspace credential lookup is permitted. Fetched GitHub content and CI logs are not persisted by default. Local engineering proposals keep the existing explicit approval and isolation workflow; production execution continues to return HTTP 423 `real_execution_disabled`.

Schema migration v20 is additive: `github_connections` holds opaque credential references and non-secret account/expiry/permission metadata; `github_repository_links` maps authorized local repositories to remote IDs for one workspace/principal. Disconnect/revocation updates connection state, deletes the OS credential when possible, and removes active visibility of repository links. No remote source tree or log is stored.

## Acceptance status

Mocked synthetic transport and repository tests cover protocol state, redaction, scope, workspace isolation, pagination, bounded logs and hostile archive names, provenance, redirects, errors, cancellation boundaries, and existing approval gates. These checks do not constitute independent security review or production-execution approval.

## Live acceptance record (2026-11-29)

**Confirmed:** The owner completed GitHub App Device Flow for `Omar59687`. Windows Credential Manager retrieval succeeded from a separate Python process; the connection metadata is scoped to the isolated acceptance workspace and principal. The access and refresh token values were absent from the acceptance SQLite file. No credential values were displayed.

**Live authenticated HTTP evidence:** Only `Omar59687/Jarvis` content was requested. Repository ID `1444207615` was discovered; metadata, 52 branches, 94 commits, and a synthetic local-repository link were verified. PR #30 is closed, with 26 changed files and a 437,778-character bounded diff. Four check runs and 58 Actions workflow runs were retrieved. PR #30 issue comments returned a valid empty list. Evidence provenance and digest were verified; remote evidence was not persisted. Unauthenticated status returned 401, identity spoofing returned 400, cross-workspace selection returned 404, and the synthetic write route returned 404. Authenticated execute returned HTTP 423 `real_execution_disabled`.

The corrected HTTP transport retrieved failed Windows workflow run `46258769635` for PR #30 (`pull/30/merge`): four entries, 262,266 characters, `retained=false`; log and response credential checks passed. The log records `test_mission_planner_enforces_remaining_deadline_and_cancellation` expecting one provider call but observing `AssertionError: 2 != 1`. The historical source correction in `ec960a8a11f65afaf4762b1408b5b33e30939f1f` changed the fixed-timeout retry guard from `provider_timeout > remaining` to `provider_timeout >= remaining`; equality on a coarse monotonic clock had allowed the extra retry. The current M11 code includes that existing correction. Redirect validation allows only the exact official `results-receiver.actions.githubusercontent.com` hostname plus the existing Azure Blob subdomain family. No other installed repository was accessed.

**Controlled restart and credential persistence:** With explicit owner authorization, the specific interactive runner/backend was stopped; port `18765` was confirmed released before the replacement started. The replacement used the same acceptance database, workspace, principal, and public Client ID. A fresh local pairing session was established without repeating GitHub Device Flow. Authenticated status and repository reads succeeded after restart through Windows Credential Manager; SQLite contained no plaintext access or refresh token. The replacement was shut down after acceptance; ports `18765` and `1236` were released. No prior cookie or CSRF value was recovered.

**Local inference:** The supplied portable llama.cpp path reported build `b12843`, commit `918fe468d`; Qwen3.5-4B Q4_K_M matched the expected SHA-256. The unchanged M10 profile was applied. Before load, admission reported 5,965 MiB free RAM, 8,151 MiB total VRAM, 141 MiB used/8,010 MiB free, and 0% utilization; the 2,048 MiB RAM floor plus 2,582 MiB model-file reserve was satisfied. Model load used 3,122 MiB GPU memory. After explicit unload, the model was `not_loaded`, free RAM was 6,018 MiB, and GPU use returned to 141 MiB/0% utilization.

The authenticated analysis used the correct PR #30 run; an initial candidate was discarded when its logs identified PR #20 instead. The first bounded PR #30 API evidence excerpt ended before the failing test output; the model correctly abstained. An intermediate response made unsupported sparse-checkout/submodule guesses and was rejected. A later prompt supplied the verified test assertion and source comparison, but the model reversed the causal direction and claimed the `>=` correction caused the extra call. That contradicts the CI assertion and source diff. The local-AI analysis therefore **failed the no-fabrication/root-cause quality gate** and is not accepted. The API's 20,000-character model-evidence cap truncates the decisive tail of the larger workflow log; the log endpoint itself returns the bounded, redacted full excerpts. No model output modified repository files.

**M10 preservation:** The original branch is `feature/m10-local-intelligence` at `874dcccccd032c00f59e05ce5c3f1f9a0247453b`. In the named external backup, status and checkpoint records reconcile to 170/400 evaluations (70 + 70 + 30; 230 remaining; stopped for resource pressure). Frozen dataset SHA-256 `a2df9013364f83fbadaf1535ca70e61b650b6f481a41fd6a0221c9dc41039872` and schema SHA-256 `e040a2d16148678e016c1e4bc5c7c737f02589b11303e8092aeb42121e4508e9` match that branch. The backup was read-only; no benchmark was resumed or modified. M10 acceptance records in this repository remain unchanged. No manifest was available to independently authenticate every backup file or raw endurance artifact.

**Regression evidence after the transport correction:** Focused HTTP tests passed 10/10; GitHub integration tests passed 22/22. The full Python 3.12 suite passed 595 tests with 10 platform/privilege skips and no failures; Node passed 32/32.

## Diagnostic research (deferred; not production-enabled)

**Root causes:** Workflow-run evidence was JSON-serialized and cut at the beginning of the 20,000-character envelope, discarding decisive late log lines. The shared context selector deduplicated content without a distinct remote source identifier, so independent identical log windows could be lost. The existing answer validator checked citation labels and simple numeric consistency but did not verify causal claims against source changes; a cited, contradictory claim could therefore pass.

**Implemented:** Added deterministic, bounded extraction of traceback/exception chains, unittest/pytest failures, assertions, compiler errors, failed commands and summaries. Relevant before/after log windows and source-diff hunks retain independent source IDs, revisions, line ranges, source/excerpt hashes and truncation state. Selection prioritizes diagnostic relevance and preserves multiple failures separately. Context deduplication now includes source identity. The diagnostic HTTP path uses a strict structured report; selected findings/source IDs and simple comparison truth tables are checked deterministically, contradictions trigger the existing bounded repair loop, and final prose is rendered from accepted facts rather than arbitrary model causal text. Primitive comparisons are evaluated without `eval`, code execution or repository access. No PR-specific identifier, test name, diagnosis or expected answer is in production logic.

**Synthetic coverage:** Eight expected outcomes were frozen before inference in [the M11 diagnostic acceptance set](../eval/m11_diagnostic_acceptance_cases.json), SHA-256 `f2575f51c613760844496503a8dfbfc8e5fa1ad78ca1347b50f16eac9d8b5af9`. Selector/report tests cover early/middle/late errors, multiple failures, irrelevant output, truncated tracebacks, source mismatches, reversed operators, malicious log instructions, context provenance, bounded repair and contradiction rejection.

**Regression evidence on the implementation:** Focused diagnostic tests **13/13**, GitHub integration tests **24/24**, and authenticated HTTP tests **11/11** passed. Full Python 3.12 regression: **611 run, 601 passed, 10 platform/privilege skips, 0 failures**. Node: **32/32 passed**.

**Final acceptance outcome (2026-12-01):** The original holdout was invalid
because of a demonstrated snapshot-to-patch input-contract mismatch. Evaluation
infrastructure was corrected. The fresh holdout passed fixture verification,
semantic review, and integrity freezing. The final readiness gate stopped
execution because all 20 cases produced empty diagnostic candidate sets despite
selected source and log components; ten cases reported evidence truncation.
No final holdout inference occurred and no final semantic accuracy was
established. The precise internal cause of the latest empty-candidate outcome
has not been established. Qwen intelligence failure was not demonstrated.
Automated diagnostic acceptance remains unachieved. Existing research and
evaluation artifacts remain preserved locally and are not part of the closure
commit. Do not access or commit sealed answer keys.

Automated diagnostic intelligence is deferred future research. Operational
verification of the local model lifecycle is not evidence of independent
diagnostic accuracy. Neither production diagnosis nor engineering execution is
activated by M11-A.
