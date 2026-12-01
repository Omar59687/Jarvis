# M11-B — VS Code integration

**Status: Implemented (bounded client slice); live owner acceptance remains open.**

## Confirmed architecture and reused contracts

The client is a TypeScript VS Code extension, packaged as an unpublished/private VSIX. It connects only to the already-running Python backend over numeric IPv4/IPv6 loopback HTTP; activation does not start a model, backend, process, or inference. No model runtime or backend dependency was added.

It reuses `/health`, `/api/v1/session/pair`, `/api/v1/session`, `/api/v1/workspaces`, `/api/v1/session/workspace`, `/api/v1/chat`, `/api/v1/developer/repositories`, and the existing developer search route. Pairing is the backend's existing one-use code flow; the server issues the HttpOnly session cookie and CSRF value. Session material is stored only in VS Code `SecretStorage`; no principal or workspace identity is supplied by the extension. The backend remains authoritative for workspace access, revocation, CSRF, repository registration, and permissions.

## Implemented behavior

- Jarvis activity bar and sidebar with connection, pairing, workspace, chat, and cancellation controls.
- Explicit pair-code entry; session credentials stored with `SecretStorage`.
- Server-filtered workspace selection and explicit selection of registered repositories for developer search.
- Explicit repository questions through the existing developer chat/search service, with returned path/line citations validated before display.
- Read-only GitHub repository metadata, pull request, issue, commit, branch, and CI run/check browsing through existing authenticated backend routes; the extension never handles GitHub credentials.
- User-triggered, registered-repository coding proposals; native VS Code before/after diff preview over exact proposal snapshots; explicit apply confirmation calls the existing permission-checked approval route and writes only to Jarvis's private per-proposal task workspace.
- Chat and Explain Selection / Ask Jarvis commands. Editor context is sent only when a nonempty selection is explicitly made; total chat payload remains within the backend's 1,000-character message bound (and the extension additionally caps context at 20,000 characters/configurable lower limit). The full file/workspace is not sent.
- Workspace Trust checked before workspace selection, editor-context transfer, and repository search.
- Numeric-loopback URL allowlisting, redirects disabled, bounded JSON response, strict request paths and bounded webview message schema; webview CSP uses a per-view nonce and no remote resources.
- Clear disconnected, rejected/permission-denied, unavailable-model/service, loading, and cancellation feedback. No activation-time model load or background inference.
- CI job for Windows and Ubuntu compiles, tests, and packages the extension.

## Explicit limitations

- Repository registration is not exposed in VS Code; it must already exist through Jarvis's trusted registration flow. Repository search uses the currently selected Jarvis workspace and existing registered index.
- Source citation navigation is not yet included. The existing proposal GET contract returned unified diff and path metadata, so a minimal additive authenticated read-only `/api/v1/coding/file-changes/{id}/preview?path=...` adapter now supplies one digest-bound before/after snapshot pair at a time. It is constrained to proposal operations, authorized principal/workspace/repository, bounded file sizes, and existing source snapshots. Proposal creation and apply remain on existing CSRF-protected endpoints; no authority or canonical-repository write was added.
- Cancel aborts the client's wait/request stream; the current backend has no cancellation contract for a model call already in progress, so it may finish server-side.
- Pairing requires the owner to enter the one-time code from the already-running backend. No backend auto-start, automatic workspace discovery, live model inference, or acceptance against a personal repository was performed.
- VSIX is private/unpublished; no marketplace publishing or signing is configured.

## Build, test, install and remove

From `extensions/vscode/`:

1. `npm ci --ignore-scripts`
2. `npm test`
3. `npm run package` creates `dist/jarvis-vscode-0.1.0.vsix` at the repository root.
4. Install privately with `code --install-extension dist/jarvis-vscode-0.1.0.vsix`.
5. Remove with `code --uninstall-extension jarvis-private.jarvis-vscode`.

The backend must already be running on the configured numeric loopback URL. Pair from Jarvis's one-time code and select an authorized workspace. Extension code does not start or stop it.

## Dependency and VSIX license review

- **Distributed VSIX (`dist/jarvis-vscode-0.1.0.vsix`):** `extensions/vscode/package.json` declares zero runtime `dependencies`, and `vsce package --no-dependencies` packages only 6 first-party/metadata files (`extension.vsixmanifest`, `[Content_Types].xml`, `extension/package.json`, `extension/media/jarvis.svg`, `extension/out/api.js`, `extension/out/extension.js`). Compiled JS imports only `vscode`, `node:url`, `node:crypto`, and `./api`. Because no third-party code is bundled or distributed in the VSIX, no third-party license notices are required inside the VSIX artifact.
- **Development-only dependency closure (`extensions/vscode/package-lock.json`):** All 140 lockfile entries are `dev: true` (0 runtime, 0 missing license metadata):
  - `MIT` (106), `ISC` (7), `Artistic-2.0` (5: `binaryextensions`, `editions`, `istextorbinary`, `textextensions`, `version-range`), `BlueOak-1.0.0` (4: `@isaacs/nonrecursive-glob-match`, `graceful-fs`, `minimatch`, `sax`), `BSD-2-Clause` (3: `boundary`, `entities`, `structured-source`), `BSD-3-Clause` (2: `buffer-equal-constant-time`, `qs`), `Apache-2.0` (2: `typescript`, `ecdsa-sig-formatter`), `0BSD` (1: `tslib`).
  - `SEE LICENSE IN LICENSE.txt` — **Microsoft Software License Terms (Microsoft VSCE-SIGN)** (10: `@vscode/vsce-sign@2.1.1` and 9 optional platform binaries `@vscode/vsce-sign-*-*@2.0.8`, pulled transitively by `@vscode/vsce@4.1.1`). Permits development/testing use with VS Code; prohibits redistribution or bundling. Because it is strictly dev-only, never packaged in the VSIX, and never redistributed (and `npm ci --ignore-scripts` skips its `postinstall.js`), there is no distribution blocker.
- **Resolution of 68 subdirectory manifests:** All 68 installed `package.json` files inside `node_modules/` that lack a `license` field are internal subdirectory module-type/export stubs (`dist/*/package.json`, `lib/package.json`, `modules/package.json`, `edition-*/package.json`) belonging to 24 already-licensed dev-only parent packages (0 root manifests lack license metadata; 0 orphans).
- **Security audit separation:** `npm audit` reports 0 known advisories on the pinned lockfile; this is tracked separately from license compliance.

## Acceptance

Mocked extension tests cover URL/path allowlisting, pairing-compatible session headers, CSRF on writes, abort propagation, workspace boundary, context limits, citation validation, proposal routes, and malformed untrusted responses. Existing Python tests cover backend auth, permissions, developer routes, proposal snapshot authorization, diagnosis 503 gates, and production execution 423 gate.

**Verification (2026-12-01):** Extension build/tests **7/7 passed**; `npm audit` **0 vulnerabilities**; transitive dependency and VSIX license review completed with **0 distribution blockers**; private VSIX packaging succeeded. Full Python suite: **650 run, 640 passed, 10 skipped, 0 failures**. Skips are platform/privilege-specific symlink and POSIX traversal checks. Focused GitHub HTTP tests **12/12**, engineering jobs HTTP tests **3/3**, and approved-change HTTP tests **2/2** passed. The M11-A workflow diagnosis tests and M09 HTTP 423 test passed in these runs. Hosted Windows/Ubuntu CI runs on branch push / PR creation.

**Live VS Code acceptance: PREPARED (owner checkpoint).** Install `dist/jarvis-vscode-0.1.0.vsix`, trust the synthetic VS Code workspace, start the existing backend against the synthetic database and explicit local provider (only when the resource-admission policy permits live inference), pair using the one-time terminal code, and verify all 10 acceptance items: (1) installation and sidebar activation, (2) backend connection and secure pairing, (3) authorized workspace selection, (4) chat, (5) explain selected code, (6) repository Q&A with validated citations, (7) read-only GitHub and CI browsing, (8) coding proposal and native diff preview (optional apply confined to the private proposal workspace), (9) permission denial and preserved production security gates (HTTP 403/423/503), and (10) cancellation behavior (client request abort vs. backend in-flight inference). Citation navigation into editor files remains unsupported.
