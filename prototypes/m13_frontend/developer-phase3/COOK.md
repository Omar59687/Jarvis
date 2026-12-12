# Phase 3 · Cook comparison ledger

## Targets

- R01: 141055. Dense session list, compact titlebar, centered transcript, composer with footer and Git context.
- R02: 141036 / 141046 reference set. Compare the changed-files summary and independently scrolling turn diff, and the user attachment with quiet expandable tool activity.
- R03: Exact-plan review. Check preview, scope, snapshot and return to the same session.

## Initial build

One quiet workspace shell, with Nightly typography, neutral chrome, an original contour treatment and restrained focus accents. Taste and Impeccable informed the removal of ornamental panels and the emphasis on the readable timeline. Frontend engineering guidance informed the separation of session state from synthetic fixtures. Unlazy gates distinguish static evidence from observed interactions.

Measured checks: fixture tests and module syntax. No browser screenshot, comparison, interaction result or visual score recorded here. Local Chromium executable was unavailable. After the Windows run, preserve matching-size before/after captures, record the biggest visible gap and the correction, and track keyboard, narrow layout, RTL and restored scroll separately. Compare against the three owner's screenshots, without committing those inputs.

## Direct adaptation round

Upstream is pinned to [ed478ae](https://github.com/pingdotgg/t3code/tree/ed478ae0aec490af4c534626da8bae829f3bc966). The supplied empty-thread, split-diff, running-tool and long-prose captures are comparison targets. The 2048×1068 split-diff render showed that the 46rem reading measure and independent pane work, while the prototype's two-line diff, thin session list and compact icon bar differ from the reference. The initial render also exposed a nested composer border and a stale running indicator. Both were corrected. Windows scaling and a true empty-thread comparison remain open.

| Upstream source | Local use or coupling |
| --- | --- |
| `threadDetailsCardLayout.ts`, `chatCanvasLayout.ts` | MIT layout helper ported directly to JavaScript, with its clearance constant. |
| `ThreadDetailsCard.tsx`, `ChatRightPanel.tsx` | Consulted sizing, popover and panel composition. Upstream uses scoped thread state, a shared canvas and panel store. The demo uses a native popover and existing synthetic panel controller. |
| `Sidebar.tsx`, `ChatHeader.tsx` | Consulted grouping and chrome. Production components depend on workspace/environment state and translation runtime. The rail still has only two fixture threads. |
| `ChatComposer.tsx` | Consulted layout and controls. The upstream composer depends on provider/runtime contracts, attachment state and chat hooks. The demo keeps its local composer and attaches only the fixed image fixture. |
| `ThreadTimeline.tsx`, `MessagesTimeline.tsx`, `ChatMarkdown.tsx` | Consulted turn structure, activity and prose. The demo uses escaped fixture Markdown, with no general Markdown engine or syntax highlighter. |
| `index.css` | Existing pinned typography, shared reading measure and neutral palette retained. Original curtains, wallpaper and brand assets excluded. |

React and TypeScript are viable for a larger port, but the inspected JSX is bound to T3 workspace stores, runtime contracts, i18n and UI packages. This checkpoint directly reuses the portable layout logic. It adds no runtime package and retains the [MIT notice](../shared/T3-CODE-LICENSE.txt). Playwright and packaged Chromium were used in a temporary verification environment only.

Browser matrix: 1200×649, 1200×876, 2048×1068, 900×540, 390×740 and 3440×1320. Checked details and approval queue, exact-plan confirmation, turn diff, Escape dismissal, Arabic direction at 125% interface size and composer containment. These are CSS viewports in headless Chromium, independent of Windows DPI. No visual acceptance is recorded.
