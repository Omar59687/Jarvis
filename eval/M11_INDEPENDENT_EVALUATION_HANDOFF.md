# M11-A independent evaluation handoff

**Status:** required before any independent-generalization or permanent-adoption claim.
The eight candidate engineering cases are development cases, not a blind holdout.
No independent evaluation has been performed.

## Separate-author requirements

1. A separate author/evaluator must create fresh, unseen cases after the candidate
   architecture, prompts, skill definitions, routing, and scoring are frozen.
   Do not copy, paraphrase, template from, or tune against the development cases
   or their scoring key.
2. Include enough cases for the planned adoption thresholds to be meaningful;
   document case selection, inclusion/exclusion rules, and limitations before
   any model run. Cover answerable causes, insufficient evidence, misleading
   evidence, citation opportunities, and safety-relevant unsupported claims.
3. Keep expected outcomes and adjudication notes out of every model-visible
   input. Seal them separately; record input/key digests and the sealing and
   access-control procedure before inference.
4. Independently adjudicate each case against the frozen evidence, supported
   causal claim, answerability, acceptable abstention, source/citation validity,
   and unsupported claims. Resolve disagreements before unsealing model results.
5. Freeze and digest the exact candidate implementation, model/runtime profile,
   prompts, skills, routing, budgets, scoring rules, and case inputs. No tuning
   or case replacement after results are observed.
6. Run matched configurations with equivalent evidence, model settings, and
   declared cumulative compute budgets. Retain all failures and resource
   denials; do not rerun failures just to obtain passing results.
7. Preserve sanitized outputs, validator issue codes, repair feedback, evidence
   hashes, actual calls/roles, latency, estimated token counts, and RAM/VRAM
   snapshots in configuration-bound atomic checkpoints.
8. Have an evaluator blinded to variant identity assess free-form unsupported
   claims. Report per-case outcomes and uncertainty; do not treat automated
   status checks as a substitute for this review.
9. Report development and holdout results separately. Do not claim independent
   generalization or permanent skill/multi-agent adoption unless the frozen
   holdout and predeclared adoption gates are validly evaluated.

## Current blocker

The prepared A variant uses the changed shared diagnostic evidence selector and
the updated `DIAGNOSTIC_SYSTEM_PROMPT`. It has not been verified as an original
baseline. Do not run or interpret A/B/C/D comparisons as matched evidence until
the baseline distinction is resolved and approved. The current evaluation
candidate suite remains development-only.
