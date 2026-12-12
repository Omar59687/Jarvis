# M13 responsive refinement

## Reference comparison

T3 Code source pin: [ed478ae](https://github.com/pingdotgg/t3code/tree/ed478ae0aec490af4c534626da8bae829f3bc966).
Nightly neutral palette pin: [62cc1b8](https://github.com/SunkenInTime/t3-themes/blob/62cc1b879dcd8a9839c43aa23566f40b3d74bf95/themes/nightly.json).

| Reference checked | Prototype adaptation | Remaining difference |
| --- | --- | --- |
| T3 Code web index.css | System/Inter Variable font stacks, 46rem conversation measure, compact metadata, shared composer and timeline gutters | System fallback applies when Inter Variable is unavailable |
| ChatView.tsx and supplied conversation screenshots | Aligned composer and reading columns, end-aligned user message, image sizing, independent timeline and output scrolling | Existing demo composer controls and browser-native selects |
| ChatMarkdown.tsx | 14px / 1.625 prose, emphasis, mono inline and preformatted blocks, subdued expandable tool details | Existing fixture markup and plain-text user input. Full Markdown engine and syntax highlighter are outside this pass |
| Sidebar.tsx and supplied session screenshots | Compact session rows, independent rail scrolling, selected row and active focus, narrow overlay | Existing fixture grouping and navigation |
| Supplied split-diff screenshot | Independent contextual pane, horizontal diff scrolling, distinct added/removed lines | Existing two-turn fixture viewer with no split diff engine |
| Pinned Nightly colors | Neutral canvas, sidebar, toolbar, message and content surfaces with Jarvis cyan for interactive states | Original Jarvis contours and local artwork only |

MIT notice for adapted T3 Code style declarations is in T3-CODE-LICENSE.txt. No upstream React components, third-party packages, wallpaper assets or fonts were added. Phase 2 retains the existing pinned Phase 1 graph toolchain and its notices.

## Comparison ledger

1. Source comparison found conflicting type stacks, purple interactive focus, and oversized viewport-relative chrome in the published previews. Reference targets were the three owner screenshots, the pinned source and the approved Galaxy.
2. Applied shared tokens, compact desktop controls, small-screen drawer behavior, internal scroll regions and narrower Galaxy projection. Review risks are tall tool lists, short viewport composer overlap and Arabic mixed-direction paths. Check these in the browser matrix.
3. Render comparison pending. Chromium executable missing from the workspace. Playwright browser download returned HTTP 403, and the separate cloud browser could not reach the local server. No rendered fidelity or Windows validation is recorded.

## Windows preview

Run from a Jarvis checkout in PowerShell.

```powershell
git fetch origin feature/m13-a-frontend-redesign
git archive --format=zip --output="$env:TEMP/jarvis-m13-preview.zip" FETCH_HEAD prototypes/m13_frontend
Expand-Archive "$env:TEMP/jarvis-m13-preview.zip" "$env:TEMP/jarvis-m13-preview" -Force
Set-Location "$env:TEMP/jarvis-m13-preview/prototypes/m13_frontend/galaxy-phase1"
npm ci --ignore-scripts
node ../galaxy-phase2/prepare.mjs
Set-Location ..
py -m http.server 8766 --bind 127.0.0.1
```

Open http://127.0.0.1:8766/galaxy-phase2/ and http://127.0.0.1:8766/developer-phase3/.
Use Chrome or Edge with WebGL2, 100% browser zoom and Windows scaling set independently.

| Display class | Representative CSS viewport |
| --- | --- |
| Laptop or high-scale large monitor | 900×540, 1093×620 |
| FHD desktop | 1536×824, 1920×960 |
| QHD and 4K | 2048×1060, 2560×1310, 3840×2050 |
| Ultrawide | 3440×1320 |
| Narrow fallback | 390×740 |

At Windows 100%, 125% and 150%, record the actual viewport after browser chrome and compare equivalent visual states side by side. Galaxy: Fit, Focus and Restore after resizing, open/close rail and filters, check a long search and the fully populated dock. Developer workspace: select a session with Ctrl+K, dismiss the narrow drawer, open diff and output, use the composer and switch to Arabic. Tab through major controls and check visible focus, title/composer clipping, and LTR code inside RTL. Phase 3 still has English-only fixture content and some English controls.
