# Jarvis V1 Unified Conversational Frontend Shell

CSP-clean, zero-iframe, bilingual EN/AR (LTR/RTL) frontend shell implementing **Layout B · Inspector Tabs** from `local-previews/Galaxy-UX-V2/REVIEW.md` and wired to the live `/api/v1/*` backend APIs.

## Files

- `index.html` — Zen Galaxy shell with all 7 destinations (`Galaxy`, `Conversations`, `Projects`, `Automations`, `Knowledge`, `Tools & Skills`, `Settings`), Global vs. Project/Workspace scope switcher, Layout B Inspector Tabs, unified composer, and accessible `<dialog>` modals.
- `shell.css` — External stylesheet combining `tokens.css`, `zen-galaxy.css`, and Layout B (`layout.css`) with full CSS logical properties for RTL mirroring.
- `v1-state.mjs` — Pure ES module state, i18n, name-based scope selectors, real-record Galaxy graph builder, `engineering.plan` scope extractor, diff line parser, and fail-closed approval guards (zero DOM dependencies).
- `v1-api.mjs` — Same-origin `/api/v1/*` adapter enforcing `X-Jarvis-CSRF` on mutating requests and blocking non-click/voice approvals before calling `fetch()`.
- `galaxy-stage.mjs` — Zero-iframe, zero-CDN interactive SVG Galaxy renderer with pointer pan/zoom and keyboard node selection.
- `v1-app.mjs` — Browser controller rendering all untrusted data exclusively with `textContent` and DOM APIs.

## Security & CSP Compliance

Compatible with:

```text
default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'
```

- Zero inline `<script>` or `<style>` tags
- Zero inline event handlers (`on*=`)
- Zero `<iframe>` elements
- Zero `innerHTML` / `outerHTML` / `insertAdjacentHTML` / `eval` / `document.write`
- Zero external CDN script or stylesheet URLs
- Same-origin `X-Jarvis-CSRF` header attached on all mutating `/api/v1/*` calls (except `/api/v1/session/pair`)
- Voice push-to-talk only populates the composer text box and **never** authorizes approvals (approval payload builders fail closed unless `triggerSource === "ui_click"`, `confirmed === true`, and a valid 64-hex SHA-256 digest is present)

## Suggested `service.py` `STATIC_FILES` Registration

All assets in `index.html` and `v1-app.mjs` use relative `./` paths, so the shell can be mounted under `/v1/` (with a trailing slash) or as `/`:

```python
V1_ROOT = Path(__file__).resolve().parents[1] / "v1_shell"
STATIC_FILES.update({
    "/v1/": (V1_ROOT / "index.html", "text/html; charset=utf-8"),
    "/v1/index.html": (V1_ROOT / "index.html", "text/html; charset=utf-8"),
    "/v1/shell.css": (V1_ROOT / "shell.css", "text/css; charset=utf-8"),
    "/v1/v1-app.mjs": (V1_ROOT / "v1-app.mjs", "text/javascript; charset=utf-8"),
    "/v1/v1-state.mjs": (V1_ROOT / "v1-state.mjs", "text/javascript; charset=utf-8"),
    "/v1/v1-api.mjs": (V1_ROOT / "v1-api.mjs", "text/javascript; charset=utf-8"),
    "/v1/galaxy-stage.mjs": (V1_ROOT / "galaxy-stage.mjs", "text/javascript; charset=utf-8"),
})
```

## Verification

```powershell
node --test tests/test_v1_shell.test.mjs
```
