# Developer Workspace · synthetic preview

Jarvis has local model adapters, workspace evidence chat, repository analysis and exact-preview review foundations. This experiment uses synthetic sessions and a scripted verifier. Model changes, approvals, output and diffs affect only browser-local demo state. External delegation and Git writes are gated. No shell, backend, credentials, or model runtime is required. The Knowledge panel is a source shortcut; a live Galaxy embed and full Arabic translation are deferred. The RTL toggle mirrors layout and translates core composer labels.

## Windows preview

From the Jarvis checkout in PowerShell, with Git and Python installed:

```powershell
git fetch origin feature/m13-a-frontend-redesign
git archive --format=zip --output="$env:TEMP/jarvis-developer.zip" FETCH_HEAD prototypes/m13_frontend/developer-phase3 prototypes/m13_frontend/shared
Expand-Archive "$env:TEMP/jarvis-developer.zip" "$env:TEMP/jarvis-developer" -Force
Set-Location "$env:TEMP/jarvis-developer/prototypes/m13_frontend"
py -m http.server 8767 --bind 127.0.0.1
```

Open http://127.0.0.1:8767/developer-phase3/. Inspect the attachment and activity, try @/$/ suggestions, then review and approve the exact demo plan. Open Output, Evidence, and Diff, switching between the Inspection and Repair turns. Switch sessions during the simulated run and return. Check that drafts and panels restore. Test narrow layout, Ctrl+K, RTL, keyboard suggestions and dialog focus return. Capture the three comparison states in COOK.md. Ctrl+C stops the server.

See [source comparison and responsive matrix](../shared/SOURCE.md) for attribution and joint preview instructions.
