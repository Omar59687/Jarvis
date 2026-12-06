# M12-D — Advanced Repository and Website Intelligence

**Status:** Implemented foundation; limited-scope closure is **GO** for merge only under the restrictions below. Deterministic acceptance and focused tests are recorded below. Owner-authorized real website acceptance has **not** been run. No live website was opened, no inference was started, and no M12-E work was started.

## Confirmed scope and implementation

### Repository intelligence

`jarvis_core/repository_intelligence.py` composes the existing `DeveloperRepositoryService`; it does not create a second repository index or execute repository content. The read-only report is bound to the registered repository's current indexed commit and includes:

- Indexed file/language counts and top-level component groupings.
- Dependencies declared by allowlisted manifest files, observed import metadata, and framework candidates.
- Indexed symbols and static API/route candidates.
- The existing bounded cross-file graph.
- Evidence references with commit, path, SHA-256, and line ranges where available.
- Explicit facts, inferences, truncation state, and parser/heuristic limitations.

The indexer now admits a conservative set of named dependency manifests (`requirements.txt`, `pyproject.toml`, `Pipfile`, `package.json`, `Cargo.toml`, `go.mod`, `pom.xml`, `build.gradle`, and `pubspec.yaml`). Content remains inert and is subject to the existing size, path, and secret filters. Declared dependencies are not claims that packages are installed, resolved, or safe.

### Authorized website intelligence

`jarvis_core/website_intelligence.py` separates snapshot parsing from network acquisition. The authenticated API requires an explicitly registered per-workspace/principal origin and an explicit confirmation for each live crawl. A crawl:

- Accepts HTTPS on port 443 only; rejects credentials, query strings, fragments, malformed hosts, and non-public IP literals. Navigation query values are not recorded and query-bearing links are not fetched.
- Resolves DNS once per request, rejects any mixed/private answer, connects to a validated pinned address, verifies TLS against the original hostname, disables proxy use by using a direct socket, and never follows redirects.
- Rechecks current workspace READ permission and the exact approved origin before each page or stylesheet request.
- Follows only same-origin links; caps navigation at 10 pages, HTML at 1 MB/page, CSS at 512 KB/resource, 4 stylesheet links/page, 12 stylesheets/crawl, 10 seconds/request, and 60 seconds/crawl.
- Sends no cookies, credentials, or authorization headers and executes no JavaScript.

**Limited-scope use restriction:** Live website crawling is available only through the existing loopback authenticated API. The user must register the exact origin under their workspace/principal with `MANAGE_SOURCES`, then separately confirm each crawl. The target and READ permission are rechecked for every page and stylesheet. This is restricted to explicitly authorized local-owner use; it is not approved for remote clients, unattended/background crawling, or production exposure. A slow system DNS resolver can exceed the fetch/crawl deadlines and occupy a local request thread.

Static evidence includes headings, landmarks, forms/controls, same/cross-origin navigation, DOM layout counts, CSS grid/flex/width/media hints, colors, font families, visible-text requirement candidates, and HTML/CSS digests. Candidate requirements are low-confidence and require human confirmation. Script-like or prompt-injection text is data only and is never run or passed to a model. Static snapshots do not establish runtime behavior, authentication flows, responsive appearance, or visual fidelity.

### Reusable engineering skills

Schema v23 stores per-workspace/principal versioned Markdown skill revisions with a content digest, provenance metadata, `pending` / `approved` / `revoked` state, and exact-digest approval. READ governs inspection; WRITE governs creation, approval, and revocation. Content digests are checked again when approving and retrieving. Limits are 200 skill revisions, 100 reports, and 100 active website origins per scope; authorized writers may delete reports to recover quota. Approved records remain explicitly untrusted reference material: no script/binary fields exist, records are not automatically installed, injected into prompts, or executed, and approval grants no tool capability.

### Visual verification

`jarvis_core/visual_verification.py` compares explicitly approved, caller-supplied PNG screenshot pairs without storing image bytes. It supports bounded 8-bit RGB/RGBA, non-interlaced PNGs, enforces CRC and decompression bounds, and reports deterministic per-channel pixel deltas, changed ratio, bounds, image digests, and opaque evidence labels (not filesystem paths or URLs). HTTP input is limited to 5 MiB per image. Reports are capped at 100 per scope and can be deleted by the authorized writer. It does not capture screenshots, perform OCR, or judge semantic visual quality.

### M12-A / M12-C / dashboard integration

- M12-D reports can be linked to an authorized M12-A project; reports are listed through the same workspace/principal permission boundary.
- When a project-bound M12-C plan is prepared, the coordinator binds the ID and digest of the latest M12-D repository report only when project, repository, and exact base commit all match. This is plan provenance, not new execution authority; report contents are not added to model prompts.
- The existing dashboard adds a minimal repository-analysis action and approved-skill listing. It automatically links an analysis to a project already associated with the selected repository. No frontend redesign or manual ID entry was added.
- M09 production execution remains HTTP 423; M11-A diagnosis remains HTTP 503; M12-B live external delegation remains default-off; GitHub remains read-only.

## Acceptance and evidence

The PowerShell runner has independent deterministic and real modes:

```powershell
.\scripts\run_m12d_acceptance.ps1
```

Deterministic mode creates isolated temporary database/repository fixtures, tests workspace and principal isolation, restart persistence, website policy/extraction, skill review, visual comparison, authenticated HTTP, and M12-C binding. Temporary fixtures are cleaned automatically; timestamped sanitized result/log files are stored under ignored `eval/.m12d-acceptance/`. Sealed `eval/holdouts/` and M11 `eval/skills/` are not accessed by the M12-D runner. The M12-C regression checks committed verification-fixture digests but does not pass those fixtures to a model.

Real mode is separate and prompts for the exact authorization phrase and exact HTTPS URL:

```powershell
.\scripts\run_m12d_acceptance.ps1 -Mode real
```

It creates a temporary synthetic database/principal, registers only the URL origin entered by the owner, fetches up to three same-origin pages under the SSRF and resource limits, records a sanitized report/evidence summary, and removes the temporary database. It does **not** start local inference, run browser automation, use external agents, or change the existing execution/GitHub gates. Only run it for a target you own or are explicitly authorized to test.

**Observed deterministic result:** 27 tests run, 27 passed, 0 failures/errors/skips on 2026-12-06. Evidence: generated `eval/.m12d-acceptance/deterministic-20261206-185929.json` and its adjacent log. The closure review found and fixed a visual-difference coordinate calculation defect; the added regression test is included in this run. An earlier run exposed an M09 closed-schema mismatch for M12-D plan provenance; the metadata shape was tightened and the final run passed.

## Security review and limitations

- DNS answers are pinned to a validated public address for the TLS connection, avoiding a second resolver lookup at connect time. Redirects, private/link-local destinations, cross-origin navigation, non-HTTPS, non-443 ports, and proxy use are denied.
- Parsing and reports are bounded and read-only. Repository text, HTML/CSS, skill content, and screenshots remain untrusted. No inference or delegated analysis was required by deterministic acceptance.
- **Outstanding gates:** synchronous system DNS resolution is not interrupted by the Python fetch/crawl deadlines; a slow resolver can occupy a local authenticated request thread. Owner-authorized real website acceptance and independent transport security review remain pending. No independent security certification is claimed.
- Repository parser coverage is deliberately partial; dynamic dispatch, framework semantics, and runtime API behavior are not resolved.
- Website CSS evidence excludes cross-origin stylesheets; pages requiring them may have incomplete style findings. Static layout hints cannot replace browser rendering.
- Visual comparison is pixelwise only and supports a limited PNG subset.
- Real website acceptance, live local-model analysis, and production activation were not run or authorized here.
- No new package or runtime dependency was introduced.

## Limited-scope closure

**Decision:** GO for a limited-scope merge of the local-first implementation only. Live crawling remains restricted to explicitly authorized use from a paired local session, with principal/workspace-scoped origin registration and separate per-crawl confirmation. Do not expose the endpoint remotely or add unattended crawling.

This closure does not clear the DNS availability risk, owner real website acceptance, or independent transport security review. These remain outstanding gates before broader exposure or production-readiness claims. Existing M09, M11-A, M12-B, and GitHub restrictions remain unchanged; M12-E is not started.

## Verification record

Commands run on this branch:

- `pwsh -NoProfile -File scripts/run_m12d_acceptance.ps1 -Mode deterministic` — 2026-12-05 implementation run 26/26 passed.
- `pwsh -NoProfile -File scripts/run_m12d_acceptance.ps1 -Mode deterministic` — 2026-12-06 closure recheck 27/27 passed, including the RGBA difference-bounds regression test.
- Focused M12-A/B, Developer Intelligence, Engineering Jobs, and M12-D suites — see final verification summary in the security review.
- `python -m unittest discover -s tests -v` — attempted, but the command timed out after 900 seconds during task-control-center tests; no full-suite completion/count is claimed.
- `node --test tests/*.test.mjs` — 32/32 passed; `node --check prototypes/m03_b1/app.js` passed.
- `python -m py_compile ...` — passed for M12-D and affected Python modules.
- `git diff --check` — passed, with expected Git line-ending warnings.

These are implementation checks, not owner real acceptance, independent security certification, or production readiness.
