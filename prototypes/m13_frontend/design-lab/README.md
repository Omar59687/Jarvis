# Jarvis shared design laboratory

All three concepts use the same Phase 3 sessions and Phase 4 tasks, with a shared draft, fixture diff, milestone filter, board/list and task inspector. The concept switch preserves the current view. Settings controls startup and the sidebar pin. At narrow widths, open navigation explicitly with the Navigation button. On desktop, unpin and approach the leading edge to reveal it temporarily. Escape dismisses the sidebar or context panel.

| Concept | Layout | Tradeoff |
| --- | --- | --- |
| A · Obsidian Glass | Cool translucent surfaces, centered reading column and compact trailing evidence card | Layer separation is strong, but material borders carry more visual weight. |
| B · Midnight Studio | Left-aligned dense editor, flat transcript, docked detail pane and status-colored lanes | Highest information density. Less atmospheric at rest. |
| C · Celestial Workspace | Horizontal navigation on wide screens, larger serif thread title, wider rhythm and restrained atmospheric backdrop | Strongest visual signature. Header uses more vertical space. |

## Comparison ledger

Reference targets: T3 Code’s centered conversation and contextual diff; Linear’s status groups and compact task rows; Notion’s heading-first document hierarchy; Raycast’s layered material; Zen Compact Mode’s edge reveal. Public visual references and prior owner captures informed original layouts without bundling source artwork. See [Zen Compact Mode](https://docs.zen-browser.app/user-manual/compact-mode), [Linear board](https://linear.app/docs/board-layout), [Notion writing](https://www.notion.com/help/writing-and-editing-basics), [Raycast](https://www.raycast.com/), and [T3 Code](https://github.com/pingdotgg/t3code/tree/ed478ae0aec490af4c534626da8bae829f3bc966).

Round one showed Obsidian covering the transcript edge and low-contrast secondary text on selected sessions. Round two reserved a lane for its evidence panel, restored selected-row contrast, and removed inactive rail button outlines. Midnight prioritizes dense scanning, Obsidian material depth, and Celestial horizontal navigation and editorial hierarchy. These are design judgments from Chromium captures. Native Windows DPI and owner acceptance are pending.

## Foundation evaluation

- React (MIT) and TypeScript (Apache-2.0) are candidates for a shared component tree and typed state. They add a build toolchain, runtime packages and an incremental migration from the current standalone modules.
- Tailwind CSS and shadcn/ui (MIT) can support tokens and accessible primitives. Review the chosen version’s build plugins and the dependencies of each copied component, and preserve applicable notices.
- Lucide (ISC, with migrated Feather icons covered by MIT notices) is a good candidate for consistent, small icons. Import individual icons and retain relevant notices.
- Motion (MIT) is useful for complex layout transitions. This lab uses CSS for short entrances and honors reduced motion. A runtime motion package would add bundle and accessibility test coverage.
- No candidate framework or library was added to the lab. Icons are small original vectors and prior shared tokens supply the foundation.

## Windows preview

From your Jarvis checkout in PowerShell:

```powershell
git fetch origin feature/m13-a-frontend-redesign
git archive --format=zip --output="$env:TEMP/jarvis-lab.zip" FETCH_HEAD prototypes/m13_frontend
Expand-Archive "$env:TEMP/jarvis-lab.zip" "$env:TEMP/jarvis-lab" -Force
Set-Location "$env:TEMP/jarvis-lab/prototypes/m13_frontend"
py -m http.server 8770 --bind 127.0.0.1
```

Open http://127.0.0.1:8770/design-lab/. To run Galaxy, use another PowerShell window from the extracted m13_frontend directory:

```powershell
Set-Location galaxy-phase1
npm ci --ignore-scripts
node ../galaxy-phase2/prepare.mjs
```

The same-origin Galaxy frame uses the approved artwork, a smaller core footprint, and a collapsed native graph control rail. Its project header is hidden in the lab. The original preview files are untouched. The lab itself is a comparison shell with synthetic interactions, English UI and no production API calls. Check Windows scaling separately at 100%, 125% and 150%.
