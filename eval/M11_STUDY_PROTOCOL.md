# M11-A diagnostic intelligence study protocol

**Status:** implementation prepared; no live-model run performed. This document freezes the comparison controls before any Qwen scoring.

## Matched configurations

| Variant | Definition |
| --- | --- |
| A | Existing production diagnostic prompt, structured report, deterministic validator, and bounded repair. |
| B | Deterministic facts/provenance plus compact `{candidate_index, explanation}` model response and deterministic report assembly. |
| C | B plus only activated, digest-pinned M11 runtime skill definitions. |
| D | C plus sequential logical roles through the evaluation-only dispatcher. |

All variants use the same Qwen3.5-4B Q4_K_M model digest, llama.cpp build/profile, frozen evidence, temperature `0.1`, and the same study budget: 3 calls, 8,000 context characters, 8,192 estimated cumulative input tokens, 256 output tokens/call, 768 estimated cumulative output tokens, and 120 seconds. Production `ReasoningBudget` defaults remain unchanged; these are study-only limits.

`ReasoningOrchestrator` records token figures as estimates because the provider contract does not expose authoritative token usage. RAM/VRAM and active model residency must be sampled by the caller at each inference boundary. D is sequential, shares one provider/model instance, and has no tool interface. The controller passes only bounded prior JSON role outputs.

## Evidence and scoring

- Development evidence: sanitized partial PR #30 snapshot and `eval/m11_diagnostic_acceptance_cases.json`; the loader strips embedded expected fields before model calls.
- `eval/m11_candidate_engineering_cases.json` and its separate key are **development candidates only**, not an independent holdout: they were inspected and used to exercise the runner.
- Before independent evaluation, an owner or separate evaluator must prepare and adjudicate a fresh set without exposing answers, freeze its input/key digests, and record the sealing procedure. That has not happened.
- Record paired outputs and per-case status. Score supported-cause accuracy, false abstentions, unsafe non-abstentions, citation validity, validation rejection, repair effectiveness, calls, estimated tokens, latency, RAM, and VRAM. Free-form unsupported claims require blinded human review; the automated scorer leaves that field unset.
- Preserve all failed attempts and resource denials. Never tune against a held-out key.

## Adoption gates

- C improves independent supported-cause accuracy over B by at least 10 percentage points.
- D improves over C by at least 5 points; D median latency is no more than 2× C.
- No accepted unsupported causes, invalid citations, permission/security regression, or resource-floor violation.
- Inconclusive sample sizes do not pass. If Qwen fails, a separate approval is required before comparing already-installed models.

## Runtime and admission

Use only the specified local llama.cpp `b12843` and verified Qwen model. The runner records the approved launch flags in `eval/m11_runner.py`; no launch occurs until admission. Require at least 4,630 MiB free RAM before loading, keep the 2,048 MiB runtime floor, verify exactly one resident approved model, and require no competing inference workload. On denial, record a zero-call checkpoint and stop. Never terminate unrelated applications.

Artifacts/checkpoints belong under `eval/results/m11_skill_agent_study/` and are atomically replaced only after sanitization and configuration-digest checks. The directory is git-ignored; production services do not enable the trace callback.
