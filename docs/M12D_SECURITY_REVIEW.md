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
- GitHub Actions runs the full Python suite on Ubuntu and Windows with Python 3.12, then syntax compilation and Node tests. Hosted CI is the appropriate remaining full-regression attempt; its result is pending until the final-review PR runs.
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
- **CI disposition:** A hosted full regression is configured, but no current result is claimed. Use the final-review PR's Ubuntu/Windows matrix for the remaining full suite; do not treat CI's ability to run as evidence until results are observed.
