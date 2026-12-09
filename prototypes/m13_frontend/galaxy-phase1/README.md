# Knowledge Galaxy · Phase 1

Graph-only, synthetic browser experiment. Direct dependencies are pinned to 3d-force-graph 1.79.0 and Three.js 0.179.1. The lockfile pins transitives and esbuild. The preparation script bundles the browser code locally and collects original license texts into vendor/THIRD_PARTY_NOTICES.txt from each npm package included in the bundle. No CDN is used by the preview. The upstream packages are fetched only during setup. The generated bundle and notices stay together.

## Windows preview

Requirements: Git, Node.js 20+ with npm, Python 3, and Edge or Chrome with WebGL 2. From the Jarvis checkout in PowerShell:

```powershell
git fetch origin feature/m13-a-frontend-redesign
git archive --format=zip --output="$env:TEMP/jarvis-galaxy-phase1.zip" FETCH_HEAD prototypes/m13_frontend/galaxy-phase1
Expand-Archive "$env:TEMP/jarvis-galaxy-phase1.zip" "$env:TEMP/jarvis-galaxy-phase1" -Force
Set-Location "$env:TEMP/jarvis-galaxy-phase1/prototypes/m13_frontend/galaxy-phase1"
npm ci --ignore-scripts
npm run prepare-preview
npm test
py -m http.server 8765 --bind 127.0.0.1
```

Open http://127.0.0.1:8765/. Use left drag to orbit, right drag to pan and wheel to zoom. Click a sphere to focus, then use Restore camera. The searchable Node list offers keyboard selection. Toggle Reduced motion to snap focus transitions. The Tuning controls adjust node size, edge opacity, directional light, cluster spacing and framing. Changes apply on slider release.

Use browser zoom 100%. Capture Wide preset and Focus preset at similar viewport sizes; press H to toggle the minimal diagnostic controls before each capture. Then record an orbit from an off-center angle so near and far nodes visibly shift relative to each other, followed by pan, zoom, focus and restore. Include the viewport size and any changed tuning values. Use the same settings when sending the comparison shots. Stop the local server with Ctrl+C.

See [Cook ledger](COOK.md). WebGL rendering, camera interactions, visual fidelity and GPU behavior are pending Windows verification.
