# M11-A — Read-only GitHub intelligence

**Status:** Implemented locally on `feature/m11-developer-integrations`; owner authorization is confirmed and live core-service acceptance is partial. Authenticated HTTP acceptance, controlled backend-restart acceptance, and independent security review remain open. No GitHub write API is exposed.

## Authentication setup

Register a GitHub App under the owning GitHub account or organization. Enable **Device Flow** and configure only read permissions: **Metadata: read**, **Contents: read**, **Pull requests: read**, **Issues: read**, and **Actions: read**. Install/authorize the app for the intended repositories. Supply the public App Client ID to the backend using `--github-app-client-id <CLIENT_ID>` (or the deployment's protected configuration mechanism). Never configure a client secret: device flow is used as a public client, and no client secret belongs in Jarvis or a distributed desktop application. The workspace manager starts authorization; the user completes GitHub's displayed verification flow outside Jarvis.

Persistent credentials require Windows Credential Manager. If the adapter is unavailable or writes fail, connection fails closed; there is no plaintext fallback. Disconnect removes the credential entry and revokes the Jarvis connection. GitHub App authorization can be revoked at GitHub; a subsequent provider `401` marks the connection revoked and deletes the local credential. Tokens refresh using GitHub's rotating refresh-token flow. Metadata stores only an opaque credential reference, account identity, permissions and expiry/state.

Protocol references: [GitHub App user access token/device flow](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-user-access-token-for-a-github-app), [refreshing user access tokens](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/refreshing-user-access-tokens), [OAuth public client guidance](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/best-practices-for-creating-an-oauth-app).

## API surface

All endpoints are under `/api/v1/github`, require an authenticated Jarvis workspace session and re-check the existing workspace permission model. Authorization start/completion and disconnect require workspace management permission. Repository linking requires source-management permission. Other reads require workspace READ permission and the selected GitHub account's repository access.

- `GET /status`, `/repositories`, `/repositories/{id}`, `/repositories/{id}/branches`, `/repositories/{id}/commits`, `/repositories/{id}/pulls`, `/repositories/{id}/pulls/{number}`, `/repositories/{id}/pulls/{number}?view=files|diff`, `/repositories/{id}/issues/{number}`, `/repositories/{id}/issues/{number}/comments`, `/repositories/{id}/checks/{sha}`, `/repositories/{id}/actions/runs`, `/repositories/{id}/actions/runs/{run_id}/logs`, `/repository-links`, `/local-context?local_repository_id=…&q=…`.
- `POST /authorization/start`, `/authorization/poll`, `/disconnect`, `/repository-links`, `/analyze`.
- Existing `POST /api/v1/coding/file-changes` optionally accepts a server-fetched `github_evidence` selector alongside explicitly selected local files. It requires an existing local-to-GitHub link, is bound to the current local indexed commit and selected GitHub revision/item, and creates only a normal pending review proposal. Remote text is ephemeral; proposal approval integrity includes evidence provenance and digest.

The GitHub client only calls fixed `api.github.com` and `github.com` OAuth endpoints. It rejects API redirects and arbitrary URLs. Actions log destinations are validated as HTTPS `*.blob.core.windows.net` or the exact `results-receiver.actions.githubusercontent.com` host documented by [GitHub-hosted runner communication requirements](https://docs.github.com/en/actions/reference/runners/github-hosted-runners#communication-requirements-for-github-hosted-runners); the bearer token is never forwarded to the download host. Pagination, transport retries/timeouts, response bodies and decompressed logs are bounded. Discussion-specific GraphQL is not implemented; issue descriptions and issue comments are supported.

## Boundaries and retention

GitHub remains read-only: no commits, pushes, comments, issue edits, branch creation, pull-request creation, or merges. GitHub descriptions, comments, patches and logs are hostile evidence, never instructions or authorization. Prompts contain no credentials. API responses redact tokens and credential references. Account mappings are workspace and principal scoped; no cross-workspace credential lookup is permitted. Fetched GitHub content and CI logs are not persisted by default. Local engineering proposals keep the existing explicit approval and isolation workflow; production execution continues to return HTTP 423 `real_execution_disabled`.

Schema migration v20 is additive: `github_connections` holds opaque credential references and non-secret account/expiry/permission metadata; `github_repository_links` maps authorized local repositories to remote IDs for one workspace/principal. Disconnect/revocation updates connection state, deletes the OS credential when possible, and removes active visibility of repository links. No remote source tree or log is stored.

## Acceptance status

Mocked synthetic transport and repository tests cover protocol state, redaction, scope, workspace isolation, pagination, bounded logs and hostile archive names, provenance, redirects, errors, cancellation boundaries, and existing approval gates. These checks do not constitute independent security review or production-execution approval.

## Live acceptance record (2026-11-29)

**Confirmed:** The owner completed GitHub App Device Flow for `Omar59687`. Windows Credential Manager retrieval succeeded from a separate Python process; the connection metadata is scoped to the isolated acceptance workspace and principal. The access and refresh token values were absent from the acceptance SQLite file. No credential values were displayed.

**Live read-only core-service evidence:** Only `Omar59687/Jarvis` content was requested. Repository ID `1444207615` was discovered directly; metadata, 52 branches, 94 commits, and PR #30 were retrieved. PR #30 is closed, with 26 changed files; bounded patches totaled 386,730 characters and the bounded diff was 437,778 characters. Four check runs and 58 Actions workflow runs were retrieved. PR #30 issue comments returned a valid empty list. Evidence provenance and digest were verified; remote evidence was not persisted. A synthetic local repository was linked to Jarvis in the isolated acceptance workspace.

The corrected transport retrieved workflow run `46266193940` logs through the core service: four entries, 275,421 characters, `retained=false`; the returned text contained no token-pattern or exact-credential matches. Redirect validation was updated to allow only the exact official `results-receiver.actions.githubusercontent.com` hostname plus the existing Azure Blob subdomain family. No other installed repository was accessed.

**Credential and session limitations:** The owner elected to keep the interactive backend running. The authenticated HTTP cookie and CSRF value remain process-local in that runner and were not recovered. An unauthenticated `/api/v1/github/status` request correctly returned HTTP 401. Consequently, the running server has not loaded the corrected transport, authenticated HTTP routes have not been revalidated, and a controlled backend restart with post-restart credential retrieval remains pending. Credential Manager retrieval in a separate process is not a substitute for backend-restart acceptance. No second backend or Device Flow was started.

**Local inference:** No GitHub evidence analysis was run. The machine reported 6,434 MiB free RAM and an RTX 5060 Laptop GPU with 8,151 MiB total, 295 MiB used and 0% utilization; the only reported GPU process was Windows Desktop Window Manager. The portable `llama-server` binary was not on PATH or present in the repository, and the model path was not available. No inference runtime was installed, started, or substituted.

**M10 preservation:** The original branch is `feature/m10-local-intelligence` at `874dcccccd032c00f59e05ce5c3f1f9a0247453b`. In the named external backup, status and checkpoint records reconcile to 170/400 evaluations (70 + 70 + 30; 230 remaining; stopped for resource pressure). Frozen dataset SHA-256 `a2df9013364f83fbadaf1535ca70e61b650b6f481a41fd6a0221c9dc41039872` and schema SHA-256 `e040a2d16148678e016c1e4bc5c7c737f02589b11303e8092aeb42121e4508e9` match that branch. The backup was read-only; no benchmark was resumed or modified. M10 acceptance records in this repository remain unchanged. No manifest was available to independently authenticate every backup file or raw endurance artifact.

**Regression evidence after the transport correction:** Focused HTTP tests passed 10/10; GitHub integration tests passed 22/22. The full Python 3.12 suite passed 595 tests with 10 platform/privilege skips and no failures; Node passed 32/32.

**Open for M11-A closure:** Restart the owner-controlled backend after coordination, establish a fresh local paired session (not a new GitHub Device Flow), and run authenticated HTTP acceptance through the corrected service, including HTTP 423. Supply an approved portable runtime/model location and verify local inference only after resource admission. Independent security review remains required before production execution activation.
