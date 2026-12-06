# M12-D Advanced Repository and Website Intelligence Implementation Plan

> **Execution:** Native implementation in this session, as explicitly requested by the owner.

**Goal:** Add bounded repository and authorized website analysis, a durable permission-controlled skill registry, evidence-linked visual verification, and minimal integration with M12-A/C.

**Architecture:** Reuse `DeveloperRepositoryService` and authenticated workspace/session enforcement. Add additive SQLite state for project-scoped analysis evidence, reusable skills, and visual comparison reports; keep website transport, parsing, and screenshot comparison bounded and independently testable. The UI remains a small entry point, not the M13 redesign.

**Tech Stack:** Python standard library, existing SQLite migrations and loopback HTTP service, PowerShell acceptance runner, existing dashboard JavaScript.

**Spec:** M12-D owner request; [M12-A](../../M12A_PROJECT_INTELLIGENCE.md), [M12-B](../../M12B_EXTERNAL_AGENT_INTEGRATION.md), [M12-C](../../M12C_AUTONOMOUS_ENGINEERING.md), [Architecture](../../ARCHITECTURE.md), [Roadmap](../../ROADMAP.md), [Decisions](../../DECISIONS.md).

## Global Constraints

- Preserve local-first operation, zero new required packages, M09 execution HTTP 423, M11-A diagnosis HTTP 503, M12-B live delegation default-off, and production GitHub read-only.
- No live inference, live target browsing, external delegation, or protected-fixture access during implementation.
- Imported code, repository content, website content, screenshots, skills, and model output are untrusted; analysis never executes instructions.
- Website requests require explicit authorization, HTTPS, public-address validation, no redirects, bounded hops/bytes/time, and injection-resistant extraction.
- Every fact/inference and derived report binds to source evidence and an exact snapshot digest.
- Deterministic acceptance fixtures are isolated; real acceptance requires an explicit owner-run command and separate authorization.

## Review Focus

- Workspace/principal mismatch or revoked permission: reject without revealing another scope's records.
- Website URL aliases, DNS rebinding, redirects, credentials, and private/loopback addresses: reject before fetching.
- Hostile HTML/CSS instructions and oversized/deep documents: preserve as untrusted evidence; bound and sanitize extraction.
- Stale repository/index or screenshot inputs: bind evidence to immutable digests and report mismatch.
- Restart and partially completed acceptance: recover/quarantine safely and clean only resources owned by the runner.

## Implementation slices

1. Inspect existing repository, project, migration, HTTP, and dashboard contracts; add M12-D tests at their authenticated service seams.
2. Add evidence-grounded repository architecture/framework/dependency/API analysis over the existing commit-pinned index.
3. Add authorized website snapshot acquisition/extraction with strict SSRF and navigation policy; deterministic fixtures use an offline transport.
4. Add persistent versioned skill registry with provenance, digest-bound review, scope permissions, and inert Markdown-only records.
5. Add deterministic screenshot comparison and evidence-linked visual reports; support only documented bounded image inputs.
6. Add minimal authenticated dashboard/API entry points and M12-A/C bindings without changing existing execution authority.
7. Add deterministic/real acceptance modes, isolated fixture setup, diagnostics, recovery, and owned-resource cleanup; protect verifier fixtures from model context.
8. Update milestone docs/architecture/decisions/roadmap; run focused regressions, deterministic acceptance, security diff review, then commit and push.

## Explicitly deferred

Owner-approved real acceptance, browsing live targets, local-model inference, activation of production execution, production GitHub writes, full M13 UI redesign, and M12-E.
