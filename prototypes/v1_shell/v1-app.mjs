/**
 * Jarvis V1 Unified Conversational Shell controller.
 *
 * Security invariants:
 * - Strict CSP clean: zero inline scripts/styles, zero iframes, zero dynamic markup injection.
 * - All untrusted backend/model/file text is rendered via textContent.
 * - Never exposes window.scene. Exposes only read-only window.__jarvisV1GetGalaxyMetrics.
 * - Approvals require an explicit UI click on a digest-bound button
 *   (`triggerSource: "ui_click"`, `confirmed: true` / `confirmed_snapshot: true`).
 *   Voice NEVER authorizes approvals.
 */

import { createGalaxyStage } from "./galaxy-stage.mjs";
import { createV1Api } from "./v1-api.mjs";
import {
  DESTINATIONS,
  GRAPH_CATEGORIES,
  INSPECTOR_TABS,
  MAX_MESSAGE_CHARS,
  buildGalaxyGraph,
  clearSessionSnapshot,
  coreStateLabelKey,
  createInitialState,
  filterGalaxyNodes,
  formatEdgeRelationship,
  formatStatusLabel,
  getComposerPlaceholder,
  getDraft,
  loadDisplayPrefs,
  loadSessionSnapshot,
  mapErrorMessage,
  pendingApprovals,
  restoreSessionSnapshot,
  sanitizeText,
  saveDisplayPrefs,
  saveSessionSnapshot,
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
import {
  buildApprovalCardElement,
  renderAutomationsView,
  renderConversationsView,
  renderDiffViewer,
  renderKnowledgeView,
  renderProjectsView,
  renderSettingsView,
  renderToolsView,
} from "./v1-views.mjs";
import { createVoiceController } from "./v1-voice.mjs";

const BROWSE_PAGE_SIZE = 12;
const COMBOBOX_MAX_RESULTS = 7;
const POLL_INTERVAL_MS = 4000;
const ACTIVE_POLL_STATES = new Set(["running", "queued", "planning"]);

const $ = (id) => document.getElementById(id);

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function L(lang, en, ar) {
  return lang === "ar" ? ar : en;
}

function cameraKeyForScope(scope) {
  const ws = scope?.workspaceId || "global";
  const proj = scope?.projectId || "all";
  return `${ws}::${proj}`;
}

function hasActiveRuns(curState) {
  const wfs = Array.isArray(curState?.data?.workflows) ? curState.data.workflows : [];
  const jobs = Array.isArray(curState?.data?.engineeringJobs) ? curState.data.engineeringJobs : [];
  return wfs.some((w) => w && ACTIVE_POLL_STATES.has(w.state))
    || jobs.some((j) => j && ACTIVE_POLL_STATES.has(j.state));
}

// ---- Boot state & persisted preferences ----
let state = createInitialState();
const savedPrefs = loadDisplayPrefs();
if (savedPrefs.language === "ar") state = setLanguage(state, "ar");
state.shell.sidebarPinned = savedPrefs.sidebarPinned;
state.shell.sidebarOpen = savedPrefs.sidebarPinned;
state.shell.edgeReveal = savedPrefs.edgeReveal;
state.shell.reducedMotion = savedPrefs.reducedMotion;
state.shell.showCore = savedPrefs.showCore;
state.ui.renderFps = savedPrefs.renderFps;
state.ui.edgeOpacity = savedPrefs.edgeOpacity;
state.ui.nodeScale = savedPrefs.nodeScale;
state.ui.showEdges = savedPrefs.showEdges;
state.ui.galaxyIdle = savedPrefs.galaxyIdle;
state.ui.showPendingSkills = savedPrefs.showPendingSkills;
state.ui.includeArchivedTasks = savedPrefs.includeArchivedTasks;
state.ui.voiceMuted = savedPrefs.voiceMuted;
state.ui.voiceLanguage = savedPrefs.voiceLanguage;

const savedSnapshot = loadSessionSnapshot();
if (savedSnapshot) {
  state = restoreSessionSnapshot(state, savedSnapshot);
}

// Extra view-local fields kept in state cleanly
state.activeRepoId = null;
state.activeRepoFileQuery = "";

const scrollByDest = new Map();
let hoverTimers = { side: null, top: null };
let hoverState = { side: false, top: false };
let comboboxBlurTimer = null;
let returnFocusEl = null;
let pollTimer = null;
let pollInFlight = false;
let shellResizeObserver = null;
let coreErrorTimer = null;
let disposed = false;

// Combobox & Browse dialog transient state
let comboboxItems = [];
let comboboxActiveIdx = -1;
let browseQuery = "";
let browsePage = 0;

// ---- DOM cache for modular views ----
const viewDom = {
  chatLog: $("chat-log"),
  legacyConversationLog: $("conversation-log"),
  conversationMemorySummary: $("conversation-memory-summary"),
  conversationHistoryList: $("conversation-history-list"),
  projectsList: $("projects-list"),
  projectDetailPanel: $("project-detail-panel"),
  tasksPermissionNote: $("tasks-permission-note"),
  tasksList: $("tasks-list"),
  taskDetailPanel: $("task-detail-panel"),
  automationsGatesBanner: $("automations-gates-banner"),
  workflowsList: $("workflows-list"),
  workflowDetailPanel: $("workflow-detail-panel"),
  engineeringJobsList: $("engineering-jobs-list"),
  diffViewer: $("diff-viewer"),
  proactivityList: $("proactivity-list"),
  personalTasksList: $("personal-tasks-list"),
  personalRemindersList: $("personal-reminders-list"),
  codingProposalsList: $("coding-proposals-list"),
  externalAgentsList: $("external-agents-list"),
  knowledgeUnavailableNote: $("knowledge-unavailable-note"),
  repositoriesList: $("repositories-list"),
  repoExplorerPanel: $("repo-explorer-panel"),
  memoryCandidatesList: $("memory-candidates-list"),
  memoriesList: $("memories-list"),
  m12dReportsList: $("m12d-reports-list"),
  websiteTargetsList: $("website-targets-list"),
  githubStatusPanel: $("github-status-panel"),
  skillsList: $("skills-list"),
  skillDetailPanel: $("skill-detail-panel"),
  toolsGatesPanel: $("tools-gates-panel"),
  settingsLifecyclePanel: $("settings-lifecycle-panel"),
  settingsGatesList: $("settings-gates-list"),
  settingsIntelSummary: $("settings-intelligence-summary"),
  settingsVoiceSummary: $("settings-voice-summary"),
  legacyIntelSummary: $("intelligence-summary"),
  legacyVoiceSummary: $("voice-summary"),
  settingsFps30: $("settings-fps-30"),
  settingsFps60: $("settings-fps-60"),
  settingsProactivityForm: $("settings-proactivity-form"),
  settingsMemoryForm: $("settings-memory-form"),
  settingsPersonalForm: $("settings-personal-form"),
};

// ---- API, Galaxy Stage & Voice Controller ----
const api = createV1Api({
  getCsrfToken: () => state.session.csrfToken,
});

function updateGalaxyHostMetrics(idleOverride = null) {
  const host = $("galaxy-canvas-host");
  if (!host || !galaxyStage) return;
  const metrics = galaxyStage.getMetrics();
  const isIdle = typeof idleOverride === "boolean" ? idleOverride : Boolean(metrics.idle);
  host.dataset.renderer = String(metrics.renderer || "svg");
  host.dataset.drawCalls = String(metrics.drawCalls ?? 0);
  host.dataset.fpsCap = String(metrics.fpsCap ?? state.ui.renderFps);
  host.dataset.idle = String(isIdle);
  host.dataset.disposed = String(Boolean(metrics.disposed));
  updateRenderBadge(metrics, isIdle);
}

function updateRenderBadge(metrics = null, idleOverride = null) {
  const badge = $("galaxy-render-badge");
  const statusText = $("display-render-status");
  if (!badge && !statusText) return;
  const m = metrics || (galaxyStage ? galaxyStage.getMetrics() : { renderer: "svg", fpsCap: state.ui.renderFps, idle: true });
  const rendererLabel = String(m.renderer || "svg").toUpperCase() === "WEBGL" ? "WebGL" : "SVG";
  const fps = m.fpsCap || state.ui.renderFps;
  const isIdle = typeof idleOverride === "boolean" ? idleOverride : Boolean(m.idle);
  const idleLabel = isIdle ? L(state.language, "Idle", "خامل") : L(state.language, "Active", "نشط");
  const text = `${rendererLabel} · ${fps} FPS · ${idleLabel}`;
  if (badge) {
    badge.textContent = text;
    badge.dataset.idle = String(isIdle);
  }
  if (statusText) {
    statusText.textContent = text;
  }
}

const hoverTooltip = $("galaxy-hover-tooltip");
if (hoverTooltip && hoverTooltip.parentElement === $("galaxy-canvas-host")) {
  $("view-galaxy")?.append(hoverTooltip);
}

function updateGalaxyHoverTooltip(node, coords) {
  if (!hoverTooltip) return;
  if (!node || state.activeDestination !== "galaxy") {
    hoverTooltip.hidden = true;
    hoverTooltip.replaceChildren();
    return;
  }
  const parts = [];
  const labelSpan = el("strong", null, sanitizeText(node.label || "", 80));
  labelSpan.dir = "auto";
  parts.push(labelSpan);
  const catText = t(`cat_${node.category}`, state.language);
  parts.push(el("span", "muted", `· ${catText}`));
  const subText = sanitizeText(node.subtitle || "", 80).trim();
  if (subText && subText.toLowerCase() !== String(node.category || "").toLowerCase() && subText.toLowerCase() !== catText.toLowerCase()) {
    const subSpan = el("span", "muted", `· ${subText}`);
    subSpan.dir = "auto";
    parts.push(subSpan);
  }
  hoverTooltip.replaceChildren(...parts);
  if (!coords || !Number.isFinite(coords.clientX) || !Number.isFinite(coords.clientY)) {
    hoverTooltip.hidden = true;
    hoverTooltip.replaceChildren();
    return;
  }
  const hostRect = $("view-galaxy")?.getBoundingClientRect?.() || { left: 0, top: 0, width: window.innerWidth || 1280, height: window.innerHeight || 720 };
  const minX = Math.min(140, Math.max(0, hostRect.width / 2));
  const maxX = Math.max(minX, hostRect.width - 140);
  const relX = Math.max(minX, Math.min(maxX, coords.clientX - hostRect.left));
  const relY = Math.min(Math.max(coords.clientY - hostRect.top, 44), Math.max(44, hostRect.height - 24));
  hoverTooltip.style.left = `${Math.round(relX)}px`;
  hoverTooltip.style.top = `${Math.round(relY)}px`;
  hoverTooltip.hidden = false;
}

const galaxyStage = createGalaxyStage($("galaxy-canvas-host"), {
  fpsCap: state.ui.renderFps,
  nodeScale: state.ui.nodeScale,
  edgeOpacity: state.ui.edgeOpacity,
  showEdges: state.ui.showEdges,
  reducedMotion: state.shell.reducedMotion,
  onSelectNode: (nodeId) => {
    updateGalaxyHoverTooltip(null, null);
    state = { ...state, selectedNodeId: nodeId };
    persistSnapshot();
    renderGalaxy();
    renderInspector();
  },
  onHoverNode: (node, coords) => {
    updateGalaxyHoverTooltip(node, coords);
    updateGalaxyHostMetrics();
  },
  onIdleChange: (isIdle) => {
    document.body.classList.toggle("galaxy-settled", Boolean(isIdle));
    updateGalaxyHostMetrics(Boolean(isIdle));
  },
});

// Read-only metrics accessor for automated verification (never expose window.scene)
window.__jarvisV1GetGalaxyMetrics = () => galaxyStage.getMetrics();

function updateVoiceStatusPill(voiceState) {
  const pill = $("voice-status-pill");
  if (!pill) return;
  const status = voiceState?.status || "stopped";
  pill.dataset.state = status;
  const map = {
    stopped: L(state.language, "Voice · Ready", "الصوت · جاهز"),
    requesting_permission: L(state.language, "Voice · Mic…", "الصوت · ميكروفون…"),
    listening: L(state.language, "Voice · Listening…", "الصوت · يستمع…"),
    transcribing: L(state.language, "Voice · Transcribing…", "الصوت · تفريغ…"),
    speaking: L(state.language, "Voice · Speaking…", "الصوت · يتحدث…"),
    error: sanitizeText(voiceState?.errorMessage || L(state.language, "Voice · Error", "الصوت · خطأ"), 80),
  };
  pill.textContent = map[status] || map.stopped;
  pill.title = t("voiceGuardNotice", state.language);
  const ptt = $("btn-voice-ptt");
  if (ptt) ptt.setAttribute("aria-pressed", String(Boolean(voiceState?.recording)));
  const mute = $("btn-voice-mute");
  if (mute) mute.setAttribute("aria-pressed", String(Boolean(voiceState?.muted)));
}

const voiceController = createVoiceController({
  api,
  onStateChange: (vs) => {
    state = {
      ...state,
      voiceActive: Boolean(vs.recording),
      ui: {
        ...state.ui,
        voiceMuted: Boolean(vs.muted),
        voiceSpeaking: Boolean(vs.speaking),
        voiceLanguage: vs.language || state.ui.voiceLanguage,
      },
    };
    updateVoiceStatusPill(vs);
    if (vs.recording) setCoreState("listening");
    else if (vs.status === "transcribing") setCoreState("thinking");
    else if (vs.speaking) setCoreState("speaking");
    else if (!state.composer.busy && !(state.coreState === "error" && coreErrorTimer !== null)) setCoreState("idle");
  },
  onTranscript: async ({ text, language }) => {
    const clean = sanitizeText(text, MAX_MESSAGE_CHARS).trim();
    if (!clean) return;
    // Security: voice transcripts fill composer/submit conversational turns only; NEVER trigger approvals.
    const input = $("composer-input");
    input.value = clean;
    state = setDraft(state, clean);
    updateCharCounter();
    persistSnapshot();
    setStatus(t("voiceGuardNotice", state.language));
    if (state.session.authenticated && !state.composer.busy && clean.length <= MAX_MESSAGE_CHARS) {
      await submitComposerMessage(clean, { voiceMode: true, voiceLanguage: language });
    } else {
      input.focus();
    }
  },
  onError: ({ message }) => {
    setStatus(sanitizeText(message, 200), true);
  },
});
voiceController.setMuted(state.ui.voiceMuted);
voiceController.setLanguage(state.ui.voiceLanguage);

// ---- Persistence & Chrome Layout Observers ----
function persistSnapshot() {
  saveSessionSnapshot(state);
}

function updateDynamicMetrics() {
  const shellEl = $("shell");
  const composerEl = $("composer-form");
  if (!shellEl || !composerEl) return;
  const shellRect = shellEl.getBoundingClientRect();
  const composerRect = composerEl.getBoundingClientRect();
  const dockClearance = Math.max(120, Math.round(composerRect.height + 28));
  const availHeight = Math.max(240, shellRect.height - dockClearance - 140);
  const coreFit = Math.max(56, Math.min(190, Math.round(availHeight * 0.34)));
  const root = document.documentElement;
  root.style.setProperty("--dock-clearance", `${dockClearance}px`);
  root.style.setProperty("--core-fit", `${coreFit}px`);
}

function startResizeObserver() {
  if (typeof ResizeObserver !== "function") return;
  shellResizeObserver = new ResizeObserver(() => {
    updateDynamicMetrics();
  });
  for (const id of ["shell", "sidebar", "composer-form"]) {
    const node = $(id);
    if (node) shellResizeObserver.observe(node);
  }
  updateDynamicMetrics();
}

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
  if (!elStatus) return;
  elStatus.textContent = state.composer.statusMessage;
  elStatus.classList.toggle("is-error", state.composer.statusIsError);
}

function clearCoreErrorTimer() {
  if (coreErrorTimer !== null) {
    clearTimeout(coreErrorTimer);
    coreErrorTimer = null;
  }
}

function setCoreState(next) {
  if (next !== "error") clearCoreErrorTimer();
  state = { ...state, coreState: next };
  const core = $("jarvis-core");
  if (core) core.dataset.state = next;
  const label = $("core-state-label");
  if (label) label.textContent = t(coreStateLabelKey(next), state.language);
}

function setCoreErrorBriefly(durationMs = 2500) {
  clearCoreErrorTimer();
  setCoreState("error");
  coreErrorTimer = setTimeout(() => {
    coreErrorTimer = null;
    if (!disposed && !state.composer.busy && state.coreState === "error") {
      setCoreState("idle");
    }
  }, durationMs);
}

function scrollChatToBottom() {
  const chatLog = viewDom.chatLog;
  if (!chatLog || !chatLog.lastElementChild) return;
  const behavior = state.shell.reducedMotion ? "auto" : "smooth";
  if (typeof chatLog.lastElementChild.scrollIntoView === "function") {
    chatLog.lastElementChild.scrollIntoView({ block: "end", behavior });
  }
  if (typeof chatLog.scrollTop === "number" && typeof chatLog.scrollHeight === "number") {
    chatLog.scrollTop = chatLog.scrollHeight;
  }
}

function getMemoryCandidateErrorEl() {
  let errEl = $("memory-candidate-error");
  if (!errEl) {
    const form = $("memory-candidate-form");
    if (!form) return null;
    errEl = el("p", "error-text");
    errEl.id = "memory-candidate-error";
    errEl.setAttribute("role", "alert");
    errEl.hidden = true;
    const actionsRow = form.querySelector(".card-actions");
    if (actionsRow) form.insertBefore(errEl, actionsRow);
    else form.append(errEl);
  }
  return errEl;
}

function showMemoryCandidateError(message) {
  const errEl = getMemoryCandidateErrorEl();
  if (!errEl) return;
  errEl.textContent = sanitizeText(message, 240);
  errEl.hidden = false;
}

function clearMemoryCandidateError() {
  const errEl = $("memory-candidate-error");
  if (!errEl) return;
  errEl.textContent = "";
  errEl.hidden = true;
}

function updateCharCounter() {
  const input = $("composer-input");
  const counter = $("composer-char-count");
  if (!input || !counter) return;
  const len = input.value.length;
  counter.textContent = `${len} / ${MAX_MESSAGE_CHARS}`;
  counter.classList.toggle("is-near-limit", len >= 850 && len < MAX_MESSAGE_CHARS);
  counter.classList.toggle("is-at-limit", len >= MAX_MESSAGE_CHARS);
}

function applyTranslations() {
  document.documentElement.lang = state.language;
  document.documentElement.dir = state.dir;
  document.querySelectorAll("[data-i18n]").forEach((node) => {
    node.textContent = t(node.dataset.i18n, state.language);
  });
  $("lang-toggle").textContent = t("languageSwitch", state.language);
  $("global-search").placeholder = t("searchPlaceholder", state.language);
  $("explore-combobox").placeholder = L(state.language, "Jump to node…", "انتقل إلى عقدة…");
  $("browse-nodes-search").placeholder = L(state.language, "Filter nodes by name or category…", "صفِّ العقد بالاسم أو الفئة…");
  $("side-edge").setAttribute("aria-label", t("toggleSidebar", state.language));
  $("top-edge").setAttribute("aria-label", t("toggleToolbar", state.language));
  $("toolbar-close").setAttribute("aria-label", t("closeToolbar", state.language));
  $("pin-sidebar").setAttribute(
    "aria-label",
    state.shell.sidebarPinned ? t("unpinSidebar", state.language) : t("pinSidebar", state.language),
  );
  $("composer-input").placeholder = getComposerPlaceholder(state);
  const composerHint = $("composer-hint");
  if (composerHint) composerHint.textContent = t("composerHint", state.language);
  $("core-state-label").textContent = t(coreStateLabelKey(state.coreState), state.language);
  updateVoiceStatusPill(voiceController.getState());
  updateRenderBadge();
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
  $("display-reduced-motion").checked = state.shell.reducedMotion;
  $("display-show-edges").checked = state.ui.showEdges;
  $("display-node-scale").value = String(state.ui.nodeScale);
  $("display-node-scale-val").textContent = `${state.ui.nodeScale.toFixed(1)}×`;
  $("display-show-core").checked = state.shell.showCore;
  $("display-fps-30").setAttribute("aria-pressed", String(state.ui.renderFps === 30));
  $("display-fps-60").setAttribute("aria-pressed", String(state.ui.renderFps === 60));
  $("settings-fps-30").setAttribute("aria-pressed", String(state.ui.renderFps === 30));
  $("settings-fps-60").setAttribute("aria-pressed", String(state.ui.renderFps === 60));
  $("toggle-archived-tasks").checked = state.ui.includeArchivedTasks;
  $("toggle-pending-skills").checked = state.ui.showPendingSkills;
  $("voice-lang-select").value = state.ui.voiceLanguage;
  $("composer-mode").value = state.composer.mode;
  document.body.classList.toggle("reduce-motion", state.shell.reducedMotion);
  $("core-presence").hidden = !state.shell.showCore;
}

function applyFpsCap(fps) {
  const normalized = Number(fps) >= 45 ? 60 : 30;
  state = { ...state, ui: { ...state.ui, renderFps: normalized } };
  galaxyStage.setFrameRate(normalized);
  saveDisplayPrefs(state);
  applyShellChrome();
  updateGalaxyHostMetrics();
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
  $("btn-voice-ptt").disabled = !state.session.authenticated;
  $("btn-voice-stop").disabled = !state.session.authenticated;
  $("btn-voice-mute").disabled = !state.session.authenticated;
  $("composer-input").placeholder = getComposerPlaceholder(state);
  updateCharCounter();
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

  const pinnedNav = $("pinned-nav");
  const pinnedSection = $("pinned-section");
  const hasProjects = state.data.projects.length > 0;
  if (pinnedSection) {
    pinnedSection.hidden = !hasProjects;
  } else {
    const pinnedLabel = document.querySelector('#sidebar [data-i18n="pinnedSection"]');
    if (pinnedLabel) pinnedLabel.hidden = !hasProjects;
    if (pinnedNav) pinnedNav.hidden = !hasProjects;
  }
  pinnedNav.replaceChildren();
  for (const proj of state.data.projects.slice(0, 5)) {
    const btn = el("button", "nav-btn", sanitizeText(proj.name || proj.title || "Project", 80));
    btn.type = "button";
    btn.dir = "auto";
    btn.addEventListener("click", () => {
      switchProjectScope(proj.id);
      navigateTo("projects");
    });
    pinnedNav.append(btn);
  }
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

  galaxyStage.render(
    {
      nodes: visibleNodes,
      edges: visibleEdges,
      selectedNodeId: state.selectedNodeId,
    },
    {
      nodeScale: state.ui.nodeScale,
      edgeOpacity: state.ui.edgeOpacity,
      showEdges: state.ui.showEdges,
      reducedMotion: state.shell.reducedMotion,
    },
  );
  updateGalaxyHostMetrics();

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
      persistSnapshot();
      renderGalaxy();
      renderInspector();
    });
    li.append(btn);
    list.append(li);
  }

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

  const visibleNodes = filterGalaxyNodes(graph.nodes, {
    query: state.searchQuery,
    categoryFilters: state.categoryFilters,
  });
  const isFilteredOut = !visibleNodes.some((n) => n.id === node.id);
  const catLabel = t(`cat_${node.category}`, state.language);
  const rawSub = sanitizeText(node.subtitle || "", 120).trim();
  const formattedSub = rawSub && rawSub.toLowerCase() !== String(node.category || "").toLowerCase()
    ? formatStatusLabel(rawSub, state.language)
    : "";

  $("inspector-title").textContent = node.label;
  $("inspector-subtitle").textContent = formattedSub ? `${catLabel} · ${formattedSub}` : catLabel;

  const askBtn = $("insp-ask-context");
  if (askBtn) {
    const isAttached = state.composer.attachedContextNodeIds.includes(node.id);
    askBtn.setAttribute("aria-pressed", String(isAttached));
    askBtn.textContent = isAttached
      ? t("detachContext", state.language)
      : t("attachContext", state.language);
  }

  for (const tab of INSPECTOR_TABS) {
    const selected = state.inspectorTab === tab;
    $(`tab-btn-${tab}`).setAttribute("aria-selected", String(selected));
    $(`tab-panel-${tab}`).hidden = !selected;
  }

  const overview = $("tab-panel-overview");
  overview.replaceChildren();
  const metaRow = el("div", "header-actions");
  metaRow.append(el("span", `state-badge ready`, catLabel));
  if (isFilteredOut) {
    metaRow.append(el("span", "state-badge pending", t("filteredOutBadge", state.language)));
  }
  overview.append(metaRow);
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
      const rel = formatEdgeRelationship(edge, node.id, state.language);
      const row = el("button", "node-row-btn rel-row");
      row.type = "button";
      row.dir = state.dir;
      const kindSpan = el("span", "rel-kind", rel.label);
      const arrowSpan = el("span", "rel-arrow", rel.arrow);
      arrowSpan.setAttribute("aria-hidden", "true");
      const targetSpan = el("span", null, other.label);
      targetSpan.dir = "auto";
      row.append(kindSpan, arrowSpan, targetSpan);
      row.addEventListener("click", () => {
        state = { ...state, selectedNodeId: other.id };
        persistSnapshot();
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
      renderInspector();
    });
    host.append(chip);
  }
}

// ---- Explore Combobox (capped at 7 ranked results) ----
function closeCombobox() {
  const input = $("explore-combobox");
  const list = $("explore-suggestions");
  comboboxActiveIdx = -1;
  comboboxItems = [];
  list.hidden = true;
  list.replaceChildren();
  input.setAttribute("aria-expanded", "false");
  input.removeAttribute("aria-activedescendant");
}

function rankNodesForQuery(nodes, query) {
  const q = sanitizeText(query, 120).trim().toLowerCase();
  if (!q) return nodes.slice(0, COMBOBOX_MAX_RESULTS);
  const scored = [];
  for (const node of nodes) {
    const label = node.label.toLowerCase();
    const cat = node.category.toLowerCase();
    let score = 0;
    if (label === q) score = 100;
    else if (label.startsWith(q)) score = 70;
    else if (label.includes(q)) score = 45;
    else if (cat.includes(q) || node.subtitle.toLowerCase().includes(q)) score = 20;
    if (score > 0) scored.push({ node, score });
  }
  scored.sort((a, b) => b.score - a.score || a.node.label.localeCompare(b.node.label));
  return scored.slice(0, COMBOBOX_MAX_RESULTS).map((s) => s.node);
}

function selectAndFocusNode(nodeId) {
  state = { ...state, selectedNodeId: nodeId };
  persistSnapshot();
  if (state.activeDestination !== "galaxy") navigateTo("galaxy");
  renderGalaxy();
  renderInspector();
  galaxyStage.focusNode(nodeId);
}

function renderComboboxSuggestions(query) {
  const input = $("explore-combobox");
  const list = $("explore-suggestions");
  const graph = buildGalaxyGraph(state);
  comboboxItems = rankNodesForQuery(graph.nodes, query);
  list.replaceChildren();
  if (!comboboxItems.length) {
    closeCombobox();
    return;
  }
  comboboxActiveIdx = 0;
  comboboxItems.forEach((node, idx) => {
    const li = el("li");
    li.id = `explore-opt-${idx}`;
    li.setAttribute("role", "option");
    li.setAttribute("aria-selected", String(idx === comboboxActiveIdx));
    li.classList.toggle("is-active", idx === comboboxActiveIdx);
    const left = el("span", null, sanitizeText(node.label, 80));
    left.dir = "auto";
    li.append(left, el("small", "muted", t(`cat_${node.category}`, state.language)));
    li.addEventListener("mousedown", (e) => {
      e.preventDefault();
      input.value = node.label;
      closeCombobox();
      selectAndFocusNode(node.id);
    });
    list.append(li);
  });
  list.hidden = false;
  input.setAttribute("aria-expanded", "true");
  input.setAttribute("aria-activedescendant", `explore-opt-${comboboxActiveIdx}`);
}

function moveComboboxActive(delta) {
  if (!comboboxItems.length) return;
  const next = (comboboxActiveIdx + delta + comboboxItems.length) % comboboxItems.length;
  comboboxActiveIdx = next;
  const list = $("explore-suggestions");
  Array.from(list.children).forEach((child, idx) => {
    const active = idx === comboboxActiveIdx;
    child.setAttribute("aria-selected", String(active));
    child.classList.toggle("is-active", active);
  });
  $("explore-combobox").setAttribute("aria-activedescendant", `explore-opt-${comboboxActiveIdx}`);
}

// ---- Paginated Browse Nodes Modal (12/page) ----
function renderBrowseNodesDialog() {
  const graph = buildGalaxyGraph(state);
  const filtered = filterGalaxyNodes(graph.nodes, { query: browseQuery });
  const totalPages = Math.max(1, Math.ceil(filtered.length / BROWSE_PAGE_SIZE));
  browsePage = Math.min(Math.max(0, browsePage), totalPages - 1);
  const slice = filtered.slice(browsePage * BROWSE_PAGE_SIZE, (browsePage + 1) * BROWSE_PAGE_SIZE);

  $("browse-nodes-count").textContent = L(state.language, `${filtered.length} nodes`, `${filtered.length} عقدة`);
  $("browse-nodes-page").textContent = L(state.language, `Page ${browsePage + 1} / ${totalPages}`, `صفحة ${browsePage + 1} / ${totalPages}`);
  $("browse-nodes-prev").disabled = browsePage <= 0;
  $("browse-nodes-next").disabled = browsePage >= totalPages - 1;

  const list = $("browse-nodes-list");
  list.replaceChildren();
  if (!slice.length) {
    const empty = el("li", "muted small-copy", t("browseEmpty", state.language));
    list.append(empty);
    return;
  }
  for (const node of slice) {
    const li = el("li");
    li.setAttribute("role", "option");
    li.setAttribute("aria-selected", String(node.id === state.selectedNodeId));
    li.tabIndex = 0;
    const label = el("span", null, sanitizeText(node.label, 80));
    label.dir = "auto";
    li.append(label, el("small", "muted", t(`cat_${node.category}`, state.language)));
    const pick = () => {
      $("browse-nodes-dialog").close();
      selectAndFocusNode(node.id);
    };
    li.addEventListener("click", pick);
    li.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        pick();
      }
    });
    list.append(li);
  }
}

function openBrowseDialog() {
  returnFocusEl = document.activeElement;
  browseQuery = "";
  browsePage = 0;
  $("browse-nodes-search").value = "";
  renderBrowseNodesDialog();
  const dlg = $("browse-nodes-dialog");
  if (!dlg.open) dlg.showModal();
  $("browse-nodes-search").focus();
}

function closeDisplayPopover() {
  const pop = $("display-popover");
  if (pop.hidden) return;
  pop.hidden = true;
  $("btn-display-popover").setAttribute("aria-expanded", "false");
}

// ---- Scope switching with camera snapshot preservation ----
async function switchWorkspaceScope(nextId) {
  const prevKey = cameraKeyForScope(state.scope);
  const cam = galaxyStage.getCameraState();
  state = {
    ...state,
    data: {
      ...state.data,
      cameraSnapshots: { ...state.data.cameraSnapshots, [prevKey]: cam },
    },
  };
  try {
    if (nextId) await api.selectWorkspace(nextId);
    else await api.clearWorkspace();
    state = setWorkspaceScope(state, nextId);
    state.activeRepoId = null;
    state.activeRepoFileQuery = "";
    $("composer-input").value = getDraft(state);
    persistSnapshot();
    const restoredCam = state.data.cameraSnapshots[cameraKeyForScope(state.scope)];
    if (restoredCam) galaxyStage.setCameraState(restoredCam);
    else galaxyStage.resetView();
    await refreshWorkspaceData();
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
    renderScopeSelectors();
  }
}

function switchProjectScope(projectId) {
  const prevKey = cameraKeyForScope(state.scope);
  const cam = galaxyStage.getCameraState();
  state = {
    ...state,
    data: {
      ...state.data,
      cameraSnapshots: { ...state.data.cameraSnapshots, [prevKey]: cam },
    },
  };
  state = setProjectScope(state, projectId || null);
  $("composer-input").value = getDraft(state);
  persistSnapshot();
  const restoredCam = state.data.cameraSnapshots[cameraKeyForScope(state.scope)];
  if (restoredCam) galaxyStage.setCameraState(restoredCam);
  renderAll();
}

// ---- Actions callback bag for modular views ----
const viewActions = {
  onError: (code) => setStatus(mapErrorMessage(code, state.language), true),
  onApproveWorkflowStep: (wf, step) => handleApproveWorkflowStep(wf, step),
  onAuthorizeEngineeringJob: (job) => handleAuthorizeEngineeringJob(job),
  onCancelEngineeringJob: (jobId) => handleCancelEngineeringJob(jobId),
  onVerifyEngineeringJob: (jobId) => handleVerifyEngineeringJob(jobId),
  onLoadJobArtifacts: (jobId) => loadJobArtifacts(jobId),
  onWorkflowAction: (runId, op) => handleWorkflowAction(runId, op),
  onInspectWorkflow: (runId) => handleInspectWorkflow(runId),
  onCloseWorkflowDetail: () => {
    state = { ...state, data: { ...state.data, selectedWorkflowDetail: null } };
    renderAllViewsOnly();
  },
  onReplayTts: (text, lang) => {
    if (state.ui.voiceMuted) {
      setStatus(t("voiceMutedNotice", state.language));
      return;
    }
    voiceController.speak(text, lang || state.ui.voiceLanguage);
  },
  onStartPrompt: (promptText) => {
    const clean = sanitizeText(promptText || "", MAX_MESSAGE_CHARS).trim();
    if (!clean) return;
    state = setComposerMode(state, "general");
    state = setDraft(state, clean);
    $("composer-mode").value = "general";
    $("composer-input").value = clean;
    $("composer-input").placeholder = getComposerPlaceholder(state);
    updateCharCounter();
    persistSnapshot();
    if (state.session.authenticated && !state.composer.busy) {
      submitComposerMessage(clean);
    } else {
      $("composer-input").focus();
    }
  },
  onStartWorkflowMode: () => {
    state = setComposerMode(state, "workflow");
    $("composer-mode").value = "workflow";
    $("composer-input").placeholder = getComposerPlaceholder(state);
    persistSnapshot();
    $("composer-input").focus();
  },
  onOpenCreateProject: () => {
    if (state.activeDestination !== "projects") navigateTo("projects");
    const form = $("project-create-form");
    form.hidden = false;
    $("btn-new-project").setAttribute("aria-expanded", "true");
    $("project-create-name").focus();
  },
  onOpenCreateMemory: () => {
    if (state.activeDestination !== "knowledge") navigateTo("knowledge");
    const form = $("memory-candidate-form");
    clearMemoryCandidateError();
    form.hidden = false;
    $("btn-new-memory-candidate").setAttribute("aria-expanded", "true");
    $("memory-candidate-content").focus();
  },
  onShowPendingSkills: () => {
    state.ui.showPendingSkills = true;
    $("toggle-pending-skills").checked = true;
    saveDisplayPrefs(state);
    refreshWorkspaceData();
  },
  onRefresh: () => refreshWorkspaceData(),
  onCreateCandidateFromEvidence: (msg) => handleCreateCandidateFromEvidence(msg),
  onOpenConversation: (id) => handleOpenConversation(id),
  onDeleteConversation: (id) => handleDeleteConversation(id),
  onFocusProject: (id) => {
    switchProjectScope(id);
    navigateTo("galaxy");
  },
  onInspectProject: (id) => handleInspectProject(id),
  onCloseProjectDetail: () => {
    state = { ...state, data: { ...state.data, selectedProjectDetail: null } };
    renderAllViewsOnly();
  },
  onDeleteProjectMemory: (projId, memId) => handleDeleteProjectMemory(projId, memId),
  onApproveProjectPlan: (projId, planSha, planRev) => handleApproveProjectPlan(projId, planSha, planRev),
  onInspectTask: (id) => handleInspectTask(id),
  onCloseTaskDetail: () => {
    state = { ...state, data: { ...state.data, selectedTaskDetail: null } };
    renderAllViewsOnly();
  },
  onDecideProactivitySuggestion: (id, op) => handleDecideProactivity(id, op),
  onCreatePersonalTask: (title) => handleCreatePersonalTask(title),
  onCompletePersonalTask: (id) => handleCompletePersonalTask(id),
  onAckPersonalReminder: (id) => handleAckPersonalReminder(id),
  onDecideCodingProposal: (prop, decision) => handleDecideCodingProposal(prop, decision),
  onAuthorizeExternalSession: (sess) => handleAuthorizeExternalSession(sess),
  onExploreRepository: (repoId) => handleExploreRepository(repoId, ""),
  onSearchRepoFiles: (repoId, q) => handleExploreRepository(repoId, q),
  onCloseRepoExplorer: () => {
    state.activeRepoId = null;
    state.activeRepoFileQuery = "";
    state = { ...state, data: { ...state.data, activeRepoFiles: [], activeRepoCommits: [] } };
    renderAllViewsOnly();
  },
  onDecideMemoryCandidate: (cand, decision, body) => handleDecideMemoryCandidate(cand, decision, body),
  onInspectSkill: (id) => handleInspectSkill(id),
  onCloseSkillDetail: () => {
    state = { ...state, data: { ...state.data, selectedSkillDetail: null } };
    renderAllViewsOnly();
  },
  onApproveSkill: (id, sha) => handleApproveSkill(id, sha),
  onRevokeSkill: (id) => handleRevokeSkill(id),
  onSaveProactivityPreferences: (body) => handleSaveProactivityPrefs(body),
  onSaveConversationMemorySettings: (body) => handleSaveConvMemorySettings(body),
  onSavePersonalPreferences: (body) => handleSavePersonalPrefs(body),
};

function renderAllViewsOnly() {
  renderConversationsView(state, viewDom, viewActions);
  renderProjectsView(state, viewDom, viewActions);
  renderAutomationsView(state, viewDom, viewActions);
  renderKnowledgeView(state, viewDom, viewActions);
  renderToolsView(state, viewDom, viewActions);
  renderSettingsView(state, viewDom, viewActions);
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
  renderAllViewsOnly();
  updateDynamicMetrics();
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

  if (destination === "galaxy" && !document.hidden) galaxyStage.resume();
  else {
    galaxyStage.pause();
    updateGalaxyHoverTooltip(null, null);
  }
  updateGalaxyHostMetrics();

  if (!state.composer.busy && state.composer.statusMessage) {
    setStatus("");
  }
  $("composer-input").value = getDraft(state);
  updateCharCounter();
  persistSnapshot();
  const nextPage = $(`view-${destination}`);
  if (nextPage) nextPage.scrollTop = scrollByDest.get(destination) || 0;
  if (window.matchMedia?.("(max-width: 600px)").matches && !state.shell.sidebarPinned) {
    state.shell.sidebarOpen = false;
    applyShellChrome();
  }
}

function openApprovalsDialog() {
  returnFocusEl = document.activeElement;
  const host = $("approvals-inbox-list");
  host.replaceChildren();
  const pending = pendingApprovals(state);
  if (!pending.length) {
    host.append(el("p", "muted", t("noApprovalsPending", state.language)));
  } else {
    for (const card of pending) {
      host.append(buildApprovalCardElement(card, state, viewActions));
    }
  }
  const dialog = $("approvals-dialog");
  if (!dialog.open) dialog.showModal();
}

// ---- Bounded Polling ----
function stopPolling() {
  if (pollTimer !== null) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

function syncPolling() {
  const shouldPoll = !disposed && state.session.authenticated && !document.hidden && hasActiveRuns(state);
  if (!shouldPoll) {
    stopPolling();
    return;
  }
  if (pollTimer !== null) return;
  pollTimer = setInterval(async () => {
    if (pollInFlight || disposed || document.hidden || !state.session.authenticated) return;
    if (!hasActiveRuns(state)) {
      stopPolling();
      return;
    }
    pollInFlight = true;
    try {
      const [wfRes, jobRes] = await Promise.allSettled([
        api.listWorkflows(),
        api.listEngineeringJobs(),
      ]);
      state = {
        ...state,
        data: {
          ...state.data,
          workflows: wfRes.status === "fulfilled" && Array.isArray(wfRes.value.workflows)
            ? wfRes.value.workflows
            : state.data.workflows,
          engineeringJobs: jobRes.status === "fulfilled" && Array.isArray(jobRes.value.jobs)
            ? jobRes.value.jobs
            : state.data.engineeringJobs,
        },
      };
      renderApprovalsBadgeAndBanner();
      renderGalaxy();
      renderAutomationsView(state, viewDom, viewActions);
      syncPolling();
    } finally {
      pollInFlight = false;
    }
  }, POLL_INTERVAL_MS);
}

// ---- Live Data Loading ----
async function refreshWorkspaceData({ autoSelectSingle = false } = {}) {
  if (!state.session.authenticated) return;
  const [wsRes, lhRes, intelRes, voiceRes] = await Promise.allSettled([
    api.listWorkspaces(),
    api.getLifecycleHealth(),
    api.getIntelligenceStatus(),
    api.getVoiceStatus(),
  ]);

  if (wsRes.status === "rejected" && wsRes.reason?.status === 401) {
    handleSessionLost();
    return;
  }

  const nextWorkspaces = wsRes.status === "fulfilled" && Array.isArray(wsRes.value.workspaces)
    ? wsRes.value.workspaces
    : state.data.workspaces;
  const nextVoice = voiceRes.status === "fulfilled" ? voiceRes.value : state.data.voice;
  if (Array.isArray(nextVoice?.tts_languages)) {
    voiceController.setTtsLanguages(nextVoice.tts_languages);
  }

  state = {
    ...state,
    data: {
      ...state.data,
      workspaces: nextWorkspaces,
      lifecycleHealth: lhRes.status === "fulfilled" ? lhRes.value : state.data.lifecycleHealth,
      intelligence: intelRes.status === "fulfilled" ? intelRes.value : state.data.intelligence,
      voice: nextVoice,
    },
  };

  if (autoSelectSingle && !state.scope.workspaceId && nextWorkspaces.length === 1 && nextWorkspaces[0]?.id) {
    const onlyWs = nextWorkspaces[0];
    try {
      await api.selectWorkspace(onlyWs.id);
      state = setWorkspaceScope(state, onlyWs.id);
      persistSnapshot();
    } catch {
      // Leave unscoped if server declines auto-selection
    }
  }

  if (state.scope.workspaceId) {
    const projectId = state.scope.projectId || undefined;
    const [
      projRes,
      repoRes,
      wfRes,
      jobRes,
      taskRes,
      memRes,
      skillRes,
      proactRes,
      convMemRes,
      pTasksRes,
      pRemRes,
      pFoldersRes,
      pPrefsRes,
      m12dRes,
      webRes,
      extProvRes,
      extSessRes,
      ghStatusRes,
    ] = await Promise.allSettled([
      api.listProjects(),
      api.listRepositories(),
      api.listWorkflows(),
      api.listEngineeringJobs(),
      api.listTasks(25, 0, { includeArchived: state.ui.includeArchivedTasks }),
      api.listMemoryCandidates(),
      api.listSkills({ includePending: state.ui.showPendingSkills }),
      api.getProactivity(),
      api.getConversationMemory(),
      api.getPersonalTasks(),
      api.getPersonalReminders(),
      api.getPersonalFolders(),
      api.getPersonalPreferences(),
      api.getM12dReports(projectId),
      api.getM12dWebsiteTargets(),
      api.getExternalAgentProviders(),
      api.getExternalAgentSessions(projectId),
      api.getGitHubStatus(),
    ]);

    const tasksDenied403 = taskRes.status === "rejected" && taskRes.reason?.status === 403;
    const repositories = repoRes.status === "fulfilled" && Array.isArray(repoRes.value.repositories)
      ? repoRes.value.repositories
      : [];
    const nextGithubStatus = ghStatusRes.status === "fulfilled" ? ghStatusRes.value : null;
    const ghConnected = Boolean(
      ghStatusRes.status === "fulfilled"
      && nextGithubStatus
      && (
        nextGithubStatus.connected === true
        || nextGithubStatus.authenticated === true
        || nextGithubStatus.configured === true
        || (
          Array.isArray(nextGithubStatus.connections)
          && nextGithubStatus.connections.some((c) => c && c.state !== "disconnected" && c.state !== "revoked")
        )
      ),
    );

    const [codingRes, ghReposRes] = await Promise.allSettled([
      repositories.length > 0 && repositories[0]?.id
        ? api.getCodingFileChanges(repositories[0].id)
        : Promise.resolve({ proposals: [] }),
      ghConnected
        ? api.getGitHubRepositories()
        : Promise.resolve({ repositories: [] }),
    ]);

    state = {
      ...state,
      data: {
        ...state.data,
        projects: projRes.status === "fulfilled" && Array.isArray(projRes.value.projects) ? projRes.value.projects : [],
        repositories,
        workflows: wfRes.status === "fulfilled" && Array.isArray(wfRes.value.workflows) ? wfRes.value.workflows : [],
        engineeringJobs: jobRes.status === "fulfilled" && Array.isArray(jobRes.value.jobs) ? jobRes.value.jobs : [],
        tasks: !tasksDenied403 && taskRes.status === "fulfilled" && Array.isArray(taskRes.value.tasks) ? taskRes.value.tasks : [],
        memoryCandidates: memRes.status === "fulfilled" && Array.isArray(memRes.value.candidates) ? memRes.value.candidates : [],
        skills: skillRes.status === "fulfilled" && Array.isArray(skillRes.value.skills) ? skillRes.value.skills : [],
        proactivity: proactRes.status === "fulfilled" ? proactRes.value : state.data.proactivity,
        conversationMemory: convMemRes.status === "fulfilled" && convMemRes.value
          ? {
            settings: convMemRes.value.settings || null,
            conversations: Array.isArray(convMemRes.value.conversations) ? convMemRes.value.conversations : [],
          }
          : state.data.conversationMemory,
        personalTasks: pTasksRes.status === "fulfilled" && Array.isArray(pTasksRes.value.tasks) ? pTasksRes.value.tasks : [],
        personalReminders: pRemRes.status === "fulfilled" && Array.isArray(pRemRes.value.reminders) ? pRemRes.value.reminders : [],
        personalFolders: pFoldersRes.status === "fulfilled" && Array.isArray(pFoldersRes.value.folders) ? pFoldersRes.value.folders : [],
        personalPreferences: pPrefsRes.status === "fulfilled" ? pPrefsRes.value : state.data.personalPreferences,
        m12dReports: m12dRes.status === "fulfilled" && Array.isArray(m12dRes.value.reports) ? m12dRes.value.reports : [],
        websiteTargets: webRes.status === "fulfilled" && Array.isArray(webRes.value.targets) ? webRes.value.targets : [],
        codingProposals: codingRes.status === "fulfilled" && Array.isArray(codingRes.value.proposals || codingRes.value.changes)
          ? (codingRes.value.proposals || codingRes.value.changes)
          : [],
        externalAgentProviders: extProvRes.status === "fulfilled" && Array.isArray(extProvRes.value.providers) ? extProvRes.value.providers : [],
        externalAgentSessions: extSessRes.status === "fulfilled" && Array.isArray(extSessRes.value.sessions) ? extSessRes.value.sessions : [],
        githubStatus: nextGithubStatus,
        githubRepositories: ghReposRes.status === "fulfilled" && Array.isArray(ghReposRes.value.repositories) ? ghReposRes.value.repositories : [],
        permissions: { tasksDenied403 },
      },
    };
  }

  renderAll();
  syncPolling();
}

function handleSessionLost() {
  stopPolling();
  voiceController.stopSpeaking({ silent: true });
  voiceController.stopRecording({ discard: true });
  clearSessionSnapshot();
  state = {
    ...state,
    messages: [],
    session: { authenticated: false, csrfToken: null, model: null, provider: null, persistencePaused: false },
    activeRepoId: null,
    activeRepoFileQuery: "",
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
    if (session.authenticated) {
      const serverWsId = session.active_workspace_id || null;
      if (state.scope.workspaceId !== serverWsId) {
        state = serverWsId
          ? {
            ...state,
            scope: {
              ...state.scope,
              kind: "workspace",
              workspaceId: serverWsId,
              workspaceName: null,
              projectId: null,
              projectName: null,
            },
          }
          : setWorkspaceScope(state, null);
      }
      // Single refresh on boot; auto-selects workspace when exactly one exists and none is set
      await refreshWorkspaceData({ autoSelectSingle: !serverWsId });
      if (state.scope.workspaceId && !state.scope.workspaceName) {
        const match = state.data.workspaces.find((w) => w && w.id === state.scope.workspaceId);
        if (match) {
          state = { ...state, scope: { ...state.scope, workspaceName: sanitizeText(match.name, 160) } };
          renderScopeSelectors();
        }
      }
      if (state.activeDestination !== "galaxy") navigateTo(state.activeDestination);
    } else {
      renderAll();
    }
  } catch {
    renderAll();
  }
}

// ---- Action Handlers ----
async function loadJobArtifacts(jobId) {
  try {
    const res = await api.getEngineeringArtifacts(jobId);
    state = {
      ...state,
      activeJobId: jobId,
      data: { ...state.data, activeJobArtifacts: Array.isArray(res.artifacts) ? res.artifacts : [] },
    };
    renderDiffViewer(viewDom.diffViewer, state.data.activeJobArtifacts, state.language);
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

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
    syncPolling();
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
    setStatus(L(state.language, `Authorized · ${updated?.state || "ok"}`, `تم الاعتماد · ${updated?.state || "ok"}`));
    if ($("approvals-dialog").open) openApprovalsDialog();
    renderAll();
    syncPolling();
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  } finally {
    setCoreState("idle");
  }
}

async function handleVerifyEngineeringJob(jobId) {
  try {
    const res = await api.verifyEngineeringJob(jobId);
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
    if ($("approvals-dialog").open) openApprovalsDialog();
    renderAll();
    syncPolling();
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
    if ($("approvals-dialog").open) openApprovalsDialog();
    renderAll();
    syncPolling();
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleInspectWorkflow(runId) {
  try {
    const detail = await api.getWorkflow(runId);
    state = { ...state, data: { ...state.data, selectedWorkflowDetail: detail } };
    renderAutomationsView(state, viewDom, viewActions);
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleInspectProject(projectId) {
  try {
    const [projRes, memRes] = await Promise.allSettled([
      api.getProject(projectId),
      api.getProjectMemories(projectId),
    ]);
    const detail = projRes.status === "fulfilled" ? projRes.value : null;
    if (!detail) return;
    const memories = memRes.status === "fulfilled" && Array.isArray(memRes.value.memories) ? memRes.value.memories : [];
    state = {
      ...state,
      data: { ...state.data, selectedProjectDetail: { ...detail, memories } },
    };
    renderProjectsView(state, viewDom, viewActions);
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleDeleteProjectMemory(projectId, memId) {
  try {
    await api.deleteProjectMemory(projectId, memId);
    await handleInspectProject(projectId);
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleApproveProjectPlan(projectId, planSha, planRevision) {
  const rev = Number(planRevision);
  if (!Number.isInteger(rev)) {
    setStatus(mapErrorMessage("explicit_review_required", state.language), true);
    return;
  }
  try {
    await api.approveProjectPlan(projectId, {
      expected_plan_revision: rev,
      expected_plan_sha256: planSha,
      confirmed: true,
      triggerSource: "ui_click",
    });
    setStatus(t("approvePlan", state.language));
    await handleInspectProject(projectId);
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleInspectTask(taskId) {
  try {
    const [taskRes, plansRes, eventsRes] = await Promise.allSettled([
      api.getTaskDetail(taskId),
      api.getTaskPlans(taskId),
      api.getTaskEvents(taskId),
    ]);
    if (taskRes.status !== "fulfilled") return;
    state = {
      ...state,
      data: {
        ...state.data,
        selectedTaskDetail: {
          task: taskRes.value.task || taskRes.value,
          plans: plansRes.status === "fulfilled" && Array.isArray(plansRes.value.plans) ? plansRes.value.plans : [],
          events: eventsRes.status === "fulfilled" && Array.isArray(eventsRes.value.events) ? eventsRes.value.events : [],
        },
      },
    };
    renderProjectsView(state, viewDom, viewActions);
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleDecideMemoryCandidate(cand, decision, body) {
  try {
    await api.decideMemoryCandidate(cand.id, decision, {
      ...body,
      triggerSource: "ui_click",
      confirmed_snapshot: true,
    });
    setStatus(decision === "approve" ? t("approveMemory", state.language) : t("rejectMemory", state.language));
    await refreshWorkspaceData();
    if ($("approvals-dialog").open) openApprovalsDialog();
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

function extractCitationLabels(citations) {
  if (!Array.isArray(citations)) return [];
  const seen = new Set();
  const out = [];
  for (const cit of citations) {
    const raw = typeof cit === "string"
      ? cit
      : (cit && typeof cit === "object" ? (cit.label || cit.citation_label || cit.id || "") : "");
    if (typeof raw !== "string") continue;
    const match = raw.trim().match(/^\[?(D[A-Za-z0-9_-]*)\]?(?:[:\s].*)?$/);
    if (!match) continue;
    const label = match[1];
    if (!seen.has(label)) {
      seen.add(label);
      out.push(label);
      if (out.length >= 5) break;
    }
  }
  return out;
}

async function handleCreateCandidateFromEvidence(msg) {
  if (!state.scope.workspaceId) {
    setStatus(mapErrorMessage("workspace_selection_required", state.language), true);
    return;
  }
  const content = sanitizeText(msg?.text || "", 2000).trim();
  if (!content) return;
  const citationLabels = extractCitationLabels(msg?.citations);
  const payload = msg?.evidence_request_id && citationLabels.length
    ? {
      expected_workspace_id: state.scope.workspaceId,
      content,
      evidence_request_id: msg.evidence_request_id,
      citation_labels: citationLabels,
    }
    : {
      expected_workspace_id: state.scope.workspaceId,
      content,
      user_authored: true,
    };
  try {
    await api.createMemoryCandidate(payload);
    setStatus(L(state.language, "Memory candidate saved for review.", "تم حفظ مقترح الذاكرة للمراجعة."));
    await refreshWorkspaceData();
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleOpenConversation(convId) {
  try {
    const res = await api.getConversationDetail(convId);
    const rawMsgs = res?.conversation?.messages || res?.messages || [];
    const msgs = Array.isArray(rawMsgs) ? rawMsgs : [];
    state = {
      ...state,
      messages: msgs.map((m) => ({
        role: m.role === "user" ? "user" : "assistant",
        text: sanitizeText(m.content || m.text || "", 8000),
        citations: m.citations,
        evidence: m.evidence,
        intent_proposal: m.intent_proposal || null,
        tool_proposal: m.tool_proposal || null,
        abstained: Boolean(m.abstained),
      })),
    };
    navigateTo("conversations");
    renderConversationsView(state, viewDom, viewActions);
    scrollChatToBottom();
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleDeleteConversation(convId) {
  try {
    await api.deleteConversation(convId);
    await refreshWorkspaceData();
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleExploreRepository(repoId, query) {
  state.activeRepoId = repoId;
  state.activeRepoFileQuery = query || "";
  const [filesRes, commitsRes] = await Promise.allSettled([
    api.getRepositoryFiles(repoId, query || ""),
    api.getRepositoryCommits(repoId),
  ]);
  state = {
    ...state,
    data: {
      ...state.data,
      activeRepoFiles: filesRes.status === "fulfilled" && Array.isArray(filesRes.value.files) ? filesRes.value.files : [],
      activeRepoCommits: commitsRes.status === "fulfilled" && Array.isArray(commitsRes.value.commits) ? commitsRes.value.commits : [],
    },
  };
  renderKnowledgeView(state, viewDom, viewActions);
}

async function handleInspectSkill(skillId) {
  try {
    const detail = await api.getSkillDetail(skillId);
    state = { ...state, data: { ...state.data, selectedSkillDetail: detail } };
    renderToolsView(state, viewDom, viewActions);
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleApproveSkill(skillId, expectedSha256) {
  try {
    await api.approveSkill(skillId, {
      expected_sha256: expectedSha256,
      confirmed: true,
      triggerSource: "ui_click",
    });
    setStatus(t("approveSkill", state.language));
    await refreshWorkspaceData();
    await handleInspectSkill(skillId);
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleRevokeSkill(skillId) {
  try {
    await api.revokeSkill(skillId);
    setStatus(t("revokeSkill", state.language));
    await refreshWorkspaceData();
    await handleInspectSkill(skillId);
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleDecideProactivity(id, op) {
  try {
    await api.decideProactivitySuggestion(id, op, op === "snooze" ? { snooze_seconds: 3600 } : {});
    await refreshWorkspaceData();
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleCreatePersonalTask(title) {
  try {
    await api.createPersonalTask({ title });
    await refreshWorkspaceData();
    return true;
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
    return false;
  }
}

async function handleCompletePersonalTask(id) {
  try {
    await api.completePersonalTask(id);
    await refreshWorkspaceData();
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleAckPersonalReminder(id) {
  try {
    await api.ackPersonalReminder(id);
    await refreshWorkspaceData();
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleDecideCodingProposal(prop, decision) {
  try {
    const body = {
      patch_sha256: prop.patch_sha256 || prop.sha256,
      confirmed: true,
      triggerSource: "ui_click",
    };
    if (decision === "approve") await api.approveCodingFileChange(prop.id, body);
    else await api.rejectCodingFileChange(prop.id, body);
    await refreshWorkspaceData();
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleAuthorizeExternalSession(sess) {
  try {
    await api.authorizeExternalAgentSession(sess.id, {
      expected_contract_sha256: sess.contract_sha256 || sess.expected_contract_sha256,
      confirmed: true,
      triggerSource: "ui_click",
    });
    await refreshWorkspaceData();
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleSaveProactivityPrefs(body) {
  try {
    await api.updateProactivityPreferences(body);
    setStatus(L(state.language, "Saved", "تم الحفظ"));
    await refreshWorkspaceData();
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleSaveConvMemorySettings(body) {
  try {
    await api.updateConversationMemorySettings(body);
    setStatus(L(state.language, "Saved", "تم الحفظ"));
    await refreshWorkspaceData();
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

async function handleSavePersonalPrefs(body) {
  try {
    await api.updatePersonalPreferences(body);
    setStatus(L(state.language, "Saved", "تم الحفظ"));
    await refreshWorkspaceData();
  } catch (err) {
    setStatus(mapErrorMessage(err.code, state.language), true);
  }
}

function formatMessageWithContext(rawText) {
  const attached = state.composer.attachedContextNodeIds;
  if (!attached.length) return rawText.slice(0, MAX_MESSAGE_CHARS);
  const graph = buildGalaxyGraph(state);
  const labels = attached
    .map((id) => graph.nodes.find((n) => n.id === id)?.label || id)
    .slice(0, 4)
    .map((lbl) => sanitizeText(lbl, 40));
  const prefix = `[Context: ${labels.join(", ")}] `;
  if (prefix.length >= MAX_MESSAGE_CHARS - 20) return rawText.slice(0, MAX_MESSAGE_CHARS);
  return `${prefix}${rawText}`.slice(0, MAX_MESSAGE_CHARS);
}

async function submitComposerMessage(rawText, { voiceMode = false, voiceLanguage = null } = {}) {
  if (!state.session.authenticated || state.composer.busy) return;
  const trimmed = String(rawText || "").trim();
  if (!trimmed) return;
  if (trimmed.length > MAX_MESSAGE_CHARS) {
    setStatus(t("messageTooLong", state.language), true);
    return;
  }

  const mode = state.composer.mode;
  const isWorkflowMode = mode === "workflow";
  const outboundText = formatMessageWithContext(trimmed);
  const tempId = `pending-${Date.now()}`;
  let didError = false;

  clearCoreErrorTimer();
  state = { ...state, composer: { ...state.composer, busy: true } };
  state = setDraft(state, "");
  $("composer-input").value = "";
  updateCharCounter();
  persistSnapshot();

  if (!isWorkflowMode && state.activeDestination !== "conversations") {
    navigateTo("conversations");
  }

  const nextMessages = [
    ...state.messages,
    { role: "user", text: outboundText, voice_mode: voiceMode },
  ];
  if (!isWorkflowMode) {
    nextMessages.push({
      id: tempId,
      role: "assistant",
      thinking: true,
      text: t("thinkingReply", state.language),
    });
  }
  state = { ...state, messages: nextMessages };
  renderSessionChrome();
  renderConversationsView(state, viewDom, viewActions);
  scrollChatToBottom();
  setCoreState("thinking");

  try {
    if (isWorkflowMode) {
      const res = await api.createWorkflowFromGoal(outboundText, { autoRun: true });
      const wf = res.workflow;
      if (wf) {
        state = {
          ...state,
          data: { ...state.data, workflows: [wf, ...state.data.workflows.filter((w) => w.id !== wf.id)] },
          messages: [
            ...state.messages,
            { role: "assistant", text: `Workflow ${formatStatusLabel(wf.state, state.language)}: ${wf.goal}`, workflow: wf },
          ],
        };
      }
      navigateTo("automations");
      setStatus(`Workflow · ${formatStatusLabel(wf?.state || "created", state.language)}`);
    } else {
      const res = await api.sendChat({
        message: outboundText,
        mode,
        voiceMode,
      });
      const replyText = res.reply || res.response || res.message || "";
      const wf = res.workflow || null;
      if (wf) {
        state = {
          ...state,
          data: { ...state.data, workflows: [wf, ...state.data.workflows.filter((w) => w.id !== wf.id)] },
        };
      }
      const assistantMsg = {
        id: tempId,
        role: "assistant",
        text: replyText,
        workflow: wf,
        citations: res.citations,
        evidence: res.evidence || res.evidence_items,
        abstained: Boolean(res.abstained),
        intent_proposal: res.intent_proposal || null,
        tool_proposal: res.tool_proposal || null,
        intent: res.intent || res.intent_proposal || null,
        tool: res.tool || res.tool_proposal || null,
        tool_calls: res.tool_calls,
        action_preview: res.action_preview,
        candidate_creation_allowed: Boolean(res.candidate_creation_allowed),
        evidence_request_id: res.evidence_request_id || null,
        language: res.language || voiceLanguage || undefined,
      };
      state = {
        ...state,
        messages: state.messages.map((m) => (m && m.id === tempId ? assistantMsg : m)),
      };
      setStatus("");
      if (voiceMode && !state.ui.voiceMuted && state.data.voice?.tts_ready) {
        voiceController.speak(replyText, res.language || voiceLanguage || state.ui.voiceLanguage);
      }
    }
  } catch (err) {
    didError = true;
    const friendlyError = mapErrorMessage(err.code, state.language);
    if (!isWorkflowMode) {
      state = {
        ...state,
        messages: state.messages.map((m) => (
          m && m.id === tempId
            ? { id: tempId, role: "assistant", error: true, text: friendlyError }
            : m
        )),
      };
    }
    state = setDraft(state, trimmed);
    $("composer-input").value = trimmed;
    updateCharCounter();
    persistSnapshot();
    setStatus(friendlyError, true);
    setCoreErrorBriefly(2500);
  } finally {
    state = { ...state, composer: { ...state.composer, busy: false } };
    if (!didError) setCoreState("idle");
    renderAll();
    if (!isWorkflowMode) scrollChatToBottom();
    syncPolling();
  }
}

function handleComposerSubmit(event) {
  event.preventDefault();
  submitComposerMessage($("composer-input").value);
}

// ---- Lifecycle & Teardown ----
function teardownShell() {
  if (disposed) return;
  disposed = true;
  stopPolling();
  clearCoreErrorTimer();
  clearTimeout(hoverTimers.side);
  clearTimeout(hoverTimers.top);
  hoverTimers.side = null;
  hoverTimers.top = null;
  clearTimeout(comboboxBlurTimer);
  comboboxBlurTimer = null;
  if (shellResizeObserver) {
    shellResizeObserver.disconnect();
    shellResizeObserver = null;
  }
  voiceController.dispose();
  galaxyStage.dispose();
  updateGalaxyHostMetrics();
}

// ---- Bind DOM events ----
function bindEvents() {
  document.querySelectorAll("#destinations-nav [data-dest]").forEach((btn) => {
    btn.addEventListener("click", () => navigateTo(btn.dataset.dest));
  });

  $("lang-toggle").addEventListener("click", () => {
    state = setLanguage(state, state.language === "en" ? "ar" : "en");
    saveDisplayPrefs(state);
    renderAll();
  });

  $("pin-sidebar").addEventListener("click", () => {
    state.shell.sidebarPinned = !state.shell.sidebarPinned;
    state.shell.sidebarOpen = state.shell.sidebarPinned;
    saveDisplayPrefs(state);
    applyShellChrome();
  });

  $("side-edge").addEventListener("click", () => {
    state.shell.sidebarOpen = !state.shell.sidebarOpen;
    if (!state.shell.sidebarOpen) state.shell.sidebarPinned = false;
    saveDisplayPrefs(state);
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

  // Scope selectors
  $("workspace-select").addEventListener("change", (e) => {
    switchWorkspaceScope(e.target.value || null);
  });
  $("project-select").addEventListener("change", (e) => {
    switchProjectScope(e.target.value || null);
  });

  // Search & filters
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

  // Explore combobox
  const combobox = $("explore-combobox");
  combobox.addEventListener("input", (e) => renderComboboxSuggestions(e.target.value));
  combobox.addEventListener("focus", (e) => {
    if (e.target.value.trim()) renderComboboxSuggestions(e.target.value);
  });
  combobox.addEventListener("blur", () => {
    clearTimeout(comboboxBlurTimer);
    comboboxBlurTimer = setTimeout(() => {
      comboboxBlurTimer = null;
      closeCombobox();
    }, 120);
  });
  combobox.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if ($("explore-suggestions").hidden) renderComboboxSuggestions(combobox.value);
      else moveComboboxActive(1);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      moveComboboxActive(-1);
    } else if (e.key === "Enter" && !$("explore-suggestions").hidden && comboboxActiveIdx >= 0) {
      e.preventDefault();
      const target = comboboxItems[comboboxActiveIdx];
      if (target) {
        combobox.value = target.label;
        closeCombobox();
        selectAndFocusNode(target.id);
      }
    } else if (e.key === "Escape" && !$("explore-suggestions").hidden) {
      e.stopPropagation();
      closeCombobox();
    }
  });

  // Browse nodes dialog
  $("btn-browse-nodes").addEventListener("click", openBrowseDialog);
  $("browse-nodes-close").addEventListener("click", () => $("browse-nodes-dialog").close());
  $("browse-nodes-dialog").addEventListener("close", () => {
    if (returnFocusEl && typeof returnFocusEl.focus === "function") returnFocusEl.focus();
    returnFocusEl = null;
  });
  $("browse-nodes-search").addEventListener("input", (e) => {
    browseQuery = e.target.value;
    browsePage = 0;
    renderBrowseNodesDialog();
  });
  $("browse-nodes-prev").addEventListener("click", () => {
    browsePage = Math.max(0, browsePage - 1);
    renderBrowseNodesDialog();
  });
  $("browse-nodes-next").addEventListener("click", () => {
    browsePage += 1;
    renderBrowseNodesDialog();
  });

  // Display popover & FPS controls (synced with Settings)
  $("btn-display-popover").addEventListener("click", () => {
    const pop = $("display-popover");
    const nextOpen = pop.hidden;
    pop.hidden = !nextOpen;
    $("btn-display-popover").setAttribute("aria-expanded", String(nextOpen));
    if (nextOpen) {
      returnFocusEl = $("btn-display-popover");
      updateRenderBadge();
    }
  });
  $("btn-display-popover-close").addEventListener("click", () => {
    closeDisplayPopover();
    $("btn-display-popover").focus();
  });
  $("display-fps-30").addEventListener("click", () => applyFpsCap(30));
  $("display-fps-60").addEventListener("click", () => applyFpsCap(60));
  $("settings-fps-30").addEventListener("click", () => applyFpsCap(30));
  $("settings-fps-60").addEventListener("click", () => applyFpsCap(60));

  $("display-reduced-motion").addEventListener("change", (e) => {
    state.shell.reducedMotion = e.target.checked;
    galaxyStage.setDisplayOptions({ reducedMotion: state.shell.reducedMotion });
    saveDisplayPrefs(state);
    applyShellChrome();
  });
  $("display-show-edges").addEventListener("change", (e) => {
    state.ui.showEdges = e.target.checked;
    galaxyStage.setDisplayOptions({ showEdges: state.ui.showEdges });
    saveDisplayPrefs(state);
  });
  $("display-node-scale").addEventListener("input", (e) => {
    const val = Math.min(1.6, Math.max(0.6, Number(e.target.value) || 1));
    state.ui.nodeScale = val;
    $("display-node-scale-val").textContent = `${val.toFixed(1)}×`;
    galaxyStage.setDisplayOptions({ nodeScale: val });
    saveDisplayPrefs(state);
  });
  $("display-show-core").addEventListener("change", (e) => {
    state.shell.showCore = e.target.checked;
    saveDisplayPrefs(state);
    applyShellChrome();
  });

  document.addEventListener("pointerdown", (e) => {
    const pop = $("display-popover");
    if (!pop.hidden && !pop.contains(e.target) && !$("btn-display-popover").contains(e.target)) {
      closeDisplayPopover();
    }
  });

  // Camera controls
  $("cam-zoom-in").addEventListener("click", () => galaxyStage.zoomBy(1.2));
  $("cam-zoom-out").addEventListener("click", () => galaxyStage.zoomBy(0.83));
  $("cam-reset").addEventListener("click", () => galaxyStage.resetView());

  // Inspector tabs (RTL-aware ArrowLeft/ArrowRight)
  document.querySelectorAll("[data-inspector-tab]").forEach((tabBtn) => {
    tabBtn.addEventListener("click", () => {
      state = setInspectorTab(state, tabBtn.dataset.inspectorTab);
      persistSnapshot();
      renderInspector();
    });
    tabBtn.addEventListener("keydown", (e) => {
      if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
      e.preventDefault();
      const idx = INSPECTOR_TABS.indexOf(tabBtn.dataset.inspectorTab);
      const delta = (e.key === "ArrowRight" ? 1 : -1) * (state.dir === "rtl" ? -1 : 1);
      const next = INSPECTOR_TABS[(idx + delta + INSPECTOR_TABS.length) % INSPECTOR_TABS.length];
      state = setInspectorTab(state, next);
      persistSnapshot();
      renderInspector();
      $(`tab-btn-${next}`).focus();
    });
  });

  $("insp-open-record").addEventListener("click", () => {
    const graph = buildGalaxyGraph(state);
    const node = graph.nodes.find((n) => n.id === state.selectedNodeId);
    if (!node) return;
    if (node.category === "project" && node.rawId) {
      navigateTo("projects");
      handleInspectProject(node.rawId);
    } else if (node.category === "repository" && node.rawId) {
      navigateTo("knowledge");
      handleExploreRepository(node.rawId, "");
    } else if (node.category === "workflow" && node.rawId) {
      navigateTo("automations");
      handleInspectWorkflow(node.rawId);
    } else if (node.category === "task" && node.rawId) {
      navigateTo("projects");
      handleInspectTask(node.rawId);
    } else if (node.category === "skill" && node.rawId) {
      navigateTo("tools");
      handleInspectSkill(node.rawId);
    } else if (node.category === "conversation" && node.rawId) {
      navigateTo("conversations");
      handleOpenConversation(node.rawId);
    } else if (node.category === "workspace" && node.rawId) {
      switchWorkspaceScope(node.rawId);
    } else if (node.destination) {
      navigateTo(node.destination);
    }
  });
  $("insp-focus-node").addEventListener("click", () => {
    if (state.selectedNodeId) galaxyStage.focusNode(state.selectedNodeId);
  });
  $("insp-ask-context").addEventListener("click", () => {
    if (state.selectedNodeId) {
      state = toggleContextNode(state, state.selectedNodeId);
      renderContextChips();
      renderInspector();
      $("composer-input").focus();
    }
  });
  $("insp-clear-sel").addEventListener("click", () => {
    updateGalaxyHoverTooltip(null, null);
    state = { ...state, selectedNodeId: null };
    persistSnapshot();
    renderGalaxy();
    renderInspector();
  });

  // Composer & Voice
  $("composer-input").addEventListener("input", (e) => {
    const val = e.target.value;
    state = setDraft(state, val);
    updateCharCounter();
    persistSnapshot();
  });
  $("composer-input").addEventListener("keydown", (e) => {
    if (
      e.key === "Enter"
      && !e.shiftKey
      && !e.ctrlKey
      && !e.metaKey
      && !e.altKey
      && !e.isComposing
    ) {
      e.preventDefault();
      const form = $("composer-form");
      if (typeof form.requestSubmit === "function") form.requestSubmit();
      else submitComposerMessage($("composer-input").value);
    }
  });
  $("composer-mode").addEventListener("change", (e) => {
    state = setComposerMode(state, e.target.value);
    $("composer-input").placeholder = getComposerPlaceholder(state);
    persistSnapshot();
  });
  $("composer-form").addEventListener("submit", handleComposerSubmit);

  $("btn-voice-ptt").addEventListener("click", () => {
    if (!state.session.authenticated) return;
    if (voiceController.getState().recording) voiceController.stopRecording();
    else voiceController.startRecording();
  });
  $("btn-voice-stop").addEventListener("click", () => {
    voiceController.stopSpeaking();
    if (voiceController.getState().recording) voiceController.stopRecording();
  });
  $("btn-voice-mute").addEventListener("click", () => {
    const nextMuted = !voiceController.getState().muted;
    voiceController.setMuted(nextMuted);
    state.ui.voiceMuted = nextMuted;
    saveDisplayPrefs(state);
  });
  $("voice-lang-select").addEventListener("change", (e) => {
    voiceController.setLanguage(e.target.value);
    state.ui.voiceLanguage = voiceController.getState().language;
    saveDisplayPrefs(state);
  });

  // Collapsible forms: Create Project & Propose Memory Candidate
  $("btn-new-project").addEventListener("click", () => {
    const form = $("project-create-form");
    const open = form.hidden;
    form.hidden = !open;
    $("btn-new-project").setAttribute("aria-expanded", String(open));
    if (open) $("project-create-name").focus();
  });
  $("project-create-cancel").addEventListener("click", () => {
    $("project-create-form").hidden = true;
    $("btn-new-project").setAttribute("aria-expanded", "false");
  });
  $("project-create-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.currentTarget;
    const submitBtn = form.querySelector('button[type="submit"]');
    const name = $("project-create-name").value.trim();
    const description = $("project-create-desc").value.trim();
    if (!name) return;
    if (submitBtn) submitBtn.disabled = true;
    try {
      await api.createProject({ name, description });
      $("project-create-name").value = "";
      $("project-create-desc").value = "";
      form.hidden = true;
      $("btn-new-project").setAttribute("aria-expanded", "false");
      await refreshWorkspaceData();
    } catch (err) {
      setStatus(mapErrorMessage(err.code, state.language), true);
    } finally {
      if (submitBtn && submitBtn.isConnected) submitBtn.disabled = false;
    }
  });

  $("btn-new-memory-candidate").addEventListener("click", () => {
    const form = $("memory-candidate-form");
    const open = form.hidden;
    form.hidden = !open;
    $("btn-new-memory-candidate").setAttribute("aria-expanded", String(open));
    clearMemoryCandidateError();
    if (open) $("memory-candidate-content").focus();
  });
  $("memory-candidate-cancel").addEventListener("click", () => {
    $("memory-candidate-form").hidden = true;
    $("btn-new-memory-candidate").setAttribute("aria-expanded", "false");
    clearMemoryCandidateError();
  });
  $("memory-candidate-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.currentTarget;
    const submitBtn = form.querySelector('button[type="submit"]');
    const contentEl = $("memory-candidate-content");
    const content = contentEl.value.trim();
    if (!content) return;
    if (!state.scope.workspaceId) {
      showMemoryCandidateError(mapErrorMessage("workspace_selection_required", state.language));
      return;
    }
    clearMemoryCandidateError();
    if (submitBtn) submitBtn.disabled = true;
    try {
      await api.createMemoryCandidate({
        expected_workspace_id: state.scope.workspaceId,
        content,
        user_authored: true,
      });
      contentEl.value = "";
      form.hidden = true;
      $("btn-new-memory-candidate").setAttribute("aria-expanded", "false");
      setStatus(L(state.language, "Memory candidate saved for review.", "تم حفظ مقترح الذاكرة للمراجعة."));
      await refreshWorkspaceData();
    } catch (err) {
      const msg = mapErrorMessage(err.code, state.language);
      showMemoryCandidateError(msg);
      setStatus(msg, true);
    } finally {
      if (submitBtn && submitBtn.isConnected) submitBtn.disabled = false;
    }
  });

  // View toggles
  $("toggle-archived-tasks").addEventListener("change", (e) => {
    state.ui.includeArchivedTasks = e.target.checked;
    saveDisplayPrefs(state);
    refreshWorkspaceData();
  });
  $("toggle-pending-skills").addEventListener("change", (e) => {
    state.ui.showPendingSkills = e.target.checked;
    saveDisplayPrefs(state);
    refreshWorkspaceData();
  });

  // Refresh buttons
  for (const id of [
    "galaxy-refresh",
    "btn-refresh-conversations",
    "projects-refresh",
    "automations-refresh",
    "knowledge-refresh",
    "tools-refresh",
  ]) {
    $(id).addEventListener("click", () => refreshWorkspaceData());
  }

  // Pairing & Approvals modals
  const openPair = () => {
    returnFocusEl = document.activeElement;
    $("pair-error").hidden = true;
    $("pair-code-input").value = "";
    if (!$("pair-dialog").open) $("pair-dialog").showModal();
    $("pair-code-input").focus();
  };
  $("pair-open-btn").addEventListener("click", openPair);
  $("galaxy-pair-cta").addEventListener("click", openPair);
  $("pair-dialog-close").addEventListener("click", () => $("pair-dialog").close());
  $("pair-dialog").addEventListener("close", () => {
    if (returnFocusEl && typeof returnFocusEl.focus === "function") returnFocusEl.focus();
    returnFocusEl = null;
  });
  $("pair-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const submitBtn = $("pair-submit-btn");
    const code = $("pair-code-input").value.trim();
    if (!code) return;
    if (submitBtn) submitBtn.disabled = true;
    try {
      const res = await api.pair(code);
      const nextWsId = res.active_workspace_id || null;
      const wsChanged = state.scope.workspaceId !== nextWsId;
      const nextBaseState = nextWsId
        ? {
          ...state,
          scope: {
            ...state.scope,
            kind: wsChanged ? "workspace" : (state.scope.projectId ? "project" : "workspace"),
            workspaceId: nextWsId,
            workspaceName: wsChanged ? null : state.scope.workspaceName,
            projectId: wsChanged ? null : state.scope.projectId,
            projectName: wsChanged ? null : state.scope.projectName,
          },
        }
        : setWorkspaceScope(state, null);
      state = {
        ...nextBaseState,
        session: {
          authenticated: Boolean(res.authenticated),
          csrfToken: res.csrf_token || null,
          model: res.model || null,
          provider: res.provider || null,
          persistencePaused: false,
        },
      };
      $("pair-dialog").close();
      await refreshWorkspaceData({ autoSelectSingle: !nextWsId });
    } catch (err) {
      const errEl = $("pair-error");
      errEl.textContent = mapErrorMessage(err.code, state.language);
      errEl.hidden = false;
    } finally {
      if (submitBtn && submitBtn.isConnected) submitBtn.disabled = false;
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
  $("approvals-dialog").addEventListener("close", () => {
    if (returnFocusEl && typeof returnFocusEl.focus === "function") returnFocusEl.focus();
    returnFocusEl = null;
  });

  // Settings preferences
  $("pref-pin-sidebar").addEventListener("change", (e) => {
    state.shell.sidebarPinned = e.target.checked;
    state.shell.sidebarOpen = e.target.checked;
    saveDisplayPrefs(state);
    applyShellChrome();
  });
  $("pref-edge-reveal").addEventListener("change", (e) => {
    state.shell.edgeReveal = e.target.checked;
    saveDisplayPrefs(state);
  });
  $("pref-reduced-motion").addEventListener("change", (e) => {
    state.shell.reducedMotion = e.target.checked;
    galaxyStage.setDisplayOptions({ reducedMotion: state.shell.reducedMotion });
    saveDisplayPrefs(state);
    applyShellChrome();
  });
  $("pref-show-core").addEventListener("change", (e) => {
    state.shell.showCore = e.target.checked;
    saveDisplayPrefs(state);
    applyShellChrome();
  });

  // Global keyboard shortcuts
  document.addEventListener("keydown", (e) => {
    if ($("pair-dialog").open || $("approvals-dialog").open || $("browse-nodes-dialog").open) return;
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
      const activeTag = (document.activeElement?.tagName || "").toLowerCase();
      const inFormControl = activeTag === "input" || activeTag === "textarea" || activeTag === "select";
      if (!$("display-popover").hidden) {
        closeDisplayPopover();
        if (returnFocusEl && typeof returnFocusEl.focus === "function") returnFocusEl.focus();
        returnFocusEl = null;
      } else if (!state.shell.sidebarPinned && state.shell.sidebarOpen) {
        state.shell.sidebarOpen = false;
        applyShellChrome();
      } else if (state.selectedNodeId && !inFormControl) {
        updateGalaxyHoverTooltip(null, null);
        state = { ...state, selectedNodeId: null };
        persistSnapshot();
        renderGalaxy();
        renderInspector();
      }
    }
  });

  // Tab visibility & unload lifecycle
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      galaxyStage.pause();
      stopPolling();
    } else {
      if (state.activeDestination === "galaxy") galaxyStage.resume();
      syncPolling();
    }
    updateGalaxyHostMetrics();
  });
  window.addEventListener("pagehide", (event) => {
    if (!event.persisted) teardownShell();
  });
  window.addEventListener("beforeunload", teardownShell);
}

bindEvents();
startResizeObserver();
renderAll();
checkInitialSession();
