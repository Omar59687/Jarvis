# M11-A — Read-only GitHub intelligence

**Status:** Implemented locally on `feature/m11-developer-integrations`; live owner authorization and independent security review are still pending. This document records behavior in code and the required deployment setup. No GitHub write API is exposed.

## Authentication setup

Register a GitHub App under the owning GitHub account or organization. Enable **Device Flow** and configure only read permissions: **Metadata: read**, **Contents: read**, **Pull requests: read**, **Issues: read**, and **Actions: read**. Install/authorize the app for the intended repositories. Supply the public App Client ID to the backend using `--github-app-client-id <CLIENT_ID>` (or the deployment's protected configuration mechanism). Never configure a client secret: device flow is used as a public client, and no client secret belongs in Jarvis or a distributed desktop application. The workspace manager starts authorization; the user completes GitHub's displayed verification flow outside Jarvis.

Persistent credentials require Windows Credential Manager. If the adapter is unavailable or writes fail, connection fails closed; there is no plaintext fallback. Disconnect removes the credential entry and revokes the Jarvis connection. GitHub App authorization can be revoked at GitHub; a subsequent provider `401` marks the connection revoked and deletes the local credential. Tokens refresh using GitHub's rotating refresh-token flow. Metadata stores only an opaque credential reference, account identity, permissions and expiry/state.

Protocol references: [GitHub App user access token/device flow](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-user-access-token-for-a-github-app), [refreshing user access tokens](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/refreshing-user-access-tokens), [OAuth public client guidance](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/best-practices-for-creating-an-oauth-app).

## API surface

All endpoints are under `/api/v1/github`, require an authenticated Jarvis workspace session and re-check the existing workspace permission model. Authorization start/completion and disconnect require workspace management permission. Repository linking requires source-management permission. Other reads require workspace READ permission and the selected GitHub account's repository access.

- `GET /status`, `/repositories`, `/repositories/{id}`, `/repositories/{id}/branches`, `/repositories/{id}/commits`, `/repositories/{id}/pulls`, `/repositories/{id}/pulls/{number}`, `/repositories/{id}/pulls/{number}?view=files|diff`, `/repositories/{id}/issues/{number}`, `/repositories/{id}/issues/{number}/comments`, `/repositories/{id}/checks/{sha}`, `/repositories/{id}/actions/runs`, `/repositories/{id}/actions/runs/{run_id}/logs`, `/repository-links`, `/local-context?local_repository_id=…&q=…`.
- `POST /authorization/start`, `/authorization/poll`, `/disconnect`, `/repository-links`, `/analyze`.
- Existing `POST /api/v1/coding/file-changes` optionally accepts a server-fetched `github_evidence` selector alongside explicitly selected local files. It requires an existing local-to-GitHub link, is bound to the current local indexed commit and selected GitHub revision/item, and creates only a normal pending review proposal. Remote text is ephemeral; proposal approval integrity includes evidence provenance and digest.

The GitHub client only calls fixed `api.github.com` and `github.com` OAuth endpoints. It rejects API redirects and arbitrary URLs. Actions log redirects are validated as HTTPS GitHub-hosted blob storage before download; the bearer token is never forwarded. Pagination, transport retries/timeouts, response bodies and decompressed logs are bounded. Discussion-specific GraphQL is not implemented; issue descriptions and issue comments are supported.

## Boundaries and retention

GitHub remains read-only: no commits, pushes, comments, issue edits, branch creation, pull-request creation, or merges. GitHub descriptions, comments, patches and logs are hostile evidence, never instructions or authorization. Prompts contain no credentials. API responses redact tokens and credential references. Account mappings are workspace and principal scoped; no cross-workspace credential lookup is permitted. Fetched GitHub content and CI logs are not persisted by default. Local engineering proposals keep the existing explicit approval and isolation workflow; production execution continues to return HTTP 423 `real_execution_disabled`.

Schema migration v20 is additive: `github_connections` holds opaque credential references and non-secret account/expiry/permission metadata; `github_repository_links` maps authorized local repositories to remote IDs for one workspace/principal. Disconnect/revocation updates connection state, deletes the OS credential when possible, and removes active visibility of repository links. No remote source tree or log is stored.

## Acceptance status

Mocked synthetic transport and repository tests cover protocol state, redaction, scope, workspace isolation, pagination, bounded logs and hostile archive names, provenance, redirects, errors, cancellation boundaries, and existing approval gates. These checks do not constitute live GitHub authentication, Windows Credential Manager acceptance on another machine, independent security review, or production-execution approval. Future live acceptance must use a dedicated synthetic repository.
