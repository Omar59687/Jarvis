# Project Center preview

Atlas Lantern is a synthetic project. Browser-local moves, evidence invalidation, approval and routing demonstrate interaction only. No API, execution or Git integration is present. Current passing fixture evidence and cleared dependencies are required to move a task to Verified. Approval is a separate fixture flag and never enables execution.

The Galaxy and Developer buttons embed the existing M13 previews in retained frames to preserve their in-page state during this demo. The Atlas entry point is in the preview shell above the Galaxy. Direct task entry uses a fixture link such as `?task=103`. The linked developer demonstration opens the existing workspace and follows its own saved session selection. The shell does not map live Galaxy node IDs or override Phase 3 state. Compact graph dock and a shared application router remain integration work.

## Windows preview

From your Jarvis checkout in PowerShell:

```powershell
git fetch origin feature/m13-a-frontend-redesign
git archive --format=zip --output="$env:TEMP/jarvis-project-phase4.zip" FETCH_HEAD prototypes/m13_frontend
Expand-Archive "$env:TEMP/jarvis-project-phase4.zip" "$env:TEMP/jarvis-project-phase4" -Force
Set-Location "$env:TEMP/jarvis-project-phase4/prototypes/m13_frontend"
py -m http.server 8769 --bind 127.0.0.1
```

Open http://127.0.0.1:8769/project-phase4/. For the optional Galaxy frame, build its existing bundle in another PowerShell window from the extracted m13_frontend directory:

```powershell
Set-Location galaxy-phase1
npm ci --ignore-scripts
node ../galaxy-phase2/prepare.mjs
```

Choose Internal pilot, open ATL-103, move it to Verified, then simulate stale evidence. Compare Board and List. Open the linked developer frame and return to the selected task. The approval queue must leave verification counts and execution authorization unchanged.
