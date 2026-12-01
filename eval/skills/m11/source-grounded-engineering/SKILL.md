---
name: source-grounded-engineering
description: Use when explaining engineering failures or proposed corrections from versioned source, CI logs, and bounded repository evidence.
metadata:
  version: "0.1.0"
  author: "Jarvis M11 evaluation"
---

# Source-grounded engineering analysis

Use only the supplied, provenance-bound evidence.

- Start with the observed failure; keep it distinct from a cause.
- Match source path and revision before using a change to explain behavior.
- Distinguish deterministic facts, supported hypotheses, and unsupported possibilities.
- Cite the supplied evidence labels that support each factual statement.
- If evidence conflicts, report the conflict. If it is incomplete, say what is missing.
- Keep the explanation concise and propose verification, not an automatic edit or execution.

The application, not this skill, controls permissions, tools, and execution.

## Optional reference

Load [claim-check.md](references/claim-check.md) before finalizing a causal claim.
