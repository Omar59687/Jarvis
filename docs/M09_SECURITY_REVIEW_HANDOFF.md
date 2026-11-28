# M09 — Independent Security Review Handoff

**Status:** Ready for external/independent human security review. **Not self-certified.** Per the project owner's approved acceptance revision (2026-11-28), merging the disabled implementation to `main` is permitted (**Merge: GO**, subject to CI and final owner approval), while **production execution activation remains NO-GO** (`engineering_execution_enabled=False`, HTTP `423 real_execution_disabled`). Independent human security review is deferred as a merge prerequisite and remains **mandatory** before production execution can be activated. No later milestone may bypass these activation requirements without explicit approval and appropriate security evidence.

## 1. Scope and Implementation Map

| Component | File | Security Responsibility |
|---|---|---|
| Local model engineering adapter | [jarvis_core/python_engineering.py](../jarvis_core/python_engineering.py) | Strict allowlisted models (`qwen3.5-4b`, optional `bonsai-27b`), strict JSON schema validation, duplicate-key/extra-field rejection, commit-pinned source hash verification; zero command or filesystem authority. |
| Execution runtime & supervisor | [jarvis_core/engineering_runtime.py](../jarvis_core/engineering_runtime.py) | Fixed command IDs (`python_compile`, `python_unittest`) with strict argument regexes, bounded `ResourceLimits`, one-use snapshot/manifest-bound `ExecutionAuthorization`, SQLite `AuthorizationReplayStore`, bounded repair loop, hostile artifact validation. |
| Restricted Docker backend | [jarvis_core/docker_execution.py](../jarvis_core/docker_execution.py) | Digest-pinned `python:3.12-slim` (`sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b`), `--network=none`, `--read-only`, `--cap-drop=ALL`, `--security-opt=no-new-privileges`, UID/GID `65532`, no bind mounts/socket, bounded tmpfs/CPU/memory/PIDs, archive-streamed artifact export without host extraction, 10s verified container removal on cancel, quarantine on cleanup failure. |
| Durable jobs & worker manager | [jarvis_core/engineering_jobs.py](../jarvis_core/engineering_jobs.py) | SQLite schema v19 transactional job/event/artifact persistence, human-bound one-use approval (no broad `EXECUTE_VERIFICATION` grant), worker-generation fencing, background permission/expiration watcher, restart quarantine (never auto-resumes), bounded async `EngineeringJobWorkerManager` behind default-off gate. |
| Authenticated HTTP & dashboard | [prototypes/m03_b1/service.py](../prototypes/m03_b1/service.py), [prototypes/m03_b1/app.js](../prototypes/m03_b1/app.js), [prototypes/m03_b1/index.html](../prototypes/m03_b1/index.html) | Strict numeric-loopback Host check, session cookie + Origin + CSRF + workspace write checks, bilingual EN/AR review/approval/cancellation/patch-export UI, hard default-off `/execute` gate (`423`). |
| Live acceptance harnesses | [eval/run_m09_live_docker_repair_acceptance.py](../eval/run_m09_live_docker_repair_acceptance.py), [eval/run_m09_live_authenticated_workflow_acceptance.py](../eval/run_m09_live_authenticated_workflow_acceptance.py) | Synthetic-only live Qwen 3.5 4B planning, Docker test failure, analysis, bounded repair, rerun, and authenticated patch-only export verification. |

## 2. Threat Model and Trust Boundaries

- **Untrusted inputs:** Repository files, Git metadata, test stdout/stderr, local model outputs, and container-exported archives are treated as untrusted data.
- **Trusted host service:** Loopback-only HTTP server and SQLite database enforce principal identity, workspace/repository permissions, commit freshness, one-use human approval, worker-generation fencing, and artifact validation. UI controls and model prompts are never treated as access controls.
- **Containment boundary under review:** Untrusted Python code and tests execute inside a restricted Linux container managed by Docker Desktop's WSL2 backend on Windows 11 Home. The canonical repository checkout is never mounted into the container and never modified automatically; only validated regular-file patches are exported back for human review.

## 3. Recorded Acceptance Evidence (2026-11-28)

- **Docker containment & cancellation:** Repeated cancellation acceptance passed 3/3 runs (2 cases/run; live descendant PID verified before cancellation, container absence verified within 10s, zero remaining `jarvis-m09-*` containers) — `C:\Temp\jarvis-m09-cancellation-repeat.log`. Cleanup-failure quarantine verified in [tests/test_docker_execution.py](../tests/test_docker_execution.py).
- **Live Qwen 3.5 4B authenticated workflow:** Passed (`exit_code: 0`) — authenticated HTTP plan (`qwen3.5-4b`, 3 steps) -> human approval -> product `POST /execute` rejected with `423 real_execution_disabled` -> opt-in Docker execution `[1, 0]` (fail -> Qwen analysis/repair -> pass) -> `cleanup_state: "clean"` -> authenticated `GET /artifacts` returned validated `src/summary.py` -> canonical repo untouched -> no broad execution grant — `C:\Temp\jarvis-m09-live-auth-workflow-20261128.log`.
- **Authenticated browser acceptance (EN/AR):** Verified pairing, workspace/repo selection, seeded completed patch review & export control, commit-pinned planning, Arabic RTL preservation, explicit approval, disabled execution button, and cancellation against `127.0.0.1:62505` (with `localhost` rejected HTTP 421).
- **Regression suites:**
  - Node (`node --test tests/*.test.mjs`): **28/28 passed**.
  - Targeted Python M09/developer/Docker suites: **64 run, 62 passed, 2 skipped, 0 failures** (`C:\Temp\jarvis-m09-targeted-suite.log`), plus updated job/HTTP/worker-manager tests.
  - Full Python regression on `c14d84c` (`python -m unittest discover -s tests -v`, Conda `jarvis-ai`, Python 3.12.16): **504 run, 494 passed, 10 skipped, 0 failures, 0 errors** in 287.182s (runner exit code `0`; `C:\Temp\jarvis-m09-security-review-regression-20261128.log`, `.exit.json`; zero remaining `jarvis-m09-*` containers). Skips remain platform/privilege dependent (Windows symlink privilege `WinError 1314`, POSIX race check, non-Windows host check).

## 4. Unresolved Security Questions for Independent Reviewer

1. **Docker Desktop / WSL2 host boundary on Windows 11 Home:** Is Docker Desktop (WSL2 Linux VM) an acceptable adversarial-code containment boundary on Windows 11 Home given prior contradictory host virtualization diagnostics (`HypervisorPresent=True` vs. SLAT/VM monitor extension query) and shared Docker Desktop daemon access on the host?
2. **Daemon and host credential exposure:** Does the Windows user running Jarvis have access to the Docker named pipe (`//./pipe/docker_engine`), and what residual risk exists if the container runtime or WSL2 kernel has an escape on a single-user workstation?
3. **Resource enforcement under adversarial workloads:** Are the configured Docker cgroup/tmpfs/PIDs/wall-time limits sufficient against fork bombs, memory spikes, or disk/tmpfs exhaustion on a 16 GiB RAM host where Windows reported low free memory after Docker Desktop startup?
4. **Image supply chain and digest maintenance:** What review and update cadence is required for the pinned `python:3.12-slim` digest (`sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b`) and its transitive Debian/Python packages?
5. **Production worker-manager activation policy:** Before exposing any opt-in configuration to enable `EngineeringJobWorkerManager` in production, what additional operator confirmation, audit logging, or quarantine-clearance workflow is required?
