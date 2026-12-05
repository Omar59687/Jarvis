# Synthetic local-engineering acceptance task

This folder contains a deliberately defective Python implementation for the
M12-C owner-run acceptance session. The independent verification suite is kept
under `verification/m12c_live_acceptance/`; do not add that path to writable
scope or include its contents in model context.

Suggested project-task objective: “Implement a percentage-based discount
calculation with cent-accurate rounding and input validation.”

The fixture is synthetic. Use it only through the authenticated
`/api/v1/engineering/jobs/from-project-task` workflow and the M09 isolated
execution backend. Never apply its patch to production application code.
