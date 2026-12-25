/**
 * Pure ES module state, i18n, scope, persistence, graph-projection, and
 * fail-closed approval logic for the Jarvis V1 Unified Conversational Shell.
 *
 * Security invariants:
 * - Zero DOM dependencies; safe to import and unit-test directly in Node.
 * - Never fabricates authorization or executes actions.
 * - Workflow/engineering/memory approvals fail closed unless triggered by an
 *   explicit UI click with confirmed === true and valid 64-hex SHA-256 digests.
 * - Voice input may NEVER authorize or confirm an approval.
 * - Cross-workspace records are denied in scope selectors and graph projection.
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
  "job",
  "task",
  "memory",
  "report",
  "skill",
  "conversation",
]);

export const MAX_MESSAGE_CHARS = 1000;
export const SESSION_SNAPSHOT_KEY = "jarvis-v1-session-snapshot";
export const DISPLAY_PREFS_KEY = "jarvis-v1-shell-prefs";
export const RENDER_FPS_KEY = "jarvis-render-fps";

export const HEX32_RE = /^[0-9a-f]{32}$/;
export const SHA256_HEX_RE = /^[0-9a-f]{64}$/;

const CONTROL_CHARS_RE = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g;
const MAX_SNAPSHOT_DRAFTS = 64;
const MAX_CAMERA_SNAPSHOTS = 32;

const ACTIVE_TERMINAL_STATES = new Set([
  "completed",
  "failed",
  "cancelled",
  "interrupted",
  "quarantined",
]);

export const EDGE_RELATIONSHIP_LABELS = Object.freeze({
  contains: Object.freeze({
    outgoing: Object.freeze({ en: "Contains", ar: "يحتوي على" }),
    incoming: Object.freeze({ en: "Part of", ar: "جزء من" }),
  }),
  owns: Object.freeze({
    outgoing: Object.freeze({ en: "Owns", ar: "يمتلك" }),
    incoming: Object.freeze({ en: "Owned by", ar: "مملوك لـ" }),
  }),
  targets: Object.freeze({
    outgoing: Object.freeze({ en: "Targets", ar: "يستهدف" }),
    incoming: Object.freeze({ en: "Targeted by", ar: "مستهدف من" }),
  }),
  runs: Object.freeze({
    outgoing: Object.freeze({ en: "Runs", ar: "يشغّل" }),
    incoming: Object.freeze({ en: "Run by", ar: "يُشغَّل بواسطة" }),
  }),
  automates: Object.freeze({
    outgoing: Object.freeze({ en: "Automates", ar: "يؤتمت" }),
    incoming: Object.freeze({ en: "Automated by", ar: "مؤتمت بواسطة" }),
  }),
  tracks: Object.freeze({
    outgoing: Object.freeze({ en: "Tracks", ar: "يتتبّع" }),
    incoming: Object.freeze({ en: "Tracked by", ar: "متتبَّع من" }),
  }),
  remembers: Object.freeze({
    outgoing: Object.freeze({ en: "Remembers", ar: "يتذكّر" }),
    incoming: Object.freeze({ en: "Stored in", ar: "محفوظ في" }),
  }),
  reports: Object.freeze({
    outgoing: Object.freeze({ en: "Reports", ar: "يُصدر تقارير" }),
    incoming: Object.freeze({ en: "Reported for", ar: "تقرير لـ" }),
  }),
  equips: Object.freeze({
    outgoing: Object.freeze({ en: "Equips", ar: "يزوّد بـ" }),
    incoming: Object.freeze({ en: "Equipped in", ar: "مُتاح في" }),
  }),
  discusses: Object.freeze({
    outgoing: Object.freeze({ en: "Discusses", ar: "يناقش" }),
    incoming: Object.freeze({ en: "Discussed in", ar: "نوقش في" }),
  }),
});

/**
 * Format a Galaxy graph edge relative to a perspective node with EN/AR labels
 * and RTL-aware direction arrows.
 */
export function formatEdgeRelationship(edge, perspectiveNodeId, lang = "en") {
  const isRtl = lang === "ar";
  const isOutgoing = Boolean(edge && edge.from === perspectiveNodeId);
  const direction = isOutgoing ? "outgoing" : "incoming";
  const arrow = isRtl ? (isOutgoing ? "←" : "→") : (isOutgoing ? "→" : "←");
  const entry = edge && EDGE_RELATIONSHIP_LABELS[edge.kind];
  const label = entry
    ? entry[direction][isRtl ? "ar" : "en"]
    : (sanitizeText(edge?.kind || "", 60).trim() || (isRtl ? "مرتبط بـ" : "Related to"));
  return { label, direction, arrow };
}

const STATUS_LABELS = Object.freeze({
  draft: Object.freeze({ en: "Draft", ar: "مسودة" }),
  active: Object.freeze({ en: "Active", ar: "نشط" }),
  running: Object.freeze({ en: "Running", ar: "قيد التشغيل" }),
  queued: Object.freeze({ en: "Queued", ar: "في الانتظار" }),
  completed: Object.freeze({ en: "Completed", ar: "مكتمل" }),
  failed: Object.freeze({ en: "Failed", ar: "فشل" }),
  cancelled: Object.freeze({ en: "Cancelled", ar: "ملغى" }),
  paused: Object.freeze({ en: "Paused", ar: "متوقف مؤقتًا" }),
  awaiting_approval: Object.freeze({ en: "Awaiting approval", ar: "بانتظار الموافقة" }),
  approved: Object.freeze({ en: "Approved", ar: "معتمد" }),
  pending: Object.freeze({ en: "Pending", ar: "معلق" }),
  revoked: Object.freeze({ en: "Revoked", ar: "ملغى الصلاحية" }),
  gated: Object.freeze({ en: "Gated", ar: "مقيّد" }),
  disabled: Object.freeze({ en: "Disabled", ar: "معطّل" }),
});

/**
 * Format a backend status token into a human-friendly EN or AR label.
 */
export function formatStatusLabel(status, lang = "en") {
  const isAr = lang === "ar";
  const key = sanitizeText(status, 80).trim().toLowerCase().replace(/[\s-]+/g, "_");
  const entry = STATUS_LABELS[key];
  if (entry) return isAr ? entry.ar : entry.en;
  if (!key) return isAr ? "الحالة غير متاحة" : "Status unavailable";
  const readable = key.replace(/_/g, " ");
  return isAr ? readable : `${readable.charAt(0).toUpperCase()}${readable.slice(1)}`;
}

export const LABELS = Object.freeze({
  brand: { en: "Jarvis", ar: "جارفس" },
  brandSub: { en: "Local Assistant", ar: "المساعد المحلي" },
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
  searchEmpty: { en: "No matching records found.", ar: "لم يتم العثور على سجلات مطابقة." },
  approvals: { en: "Approvals", ar: "الموافقات" },
  pairBrowser: { en: "Pair browser", ar: "ربط المتصفح" },
  signOut: { en: "Sign out", ar: "تسجيل الخروج" },
  paired: { en: "Connected", ar: "متصل" },
  pairedLocal: { en: "Connected", ar: "متصل" },
  unpaired: { en: "Not paired", ar: "غير مربوط" },
  allWorkspacesOption: { en: "All workspaces (General)", ar: "جميع مساحات العمل (عام)" },
  pairTitle: { en: "Pair this browser with Jarvis", ar: "اربط هذا المتصفح بجارفس" },
  pairHint: {
    en: "Enter the one-time pairing code displayed in your local Jarvis service terminal.",
    ar: "أدخل رمز الربط لمرة واحدة الظاهر في طرفية خدمة جارفس المحلية.",
  },
  pairCodeLabel: { en: "Pairing code", ar: "رمز الربط" },
  pairSubmit: { en: "Connect securely", ar: "اتصال آمن" },
  close: { en: "Close", ar: "إغلاق" },
  back: { en: "Back", ar: "رجوع" },
  open: { en: "Open", ar: "فتح" },
  viewDetails: { en: "View details", ar: "عرض التفاصيل" },
  loading: { en: "Loading…", ar: "جاري التحميل…" },
  retry: { en: "Retry", ar: "إعادة المحاولة" },
  confirm: { en: "Confirm", ar: "تأكيد" },
  cancel: { en: "Cancel", ar: "إلغاء" },
  delete: { en: "Delete", ar: "حذف" },
  save: { en: "Save", ar: "حفظ" },
  edit: { en: "Edit", ar: "تعديل" },
  create: { en: "Create", ar: "إنشاء" },
  approve: { en: "Approve", ar: "موافقة" },
  reject: { en: "Reject", ar: "رفض" },
  revoke: { en: "Revoke", ar: "إلغاء الصلاحية" },
  verify: { en: "Verify", ar: "تحقق" },
  complete: { en: "Complete", ar: "إكمال" },
  acknowledge: { en: "Acknowledge", ar: "إقرار" },
  snooze: { en: "Snooze", ar: "تأجيل" },
  dismiss: { en: "Dismiss", ar: "تجاهل" },
  accept: { en: "Accept", ar: "قبول" },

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
  cat_job: { en: "Jobs", ar: "المهام الهندسية" },
  cat_task: { en: "Tasks", ar: "المهام" },
  cat_memory: { en: "Memories", ar: "الذكريات" },
  cat_report: { en: "Reports", ar: "التقارير" },
  cat_skill: { en: "Skills", ar: "المهارات" },
  cat_conversation: { en: "Conversations", ar: "المحادثات" },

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
  openRecord: { en: "Open", ar: "فتح" },
  openInGalaxy: { en: "Open in Galaxy", ar: "عرض في المجرة" },
  attachContext: { en: "Attach to chat", ar: "إرفاق بالمحادثة" },
  detachContext: { en: "Attached to chat", ar: "مرفق بالمحادثة" },
  filteredOutBadge: { en: "Hidden by active filter", ar: "مخفي بسبب التصفية النشطة" },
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
  noDataLoaded: {
    en: "No records loaded for the current scope yet.",
    ar: "لا توجد سجلات محمّلة للنطاق الحالي بعد.",
  },

  // Display popover & performance settings
  displaySettings: { en: "Display", ar: "العرض" },
  display: { en: "Display", ar: "العرض" },
  frameRateCap: { en: "Frame rate cap", ar: "حد معدل الإطارات" },
  rendererStatus: { en: "Renderer", ar: "المحرّك" },
  browseNodes: { en: "Browse", ar: "تصفح" },
  browseNodesTitle: { en: "Browse Galaxy Nodes", ar: "تصفح عقد المجرة" },
  prevPage: { en: "Previous", ar: "السابق" },
  nextPage: { en: "Next", ar: "التالي" },
  renderFps: { en: "Frame rate", ar: "معدل الإطارات" },
  fps30: { en: "30 FPS (default)", ar: "30 إطار/ث (افتراضي)" },
  fps60: { en: "60 FPS (smooth)", ar: "60 إطار/ث (سلس)" },
  edgeOpacity: { en: "Link opacity", ar: "شفافية الروابط" },
  nodeScale: { en: "Node scale", ar: "حجم العقد" },
  showEdges: { en: "Show links", ar: "إظهار الروابط" },
  galaxyIdle: { en: "Gentle idle drift", ar: "حركة هادئة أثناء الخمول" },
  showPendingSkills: { en: "Show pending skills", ar: "إظهار المهارات المعلقة" },
  includeArchivedTasks: { en: "Include archived tasks", ar: "تضمين المهام المؤرشفة" },
  displayReset: { en: "Reset display", ar: "إعادة ضبط العرض" },

  // Browse / quick switcher modal
  browse: { en: "Browse", ar: "تصفح" },
  browseTitle: { en: "Browse records", ar: "تصفح السجلات" },
  browsePlaceholder: { en: "Filter workspaces, projects, repos, skills…", ar: "صفِّ المساحات والمشاريع والمستودعات والمهارات…" },
  browseEmpty: { en: "No items match your filter.", ar: "لا توجد عناصر مطابقة للبحث." },

  // Composer & Voice
  mode_general: { en: "Chat", ar: "محادثة" },
  mode_evidence: { en: "Ask your docs", ar: "اسأل مستنداتك" },
  mode_workflow: { en: "Plan a workflow", ar: "خطّط سير عمل" },
  modeGeneral: { en: "Chat", ar: "محادثة" },
  modeEvidence: { en: "Ask your docs", ar: "اسأل مستنداتك" },
  modeWorkflow: { en: "Plan a workflow", ar: "خطّط سير عمل" },
  composerHint: {
    en: "Press Enter to send · Shift+Enter for a new line",
    ar: "اضغط Enter للإرسال · Shift+Enter لسطر جديد",
  },
  thinkingReply: { en: "Jarvis is thinking…", ar: "جارفيس يفكّر…" },
  voiceMutedNotice: {
    en: "Voice replies are muted. Unmute to play audio.",
    ar: "الردود الصوتية مكتومة. ألغِ الكتم للتشغيل.",
  },
  composerSend: { en: "Send", ar: "إرسال" },
  messageTooLong: {
    en: "Message exceeds the 1,000-character backend limit.",
    ar: "الرسالة تتجاوز الحد الأقصى في الخادم (1000 حرف).",
  },
  voicePtt: { en: "Push to talk", ar: "اضغط للتحدث" },
  voiceStop: { en: "Stop voice", ar: "إيقاف الصوت" },
  voiceMuted: { en: "Mute voice replies", ar: "كتم الردود الصوتية" },
  voiceLanguage: { en: "Voice language", ar: "لغة الصوت" },
  voiceLangAuto: { en: "Auto", ar: "تلقائي" },
  voiceLangEn: { en: "English", ar: "الإنجليزية" },
  voiceLangAr: { en: "Arabic", ar: "العربية" },
  voicePlayback: { en: "Voice playback", ar: "تشغيل الصوت" },
  playReply: { en: "Play reply", ar: "تشغيل الرد" },
  stopPlayback: { en: "Stop playback", ar: "إيقاف التشغيل" },
  voiceGuardNotice: {
    en: "Voice is for conversation & goals only — approvals always require an explicit click.",
    ar: "الصوت للمحادثة والأهداف فقط — الموافقات تتطلب نقرًا صريحًا دائمًا.",
  },
  voiceUnavailableNotice: {
    en: "Local voice services are not configured on this backend instance.",
    ar: "خدمات الصوت المحلية غير مُعدّة في هذه النسخة من الخادم.",
  },
  ttsUnavailableNotice: {
    en: "Local speech synthesis (TTS) is not available on this backend instance.",
    ar: "تحويل النص إلى كلام (TTS) المحلي غير متاح في هذه النسخة من الخادم.",
  },
  sttUnavailableNotice: {
    en: "Local speech recognition (STT) is not available on this backend instance.",
    ar: "التعرف المحلي على الكلام (STT) غير متاح في هذه النسخة من الخادم.",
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

  coreIdle: { en: "Ready", ar: "جاهز" },
  coreListening: { en: "Listening", ar: "يستمع" },
  coreThinking: { en: "Thinking", ar: "يفكر" },
  coreSpeaking: { en: "Speaking", ar: "يتحدث" },
  coreError: { en: "Needs attention", ar: "يتطلب انتباهاً" },

  // Approvals & actions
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
  scopeEmpty: { en: "None yet", ar: "لا يوجد بعد" },
  noneDeclared: { en: "None yet", ar: "لا يوجد بعد" },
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

  // Conversations & developer chat
  conversationMemoryHeading: { en: "Conversation Memory", ar: "ذاكرة المحادثات" },
  savedConversations: { en: "Saved conversations", ar: "المحادثات المحفوظة" },
  noSavedConversations: { en: "No saved conversations yet.", ar: "لا توجد محادثات محفوظة بعد." },
  persistenceEnabled: { en: "History saving enabled", ar: "حفظ السجل مفعّل" },
  persistenceDisabled: { en: "History saving paused", ar: "حفظ السجل متوقف" },
  retentionDays: { en: "Retention (days)", ar: "مدة الاحتفاظ (أيام)" },
  deleteConversation: { en: "Delete conversation", ar: "حذف المحادثة" },
  developerChat: { en: "Repository chat", ar: "محادثة المستودع" },
  selectRepository: { en: "Select repository", ar: "اختر مستودعًا" },
  newConversation: { en: "New conversation", ar: "محادثة جديدة" },
  emptyConversation: {
    en: "Start a conversation or submit a workflow goal below. Plans, scopes, approvals, and diffs appear inline.",
    ar: "ابدأ محادثة أو أرسل هدف سير عمل أدناه. تظهر الخطط والنطاقات والموافقات والفروقات مباشرة هنا.",
  },

  // Projects & Tasks
  createProject: { en: "Create project", ar: "إنشاء مشروع" },
  discussProject: { en: "Discuss project idea", ar: "مناقشة فكرة مشروع" },
  projectName: { en: "Project name", ar: "اسم المشروع" },
  projectDescription: { en: "Description", ar: "الوصف" },
  projectIdea: { en: "Describe your idea", ar: "صف فكرتك" },
  projectMemories: { en: "Project memories", ar: "ذكريات المشروع" },
  addMemory: { en: "Add memory", ar: "إضافة ذكرى" },
  proposePlan: { en: "Propose plan", ar: "اقتراح خطة" },
  approvePlan: { en: "Approve plan", ar: "اعتماد الخطة" },
  taskDetails: { en: "Task details", ar: "تفاصيل المهمة" },
  taskPlans: { en: "Task plans", ar: "خطط المهمة" },
  taskEvents: { en: "Task events", ar: "أحداث المهمة" },
  tasksAccessDenied: {
    en: "Task orchestration requires manage permission in this workspace.",
    ar: "يتطلب تنسيق المهام صلاحية إدارة في مساحة العمل هذه.",
  },

  // Engineering, Coding Proposals & External Agents
  engineeringJobs: { en: "Engineering jobs", ar: "المهام الهندسية" },
  createEngineeringJob: { en: "Create engineering job", ar: "إنشاء مهمة هندسية" },
  verifyJob: { en: "Verify job", ar: "التحقق من المهمة" },
  jobEvents: { en: "Job events", ar: "أحداث المهمة" },
  codingProposals: { en: "File-change proposals", ar: "مقترحات تعديل الملفات" },
  noCodingProposals: { en: "No file-change proposals for this repository.", ar: "لا توجد مقترحات تعديل ملفات لهذا المستودع." },
  externalAgents: { en: "External agents", ar: "الوكلاء الخارجيون" },
  externalProviders: { en: "Providers", ar: "المزوّدون" },
  externalSessions: { en: "Delegation sessions", ar: "جلسات التفويض" },
  noExternalSessions: { en: "No external delegation sessions yet.", ar: "لا توجد جلسات تفويض خارجية بعد." },
  authorizeSession: { en: "Authorize session", ar: "اعتماد الجلسة" },
  billableWarning: {
    en: "This delegation may incur external provider charges.",
    ar: "قد يترتب على هذا التفويض رسوم من المزوّد الخارجي.",
  },

  // Proactivity & Personal Assistant
  proactivityHeading: { en: "Proactivity", ar: "الاستباقية" },
  proactivityEnabled: { en: "Proactive suggestions enabled", ar: "الاقتراحات الاستباقية مفعّلة" },
  proactivityDisabled: { en: "Proactive suggestions disabled", ar: "الاقتراحات الاستباقية معطلة" },
  suggestionsHeading: { en: "Suggestions", ar: "الاقتراحات" },
  noSuggestions: { en: "No proactive suggestions right now.", ar: "لا توجد اقتراحات استباقية حاليًا." },
  personalTasks: { en: "Personal tasks", ar: "المهام الشخصية" },
  noPersonalTasks: { en: "No personal tasks yet.", ar: "لا توجد مهام شخصية بعد." },
  personalReminders: { en: "Due reminders", ar: "التذكيرات المستحقة" },
  noPersonalReminders: { en: "No due reminders.", ar: "لا توجد تذكيرات مستحقة." },
  personalFolders: { en: "Approved folders", ar: "المجلدات المعتمدة" },
  noPersonalFolders: { en: "No approved folders configured.", ar: "لا توجد مجلدات معتمدة مُعدّة." },
  personalPreferences: { en: "Assistant preferences", ar: "تفضيلات المساعد" },
  nativeNotifications: { en: "Native notifications", ar: "الإشعارات المحلية" },
  confirmAction: { en: "Confirm action", ar: "تأكيد الإجراء" },
  cancelAction: { en: "Cancel action", ar: "إلغاء الإجراء" },

  // Knowledge, M12-D, Skills & GitHub
  repoGraph: { en: "Repository graph", ar: "مخطط المستودع" },
  repoFiles: { en: "Files", ar: "الملفات" },
  repoCommits: { en: "Commits", ar: "الإيداعات" },
  reportsHeading: { en: "Analysis reports", ar: "تقارير التحليل" },
  noReportsYet: { en: "No analysis reports saved yet.", ar: "لا توجد تقارير تحليل محفوظة بعد." },
  websiteTargets: { en: "Website targets", ar: "أهداف المواقع" },
  noWebsiteTargets: { en: "No approved website targets.", ar: "لا توجد أهداف مواقع معتمدة." },
  skillDetails: { en: "Skill details", ar: "تفاصيل المهارة" },
  approveSkill: { en: "Approve skill", ar: "اعتماد المهارة" },
  revokeSkill: { en: "Revoke skill", ar: "إلغاء اعتماد المهارة" },
  githubHeading: { en: "GitHub", ar: "GitHub" },
  githubStatus: { en: "Connection status", ar: "حالة الاتصال" },
  githubRepositories: { en: "GitHub repositories", ar: "مستودعات GitHub" },
  githubNotConnected: { en: "GitHub is not connected for this workspace.", ar: "حساب GitHub غير مرتبط بمساحة العمل هذه." },
  githubNotConfigured: { en: "GitHub integration is not configured on this server.", ar: "تكامل GitHub غير مُعدّ على هذا الخادم." },
  createMemoryCandidate: { en: "Propose memory", ar: "اقتراح ذكرى" },
  editMemoryCandidate: { en: "Edit candidate", ar: "تعديل المقترح" },
  approveMemory: { en: "Approve memory", ar: "اعتماد الذكرى" },
  rejectMemory: { en: "Reject memory", ar: "رفض الذكرى" },
  memorySnapshotRequired: {
    en: "Approving a memory requires confirming the exact content and evidence SHA-256 snapshot.",
    ar: "اعتماد الذكرى يتطلب تأكيد بصمتَي SHA-256 الدقيقة للمحتوى والدليل.",
  },

  // Status labels
  statusPending: { en: "Pending", ar: "معلق" },
  statusApproved: { en: "Approved", ar: "معتمد" },
  statusRejected: { en: "Rejected", ar: "مرفوض" },
  statusRunning: { en: "Running", ar: "قيد التشغيل" },
  statusCompleted: { en: "Completed", ar: "مكتمل" },
  statusFailed: { en: "Failed", ar: "فشل" },
  statusCancelled: { en: "Cancelled", ar: "ملغى" },
  statusPaused: { en: "Paused", ar: "متوقف مؤقتًا" },
  statusAwaitingApproval: { en: "Awaiting approval", ar: "بانتظار الموافقة" },
  statusPlanReady: { en: "Plan ready", ar: "الخطة جاهزة" },
  statusReadOnly: { en: "Read-only", ar: "للقراءة فقط" },
  statusSimulated: { en: "Simulated", ar: "محاكاة" },
  statusUnavailable: { en: "Status unavailable", ar: "الحالة غير متاحة" },
  statusGated: { en: "Gated", ar: "مقيّد" },
  diagnosticsLabel: { en: "Technical diagnostics", ar: "التشخيصات التقنية" },

  // Onboarding & guided empty states
  welcomeTitle: { en: "Welcome to Jarvis", ar: "مرحبًا بك في جارفيس" },
  welcomeBody: {
    en: "Your private, local-first assistant. Connect this browser, pick a workspace, and start a conversation or workflow.",
    ar: "مساعدك الخاص والمحلي أولًا. اربط هذا المتصفح واختر مساحة عمل ثم ابدأ محادثة أو سير عمل.",
  },
  welcomeStepPair: {
    en: "Connect this browser using the one-time code in your local Jarvis terminal.",
    ar: "اربط هذا المتصفح باستخدام الرمز المؤقت الظاهر في طرفية جارفيس المحلية.",
  },
  welcomeStepWorkspace: {
    en: "Choose a workspace or stay in General to keep your projects organized.",
    ar: "اختر مساحة عمل أو ابقَ في الوضع العام لإبقاء مشاريعك منظمة.",
  },
  welcomeStepChat: {
    en: "Ask a question, search your documents, or describe a workflow goal below.",
    ar: "اطرح سؤالًا أو ابحث في مستنداتك أو صف هدف سير عمل في الأسفل.",
  },
  emptyGalaxyTitle: { en: "Your Galaxy is quiet for now", ar: "مجرتك هادئة حاليًا" },
  emptyGalaxyHint: {
    en: "Connect your browser and select a workspace to see your projects, repositories, workflows, memories, and skills mapped together.",
    ar: "اربط متصفحك واختر مساحة عمل لرؤية مشاريعك ومستودعاتك وسير عملك وذكرياتك ومهاراتك مرتبطةً معًا.",
  },
  emptyConversationsTitle: { en: "No conversations yet", ar: "لا توجد محادثات بعد" },
  emptyConversationsHint: {
    en: "Start a chat below to ask questions, explore documents, or plan multi-step work.",
    ar: "ابدأ محادثة في الأسفل لطرح الأسئلة أو استكشاف مستنداتك أو تخطيط مهام متعددة الخطوات.",
  },
  emptyProjectsTitle: { en: "No projects in this workspace", ar: "لا توجد مشاريع في مساحة العمل هذه" },
  emptyProjectsHint: {
    en: "Create a project to group tasks, plans, and linked repositories in one place.",
    ar: "أنشئ مشروعًا لتجميع المهام والخطط والمستودعات المرتبطة في مكان واحد.",
  },
  emptyAutomationsTitle: { en: "No automations running yet", ar: "لا توجد أتمتة قيد التشغيل بعد" },
  emptyAutomationsHint: {
    en: "Switch the composer to Plan a workflow and describe what you want to accomplish.",
    ar: "بدّل وضع المحادثة إلى «خطّط سير عمل» وصف ما تريد إنجازه.",
  },
  emptyKnowledgeTitle: { en: "Your knowledge library is empty", ar: "مكتبة المعرفة فارغة" },
  emptyKnowledgeHint: {
    en: "Connect a repository or propose a memory so Jarvis can give grounded answers with sources.",
    ar: "اربط مستودعًا أو اقترح ذكرى ليتمكّن جارفيس من تقديم إجابات موثقة بالمصادر.",
  },
  emptyToolsTitle: { en: "No tools or skills available yet", ar: "لا توجد أدوات أو مهارات متاحة بعد" },
  emptyToolsHint: {
    en: "Approved skills and connected integrations appear here once enabled for this workspace.",
    ar: "تظهر المهارات المعتمدة والتكاملات المتصلة هنا بعد تفعيلها لمساحة العمل هذه.",
  },

  // Explicit gated / unavailable & health notices
  executionGatedNotice: {
    en: "Production execution is gated pending independent host security review. Planning and read-only inspection remain available.",
    ar: "التنفيذ الفعلي مقيّد لحين مراجعة أمنية مستقلة للمضيف. التخطيط والفحص للقراءة فقط متاحان.",
  },
  featureUnavailableNotice: {
    en: "This feature is not available on the active backend instance.",
    ar: "هذه الميزة غير متاحة في نسخة الخادم النشطة.",
  },
  lifecycleHealthHeading: { en: "Service lifecycle health", ar: "سلامة دورة حياة الخدمة" },
  loopbackOnly: { en: "Loopback only", ar: "محلي فقط (Loopback)" },
  uptimeLabel: { en: "Uptime", ar: "مدة التشغيل" },
  sessionRestored: {
    en: "Restored your navigation and unsent drafts for this tab.",
    ar: "تمت استعادة التنقل والمسودات غير المرسلة لهذا التبويب.",
  },

  // Settings
  settingsNavHeading: { en: "Navigation & Layout", ar: "التنقل والتخطيط" },
  settingsPinLabel: { en: "Pin sidebar navigation", ar: "تثبيت شريط التنقل الجانبي" },
  settingsEdgeReveal: { en: "Reveal chrome on pointer approach", ar: "إظهار الأشرطة عند اقتراب المؤشر" },
  settingsReducedMotion: { en: "Reduce motion", ar: "تقليل الحركة" },
  settingsShowCore: { en: "Show Jarvis Core presence", ar: "إظهار نواة جارفس" },
  settingsSystemHeading: { en: "Local Intelligence & Voice", ar: "الذكاء المحلي والصوت" },
  settingsSecurityHeading: { en: "Session & Security Posture", ar: "الجلسة ووضع الأمان" },
  settingsGatesHeading: { en: "Capability Gates", ar: "بوابات الصلاحيات" },
  settingsProactivityHeading: { en: "Proactivity Preferences", ar: "تفضيلات الاستباقية" },
  settingsMemoryHeading: { en: "Memory Policy", ar: "سياسة الذاكرة" },
  settingsPersonalHeading: { en: "Personal Assistant Preferences", ar: "تفضيلات المساعد الشخصي" },
  conversationHistory: { en: "History", ar: "السجل" },
  newProject: { en: "New project", ar: "مشروع جديد" },
  createProjectTitle: { en: "Create project", ar: "إنشاء مشروع" },
  projectNameLabel: { en: "Project name", ar: "اسم المشروع" },
  projectDescLabel: { en: "Description", ar: "الوصف" },
  tasksHeading: { en: "Tasks", ar: "المهام" },
  showArchived: { en: "Show archived", ar: "إظهار المؤرشف" },
  workflowsHeading: { en: "Workflows", ar: "سير العمل" },
  personalTasksHeading: { en: "Personal tasks", ar: "المهام الشخصية" },
  personalRemindersHeading: { en: "Reminders", ar: "التذكيرات" },
  codingProposalsHeading: { en: "Coding proposals", ar: "مقترحات التعديل" },
  externalAgentsHeading: { en: "External agents", ar: "الوكلاء الخارجيون" },
  memoryCandidatesHeading: { en: "Memory candidates", ar: "مقترحات الذاكرة" },
  newMemoryCandidate: { en: "New candidate", ar: "مقترح جديد" },
  proposeMemoryTitle: { en: "Propose memory candidate", ar: "اقتراح ذكرى" },
  memoryContentLabel: { en: "Content", ar: "المحتوى" },
  submit: { en: "Submit", ar: "إرسال" },
  m12dReportsHeading: { en: "Analysis reports", ar: "تقارير التحليل" },
  websiteTargetsHeading: { en: "Website targets", ar: "أهداف المواقع" },
  githubStatusHeading: { en: "GitHub status", ar: "حالة GitHub" },
  toolsGatesHeading: { en: "Capability gates", ar: "بوابات الصلاحيات" },
  settingsCspNote: {
    en: "Loopback-only, zero-iframe, strict CSP shell. All mutating requests require X-Jarvis-CSRF.",
    ar: "واجهة محلية فقط، بلا إطارات مضمنة، وسياسة CSP صارمة. تتطلب الطلبات المعدِّلة ترويسة X-Jarvis-CSRF.",
  },
});

const ERROR_MESSAGES = Object.freeze({
  authentication_required: {
    en: "Your local session has expired. Pair this browser again using the code in your Jarvis terminal.",
    ar: "انتهت جلستك المحلية. أعد ربط هذا المتصفح باستخدام الرمز في طرفية جارفيس.",
  },
  csrf_rejected: {
    en: "Your security token could not be verified. Reload the page and reconnect your browser.",
    ar: "تعذّر التحقق من رمز الأمان المحلي. أعد تحميل الصفحة وأعد ربط المتصفح.",
  },
  pairing_rejected: {
    en: "That pairing code didn't match or has expired. Generate a fresh code in your local Jarvis terminal and try again.",
    ar: "لم يتطابق رمز الربط أو انتهت صلاحيته. أنشئ رمزًا جديدًا في طرفية جارفيس المحلية ثم أعد المحاولة.",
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
    en: "Blocked: please confirm this action explicitly before continuing.",
    ar: "محظور: يرجى تأكيد هذا الإجراء صراحةً قبل المتابعة.",
  },
  explicit_review_required: {
    en: "Blocked: review the snapshot and confirm the revision before approving.",
    ar: "محظور: راجع اللقطة وأكّد المراجعة قبل الاعتماد.",
  },
  approval_digest_invalid: {
    en: "Blocked: this approval's verification fingerprint is missing or invalid. Refresh the item and try again.",
    ar: "محظور: بصمة التحقق لهذه الموافقة مفقودة أو غير صالحة. حدّث العنصر وأعد المحاولة.",
  },
  candidate_changed: {
    en: "This memory candidate changed since you opened it. Refresh and review the latest version.",
    ar: "تغيّر مقترح الذاكرة منذ فتحه. حدّث الصفحة وراجع النسخة الأحدث.",
  },
  candidate_unavailable: {
    en: "That memory candidate is no longer available. Refresh the list to see current items.",
    ar: "مقترح الذاكرة المطلوب لم يعد متاحًا. حدّث القائمة لعرض العناصر الحالية.",
  },
  workspace_selection_required: {
    en: "Select a workspace from the header before performing this action.",
    ar: "اختر مساحة عمل من الشريط العلوي قبل تنفيذ هذا الإجراء.",
  },
  workspace_unavailable: {
    en: "The selected workspace could not be found or loaded. Choose another workspace or refresh the page.",
    ar: "تعذّر العثور على مساحة العمل المحددة أو تحميلها. اختر مساحة عمل أخرى أو حدّث الصفحة.",
  },
  workspace_selection_changed: {
    en: "Your active workspace changed while this action was pending. Review the current workspace and try again.",
    ar: "تغيّرت مساحة العمل النشطة أثناء انتظار هذا الإجراء. راجع مساحة العمل الحالية ثم أعد المحاولة.",
  },
  workflow_step_not_awaiting_approval: {
    en: "This step is no longer awaiting approval. Refresh the workflow to check its latest status.",
    ar: "هذه الخطوة لم تعد بانتظار الموافقة. حدّث سير العمل لمعرفة أحدث حالة.",
  },
  workflow_planner_failed: {
    en: "Jarvis couldn't build a workflow plan for that goal. Try rephrasing it more specifically, or check your local model in Settings.",
    ar: "تعذّر على جارفيس إنشاء خطة سير عمل لهذا الهدف. جرّب إعادة صياغته بوضوح أكبر أو تحقّق من النموذج المحلي في الإعدادات.",
  },
  job_not_plan_ready: {
    en: "This engineering job doesn't have a plan ready for approval yet. Refresh to check its progress.",
    ar: "مهمة الهندسة هذه لا تحتوي على خطة جاهزة للموافقة بعد. حدّث الصفحة لمتابعة التقدّم.",
  },
  real_execution_disabled: {
    en: "Live execution is paused pending host security review. Planning and read-only inspection remain available.",
    ar: "التنفيذ المباشر متوقف مؤقتًا لحين مراجعة أمنية للمضيف. يظل التخطيط والفحص للقراءة فقط متاحين.",
  },
  cross_origin_rejected: {
    en: "Blocked for security: requests must come from this local Jarvis page. Reload the app and try again.",
    ar: "محظور لأسباب أمنية: يجب أن تأتي الطلبات من صفحة جارفيس المحلية نفسها. أعد التحميل وحاول مجددًا.",
  },
  workspace_access_denied: {
    en: "You don't have access to the selected workspace. Switch to an authorized workspace and try again.",
    ar: "ليس لديك صلاحية الوصول إلى مساحة العمل المحددة. انتقل إلى مساحة عمل مصرّح بها ثم أعد المحاولة.",
  },
  manage_permission_required: {
    en: "You need manage permission in this workspace to organize tasks. Switch workspaces or ask an owner for access.",
    ar: "تحتاج إلى صلاحية الإدارة في مساحة العمل هذه لتنظيم المهام. بدّل المساحة أو اطلب الصلاحية من المالك.",
  },
  workflow_supervisor_unavailable: {
    en: "Workflow automation is unavailable right now. Check Settings to make sure the local service is running, then try again.",
    ar: "أتمتة سير العمل غير متاحة حاليًا. تحقّق من الإعدادات للتأكد من تشغيل الخدمة المحلية ثم أعد المحاولة.",
  },
  voice_tts_not_configured: {
    en: "Local voice playback isn't set up yet. Configure a local speech model in Settings to hear spoken replies.",
    ar: "تشغيل الصوت المحلي غير مُعدّ بعد. اضبط نموذج تحويل النص إلى كلام في الإعدادات لسماع الردود.",
  },
  voice_stt_not_configured: {
    en: "Local voice input isn't set up yet. Configure a local speech model in Settings, or type your message instead.",
    ar: "الإدخال الصوتي المحلي غير مُعدّ بعد. اضبط نموذج التعرف على الكلام في الإعدادات أو اكتب رسالتك بدلًا من ذلك.",
  },
  memory_service_unavailable: {
    en: "Memory storage is currently unavailable. Wait a moment and try again, or check Settings.",
    ar: "خدمة الذاكرة غير متاحة حاليًا. انتظر لحظة وأعد المحاولة أو تحقّق من الإعدادات.",
  },
  conversation_unavailable: {
    en: "This conversation couldn't be loaded or no longer exists. Start a new conversation or refresh your history.",
    ar: "تعذّر تحميل هذه المحادثة أو لم تعد موجودة. ابدأ محادثة جديدة أو حدّث السجل.",
  },
  conversation_memory_unavailable: {
    en: "Saved conversation history is unavailable right now. Check your memory settings or try again shortly.",
    ar: "سجل المحادثات المحفوظ غير متاح حاليًا. تحقّق من إعدادات الذاكرة أو أعد المحاولة بعد قليل.",
  },
  github_not_configured: {
    en: "GitHub isn't connected yet. Open Settings to configure your GitHub integration, then try again.",
    ar: "حساب GitHub غير مُعدّ بعد. افتح الإعدادات لضبط تكامل GitHub ثم أعد المحاولة.",
  },
  external_delegation_unavailable: {
    en: "External agent delegation is unavailable right now. Check Settings or try again shortly.",
    ar: "تفويض الوكلاء الخارجيين غير متاح حاليًا. تحقّق من الإعدادات أو أعد المحاولة بعد قليل.",
  },
  coding_service_unavailable: {
    en: "File-change proposals are unavailable right now. Check Settings or try again shortly.",
    ar: "مقترحات تعديل الملفات غير متاحة حاليًا. تحقّق من الإعدادات أو أعد المحاولة بعد قليل.",
  },
  project_service_unavailable: {
    en: "Project tools are unavailable right now. Refresh the page or check Settings.",
    ar: "أدوات المشاريع غير متاحة حاليًا. حدّث الصفحة أو تحقّق من الإعدادات.",
  },
  m12d_service_unavailable: {
    en: "Repository and website analysis is unavailable right now. Check Settings or try again shortly.",
    ar: "تحليل المستودعات والمواقع غير متاح حاليًا. تحقّق من الإعدادات أو أعد المحاولة بعد قليل.",
  },
  repository_index_stale: {
    en: "Your repository index is out of date. Re-index the repository in Knowledge before running this request again.",
    ar: "فهرس المستودع قديم. أعِد فهرسة المستودع من قسم المعرفة ثم أعد المحاولة.",
  },
  personal_assistant_unavailable: {
    en: "The personal assistant service is unavailable right now. Check Settings or try again shortly.",
    ar: "خدمة المساعد الشخصي غير متاحة حاليًا. تحقّق من الإعدادات أو أعد المحاولة بعد قليل.",
  },
  personal_assistant_request_rejected: {
    en: "Jarvis couldn't accept that assistant request. Check your details and try again.",
    ar: "تعذّر قبول طلب المساعد الشخصي هذا. تحقّق من البيانات المدخلة ثم أعد المحاولة.",
  },
  proactivity_unavailable: {
    en: "Proactive suggestions are unavailable right now. Check Settings or try again later.",
    ar: "الاقتراحات الاستباقية غير متاحة حاليًا. تحقّق من الإعدادات أو أعد المحاولة لاحقًا.",
  },
  invalid_proactivity_preferences: {
    en: "Those proactivity settings aren't valid. Review the values you changed and save again.",
    ar: "تفضيلات الاستباقية المُدخلة غير صالحة. راجع القيم التي عدّلتها ثم احفظ مجددًا.",
  },
  native_notifications_unavailable: {
    en: "Desktop notifications aren't available on this device or browser. You can still review updates inside Jarvis.",
    ar: "الإشعارات المحلية غير متاحة على هذا الجهاز أو المتصفح. لا يزال بإمكانك متابعة التحديثات داخل جارفيس.",
  },
  feature_unavailable: {
    en: "This feature isn't enabled on your local Jarvis service yet. Check Settings for available capabilities.",
    ar: "هذه الميزة غير مفعّلة في خدمة جارفيس المحلية بعد. تحقّق من الإعدادات لمعرفة القدرات المتاحة.",
  },
  lifecycle_unavailable: {
    en: "Service health details are temporarily unavailable. Refresh in a moment to try again.",
    ar: "بيانات سلامة الخدمة غير متاحة مؤقتًا. حدّث الصفحة بعد لحظة للمحاولة مجددًا.",
  },
  invalid_message: {
    en: "Message is empty, invalid, or exceeds the 1,000-character limit. Shorten it and try again.",
    ar: "الرسالة فارغة أو غير صالحة أو تتجاوز الحد الأقصى (1000 حرف). اختصرها ثم أعد المحاولة.",
  },
  generation_failed: {
    en: "Jarvis could not reach your local AI model to generate a reply. Make sure your local model server is running in Settings, then try again.",
    ar: "تعذّر على جارفيس الوصول إلى نموذج الذكاء الاصطناعي المحلي لتوليد رد. تأكد من تشغيل خادم النموذج المحلي في الإعدادات ثم أعد المحاولة.",
  },
  generation_timeout: {
    en: "Your local AI model took too long to respond. Wait a moment and try again, or shorten your prompt.",
    ar: "استغرق نموذج الذكاء الاصطناعي المحلي وقتًا أطول من اللازم للرد. انتظر لحظة وأعد المحاولة أو اختصر رسالتك.",
  },
  model_unavailable: {
    en: "Your local AI model is currently unavailable. Check that the model server is running in Settings, then try again.",
    ar: "نموذج الذكاء الاصطناعي المحلي غير متاح حاليًا. تأكد من تشغيل خادم النموذج في الإعدادات ثم أعد المحاولة.",
  },
  model_not_installed: {
    en: "No local AI model is installed yet. Install or select a model in Settings before sending a message.",
    ar: "لا يوجد نموذج ذكاء اصطناعي محلي مثبّت بعد. ثبّت نموذجًا أو اختر واحدًا من الإعدادات قبل الإرسال.",
  },
  evidence_unavailable: {
    en: "Jarvis couldn't load source documents for this question. Make sure a workspace with indexed docs is selected, then try again.",
    ar: "تعذّر على جارفيس تحميل المستندات المرجعية لهذا السؤال. تأكد من اختيار مساحة عمل تحتوي على مستندات مفهرسة ثم أعد المحاولة.",
  },
  evidence_selection_required: {
    en: "Choose the specific source documents you want Jarvis to search, then submit your question again.",
    ar: "اختر المستندات المرجعية التي تريد أن يبحث فيها جارفيس ثم أعد إرسال سؤالك.",
  },
  evidence_request_expired: {
    en: "Your document search request expired. Refresh your sources and send the question again.",
    ar: "انتهت صلاحية طلب البحث في المستندات. حدّث المصادر وأعد إرسال سؤالك.",
  },
  evidence_selection_invalid: {
    en: "One or more selected source documents are no longer valid. Reselect your documents and try again.",
    ar: "أحد المستندات المرجعية المحددة لم يعد صالحًا. أعد اختيار المستندات ثم حاول مجددًا.",
  },
  intent_routing_invalid: {
    en: "Jarvis couldn't determine how to handle that request. Rephrase your goal or choose a mode in the composer.",
    ar: "تعذّر على جارفيس تحديد طريقة تنفيذ هذا الطلب. أعد صياغة هدفك أو اختر وضعًا مناسبًا في مربع الكتابة.",
  },
  intent_resource_unavailable: {
    en: "The item referenced in your request isn't available in this workspace. Refresh or check your active scope.",
    ar: "العنصر المشار إليه في طلبك غير متاح في مساحة العمل هذه. حدّث الصفحة أو تحقّق من النطاق النشط.",
  },
  intent_resource_ambiguous: {
    en: "More than one item matches your request. Name the exact project, repository, or task and try again.",
    ar: "يوجد أكثر من عنصر مطابق لطلبك. اذكر اسم المشروع أو المستودع أو المهمة تحديدًا ثم أعد المحاولة.",
  },
  intent_capability_unavailable: {
    en: "That action isn't available in your current workspace or setup. Check Settings for enabled capabilities.",
    ar: "هذا الإجراء غير متاح في مساحة العمل أو الإعداد الحالي. تحقّق من الإعدادات لمعرفة القدرات المفعّلة.",
  },
  rate_limited: {
    en: "Too many requests were sent in a short time. Wait a few seconds, then try again.",
    ar: "تم إرسال طلبات كثيرة خلال وقت قصير. انتظر بضع ثوانٍ ثم أعد المحاولة.",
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
  const pathPart = trimmed.split(/[?#]/, 1)[0];
  let decodedPath = pathPart;
  try {
    decodedPath = decodeURIComponent(pathPart);
  } catch {
    return null;
  }
  if (/[\u0000-\u001F\\]/.test(decodedPath)) return null;
  if (/(^|\/)\.\.(\/|$)/.test(pathPart) || /(^|\/)\.\.(\/|$)/.test(decodedPath)) return null;
  return trimmed;
}

function createEmptyWorkspaceData(existing = {}) {
  return {
    workspaces: Array.isArray(existing.workspaces) ? existing.workspaces : [],
    projects: [],
    repositories: [],
    workflows: [],
    engineeringJobs: [],
    activeJobArtifacts: [],
    tasks: [],
    memoryCandidates: [],
    skills: [],
    intelligence: existing.intelligence ?? null,
    voice: existing.voice ?? null,
    proactivity: null,
    lifecycleHealth: existing.lifecycleHealth ?? null,
    conversationMemory: { settings: null, conversations: [] },
    personalTasks: [],
    personalReminders: [],
    personalFolders: [],
    personalPreferences: null,
    m12dReports: [],
    websiteTargets: [],
    codingProposals: [],
    externalAgentProviders: [],
    externalAgentSessions: [],
    githubStatus: null,
    githubRepositories: [],
    selectedProjectDetail: null,
    selectedTaskDetail: null,
    selectedWorkflowDetail: null,
    selectedSkillDetail: null,
    activeRepoFiles: [],
    activeRepoCommits: [],
    permissions: { tasksDenied403: false },
    cameraSnapshots: existing.cameraSnapshots && typeof existing.cameraSnapshots === "object"
      ? existing.cameraSnapshots
      : {},
  };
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
    ui: {
      renderFps: 30,
      edgeOpacity: 0.45,
      nodeScale: 1.0,
      showEdges: true,
      galaxyIdle: false,
      showPendingSkills: false,
      includeArchivedTasks: false,
      voiceMuted: false,
      voiceLanguage: "auto",
      voiceSpeaking: false,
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
      job: true,
      task: true,
      memory: true,
      report: true,
      skill: true,
      conversation: true,
    },
    session: {
      authenticated: false,
      csrfToken: null,
      model: null,
      provider: null,
      persistencePaused: false,
    },
    data: createEmptyWorkspaceData(),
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

function clampNumber(value, min, max, fallback) {
  const num = Number(value);
  if (!Number.isFinite(num)) return fallback;
  return Math.min(max, Math.max(min, num));
}

function sanitizeCameraSnapshot(cam) {
  if (!cam || typeof cam !== "object") return null;
  if (
    cam.target
    && typeof cam.target === "object"
    && typeof cam.theta === "number" && Number.isFinite(cam.theta)
    && typeof cam.phi === "number" && Number.isFinite(cam.phi)
    && typeof cam.radius === "number" && Number.isFinite(cam.radius)
    && typeof cam.target.x === "number" && Number.isFinite(cam.target.x)
    && typeof cam.target.y === "number" && Number.isFinite(cam.target.y)
    && typeof cam.target.z === "number" && Number.isFinite(cam.target.z)
  ) {
    return {
      theta: cam.theta,
      phi: cam.phi,
      radius: cam.radius,
      target: { x: cam.target.x, y: cam.target.y, z: cam.target.z },
    };
  }
  if (
    typeof cam.x !== "number" || !Number.isFinite(cam.x)
    || typeof cam.y !== "number" || !Number.isFinite(cam.y)
    || typeof cam.zoom !== "number" || !Number.isFinite(cam.zoom)
  ) {
    return null;
  }
  return { x: cam.x, y: cam.y, zoom: clampNumber(cam.zoom, 0.15, 5, 1) };
}

function sanitizeCameraSnapshots(raw) {
  if (!raw || typeof raw !== "object") return {};
  const out = {};
  let count = 0;
  for (const [rawKey, value] of Object.entries(raw)) {
    if (count >= MAX_CAMERA_SNAPSHOTS) break;
    const key = sanitizeText(rawKey, 160).trim();
    const cam = sanitizeCameraSnapshot(value);
    if (!key || !cam) continue;
    out[key] = cam;
    count += 1;
  }
  return out;
}

/**
 * Serialize safe navigation, draft, and camera state for sessionStorage.
 * Never includes credentials, CSRF tokens, or message bodies.
 */
export function serializeSessionSnapshot(state) {
  const drafts = {};
  if (state?.composer?.draftsByContext && typeof state.composer.draftsByContext === "object") {
    let count = 0;
    for (const [rawKey, rawVal] of Object.entries(state.composer.draftsByContext)) {
      if (count >= MAX_SNAPSHOT_DRAFTS) break;
      const key = sanitizeText(rawKey, 240);
      if (!key || typeof rawVal !== "string") continue;
      drafts[key] = sanitizeText(rawVal, 4000);
      count += 1;
    }
  }
  const kind = state?.scope?.kind;
  return {
    version: 1,
    activeDestination: DESTINATIONS.includes(state?.activeDestination)
      ? state.activeDestination
      : "galaxy",
    scope: {
      kind: kind === "project" || kind === "workspace" ? kind : "global",
      workspaceId: typeof state?.scope?.workspaceId === "string" && state.scope.workspaceId
        ? sanitizeText(state.scope.workspaceId, 128)
        : null,
      workspaceName: typeof state?.scope?.workspaceName === "string" && state.scope.workspaceName
        ? sanitizeText(state.scope.workspaceName, 160)
        : null,
      projectId: typeof state?.scope?.projectId === "string" && state.scope.projectId
        ? sanitizeText(state.scope.projectId, 128)
        : null,
      projectName: typeof state?.scope?.projectName === "string" && state.scope.projectName
        ? sanitizeText(state.scope.projectName, 160)
        : null,
    },
    selectedNodeId: typeof state?.selectedNodeId === "string" && state.selectedNodeId
      ? sanitizeText(state.selectedNodeId, 200)
      : null,
    inspectorTab: INSPECTOR_TABS.includes(state?.inspectorTab)
      ? state.inspectorTab
      : "overview",
    composer: {
      mode: COMPOSER_MODES.includes(state?.composer?.mode)
        ? state.composer.mode
        : "general",
      draftsByContext: drafts,
    },
    cameraSnapshots: sanitizeCameraSnapshots(state?.data?.cameraSnapshots),
  };
}

/**
 * Restore a previously serialized session snapshot without mutating input.
 * Fails safely on malformed JSON or invalid field values.
 */
export function restoreSessionSnapshot(state, snapshot) {
  if (!snapshot) return state;
  let parsed = snapshot;
  if (typeof snapshot === "string") {
    try {
      parsed = JSON.parse(snapshot);
    } catch {
      return state;
    }
  }
  if (!parsed || typeof parsed !== "object") return state;

  const activeDestination = DESTINATIONS.includes(parsed.activeDestination)
    ? parsed.activeDestination
    : state.activeDestination;
  const inspectorTab = INSPECTOR_TABS.includes(parsed.inspectorTab)
    ? parsed.inspectorTab
    : state.inspectorTab;
  const selectedNodeId = typeof parsed.selectedNodeId === "string" && parsed.selectedNodeId
    ? sanitizeText(parsed.selectedNodeId, 200)
    : null;

  let nextScope = state.scope;
  if (parsed.scope && typeof parsed.scope === "object") {
    const rawWsId = typeof parsed.scope.workspaceId === "string" && parsed.scope.workspaceId
      ? sanitizeText(parsed.scope.workspaceId, 128)
      : null;
    const rawProjId = rawWsId && typeof parsed.scope.projectId === "string" && parsed.scope.projectId
      ? sanitizeText(parsed.scope.projectId, 128)
      : null;
    nextScope = {
      kind: rawProjId ? "project" : (rawWsId ? "workspace" : "global"),
      workspaceId: rawWsId,
      workspaceName: rawWsId && typeof parsed.scope.workspaceName === "string"
        ? sanitizeText(parsed.scope.workspaceName, 160)
        : null,
      projectId: rawProjId,
      projectName: rawProjId && typeof parsed.scope.projectName === "string"
        ? sanitizeText(parsed.scope.projectName, 160)
        : null,
    };
  }

  const rawMode = parsed.composer?.mode ?? parsed.composerMode;
  const composerMode = COMPOSER_MODES.includes(rawMode) ? rawMode : state.composer.mode;

  const nextDrafts = { ...state.composer.draftsByContext };
  const rawDrafts = parsed.composer?.draftsByContext ?? parsed.draftsByContext;
  if (rawDrafts && typeof rawDrafts === "object") {
    let count = 0;
    for (const [rawKey, rawVal] of Object.entries(rawDrafts)) {
      if (count >= MAX_SNAPSHOT_DRAFTS) break;
      const key = sanitizeText(rawKey, 240);
      if (!key || typeof rawVal !== "string") continue;
      nextDrafts[key] = sanitizeText(rawVal, 4000);
      count += 1;
    }
  }

  const cameraSnapshots = {
    ...state.data.cameraSnapshots,
    ...sanitizeCameraSnapshots(parsed.cameraSnapshots),
  };

  return {
    ...state,
    activeDestination,
    scope: nextScope,
    selectedNodeId,
    inspectorTab,
    composer: {
      ...state.composer,
      mode: composerMode,
      draftsByContext: nextDrafts,
    },
    data: {
      ...state.data,
      cameraSnapshots,
    },
  };
}

/**
 * Persist/load/clear session snapshot in sessionStorage (cleared on logout).
 */
export function saveSessionSnapshot(state, storage = globalThis.sessionStorage) {
  if (!storage || typeof storage.setItem !== "function") return false;
  try {
    storage.setItem(SESSION_SNAPSHOT_KEY, JSON.stringify(serializeSessionSnapshot(state)));
    return true;
  } catch {
    return false;
  }
}

export function loadSessionSnapshot(storage = globalThis.sessionStorage) {
  if (!storage || typeof storage.getItem !== "function") return null;
  try {
    const raw = storage.getItem(SESSION_SNAPSHOT_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

export function clearSessionSnapshot(storage = globalThis.sessionStorage) {
  if (!storage || typeof storage.removeItem !== "function") return false;
  try {
    storage.removeItem(SESSION_SNAPSHOT_KEY);
    return true;
  } catch {
    return false;
  }
}

/**
 * Load display & shell preferences from localStorage, preserving both
 * `jarvis-v1-shell-prefs` and `jarvis-render-fps`.
 */
export function loadDisplayPrefs(storage = globalThis.localStorage) {
  const defaults = {
    language: "en",
    sidebarPinned: true,
    edgeReveal: true,
    reducedMotion: false,
    showCore: true,
    renderFps: 30,
    edgeOpacity: 0.45,
    nodeScale: 1.0,
    showEdges: true,
    galaxyIdle: false,
    showPendingSkills: false,
    includeArchivedTasks: false,
    voiceMuted: false,
    voiceLanguage: "auto",
  };
  if (!storage || typeof storage.getItem !== "function") return defaults;
  let parsed = {};
  try {
    const raw = storage.getItem(DISPLAY_PREFS_KEY);
    if (raw) {
      const candidate = JSON.parse(raw);
      if (candidate && typeof candidate === "object") parsed = candidate;
    }
  } catch {
    parsed = {};
  }
  let rawFps = null;
  try {
    rawFps = storage.getItem(RENDER_FPS_KEY);
  } catch {
    rawFps = null;
  }
  const fpsCandidate = rawFps !== null ? Number(rawFps) : Number(parsed.renderFps);
  const voiceLang = parsed.voiceLanguage === "ar" || parsed.voiceLanguage === "en"
    ? parsed.voiceLanguage
    : "auto";
  return {
    language: parsed.language === "ar" ? "ar" : "en",
    sidebarPinned: typeof parsed.sidebarPinned === "boolean" ? parsed.sidebarPinned : defaults.sidebarPinned,
    edgeReveal: typeof parsed.edgeReveal === "boolean" ? parsed.edgeReveal : defaults.edgeReveal,
    reducedMotion: typeof parsed.reducedMotion === "boolean" ? parsed.reducedMotion : defaults.reducedMotion,
    showCore: typeof parsed.showCore === "boolean" ? parsed.showCore : defaults.showCore,
    renderFps: fpsCandidate === 60 ? 60 : 30,
    edgeOpacity: clampNumber(parsed.edgeOpacity, 0, 1, defaults.edgeOpacity),
    nodeScale: clampNumber(parsed.nodeScale, 0.5, 2.0, defaults.nodeScale),
    showEdges: typeof parsed.showEdges === "boolean" ? parsed.showEdges : defaults.showEdges,
    galaxyIdle: typeof parsed.galaxyIdle === "boolean" ? parsed.galaxyIdle : defaults.galaxyIdle,
    showPendingSkills: typeof parsed.showPendingSkills === "boolean" ? parsed.showPendingSkills : defaults.showPendingSkills,
    includeArchivedTasks: typeof parsed.includeArchivedTasks === "boolean" ? parsed.includeArchivedTasks : defaults.includeArchivedTasks,
    voiceMuted: typeof parsed.voiceMuted === "boolean" ? parsed.voiceMuted : defaults.voiceMuted,
    voiceLanguage: voiceLang,
  };
}

/**
 * Save display & shell preferences to localStorage, preserving both
 * `jarvis-v1-shell-prefs` and `jarvis-render-fps`.
 */
export function saveDisplayPrefs(state, storage = globalThis.localStorage) {
  if (!storage || typeof storage.setItem !== "function") return false;
  const renderFps = state?.ui?.renderFps === 60 ? 60 : 30;
  const payload = {
    language: state?.language === "ar" ? "ar" : "en",
    sidebarPinned: Boolean(state?.shell?.sidebarPinned),
    edgeReveal: Boolean(state?.shell?.edgeReveal),
    reducedMotion: Boolean(state?.shell?.reducedMotion),
    showCore: Boolean(state?.shell?.showCore),
    renderFps,
    edgeOpacity: clampNumber(state?.ui?.edgeOpacity, 0, 1, 0.45),
    nodeScale: clampNumber(state?.ui?.nodeScale, 0.5, 2.0, 1.0),
    showEdges: state?.ui?.showEdges !== false,
    galaxyIdle: Boolean(state?.ui?.galaxyIdle),
    showPendingSkills: Boolean(state?.ui?.showPendingSkills),
    includeArchivedTasks: Boolean(state?.ui?.includeArchivedTasks),
    voiceMuted: Boolean(state?.ui?.voiceMuted),
    voiceLanguage: state?.ui?.voiceLanguage === "ar" || state?.ui?.voiceLanguage === "en"
      ? state.ui.voiceLanguage
      : "auto",
  };
  try {
    storage.setItem(DISPLAY_PREFS_KEY, JSON.stringify(payload));
    storage.setItem(RENDER_FPS_KEY, String(renderFps));
    return true;
  } catch {
    return false;
  }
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
 * Clears project, repository, workflow, and workspace-scoped records from the
 * old workspace while preserving drafts under their originating context keys.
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
      messages: [],
      composer: {
        ...state.composer,
        attachedContextNodeIds: [],
      },
      data: createEmptyWorkspaceData(state.data),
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
    messages: changed ? [] : state.messages,
    composer: changed
      ? { ...state.composer, attachedContextNodeIds: [] }
      : state.composer,
    data: changed ? createEmptyWorkspaceData(state.data) : state.data,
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
 * Strictly denies cross-workspace data when a workspace scope is active, and links
 * workspaces to projects in both Global and Project-focused scopes.
 */
export function buildGalaxyGraph(state) {
  const nodes = [];
  const edges = [];
  const nodeIds = new Set();
  const edgeIds = new Set();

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
    const id = `${from}->${to}:${kind}`;
    if (edgeIds.has(id)) return;
    edgeIds.add(id);
    edges.push({ id, from, to, kind });
  };

  const data = state.data || {};
  const activeWsId = state.scope?.workspaceId || null;
  const activeProjId = state.scope?.kind === "project" ? state.scope.projectId : null;
  const projects = Array.isArray(data.projects) ? data.projects : [];
  const activeProject = activeProjId
    ? projects.find((p) => p && p.id === activeProjId) || null
    : null;

  const isForeignWorkspace = (record) => (
    Boolean(activeWsId && record?.workspace_id && record.workspace_id !== activeWsId)
  );
  const ownerWsId = (record) => record?.workspace_id || activeWsId || null;
  const isForeignProject = (record) => (
    Boolean(activeProjId && record?.project_id && record.project_id !== activeProjId)
  );

  // Workspaces
  for (const ws of (Array.isArray(data.workspaces) ? data.workspaces : [])) {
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

  // Projects (link workspace -> project in both Global and Project-focused scopes)
  for (const proj of projects) {
    if (!proj || typeof proj.id !== "string") continue;
    if (isForeignWorkspace(proj)) continue;
    if (activeProjId && proj.id !== activeProjId) continue;
    addNode({
      id: `proj:${proj.id}`,
      rawId: proj.id,
      category: "project",
      label: proj.name || proj.title || "Project",
      subtitle: proj.status || "project",
      destination: "projects",
      workspaceId: proj.workspace_id || activeWsId || null,
      repositoryId: proj.repository_id || null,
    });
    const wsId = ownerWsId(proj);
    if (wsId) addEdge(`ws:${wsId}`, `proj:${proj.id}`, "contains");
  }

  // Repositories
  for (const repo of (Array.isArray(data.repositories) ? data.repositories : [])) {
    if (!repo || typeof repo.id !== "string") continue;
    if (isForeignWorkspace(repo)) continue;
    if (activeProject && activeProject.repository_id && repo.id !== activeProject.repository_id) {
      continue;
    }
    const repoLabel = repo.name || repo.display_name || repo.path || "Repository";
    addNode({
      id: `repo:${repo.id}`,
      rawId: repo.id,
      category: "repository",
      label: repoLabel,
      subtitle: repo.state || repo.status || repo.index_status || "repository",
      destination: "knowledge",
      workspaceId: ownerWsId(repo),
    });
    const wsId = ownerWsId(repo);
    if (wsId) addEdge(`ws:${wsId}`, `repo:${repo.id}`, "owns");
    for (const proj of projects) {
      if (proj && !isForeignWorkspace(proj) && proj.repository_id === repo.id) {
        addEdge(`proj:${proj.id}`, `repo:${repo.id}`, "targets");
      }
    }
  }

  // Workflows
  for (const wf of (Array.isArray(data.workflows) ? data.workflows : [])) {
    if (!wf || typeof wf.id !== "string") continue;
    if (isForeignWorkspace(wf)) continue;
    if (isForeignProject(wf)) continue;
    addNode({
      id: `wf:${wf.id}`,
      rawId: wf.id,
      category: "workflow",
      label: wf.goal || "Workflow run",
      subtitle: wf.state || "pending",
      destination: "automations",
      hasPendingApproval: Boolean(findPendingWorkflowStep(wf)),
    });
    const wsId = ownerWsId(wf);
    if (wsId) addEdge(`ws:${wsId}`, `wf:${wf.id}`, "runs");
    if (wf.project_id) addEdge(`proj:${wf.project_id}`, `wf:${wf.id}`, "automates");
    else if (activeProject) addEdge(`proj:${activeProject.id}`, `wf:${wf.id}`, "automates");
  }

  // Engineering jobs
  for (const job of (Array.isArray(data.engineeringJobs) ? data.engineeringJobs : [])) {
    if (!job || typeof job.id !== "string") continue;
    if (isForeignWorkspace(job)) continue;
    if (isForeignProject(job)) continue;
    addNode({
      id: `job:${job.id}`,
      rawId: job.id,
      category: "job",
      label: job.objective || "Engineering job",
      subtitle: job.state || "pending",
      destination: "automations",
      hasPendingApproval: job.state === "plan_ready" && SHA256_HEX_RE.test(job.plan_sha256 || ""),
    });
    const wsId = ownerWsId(job);
    if (wsId) addEdge(`ws:${wsId}`, `job:${job.id}`, "runs");
    if (job.project_id) addEdge(`proj:${job.project_id}`, `job:${job.id}`, "targets");
    else if (activeProject) addEdge(`proj:${activeProject.id}`, `job:${job.id}`, "targets");
    if (job.repository_id) addEdge(`repo:${job.repository_id}`, `job:${job.id}`, "targets");
  }

  // Orchestration tasks (permission-gated: omit if tasksDenied403)
  if (data.permissions?.tasksDenied403 !== true) {
    for (const task of (Array.isArray(data.tasks) ? data.tasks : [])) {
      if (!task || typeof task.id !== "string") continue;
      if (isForeignWorkspace(task)) continue;
      if (isForeignProject(task)) continue;
      addNode({
        id: `task:${task.id}`,
        rawId: task.id,
        category: "task",
        label: task.goal || task.title || task.goal_preview || "Task",
        subtitle: task.display_status || task.state || "draft",
        destination: "projects",
      });
      const wsId = ownerWsId(task);
      if (wsId) addEdge(`ws:${wsId}`, `task:${task.id}`, "tracks");
      if (task.project_id) addEdge(`proj:${task.project_id}`, `task:${task.id}`, "tracks");
      else if (activeProject) addEdge(`proj:${activeProject.id}`, `task:${task.id}`, "tracks");
    }
  }

  // Memory candidates
  for (const cand of (Array.isArray(data.memoryCandidates) ? data.memoryCandidates : [])) {
    if (!cand || typeof cand.id !== "string") continue;
    if (isForeignWorkspace(cand)) continue;
    addNode({
      id: `mem:${cand.id}`,
      rawId: cand.id,
      category: "memory",
      label: cand.content || "Memory candidate",
      subtitle: cand.state || cand.status || "pending",
      destination: "knowledge",
      hasPendingApproval: cand.state === "pending" || cand.status === "pending",
    });
    const wsId = ownerWsId(cand);
    if (wsId) addEdge(`ws:${wsId}`, `mem:${cand.id}`, "remembers");
  }

  // M12-D Analysis reports
  for (const rep of (Array.isArray(data.m12dReports) ? data.m12dReports : [])) {
    if (!rep) continue;
    const repId = String(rep.id || rep.report_id || "");
    if (!repId) continue;
    if (isForeignWorkspace(rep)) continue;
    if (isForeignProject(rep)) continue;
    addNode({
      id: `rep:${repId}`,
      rawId: repId,
      category: "report",
      label: rep.title || rep.summary || rep.kind || "Analysis report",
      subtitle: rep.kind || rep.report_kind || "report",
      destination: "knowledge",
    });
    const wsId = ownerWsId(rep);
    if (wsId) addEdge(`ws:${wsId}`, `rep:${repId}`, "reports");
    if (rep.project_id) addEdge(`proj:${rep.project_id}`, `rep:${repId}`, "reports");
    else if (activeProject) addEdge(`proj:${activeProject.id}`, `rep:${repId}`, "reports");
    if (rep.repository_id) addEdge(`repo:${rep.repository_id}`, `rep:${repId}`, "reports");
  }

  // Skills (hide explicitly pending skills unless opted in)
  const showPendingSkills = Boolean(state.ui?.showPendingSkills);
  for (const skill of (Array.isArray(data.skills) ? data.skills : [])) {
    if (!skill) continue;
    if (isForeignWorkspace(skill)) continue;
    const skillState = String(skill.state || skill.status || "").toLowerCase();
    if (!showPendingSkills && skillState === "pending") continue;
    const skillId = String(skill.id || skill.name || "");
    if (!skillId) continue;
    addNode({
      id: `skill:${skillId}`,
      rawId: skillId,
      category: "skill",
      label: skill.name || skill.title || skillId,
      subtitle: skill.state || skill.status || skill.kind || "skill",
      destination: "tools",
      hasPendingApproval: skillState === "pending",
    });
    const wsId = ownerWsId(skill);
    if (wsId) addEdge(`ws:${wsId}`, `skill:${skillId}`, "equips");
  }

  // Saved conversations
  const savedConversations = Array.isArray(data.conversationMemory?.conversations)
    ? data.conversationMemory.conversations
    : [];
  for (const conv of savedConversations) {
    if (!conv || typeof conv.id !== "string") continue;
    if (isForeignWorkspace(conv)) continue;
    if (isForeignProject(conv)) continue;
    addNode({
      id: `conv:${conv.id}`,
      rawId: conv.id,
      category: "conversation",
      label: conv.title || conv.preview || "Saved conversation",
      subtitle: conv.updated_at || conv.created_at || "conversation",
      destination: "conversations",
    });
    const wsId = ownerWsId(conv);
    if (wsId) addEdge(`ws:${wsId}`, `conv:${conv.id}`, "remembers");
    if (conv.project_id) addEdge(`proj:${conv.project_id}`, `conv:${conv.id}`, "discusses");
    else if (activeProject) addEdge(`proj:${activeProject.id}`, `conv:${conv.id}`, "discusses");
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
 * FAIL-CLOSED memory candidate decision payload builder.
 * Requires explicit UI click, confirmed === true, valid 64-hex content_sha256
 * and evidence_sha256, non-empty workspaceId, and integer revision.
 * Voice triggers are ALWAYS blocked.
 */
export function buildMemoryCandidateDecisionPayload(candidate, decision, opts = {}) {
  const {
    triggerSource,
    confirmed,
    workspaceId,
    revision,
    content_sha256: optContentSha,
    evidence_sha256: optEvidenceSha,
  } = opts && typeof opts === "object" ? opts : {};

  if (triggerSource === "voice") {
    return { ok: false, error: "voice_approval_forbidden" };
  }
  if (triggerSource !== "ui_click") {
    return { ok: false, error: "explicit_click_required" };
  }
  if (confirmed !== true) {
    return { ok: false, error: "approval_confirmation_required" };
  }
  if (decision !== "approve" && decision !== "reject") {
    return { ok: false, error: "invalid_request" };
  }
  if (!candidate || typeof candidate !== "object" || typeof candidate.id !== "string" || !candidate.id.trim()) {
    return { ok: false, error: "candidate_unavailable" };
  }
  const expectedWorkspaceId = typeof workspaceId === "string" && workspaceId.trim()
    ? workspaceId.trim()
    : (typeof candidate.workspace_id === "string" && candidate.workspace_id.trim()
      ? candidate.workspace_id.trim()
      : "");
  if (!expectedWorkspaceId) {
    return { ok: false, error: "workspace_selection_required" };
  }
  const expectedRevision = Number.isInteger(revision)
    ? revision
    : (Number.isInteger(candidate.revision) ? candidate.revision : null);
  if (expectedRevision === null) {
    return { ok: false, error: "explicit_review_required" };
  }
  const contentSha = typeof optContentSha === "string" ? optContentSha : candidate.content_sha256;
  const evidenceSha = typeof optEvidenceSha === "string" ? optEvidenceSha : candidate.evidence_sha256;
  if (typeof contentSha !== "string" || !SHA256_HEX_RE.test(contentSha)) {
    return { ok: false, error: "approval_digest_invalid" };
  }
  if (typeof evidenceSha !== "string" || !SHA256_HEX_RE.test(evidenceSha)) {
    return { ok: false, error: "approval_digest_invalid" };
  }
  return {
    ok: true,
    url: `/api/v1/memory-candidates/${encodeURIComponent(candidate.id.trim())}/${decision}`,
    body: {
      expected_workspace_id: expectedWorkspaceId,
      expected_revision: expectedRevision,
      content_sha256: contentSha,
      evidence_sha256: evidenceSha,
      confirmed_snapshot: true,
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
        sha256: typeof cand.snapshot_sha256 === "string"
          ? cand.snapshot_sha256
          : (typeof cand.content_sha256 === "string" ? cand.content_sha256 : ""),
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
  if (coreState === "error") return "coreError";
  return "coreIdle";
}
