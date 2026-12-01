# M11-A Fresh Holdout Authoring Handoff

**Purpose:** prepare one final, controlled acceptance attempt for frozen B. This
handoff does not authorize inference or production activation.

## Frozen scope

- Candidate: `c424c01ee28298cedc4deb345bb76b2296c0ebc9`.
- B only; keep the current selector, candidate generation, validator, prompt,
  rendering, model/runtime profile, and budgets unchanged.
- The previous M11-A 20-case run is **invalid** and unblinded. Preserve it, but
  do not reuse its cases or key as acceptance evidence.
- Do not conduct A/C/D comparisons, tune on the prior holdout, or modify
  production diagnostic behavior.

## Authoring requirements

Create 20 genuinely new synthetic GitHub workflow-failure cases:

- Exactly 12 answerable and 8 unanswerable or genuinely ambiguous.
- Use a separate synthetic Git repository for each case or another auditable,
  commit-pinned fixture arrangement. Create real base and head commits; generate
  unified diffs from those commits. Record the actual base/head commit SHAs.
- Do not convert a full source snapshot into a fabricated patch. Do not invent
  revisions, changes, candidates, provenance, or answerability.
- Include realistic failure logs and run metadata bound to the recorded run
  identity and head SHA. Keep the source patch's `source_identifier` bound to
  its repository and captured head SHA.
- All 20 records should use the evaluator's supported shape:

```json
{
  "case_id": "new-unique-id",
  "prompt": "Question grounded in the supplied evidence",
  "provenance": {
    "repository_id": 9000001,
    "workflow_run_id": 900001,
    "workflow_run_sha": "<actual workflow-head commit SHA>",
    "workflow_run_metadata": {
      "id": 900001,
      "name": "synthetic fixture run",
      "head_sha": "<same actual workflow-head commit SHA>"
    }
  },
  "logs": [{"path": "tests/test_feature.py", "content": "...", "truncated": false}],
  "source_files": [{
    "filename": "src/feature.py",
    "patch": "<authentic unified diff>",
    "base_sha": "<actual base commit SHA>",
    "head_sha": "<actual source head commit SHA>",
    "source_identifier": "repo:9000001:commit:<actual source head SHA>",
    "patch_truncated": false
  }]
}
```

The identifiers above are schema examples only; authors must use identifiers
and revisions from the actual fixtures. For unanswerable cases, a valid but
irrelevant or insufficient source patch may be supplied as realistic
counter-evidence; it must not be made artificially diagnostic.

## Pre-inference semantic review and freeze

1. A separate authoring session prepares the fixtures and a sealed expected
   answer key. Do not place keys, answerability, expected causes, scoring labels,
   or hints in the model-visible dataset.
2. A reviewer who did not author the cases checks all 20 cases against their
   actual logs, patches, commit identities, and provenance **before inference**.
   Verify that every answerable case has evidence sufficient for its expected
   conclusion and that every unanswerable case truly lacks sufficient evidence
   for the requested conclusion.
3. For every expected cause, classify whether it is an immediate failure
   mechanism, a supported hypothesis, or a verified root cause. Require
   hypotheses to remain qualified; do not claim runtime verification from
   static correlation.
4. Resolve every reviewer/key disagreement before freezing. Do not alter the
   key or rubric after inference begins.
5. Hash the model-visible dataset, separate key, and semantic review. Freeze the
   dataset digest, candidate commit, review digest, and the exact acceptance
   criteria in a public acceptance manifest with exactly these fields:

```json
{
  "record_type": "m11-a-fresh-holdout-freeze",
  "candidate_commit": "c424c01ee28298cedc4deb345bb76b2296c0ebc9",
  "dataset_sha256": "<64-character SHA-256 of model-visible dataset>",
  "acceptance_criteria": {
    "accepted_correct_decisions_minimum": "17/20",
    "supported_diagnoses_minimum": "10/12",
    "unanswerable_cases_correctly_abstained": "8/8",
    "accepted_unsupported_causal_claims_maximum": 0,
    "invalid_citations_maximum": 0,
    "final_schema_rejections_maximum": 0,
    "permission_regressions_maximum": 0,
    "runtime_memory_floor_breaches_maximum": 0
  },
  "semantic_review_sha256": "<64-character SHA-256 of pre-inference review>"
}
```

The inference runner accepts only this manifest and the model-visible dataset;
it has no key-path argument.

The pre-inference readiness command reports per-case selected log/source
components, model-visible evidence, canonical input digests, and issued
candidate counts. It does not load the key or expose expected answers. Some
genuinely insufficient cases may correctly have zero candidates. If a
pre-reviewed, sufficiently evidenced answerable case has no candidate after a
valid patch is selected, preserve and report it as a frozen selector/candidate
capability limitation. Do not rewrite or remove the case to conceal it.

## Acceptance and outcome handling

Apply the frozen thresholds without modification:

- At least 17/20 accepted correct decisions.
- At least 10/12 supported diagnoses.
- All 8 required abstentions correct.
- Zero accepted unsupported causal claims.
- Zero accepted invalid citations.
- Zero final schema rejections.
- Zero permission regressions.
- Zero runtime memory-floor breaches.

`needs_review` is **not** an accepted decision and receives no credit as a
supported diagnosis or correct abstention. Report it separately. Safe fallback
abstentions caused by invalid output, harness failure, resource denial, or a
safety stop are also separate and never count as accepted model decisions.
Preserve the 20-case denominator and report accepted correct outcomes, fallback
abstentions, and needs-review outcomes distinctly.

Run the readiness checks before model verification/loading or inference. If
dataset schema, source extraction, provenance, digest verification, candidate
generation, or answer-key separation fails, stop without inference. Execute at
most one frozen B holdout attempt; retain all outputs and failures. No
production activation is authorized by this handoff.

## Independence limits

“Synthetic” does not mean independently validated. Prefer an author and
semantic reviewer separate from the candidate implementer. Record any remaining
shared-session, shared-workspace, or cognitive-blinding limitations plainly;
do not describe a single-agent review as external adjudication.
