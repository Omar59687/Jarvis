# Trace checklist

- Request identity and selected repository/workspace are consistent.
- Run ID, commit SHA, PR number, and captured PR head SHA agree where available.
- Evidence excerpts identify their origin, source revision, and truncation state.
- The failing assertion or exception is present, not inferred from a summary alone.
- Relevant changed source is from the same captured revision; ambiguous association is not treated as a match.
- A causal statement does not contradict the observed failure or deterministic comparison.
- Repair is limited to the specific failed invariant and has a measurable verification.
