# M11-A limited-scope closure

**Status:** Limited-scope integration candidate. Automated GitHub failure
diagnosis is unavailable in production; diagnostic acceptance is not claimed.

## Diagnostic acceptance outcome

- The original holdout was invalid due to the demonstrated
  snapshot-to-patch input-contract mismatch.
- Evaluation infrastructure was corrected. The fresh holdout passed fixture
  verification, semantic review, and integrity freezing.
- The final readiness gate stopped execution: all 20 cases had empty diagnostic
  candidate sets despite selected source and log components. Ten cases
  reported evidence truncation.
- No final holdout inference occurred, and no final semantic accuracy was
  established. The precise internal cause of the empty-candidate outcome has
  not been established.
- Qwen intelligence failure was not demonstrated. Automated diagnostic
  acceptance remains unachieved.

No new holdout, candidate-generation repair, inference, model loading, or
sealed answer-key access is part of this closure. Existing research, evaluation,
and readiness artifacts remain local and preserved; the holdout directory is
not included in the integration commit.

## Limited production scope

**Implemented and verified:** authenticated, workspace/principal-isolated,
read-only GitHub authorization and credential-vault integration; repository
discovery and metadata; branches and commits; pull requests and source diffs;
issues and comments; checks and workflow runs; bounded workflow-log retrieval;
and provenance-bound evidence collection. Previously accepted Jarvis
capabilities outside M11-A are unchanged.

**Unavailable:** automated failure diagnosis from workflow-run evidence.
`POST /api/v1/github/analyze` returns HTTP 503 with
`{"error":"feature_unavailable","feature":"github_failure_diagnosis"}` for
workflow-run requests. The optional workflow-run evidence input to
`POST /api/v1/coding/file-changes` returns the same response. Both gates run
after normal authentication, workspace permission, CSRF, and request handling,
but before fetching workflow evidence or invoking a model. There is no public
configuration override or fallback diagnostic architecture. Existing read
endpoints and non-diagnostic pull-request analysis remain available.

No GitHub write capability is added. Existing engineering execution remains
disabled; its established production gate is unchanged. Diagnostic
implementation and evaluation-only runners are retained, not deleted, and
evaluation execution is not exposed as a production route.

## Status distinctions and remaining gates

- **Implemented and verified:** read-only GitHub integration, within its
  documented acceptance scope.
- **Deferred:** automated diagnostic intelligence and independent diagnostic
  accuracy. This is future research, not a production capability.
- **Operationally verified locally:** the prior M10 local-model lifecycle and
  sequential load/unload behavior within their recorded test scope. This does
  not establish independent diagnostic accuracy.
- **Unestablished:** production diagnostic accuracy, the internal cause of the
  final empty-candidate outcome, and any claim that Qwen failed intelligence
  evaluation.
- **Still restricted:** production diagnostic activation requires a separately
  accepted evaluation and owner authorization; GitHub remains read-only;
  production engineering execution remains disabled pending its separate
  security and activation gates.

## PR preparation

**Title:** `Close M11-A with GitHub diagnosis fail-closed`

**Description:** Preserve the verified read-only GitHub integration and
previously accepted Jarvis capabilities. Disable workflow-run diagnosis at
both production inference entry points with an explicit unavailable response,
and add regression coverage proving that no evidence fetch or model call occurs
through either route. Record the final holdout readiness blocker and deferred
diagnostic status. Diagnostic acceptance was not achieved: the final gate
stopped before inference after 20 empty candidate sets (10 with truncation).
No sealed key or holdout artifact is included. GitHub writes and engineering
execution remain disabled.

**Verification on this candidate:** Python 3.12.16 full suite: 648 run, 638
passed, 10 platform skips, 0 failures. Node suite: 32 passed, 0 failed.
Python `py_compile`, JavaScript `node --check`, and `git diff --check` passed.
The staged-file review excluded `eval/holdouts/` and found no credential
material, sealed answer key, private local path, or unsanitized log.

**Push/merge:** NO-GO absent separate owner authorization. This session does
not push or merge.
