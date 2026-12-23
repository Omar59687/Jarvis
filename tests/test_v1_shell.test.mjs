import test from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  DESTINATIONS,
  INSPECTOR_TABS,
  buildApprovalCardModel,
  buildEngineeringAuthorizationPayload,
  buildGalaxyGraph,
  buildWorkflowApprovalPayload,
  canCancelRun,
  createInitialState,
  extractApprovalPreviewLines,
  extractEngineeringPlanScope,
  filterGalaxyNodes,
  getDraft,
  mapErrorMessage,
  parseUnifiedDiffLines,
  pendingApprovals,
  safeSameOriginPath,
  sanitizeText,
  selectProjectByName,
  selectWorkspaceByName,
  setDestination,
  setDraft,
  setInspectorTab,
  setLanguage,
  setProjectScope,
  setWorkspaceScope,
  t,
  toggleContextNode,
} from "../prototypes/v1_shell/v1-state.mjs";
import { createV1Api, JarvisApiError } from "../prototypes/v1_shell/v1-api.mjs";
import { computeGalaxyLayout } from "../prototypes/v1_shell/galaxy-stage.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SHELL_DIR = path.resolve(__dirname, "..", "prototypes", "v1_shell");

const VALID_WF_ID = "0123456789abcdef0123456789abcdef";
const VALID_STEP_ID = "fedcba9876543210fedcba9876543210";
const VALID_JOB_ID = "abcdef0123456789abcdef0123456789";
const VALID_SHA256 = "a".repeat(64);

function makePopulatedState() {
  let state = createInitialState();
  state = {
    ...state,
    session: { authenticated: true, csrfToken: "csrf-test-token", model: "qwen3.5-4b", provider: "local", persistencePaused: false },
    data: {
      ...state.data,
      workspaces: [
        { id: "ws-alpha", name: "Alpha Studio", kind: "personal" },
        { id: "ws-beta", name: "Beta Lab", kind: "team" },
      ],
      projects: [
        { id: "proj-1", workspace_id: "ws-alpha", name: "Jarvis Core", status: "active", repository_id: "repo-1" },
        { id: "proj-2", workspace_id: "ws-beta", name: "Foreign Project", status: "active", repository_id: "repo-2" },
      ],
      repositories: [
        { id: "repo-1", name: "jarvis-repo", state: "ready" },
      ],
      workflows: [
        {
          id: VALID_WF_ID,
          goal: "Plan helper module",
          state: "awaiting_approval",
          steps: [
            {
              id: VALID_STEP_ID,
              step_key: "step_plan",
              step_kind: "engineering.plan",
              state: "awaiting_approval",
              approval_sha256: VALID_SHA256,
              result: {
                proposed_scope: {
                  read_only_context_paths: ["jarvis_core/models.py", "tests/test_models.py"],
                  writable_paths: ["jarvis_core/helper.py"],
                  creatable_paths: ["jarvis_core/new_util.py"],
                },
              },
            },
          ],
        },
      ],
      engineeringJobs: [
        {
          id: VALID_JOB_ID,
          objective: "Add bounded parser",
          state: "plan_ready",
          plan_sha256: VALID_SHA256,
          plan: {
            summary: "Add parser helper",
            proposed_scope: {
              read_only_context_paths: ["pkg/a.py"],
              writable_paths: ["pkg/b.py"],
              creatable_paths: [],
            },
          },
        },
      ],
      memoryCandidates: [
        { id: "mem-1", content: "Prefer local models", state: "pending", snapshot_sha256: "b".repeat(64) },
      ],
      skills: [
        { id: "skill-1", name: "repo-map", description: "Maps Python symbols" },
      ],
    },
  };
  return state;
}

// ---- 1. Static CSP & Security Audit ----
test("CSP audit: index.html has zero inline scripts, inline styles, event handlers, iframes, or external URLs", () => {
  const html = fs.readFileSync(path.join(SHELL_DIR, "index.html"), "utf8");

  // No <style> tags or style="..." attributes
  assert.doesNotMatch(html, /<style\b/i, "inline <style> tag is forbidden");
  assert.doesNotMatch(html, /\sstyle\s*=/i, "inline style= attribute is forbidden");

  // Only external module script tags allowed — no inline script body
  const scriptTags = [...html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)];
  assert.ok(scriptTags.length >= 1, "expected external module script tag");
  for (const [, attrs, body] of scriptTags) {
    assert.match(attrs, /\bsrc\s*=\s*"\.\/[^"]+\.mjs"/i, "script tag must use local relative .mjs src");
    assert.equal(body.trim(), "", "inline <script> content is forbidden");
  }

  // No inline event handlers (onclick=, onload=, etc.)
  assert.doesNotMatch(html, /\son[a-z]+\s*=/i, "inline on*= event handler is forbidden");

  // No <iframe>
  assert.doesNotMatch(html, /<iframe\b/i, "<iframe> is forbidden");

  // No external http:// or https:// URLs in HTML
  assert.doesNotMatch(html, /https?:\/\//i, "external URLs are forbidden under strict CSP");

  // All 7 destinations must exist in index.html
  for (const dest of DESTINATIONS) {
    assert.ok(html.includes(`data-dest="${dest}"`), `missing nav button for ${dest}`);
    assert.ok(html.includes(`id="view-${dest}"`), `missing view section for ${dest}`);
  }

  // Layout B Inspector Tabs must exist
  assert.ok(html.includes('data-layout="b"'), "shell must declare Layout B");
  for (const tab of INSPECTOR_TABS) {
    assert.ok(html.includes(`data-inspector-tab="${tab}"`), `missing inspector tab ${tab}`);
  }
});

test("CSP audit: shell.css has no external URLs or data URIs", () => {
  const css = fs.readFileSync(path.join(SHELL_DIR, "shell.css"), "utf8");
  assert.doesNotMatch(css, /https?:\/\//i, "external URLs are forbidden in shell.css");
  assert.doesNotMatch(css, /url\s*\(/i, "url() references should be avoided for strictest CSP");
});

test("Security audit: JS modules never use innerHTML, eval, new Function, or document.write", () => {
  const mjsFiles = fs.readdirSync(SHELL_DIR).filter((f) => f.endsWith(".mjs"));
  assert.ok(mjsFiles.length >= 4, "expected all shell .mjs modules");
  for (const file of mjsFiles) {
    const raw = fs.readFileSync(path.join(SHELL_DIR, file), "utf8");
    const src = raw.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\/.*$/gm, "");
    assert.doesNotMatch(src, /\binnerHTML\b/, `${file} must not use innerHTML`);
    assert.doesNotMatch(src, /\bouterHTML\b/, `${file} must not use outerHTML`);
    assert.doesNotMatch(src, /\binsertAdjacentHTML\b/, `${file} must not use insertAdjacentHTML`);
    assert.doesNotMatch(src, /\bdocument\.write\b/, `${file} must not use document.write`);
    assert.doesNotMatch(src, /\beval\s*\(/, `${file} must not use eval()`);
    assert.doesNotMatch(src, /\bnew\s+Function\b/, `${file} must not use new Function()`);
  }
});

test("Syntax check: all .mjs files pass node --check", () => {
  const mjsFiles = fs.readdirSync(SHELL_DIR).filter((f) => f.endsWith(".mjs"));
  for (const file of mjsFiles) {
    execFileSync(process.execPath, ["--check", path.join(SHELL_DIR, file)], { stdio: "pipe" });
  }
});

// ---- 2. Navigation, Bilingual EN/AR & RTL ----
test("Navigation covers all 7 destinations and rejects unknown destinations", () => {
  let state = createInitialState();
  assert.equal(state.activeDestination, "galaxy");
  assert.equal(DESTINATIONS.length, 7);

  for (const dest of DESTINATIONS) {
    state = setDestination(state, dest);
    assert.equal(state.activeDestination, dest);
  }
  const unchanged = setDestination(state, "nonexistent");
  assert.equal(unchanged.activeDestination, "settings");
});

test("Language switching toggles EN/LTR and AR/RTL cleanly", () => {
  let state = createInitialState();
  assert.equal(state.language, "en");
  assert.equal(state.dir, "ltr");
  assert.equal(t("dest_galaxy", state.language), "Galaxy");

  state = setLanguage(state, "ar");
  assert.equal(state.language, "ar");
  assert.equal(state.dir, "rtl");
  assert.equal(t("dest_galaxy", state.language), "المجرة");
  assert.equal(t("approvals", state.language), "الموافقات");

  // Unknown language defaults safely to en/ltr
  state = setLanguage(state, "fr");
  assert.equal(state.language, "en");
  assert.equal(state.dir, "ltr");
});

test("Inspector tabs switch across Overview, Relationships, and Actions", () => {
  let state = createInitialState();
  assert.equal(state.inspectorTab, "overview");
  state = setInspectorTab(state, "relationships");
  assert.equal(state.inspectorTab, "relationships");
  state = setInspectorTab(state, "actions");
  assert.equal(state.inspectorTab, "actions");
  assert.equal(setInspectorTab(state, "invalid").inspectorTab, "actions");
});

// ---- 3. Human-Readable Scope Selection & Draft Isolation ----
test("Workspace and project selection work by human-readable name without manual IDs", () => {
  let state = makePopulatedState();
  state = selectWorkspaceByName(state, "alpha studio");
  assert.equal(state.scope.kind, "workspace");
  assert.equal(state.scope.workspaceId, "ws-alpha");
  assert.equal(state.scope.workspaceName, "Alpha Studio");

  // Re-attach projects for the selected workspace
  state = {
    ...state,
    data: {
      ...state.data,
      projects: [
        { id: "proj-1", workspace_id: "ws-alpha", name: "Jarvis Core", status: "active", repository_id: "repo-1" },
        { id: "proj-2", workspace_id: "ws-beta", name: "Foreign Project", status: "active", repository_id: "repo-2" },
      ],
    },
  };

  state = selectProjectByName(state, "jarvis core");
  assert.equal(state.scope.kind, "project");
  assert.equal(state.scope.projectId, "proj-1");
  assert.equal(state.scope.projectName, "Jarvis Core");

  // Cross-workspace project selection MUST be denied
  const blocked = setProjectScope(state, "proj-2");
  assert.equal(blocked.scope.projectId, "proj-1");

  // Returning to Global clears workspace & project scope
  const global = setWorkspaceScope(state, null);
  assert.equal(global.scope.kind, "global");
  assert.equal(global.scope.workspaceId, null);
  assert.equal(global.scope.projectId, null);
});

test("Composer drafts stay isolated per workspace, project, and destination", () => {
  let state = makePopulatedState();
  state = selectWorkspaceByName(state, "Alpha Studio");
  state = setDraft(state, "Draft in Alpha Galaxy");
  state = setDestination(state, "conversations");
  assert.equal(getDraft(state), "");
  state = setDraft(state, "Draft in Alpha Conversations");

  state = setDestination(state, "galaxy");
  assert.equal(getDraft(state), "Draft in Alpha Galaxy");
});

// ---- 4. Galaxy Graph & Layout ----
test("buildGalaxyGraph projects real records and filters cleanly", () => {
  let state = makePopulatedState();
  state = {
    ...state,
    scope: { kind: "workspace", workspaceId: "ws-alpha", workspaceName: "Alpha Studio", projectId: null, projectName: null },
  };
  const graph = buildGalaxyGraph(state);
  assert.ok(graph.nodes.some((n) => n.category === "workspace"));
  assert.ok(graph.nodes.some((n) => n.category === "project"));
  assert.ok(graph.nodes.some((n) => n.category === "repository"));
  assert.ok(graph.nodes.some((n) => n.category === "workflow" && n.hasPendingApproval));
  assert.ok(graph.edges.length >= 3);

  const filtered = filterGalaxyNodes(graph.nodes, {
    query: "jarvis",
    categoryFilters: { workspace: true, project: true, repository: true, workflow: false, memory: false, skill: false },
  });
  assert.ok(filtered.length >= 1);
  assert.ok(filtered.every((n) => n.category !== "workflow"));

  const layout = computeGalaxyLayout(graph.nodes, graph.edges, 900, 640);
  assert.equal(layout.nodes.length, graph.nodes.length);
  assert.ok(layout.nodes.every((n) => Number.isFinite(n.x) && Number.isFinite(n.y)));
});

test("toggleContextNode requires explicit toggle and never mutates input", () => {
  const s1 = createInitialState();
  const s2 = toggleContextNode(s1, "proj:1");
  assert.deepEqual(s1.composer.attachedContextNodeIds, []);
  assert.deepEqual(s2.composer.attachedContextNodeIds, ["proj:1"]);
  const s3 = toggleContextNode(s2, "proj:1");
  assert.deepEqual(s3.composer.attachedContextNodeIds, []);
});

// ---- 5. Engineering Scope, Digest-Bound Approvals & Fail-Closed Voice Guard ----
test("extractEngineeringPlanScope extracts read_only, writable, and creatable paths plus digest", () => {
  const state = makePopulatedState();
  const step = state.data.workflows[0].steps[0];
  const scope = extractEngineeringPlanScope(step);
  assert.deepEqual(scope.read_only_context_paths, ["jarvis_core/models.py", "tests/test_models.py"]);
  assert.deepEqual(scope.writable_paths, ["jarvis_core/helper.py"]);
  assert.deepEqual(scope.creatable_paths, ["jarvis_core/new_util.py"]);
  assert.equal(scope.digest, VALID_SHA256);

  const card = buildApprovalCardModel(state.data.workflows[0], step);
  assert.ok(card);
  assert.equal(card.voiceAllowed, false);
  assert.equal(card.requiresExplicitClick, true);
});

test("buildWorkflowApprovalPayload fails closed on voice triggers, missing confirmation, or bad digest", () => {
  const state = makePopulatedState();
  const workflow = state.data.workflows[0];
  const step = workflow.steps[0];

  // Voice MUST be blocked
  const voiceAttempt = buildWorkflowApprovalPayload({
    workflow,
    step,
    confirmed: true,
    triggerSource: "voice",
  });
  assert.deepEqual(voiceAttempt, { ok: false, error: "voice_approval_forbidden" });

  // Non-click / automated triggers MUST be blocked
  const autoAttempt = buildWorkflowApprovalPayload({
    workflow,
    step,
    confirmed: true,
    triggerSource: "auto",
  });
  assert.deepEqual(autoAttempt, { ok: false, error: "explicit_click_required" });

  // Unconfirmed click MUST be blocked
  const unconfirmed = buildWorkflowApprovalPayload({
    workflow,
    step,
    confirmed: false,
    triggerSource: "ui_click",
  });
  assert.deepEqual(unconfirmed, { ok: false, error: "approval_confirmation_required" });

  // Invalid SHA-256 MUST be blocked
  const badDigest = buildWorkflowApprovalPayload({
    workflow,
    step: { ...step, approval_sha256: "not-a-sha256" },
    confirmed: true,
    triggerSource: "ui_click",
  });
  assert.deepEqual(badDigest, { ok: false, error: "approval_digest_invalid" });

  // Non-awaiting step MUST be blocked
  const wrongState = buildWorkflowApprovalPayload({
    workflow,
    step: { ...step, state: "succeeded" },
    confirmed: true,
    triggerSource: "ui_click",
  });
  assert.deepEqual(wrongState, { ok: false, error: "workflow_step_not_awaiting_approval" });

  // Exact valid UI click succeeds
  const valid = buildWorkflowApprovalPayload({
    workflow,
    step,
    confirmed: true,
    triggerSource: "ui_click",
  });
  assert.equal(valid.ok, true);
  assert.equal(valid.url, `/api/v1/workflows/${VALID_WF_ID}/steps/${VALID_STEP_ID}/approve`);
  assert.deepEqual(valid.body, { sha256: VALID_SHA256, confirmed: true });
});

test("buildEngineeringAuthorizationPayload fails closed on voice triggers", () => {
  const job = makePopulatedState().data.engineeringJobs[0];
  assert.deepEqual(
    buildEngineeringAuthorizationPayload({ job, confirmed: true, triggerSource: "voice" }),
    { ok: false, error: "voice_approval_forbidden" },
  );
  const ok = buildEngineeringAuthorizationPayload({ job, confirmed: true, triggerSource: "ui_click" });
  assert.equal(ok.ok, true);
  assert.deepEqual(ok.body, { plan_sha256: VALID_SHA256, confirmed: true });
});

test("pendingApprovals aggregates workflow steps, engineering jobs, and memory candidates", () => {
  const items = pendingApprovals(makePopulatedState());
  assert.equal(items.length, 3);
  assert.ok(items.every((item) => item.voiceAllowed === false));
  assert.equal(canCancelRun({ state: "running" }), true);
  assert.equal(canCancelRun({ state: "completed" }), false);
});

// ---- 6. Sanitization, Safe Paths & Diff Parsing ----
test("sanitizeText, safeSameOriginPath, mapErrorMessage, and parseUnifiedDiffLines", () => {
  assert.equal(sanitizeText("hello\u0000\u0007world\nnext"), "helloworld\nnext");
  assert.equal(sanitizeText("x".repeat(50), 10).length, 10);

  assert.equal(safeSameOriginPath("/api/v1/workflows"), "/api/v1/workflows");
  assert.equal(safeSameOriginPath("https://evil.example/api/v1/chat"), null);
  assert.equal(safeSameOriginPath("//evil.example/x"), null);
  assert.equal(safeSameOriginPath("javascript:alert(1)"), null);

  assert.match(mapErrorMessage("voice_approval_forbidden", "en"), /voice/i);
  assert.match(mapErrorMessage("voice_approval_forbidden", "ar"), /الصوت/);

  const diff = [
    "diff --git a/x.py b/x.py",
    "@@ -1,2 +1,2 @@",
    "-old line",
    "+new line <script>alert(1)</script>",
    " unchanged",
  ].join("\n");
  const lines = parseUnifiedDiffLines(diff);
  assert.deepEqual(lines.map((l) => l.kind), ["meta", "hunk", "del", "add", "ctx"]);
  assert.equal(lines[3].text, "+new line <script>alert(1)</script>");
});

// ---- 7. API Adapter CSRF & Fail-Closed Guard ----
test("v1-api attaches X-Jarvis-CSRF on mutations, omits on pair, and blocks voice approval before fetch", async () => {
  const calls = [];
  const mockFetch = async (url, init) => {
    calls.push({ url, init });
    return {
      ok: true,
      status: 200,
      headers: { get: () => "application/json" },
      json: async () => ({ authenticated: true, csrf_token: "tok-123" }),
    };
  };

  const api = createV1Api({
    fetchImpl: mockFetch,
    getCsrfToken: () => "tok-123",
  });

  // Pair omits X-Jarvis-CSRF
  await api.pair("secret-code");
  assert.equal(calls[0].url, "/api/v1/session/pair");
  assert.equal(calls[0].init.headers["X-Jarvis-CSRF"], undefined);
  assert.equal(calls[0].init.credentials, "same-origin");

  // Mutating request includes X-Jarvis-CSRF
  await api.createWorkflowFromGoal("Summarize repository");
  assert.equal(calls[1].url, "/api/v1/workflows/from-message");
  assert.equal(calls[1].init.headers["X-Jarvis-CSRF"], "tok-123");

  // Cross-origin URL rejected before fetch
  await assert.rejects(
    () => api.request("GET", "https://attacker.example/api/v1/session"),
    (err) => err instanceof JarvisApiError && err.code === "cross_origin_rejected",
  );
  assert.equal(calls.length, 2);

  // Voice approval rejected BEFORE fetch is invoked
  const wf = makePopulatedState().data.workflows[0];
  await assert.rejects(
    () => api.approveWorkflowStep({
      workflow: wf,
      step: wf.steps[0],
      confirmed: true,
      triggerSource: "voice",
    }),
    (err) => err instanceof JarvisApiError && err.code === "voice_approval_forbidden",
  );
  assert.equal(calls.length, 2);

  // Explicit click approval hits exact URL with X-Jarvis-CSRF & digest body
  await api.approveWorkflowStep({
    workflow: wf,
    step: wf.steps[0],
    confirmed: true,
    triggerSource: "ui_click",
  });
  assert.equal(calls.length, 3);
  assert.equal(calls[2].url, `/api/v1/workflows/${VALID_WF_ID}/steps/${VALID_STEP_ID}/approve`);
  assert.equal(calls[2].init.headers["X-Jarvis-CSRF"], "tok-123");
  assert.deepEqual(JSON.parse(calls[2].init.body), { sha256: VALID_SHA256, confirmed: true });
});

// ---- 8. Concrete Sanitized Approval Card Previews ----
test("extractApprovalPreviewLines builds sanitized concrete previews for all consequential step kinds and memory candidates", () => {
  const mkWf = (stepKind, args, result = {}) => ({
    id: VALID_WF_ID,
    goal: "Execute action",
    steps: [
      {
        id: VALID_STEP_ID,
        step_key: `step_${stepKind}`,
        step_kind: stepKind,
        state: "awaiting_approval",
        approval_sha256: VALID_SHA256,
        arguments: args,
        result,
      },
    ],
  });

  // file.mutate
  const fileWf = mkWf(
    "file.mutate",
    { operation: "write", root_id: "root-1", relative_path: "notes/todo.md\u0007" },
    {
      file_preview: { operation: "write", root_id: "root-1", relative_path: "notes/todo.md" },
      recovery_preview: { restore_operation: "delete", before_exists: false, reversible: true },
    },
  );
  const fileCard = buildApprovalCardModel(fileWf, fileWf.steps[0]);
  assert.ok(fileCard.previewLines.some((l) => l.label === "Operation" && l.value === "write"));
  assert.ok(fileCard.previewLines.some((l) => l.label === "Root / Path" && l.value === "root-1:notes/todo.md"));
  assert.ok(fileCard.previewLines.some((l) => l.label === "Recovery" && l.value.includes("delete") && l.value.includes("reversible")));

  // browser.action
  const browserWf = mkWf(
    "browser.action",
    { origin: "https://example.org", url: "https://example.org/docs", steps_json: JSON.stringify([{ action: "click" }, { action: "read" }]) },
    { origin: "https://example.org", url: "https://example.org/docs", step_count: 2 },
  );
  const browserCard = buildApprovalCardModel(browserWf, browserWf.steps[0]);
  assert.ok(browserCard.previewLines.some((l) => l.label === "Origin" && l.value === "https://example.org"));
  assert.ok(browserCard.previewLines.some((l) => l.label === "URL" && l.value === "https://example.org/docs"));
  assert.ok(browserCard.previewLines.some((l) => l.label === "Steps" && l.value === "2"));

  // app.action
  const appWf = mkWf(
    "app.action",
    { application_id: "notepad", operation: "close", process_id: "4321" },
    { action_kind: "application", application_id: "notepad", operation: "close" },
  );
  const appCard = buildApprovalCardModel(appWf, appWf.steps[0]);
  assert.ok(appCard.previewLines.some((l) => l.label === "Kind" && l.value === "application"));
  assert.ok(appCard.previewLines.some((l) => l.label === "Operation" && l.value === "close"));
  assert.ok(appCard.previewLines.some((l) => l.label === "Target" && l.value.includes("notepad") && l.value.includes("4321")));

  // external_delegation
  const extWf = mkWf(
    "external_delegation",
    { provider_id: "t3-code", model: "gpt-5", execution_mode: "read_only_analysis", allow_billable: "true" },
    {
      provider_name: "t3-code",
      model: "gpt-5",
      execution_mode: "read_only_analysis",
      disclosure: { privacy_boundary: "external_authorized", context_char_count: 1200, allowed_paths: ["src/a.py"], billable: true },
      billable: true,
    },
  );
  const extCard = buildApprovalCardModel(extWf, extWf.steps[0]);
  assert.ok(extCard.previewLines.some((l) => l.label === "Provider" && l.value === "t3-code"));
  assert.ok(extCard.previewLines.some((l) => l.label === "Model" && l.value === "gpt-5"));
  assert.ok(extCard.previewLines.some((l) => l.label === "Execution mode" && l.value === "read_only_analysis"));
  assert.ok(extCard.previewLines.some((l) => l.label === "Disclosure" && l.value.includes("1200 chars") && l.value.includes("src/a.py")));
  assert.ok(extCard.previewLines.some((l) => l.label === "Billable" && l.value === "yes"));

  // github_delivery
  const ghWf = mkWf(
    "github_delivery",
    { repository_id: "octo/repo", branch: "feature/x", base_branch: "main", pull_request_title: "Draft: <img src=x onerror=alert(1)>\u0000" },
    {
      plan: { repository_id: "octo/repo", branch: "feature/x", pull_request_title: "Draft: <img src=x onerror=alert(1)>\u0000" },
      base_branch: "main",
    },
  );
  const ghCard = buildApprovalCardModel(ghWf, ghWf.steps[0]);
  assert.ok(ghCard.previewLines.some((l) => l.label === "Repository" && l.value === "octo/repo"));
  assert.ok(ghCard.previewLines.some((l) => l.label === "Branch" && l.value === "feature/x"));
  assert.ok(ghCard.previewLines.some((l) => l.label === "Base branch" && l.value === "main"));
  const prTitle = ghCard.previewLines.find((l) => l.label === "PR title");
  assert.ok(prTitle);
  assert.equal(prTitle.value, "Draft: <img src=x onerror=alert(1)>");

  // memory_candidate
  const memLines = extractApprovalPreviewLines({
    kind: "memory_candidate",
    goal: "User prefers\u0007 concise summaries",
  });
  assert.deepEqual(memLines, [{ label: "Content preview", value: "User prefers concise summaries" }]);
});
