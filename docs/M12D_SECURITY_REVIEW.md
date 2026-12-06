# M12-D Differential Security Review — closure recheck 2026-12-06

## Executive summary

| Severity | Findings |
|---|---:|
| Critical | 0 |
| High | 0 |
| Medium | 1 observation / follow-up |
| Low | 1 corrected defect; 2 limitations |

**Overall risk:** Medium (new authenticated network fetch path and additive persisted content).
**Recommendation:** Conditional approval for review; not an independent security certification or production activation decision.
**Scope reviewed:** M12-D implementation diff from `origin/main` at `839c87d` through `ef043c9`, its curated-skills prerequisite commit, and the closure correction in this document's branch. High-risk paths reviewed: website target registration/crawl, authenticated M12-D HTTP handlers, SQLite migration and workspace/principal filtering, M12-C plan binding, manifest indexing, PNG decoder, and dashboard report rendering.

## Change summary

- Additive schema v23 for workspace/principal-scoped reports, skill revisions, and approved website origins.
- Existing commit-pinned index extended for a short explicit manifest filename allowlist.
- New repository/site/skill/visual analysis modules and authenticated M12-D endpoints.
- M12-C binds only a matching M12-D report identifier and digest into the approved plan.
- Minimal dashboard report action and skill listing.
- Curated engineering-skills toolkit commit was cherry-picked from its branch, which was based directly on fetched latest `main`; no toolkit launchers, installers, hooks, Playwright wrapper, or downloaded binaries were run.

## Security findings and observations

### LOW — Visual difference bounds used the wrong pixel stride (corrected)

**File:** `jarvis_core/visual_verification.py`
**Root cause:** The comparison loop advances by four bytes per RGBA pixel, but the changed-pixel index divided the byte offset by three. For changed pixels from index 3 onward, the reported bounds could be wrong even though the changed count and channel deltas were correct.
**Evidence:** A focused regression test with a changed fourth pixel failed before the fix, reporting `(0, 1)` instead of `(3, 0)`. The pixel index now divides by four. The visual comparator has one production call site, the authenticated M12-D compare endpoint.
**Status:** Corrected; the M12-D deterministic acceptance recheck passed 27/27, including the regression.

### MEDIUM — Website transport hardening lacks a live or socket-level adversarial test

**Files:** `jarvis_core/website_intelligence.py`; endpoint `/api/v1/m12d/website/crawl`
**Attacker model:** Authenticated user with workspace WRITE and `MANAGE_SOURCES` who explicitly registers a public HTTPS origin and confirms each crawl; remote target may be malicious.
**Assessment:** Source inspection shows URL validation, public-address checks for all DNS answers, numeric-IP connection pinning, peer-address comparison, TLS hostname verification, no proxy, no redirect following, same-origin bounded navigation, and authorization rechecks. Deterministic tests exercise URL classes, private/mixed-address rejection, cross-origin restrictions, redirect-result rejection, byte/page bounds, and fixture transport. They do **not** open a socket to a controlled adversarial TLS server or prove the peer pinning/timeout behavior against an actual rebinding/slow response.
**Impact:** The central SSRF defense is plausible from code and unit tests but its live transport properties remain unverified.
**Status:** Explicitly deferred to owner-authorized real acceptance and future independent review. Do not claim SSRF security certification.

### LOW — Curated skill toolkit includes optional download/execute wrappers

`docs/ENGINEERING_SKILLS.md` records source revisions, license notices, and the Playwright/Impeccable/debugging helper execution surfaces. The tools were not run; no dependencies, hooks, or binaries were installed. The repository `AGENTS.md` says skill selection is guidance only and separately requires inspection and task-specific authorization before any download or execution. This policy remains a human/process control, not a runtime sandbox.

### LOW — Website and repository findings remain static candidates

Cross-origin stylesheets are skipped; JavaScript is not executed; requirements are low-confidence text candidates; framework/API results are heuristic; the existing language parsers remain partial. Reports disclose these limits and bind evidence to source digests. No visual/runtime or semantic correctness claim is made.

## Controls verified in code and tests

- **Authorization/isolation:** HTTP uses existing paired session, workspace, Host/Origin/CSRF controls; writes require workspace WRITE; target registration additionally requires `MANAGE_SOURCES`; repository reads reuse `DeveloperRepositoryService`; persisted records filter both workspace and principal. Cross-workspace, cross-principal, and restart cases are covered.
- **Website access:** HTTPS only, port 443 only, no URL credentials/queries, no non-public literal/DNS answers, DNS pinning, TLS verification, no proxies/cookies/auth headers, no redirects, same-origin traversal, bounded HTML/CSS/page/time limits, and per-request permission/target rechecks. Query-bearing links are not fetched; only a boolean marker is retained.
- **Inert data:** Repository/site/skill/model-derived data is never executed. Skill storage is Markdown-only, digest-bound, versioned, pending until explicit approval, and returned as `trusted_instructions=false` / `executable=false`. Dashboard uses `textContent`/`JSON.stringify` rather than HTML insertion.
- **M12-C gate:** Optional report metadata is an exact-schema `{report_id, snapshot_sha256}` object validated by `EngineeringJobService`; plan approval still binds the entire plan digest. It grants no additional execution authority and does not add report content to model prompts.
- **Visual data:** Screenshot approvals are explicit, images are not stored, the decoder checks PNG CRC/decompression bounds and accepts only a small supported subset. Evidence references are opaque labels rather than filesystem paths or URLs.
- **Existing gates:** Regression tests confirm M09 production execution remains disabled, M12-B external dispatch remains default-off, and GitHub remains read-only.

## Coverage and evidence

- M12-D deterministic acceptance recheck on 2026-12-06: **27/27 passed**, including the corrected visual-bounds regression; no live website, inference, external delegation, or M12-E activity. Evidence is under ignored `eval/.m12d-acceptance/deterministic-20261206-185929.json` and its adjacent log.
- Earlier focused M12-A/B, Developer Intelligence, Engineering Jobs, and M12-D suites: **85 run, 83 passed, 2 skipped** because this Windows host lacks symlink-creation privilege. This is prior-session evidence, not rerun for closure.
- Earlier dashboard Node suite: **32/32 passed**; JavaScript syntax check passed. These were not rerun because the correction is Python-only.
- The full local `python -m unittest discover -s tests -v` previously timed out after 900 seconds during task-control-center tests. It was not rerun under the current 2.5 GB RAM limit.
- GitHub Actions runs the full Python suite on Ubuntu and Windows with Python 3.12, then syntax compilation and Node tests. At the earlier closure review, the final-review PR result had not yet been observed; see the final transport gate below for the later PR #36 status reported by the owner and this session's verification limit.
- The current M12-D closure recheck passed, but Python compilation, Node tests, and final `git diff --check` remain separate checks and are not implied by that acceptance command.
- Earlier deterministic acceptance attempts exposed a strict M09 plan-binding metadata mismatch and a test double that bypassed core crawl confirmation. Both causes were corrected at their respective service/test seams; the final deterministic run passed.

## Blast radius and history

- The manifest change affects only `_indexable_path()` and the existing commit-pinned index; existing secret/path/size filters execute before it. No protected directory or general `.toml`/`.json` allowlist was added.
- The M12-C plan validator has broad importance but only a single optional metadata object was added; baseline validation of all existing keys and constraints remains intact.
- Existing auth/security code was not removed. No external service was contacted by tests. New HTTP surface is loopback-only through the existing server and adds no listener or CORS policy.

## Recommendations

### Before owner real acceptance

- Run `pwsh -NoProfile -File .\scripts\run_m12d_acceptance.ps1 -Mode real` only for an authorized public HTTPS target and after reviewing its scope.
- Preserve the generated sanitized evidence; do not include target page content or screenshots in a Git commit.

### Before any production activation

- Obtain an independent review of the pinned-address HTTPS transport, DNS resolution assumptions, and Windows host behavior.
- Add an adversarial local TLS test server that verifies the actual connected peer, redirect denial, timeout enforcement, and response-size caps.
- Keep M09 execution, M12-B external delegation, and GitHub write gates unchanged until their separate approvals and security gates pass.

## Methodology and limits

This was a manual focused differential review of trust-boundary code and the relevant baseline call paths (`DeveloperRepositoryService`, `EngineeringJobService`, `LocalChatHandler`). The correction was reviewed against the comparator's one production caller and verified by a failing-then-passing focused regression in deterministic acceptance. `git blame` confirmed the existing index path allowlist and secret/path checks predate this change. No independent reviewer, live target, model, external provider, or host-isolation assessment was used. Confidence is **medium** for the reviewed source-level controls and **low** for live network behavior until owner acceptance.

## Closure review disposition

- **Implemented:** bounded commit-pinned repository analysis; authenticated same-origin website snapshot/crawl path; DNS public-address validation and pinned HTTPS connection; no redirect following; workspace/principal-scoped report/skill records; static, inert extraction with no model prompt handoff; M12-A report association and M12-C ID/digest provenance binding; visual pixel comparison; existing M09/M11-A/M12-B/GitHub gates unchanged.
- **Deferred:** DNS resolver timeout assurance, socket-level adversarial TLS/peer-pinning tests, owner-authorized real website acceptance, independent security review, semantic/browser-rendered analysis, live model use, production execution/write activation, and M12-E.
- **Prompt-injection boundary:** HTML/CSS and repository/skill text are parsed as inert data. The analyzer does not call a model. M12-C receives only the matching report identifier and digest in plan provenance; report content is not inserted into prompts. This is an implementation boundary, not a claim that source content itself is safe.
- **CI disposition:** The owner reports that PR #36 passed all eight GitHub CI checks; this session could not independently inspect the check runs because GitHub credentials were unavailable. See the final transport gate for the scope and verification limitation.

## Final transport security gate — 2026-12-06

### Focused transport findings

- **SSRF policy:** The crawler accepts HTTPS on port 443, rejects URL credentials/query/fragment and non-public IP literals, validates every DNS address as global, refuses mixed public/private answers, and traverses only the explicitly approved origin. Query-bearing links are not fetched. Redirect statuses are rejected; `http.client` does not follow them automatically.
- **DNS rebinding and pinning:** Each fetch resolves once, validates that answer set, then passes the first validated numeric address to `_PinnedHTTPSConnection`. The connection uses that literal address, checks `getpeername()` against it, and does not connect using the hostname. A later DNS change therefore does not retarget that socket. Subsequent pages/resources resolve again and independently revalidate all returned addresses; they remain restricted to the approved hostname/origin.
- **TLS:** `ssl.create_default_context()` retains certificate-chain and hostname verification. `wrap_socket(..., server_hostname=self.host)` uses the original hostname for SNI and certificate matching even though TCP connects to the pinned IP. No custom trust bypass was found.
- **Redirects/credentials:** Only GET is issued; requests contain no cookies or authorization headers, proxy settings are bypassed, non-200 responses (including 3xx) fail, and final URLs must exactly match the requested canonical URL.
- **Authorization:** The M12-D POST handler first enforces Host/Origin and paired-session CSRF checks, then requires an authenticated workspace with WRITE. Target registration additionally requires `MANAGE_SOURCES` and explicit confirmation. Targets are scoped to workspace **and principal**. Each page and stylesheet rechecks READ permission and the exact active target; a final check occurs before persistence. Crawl requires a separate strict boolean confirmation. No unauthenticated listener or wildcard CORS was added.
- **DNS stall limitation (confirmed):** `resolve_public_origin()` invokes synchronous `socket.getaddrinfo()` before the fetch deadline is created. Socket connect/TLS/read operations have deadlines, but the Python request/crawl deadline cannot interrupt a resolver call. A slow system resolver can occupy the authenticated request's server thread beyond the advertised fetch/crawl timeout. This is an availability limitation, not a route to a private address; the endpoint is loopback-only and requires an already paired local principal plus an explicit approved origin and per-crawl confirmation. It should be fixed before broader exposure or production readiness.
- **Live transport verification:** Existing targeted tests cover URL classes, DNS address policy, redirect rejection, crawl confirmation, and fixture transport. They do not establish real TLS peer pinning, slow-DNS behavior, or socket deadlines. No external target or live website was contacted in this review.

### Limited-scope merge decision

**GO for a limited-scope merge only** of the existing local-first M12-D feature, with the constraints below. The website crawler is reachable only through the paired loopback application and requires principal-scoped target registration plus a distinct explicit crawl confirmation; it sends no credentials, executes no page script, and denies non-public/mixed DNS answers, redirects, and cross-origin traversal. This is adequate for a limited local-owner feature merge, but it is **not** a finding of complete SSRF/availability assurance.

Conditions and exclusions:

1. Keep the crawler restricted to the existing loopback authenticated API; do not expose it to remote clients or add background/automatic crawling.
2. Preserve strict per-origin registration and per-crawl confirmation, workspace/principal checks, public-address validation, pinned sockets, TLS verification, redirect denial, and resource caps.
3. Keep the DNS resolver stall limitation visible; address it before any remote exposure, unattended crawling, or production-readiness claim.
4. Keep owner real website acceptance and independent transport review pending. No acceptance evidence or holdout was opened or changed.
5. Do not infer security certification from source review or CI. M09/M11-A/M12-B/GitHub gates remain unchanged; no M12-E work.

The user reports that PR #36 passed all eight GitHub CI checks. This review session could not independently read the PR/check runs because the GitHub tool reported that no server credential was configured. A fresh lightweight local check ran:

```text
python -m unittest \
  tests.test_m12d_intelligence.M12DTests.test_website_url_and_dns_ssrf_guards_and_bounded_crawl \
  tests.test_m12d_http.M12DHttpTests.test_website_crawl_http_requires_per_request_confirmation -v
Ran 2 tests in 5.876s — OK
```
