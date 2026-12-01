# M11-B — VS Code integration

**Status: Implemented (bounded client slice); live owner acceptance remains open.**

## Confirmed architecture and reused contracts

The client is a TypeScript VS Code extension, packaged as an unpublished/private VSIX. It connects only to the already-running Python backend over numeric IPv4/IPv6 loopback HTTP; activation does not start a model, backend, process, or inference. No model runtime or backend dependency was added.

It reuses `/health`, `/api/v1/session/pair`, `/api/v1/session`, `/api/v1/workspaces`, `/api/v1/session/workspace`, `/api/v1/chat`, `/api/v1/developer/repositories`, and the existing developer search route. Pairing is the backend's existing one-use code flow; the server issues the HttpOnly session cookie and CSRF value. Session material is stored only in VS Code `SecretStorage`; no principal or workspace identity is supplied by the extension. The backend remains authoritative for workspace access, revocation, CSRF, repository registration, and permissions.

## Implemented behavior

- Jarvis activity bar and sidebar with connection, pairing, workspace, chat, and cancellation controls.
- Explicit pair-code entry; session credentials stored with `SecretStorage`.
- Server-filtered workspace selection and explicit selection of registered repositories for developer search.
- Read-only GitHub repository metadata, pull request, issue, commit, branch, and CI run/check browsing through existing authenticated backend routes; the extension never handles GitHub credentials.
- Chat and Explain Selection / Ask Jarvis commands. Editor context is sent only when a nonempty selection is explicitly made; total chat payload remains within the backend's 1,000-character message bound (and the extension additionally caps context at 20,000 characters/configurable lower limit). The full file/workspace is not sent.
- Workspace Trust checked before workspace selection, editor-context transfer, and repository search.
- Numeric-loopback URL allowlisting, redirects disabled, bounded JSON response, strict request paths and bounded webview message schema; webview CSP uses a per-view nonce and no remote resources.
- Clear disconnected, rejected/permission-denied, unavailable-model/service, loading, and cancellation feedback. No activation-time model load or background inference.
- CI job for Windows and Ubuntu compiles, tests, and packages the extension.

## Explicit limitations

- Repository registration is not exposed in VS Code; it must already exist through Jarvis's trusted registration flow. Repository search uses the currently selected Jarvis workspace and existing registered index.
- Source citation navigation, proposal creation/review, native file-to-file diff preview, and proposal application are not yet included in this client. In particular, the backend proposal GET contract returns a unified diff and path metadata, not a bounded pair of original/proposed file snapshots suitable for a native VS Code diff without client-side patch reconstruction. No new apply shortcut or alternate permission route was added. Existing backend endpoints and M11-A gates remain unchanged.
- Pairing requires the owner to enter the one-time code from the already-running backend. No backend auto-start, automatic workspace discovery, live model inference, or acceptance against a personal repository was performed.
- VSIX is private/unpublished; no marketplace publishing or signing is configured.

## Build, test, install and remove

From `extensions/vscode/`:

1. `npm ci`
2. `npm test`
3. `npm run package` creates `dist/jarvis-vscode-0.1.0.vsix` at the repository root.
4. Install privately with `code --install-extension dist/jarvis-vscode-0.1.0.vsix`.
5. Remove with `code --uninstall-extension jarvis-private.jarvis-vscode`.

The backend must already be running on the configured numeric loopback URL. Pair from Jarvis's one-time code and select an authorized workspace. Extension code does not start or stop it.

## Acceptance

Mocked extension tests cover URL/path allowlisting, pairing-compatible session headers, CSRF on writes, abort propagation, workspace boundary, context limits, citation validation, and malformed untrusted responses. Existing Python tests cover backend auth, permissions, developer routes, proposal authorization, diagnosis 503 gates, and production execution 423 gate; the final full suite must be run before delivery.

**Live VS Code acceptance: NOT RUN.** The required bounded owner session is: install VSIX; pair against the already-running local backend; select an authorized synthetic workspace and pre-registered synthetic repository; send a chat request; explain an explicit code selection; and verify repository search plus read-only GitHub/CI evidence. Proposal creation, native Diff preview, and apply acceptance remain blocked because those extension features are not implemented. Do not invoke live inference unless existing resource admission permits it.
