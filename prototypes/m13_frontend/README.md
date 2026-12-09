# Jarvis M13-A design experiments

Start at `index.html` over HTTP. A, B and C share the same synthetic data and feature set. Each keeps a separate local demo state. Use **Reset demo state** on the comparison page to start over.

| Experience | Status in these experiments |
|---|---|
| Galaxy, navigation, project startup, local view restoration, filters, graph camera, preferences | Working in the browser with synthetic data |
| Workspace evidence chat, approved memory, indexed repository intelligence, website reports, exact-preview approvals | Jarvis has foundations for these capabilities. Every example here uses scripted data and browser-local state. |
| Conversations, models, voice, analysis progress, Git evidence, notifications and approval outcomes | Simulated. No inference, microphone capture, backend request, external action or permission change occurs. |
| External delegation, live MCP connections and V1 voice authorization | Deferred. |

## Windows preview

From the repository root in PowerShell:

```powershell
git fetch origin feature/m13-a-frontend-redesign
git archive --format=zip --output="$env:TEMP/jarvis-m13-preview.zip" FETCH_HEAD prototypes/m13_frontend
Expand-Archive "$env:TEMP/jarvis-m13-preview.zip" "$env:TEMP/jarvis-m13-preview" -Force
Set-Location "$env:TEMP/jarvis-m13-preview/prototypes/m13_frontend"
py -m http.server 8765 --bind 127.0.0.1
```

Open http://127.0.0.1:8765/ in your browser. Stop the server with Ctrl+C.

## Compare the same tasks

1. Pan, zoom and filter the Galaxy. Select a task, then return and check the restored graph.
2. Open a project, visit a session, start the simulated analysis, leave, and resume the project. Check the project board shortcut and running activity.
3. Send a synthetic message in each conversation mode, open the report, and inspect its source excerpt.
4. Request a mock report export. Follow the global review queue, read the preview, and confirm or decline.
5. Test keyboard navigation and Escape, narrow viewports, RTL in Settings, and OS reduced motion. A searchable node list provides keyboard access independent of the graph. Alt+K opens Find / Navigate.
