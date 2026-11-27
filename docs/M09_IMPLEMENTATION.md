# M09 — Independent Python Software Engineering

**Status: NO-GO for independent execution and merge.** The branch retains its
bounded local model adapter for engineering plans and code proposals, and now
adds fail-closed supervisor contracts, deterministic fake execution, fixed
Python command identifiers, execution-plan authorization binding, and hostile
artifact-record validation. No process is launched, no artifact is imported,
and real execution remains disabled. The required isolation acceptance has not
passed on this host.

## Baseline and environment

- M08-E PR #28 is merged; its accepted commit is `bc213d8ee9975fd0dc17b27b7d1ffe08dfed7b67`.
- Merge commit: `f076f275e29470c5905204547bdd1d7e29f12c23`.
- Required Python and Node GitHub Actions jobs passed on Ubuntu and Windows.
- `origin/main` is the squash merge; a tree comparison confirmed it exactly
  matches the accepted M08-E tree.
- Development branch: `feature/m09-python-engineering`, created from the
  merged `origin/main` in the permanent repository directory.
- Conda `jarvis-ai`: Python 3.12.16.
- Actual host reported Microsoft Windows 11 Home, build 26300, 64-bit.
- Follow-up read-only diagnostics on 2026-11-27: WSL 3.0.5.0 and WSL kernel
  6.1.8.58.1; installed Ubuntu, docker-desktop, and Ubuntu-Old distributions,
  all stopped and WSL version 2. Docker CLI 29.9.3 exists with `desktop-linux`
  context, but its Linux engine named pipe is absent. No images were listed.
  WslService and HNS were running; vmcompute was stopped. Firmware
  virtualization was reported enabled and HypervisorPresent true, but the
  processor query reported SLAT and VM monitor extensions false. The
  contradictory signals require investigation and do not establish a usable
  guest boundary. No `vmrun`, `VBoxManage`, QEMU, or Hyper-V `Get-VM` was
  available. RAM: 15.31 GiB total, 2.31 GiB free. C: 951.46 GiB total,
  620.32 GiB free.
- `Get-WindowsOptionalFeature -Online -FeatureName Containers-DisposableClientVM`
  could not inspect feature state because the command requires elevation.
  No elevation, feature enablement, reboot, hypervisor installation, or system
  security change was attempted. Windows Sandbox does not support Home edition.
- Virtualization state, effective Sandbox configuration, filesystem/network
  isolation, host credential exclusion, resource enforcement, process-tree
  containment, and cleanup therefore remain **unverified**.

## Implemented in this branch

`jarvis_core/python_engineering.py` adds `LocalPythonEngineeringAdapter` on the
existing `ModelProvider` and `AgentAdapter` contracts. Qwen 3.5 4B is the
default; Bonsai 27B is an explicit optional alternative. Its fixed structured
operations produce bounded plans, proposed source changes, and failure
analysis. JSON must match exact schemas; duplicate keys, extra authority-like
fields, malformed output, oversized input/output, unapproved model names,
stale evidence hashes, and changes outside the supplied indexed paths are
rejected. Repository source and test output are sent as untrusted data to an
explicit local loopback model endpoint. The adapter cannot run commands,
approve itself, change policy, or write files. `CodingTaskService` remains the
host-side validator for proposal paths, file/diff limits, capabilities, and
commit freshness.

The M09 live acceptance runner uses only synthetic source and tests. Qwen
produced a bounded three-step plan and two evidence-bound changes (`src/summary.py`
and `tests/test_summary.py`); syntax parsing passed. It did **not** execute the
generated code or run the tests. This is live planning and code-proposal
evidence, not completion of the independent debugging/repair workflow.

The following capabilities are still **not implemented**: one execution
authorization binding a plan and command/resource policy; a task stateful
iterative repair supervisor; a disposable writable OS-isolated source copy;
fixed command launch; enforced resource limits; process-tree cancellation;
permission-revocation termination; hostile artifact import; cleanup
quarantine; authenticated browser UX for engineering tasks. Existing coding
task proposal/review records and `ApprovedFileChangeService` are not substitutes
for those capabilities. Existing M08 mission execution remains simulation-only.

## Isolation decision and results

**Decision: execution disabled.** Windows 11 Home is not a supported Windows
Sandbox edition. The feature probe required elevation and could not establish
Sandbox availability. No actual boundary was available to test. No subprocess,
venv, temporary directory, or mocked assessment is treated as containment.

None of the mandatory execution invariants have passed on this host: checkout
separation; user-profile and credential denial; filesystem and reparse-point
escape resistance; network and host-loopback denial; Git configuration/hook
containment; CPU, memory, disk, process, time, and output enforcement; complete
descendant termination; or safe artifact export/import. Mocked/fake tests do
not satisfy these requirements. Real code/test execution and automatic repair
must remain disabled until a supported Windows host is independently tested
and the existing P4/M06-B security gates are satisfied.

## Acceptance evidence

## Follow-up implementation (2026-11-27)

`jarvis_core/engineering_runtime.py` defines a provider-independent
`ExecutionBackend` protocol, fixed `python_compile` and `python_unittest`
identifiers with strict arguments, bounded resource-limit values, one-use
task/workspace/repository/base/manifest-bound authorization records, a bounded
supervisor shell, a deterministic `FakeExecutionBackend`, Docker configuration
that fails closed, and validation for exported regular-file records. The
supervisor checks the supplied permission callback before every command, and
cancellation is checked before backend calls. Simulated results are explicitly
marked `simulated=True`.

Authorization replay tracking currently lives in the supervisor process and is
not durable across process restart; this is contract/testing scaffolding, not
release-grade authorization persistence.

These contracts do not satisfy P4 Gate 1 acceptance yet. The current task
capability policy intentionally cannot grant process execution, so authorization
rejects current task manifests. `confirmed=True` is only a trusted-service
contract; it is not a human-authenticated UI decision. The Docker backend does
not build or run a container; it fails closed even if its acceptance flag is
set. No claims are made for non-root UID, dropped capabilities,
no-new-privileges, network/loopback isolation, mount exclusion, read-only root,
cgroups/quotas, output streaming limits, process-tree kill, or container
cleanup. Resource values are validated but not enforced by the fake backend.
Artifacts are validated as records only; archive parsing, trusted snapshot
revalidation, patch conversion/import, secret scanning, quarantine/rollback,
and approved-file-change integration remain open. The repair bound and
failure-analysis contract exist, but proposal regeneration, review and repeated
execute/repair are not wired. No authenticated engineering API/UI was added;
existing authenticated task review remains proposal review only.

### Isolation recommendation and gate

**Proposed:** use a maintained Linux VM managed by Docker Desktop's WSL2 backend,
with a digest-pinned minimal image and containers configured without network,
bind mounts, Docker socket, added capabilities, or privilege escalation. Use a
read-only root and explicitly bounded temporary/workspace storage and resource
limits. Keep Docker and its supervisor outside the model-controlled execution
environment. WSL2 alone is not an adversarial-code boundary. Docker Desktop's
daemon was unavailable in this diagnostic; no image exists locally, and no
restricted profile has been implemented or containment-tested. Windows 11 Home
cannot use the unsupported Sandbox route; current free RAM is low and the
virtualization capability signals conflict. Do not install/configure, start
Docker, enable features, or download images without separate approval. A
managed Linux VM may provide a stronger boundary if independently administered
and observed; none was identified by local tool checks.

| Required property | Actual result |
|---|---|
| Host checkout/profile/credentials/socket denied | Not tested; engine unavailable |
| Network and host loopback denied | Not tested |
| Non-root, dropped capabilities, no privilege escalation | Not tested |
| Read-only root and bounded writable storage | Not configured or tested |
| CPU/memory/process/disk/time/output quotas | Schema only; no enforcement |
| Reliable cancellation/process-tree termination | Fake pre-call check only |
| Safe artifact import and cleanup quarantine | Record validation only; no import |

Next platform work is to investigate the contradictory virtualization
diagnostics, select and configure a disposable Linux execution host, pin and
review its runtime and image, and independently test every P4 invariant.
Installation, feature enablement, service startup, image download, reboot, and
security-setting changes were not performed.

### Authorized Docker acceptance setup (2026-11-27)

Per the user's explicit approval, the existing Docker Desktop 4.99.0 Linux
engine 29.9.3 was started using its WSL2 backend. Docker reports 16 host CPUs
and an 8 GiB Linux VM; an in-VM `free` probe showed 6.5 GiB free / 6.6 GiB
available. Windows reported only 0.13 GiB free after startup. `docker ps`
showed no running containers, and no unrelated containers were stopped. The
existing WSL `docker-desktop` distribution is now running; Ubuntu distributions
remain stopped. The official `python:3.12-slim` image was pulled and resolved
to `python@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b`.
It must be referenced by that digest for acceptance. See
[OPEN_SOURCE_STACK](OPEN_SOURCE_STACK.md) for source, licensing caveat, and
adoption status. No global Docker or WSL resource settings changed.

- Focused deterministic adapter suite: **8/8 passed**, included in the
  recovery full-suite run (local synthetic inputs; no repository execution).
- Qwen 3.5 4B live synthetic plan and code proposal: **PASSED** per the
  previous session's recorded result: 3 plan steps, 2 changed-file proposals,
  syntax parsing passed. The runner and this status report are present, but no
  standalone result log was recovered. Generated code and tests were not run.
- Bonsai 27B: **BLOCKED** during live plan/proposal acceptance with a bounded
  model-contract/provider failure. It is not counted as a coding success or
  fallback.
- Windows isolation: **NOT READY / UNVERIFIED** as described above.
- Recovery full Python regression: **469 passed, 10 skipped, 0 failures**;
  479 tests in 316.281 seconds using Conda `jarvis-ai`, Python 3.12.16, on
  Windows 11 Home build 26300. Skips were platform/permission-dependent,
  including symlink checks unavailable without the required privilege and a
  POSIX-only race check. Full output is outside the repository at
  `C:\Temp\jarvis-m09-python-regression-20261127.log`.
- New targeted suite `python -m unittest tests.test_engineering_runtime
  tests.test_python_engineering -v`: **13 passed**; all execution tests used a
  deterministic fake backend and synthetic source.
- Final full Python regression after the last runtime change:
  `python -m unittest discover -s tests -v`: **484 run, 474 passed, 10 skipped,
  0 failures** (268.667 seconds). Skips were platform/permission dependent.
- Full Node regression: `node --test tests/*.test.mjs`: **28/28 passed**.
- Full Node regression: **28/28 passed** per the previous session report.
  This branch changes no Node implementation or Node tests; no standalone log
  was recovered, so the result was not rerun.
- No dependency, runtime, Windows feature, or system security setting added.
- No user database opened or migrated; acceptance uses synthetic data.

## Architecture decisions

1. Reuse `DeveloperRepositoryService` commit-pinned indexed evidence and
   `CodingTaskService`/`CodingCapabilityPolicy` proposal validation rather than
   adding another repository or approval authority.
2. Reuse `ModelProvider` and the existing numeric-loopback LM Studio/Bionic
   adapter; do not add model runtimes or route to a remote provider.
3. Model output remains a proposal only. It cannot create execution policy,
   choose arbitrary commands, write to the host, or claim tests passed.
4. Keep the M08 mission simulator unchanged. Keep M06-B `execution_enabled`
   false and do not grant worktree mutation or verification capabilities.
5. Do not add a partially functional UI or pretend task authorization equals
   OS isolation. Add the authenticated engineering UX with the runnable
   end-to-end workflow once the isolation gate can pass.

## Remaining gate for M09

M09 cannot be marked complete or enabled until a supported Windows host and
independent review demonstrate the P4/M06-B boundary end to end. Then the
integrated implementation must add task-bound authorization, supervised
isolated edits and fixed Python/test commands, bounded automatic repair,
resource and process-tree controls, revocation/cancellation, hostile artifact
validation/import, rollback/quarantine, and authenticated English/Arabic task
review. Acceptance must include actual live local coding and a test-failure
repair on synthetic repositories, separate from proposal-only success.

It must also show exact diffs and verification evidence; leave the canonical
checkout unchanged; reject malicious instructions, stale/replayed authority,
path escapes, quota excess, cancellation and cleanup faults; run full Python and
Node regressions; and retain no push, PR, merge, deployment, or automatic
canonical-repository writes.
