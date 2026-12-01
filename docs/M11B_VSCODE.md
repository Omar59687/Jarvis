# M11-B — VS Code integration

**Status: Implemented and owner-accepted for initial local VS Code integration (PR #32 merge-ready; documented limitations and disabled production gates remain in force).**

## Confirmed architecture and reused contracts

The client is a TypeScript VS Code extension, packaged as an unpublished/private VSIX (`jarvis-private.jarvis-vscode@0.1.0`). It is installed independently of the currently opened VS Code project and connects only to an already-running Python backend over numeric IPv4/IPv6 loopback HTTP; activation does not start a model, backend, process, or inference. No model runtime or backend dependency was added.

It reuses `/health`, `/api/v1/session/pair`, `/api/v1/session`, `/api/v1/workspaces`, `/api/v1/session/workspace`, `/api/v1/chat`, `/api/v1/developer/repositories`, `/api/v1/developer/chat`, `/api/v1/developer/repositories/{id}/files`, `/api/v1/github/*`, and `/api/v1/coding/file-changes*`. Pairing uses the backend's existing one-use code flow; the server issues the HttpOnly session cookie and CSRF value. Session material is stored only in VS Code `SecretStorage`; no principal or workspace identity is supplied by the extension. The backend remains authoritative for workspace access, revocation, CSRF, repository registration, and permissions.

## Implemented behavior

- Jarvis activity bar and sidebar (`type: "webview"`, per-view CSP nonce on inline `<style>` and `<script>`, no remote resources) with connection, pairing, workspace, chat, cancellation, and disconnect controls.
- Explicit pair-code entry; session credentials stored with `SecretStorage`.
- Server-filtered workspace selection and explicit selection of registered repositories for developer search and Q&A.
- Explicit `/api/v1/chat` routing: sidebar chat sends `mode: "general"`, editor selection commands send `mode: "selected_code"` with bounded `selected_context` (up to 12,000 characters, total request bounded at 24 KiB; non-`selected_code` chat retains the 4 KiB request cap), and omitted `mode` preserves the existing workspace evidence-chat contract.
- Explicit repository questions through `/api/v1/developer/chat`, with returned path/line citations validated before display.
- Read-only GitHub repository metadata, pull request, issue, commit, branch, and CI run/check browsing through existing authenticated backend routes; the extension never handles GitHub credentials.
- User-triggered, registered-repository coding proposals; native VS Code before/after diff preview over exact digest-bound proposal snapshots (`/api/v1/coding/file-changes/{id}/preview?path=...`); explicit modal approval confirmation calls the existing permission-checked approval route and writes only to Jarvis's private per-proposal task workspace; duplicate application is rejected (`Proposal status is applied; only pending proposals can be applied.`).
- Workspace Trust checked before workspace selection, editor-context transfer, repository operations, and proposals.
- Numeric-loopback URL allowlisting, redirects disabled, bounded JSON responses, strict request paths/methods, and bounded webview message schema.
- Actionable, sanitized HTTP 503/504 error mapping in the extension for `insufficient_ram`, `insufficient_vram`, `external_gpu_conflict`, `model_load_failed`, `model_not_installed`, `model_unavailable`, `feature_unavailable`, and generation timeout.
- CI job for Windows and Ubuntu compiles, tests, and packages the extension.

## On-demand local model lifecycle and resource admission

During M11-B live acceptance, local `llama.cpp` router-mode coordination and RAM admission were hardened without weakening safety gates:

- **`CoordinatedModelProvider` integration:** `make_server(..., provider="llamacpp")` wraps `LlamaServerClient` with `CoordinatedModelProvider` and `ModelLifecycleCoordinator` (`LlamaServerLifecycleAdapter`, `auto_switch_enabled=False`, `explicit_switch=True`, `allow_unload_external=False`).
- **On-demand loading & single-model residency:** Models are not autoloaded on startup; the configured model loads on demand on first inference with single-model residency enforced.
- **Preload vs. resident RAM distinction:**
  - **Preload RAM admission floor (`min_free_ram_bytes`):** **4,630 MiB** (CLI default) checked before loading an unloaded model.
  - **Resident inference RAM floor (`min_runtime_free_ram_bytes`):** **2,048 MiB** (from `qwen4b_local_engineering_profile().min_free_ram_bytes`) checked for subsequent inference while the model is already resident, preventing false-positive denials after the model itself occupies ~2.5–3 GiB of host RAM.
  - **Preload VRAM admission floor (`min_free_vram_bytes`):** **4,096 MiB**.
  - **External GPU occupancy protection & post-load safety unloading:** Preserved unchanged.
- **Practical host headroom recommendation:** Although the configured preload admission floor remains **4,630 MiB** (unchanged), measured acceptance on this host recommends **approximately 5,200 MiB or more** of free system RAM before initial model load for reliable headroom alongside everyday desktop applications.

## Explicit limitations and preserved gates

- **Live authenticated GitHub browsing not completed in VS Code acceptance:** Live authenticated GitHub browsing through the VS Code extension was not completed because the acceptance backend was not configured with the GitHub App client ID. GitHub unconfigured behavior and existing security gates were tested, which is not equivalent to authenticated live GitHub acceptance.
- **Repository registration prerequisite:** Repository registration is not exposed in VS Code; repositories must already be registered and authorized through Jarvis's trusted registration flow before repository-level operations (search, Q&A, proposals).
- **Repository Q&A scope:** Repository Q&A successfully returned grounded citations, but this does not establish exhaustive call-site discovery or universal answer correctness.
- **Source citation navigation:** Clicking citations to jump directly to editor lines is not yet included.
- **Disabled production gates:** Production engineering execution remains strictly disabled (`HTTP 423 real_execution_disabled`), and automated GitHub workflow-failure diagnosis remains disabled (`HTTP 503 feature_unavailable`).
- **Cancellation boundary:** Cancel aborts the client's wait/request stream; the current backend has no cancellation contract for an already-started model call, so it may finish server-side.
- **UX and operational maturity:** The current VS Code interface is a functional initial integration, not the final polished production experience. Manual service startup and local resource headroom remain usability considerations.
- **Packaging:** The VSIX is private/unpublished; no marketplace publishing or signing is configured.

## Build, test, install and remove

From `extensions/vscode/`:

1. `npm ci --ignore-scripts`
2. `npm test`
3. `npm run package` creates `dist/jarvis-vscode-0.1.0.vsix` at the repository root.
4. Install privately with `code --install-extension dist/jarvis-vscode-0.1.0.vsix` (installed per VS Code user profile, independent of the currently opened project).
5. Remove with `code --uninstall-extension jarvis-private.jarvis-vscode`.

## Reusable local startup and shutdown procedure

The extension does not start or stop local services. For local operation with `llama.cpp` router mode:

1. **Verify host headroom:** Ensure sufficient free system RAM (recommended **~5,200 MiB+** before initial preload; hard preload floor **4,630 MiB**) and free GPU VRAM (**4,096 MiB+**).
2. **Start `llama-server` explicitly** on loopback (`127.0.0.1:1236`) using the opt-in local engineering profile (`--no-models-autoload`, `--models-max 1`; see [LOCAL_ENGINEERING_PROFILE.md](LOCAL_ENGINEERING_PROFILE.md)).
3. **Start the Jarvis backend explicitly** against an authorized database and actor, pointing to the loopback `llama-server` endpoint (`--provider llamacpp --model qwen3.5-4b --provider-url http://127.0.0.1:1236 --database <db_path> --actor-id <actor_id>`), and note the one-time pairing code printed in the terminal.
4. **Pair and select workspace in VS Code:** Trust the VS Code workspace, run `Jarvis: Pair with Local Backend` with the one-time code, and run `Jarvis: Select Authorized Workspace`. Register and authorize target repositories via Jarvis's trusted CLI/flow before repository-level operations.
5. **Shutdown:** Run `Jarvis: Revoke Jarvis Session` (Disconnect) in VS Code, stop the Jarvis backend (`Ctrl+C`), unload any resident model if needed, and terminate `llama-server`.

## Dependency and VSIX license review

- **Distributed VSIX (`dist/jarvis-vscode-0.1.0.vsix`):** `extensions/vscode/package.json` declares zero runtime `dependencies`, and `vsce package --no-dependencies` packages only 6 first-party/metadata files (`extension.vsixmanifest`, `[Content_Types].xml`, `extension/package.json`, `extension/media/jarvis.svg`, `extension/out/api.js`, `extension/out/extension.js`). Compiled JS imports only `vscode`, `node:url`, `node:crypto`, and `./api`. Because no third-party code is bundled or distributed in the VSIX, no third-party license notices are required inside the VSIX artifact.
- **Development-only dependency closure (`extensions/vscode/package-lock.json`):** All 140 lockfile entries are `dev: true` (0 runtime, 0 missing license metadata):
  - `MIT` (106), `ISC` (7), `Artistic-2.0` (5: `binaryextensions`, `editions`, `istextorbinary`, `textextensions`, `version-range`), `BlueOak-1.0.0` (4: `@isaacs/nonrecursive-glob-match`, `graceful-fs`, `minimatch`, `sax`), `BSD-2-Clause` (3: `boundary`, `entities`, `structured-source`), `BSD-3-Clause` (2: `buffer-equal-constant-time`, `qs`), `Apache-2.0` (2: `typescript`, `ecdsa-sig-formatter`), `0BSD` (1: `tslib`).
  - `SEE LICENSE IN LICENSE.txt` — **Microsoft Software License Terms (Microsoft VSCE-SIGN)** (10: `@vscode/vsce-sign@2.1.1` and 9 optional platform binaries `@vscode/vsce-sign-*-*@2.0.8`, pulled transitively by `@vscode/vsce@4.1.1`). Permits development/testing use with VS Code; prohibits redistribution or bundling. Because it is strictly dev-only, never packaged in the VSIX, and never redistributed (and `npm ci --ignore-scripts` skips its `postinstall.js`), there is no distribution blocker.
- **Resolution of 68 subdirectory manifests:** All 68 installed `package.json` files inside `node_modules/` that lack a `license` field are internal subdirectory module-type/export stubs (`dist/*/package.json`, `lib/package.json`, `modules/package.json`, `edition-*/package.json`) belonging to 24 already-licensed dev-only parent packages (0 root manifests lack license metadata; 0 orphans).
- **Security audit separation:** `npm audit` reports 0 known advisories on the pinned lockfile; this is tracked separately from license compliance.

## Acceptance

### Automated verification (2026-12-01)

Mocked extension tests cover URL/path allowlisting, pairing-compatible session headers, CSRF on writes, abort propagation, workspace boundary, context limits, citation validation, proposal routes, webview declaration, explicit chat mode routing, actionable 503/504 error mapping, and malformed untrusted responses. Python tests cover backend auth, permissions, developer routes, proposal snapshot authorization, `CoordinatedModelProvider` lifecycle & preload/resident RAM admission, backward-compatible `/api/v1/chat` size bounds and response schema, diagnosis HTTP 503 gates, and production execution HTTP 423 gate.

- **Extension package identity:** `jarvis-private.jarvis-vscode@0.1.0` (`dist/jarvis-vscode-0.1.0.vsix`, 6 files, 12.49 KB, SHA-256 `9F4429FBC1FC59A86B85C031D26E84ECAFB3DAF5D9E7A9F24ADD816768F9F8E1`, accepted baseline commit `ee5d8db616913633d20c88608c1e28e6f90be6ef` + closure fix/docs on `feature/m11-b-vscode-integration`).
- **Python 3.12.16 full regression suite:** **653 run, 640 passed, 13 skipped, 0 failures** (`compileall` passed). Skips are platform/privilege-specific symlink and POSIX traversal checks.
- **Dashboard Node regression suite:** **32/32 passed** (`node --test tests/*.test.mjs`); `node --check prototypes/m03_b1/app.js` passed.
- **VS Code extension build & tests:** TypeScript compilation (`tsc -p .`) passed, **10/10 passed** (`npm test`), private VSIX packaging (`npm run package`) succeeded, `npm audit` **0 vulnerabilities**, and transitive dependency / VSIX license review completed with **0 distribution blockers**.
- **Whitespace hygiene:** `git diff --check` passed.

### Owner-performed manual live VS Code acceptance (2026-12-01)

The project owner executed and confirmed the following live manual acceptance checks through the installed private VS Code extension (`jarvis-private.jarvis-vscode@0.1.0`) against the live local `qwen3.5-4b` (`llama.cpp` router mode) backend:

1. Pairing and authentication — **PASS**.
2. Authorized workspace selection — **PASS**.
3. Local model integration (on-demand load via `CoordinatedModelProvider`) — **PASS**.
4. Three consecutive general chat requests — **PASS**.
5. Explain selected code — **PASS**.
6. Registered repository Q&A with source citations — **PASS**.
7. Code proposal generation — **PASS**.
8. Native VS Code diff preview — **PASS**.
9. Explicit human approval — **PASS**.
10. Proposal application to the isolated task workspace — **PASS** (subsequent proposal status reported as `applied`).
11. Duplicate proposal application prevention — **PASS** (VS Code displayed: `"Proposal status is applied; only pending proposals can be applied."`).
12. Original registered repository preservation — **PASS** (`git status --short` returned no output).
13. Request cancellation — **PASS** (owner confirmed).
14. Disconnect / session revocation — **PASS** (owner confirmed).

*Note: Live authenticated GitHub browsing through the VS Code extension was not part of this live session because the acceptance backend was not configured with a GitHub App client ID; it remains a documented limitation above.*
