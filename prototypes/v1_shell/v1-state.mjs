/**
 * Pure ES module state, i18n, scope, graph-projection, and fail-closed approval
 * logic for the Jarvis V1 Unified Conversational Frontend Shell.
 *
 * Security invariants:
 * - Zero DOM dependencies; safe to import and unit-test directly in Node.
 * - Never fabricates authorization or executes actions.
 * - Workflow/engineering approvals fail closed unless triggered by an explicit
 *   UI click with confirmed === true and a valid 64-hex SHA-256 digest.
 * - Voice input may NEVER authorize or confirm an approval.
 */

export const DESTINATIONS = Object.freeze([
  "galaxy",
  "conversations",
  "projects",
  "automations",
  "knowledge",
  "tools",
  "settings",
]);

export const INSPECTOR_TABS = Object.freeze([
  "overview",
  "relationships",
  "actions",
]);

export const COMPOSER_MODES = Object.freeze([
  "general",
  "evidence",
  "workflow",
]);

export const SUPPORTED_LANGUAGES = Object.freeze(["en", "ar"]);

export const GRAPH_CATEGORIES = Object.freeze([
  "workspace",
  "project",
  "repository",
  "workflow",
  "memory",
  "skill",
]);

export const HEX32_RE = /^[0-9a-f]{32}$/;
export const SHA256_HEX_RE = /^[0-9a-f]{64}$/;

const CONTROL_CHARS_RE = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g;

const ACTIVE_TERMINAL_STATES = new Set([
  "completed",
  "failed",
  "cancelled",
  "interrupted",
  "quarantined",
]);

export const LABELS = Object.freeze({
  brand: { en: "Jarvis", ar: "جارفس" },
  brandSub: { en: "V1 Unified Shell", ar: "الواجهة الموحدة V1" },
  toggleSidebar: { en: "Toggle navigation", ar: "تبديل قائمة التنقل" },
  toggleToolbar: { en: "Toggle top toolbar", ar: "تبديل الشريط العلوي" },
  pinSidebar: { en: "Pin navigation", ar: "تثبيت قائمة التنقل" },
  unpinSidebar: { en: "Unpin navigation", ar: "إلغاء تثبيت القائمة" },
  closeToolbar: { en: "Close top toolbar", ar: "إغلاق الشريط العلوي" },
  languageSwitch: { en: "العربية", ar: "EN" },
  destinationsNav: { en: "Destinations", ar: "الوجهات" },
  pinnedSection: { en: "Pinned", ar: "المثبتة" },
  globalScope: { en: "Global · All projects", ar: "عام · كل المشاريع" },
  allProjects: { en: "All projects", ar: "كل المشاريع" },
  workspaceLabel: { en: "Workspace", ar: "مساحة العمل" },
  projectLabel: { en: "Project", ar: "المشروع" },
  noWorkspace: { en: "No workspace (General)", ar: "بلا مساحة عمل (عام)" },
  searchPlaceholder: { en: "Search records & nodes…", ar: "ابحث في السجلات والعقد…" },
  approvals: { en: "Approvals", ar: "الموافقات" },
  pairBrowser: { en: "Pair browser", ar: "ربط المتصفح" },
  signOut: { en: "Sign out", ar: "تسجيل الخروج" },
  paired: { en: "Paired locally", ar: "مربوط محليًا" },
  unpaired: { en: "Not paired", ar: "غير مربوط" },
  pairTitle: { en: "Pair this browser with Jarvis", ar: "اربط هذا المتصفح بجارفس" },
  pairHint: {
    en: "Enter the one-time pairing code displayed in your local Jarvis service terminal.",
    ar: "أدخل رمز الربط لمرة واحدة الظاهر في طرفية خدمة جارفس المحلية.",
  },
  pairCodeLabel: { en: "Pairing code", ar: "رمز الربط" },
  pairSubmit: { en: "Connect securely", ar: "اتصال آمن" },
  close: { en: "Close", ar: "إغلاق" },

  dest_galaxy: { en: "Galaxy", ar: "المجرة" },
  dest_conversations: { en: "Conversations", ar: "المحادثات" },
  dest_projects: { en: "Projects", ar: "المشاريع" },
  dest_automations: { en: "Automations", ar: "الأتمتة" },
  dest_knowledge: { en: "Knowledge", ar: "المعرفة" },
  dest_tools: { en: "Tools & Skills", ar: "الأدوات والمهارات" },
  dest_settings: { en: "Settings", ar: "الإعدادات" },

  cat_workspace: { en: "Workspaces", ar: "مساحات العمل" },
  cat_project: { en: "Projects", ar: "المشاريع" },
  cat_repository: { en: "Repositories", ar: "المستودعات" },
  cat_workflow: { en: "Workflows", ar: "سير العمل" },
  cat_memory: { en: "Memories", ar: "الذكريات" },
  cat_skill: { en: "Skills", ar: "المهارات" },

  explore: { en: "Explore", ar: "استكشاف" },
  filters: { en: "Filters", ar: "تصفية" },
  resetFilters: { en: "Reset filters", ar: "إعادة ضبط التصفية" },
  inspector: { en: "Inspector", ar: "المفتش" },
  tab_overview: { en: "Overview", ar: "نظرة عامة" },
  tab_relationships: { en: "Relationships", ar: "العلاقات" },
  tab_actions: { en: "Actions", ar: "الإجراءات" },
  selectNodePrompt: {
    en: "Select a node from the Galaxy or Explore list to inspect it. Selection never attaches context automatically.",
    ar: "اختر عقدة من المجرة أو قائمة الاستكشاف لفحصها. لا يُرفق الاختيار تلقائيًا بالسياق.",
  },
  openRecord: { en: "Open record", ar: "فتح السجل" },
  focusNode: { en: "Focus", ar: "تركيز" },
  askWithContext: { en: "Ask with context", ar: "اسأل مع السياق" },
  clearSelection: { en: "Clear", ar: "مسح" },
  resetView: { en: "Reset view", ar: "إعادة ضبط العرض" },
  zoomIn: { en: "Zoom in", ar: "تكبير" },
  zoomOut: { en: "Zoom out", ar: "تصغير" },
  noGraphNodes: {
    en: "Pair your browser and select a workspace to visualize live workspaces, projects, repositories, workflows, memories, and skills.",
    ar: "اربط المتصفح واختر مساحة عمل لعرض المساحات والمشاريع والمستودعات وسير العمل والذكريات والمهارات الحية.",
  },

  mode_general: { en: "General chat", ar: "دردشة عامة" },
  mode_evidence: { en: "Knowledge (grounded)", ar: "المعرفة (موثقة)" },
  mode_workflow: { en: "Workflow goal", ar: "هدف سير عمل" },
  composerSend: { en: "Send", ar: "إرسال" },
  voicePtt: { en: "Push to talk", ar: "اضغط للتحدث" },
  voiceStop: { en: "Stop voice", ar: "إيقاف الصوت" },
  voiceGuardNotice: {
    en: "Voice is for conversation & goals only — approvals always require an explicit click.",
    ar: "الصوت للمحادثة والأهداف فقط — الموافقات تتطلب نقرًا صريحًا دائمًا.",
  },
  composerPlaceholderGeneral: {
    en: "Describe your goal or ask Jarvis in plain language…",
    ar: "صف هدفك أو اسأل جارفس بلغة طبيعية…",
  },
  composerPlaceholderEvidence: {
    en: "Ask a grounded question about this workspace's documents & memories…",
    ar: "اطرح سؤالًا موثقًا حول مستندات وذكريات مساحة العمل هذه…",
  },
  composerPlaceholderWorkflow: {
    en: "Describe an engineering or multi-step workflow goal (no IDs or paths needed)…",
    ar: "صف هدفًا هندسيًا أو سير عمل متعدد الخطوات (دون معرّفات أو مسارات)…",
  },
  composerPlaceholderUnpaired: {
    en: "Pair this browser to start talking to Jarvis…",
    ar: "اربط هذا المتصفح لبدء التحدث مع جارفس…",
  },

  coreIdle: { en: "Idle", ar: "خامل" },
  coreListening: { en: "Listening", ar: "يستمع" },
  coreThinking: { en: "Thinking", ar: "يفكر" },
  coreSpeaking: { en: "Speaking", ar: "يتحدث" },

  approvalCardTitle: { en: "Approval required", ar: "موافقة مطلوبة" },
  approvalDigestLabel: { en: "Approval SHA-256", ar: "بصمة الموافقة SHA-256" },
  approvalClickOnly: {
    en: "Click-only confirmation bound to this exact SHA-256 digest. Voice cannot approve this action.",
    ar: "تأكيد بالنقر فقط مرتبط بهذه البصمة SHA-256 تحديدًا. لا يمكن للصوت الموافقة على هذا الإجراء.",
  },
  approveExact: { en: "Approve exact action", ar: "الموافقة على الإجراء المحدد" },
  cancelRun: { en: "Cancel", ar: "إلغاء" },
  advanceRun: { en: "Advance", ar: "متابعة" },
  pauseRun: { en: "Pause", ar: "إيقاف مؤقت" },
  resumeRun: { en: "Resume", ar: "استئناف" },
  refresh: { en: "Refresh", ar: "تحديث" },

  scopeReadOnly: { en: "Read-only context paths", ar: "مسارات السياق للقراءة فقط" },
  scopeWritable: { en: "Writable paths", ar: "المسارات القابلة للكتابة" },
  scopeCreatable: { en: "Creatable paths", ar: "المسارات القابلة للإنشاء" },
  scopeEmpty: { en: "None declared", ar: "لا يوجد" },
  patchDiffTitle: { en: "Patch & Artifacts", ar: "التصحيح والمخرجات" },
  noApprovalsPending: { en: "No pending approvals.", ar: "لا توجد موافقات معلقة." },
  noWorkflowsYet: {
    en: "No workflows yet. Describe a goal in the composer using Workflow goal mode.",
    ar: "لا توجد مسارات عمل بعد. صف هدفًا في مربع الإدخال بوضع هدف سير عمل.",
  },
  noProjectsYet: {
    en: "No projects found in the active workspace.",
    ar: "لا توجد مشاريع في مساحة العمل النشطة.",
  },
  noRepositoriesYet: {
    en: "No authorized repositories in this workspace.",
    ar: "لا توجد مستودعات مصرح بها في مساحة العمل هذه.",
  },
  noMemoriesYet: {
    en: "No pending memory candidates.",
    ar: "لا توجد مقترحات ذاكرة معلقة.",
  },
  noSkillsYet: {
    en: "No reusable skills reported yet.",
    ar: "لم تُبلغ عن مهارات قابلة لإعادة الاستخدام بعد.",
  },
  noTasksYet: {
    en: "No tasks in the selected scope.",
    ar: "لا توجد مهام في النطاق المحدد.",
  },
  settingsNavHeading: { en: "Navigation & Layout", ar: "التنقل والتخطيط" },
  settingsPinLabel: { en: "Pin sidebar navigation", ar: "تثبيت شريط التنقل الجانبي" },
  settingsEdgeReveal: { en: "Reveal chrome on pointer approach", ar: "إظهار الأشرطة عند اقتراب المؤشر" },
  settingsReducedMotion: { en: "Reduce motion", ar: "تقليل الحركة" },
  settingsShowCore: { en: "Show Jarvis Core presence", ar: "إظهار نواة جارفس" },
  settingsSystemHeading: { en: "Local Intelligence & Voice", ar: "الذكاء المحلي والصوت" },
  settingsSecurityHeading: { en: "Session & Security Posture", ar: "الجلسة ووضع الأمان" },
  settingsCspNote: {
    en: "Loopback-only, zero-iframe, strict CSP shell. All mutating requests require X-Jarvis-CSRF.",
    ar: "واجهة محلية فقط، بلا إطارات مضمنة، وسياسة CSP صارمة. تتطلب الطلبات المعدِّلة ترويسة X-Jarvis-CSRF.",
  },
  emptyConversation: {
    en: "Start a conversation or submit a workflow goal below. Plans, scopes, approvals, and diffs appear inline.",
    ar: "ابدأ محادثة أو أرسل هدف سير عمل أدناه. تظهر الخطط والنطاقات والموافقات والفروقات مباشرة هنا.",
  },
});

const ERROR_MESSAGES = Object.freeze({
  authentication_required: {
    en: "Your local session expired. Pair this browser again.",
    ar: "انتهت جلستك المحلية. أعد ربط هذا المتصفح.",
  },
  csrf_rejected: {
    en: "Local CSRF check failed. Reload and pair again.",
    ar: "فشل التحقق المحلي من CSRF. أعد التحميل والربط.",
  },
  pairing_rejected: {
    en: "Pairing code was rejected or expired.",
    ar: "تم رفض رمز الربط أو انتهت صلاحيته.",
  },
  voice_approval_forbidden: {
    en: "Blocked: approvals cannot be authorized by voice. Click the Approve button directly.",
    ar: "محظور: لا يمكن اعتماد الموافقات بالصوت. انقر زر الموافقة مباشرةً.",
  },
  explicit_click_required: {
    en: "Blocked: an explicit human click is required to authorize this action.",
    ar: "محظور: يلزم نقر بشري صريح لاعتماد هذا الإجراء.",
  },
  approval_confirmation_required: {
    en: "Blocked: explicit confirmation is required.",
    ar: "محظور: التأكيد الصريح مطلوب.",
  },
  approval_digest_invalid: {
    en: "Blocked: missing or invalid SHA-256 approval digest.",
    ar: "محظور: بصمة الموافقة SHA-256 مفقودة أو غير صالحة.",
  },
  workflow_step_not_awaiting_approval: {
    en: "This step is no longer awaiting approval.",
    ar: "هذه الخطوة لم تعد بانتظار الموافقة.",
  },
  job_not_plan_ready: {
    en: "This engineering job is not in a plan_ready state.",
    ar: "مهمة الهندسة هذه ليست في حالة plan_ready.",
  },
  cross_origin_rejected: {
    en: "Blocked: only same-origin /api/v1 requests are allowed.",
    ar: "محظور: يُسمح فقط بطلبات /api/v1 من نفس المصدر.",
  },
  workspace_access_denied: {
    en: "Access denied for the selected workspace.",
    ar: "تم رفض الوصول إلى مساحة العمل المحددة.",
  },
  workflow_supervisor_unavailable: {
    en: "The WorkflowSupervisor service is not available on this backend instance.",
    ar: "خدمة WorkflowSupervisor غير متاحة في هذه النسخة من الخادم.",
  },
});

/**
 * Translate a UI label key into EN or AR.
 */
export function t(key, language = "en") {
  const entry = LABELS[key];
  if (!entry) return key;
  return language === "ar" ? entry.ar : entry.en;
}

/**
 * Map a backend or guard error code to a bilingual user-facing message.
 */
export function mapErrorMessage(code, language = "en") {
  const entry = ERROR_MESSAGES[code];
  if (entry) return language === "ar" ? entry.ar : entry.en;
  const clean = sanitizeText(code, 160);
  if (clean) return clean;
  return language === "ar" ? "حدث خطأ غير متوقع." : "An unexpected error occurred.";
}

/**
 * Strip ASCII control characters (keeping tab & newline) and bound length.
 * Always pair with textContent when rendering into the DOM.
 */
export function sanitizeText(value, maxLength = 2000) {
  if (value === null || value === undefined) return "";
  const str = typeof value === "string" ? value : String(value);
  const cleaned = str.replace(CONTROL_CHARS_RE, "");
  return cleaned.length > maxLength ? cleaned.slice(0, maxLength) : cleaned;
}

/**
 * Validate a relative same-origin path. Fails closed for any external URL,
 * protocol-relative URL, or dangerous scheme.
 */
export function safeSameOriginPath(value) {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (!trimmed.startsWith("/") || trimmed.startsWith("//")) return null;
  if (/[\u0000-\u001F\\]/.test(trimmed)) return null;
  return trimmed;
}

/**
 * Create the initial shell state.
 */
export function createInitialState() {
  return {
    language: "en",
    dir: "ltr",
    activeDestination: "galaxy",
    scope: {
      kind: "global",
      workspaceId: null,
      workspaceName: null,
      projectId: null,
      projectName: null,
    },
    shell: {
      sidebarOpen: true,
      sidebarPinned: true,
      toolbarOpen: true,
      edgeReveal: true,
      reducedMotion: false,
      showCore: true,
    },
    coreState: "idle", // idle | listening | thinking | speaking
    inspectorTab: "overview",
    selectedNodeId: null,
    searchQuery: "",
    categoryFilters: {
      workspace: true,
      project: true,
      repository: true,
      workflow: true,
      memory: true,
      skill: true,
    },
    session: {
      authenticated: false,
      csrfToken: null,
      model: null,
      provider: null,
      persistencePaused: false,
    },
    data: {
      workspaces: [],
      projects: [],
      repositories: [],
      workflows: [],
      engineeringJobs: [],
      activeJobArtifacts: [],
      tasks: [],
      memoryCandidates: [],
      skills: [],
      intelligence: null,
      voice: null,
      proactivity: null,
    },
    composer: {
      mode: "general",
      draftsByContext: {},
      attachedContextNodeIds: [],
      busy: false,
      statusMessage: "",
      statusIsError: false,
    },
    messages: [],
    activeWorkflowId: null,
    activeJobId: null,
    voiceActive: false,
  };
}

/**
 * Switch language and text direction (EN -> ltr, AR -> rtl).
 */
export function setLanguage(state, language) {
  const next = language === "ar" ? "ar" : "en";
  return {
    ...state,
    language: next,
    dir: next === "ar" ? "rtl" : "ltr",
  };
}

/**
 * Switch active destination among the 7 approved V1 destinations.
 */
export function setDestination(state, destination) {
  if (!DESTINATIONS.includes(destination)) return state;
  return {
    ...state,
    activeDestination: destination,
  };
}

/**
 * Switch active inspector tab (Layout B: Overview | Relationships | Actions).
 */
export function setInspectorTab(state, tab) {
  if (!INSPECTOR_TABS.includes(tab)) return state;
  return {
    ...state,
    inspectorTab: tab,
  };
}

/**
 * Compute the context key that keeps composer drafts isolated to their
 * originating workspace, project, and destination.
 */
export function draftKeyForState(state) {
  const ws = state.scope.workspaceId || "global";
  const proj = state.scope.projectId || "all";
  return `${ws}::${proj}::${state.activeDestination}`;
}

export function getDraft(state) {
  const key = draftKeyForState(state);
  return state.composer.draftsByContext[key] || "";
}

export function setDraft(state, text) {
  const key = draftKeyForState(state);
  return {
    ...state,
    composer: {
      ...state.composer,
      draftsByContext: {
        ...state.composer.draftsByContext,
        [key]: sanitizeText(text, 4000),
      },
    },
  };
}

export function setComposerMode(state, mode) {
  if (!COMPOSER_MODES.includes(mode)) return state;
  return {
    ...state,
    composer: {
      ...state.composer,
      mode,
    },
  };
}

export function getComposerPlaceholder(state) {
  if (!state.session.authenticated) return t("composerPlaceholderUnpaired", state.language);
  if (state.composer.mode === "evidence") return t("composerPlaceholderEvidence", state.language);
  if (state.composer.mode === "workflow") return t("composerPlaceholderWorkflow", state.language);
  return t("composerPlaceholderGeneral", state.language);
}

/**
 * Select a workspace scope by ID (or clear back to Global when null/"").
 * Rejects unknown workspace IDs when workspaces have been loaded.
 * Clears project, repository, and workflow selections from the old workspace
 * while preserving drafts under their originating context keys.
 */
export function setWorkspaceScope(state, workspaceId) {
  if (!workspaceId) {
    return {
      ...state,
      scope: {
        kind: "global",
        workspaceId: null,
        workspaceName: null,
        projectId: null,
        projectName: null,
      },
      selectedNodeId: null,
      activeWorkflowId: null,
      activeJobId: null,
      composer: {
        ...state.composer,
        attachedContextNodeIds: [],
      },
      data: {
        ...state.data,
        projects: [],
        repositories: [],
        workflows: [],
        engineeringJobs: [],
        activeJobArtifacts: [],
        tasks: [],
        memoryCandidates: [],
      },
    };
  }
  const match = state.data.workspaces.find((ws) => ws && ws.id === workspaceId);
  if (!match) return state;
  const changed = state.scope.workspaceId !== match.id;
  return {
    ...state,
    scope: {
      kind: "workspace",
      workspaceId: match.id,
      workspaceName: sanitizeText(match.name, 160),
      projectId: null,
      projectName: null,
    },
    selectedNodeId: changed ? null : state.selectedNodeId,
    activeWorkflowId: changed ? null : state.activeWorkflowId,
    activeJobId: changed ? null : state.activeJobId,
    composer: changed
      ? { ...state.composer, attachedContextNodeIds: [] }
      : state.composer,
    data: changed
      ? {
          ...state.data,
          projects: [],
          repositories: [],
          workflows: [],
          engineeringJobs: [],
          activeJobArtifacts: [],
          tasks: [],
          memoryCandidates: [],
        }
      : state.data,
  };
}

/**
 * Select a workspace by its human-readable name (case-insensitive) so users
 * never need to type raw IDs.
 */
export function selectWorkspaceByName(state, name) {
  if (typeof name !== "string" || !name.trim()) {
    return setWorkspaceScope(state, null);
  }
  const needle = name.trim().toLowerCase();
  const match = state.data.workspaces.find(
    (ws) => ws && typeof ws.name === "string" && ws.name.trim().toLowerCase() === needle,
  );
  return match ? setWorkspaceScope(state, match.id) : state;
}

/**
 * Select a project scope by ID within the active workspace.
 * Cross-workspace projects are rejected. Passing null returns to workspace/global scope.
 */
export function setProjectScope(state, projectId) {
  if (!projectId) {
    return {
      ...state,
      scope: {
        ...state.scope,
        kind: state.scope.workspaceId ? "workspace" : "global",
        projectId: null,
        projectName: null,
      },
    };
  }
  const match = state.data.projects.find((proj) => proj && proj.id === projectId);
  if (!match) return state;
  if (
    match.workspace_id
    && state.scope.workspaceId
    && match.workspace_id !== state.scope.workspaceId
  ) {
    return state;
  }
  return {
    ...state,
    scope: {
      ...state.scope,
      kind: "project",
      projectId: match.id,
      projectName: sanitizeText(match.name || match.title || match.id, 160),
    },
  };
}

/**
 * Select a project by its human-readable name (case-insensitive).
 */
export function selectProjectByName(state, name) {
  if (typeof name !== "string" || !name.trim()) {
    return setProjectScope(state, null);
  }
  const needle = name.trim().toLowerCase();
  const match = state.data.projects.find((proj) => {
    const label = String(proj?.name || proj?.title || "").trim().toLowerCase();
    return label === needle;
  });
  return match ? setProjectScope(state, match.id) : state;
}

/**
 * Explicitly attach/detach a node as prompt context. Selection never attaches automatically.
 */
export function toggleContextNode(state, nodeId) {
  if (typeof nodeId !== "string" || !nodeId) return state;
  const current = state.composer.attachedContextNodeIds;
  const exists = current.includes(nodeId);
  const next = exists ? current.filter((id) => id !== nodeId) : [...current, nodeId];
  return {
    ...state,
    composer: {
      ...state.composer,
      attachedContextNodeIds: next,
    },
  };
}

/**
 * Build real Galaxy nodes and edges from loaded API records (no synthetic placeholders).
 * Project scope filters nodes to the active project and its linked records.
 */
export function buildGalaxyGraph(state) {
  const nodes = [];
  const edges = [];
  const nodeIds = new Set();

  const addNode = (node) => {
    if (!node || !node.id || nodeIds.has(node.id)) return;
    nodeIds.add(node.id);
    nodes.push({
      ...node,
      label: sanitizeText(node.label, 80),
      subtitle: sanitizeText(node.subtitle || "", 120),
    });
  };
  const addEdge = (from, to, kind) => {
    if (!nodeIds.has(from) || !nodeIds.has(to) || from === to) return;
    edges.push({ id: `${from}->${to}:${kind}`, from, to, kind });
  };

  const activeWsId = state.scope.workspaceId;
  const activeProjId = state.scope.kind === "project" ? state.scope.projectId : null;
  const activeProject = activeProjId
    ? state.data.projects.find((p) => p && p.id === activeProjId) || null
    : null;

  for (const ws of state.data.workspaces) {
    if (!ws || typeof ws.id !== "string") continue;
    if (activeWsId && ws.id !== activeWsId) continue;
    addNode({
      id: `ws:${ws.id}`,
      rawId: ws.id,
      category: "workspace",
      label: ws.name || "Workspace",
      subtitle: ws.kind || "workspace",
      destination: "projects",
    });
  }

  for (const proj of state.data.projects) {
    if (!proj || typeof proj.id !== "string") continue;
    if (activeProjId && proj.id !== activeProjId) continue;
    addNode({
      id: `proj:${proj.id}`,
      rawId: proj.id,
      category: "project",
      label: proj.name || proj.title || "Project",
      subtitle: proj.status || "project",
      destination: "projects",
      repositoryId: proj.repository_id || null,
    });
    if (activeWsId) addEdge(`ws:${activeWsId}`, `proj:${proj.id}`, "contains");
  }

  for (const repo of state.data.repositories) {
    if (!repo || typeof repo.id !== "string") continue;
    if (activeProject && activeProject.repository_id && repo.id !== activeProject.repository_id) {
      continue;
    }
    const repoLabel = repo.name || repo.display_name || repo.path || "Repository";
    addNode({
      id: `repo:${repo.id}`,
      rawId: repo.id,
      category: "repository",
      label: repoLabel,
      subtitle: repo.state || repo.status || "repository",
      destination: "knowledge",
    });
    if (activeWsId) addEdge(`ws:${activeWsId}`, `repo:${repo.id}`, "owns");
    for (const proj of state.data.projects) {
      if (proj && proj.repository_id === repo.id) {
        addEdge(`proj:${proj.id}`, `repo:${repo.id}`, "targets");
      }
    }
  }

  for (const wf of state.data.workflows) {
    if (!wf || typeof wf.id !== "string") continue;
    if (activeProjId && wf.project_id && wf.project_id !== activeProjId) continue;
    addNode({
      id: `wf:${wf.id}`,
      rawId: wf.id,
      category: "workflow",
      label: wf.goal || "Workflow run",
      subtitle: wf.state || "pending",
      destination: "automations",
      hasPendingApproval: Boolean(findPendingWorkflowStep(wf)),
    });
    if (activeWsId) addEdge(`ws:${activeWsId}`, `wf:${wf.id}`, "runs");
    if (activeProject) addEdge(`proj:${activeProject.id}`, `wf:${wf.id}`, "automates");
  }

  for (const cand of state.data.memoryCandidates) {
    if (!cand || typeof cand.id !== "string") continue;
    addNode({
      id: `mem:${cand.id}`,
      rawId: cand.id,
      category: "memory",
      label: cand.content || "Memory candidate",
      subtitle: cand.state || cand.status || "pending",
      destination: "knowledge",
    });
    if (activeWsId) addEdge(`ws:${activeWsId}`, `mem:${cand.id}`, "remembers");
  }

  for (const skill of state.data.skills) {
    if (!skill) continue;
    const skillId = String(skill.id || skill.name || "");
    if (!skillId) continue;
    addNode({
      id: `skill:${skillId}`,
      rawId: skillId,
      category: "skill",
      label: skill.name || skill.title || skillId,
      subtitle: skill.kind || "skill",
      destination: "tools",
    });
    if (activeWsId) addEdge(`ws:${activeWsId}`, `skill:${skillId}`, "equips");
  }

  return { nodes, edges };
}

/**
 * Filter Galaxy nodes by search query and category toggles.
 */
export function filterGalaxyNodes(nodes, { query = "", categoryFilters = {} } = {}) {
  const needle = sanitizeText(query, 160).trim().toLowerCase();
  return nodes.filter((node) => {
    if (categoryFilters[node.category] === false) return false;
    if (!needle) return true;
    const hay = `${node.label} ${node.subtitle} ${node.category}`.toLowerCase();
    return hay.includes(needle);
  });
}

function normalizePathList(value) {
  if (!Array.isArray(value)) return [];
  const seen = new Set();
  const out = [];
  for (const item of value) {
    const raw = typeof item === "string" ? item : (item && typeof item.path === "string" ? item.path : null);
    if (!raw) continue;
    const clean = sanitizeText(raw.trim(), 512);
    if (!clean || seen.has(clean)) continue;
    seen.add(clean);
    out.push(clean);
  }
  return out;
}

/**
 * Extract engineering.plan scope lists (`read_only_context_paths`, `writable_paths`,
 * `creatable_paths`) and SHA-256 digest from either a workflow step or an engineering job.
 */
export function extractEngineeringPlanScope(record) {
  if (!record || typeof record !== "object") {
    return {
      read_only_context_paths: [],
      writable_paths: [],
      creatable_paths: [],
      digest: null,
      summary: "",
    };
  }
  const result = record.result && typeof record.result === "object" ? record.result : {};
  const plan = record.plan && typeof record.plan === "object"
    ? record.plan
    : (result.plan && typeof result.plan === "object" ? result.plan : {});
  const proposedScope = (plan.proposed_scope && typeof plan.proposed_scope === "object")
    ? plan.proposed_scope
    : (result.proposed_scope && typeof result.proposed_scope === "object")
      ? result.proposed_scope
      : (record.scope && typeof record.scope === "object" ? record.scope : {});

  const readOnly = normalizePathList(
    proposedScope.read_only_context_paths ?? result.read_only_context_paths ?? plan.read_only_context_paths,
  );
  const writable = normalizePathList(
    proposedScope.writable_paths ?? result.writable_paths ?? proposedScope.allowed_paths ?? result.allowed_paths,
  );
  const creatable = normalizePathList(
    proposedScope.creatable_paths ?? result.creatable_paths,
  );

  const rawDigest = record.approval_sha256 || record.plan_sha256 || result.approval_sha256 || plan.plan_sha256 || null;
  const digest = typeof rawDigest === "string" && SHA256_HEX_RE.test(rawDigest) ? rawDigest : null;
  const summary = sanitizeText(plan.summary || result.summary || record.objective || "", 600);

  return {
    read_only_context_paths: readOnly,
    writable_paths: writable,
    creatable_paths: creatable,
    digest,
    summary,
  };
}

/**
 * Find the first workflow step currently awaiting digest-bound approval.
 */
export function findPendingWorkflowStep(workflow) {
  if (!workflow || !Array.isArray(workflow.steps)) return null;
  return workflow.steps.find(
    (s) => s && s.state === "awaiting_approval" && typeof s.approval_sha256 === "string" && SHA256_HEX_RE.test(s.approval_sha256),
  ) || null;
}

/**
 * Extract concrete, sanitized preview rows for an approval card across all
 * consequential workflow step kinds and memory candidates.
 * Every returned value is plain text safe for `textContent` rendering only.
 */
export function extractApprovalPreviewLines(card) {
  if (!card || typeof card !== "object") return [];
  const lines = [];
  const push = (label, rawValue, maxLen = 240) => {
    if (rawValue === undefined || rawValue === null) return;
    const text = sanitizeText(rawValue, maxLen).trim();
    if (!text) return;
    lines.push({ label: sanitizeText(label, 64), value: text });
  };

  if (card.kind === "memory_candidate") {
    push("Content preview", card.goal ?? card.content, 300);
    return lines;
  }

  if (card.kind !== "workflow_step") return lines;
  const stepKind = sanitizeText(card.stepKind, 80);
  const args = card.arguments && typeof card.arguments === "object" ? card.arguments : {};
  const result = card.result && typeof card.result === "object" ? card.result : {};

  if (stepKind === "file.mutate") {
    const fp = result.file_preview && typeof result.file_preview === "object" ? result.file_preview : {};
    const rp = result.recovery_preview && typeof result.recovery_preview === "object" ? result.recovery_preview : {};
    push("Operation", fp.operation || args.operation, 40);
    const rootId = fp.root_id || args.root_id || "";
    const relPath = fp.relative_path || args.relative_path || "";
    if (rootId && relPath) push("Root / Path", `${rootId}:${relPath}`, 300);
    else if (relPath) push("Path", relPath, 300);
    else if (rootId) push("Root", rootId, 120);
    if (rp.restore_operation) {
      const revFlag = rp.reversible === true ? "reversible" : "non-reversible";
      const existsFlag = rp.before_exists === true ? "existed" : "new";
      push("Recovery", `${rp.restore_operation} (${revFlag}, ${existsFlag})`, 160);
    }
    return lines;
  }

  if (stepKind === "browser.action") {
    push("Origin", result.origin || args.origin, 200);
    push("URL", result.url || args.url, 320);
    let stepCount = typeof result.step_count === "number" ? result.step_count : null;
    if (stepCount === null && typeof args.steps_json === "string") {
      try {
        const parsed = JSON.parse(args.steps_json);
        if (Array.isArray(parsed)) stepCount = parsed.length;
      } catch {
        // Leave null if malformed
      }
    }
    if (stepCount !== null) push("Steps", String(stepCount), 20);
    return lines;
  }

  if (stepKind === "app.action") {
    push("Kind", result.action_kind || "application", 40);
    push("Operation", result.operation || args.operation, 60);
    const targetParts = [];
    const appId = result.application_id || args.application_id;
    if (appId) targetParts.push(String(appId));
    if (args.process_id !== undefined && args.process_id !== null && String(args.process_id).trim()) {
      targetParts.push(`pid=${args.process_id}`);
    }
    if (args.automation_id) targetParts.push(`id=${args.automation_id}`);
    if (targetParts.length) push("Target", targetParts.join(" · "), 240);
    return lines;
  }

  if (stepKind === "external_delegation") {
    push("Provider", result.provider_name || args.provider_id, 120);
    push("Model", result.model || args.model, 120);
    push("Execution mode", result.execution_mode || args.execution_mode, 80);
    const disc = result.disclosure && typeof result.disclosure === "object" ? result.disclosure : {};
    const discParts = [];
    if (typeof disc.privacy_boundary === "string" && disc.privacy_boundary) {
      discParts.push(disc.privacy_boundary);
    }
    if (typeof disc.context_char_count === "number") {
      discParts.push(`${disc.context_char_count} chars`);
    }
    if (Array.isArray(disc.allowed_paths) && disc.allowed_paths.length) {
      discParts.push(`paths: ${disc.allowed_paths.slice(0, 5).join(", ")}`);
    }
    if (discParts.length) push("Disclosure", discParts.join(" · "), 320);
    const billable = result.billable === true || disc.billable === true || result.allow_billable === true || args.allow_billable === "true";
    push("Billable", billable ? "yes" : "no", 16);
    return lines;
  }

  if (stepKind === "github_delivery") {
    const plan = result.plan && typeof result.plan === "object" ? result.plan : {};
    push("Repository", plan.repository_id || args.repository_id, 200);
    push("Branch", plan.branch || args.branch, 160);
    push("Base branch", result.base_branch || args.base_branch || "main", 160);
    push("PR title", plan.pull_request_title || args.pull_request_title || args.goal, 200);
    return lines;
  }

  return lines;
}

/**
 * Build a safe, sanitized approval card model for a workflow step awaiting approval.
 */
export function buildApprovalCardModel(workflow, step) {
  if (!workflow || !step) return null;
  if (!HEX32_RE.test(workflow.id || "") || !HEX32_RE.test(step.id || "")) return null;
  if (step.state !== "awaiting_approval") return null;
  if (typeof step.approval_sha256 !== "string" || !SHA256_HEX_RE.test(step.approval_sha256)) return null;
  const scope = extractEngineeringPlanScope(step);
  const args = step.arguments && typeof step.arguments === "object" ? step.arguments : {};
  const result = step.result && typeof step.result === "object" ? step.result : {};
  const card = {
    kind: "workflow_step",
    workflowId: workflow.id,
    stepId: step.id,
    stepKey: sanitizeText(step.step_key, 80),
    stepKind: sanitizeText(step.step_kind, 80),
    goal: sanitizeText(workflow.goal, 400),
    sha256: step.approval_sha256,
    scope,
    arguments: args,
    result,
    requiresExplicitClick: true,
    voiceAllowed: false,
  };
  card.previewLines = extractApprovalPreviewLines(card);
  return card;
}

/**
 * FAIL-CLOSED workflow approval payload builder.
 * Only an explicit UI click (`triggerSource === "ui_click"`) with
 * `confirmed === true`, valid 32-hex IDs, and a valid 64-hex SHA-256 digest
 * may produce an approval request payload. Voice triggers are ALWAYS blocked.
 */
export function buildWorkflowApprovalPayload({ workflow, step, confirmed, triggerSource }) {
  if (triggerSource === "voice") {
    return { ok: false, error: "voice_approval_forbidden" };
  }
  if (triggerSource !== "ui_click") {
    return { ok: false, error: "explicit_click_required" };
  }
  if (confirmed !== true) {
    return { ok: false, error: "approval_confirmation_required" };
  }
  if (!workflow || !step || !HEX32_RE.test(workflow.id || "") || !HEX32_RE.test(step.id || "")) {
    return { ok: false, error: "workflow_step_not_awaiting_approval" };
  }
  if (step.state !== "awaiting_approval") {
    return { ok: false, error: "workflow_step_not_awaiting_approval" };
  }
  if (typeof step.approval_sha256 !== "string" || !SHA256_HEX_RE.test(step.approval_sha256)) {
    return { ok: false, error: "approval_digest_invalid" };
  }
  return {
    ok: true,
    url: `/api/v1/workflows/${workflow.id}/steps/${step.id}/approve`,
    body: {
      sha256: step.approval_sha256,
      confirmed: true,
    },
  };
}

/**
 * FAIL-CLOSED engineering job authorization payload builder.
 */
export function buildEngineeringAuthorizationPayload({ job, confirmed, triggerSource }) {
  if (triggerSource === "voice") {
    return { ok: false, error: "voice_approval_forbidden" };
  }
  if (triggerSource !== "ui_click") {
    return { ok: false, error: "explicit_click_required" };
  }
  if (confirmed !== true) {
    return { ok: false, error: "approval_confirmation_required" };
  }
  if (!job || !HEX32_RE.test(job.id || "") || job.state !== "plan_ready") {
    return { ok: false, error: "job_not_plan_ready" };
  }
  if (typeof job.plan_sha256 !== "string" || !SHA256_HEX_RE.test(job.plan_sha256)) {
    return { ok: false, error: "approval_digest_invalid" };
  }
  return {
    ok: true,
    url: `/api/v1/engineering/jobs/${job.id}/authorize`,
    body: {
      plan_sha256: job.plan_sha256,
      confirmed: true,
    },
  };
}

/**
 * Aggregate pending human approvals across workflows, engineering jobs, and memory candidates.
 */
export function pendingApprovals(state) {
  const items = [];
  for (const wf of state.data.workflows) {
    const step = findPendingWorkflowStep(wf);
    if (step) {
      const card = buildApprovalCardModel(wf, step);
      if (card) items.push(card);
    }
  }
  for (const job of state.data.engineeringJobs) {
    if (job && job.state === "plan_ready" && SHA256_HEX_RE.test(job.plan_sha256 || "")) {
      items.push({
        kind: "engineering_job",
        jobId: job.id,
        goal: sanitizeText(job.objective, 400),
        sha256: job.plan_sha256,
        scope: extractEngineeringPlanScope(job),
        requiresExplicitClick: true,
        voiceAllowed: false,
      });
    }
  }
  for (const cand of state.data.memoryCandidates) {
    if (cand && (cand.state === "pending" || cand.status === "pending")) {
      const card = {
        kind: "memory_candidate",
        candidateId: cand.id,
        goal: sanitizeText(cand.content, 300),
        sha256: typeof cand.snapshot_sha256 === "string" ? cand.snapshot_sha256 : "",
        requiresExplicitClick: true,
        voiceAllowed: false,
      };
      card.previewLines = extractApprovalPreviewLines(card);
      items.push(card);
    }
  }
  return items;
}

/**
 * Check whether a workflow or job can still be cancelled.
 */
export function canCancelRun(run) {
  if (!run || typeof run.state !== "string") return false;
  return !ACTIVE_TERMINAL_STATES.has(run.state);
}

/**
 * Parse a unified diff string into typed lines for safe textContent rendering.
 * Never produces HTML strings.
 */
export function parseUnifiedDiffLines(diffText, maxLines = 400) {
  const clean = sanitizeText(diffText, 120_000);
  if (!clean) return [];
  const rawLines = clean.split(/\r?\n/);
  const out = [];
  for (let i = 0; i < rawLines.length && i < maxLines; i += 1) {
    const text = rawLines[i];
    let kind = "ctx";
    if (text.startsWith("+++") || text.startsWith("---") || text.startsWith("diff ") || text.startsWith("index ")) {
      kind = "meta";
    } else if (text.startsWith("@@")) {
      kind = "hunk";
    } else if (text.startsWith("+")) {
      kind = "add";
    } else if (text.startsWith("-")) {
      kind = "del";
    }
    out.push({ kind, text });
  }
  return out;
}

/**
 * Map Core presence state label key.
 */
export function coreStateLabelKey(coreState) {
  if (coreState === "listening") return "coreListening";
  if (coreState === "thinking") return "coreThinking";
  if (coreState === "speaking") return "coreSpeaking";
  return "coreIdle";
}
