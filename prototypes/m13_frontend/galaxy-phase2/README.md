# Galaxy home · Phase 2 synthetic preview

The build composes a home adapter with the unchanged Phase 1 module and uses its locked dependencies. Nightly palette and font stacks refer to pinned theme blob ccc3b70290752c3bd3f70f2e6d3f758990d006a7. Core and contours are independently drawn SVG. The preview uses no voice input, live inference, tool connections or backend.

From your Jarvis checkout in PowerShell (Git, Node 20+, Python 3, Chrome or Edge with WebGL 2):

```powershell
git fetch origin feature/m13-a-frontend-redesign
git archive --format=zip --output="$env:TEMP/jarvis-galaxy-phase2.zip" FETCH_HEAD prototypes/m13_frontend/galaxy-phase1 prototypes/m13_frontend/galaxy-phase2 prototypes/m13_frontend/shared
Expand-Archive "$env:TEMP/jarvis-galaxy-phase2.zip" "$env:TEMP/jarvis-galaxy-home" -Force
Set-Location "$env:TEMP/jarvis-galaxy-home/prototypes/m13_frontend/galaxy-phase1"
npm ci --ignore-scripts
node ../galaxy-phase2/prepare.mjs
Set-Location ..
py -m http.server 8766 --bind 127.0.0.1
```

Open http://127.0.0.1:8766/galaxy-phase2/. Capture Fit and Focus preset. Try search, toggling category visibility, Restore, keyboard selection, Arabic/RTL, both conversation modes, shortcut pin/reorder, and simulated voice. See COOK.md for comparison evidence.

Refinement: open **Graph controls → Space atmosphere** to compare with the neutral background. The setting is saved in this browser. Compare both camera presets at 100% zoom. Check that reduced motion leaves both arcs still and that the wider dock wraps at narrow widths.

For the identity comparison, try a broad node search and scroll through the list, open shortcut management, and verify both composer modes. The atmosphere can be disabled under Graph controls. A meteor passes roughly every 36 seconds. Reduced motion leaves a static atmosphere.

See [source comparison and responsive matrix](../shared/SOURCE.md) for CSS viewport targets and Windows scaling checks.
