/**
 * Jarvis V1 Unified Conversational Shell controller.
 *
 * Security invariants:
 * - Strict CSP clean: zero inline scripts/styles, zero iframes, zero innerHTML.
 * - All untrusted backend/model/file text is rendered via textContent.
 * - Approvals require an explicit click on a digest-bound button
 *   (`triggerSource: "ui_click"`, `confirmed: true`). Voice NEVER authorizes approvals.
 */

import { createGalaxyStage } from "./galaxy-stage.mjs";
import { createV1Api } from "./v1-api.mjs";
import {
  DESTINATIONS,
  GRAPH_CATEGORIES,
  INSPECTOR_TABS,
  buildApprovalCardModel,
  buildGalaxyGraph,
  canCancelRun,
  coreStateLabelKey,
  createInitialState,
  extractApprovalPreviewLines,
  extractEngineeringPlanScope,
  filterGalaxyNodes,
  findPendingWorkflowStep,
  getComposerPlaceholder,
  getDraft,
  mapErrorMessage,
  parseUnifiedDiffLines,
  pendingApprovals,
  sanitizeText,
  setComposerMode,
  setDestination,
  setDraft,
  setInspectorTab,
  setLanguage,
  setProjectScope,
  setWorkspaceScope,
  t,
  toggleContextNode,
} from "./v1-state.mjs";

const PREFS_KEY = "jarvis-v1-shell-prefs";

const $ = (id) => document.getElementById(id);

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function loadPrefs() {
  try {
    const raw = localStorage.getItem(PREFS_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch {
    return {};
  }
}

function savePrefs(state) {
  try {
    localStorage.setItem(PREFS_KEY, JSON.stringify({
      language: state.language,
      sidebarPinned: state.shell.sidebarPinned,
      edgeReveal: state.shell.edgeReveal,
      reducedMotion: state.shell.reducedMotion,
      showCore: state.shell.showCore,
    }));
  } catch {
    // Ignore storage quota or private-mode errors
  }
}

// ---- Boot state & API ----
let state = createInitialState();
const savedPrefs = loadPrefs();
if (savedPrefs.language === "ar") state = setLanguage(state, "ar");
if (typeof savedPrefs.sidebarPinned === "boolean") {
  state.shell.sidebarPinned = savedPrefs.sidebarPinned;
  state.shell.sidebarOpen = savedPrefs.sidebarPinned;
}
if (typeof savedPrefs.edgeReveal === "boolean") state.shell.edgeReveal = savedPrefs.edgeReveal;
if (typeof savedPrefs.reducedMotion === "boolean") state.shell.reducedMotion = savedPrefs.reducedMotion;
if (typeof savedPrefs.showCore === "boolean") state.shell.showCore = savedPrefs.showCore;

const scrollByDest = new Map();
let hoverTimers = { side: null, top: null };
let hoverState = { side: false, top: false };
let mediaRecorder = null;
let audioChunks = [];

const api = createV1Api({
  getCsrfToken: () => state.session.csrfToken,
});

const galaxyStage = createGalaxyStage($("galaxy-canvas-host"), {
  onSelectNode: (nodeId) => {
    state = { ...state, selectedNodeId: nodeId };
    renderGalaxy();
    renderInspector();
  },
});

// ---- Rendering helpers ----
function setStatus(message, isError = false) {
  state = {
    ...state,
    composer: {
      ...state.composer,
      statusMessage: sanitizeText(message, 240),
      statusIsError: Boolean(isError),
    },
  };
  const elStatus = $("composer-status");
  elStatus.textContent = state.composer.statusMessage;
  elStatus.classList.toggle("is-error", state.composer.statusIsError);
}

function setCoreState(next) {
  state = { ...state, coreState: next };
  const core = $("jarvis-core");
  core.dataset.state = next;
  $("core-state-label").textContent = t(coreStateLabelKey(next), state.language);
}

function applyTranslations() {
  document.documentElement.lang = state.language;
  document.documentElement.dir = state.dir;
  document.querySelectorAll("[data-i18n]").forEach((node) => {
    node.textContent = t(node.dataset.i18n, state.language);
  });
  $("lang-toggle").textContent = t("languageSwitch", state.language);
  $("global-search").placeholder = t("searchPlaceholder", state.language);
  $("side-edge").setAttribute("aria-label", t("toggleSidebar", state.language));
  $("top-edge").setAttribute("aria-label", t("toggleToolbar", state.language));
  $("toolbar-close").setAttribute("aria-label", t("closeToolbar", state.language));
  $("pin-sidebar").setAttribute(
    "aria-label",
    state.shell.sidebarPinned ? t("unpinSidebar", state.language) : t("pinSidebar", state.language),
  );
  $("composer-input").placeholder = getComposerPlaceholder(state);
  $("core-state-label").textContent = t(coreStateLabelKey(state.coreState), state.language);
}

function applyShellChrome() {
  const shellEl = $("shell");
  const sideVisible = state.shell.sidebarOpen || state.shell.sidebarPinned || hoverState.side;
  const topVisible = state.shell.toolbarOpen || hoverState.top;
  shellEl.dataset.side = String(sideVisible);
  shellEl.dataset.top = String(topVisible);
  $("sidebar").inert = !sideVisible;
  $("toolbar").inert = !topVisible;
  $("side-edge").setAttribute("aria-expanded", String(sideVisible));
  $("top-edge").setAttribute("aria-expanded", String(topVisible));
  $("pin-sidebar").setAttribute("aria-pressed", String(state.shell.sidebarPinned));
  $("pref-pin-sidebar").checked = state.shell.sidebarPinned;
  $("pref-edge-reveal").checked = state.shell.edgeReveal;
  $("pref-reduced-motion").checked = state.shell.reducedMotion;
  $("pref-show-core").checked = state.shell.showCore;
  document.body.classList.toggle("reduce-motion", state.shell.reducedMotion);
  $("core-presence").hidden = !state.shell.showCore;
}

function renderSessionChrome() {
  const pill = $("session-pill");
  pill.dataset.state = state.session.authenticated ? "paired" : "unpaired";
  pill.textContent = state.session.authenticated
    ? t("paired", state.language)
    : t("unpaired", state.language);
  $("pair-open-btn").hidden = state.session.authenticated;
  $("sign-out-btn").hidden = !state.session.authenticated;
  $("galaxy-pair-cta").hidden = state.session.authenticated;
  $("composer-input").disabled = !state.session.authenticated || state.composer.busy;
  $("composer-send-btn").disabled = !state.session.authenticated || state.composer.busy;
  $("voice-ptt-btn").disabled = !state.session.authenticated;
  $("composer-input").placeholder = getComposerPlaceholder(state);
}

function renderScopeSelectors() {
  const wsSelect = $("workspace-select");
  wsSelect.replaceChildren();
  const globalOpt = el("option", null, t("noWorkspace", state.language));
  globalOpt.value = "";
  wsSelect.append(globalOpt);
  for (const ws of state.data.workspaces) {
    if (!ws || typeof ws.id !== "string") continue;
    const opt = el("option", null, sanitizeText(ws.name, 120));
    opt.value = ws.id;
    opt.dir = "auto";
    wsSelect.append(opt);
  }
  wsSelect.value = state.scope.workspaceId || "";
  wsSelect.disabled = !state.session.authenticated;

  const projSelect = $("project-select");
  projSelect.replaceChildren();
  const allOpt = el("option", null, t("allProjects", state.language));
  allOpt.value = "";
  projSelect.append(allOpt);
  for (const proj of state.data.projects) {
    if (!proj || typeof proj.id !== "string") continue;
    const opt = el("option", null, sanitizeText(proj.name || proj.title || proj.id, 120));
    opt.value = proj.id;
    opt.dir = "auto";
    projSelect.append(opt);
  }
  projSelect.value = state.scope.projectId || "";
  projSelect.disabled = !state.session.authenticated || !state.data.projects.length;

  const scopeText = state.scope.kind === "project" && state.scope.projectName
    ? `${state.scope.workspaceName} / ${state.scope.projectName}`
    : state.scope.workspaceName
      ? state.scope.workspaceName
      : t("globalScope", state.language);
  $("scope-chip").textContent = scopeText;
  $("conv-scope-subtitle").textContent = scopeText;

  // Pinned shortcuts from real workspaces/projects
  const pinnedNav = $("pinned-nav");
  pinnedNav.replaceChildren();
  for (const proj of state.data.projects.slice(0, 5)) {
    const btn = el("button", "nav-btn", sanitizeText(proj.name || proj.title || "Project", 80));
    btn.type = "button";
    btn.dir = "auto";
    btn.addEventListener("click", () => {
      state = setProjectScope(state, proj.id);
      navigateTo("projects");
      renderAll();
    });
    pinnedNav.append(btn);
  }
}

function renderScopePathsBox(scope) {
  const grid = el("div", "scope-grid");
  const buckets = [
    { cls: "ro", label: t("scopeReadOnly", state.language), paths: scope.read_only_context_paths },
    { cls: "rw", label: t("scopeWritable", state.language), paths: scope.writable_paths },
    { cls: "new", label: t("scopeCreatable", state.language), paths: scope.creatable_paths },
  ];
  for (const bucket of buckets) {
    const box = el("div", `scope-bucket ${bucket.cls}`);
    box.append(el("h4", null, bucket.label));
    if (!bucket.paths.length) {
      box.append(el("p", "muted small-copy", t("scopeEmpty", state.language)));
    } else {
      const ul = el("ul", "path-list");
      for (const path of bucket.paths) {
        const li = el("li", null, sanitizeText(path, 512));
        li.dir = "ltr";
        ul.append(li);
      }
      box.append(ul);
    }
    grid.append(box);
  }
  return grid;
}

function buildApprovalCardElement(card) {
  const wrap = el("article", "record-card is-approval");
  const header = el("div", "card-header");
  const title = el(
    "h3",
    "card-title",
    `${t("approvalCardTitle", state.language)}: ${sanitizeText(card.stepKey || card.goal || card.kind, 120)}`,
  );
  title.dir = "auto";
  header.append(title, el("span", "state-badge awaiting_approval", card.kind));
  wrap.append(header);

  if (card.goal) {
    const goalP = el("p", "small-copy muted", sanitizeText(card.goal, 400));
    goalP.dir = "auto";
    wrap.append(goalP);
  }

  const previewLines = Array.isArray(card.previewLines) && card.previewLines.length
    ? card.previewLines
    : extractApprovalPreviewLines(card);
  if (previewLines.length) {
    const previewList = el("dl", "approval-preview");
    for (const item of previewLines) {
      const row = el("div", "kv-item");
      row.append(el("dt", "small-copy muted", sanitizeText(item.label, 80)));
      const val = el("dd", "small-copy", sanitizeText(item.value, 400));
      val.dir = "auto";
      row.append(val);
      previewList.append(row);
    }
    wrap.append(previewList);
  }

  if (card.scope && (
    card.scope.read_only_context_paths.length
    || card.scope.writable_paths.length
    || card.scope.creatable_paths.length
  )) {
    wrap.append(renderScopePathsBox(card.scope));
  }

  if (card.sha256) {
    const digest = el("p", "digest-line", `${t("approvalDigestLabel", state.language)}: ${card.sha256}`);
    digest.dir = "ltr";
    wrap.append(digest);
  }

  wrap.append(el("p", "warning-banner small-copy", t("approvalClickOnly", state.language)));

  const actions = el("div", "card-actions");
  if (card.kind === "workflow_step") {
    const approveBtn = el("button", "action-btn", t("approveExact", state.language));
    approveBtn.type = "button";
    approveBtn.addEventListener("click", async () => {
      const wf = state.data.workflows.find((w) => w.id === card.workflowId);
      const step = wf?.steps?.find((s) => s.id === card.stepId);
      if (!wf || !step) return;
      approveBtn.disabled = true;
      await handleApproveWorkflowStep(wf, step);
    });
    const cancelBtn = el("button", "action-btn danger-btn", t("cancelRun", state.language));
    cancelBtn.type = "button";
    cancelBtn.addEventListener("click", async () => {
      cancelBtn.disabled = true;
      await handleWorkflowAction(card.workflowId, "cancel");
    });
    actions.append(approveBtn, cancelBtn);
  } else if (card.kind === "engineering_job") {
    const authBtn = el("button", "action-btn", t("approveExact", state.language));
    authBtn.type = "button";
    authBtn.addEventListener("click", async () => {
      const job = state.data.engineeringJobs.find((j) => j.id === card.jobId);
      if (!job) return;
      authBtn.disabled = true;
      await handleAuthorizeEngineeringJob(job);
    });
    const cancelBtn = el("button", "action-btn danger-btn", t("cancelRun", state.language));
    cancelBtn.type = "button";
    cancelBtn.addEventListener("click", async () => {
      cancelBtn.disabled = true;
      await handleCancelEngineeringJob(card.jobId);
    });
    actions.append(authBtn, cancelBtn);
  }
  wrap.append(actions);
  return wrap;
}

function renderApprovalsBadgeAndBanner() {
  const pending = pendingApprovals(state);
  const badge = $("approvals-count");
  badge.textContent = String(pending.length);
  badge.hidden = pending.length === 0;

  const banner = $("inline-approval-banner");
  if (!pending.length) {
    banner.hidden = true;
    banner.replaceChildren();
  } else {
    banner.hidden = false;
    const text = el(
      "span",
      "small-copy",
      `${pending.length} · ${t("approvalCardTitle", state.language)}: ${sanitizeText(pending[0].stepKey || pending[0].goal, 60)}`,
    );
    const openBtn = el("button", "action-btn small-btn", t("approvals", state.language));
    openBtn.type = "button";
    openBtn.addEventListener("click", () => openApprovalsDialog());
    banner.replaceChildren(text, openBtn);
  }
}

function renderGalaxy() {
  const graph = buildGalaxyGraph(state);
  const visibleNodes = filterGalaxyNodes(graph.nodes, {
    query: state.searchQuery,
    categoryFilters: state.categoryFilters,
  });
  const visibleSet = new Set(visibleNodes.map((n) => n.id));
  const visibleEdges = graph.edges.filter((e) => visibleSet.has(e.from) && visibleSet.has(e.to));

  galaxyStage.render({
    nodes: visibleNodes,
    edges: visibleEdges,
    selectedNodeId: state.selectedNodeId,
  });

  $("galaxy-empty-overlay").hidden = visibleNodes.length > 0;
  $("explore-count").textContent = String(visibleNodes.length);

  const list = $("explore-list");
  list.replaceChildren();
  for (const node of visibleNodes) {
    const li = el("li");
    const btn = el("button", "node-row-btn");
    btn.type = "button";
    btn.setAttribute("aria-selected", String(node.id === state.selectedNodeId));
    btn.append(el("span", `cat-dot ${node.category}`), el("span", null, node.label));
    btn.dir = "auto";
    btn.addEventListener("click", () => {
      state = { ...state, selectedNodeId: node.id };
      renderGalaxy();
      renderInspector();
    });
    li.append(btn);
    list.append(li);
  }

  // Category filter chips
  const chips = $("filter-chips");
  chips.replaceChildren();
  for (const cat of GRAPH_CATEGORIES) {
    const active = state.categoryFilters[cat] !== false;
    const chip = el("button", "filter-chip");
    chip.type = "button";
    chip.setAttribute("aria-pressed", String(active));
    chip.append(el("span", `cat-dot ${cat}`), el("span", null, t(`cat_${cat}`, state.language)));
    chip.addEventListener("click", () => {
      state = {
        ...state,
        categoryFilters: { ...state.categoryFilters, [cat]: !active },
      };
      renderGalaxy();
    });
    chips.append(chip);
  }
}

function renderInspector() {
  const graph = buildGalaxyGraph(state);
  const node = graph.nodes.find((n) => n.id === state.selectedNodeId) || null;
  $("inspector-empty").hidden = Boolean(node);
  $("inspector-content").hidden = !node;
  if (!node) return;

  $("inspector-title").textContent = node.label;
  $("inspector-subtitle").textContent = `${t(`cat_${node.category}`, state.language)} · ${node.subtitle}`;

  for (const tab of INSPECTOR_TABS) {
    const selected = state.inspectorTab === tab;
    $(`tab-btn-${tab}`).setAttribute("aria-selected", String(selected));
    $(`tab-panel-${tab}`).hidden = !selected;
  }

  const overview = $("tab-panel-overview");
  overview.replaceChildren();
  overview.append(el("p", "small-copy muted", `${node.category} · ${node.subtitle}`));
  if (node.hasPendingApproval) {
    overview.append(el("p", "warning-banner small-copy", t("approvalCardTitle", state.language)));
  }

  const rels = $("tab-panel-relationships");
  rels.replaceChildren();
  const connected = graph.edges.filter((e) => e.from === node.id || e.to === node.id);
  if (!connected.length) {
    rels.append(el("p", "muted small-copy", t("scopeEmpty", state.language)));
  } else {
    for (const edge of connected) {
      const otherId = edge.from === node.id ? edge.to : edge.from;
      const other = graph.nodes.find((n) => n.id === otherId);
      if (!other) continue;
      const row = el("button", "node-row-btn", `${edge.kind} → ${other.label}`);
      row.type = "button";
      row.dir = "auto";
      row.addEventListener("click", () => {
        state = { ...state, selectedNodeId: other.id };
        galaxyStage.focusNode(other.id);
        renderGalaxy();
        renderInspector();
      });
      rels.append(row);
    }
  }
}

function renderContextChips() {
  const host = $("context-chips");
  host.replaceChildren();
  if (!state.composer.attachedContextNodeIds.length) return;
  const graph = buildGalaxyGraph(state);
  for (const nodeId of state.composer.attachedContextNodeIds) {
    const node = graph.nodes.find((n) => n.id === nodeId);
    const label = node ? node.label : nodeId;
    const chip = el("button", "ctx-chip", `× ${sanitizeText(label, 48)}`);
    chip.type = "button";
    chip.addEventListener("click", () => {
      state = toggleContextNode(state, nodeId);
      renderContextChips();
    });
    host.append(chip);
  }
}

function renderConversations() {
  const log = $("conversation-log");
  log.replaceChildren();
  if (!state.messages.length) {
    log.append(el("p", "muted empty-hint", t("emptyConversation", state.language)));
    return;
  }
  for (const msg of state.messages) {
    const card = el("article", `msg-card ${msg.role}`);
    card.append(el("span", "msg-role", msg.role === "user" ? "You" : "Jarvis"));
    const body = el("p", "msg-body", sanitizeText(msg.text, 8000));
    body.dir = "auto";
    card.append(body);
    if (msg.workflow) {
      const pendingStep = findPendingWorkflowStep(msg.workflow);
      if (pendingStep) {
        const approvalModel = buildApprovalCardModel(msg.workflow, pendingStep);
        if (approvalModel) card.append(buildApprovalCardElement(approvalModel));
      }
    }
    log.append(card);
  }
}

function renderProjects() {
  const projList = $("projects-list");
  projList.replaceChildren();
  if (!state.data.projects.length) {
    projList.append(el("p", "muted", t("noProjectsYet", state.language)));
  } else {
    for (const proj of state.data.projects) {
      const card = el("article", "record-card");
      const header = el("div", "card-header");
      const title = el("h3", "card-title", sanitizeText(proj.name || proj.title || "Project", 140));
      title.dir = "auto";
      header.append(title, el("span", "state-badge", sanitizeText(proj.status || "active", 32)));
      card.append(header);
      if (proj.description) {
        const desc = el("p", "small-copy muted", sanitizeText(proj.description, 260));
        desc.dir = "auto";
        card.append(desc);
      }
      const actions = el("div", "card-actions");
      const focusBtn = el("button", "quiet-btn small-btn", t("focusNode", state.language));
      focusBtn.type = "button";
      focusBtn.addEventListener("click", () => {
        state = setProjectScope(state, proj.id);
        renderScopeSelectors();
        renderGalaxy();
      });
      actions.append(focusBtn);
      card.append(actions);
      projList.append(card);
    }
  }

  const tasksList = $("tasks-list");
  tasksList.replaceChildren();
  if (!state.data.tasks.length) {
    tasksList.append(el("p", "muted", t("noTasksYet", state.language)));
  } else {
    for (const task of state.data.tasks) {
      const card = el("article", "record-card");
      const header = el("div", "card-header");
      header.append(
        el("h3", "card-title", sanitizeText(task.title || task.objective || "Task", 160)),
        el("span", "state-badge", sanitizeText(task.status || task.state || "open", 32)),
      );
      card.append(header);
      tasksList.append(card);
    }
  }
}

function renderDiffViewer(artifacts) {
  const viewer = $("diff-viewer");
  viewer.replaceChildren();
  if (!Array.isArray(artifacts) || !artifacts.length) {
    viewer.hidden = true;
    return;
  }
  viewer.hidden = false;
  for (const artifact of artifacts) {
    const heading = el("div", "diff-line meta", `${sanitizeText(artifact.path, 260)} · SHA-256 ${sanitizeText(artifact.sha256, 64)}`);
    viewer.append(heading);
    let decoded = "";
    try {
      const bytes = Uint8Array.from(atob(artifact.content_base64 || ""), (c) => c.charCodeAt(0));
      decoded = new TextDecoder().decode(bytes);
    } catch {
      decoded = String(artifact.diff || "");
    }
    for (const line of parseUnifiedDiffLines(decoded)) {
      viewer.append(el("div", `diff-line ${line.kind}`, line.text));
    }
  }
}

function renderAutomations() {
  const wfList = $("workflows-list");
  wfList.replaceChildren();
  if (!state.data.workflows.length) {
    wfList.append(el("p", "muted", t("noWorkflowsYet", state.language)));
  } else {
    for (const wf of state.data.workflows) {
      const card = el("article", "record-card");
      const header = el("div", "card-header");
      const title = el("h3", "card-title", sanitizeText(wf.goal, 200));
      title.dir = "auto";
      header.append(title, el("span", `state-badge ${sanitizeText(wf.state, 32)}`, sanitizeText(wf.state, 32)));
      card.append(header);

      const pendingStep = findPendingWorkflowStep(wf);
      if (pendingStep) {
        const model = buildApprovalCardModel(wf, pendingStep);
        if (model) card.append(buildApprovalCardElement(model));
      }

      if (Array.isArray(wf.steps)) {
        for (const step of wf.steps) {
          const stepRow = el("div", "kv-item");
          stepRow.append(
            el("small", null, `${sanitizeText(step.step_key, 64)} · ${sanitizeText(step.step_kind, 64)}`),
            el("span", `state-badge ${sanitizeText(step.state, 32)}`, sanitizeText(step.state, 32)),
          );
          const scope = extractEngineeringPlanScope(step);
          if (scope.read_only_context_paths.length || scope.writable_paths.length || scope.creatable_paths.length) {
            stepRow.append(renderScopePathsBox(scope));
          }
          card.append(stepRow);
        }
      }

      const actions = el("div", "card-actions");
      if (canCancelRun(wf)) {
        if (wf.state === "paused") {
          const resumeBtn = el("button", "quiet-btn small-btn", t("resumeRun", state.language));
          resumeBtn.type = "button";
          resumeBtn.addEventListener("click", () => handleWorkflowAction(wf.id, "resume"));
          actions.append(resumeBtn);
        } else if (wf.state === "running") {
          const pauseBtn = el("button", "quiet-btn small-btn", t("pauseRun", state.language));
          pauseBtn.type = "button";
          pauseBtn.addEventListener("click", () => handleWorkflowAction(wf.id, "pause"));
          actions.append(pauseBtn);
        }
        const cancelBtn = el("button", "action-btn danger-btn small-btn", t("cancelRun", state.language));
        cancelBtn.type = "button";
        cancelBtn.addEventListener("click", () => handleWorkflowAction(wf.id, "cancel"));
        actions.append(cancelBtn);
      }
      if (actions.childNodes.length) card.append(actions);
      wfList.append(card);
    }
  }

  const jobsList = $("engineering-jobs-list");
  jobsList.replaceChildren();
  for (const job of state.data.engineeringJobs) {
    const card = el("article", "record-card");
    const header = el("div", "card-header");
    header.append(
      el("h3", "card-title", sanitizeText(job.objective, 180)),
      el("span", `state-badge ${sanitizeText(job.state, 32)}`, sanitizeText(job.state, 32)),
    );
    card.append(header);
    const scope = extractEngineeringPlanScope(job);
    if (scope.read_only_context_paths.length || scope.writable_paths.length || scope.creatable_paths.length) {
      card.append(renderScopePathsBox(scope));
    }
    if (job.state === "completed") {
      const diffBtn = el("button", "quiet-btn small-btn", t("patchDiffTitle", state.language));
      diffBtn.type = "button";
      diffBtn.addEventListener("click", () => loadJobArtifacts(job.id));
      card.append(diffBtn);
    }
    jobsList.append(card);
  }
  renderDiffViewer(state.data.activeJobArtifacts);
}

function renderKnowledge() {
  const repoList = $("repositories-list");
  repoList.replaceChildren();
  if (!state.data.repositories.length) {
    repoList.append(el("p", "muted", t("noRepositoriesYet", state.language)));
  } else {
    for (const repo of state.data.repositories) {
      const card = el("article", "record-card");
      card.append(
        el("h3", "card-title", sanitizeText(repo.name || repo.display_name || repo.path || "Repository", 140)),
        el("span", "state-badge", sanitizeText(repo.state || repo.status || "ready", 32)),
      );
      repoList.append(card);
    }
  }

  const memList = $("memories-list");
  memList.replaceChildren();
  if (!state.data.memoryCandidates.length) {
    memList.append(el("p", "muted", t("noMemoriesYet", state.language)));
  } else {
    for (const cand of state.data.memoryCandidates) {
      const card = el("article", "record-card");
      const content = el("p", "small-copy", sanitizeText(cand.content, 400));
      content.dir = "auto";
      card.append(
        el("span", "state-badge", sanitizeText(cand.state || cand.status || "pending", 32)),
        content,
      );
      memList.append(card);
    }
  }
}

function renderTools() {
  const list = $("skills-list");
  list.replaceChildren();
  if (!state.data.skills.length) {
    list.append(el("p", "muted", t("noSkillsYet", state.language)));
  } else {
    for (const skill of state.data.skills) {
      const card = el("article", "record-card");
      card.append(
        el("h3", "card-title", sanitizeText(skill.name || skill.title || skill.id, 120)),
        el("p", "small-copy muted", sanitizeText(skill.description || skill.summary || "", 240)),
      );
      list.append(card);
    }
  }
}

function renderSettingsStatus() {
  const intelBox = $("intelligence-summary");
  intelBox.replaceChildren();
  if (state.data.intelligence) {
    const item = el("div", "kv-item");
    item.append(
      el("small", null, "Active model"),
      el("span", null, sanitizeText(state.data.intelligence.active_model || state.session.model || "—", 80)),
    );
    const stateItem = el("div", "kv-item");
    stateItem.append(
      el("small", null, "Lifecycle"),
      el("span", null, sanitizeText(state.data.intelligence.lifecycle_state || "—", 60)),
    );
    intelBox.append(item, stateItem);
  }
  const voiceBox = $("voice-summary");
  voiceBox.replaceChildren();
  if (state.data.voice) {
    const item = el("div", "kv-item");
    item.append(
      el("small", null, "Local voice"),
      el("span", null, state.data.voice.available ? "Available" : "Unavailable"),
    );
    voiceBox.append(item);
  }
}

function renderAll() {
  applyTranslations();
  applyShellChrome();
  renderSessionChrome();
  renderScopeSelectors();
  renderApprovalsBadgeAndBanner();
  renderContextChips();
  renderGalaxy();
  renderInspector();
  renderConversations();
  renderProjects();
  renderAutomations();
  renderKnowledge();
  renderTools();
  renderSettingsStatus();
}

function navigateTo(destination) {
  if (!DESTINATIONS.includes(destination)) return;
  const prevPage = $(`view-${state.activeDestination}`);
  if (prevPage) scrollByDest.set(state.activeDestination, prevPage.scrollTop);
  state = setDestination(state, destination);

  for (const dest of DESTINATIONS) {
    $(`view-${dest}`).hidden = dest !== destination;
  }
  document.querySelectorAll("#destinations-nav [data-dest]").forEach((btn) => {
    if (btn.dataset.dest === destination) btn.setAttribute("aria-current", "page");
    else btn.removeAttribute("aria-current");
  });

  $("composer-input").value = getDraft(state);
  const nextPage = $(`view-${destination}`);
  if (nextPage) nextPage.scrollTop = scrollByDest.get(destination) || 0;
  if (window.matchMedia?.("(max-width: 600px)").matches && !state.shell.sidebarPinned) {
    state.shell.sidebarOpen = false;
    applyShellChrome();
  }
}

function openApprovalsDialog() {
  const host = $("approvals-inbox-list");
  host.replaceChildren();
  const pending = pendingApprovals(state);
  if (!pending.length) {
    host.append(el("p", "muted", t("noApprovalsPending", state.language)));
  } else {
    for (const card of pending) {
      host.append(buildApprovalCardElement(card));
    }
  }
  const dialog = $("approvals-dialog");
  if (!dialog.open) dialog.showModal();
}

// ---- Data loading ----
async function refreshWorkspaceData() {
  if (!state.session.authenticated) return;
  try {
    const wsRes = await api.listWorkspaces();
    state = {
      ...state,
      data: {
        ...state.data,
        workspaces: Array.isArray(wsRes.workspaces) ? wsRes.workspaces : [],
      },
    };
  } catch (err) {
    if (err.status === 401) {
      handleSessionLost();
      return;
    }
  }

  const [intelRes, voiceRes, skillsRes] = await Promise.allSettled([
    api.getIntelligenceStatus(),
    api.getVoiceStatus(),
    api.listSkills(),
  ]);
  state = {
    ...state,
    data: {
      ...state.data,
      intelligence: intelRes.status === "fulfilled" ? intelRes.value : state.data.intelligence,
      voice: voiceRes.status === "fulfilled" ? voiceRes.value : state.data.voice,
      skills: skillsRes.status === "fulfilled" && Array.isArray(skillsRes.value.skills)
        ? skillsRes.value.skills
        : state.data.skills,
    },
  };

  if (state.scope.workspaceId) {
    const [projRes, repoRes, wfRes, jobRes, taskRes, memRes] = await Promise.allSettled([
      api.listProjects(),
      api.listRepositories(),
      api.listWorkflows(),
      api.listEngineeringJobs(),
      api.listTasks(),
      api.listMemoryCandidates(),
    ]);
    state = {
      ...state,
      data: {
        ...state.data,
        projects: projRes.status === "fulfilled" && Array.isArray(projRes.value.projects) ? projRes.value.projects : [],
        repositories: repoRes.status === "fulfilled" && Array.isArray(repoRes.value.repositories) ? repoRes.value.repositories : [],
        workflows: wfRes.status === "fulfilled" && Array.isArray(wfRes.value.workflows) ? wfRes.value.workflows : [],
        engineeringJobs: jobRes.status === "fulfilled" && Array.isArray(jobRes.value.jobs) ? jobRes.value.jobs : [],
        tasks: taskRes.status === "fulfilled" && Array.isArray(taskRes.value.tasks) ? taskRes.value.tasks : [],
        memoryCandidates: memRes.status === "fulfilled" && Array.isArray(memRes.value.candidates) ? memRes.value.candidates : [],
      },
    };
  }
  renderAll();
}

async function loadJobArtifacts(jobId) {
  try {
    const res = await api.getEngineeringArtifacts(jobId);
    state = {
      ...state,
      activeJobId: jobId,
      data: { ...state.data, activeJobArtifacts: Array.isArray(res.artifacts) ? res.artifacts : [] },
    };
    renderDiffViewer(state.data.activeJobArtifacts);
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

function handleSessionLost() {
  state = {
    ...state,
    session: { authenticated: false, csrfToken: null, model: null, provider: null, persistencePaused: false },
  };
  state = setWorkspaceScope(state, null);
  renderAll();
}

async function checkInitialSession() {
  try {
    const session = await api.getSession();
    state = {
      ...state,
      session: {
        authenticated: Boolean(session.authenticated),
        csrfToken: session.csrf_token || null,
        model: session.model || null,
        provider: session.provider || null,
        persistencePaused: Boolean(session.persistence_paused),
      },
    };
    await refreshWorkspaceData();
    if (session.active_workspace_id) {
      state = setWorkspaceScope(state, session.active_workspace_id);
      await refreshWorkspaceData();
    }
  } catch {
    renderAll();
  }
}

// ---- Actions ----
async function handleApproveWorkflowStep(workflow, step) {
  setCoreState("thinking");
  try {
    const res = await api.approveWorkflowStep({
      workflow,
      step,
      confirmed: true,
      triggerSource: "ui_click",
    });
    const updated = res.workflow;
    if (updated) {
      state = {
        ...state,
        data: {
          ...state.data,
          workflows: state.data.workflows.map((w) => (w.id === updated.id ? updated : w)),
        },
      };
    }
    setStatus(`${t("approveExact", state.language)} · ${updated?.state || "ok"}`);
    if ($("approvals-dialog").open) openApprovalsDialog();
    renderAll();
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  } finally {
    setCoreState("idle");
  }
}

async function handleAuthorizeEngineeringJob(job) {
  setCoreState("thinking");
  try {
    const res = await api.authorizeEngineeringJob({
      job,
      confirmed: true,
      triggerSource: "ui_click",
    });
    const updated = res.job;
    if (updated) {
      state = {
        ...state,
        data: {
          ...state.data,
          engineeringJobs: state.data.engineeringJobs.map((j) => (j.id === updated.id ? updated : j)),
        },
      };
    }
    setStatus(`Authorized · ${updated?.state || "ok"}`);
    if ($("approvals-dialog").open) openApprovalsDialog();
    renderAll();
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  } finally {
    setCoreState("idle");
  }
}

async function handleCancelEngineeringJob(jobId) {
  try {
    const res = await api.cancelEngineeringJob(jobId);
    const updated = res.job;
    if (updated) {
      state = {
        ...state,
        data: {
          ...state.data,
          engineeringJobs: state.data.engineeringJobs.map((j) => (j.id === updated.id ? updated : j)),
        },
      };
    }
    renderAll();
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleWorkflowAction(runId, op) {
  try {
    const res = await api.workflowAction(runId, op);
    const updated = res.workflow;
    if (updated) {
      state = {
        ...state,
        data: {
          ...state.data,
          workflows: state.data.workflows.map((w) => (w.id === updated.id ? updated : w)),
        },
      };
    }
    renderAll();
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleComposerSubmit(event) {
  event.preventDefault();
  if (!state.session.authenticated || state.composer.busy) return;
  const text = $("composer-input").value.trim();
  if (!text) return;

  state = { ...state, composer: { ...state.composer, busy: true } };
  state = setDraft(state, "");
  $("composer-input").value = "";
  state = { ...state, messages: [...state.messages, { role: "user", text }] };
  renderSessionChrome();
  renderConversations();
  setCoreState("thinking");

  try {
    if (state.composer.mode === "workflow") {
      const res = await api.createWorkflowFromGoal(text, { autoRun: true });
      const wf = res.workflow;
      if (wf) {
        state = {
          ...state,
          data: { ...state.data, workflows: [wf, ...state.data.workflows.filter((w) => w.id !== wf.id)] },
          messages: [
            ...state.messages,
            { role: "assistant", text: `Workflow ${wf.state}: ${wf.goal}`, workflow: wf },
          ],
        };
      }
      navigateTo("automations");
      setStatus(`Workflow · ${wf?.state || "created"}`);
    } else {
      const res = await api.sendChat({
        message: text,
        mode: state.composer.mode,
      });
      const replyText = res.reply || res.response || res.message || JSON.stringify(res);
      const wf = res.workflow || null;
      if (wf) {
        state = {
          ...state,
          data: { ...state.data, workflows: [wf, ...state.data.workflows.filter((w) => w.id !== wf.id)] },
        };
      }
      state = {
        ...state,
        messages: [...state.messages, { role: "assistant", text: replyText, workflow: wf }],
      };
      if (state.activeDestination === "galaxy") navigateTo("conversations");
      setStatus("");
    }
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  } finally {
    state = { ...state, composer: { ...state.composer, busy: false } };
    setCoreState("idle");
    renderAll();
  }
}

async function togglePushToTalk() {
  const btn = $("voice-ptt-btn");
  if (state.voiceActive && mediaRecorder) {
    mediaRecorder.stop();
    state = { ...state, voiceActive: false };
    btn.setAttribute("aria-pressed", "false");
    setCoreState("thinking");
    return;
  }
  if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
    setStatus("Local microphone capture unavailable in this browser.", true);
    return;
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    audioChunks = [];
    mediaRecorder = new MediaRecorder(stream);
    mediaRecorder.addEventListener("dataavailable", (e) => {
      if (e.data && e.data.size > 0) audioChunks.push(e.data);
    });
    mediaRecorder.addEventListener("stop", async () => {
      stream.getTracks().forEach((tr) => tr.stop());
      const blob = new Blob(audioChunks, { type: "audio/wav" });
      try {
        const res = await api.transcribeVoice(blob, state.language);
        const transcript = sanitizeText(res.text || res.transcript || "", 2000);
        if (transcript) {
          // Security: Voice fills the composer only; NEVER triggers approvals.
          const input = $("composer-input");
          input.value = transcript;
          state = setDraft(state, transcript);
          input.focus();
          setStatus(t("voiceGuardNotice", state.language));
        }
      } catch (err) {
        setStatus(mapErrorMessage(err.code, state.language), true);
      } finally {
        setCoreState("idle");
      }
    });
    mediaRecorder.start();
    state = { ...state, voiceActive: true };
    btn.setAttribute("aria-pressed", "true");
    setCoreState("listening");
    setStatus(t("voiceGuardNotice", state.language));
  } catch {
    setStatus("Microphone permission denied.", true);
    setCoreState("idle");
  }
}

// ---- Wire DOM listeners ----
function bindEvents() {
  document.querySelectorAll("#destinations-nav [data-dest]").forEach((btn) => {
    btn.addEventListener("click", () => navigateTo(btn.dataset.dest));
  });

  $("lang-toggle").addEventListener("click", () => {
    state = setLanguage(state, state.language === "en" ? "ar" : "en");
    savePrefs(state);
    renderAll();
  });

  $("pin-sidebar").addEventListener("click", () => {
    state.shell.sidebarPinned = !state.shell.sidebarPinned;
    state.shell.sidebarOpen = state.shell.sidebarPinned;
    savePrefs(state);
    applyShellChrome();
  });

  $("side-edge").addEventListener("click", () => {
    state.shell.sidebarOpen = !state.shell.sidebarOpen;
    if (!state.shell.sidebarOpen) state.shell.sidebarPinned = false;
    savePrefs(state);
    applyShellChrome();
  });

  $("top-edge").addEventListener("click", () => {
    state.shell.toolbarOpen = !state.shell.toolbarOpen;
    applyShellChrome();
  });

  $("toolbar-close").addEventListener("click", () => {
    state.shell.toolbarOpen = false;
    applyShellChrome();
  });

  // Optional hover reveal (pointer only)
  for (const [key, edgeId, panelId] of [
    ["side", "side-edge", "sidebar"],
    ["top", "top-edge", "toolbar"],
  ]) {
    const enter = (e) => {
      if (!state.shell.edgeReveal || e.pointerType === "touch") return;
      clearTimeout(hoverTimers[key]);
      hoverState[key] = true;
      applyShellChrome();
    };
    const leave = () => {
      clearTimeout(hoverTimers[key]);
      hoverTimers[key] = setTimeout(() => {
        hoverState[key] = false;
        applyShellChrome();
      }, 220);
    };
    $(edgeId).addEventListener("pointerenter", enter);
    $(edgeId).addEventListener("pointerleave", leave);
    $(panelId).addEventListener("pointerenter", () => clearTimeout(hoverTimers[key]));
    $(panelId).addEventListener("pointerleave", leave);
  }

  // Scope selectors (human-readable names)
  $("workspace-select").addEventListener("change", async (e) => {
    const nextId = e.target.value || null;
    try {
      if (nextId) await api.selectWorkspace(nextId);
      else await api.clearWorkspace();
      state = setWorkspaceScope(state, nextId);
      $("composer-input").value = getDraft(state);
      await refreshWorkspaceData();
    } catch (err) {
      setStatus(mapErrorMessage(err.code, state.language), true);
      renderScopeSelectors();
    }
  });

  $("project-select").addEventListener("change", (e) => {
    state = setProjectScope(state, e.target.value || null);
    $("composer-input").value = getDraft(state);
    renderAll();
  });

  $("global-search").addEventListener("input", (e) => {
    state = { ...state, searchQuery: sanitizeText(e.target.value, 160) };
    renderGalaxy();
  });

  $("reset-filters-btn").addEventListener("click", () => {
    state = {
      ...state,
      searchQuery: "",
      categoryFilters: Object.fromEntries(GRAPH_CATEGORIES.map((c) => [c, true])),
    };
    $("global-search").value = "";
    renderGalaxy();
  });

  // Camera controls
  $("cam-zoom-in").addEventListener("click", () => galaxyStage.zoomBy(1.2));
  $("cam-zoom-out").addEventListener("click", () => galaxyStage.zoomBy(0.83));
  $("cam-reset").addEventListener("click", () => galaxyStage.resetView());

  // Inspector tabs with keyboard arrow support
  document.querySelectorAll("[data-inspector-tab]").forEach((tabBtn) => {
    tabBtn.addEventListener("click", () => {
      state = setInspectorTab(state, tabBtn.dataset.inspectorTab);
      renderInspector();
    });
    tabBtn.addEventListener("keydown", (e) => {
      if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
      e.preventDefault();
      const idx = INSPECTOR_TABS.indexOf(tabBtn.dataset.inspectorTab);
      const delta = (e.key === "ArrowRight" ? 1 : -1) * (state.dir === "rtl" ? -1 : 1);
      const next = INSPECTOR_TABS[(idx + delta + INSPECTOR_TABS.length) % INSPECTOR_TABS.length];
      state = setInspectorTab(state, next);
      renderInspector();
      $(`tab-btn-${next}`).focus();
    });
  });

  $("insp-open-record").addEventListener("click", () => {
    const graph = buildGalaxyGraph(state);
    const node = graph.nodes.find((n) => n.id === state.selectedNodeId);
    if (node?.destination) navigateTo(node.destination);
  });
  $("insp-focus-node").addEventListener("click", () => {
    if (state.selectedNodeId) galaxyStage.focusNode(state.selectedNodeId);
  });
  $("insp-ask-context").addEventListener("click", () => {
    if (state.selectedNodeId) {
      state = toggleContextNode(state, state.selectedNodeId);
      renderContextChips();
      $("composer-input").focus();
    }
  });
  $("insp-clear-sel").addEventListener("click", () => {
    state = { ...state, selectedNodeId: null };
    renderGalaxy();
    renderInspector();
  });

  // Composer & Voice
  $("composer-input").addEventListener("input", (e) => {
    state = setDraft(state, e.target.value);
  });
  $("composer-mode").addEventListener("change", (e) => {
    state = setComposerMode(state, e.target.value);
    $("composer-input").placeholder = getComposerPlaceholder(state);
  });
  $("composer-form").addEventListener("submit", handleComposerSubmit);
  $("voice-ptt-btn").addEventListener("click", togglePushToTalk);

  // Refresh triggers
  for (const id of ["galaxy-refresh", "projects-refresh", "automations-refresh", "knowledge-refresh", "tools-refresh"]) {
    $(id).addEventListener("click", () => refreshWorkspaceData());
  }

  // Modals: Pairing & Approvals
  const openPair = () => {
    $("pair-error").hidden = true;
    $("pair-code-input").value = "";
    if (!$("pair-dialog").open) $("pair-dialog").showModal();
    $("pair-code-input").focus();
  };
  $("pair-open-btn").addEventListener("click", openPair);
  $("galaxy-pair-cta").addEventListener("click", openPair);
  $("pair-dialog-close").addEventListener("click", () => $("pair-dialog").close());
  $("pair-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const code = $("pair-code-input").value.trim();
    if (!code) return;
    try {
      const res = await api.pair(code);
      state = {
        ...state,
        session: {
          authenticated: Boolean(res.authenticated),
          csrfToken: res.csrf_token || null,
          model: res.model || null,
          provider: res.provider || null,
          persistencePaused: false,
        },
      };
      $("pair-dialog").close();
      await refreshWorkspaceData();
    } catch (err) {
      const errEl = $("pair-error");
      errEl.textContent = mapErrorMessage(err.code, state.language);
      errEl.hidden = false;
    }
  });

  $("sign-out-btn").addEventListener("click", async () => {
    try {
      await api.signOut();
    } finally {
      handleSessionLost();
    }
  });

  $("approvals-trigger").addEventListener("click", openApprovalsDialog);
  $("approvals-dialog-close").addEventListener("click", () => $("approvals-dialog").close());

  // Settings preferences
  $("pref-pin-sidebar").addEventListener("change", (e) => {
    state.shell.sidebarPinned = e.target.checked;
    state.shell.sidebarOpen = e.target.checked;
    savePrefs(state);
    applyShellChrome();
  });
  $("pref-edge-reveal").addEventListener("change", (e) => {
    state.shell.edgeReveal = e.target.checked;
    savePrefs(state);
  });
  $("pref-reduced-motion").addEventListener("change", (e) => {
    state.shell.reducedMotion = e.target.checked;
    savePrefs(state);
    applyShellChrome();
  });
  $("pref-show-core").addEventListener("change", (e) => {
    state.shell.showCore = e.target.checked;
    savePrefs(state);
    applyShellChrome();
  });

  // Global keyboard shortcuts
  document.addEventListener("keydown", (e) => {
    if ($("pair-dialog").open || $("approvals-dialog").open) return;
    if (e.altKey && !e.ctrlKey && !e.metaKey) {
      const k = e.key.toLowerCase();
      if (k === "s") {
        e.preventDefault();
        state.shell.sidebarOpen = !state.shell.sidebarOpen;
        applyShellChrome();
      } else if (k === "w") {
        e.preventDefault();
        state.shell.toolbarOpen = !state.shell.toolbarOpen;
        applyShellChrome();
      }
    }
    if (e.key === "Escape") {
      if (!state.shell.sidebarPinned && state.shell.sidebarOpen) {
        state.shell.sidebarOpen = false;
        applyShellChrome();
      } else if (state.selectedNodeId) {
        state = { ...state, selectedNodeId: null };
        renderGalaxy();
        renderInspector();
      }
    }
  });
}

bindEvents();
renderAll();
checkInitialSession();
