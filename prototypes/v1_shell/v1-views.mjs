/**
 * Modular, CSP-clean DOM view renderers for the Jarvis V1 Unified Conversational Shell.
 *
 * Security invariants:
 * - Zero dynamic markup parsing, zero inline scripts/styles, zero dynamic code execution.
 * - All untrusted backend, file, model, and user text is rendered strictly via textContent.
 * - All approval/authorization actions require an explicit UI click handler passing
 *   `triggerSource: "ui_click"` and `confirmed: true` (or `confirmed_snapshot: true`).
 *   Voice NEVER authorizes approvals.
 */

import {
  SHA256_HEX_RE,
  buildApprovalCardModel,
  buildMemoryCandidateDecisionPayload,
  canCancelRun,
  extractApprovalPreviewLines,
  extractEngineeringPlanScope,
  findPendingWorkflowStep,
  formatStatusLabel,
  parseUnifiedDiffLines,
  sanitizeText,
  t,
} from "./v1-state.mjs";

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function L(lang, en, ar) {
  return lang === "ar" ? ar : en;
}

function tx(key, lang, enFallback, arFallback) {
  const val = t(key, lang);
  if (val && val !== key) return val;
  return L(lang, enFallback, arFallback);
}

function safeBadgeClass(raw) {
  return sanitizeText(String(raw || "unknown").toLowerCase(), 40).replace(/[^a-z0-9_-]/g, "_");
}

function badgeToneFor(statusKey) {
  const key = safeBadgeClass(statusKey);
  if (["completed", "succeeded", "ready", "approved", "active", "connected", "ok"].includes(key)) {
    return "ok";
  }
  if (["awaiting_approval", "plan_ready", "pending", "warning", "warn", "gated", "due"].includes(key)) {
    return "warn";
  }
  if (["failed", "cancelled", "rejected", "error", "revoked", "danger"].includes(key)) {
    return "danger";
  }
  if (["running", "queued", "planning", "read_only", "info", "simulated"].includes(key)) {
    return "info";
  }
  if (["unavailable", "disabled", "muted", "archived", "unknown"].includes(key)) {
    return "muted";
  }
  return null;
}

function makeBadge(label, statusKey = label) {
  const badge = el("span", `state-badge ${safeBadgeClass(statusKey)}`, sanitizeText(label, 48));
  const tone = badgeToneFor(statusKey);
  if (tone) badge.dataset.tone = tone;
  return badge;
}

function kvItem(label, value, dir = "auto") {
  const item = el("div", "kv-item");
  item.append(el("small", null, sanitizeText(label, 80)));
  const span = el("span", "small-copy", sanitizeText(value === undefined || value === null || value === "" ? "—" : value, 240));
  span.dir = dir;
  item.append(span);
  return item;
}

function formatBytes(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n <= 0) return "—";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  return `${(n / (1024 * 1024 * 1024)).toFixed(1)} GB`;
}

function buildEmptyGuide({ title, body, ctaLabel, onCta, secondaryLabel, onSecondary, prompts, onPrompt }) {
  const box = el("div", "empty-guide");
  if (title) box.append(el("h3", null, title));
  if (body) box.append(el("p", null, body));
  if (Array.isArray(prompts) && prompts.length && onPrompt) {
    const promptRow = el("div", "card-actions");
    for (const promptText of prompts) {
      const btn = el("button", "quiet-btn btn-pill-sm", promptText);
      btn.type = "button";
      btn.dir = "auto";
      btn.addEventListener("click", () => onPrompt(promptText));
      promptRow.append(btn);
    }
    box.append(promptRow);
  }
  if ((ctaLabel && onCta) || (secondaryLabel && onSecondary)) {
    const actionsRow = el("div", "card-actions");
    if (ctaLabel && onCta) {
      const primary = el("button", "action-btn small-btn", ctaLabel);
      primary.type = "button";
      primary.addEventListener("click", onCta);
      actionsRow.append(primary);
    }
    if (secondaryLabel && onSecondary) {
      const sec = el("button", "quiet-btn small-btn", secondaryLabel);
      sec.type = "button";
      sec.addEventListener("click", onSecondary);
      actionsRow.append(sec);
    }
    box.append(actionsRow);
  }
  return box;
}

function isGitHubConnected(gh) {
  return Boolean(
    gh
    && (
      gh.connected === true
      || gh.authenticated === true
      || gh.configured === true
      || (
        Array.isArray(gh.connections)
        && gh.connections.some((c) => c && c.state !== "disconnected" && c.state !== "revoked")
      )
    ),
  );
}

function formatResourcesSummary(resources, lang) {
  if (!resources || typeof resources !== "object") return [];
  const items = [];
  const ramTotal = Number(resources.ram_total_bytes);
  const ramFree = Number(resources.ram_free_bytes);
  const ramUsed = Number(resources.ram_used_bytes);
  if (Number.isFinite(ramTotal) && ramTotal > 0) {
    const parts = [`${formatBytes(ramTotal)} ${L(lang, "total", "إجمالي")}`];
    if (Number.isFinite(ramUsed) && ramUsed >= 0) parts.push(`${formatBytes(ramUsed)} ${L(lang, "used", "مستخدم")}`);
    if (Number.isFinite(ramFree) && ramFree >= 0) parts.push(`${formatBytes(ramFree)} ${L(lang, "free", "متاح")}`);
    items.push({ label: L(lang, "Memory (RAM)", "الذاكرة (RAM)"), value: parts.join(" · "), dir: "ltr" });
  }
  const vramTotal = Number(resources.vram_total_bytes);
  const vramFree = Number(resources.vram_free_bytes);
  const vramUsed = Number(resources.vram_used_bytes);
  if (Number.isFinite(vramTotal) && vramTotal > 0) {
    const parts = [`${formatBytes(vramTotal)} ${L(lang, "total", "إجمالي")}`];
    if (Number.isFinite(vramUsed) && vramUsed >= 0) parts.push(`${formatBytes(vramUsed)} ${L(lang, "used", "مستخدم")}`);
    if (Number.isFinite(vramFree) && vramFree >= 0) parts.push(`${formatBytes(vramFree)} ${L(lang, "free", "متاح")}`);
    items.push({ label: L(lang, "Video Memory (VRAM)", "ذاكرة الرسوميات (VRAM)"), value: parts.join(" · "), dir: "ltr" });
  }
  const hasGpuUtil = resources.gpu_utilization_pct != null
    && resources.gpu_utilization_pct !== ""
    && Number.isFinite(Number(resources.gpu_utilization_pct));
  if (typeof resources.gpu_name === "string" && resources.gpu_name.trim()) {
    const gpuVal = hasGpuUtil
      ? `${resources.gpu_name.trim()} (${Math.round(Number(resources.gpu_utilization_pct))}%)`
      : resources.gpu_name.trim();
    items.push({ label: L(lang, "GPU", "معالج الرسوميات"), value: gpuVal, dir: "ltr" });
  } else if (hasGpuUtil) {
    items.push({ label: L(lang, "GPU utilization", "استخدام معالج الرسوميات"), value: `${Math.round(Number(resources.gpu_utilization_pct))}%`, dir: "ltr" });
  }
  return items;
}

function formatShortDigest(value) {
  const clean = sanitizeText(value || "", 80).trim();
  if (!clean) return "—";
  return clean.length > 16 ? `${clean.slice(0, 12)}…` : clean;
}

function firstString(...values) {
  for (const v of values) {
    if (typeof v === "string" && v.trim()) return v.trim();
  }
  return "";
}

function decodeArtifactText(artifact) {
  if (!artifact || typeof artifact !== "object") return "";
  if (typeof artifact.content_base64 === "string" && artifact.content_base64.trim()) {
    try {
      const bytes = Uint8Array.from(atob(artifact.content_base64), (c) => c.charCodeAt(0));
      return new TextDecoder().decode(bytes);
    } catch {
      // Fallback below
    }
  }
  if (typeof artifact.diff === "string") return artifact.diff;
  if (typeof artifact.content === "string") return artifact.content;
  return "";
}

function extractSafetyGates(lifecycleHealth, lang) {
  const hasHealth = Boolean(lifecycleHealth && typeof lifecycleHealth === "object");
  const lh = hasHealth ? lifecycleHealth : {};
  const gatesObj = (lh.gates && typeof lh.gates === "object")
    ? lh.gates
    : (lh.safety_gates && typeof lh.safety_gates === "object")
      ? lh.safety_gates
      : {};
  const caps = lh.capabilities && typeof lh.capabilities === "object" ? lh.capabilities : {};

  const unavailableLabel = t("statusUnavailable", lang);

  const prodExecRaw = gatesObj.production_execution_enabled
    ?? lh.production_execution_enabled
    ?? gatesObj.local_engineering_execution
    ?? gatesObj.engineering_production_execution
    ?? gatesObj.real_execution
    ?? caps.engineering_execution;
  const prodExecKnown = hasHealth && prodExecRaw !== undefined;
  const prodExecEnabled = prodExecRaw === true || prodExecRaw?.enabled === true || prodExecRaw?.active === true;

  const extDelRaw = gatesObj.external_delegation_enabled
    ?? lh.external_delegation_enabled
    ?? gatesObj.external_delegation
    ?? caps.external_delegation;
  const extDelKnown = hasHealth && extDelRaw !== undefined;
  const extDelEnabled = extDelRaw === true || extDelRaw?.enabled === true || extDelRaw?.active === true;

  const ghWriteRaw = gatesObj.github_write_enabled
    ?? lh.github_write_enabled
    ?? gatesObj.github_writes
    ?? gatesObj.github_delivery
    ?? caps.github_writes;
  const ghWriteKnown = hasHealth && ghWriteRaw !== undefined;
  const ghWriteEnabled = ghWriteRaw === true || ghWriteRaw?.enabled === true || ghWriteRaw?.active === true;

  const voiceAuthRaw = gatesObj.voice_action_authorization_enabled
    ?? lh.voice_action_authorization_enabled
    ?? gatesObj.voice_action_authorization
    ?? gatesObj.voice_approvals;
  const voiceAuthEnabled = voiceAuthRaw === true || voiceAuthRaw?.enabled === true;

  return [
    {
      id: "engineering_exec",
      label: L(lang, "Local Engineering Production Execution", "التنفيذ الفعلي للهندسة المحلية"),
      status: !hasHealth ? "unavailable" : (prodExecEnabled ? "active" : "gated"),
      badge: !hasHealth
        ? unavailableLabel
        : prodExecEnabled
          ? L(lang, "Active", "نشط")
          : prodExecKnown
            ? L(lang, "Gated (HTTP 423)", "مقيّد (HTTP 423)")
            : L(lang, "Gated (HTTP 423)", "مقيّد (HTTP 423)"),
      detail: !hasHealth
        ? L(
          lang,
          "Connect to the local Jarvis service to check live execution gate status.",
          "اتصل بخدمة جارفيس المحلية للتحقق من حالة بوابة التنفيذ الحية.",
        )
        : L(
          lang,
          "Planning and read-only inspection remain available; real host execution is locked pending review.",
          "التخطيط والفحص للقراءة فقط متاحان؛ التنفيذ الفعلي مقيّد بانتظار المراجعة الأمنية.",
        ),
    },
    {
      id: "external_delegation",
      label: L(lang, "External Delegation", "التفويض الخارجي"),
      status: !hasHealth ? "unavailable" : (extDelEnabled ? "active" : "gated"),
      badge: !hasHealth
        ? unavailableLabel
        : extDelEnabled
          ? L(lang, "Active", "نشط")
          : extDelKnown
            ? L(lang, "Gated", "مقيّد")
            : L(lang, "Gated", "مقيّد"),
      detail: L(
        lang,
        "No external model/provider calls run without explicit human approval and disclosure review.",
        "لا تُنفّذ أي استدعاءات خارجية دون موافقة بشرية صريحة ومراجعة الإفصاح.",
      ),
    },
    {
      id: "github_writes",
      label: L(lang, "GitHub Writes", "الكتابة على GitHub"),
      status: !hasHealth ? "unavailable" : (ghWriteEnabled ? "active" : "gated"),
      badge: !hasHealth
        ? unavailableLabel
        : ghWriteEnabled
          ? L(lang, "Active", "نشط")
          : ghWriteKnown
            ? L(lang, "Gated", "مقيّد")
            : L(lang, "Gated", "مقيّد"),
      detail: L(
        lang,
        "Repository status and linked repos are read-only; branch/PR writes require gated authorization.",
        "حالة المستودعات للقراءة فقط؛ الكتابة والطلبات تتطلب تفويضًا مقيّدًا.",
      ),
    },
    {
      id: "voice_approvals",
      label: L(lang, "Voice Action Authorization", "تفويض الإجراءات بالصوت"),
      status: voiceAuthEnabled ? "warning" : "disabled",
      badge: voiceAuthEnabled
        ? L(lang, "Check policy", "تحقق من السياسة")
        : L(lang, "Disabled (Click-only)", "معطّل (نقر فقط)"),
      detail: t("voiceGuardNotice", lang),
    },
  ];
}

export function renderScopePathsBox(scope, lang = "en") {
  const grid = el("div", "scope-grid");
  const buckets = [
    { cls: "ro", label: t("scopeReadOnly", lang), paths: Array.isArray(scope?.read_only_context_paths) ? scope.read_only_context_paths : [] },
    { cls: "rw", label: t("scopeWritable", lang), paths: Array.isArray(scope?.writable_paths) ? scope.writable_paths : [] },
    { cls: "new", label: t("scopeCreatable", lang), paths: Array.isArray(scope?.creatable_paths) ? scope.creatable_paths : [] },
  ];
  for (const bucket of buckets) {
    const box = el("div", `scope-bucket ${bucket.cls}`);
    box.append(el("h4", null, bucket.label));
    if (!bucket.paths.length) {
      box.append(el("p", "muted small-copy", t("scopeEmpty", lang)));
    } else {
      const ul = el("ul", "path-list");
      for (const p of bucket.paths) {
        const li = el("li", null, sanitizeText(p, 512));
        li.dir = "ltr";
        ul.append(li);
      }
      box.append(ul);
    }
    grid.append(box);
  }
  return grid;
}

export function renderDiffViewer(viewer, artifacts, lang = "en") {
  if (!viewer) return;
  viewer.replaceChildren();
  if (!Array.isArray(artifacts) || !artifacts.length) {
    viewer.hidden = true;
    return;
  }
  viewer.hidden = false;
  for (const artifact of artifacts) {
    const meta = [
      sanitizeText(artifact.path || artifact.name || "artifact", 260),
      artifact.sha256 ? `SHA-256 ${sanitizeText(artifact.sha256, 64)}` : "",
    ].filter(Boolean).join(" · ");
    viewer.append(el("div", "diff-line meta", meta));
    const lines = parseUnifiedDiffLines(decodeArtifactText(artifact));
    if (!lines.length) {
      viewer.append(el("div", "diff-line ctx", L(lang, "(empty diff)", "(فرق فارغ)")));
      continue;
    }
    for (const line of lines) {
      viewer.append(el("div", `diff-line ${line.kind}`, line.text));
    }
  }
}

/**
 * Build an explicit click-only approval card for workflow_step, engineering_job,
 * or memory_candidate items. Voice can NEVER trigger approval handlers.
 */
export function buildApprovalCardElement(card, state, actions = {}) {
  const lang = state?.language || "en";
  const wrap = el("article", "record-card is-approval");
  const header = el("div", "card-header");
  const headingText = `${t("approvalCardTitle", lang)}: ${sanitizeText(card.stepKey || card.goal || card.kind, 120)}`;
  const title = el("h3", "card-title", headingText);
  title.dir = "auto";
  header.append(title, makeBadge(card.kind, "awaiting_approval"));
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
    card.scope.read_only_context_paths?.length
    || card.scope.writable_paths?.length
    || card.scope.creatable_paths?.length
  )) {
    wrap.append(renderScopePathsBox(card.scope, lang));
  }

  if (card.sha256) {
    const digest = el("p", "digest-line", `${t("approvalDigestLabel", lang)}: ${sanitizeText(card.sha256, 64)}`);
    digest.dir = "ltr";
    wrap.append(digest);
  }

  wrap.append(el("p", "warning-banner small-copy", t("approvalClickOnly", lang)));

  const btnRow = el("div", "card-actions");
  if (card.kind === "workflow_step") {
    const approveBtn = el("button", "action-btn small-btn", t("approveExact", lang));
    approveBtn.type = "button";
    approveBtn.addEventListener("click", async () => {
      const wf = (state?.data?.workflows || []).find((w) => w.id === card.workflowId);
      const step = wf?.steps?.find((s) => s.id === card.stepId);
      if (!wf || !step || !actions.onApproveWorkflowStep) return;
      approveBtn.disabled = true;
      try {
        await actions.onApproveWorkflowStep(wf, step);
      } finally {
        if (approveBtn.isConnected) approveBtn.disabled = false;
      }
    });
    const cancelBtn = el("button", "action-btn danger-btn small-btn", t("cancelRun", lang));
    cancelBtn.type = "button";
    cancelBtn.addEventListener("click", async () => {
      if (!actions.onWorkflowAction) return;
      cancelBtn.disabled = true;
      try {
        await actions.onWorkflowAction(card.workflowId, "cancel");
      } finally {
        if (cancelBtn.isConnected) cancelBtn.disabled = false;
      }
    });
    btnRow.append(approveBtn, cancelBtn);
  } else if (card.kind === "engineering_job") {
    const authBtn = el("button", "action-btn small-btn", L(lang, "Authorize exact plan", "اعتماد الخطة المحددة"));
    authBtn.type = "button";
    authBtn.addEventListener("click", async () => {
      const job = (state?.data?.engineeringJobs || []).find((j) => j.id === card.jobId);
      if (!job || !actions.onAuthorizeEngineeringJob) return;
      authBtn.disabled = true;
      try {
        await actions.onAuthorizeEngineeringJob(job);
      } finally {
        if (authBtn.isConnected) authBtn.disabled = false;
      }
    });
    const cancelBtn = el("button", "action-btn danger-btn small-btn", t("cancelRun", lang));
    cancelBtn.type = "button";
    cancelBtn.addEventListener("click", async () => {
      if (!actions.onCancelEngineeringJob) return;
      cancelBtn.disabled = true;
      try {
        await actions.onCancelEngineeringJob(card.jobId);
      } finally {
        if (cancelBtn.isConnected) cancelBtn.disabled = false;
      }
    });
    btnRow.append(authBtn, cancelBtn);
  } else if (card.kind === "memory_candidate") {
    const cand = (state?.data?.memoryCandidates || []).find((c) => c && c.id === card.candidateId) || null;
    const approveBtn = el("button", "action-btn small-btn", t("approveMemory", lang));
    approveBtn.type = "button";
    const rejectBtn = el("button", "action-btn danger-btn small-btn", t("rejectMemory", lang));
    rejectBtn.type = "button";

    const runDecision = async (decision, btn) => {
      if (!cand || !actions.onDecideMemoryCandidate) return;
      const built = buildMemoryCandidateDecisionPayload(cand, decision, {
        triggerSource: "ui_click",
        confirmed: true,
        workspaceId: cand.workspace_id || state?.scope?.workspaceId || "",
        revision: cand.revision,
        content_sha256: cand.content_sha256,
        evidence_sha256: cand.evidence_sha256,
      });
      if (!built.ok) {
        if (actions.onError) actions.onError(built.error);
        return;
      }
      btn.disabled = true;
      try {
        await actions.onDecideMemoryCandidate(cand, decision, built.body);
      } finally {
        if (btn.isConnected) btn.disabled = false;
      }
    };

    if (!cand) {
      approveBtn.disabled = true;
      rejectBtn.disabled = true;
    } else {
      approveBtn.addEventListener("click", () => runDecision("approve", approveBtn));
      rejectBtn.addEventListener("click", () => runDecision("reject", rejectBtn));
    }
    btnRow.append(approveBtn, rejectBtn);
  }

  if (btnRow.childNodes.length) wrap.append(btnRow);
  return wrap;
}

// ---- 1. Conversations View ----
export function renderConversationsView(state, dom, actions = {}) {
  const lang = state?.language || "en";
  const chatLog = dom.chatLog;
  const legacyLog = dom.legacyConversationLog;
  if (legacyLog) legacyLog.replaceChildren();

  if (chatLog) {
    chatLog.replaceChildren();
    const messages = Array.isArray(state?.messages) ? state.messages : [];
    if (!messages.length) {
      const starterPrompts = lang === "ar"
        ? [
          "لخّص ما في مساحة العمل هذه",
          "ما المشاريع والمستودعات المرتبطة؟",
          "اقترح خطة لمراجعة جودة الكود",
        ]
        : [
          "Summarize what is in this workspace",
          "Which projects and repositories are connected?",
          "Help me plan a code quality review",
        ];
      chatLog.append(buildEmptyGuide({
        title: t("emptyConversationsTitle", lang),
        body: t("emptyConversationsHint", lang),
        prompts: starterPrompts,
        onPrompt: (promptText) => actions.onStartPrompt?.(promptText),
        ctaLabel: t("mode_workflow", lang),
        onCta: actions.onStartWorkflowMode,
      }));
    } else {
      for (const msg of messages) {
        const role = msg?.role === "user" ? "user" : "assistant";
        const isThinking = Boolean(msg?.thinking);
        const isError = Boolean(msg?.error);
        const cardClasses = [
          "msg-card",
          role,
          isThinking ? "is-thinking" : "",
          isError ? "is-error" : "",
        ].filter(Boolean).join(" ");
        const card = el("article", cardClasses);

        const header = el("div", "card-header");
        const roleLabel = isThinking
          ? t("thinkingReply", lang)
          : isError
            ? L(lang, "Couldn't complete request", "تعذّر إكمال الطلب")
            : role === "user" ? L(lang, "You", "أنت") : L(lang, "Jarvis", "جارفس");
        header.append(el("span", "msg-role", roleLabel));

        const badges = el("div", "header-actions");
        if (msg?.voice_mode || msg?.voiceMode) {
          badges.append(makeBadge(L(lang, "Voice", "صوت"), "ready"));
        }
        if (msg?.abstained) {
          badges.append(makeBadge(L(lang, "Abstained", "امتنع لغياب الدليل"), "pending"));
        }
        const intentObj = msg?.intent_proposal || msg?.intent;
        if (intentObj) {
          const intentText = typeof intentObj === "string"
            ? intentObj
            : firstString(intentObj.intent, intentObj.kind, intentObj.name, intentObj.label);
          if (intentText && intentText !== "conversation") {
            badges.append(makeBadge(formatStatusLabel(intentText, lang), "ready"));
          }
        }
        if (badges.childNodes.length) header.append(badges);
        card.append(header);

        if (!isThinking) {
          const body = el("p", "msg-body", sanitizeText(msg?.text || "", 8000));
          body.dir = "auto";
          card.append(body);
        }

        // Citations badges & excerpts (supports relative_path / excerpt)
        const citations = Array.isArray(msg?.citations) ? msg.citations : [];
        if (citations.length) {
          const citSection = el("div", "card-list compact-list");
          const citBadges = el("div", "header-actions");
          citBadges.append(el("small", "muted", L(lang, "Sources:", "المصادر:")));
          for (const cit of citations.slice(0, 12)) {
            const label = typeof cit === "string"
              ? cit
              : firstString(cit?.label, cit?.relative_path, cit?.title, cit?.source, cit?.path, cit?.id, "source");
            citBadges.append(makeBadge(label, "approved"));
          }
          citSection.append(citBadges);
          const detailedCitations = citations.filter(
            (cit) => cit && typeof cit === "object" && (cit.relative_path || cit.excerpt),
          );
          if (detailedCitations.length) {
            for (const cit of detailedCitations.slice(0, 8)) {
              const row = el("div", "kv-item");
              const titleText = [cit.label, cit.relative_path || cit.source || cit.path].filter(Boolean).join(" · ");
              if (titleText) {
                const sm = el("small", null, sanitizeText(titleText, 220));
                sm.dir = "ltr";
                row.append(sm);
              }
              if (cit.excerpt) {
                const ex = el("p", "small-copy muted", sanitizeText(cit.excerpt, 600));
                ex.dir = "auto";
                row.append(ex);
              }
              citSection.append(row);
            }
          }
          card.append(citSection);
        }

        // Expandable evidence cards (textContent only)
        const evidence = Array.isArray(msg?.evidence)
          ? msg.evidence
          : Array.isArray(msg?.evidence_items)
            ? msg.evidence_items
            : [];
        if (evidence.length) {
          const details = el("details", "galaxy-panel");
          const sum = el("summary", null, L(lang, `Evidence (${evidence.length})`, `الأدلة (${evidence.length})`));
          details.append(sum);
          const evList = el("div", "card-list compact-list");
          for (const item of evidence.slice(0, 12)) {
            const evCard = el("div", "kv-item");
            const evTitle = firstString(item?.relative_path, item?.source, item?.title, item?.path, item?.document_id, L(lang, "Evidence", "دليل"));
            const evText = sanitizeText(firstString(item?.excerpt, item?.snippet, item?.text, item?.content), 1200);
            evCard.append(el("small", null, sanitizeText(evTitle, 160)));
            const p = el("p", "small-copy", evText);
            p.dir = "auto";
            evCard.append(p);
            evList.append(evCard);
          }
          details.append(evList);
          card.append(details);
        }

        // Tool summary card (supports tool, tool_proposal, tool_calls)
        const toolInfo = msg?.tool_proposal || msg?.tool || (Array.isArray(msg?.tool_calls) && msg.tool_calls.length ? msg.tool_calls[0] : null);
        if (toolInfo && typeof toolInfo === "object") {
          const toolName = firstString(toolInfo.tool, toolInfo.name, toolInfo.kind);
          const toolStatus = firstString(toolInfo.status, toolInfo.state);
          const toolClarif = firstString(toolInfo.clarification, toolInfo.summary);
          if (toolName || toolClarif || (toolStatus && toolStatus !== "cancelled")) {
            const toolCard = el("div", "record-card");
            const tHead = el("div", "card-header");
            tHead.append(
              el("strong", "small-copy", `${L(lang, "Tool", "أداة")}: ${sanitizeText(toolName || toolInfo.intent || "tool", 80)}`),
              makeBadge(formatStatusLabel(toolStatus || "read_only", lang), toolStatus || "read_only"),
            );
            toolCard.append(tHead);
            if (toolClarif) {
              const tp = el("p", "small-copy muted", sanitizeText(toolClarif, 400));
              tp.dir = "auto";
              toolCard.append(tp);
            }
            card.append(toolCard);
          }
        }

        // Action preview card (informational only; never auto-executes)
        if (msg?.action_preview && typeof msg.action_preview === "object") {
          const prev = msg.action_preview;
          const prevCard = el("div", "record-card is-approval");
          const pHead = el("div", "card-header");
          pHead.append(
            el("strong", "small-copy", L(lang, "Action preview", "معاينة إجراء")),
            makeBadge(firstString(prev.kind, prev.operation, "preview"), "pending"),
          );
          prevCard.append(pHead);
          const desc = firstString(prev.summary, prev.description, prev.label, prev.goal);
          if (desc) {
            const dp = el("p", "small-copy muted", sanitizeText(desc, 400));
            dp.dir = "auto";
            prevCard.append(dp);
          }
          prevCard.append(el("p", "warning-banner small-copy", t("approvalClickOnly", lang)));
          card.append(prevCard);
        }

        // Inline workflow card + awaiting_approval step card
        if (msg?.workflow && typeof msg.workflow === "object") {
          const pendingStep = findPendingWorkflowStep(msg.workflow);
          if (pendingStep) {
            const model = buildApprovalCardModel(msg.workflow, pendingStep);
            if (model) card.append(buildApprovalCardElement(model, state, actions));
          } else {
            const wfMini = el("div", "kv-item");
            wfMini.append(
              el("small", null, L(lang, "Workflow", "سير عمل")),
              el("span", "small-copy", `${sanitizeText(msg.workflow.goal || "", 120)} · ${formatStatusLabel(msg.workflow.state || "", lang)}`),
            );
            card.append(wfMini);
          }
        }

        // Turn actions (Replay TTS, Save as Memory Candidate)
        const turnActions = el("div", "card-actions");
        if (!isThinking && !isError && role === "assistant" && msg?.text && actions.onReplayTts) {
          const replayBtn = el("button", "btn-pill-sm", t("playReply", lang));
          replayBtn.type = "button";
          replayBtn.addEventListener("click", () => {
            actions.onReplayTts(msg.text, msg.language);
          });
          turnActions.append(replayBtn);
        }
        if (!isThinking && !isError && msg?.candidate_creation_allowed && msg?.evidence_request_id && actions.onCreateCandidateFromEvidence) {
          const saveCandBtn = el("button", "action-btn small-btn", L(lang, "Save as Memory Candidate", "حفظ كمقترح ذاكرة"));
          saveCandBtn.type = "button";
          saveCandBtn.addEventListener("click", async () => {
            saveCandBtn.disabled = true;
            try {
              await actions.onCreateCandidateFromEvidence(msg);
            } finally {
              if (saveCandBtn.isConnected) saveCandBtn.disabled = false;
            }
          });
          turnActions.append(saveCandBtn);
        }
        if (turnActions.childNodes.length) card.append(turnActions);
        chatLog.append(card);
      }
    }
  }

  // Conversation memory summary
  const summaryHost = dom.conversationMemorySummary;
  const convMem = state?.data?.conversationMemory || { settings: null, conversations: [] };
  if (summaryHost) {
    summaryHost.replaceChildren();
    const settings = convMem.settings;
    const conversations = Array.isArray(convMem.conversations) ? convMem.conversations : [];
    if (settings || conversations.length) {
      if (settings) {
        const enabled = settings.enabled !== false && settings.persistence_paused !== true;
        summaryHost.append(
          kvItem(
            t("conversationMemoryHeading", lang),
            enabled ? t("persistenceEnabled", lang) : t("persistenceDisabled", lang),
          ),
        );
        if (settings.retention_days !== undefined && settings.retention_days !== null) {
          summaryHost.append(kvItem(t("retentionDays", lang), String(settings.retention_days), "ltr"));
        }
      }
      summaryHost.append(kvItem(t("savedConversations", lang), String(conversations.length), "ltr"));
    }
  }

  // Conversation history list
  const histList = dom.conversationHistoryList;
  if (histList) {
    histList.replaceChildren();
    const conversations = Array.isArray(convMem.conversations) ? convMem.conversations : [];
    if (!conversations.length) {
      histList.append(el("p", "muted small-copy", t("noSavedConversations", lang)));
    } else {
      for (const conv of conversations) {
        if (!conv || !conv.id) continue;
        const card = el("article", "record-card");
        const title = el("h3", "card-title", sanitizeText(firstString(conv.title, conv.preview, L(lang, "Conversation", "محادثة")), 120));
        title.dir = "auto";
        card.append(title);
        const ts = firstString(conv.updated_at, conv.created_at);
        if (ts) card.append(el("small", "muted", sanitizeText(ts, 48)));
        const btns = el("div", "card-actions");
        if (actions.onOpenConversation) {
          const openBtn = el("button", "quiet-btn small-btn", t("open", lang));
          openBtn.type = "button";
          openBtn.addEventListener("click", () => actions.onOpenConversation(conv.id));
          btns.append(openBtn);
        }
        if (actions.onDeleteConversation) {
          const delBtn = el("button", "action-btn danger-btn small-btn", t("delete", lang));
          delBtn.type = "button";
          delBtn.addEventListener("click", async () => {
            delBtn.disabled = true;
            try {
              await actions.onDeleteConversation(conv.id);
            } finally {
              if (delBtn.isConnected) delBtn.disabled = false;
            }
          });
          btns.append(delBtn);
        }
        if (btns.childNodes.length) card.append(btns);
        histList.append(card);
      }
    }
  }
}

// ---- 2. Projects View ----
export function renderProjectsView(state, dom, actions = {}) {
  const lang = state?.language || "en";
  const projects = Array.isArray(state?.data?.projects) ? state.data.projects : [];
  const selectedProjId = state?.data?.selectedProjectDetail?.id || state?.data?.selectedProjectDetail?.project?.id || null;

  if (dom.projectsList) {
    dom.projectsList.replaceChildren();
    if (!projects.length) {
      dom.projectsList.append(buildEmptyGuide({
        title: t("emptyProjectsTitle", lang),
        body: t("emptyProjectsHint", lang),
        ctaLabel: L(lang, "Create your first project", "أنشئ مشروعك الأول"),
        onCta: actions.onOpenCreateProject,
      }));
    } else {
      for (const proj of projects) {
        const isSel = selectedProjId && proj.id === selectedProjId;
        const card = el("article", `record-card${isSel ? " is-selected" : ""}`);
        const header = el("div", "card-header");
        const title = el("h3", "card-title", sanitizeText(firstString(proj.name, proj.title, proj.id), 140));
        title.dir = "auto";
        header.append(title, makeBadge(firstString(proj.status, "active"), firstString(proj.status, "ready")));
        card.append(header);
        if (proj.description) {
          const desc = el("p", "small-copy muted", sanitizeText(proj.description, 260));
          desc.dir = "auto";
          card.append(desc);
        }
        const btns = el("div", "card-actions");
        const focusBtn = el("button", "quiet-btn small-btn", t("focusNode", lang));
        focusBtn.type = "button";
        focusBtn.addEventListener("click", () => actions.onFocusProject?.(proj.id));
        const inspectBtn = el("button", "action-btn small-btn", t("viewDetails", lang));
        inspectBtn.type = "button";
        inspectBtn.addEventListener("click", () => actions.onInspectProject?.(proj.id));
        btns.append(focusBtn, inspectBtn);
        card.append(btns);
        dom.projectsList.append(card);
      }
    }
  }

  // Project detail panel
  if (dom.projectDetailPanel) {
    const panel = dom.projectDetailPanel;
    const detail = state?.data?.selectedProjectDetail;
    panel.replaceChildren();
    if (!detail) {
      panel.hidden = true;
    } else {
      panel.hidden = false;
      const proj = detail.project && typeof detail.project === "object" ? detail.project : detail;
      const header = el("div", "card-header");
      const title = el("h2", "card-title", sanitizeText(firstString(proj.name, proj.title, L(lang, "Project details", "تفاصيل المشروع")), 160));
      title.dir = "auto";
      const closeBtn = el("button", "quiet-btn icon-only", "×");
      closeBtn.type = "button";
      closeBtn.setAttribute("aria-label", t("close", lang));
      closeBtn.addEventListener("click", () => actions.onCloseProjectDetail?.());
      header.append(title, closeBtn);
      panel.append(header);

      if (proj.status) panel.append(makeBadge(proj.status, proj.status));
      if (proj.description) {
        const desc = el("p", "small-copy", sanitizeText(proj.description, 800));
        desc.dir = "auto";
        panel.append(desc);
      }

      const appendStringList = (heading, items) => {
        if (!Array.isArray(items) || !items.length) return;
        panel.append(el("h3", "section-heading", heading));
        const ul = el("ul", "path-list");
        for (const item of items.slice(0, 20)) {
          const text = typeof item === "string"
            ? item
            : firstString(item?.title, item?.summary, item?.content, item?.name, item?.goal, item?.description);
          if (!text) continue;
          const li = el("li", "small-copy", sanitizeText(text, 280));
          li.dir = "auto";
          ul.append(li);
        }
        panel.append(ul);
      };

      appendStringList(L(lang, "Requirements", "المتطلبات"), detail.requirements || proj.requirements);
      appendStringList(L(lang, "Decisions", "القرارات"), detail.decisions || proj.decisions);
      appendStringList(L(lang, "Milestones", "المراحل"), detail.milestones || proj.milestones);
      appendStringList(tx("tasksHeading", lang, "Tasks", "المهام"), detail.tasks);

      const memories = Array.isArray(detail.memories) ? detail.memories : [];
      panel.append(el("h3", "section-heading", t("projectMemories", lang)));
      if (!memories.length) {
        panel.append(el("p", "muted small-copy", t("scopeEmpty", lang)));
      } else {
        for (const mem of memories.slice(0, 20)) {
          const row = el("div", "kv-item");
          const mp = el("p", "small-copy", sanitizeText(firstString(mem?.content, mem?.text, mem?.summary), 360));
          mp.dir = "auto";
          row.append(mp);
          if (mem?.id && actions.onDeleteProjectMemory) {
            const delBtn = el("button", "quiet-btn small-btn", t("delete", lang));
            delBtn.type = "button";
            delBtn.addEventListener("click", () => actions.onDeleteProjectMemory(proj.id, mem.id));
            row.append(delBtn);
          }
          panel.append(row);
        }
      }

      // Pending plan approval button (strictly click-only with 64-hex SHA-256 + expected_plan_revision)
      const pendingPlan = detail.pending_plan || proj.pending_plan || null;
      const planSha = firstString(
        pendingPlan?.plan_sha256,
        pendingPlan?.sha256,
        detail.expected_plan_sha256,
        proj.pending_plan_sha256,
      );
      const rawPlanRev = pendingPlan?.revision
        ?? pendingPlan?.plan_revision
        ?? detail.expected_plan_revision
        ?? proj.plan_revision;
      const planRev = rawPlanRev !== undefined && rawPlanRev !== null && rawPlanRev !== ""
        ? Number(rawPlanRev)
        : NaN;
      if (planSha && SHA256_HEX_RE.test(planSha) && actions.onApproveProjectPlan) {
        panel.append(el("p", "warning-banner small-copy", t("approvalClickOnly", lang)));
        const digest = el("p", "digest-line", `${t("approvalDigestLabel", lang)}: ${planSha}`);
        digest.dir = "ltr";
        panel.append(digest);
        const appBtn = el("button", "action-btn small-btn", t("approvePlan", lang));
        appBtn.type = "button";
        appBtn.addEventListener("click", async () => {
          appBtn.disabled = true;
          try {
            await actions.onApproveProjectPlan(proj.id, planSha, planRev);
          } finally {
            if (appBtn.isConnected) appBtn.disabled = false;
          }
        });
        panel.append(appBtn);
      }
    }
  }

  // Tasks permission note (403 manage_permission_required)
  const denied403 = Boolean(state?.data?.permissions?.tasksDenied403);
  if (dom.tasksPermissionNote) {
    dom.tasksPermissionNote.hidden = !denied403;
    dom.tasksPermissionNote.textContent = denied403
      ? `${t("tasksAccessDenied", lang)} (HTTP 403 · manage_permission_required)`
      : "";
  }

  // Tasks list using real backend fields
  if (dom.tasksList) {
    dom.tasksList.replaceChildren();
    const tasks = Array.isArray(state?.data?.tasks) ? state.data.tasks : [];
    if (denied403) {
      dom.tasksList.append(el("p", "muted small-copy", t("tasksAccessDenied", lang)));
    } else if (!tasks.length) {
      dom.tasksList.append(el("p", "muted", t("noTasksYet", lang)));
    } else {
      for (const task of tasks) {
        const card = el("article", "record-card");
        const header = el("div", "card-header");
        const titleText = firstString(task.goal, task.title, task.goal_preview, task.objective, L(lang, "Task", "مهمة"));
        const title = el("h3", "card-title", sanitizeText(titleText, 180));
        title.dir = "auto";
        const statusText = firstString(task.display_status, task.state, task.status, "open");
        const badges = el("div", "header-actions");
        if (task.is_simulated) badges.append(makeBadge(t("statusSimulated", lang), "pending"));
        if (task.has_pending_approval) badges.append(makeBadge(t("statusAwaitingApproval", lang), "awaiting_approval"));
        badges.append(makeBadge(statusText, statusText));
        header.append(title, badges);
        card.append(header);

        const btns = el("div", "card-actions");
        const inspectBtn = el("button", "quiet-btn small-btn", t("viewDetails", lang));
        inspectBtn.type = "button";
        inspectBtn.addEventListener("click", () => actions.onInspectTask?.(task.id));
        btns.append(inspectBtn);
        card.append(btns);
        dom.tasksList.append(card);
      }
    }
  }

  // Task detail panel (plans & events timeline)
  if (dom.taskDetailPanel) {
    const panel = dom.taskDetailPanel;
    const detail = state?.data?.selectedTaskDetail;
    panel.replaceChildren();
    if (!detail) {
      panel.hidden = true;
    } else {
      panel.hidden = false;
      const task = detail.task && typeof detail.task === "object" ? detail.task : detail;
      const header = el("div", "card-header");
      const title = el("h2", "card-title", sanitizeText(firstString(task.goal, task.title, t("taskDetails", lang)), 160));
      title.dir = "auto";
      const closeBtn = el("button", "quiet-btn icon-only", "×");
      closeBtn.type = "button";
      closeBtn.setAttribute("aria-label", t("close", lang));
      closeBtn.addEventListener("click", () => actions.onCloseTaskDetail?.());
      header.append(title, closeBtn);
      panel.append(header);

      const plans = Array.isArray(detail.plans) ? detail.plans : [];
      panel.append(el("h3", "section-heading", t("taskPlans", lang)));
      if (!plans.length) {
        panel.append(el("p", "muted small-copy", t("scopeEmpty", lang)));
      } else {
        for (const plan of plans.slice(0, 15)) {
          const item = el("div", "kv-item");
          item.append(el("small", null, sanitizeText(`rev ${plan.revision ?? "?"} · ${firstString(plan.state, plan.status, "plan")}`, 80)));
          const p = el("p", "small-copy", sanitizeText(firstString(plan.summary, plan.goal, plan.description), 400));
          p.dir = "auto";
          item.append(p);
          panel.append(item);
        }
      }

      const events = Array.isArray(detail.events) ? detail.events : [];
      panel.append(el("h3", "section-heading", t("taskEvents", lang)));
      if (!events.length) {
        panel.append(el("p", "muted small-copy", t("scopeEmpty", lang)));
      } else {
        for (const ev of events.slice(0, 30)) {
          const item = el("div", "kv-item");
          item.append(
            el("small", null, sanitizeText(firstString(ev.event_type, ev.type, ev.kind, "event"), 80)),
            el("span", "small-copy", sanitizeText(firstString(ev.summary, ev.message, ev.detail, ev.created_at), 240)),
          );
          panel.append(item);
        }
      }
    }
  }
}

// ---- 3. Automations View ----
export function renderAutomationsView(state, dom, actions = {}) {
  const lang = state?.language || "en";
  const gates = extractSafetyGates(state?.data?.lifecycleHealth, lang);

  if (dom.automationsGatesBanner) {
    dom.automationsGatesBanner.replaceChildren();
    dom.automationsGatesBanner.hidden = false;
    const title = el("strong", "small-copy", L(lang, "Active execution safety gates", "بوابات أمان التنفيذ النشطة"));
    dom.automationsGatesBanner.append(title);
    for (const gate of gates) {
      dom.automationsGatesBanner.append(
        el("span", "small-copy", `• ${gate.label}: ${gate.badge}`),
      );
    }
  }

  // Workflows list
  if (dom.workflowsList) {
    dom.workflowsList.replaceChildren();
    const workflows = Array.isArray(state?.data?.workflows) ? state.data.workflows : [];
    if (!workflows.length) {
      dom.workflowsList.append(buildEmptyGuide({
        title: t("emptyAutomationsTitle", lang),
        body: t("emptyAutomationsHint", lang),
        ctaLabel: L(lang, "Plan a workflow", "خطّط سير عمل"),
        onCta: actions.onStartWorkflowMode,
      }));
    } else {
      for (const wf of workflows) {
        const card = el("article", "record-card");
        const header = el("div", "card-header");
        const title = el("h3", "card-title", sanitizeText(firstString(wf.goal, L(lang, "Workflow", "سير عمل")), 200));
        title.dir = "auto";
        header.append(title, makeBadge(firstString(wf.state, "pending"), firstString(wf.state, "pending")));
        card.append(header);

        // Progress bar (completed / total steps)
        const steps = Array.isArray(wf.steps) ? wf.steps : [];
        if (steps.length) {
          const completed = steps.filter((s) => s && (s.state === "completed" || s.state === "succeeded")).length;
          const progWrap = el("div", "kv-item");
          progWrap.append(el("small", null, L(lang, `Progress: ${completed} / ${steps.length} steps`, `التقدم: ${completed} / ${steps.length} خطوات`)));
          const bar = el("progress");
          bar.max = steps.length;
          bar.value = completed;
          bar.setAttribute("aria-label", L(lang, "Workflow step progress", "تقدم خطوات سير العمل"));
          progWrap.append(bar);
          card.append(progWrap);
        }

        // Inline approval card for awaiting_approval step
        const pendingStep = findPendingWorkflowStep(wf);
        if (pendingStep) {
          const model = buildApprovalCardModel(wf, pendingStep);
          if (model) card.append(buildApprovalCardElement(model, state, actions));
        }

        // Step rows & scoped path boxes
        for (const step of steps) {
          if (!step) continue;
          const stepRow = el("div", "kv-item");
          const sHead = el("div", "card-header");
          sHead.append(
            el("small", null, `${sanitizeText(firstString(step.step_key, step.id, "step"), 64)} · ${sanitizeText(firstString(step.step_kind, "step"), 64)}`),
            makeBadge(firstString(step.state, "pending"), firstString(step.state, "pending")),
          );
          stepRow.append(sHead);
          const scope = extractEngineeringPlanScope(step);
          if (scope.read_only_context_paths.length || scope.writable_paths.length || scope.creatable_paths.length) {
            stepRow.append(renderScopePathsBox(scope, lang));
          }
          card.append(stepRow);
        }

        // Actions
        const btns = el("div", "card-actions");
        if (canCancelRun(wf) && actions.onWorkflowAction) {
          if (wf.state === "paused") {
            const resumeBtn = el("button", "quiet-btn small-btn", t("resumeRun", lang));
            resumeBtn.type = "button";
            resumeBtn.addEventListener("click", () => actions.onWorkflowAction(wf.id, "resume"));
            btns.append(resumeBtn);
          } else if (wf.state === "running") {
            const pauseBtn = el("button", "quiet-btn small-btn", t("pauseRun", lang));
            pauseBtn.type = "button";
            pauseBtn.addEventListener("click", () => actions.onWorkflowAction(wf.id, "pause"));
            btns.append(pauseBtn);
          }
          if (wf.state === "running" || wf.state === "pending" || wf.state === "planned" || wf.state === "ready") {
            const advBtn = el("button", "action-btn small-btn", t("advanceRun", lang));
            advBtn.type = "button";
            advBtn.addEventListener("click", () => actions.onWorkflowAction(wf.id, "advance"));
            btns.append(advBtn);
          }
          const cancelBtn = el("button", "action-btn danger-btn small-btn", t("cancelRun", lang));
          cancelBtn.type = "button";
          cancelBtn.addEventListener("click", () => actions.onWorkflowAction(wf.id, "cancel"));
          btns.append(cancelBtn);
        }
        if (actions.onInspectWorkflow) {
          const inspBtn = el("button", "quiet-btn small-btn", L(lang, "Inspect timeline", "فحص السجل الزمني"));
          inspBtn.type = "button";
          inspBtn.addEventListener("click", () => actions.onInspectWorkflow(wf.id));
          btns.append(inspBtn);
        }
        if (btns.childNodes.length) card.append(btns);
        dom.workflowsList.append(card);
      }
    }
  }

  // Workflow detail panel (events timeline)
  if (dom.workflowDetailPanel) {
    const panel = dom.workflowDetailPanel;
    const detail = state?.data?.selectedWorkflowDetail;
    panel.replaceChildren();
    if (!detail) {
      panel.hidden = true;
    } else {
      panel.hidden = false;
      const wf = detail.workflow && typeof detail.workflow === "object" ? detail.workflow : detail;
      const header = el("div", "card-header");
      const title = el("h2", "card-title", sanitizeText(firstString(wf.goal, L(lang, "Workflow timeline", "سجل سير العمل")), 160));
      title.dir = "auto";
      const closeBtn = el("button", "quiet-btn icon-only", "×");
      closeBtn.type = "button";
      closeBtn.setAttribute("aria-label", t("close", lang));
      closeBtn.addEventListener("click", () => actions.onCloseWorkflowDetail?.());
      header.append(title, closeBtn);
      panel.append(header);
      if (wf.state) panel.append(makeBadge(wf.state, wf.state));

      const events = Array.isArray(detail.events) ? detail.events : Array.isArray(wf.events) ? wf.events : [];
      panel.append(el("h3", "section-heading", L(lang, "Events", "الأحداث")));
      if (!events.length) {
        panel.append(el("p", "muted small-copy", t("scopeEmpty", lang)));
      } else {
        for (const ev of events.slice(0, 40)) {
          const row = el("div", "kv-item");
          row.append(
            el("small", null, sanitizeText(firstString(ev.event_type, ev.type, ev.kind, "event"), 80)),
            el("span", "small-copy", sanitizeText(firstString(ev.summary, ev.message, ev.detail, ev.created_at), 280)),
          );
          panel.append(row);
        }
      }
    }
  }

  // Engineering jobs list
  if (dom.engineeringJobsList) {
    dom.engineeringJobsList.replaceChildren();
    const jobs = Array.isArray(state?.data?.engineeringJobs) ? state.data.engineeringJobs : [];
    if (!jobs.length) {
      dom.engineeringJobsList.append(el("p", "muted small-copy", L(lang, "No engineering jobs queued.", "لا توجد مهام هندسية حاليًا.")));
    } else {
      for (const job of jobs) {
        const card = el("article", "record-card");
        const header = el("div", "card-header");
        const title = el("h3", "card-title", sanitizeText(firstString(job.objective, L(lang, "Engineering job", "مهمة هندسية")), 180));
        title.dir = "auto";
        const badges = el("div", "header-actions");
        badges.append(
          makeBadge(L(lang, "Production Execution Gated (HTTP 423)", "التنفيذ الفعلي مقيّد (HTTP 423)"), "pending"),
          makeBadge(firstString(job.state, "pending"), firstString(job.state, "pending")),
        );
        header.append(title, badges);
        card.append(header);

        const scope = extractEngineeringPlanScope(job);
        if (scope.read_only_context_paths.length || scope.writable_paths.length || scope.creatable_paths.length) {
          card.append(renderScopePathsBox(scope, lang));
        }

        const btns = el("div", "card-actions");
        if (job.state === "plan_ready" && SHA256_HEX_RE.test(job.plan_sha256 || "") && actions.onAuthorizeEngineeringJob) {
          const authBtn = el("button", "action-btn small-btn", L(lang, "Authorize", "اعتماد"));
          authBtn.type = "button";
          authBtn.addEventListener("click", async () => {
            authBtn.disabled = true;
            try {
              await actions.onAuthorizeEngineeringJob(job);
            } finally {
              if (authBtn.isConnected) authBtn.disabled = false;
            }
          });
          btns.append(authBtn);
        }
        if (actions.onVerifyEngineeringJob && job.state !== "cancelled") {
          const verifyBtn = el("button", "quiet-btn small-btn", t("verify", lang));
          verifyBtn.type = "button";
          verifyBtn.addEventListener("click", () => actions.onVerifyEngineeringJob(job.id));
          btns.append(verifyBtn);
        }
        if (canCancelRun(job) && actions.onCancelEngineeringJob) {
          const cancelBtn = el("button", "action-btn danger-btn small-btn", t("cancelRun", lang));
          cancelBtn.type = "button";
          cancelBtn.addEventListener("click", () => actions.onCancelEngineeringJob(job.id));
          btns.append(cancelBtn);
        }
        if (actions.onLoadJobArtifacts) {
          const diffBtn = el("button", "quiet-btn small-btn", L(lang, "View Diff", "عرض الفرق"));
          diffBtn.type = "button";
          diffBtn.addEventListener("click", () => actions.onLoadJobArtifacts(job.id));
          btns.append(diffBtn);
        }
        if (btns.childNodes.length) card.append(btns);
        dom.engineeringJobsList.append(card);
      }
    }
  }

  renderDiffViewer(dom.diffViewer, state?.data?.activeJobArtifacts, lang);

  // Proactivity suggestions
  if (dom.proactivityList) {
    dom.proactivityList.replaceChildren();
    const proact = state?.data?.proactivity;
    const suggestions = Array.isArray(proact?.suggestions)
      ? proact.suggestions
      : Array.isArray(proact)
        ? proact
        : [];
    if (!suggestions.length) {
      dom.proactivityList.append(el("p", "muted small-copy", t("noSuggestions", lang)));
    } else {
      for (const sug of suggestions) {
        if (!sug || !sug.id) continue;
        const card = el("article", "record-card");
        const header = el("div", "card-header");
        const title = el("h3", "card-title", sanitizeText(firstString(sug.title, sug.summary, sug.message, L(lang, "Suggestion", "اقتراح")), 160));
        title.dir = "auto";
        header.append(title, makeBadge(firstString(sug.state, sug.status, "pending"), firstString(sug.state, sug.status, "pending")));
        card.append(header);
        if (sug.detail || sug.rationale) {
          const p = el("p", "small-copy muted", sanitizeText(firstString(sug.detail, sug.rationale), 320));
          p.dir = "auto";
          card.append(p);
        }
        if (actions.onDecideProactivitySuggestion) {
          const btns = el("div", "card-actions");
          for (const [op, labelKey] of [["accept", "accept"], ["snooze", "snooze"], ["dismiss", "dismiss"]]) {
            const btn = el("button", op === "accept" ? "action-btn small-btn" : "quiet-btn small-btn", t(labelKey, lang));
            btn.type = "button";
            btn.addEventListener("click", async () => {
              btn.disabled = true;
              try {
                await actions.onDecideProactivitySuggestion(sug.id, op);
              } finally {
                if (btn.isConnected) btn.disabled = false;
              }
            });
            btns.append(btn);
          }
          card.append(btns);
        }
        dom.proactivityList.append(card);
      }
    }
  }

  // Personal tasks (with quick create + Complete)
  if (dom.personalTasksList) {
    dom.personalTasksList.replaceChildren();
    if (actions.onCreatePersonalTask) {
      const form = el("form", "record-card");
      form.setAttribute("aria-label", L(lang, "Quick create personal task", "إنشاء مهمة شخصية سريعة"));
      const input = el("input", "inline-input");
      input.type = "text";
      input.maxLength = 200;
      input.placeholder = L(lang, "Add a personal task…", "أضف مهمة شخصية…");
      input.setAttribute("aria-label", L(lang, "Personal task title", "عنوان المهمة الشخصية"));
      input.dir = "auto";
      input.required = true;
      const addBtn = el("button", "action-btn small-btn", t("create", lang));
      addBtn.type = "submit";
      const row = el("div", "header-actions");
      row.append(input, addBtn);
      form.append(row);
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const title = input.value.trim();
        if (!title) return;
        addBtn.disabled = true;
        try {
          const ok = await actions.onCreatePersonalTask(title);
          if (ok !== false) input.value = "";
        } finally {
          if (addBtn.isConnected) addBtn.disabled = false;
        }
      });
      dom.personalTasksList.append(form);
    }

    const pTasks = Array.isArray(state?.data?.personalTasks) ? state.data.personalTasks : [];
    if (!pTasks.length) {
      dom.personalTasksList.append(el("p", "muted small-copy", t("noPersonalTasks", lang)));
    } else {
      for (const pt of pTasks) {
        if (!pt || !pt.id) continue;
        const card = el("article", "record-card");
        const header = el("div", "card-header");
        const title = el("h3", "card-title", sanitizeText(firstString(pt.title, pt.content, pt.description, L(lang, "Personal task", "مهمة شخصية")), 160));
        title.dir = "auto";
        const ptStatus = firstString(pt.status, pt.state, pt.completed ? "completed" : "pending");
        header.append(title, makeBadge(ptStatus, ptStatus));
        card.append(header);
        if (ptStatus !== "completed" && actions.onCompletePersonalTask) {
          const btn = el("button", "quiet-btn small-btn", t("complete", lang));
          btn.type = "button";
          btn.addEventListener("click", async () => {
            btn.disabled = true;
            try {
              await actions.onCompletePersonalTask(pt.id);
            } finally {
              if (btn.isConnected) btn.disabled = false;
            }
          });
          card.append(btn);
        }
        dom.personalTasksList.append(card);
      }
    }
  }

  // Personal reminders (with Ack)
  if (dom.personalRemindersList) {
    dom.personalRemindersList.replaceChildren();
    const reminders = Array.isArray(state?.data?.personalReminders) ? state.data.personalReminders : [];
    if (!reminders.length) {
      dom.personalRemindersList.append(el("p", "muted small-copy", t("noPersonalReminders", lang)));
    } else {
      for (const rem of reminders) {
        if (!rem || !rem.id) continue;
        const card = el("article", "record-card");
        const header = el("div", "card-header");
        const title = el("h3", "card-title", sanitizeText(firstString(rem.title, rem.message, rem.text, L(lang, "Reminder", "تذكير")), 160));
        title.dir = "auto";
        header.append(title, makeBadge(firstString(rem.due_at, rem.status, "due"), "pending"));
        card.append(header);
        if (actions.onAckPersonalReminder) {
          const btn = el("button", "action-btn small-btn", t("acknowledge", lang));
          btn.type = "button";
          btn.addEventListener("click", async () => {
            btn.disabled = true;
            try {
              await actions.onAckPersonalReminder(rem.id);
            } finally {
              if (btn.isConnected) btn.disabled = false;
            }
          });
          card.append(btn);
        }
        dom.personalRemindersList.append(card);
      }
    }
  }

  // Coding proposals
  if (dom.codingProposalsList) {
    dom.codingProposalsList.replaceChildren();
    const proposals = Array.isArray(state?.data?.codingProposals) ? state.data.codingProposals : [];
    if (!proposals.length) {
      dom.codingProposalsList.append(el("p", "muted small-copy", t("noCodingProposals", lang)));
    } else {
      for (const prop of proposals) {
        if (!prop || !prop.id) continue;
        const card = el("article", "record-card");
        const header = el("div", "card-header");
        const title = el("h3", "card-title", sanitizeText(firstString(prop.path, prop.file_path, prop.title, prop.id), 180));
        title.dir = "ltr";
        const pStatus = firstString(prop.state, prop.status, "pending");
        header.append(title, makeBadge(pStatus, pStatus));
        card.append(header);
        if (prop.summary) {
          const p = el("p", "small-copy muted", sanitizeText(prop.summary, 300));
          p.dir = "auto";
          card.append(p);
        }
        const sha = firstString(prop.patch_sha256, prop.sha256);
        if (sha) {
          const d = el("p", "digest-line", `SHA-256: ${sha}`);
          d.dir = "ltr";
          card.append(d);
        }
        if ((pStatus === "pending" || pStatus === "awaiting_approval") && SHA256_HEX_RE.test(sha) && actions.onDecideCodingProposal) {
          const btns = el("div", "card-actions");
          const appBtn = el("button", "action-btn small-btn", t("approve", lang));
          appBtn.type = "button";
          appBtn.addEventListener("click", async () => {
            appBtn.disabled = true;
            try {
              await actions.onDecideCodingProposal(prop, "approve");
            } finally {
              if (appBtn.isConnected) appBtn.disabled = false;
            }
          });
          const rejBtn = el("button", "action-btn danger-btn small-btn", t("reject", lang));
          rejBtn.type = "button";
          rejBtn.addEventListener("click", async () => {
            rejBtn.disabled = true;
            try {
              await actions.onDecideCodingProposal(prop, "reject");
            } finally {
              if (rejBtn.isConnected) rejBtn.disabled = false;
            }
          });
          btns.append(appBtn, rejBtn);
          card.append(btns);
        }
        dom.codingProposalsList.append(card);
      }
    }
  }

  // External agents (providers & sessions with gated badge)
  if (dom.externalAgentsList) {
    dom.externalAgentsList.replaceChildren();
    const providers = Array.isArray(state?.data?.externalAgentProviders) ? state.data.externalAgentProviders : [];
    const sessions = Array.isArray(state?.data?.externalAgentSessions) ? state.data.externalAgentSessions : [];

    dom.externalAgentsList.append(
      el("div", "header-actions"),
    );
    dom.externalAgentsList.lastChild.append(
      makeBadge(L(lang, "External Delegation Gated", "التفويض الخارجي مقيّد"), "pending"),
    );

    if (!providers.length && !sessions.length) {
      dom.externalAgentsList.append(el("p", "muted small-copy", t("noExternalSessions", lang)));
    } else {
      const seenProviders = new Set();
      for (const prov of providers) {
        if (!prov || typeof prov !== "object") continue;
        const provLabel = firstString(prov.provider_name, prov.name, prov.provider_id, prov.id);
        if (!provLabel) continue;
        const dedupeKey = provLabel.toLowerCase();
        if (seenProviders.has(dedupeKey)) continue;
        seenProviders.add(dedupeKey);
        const card = el("article", "record-card");
        const header = el("div", "card-header");
        const provStatus = firstString(prov.effective_status, prov.status, "gated");
        header.append(
          el("h3", "card-title", sanitizeText(provLabel, 120)),
          makeBadge(formatStatusLabel(provStatus, lang), provStatus),
        );
        card.append(header);
        if (prov.billable) card.append(el("p", "warning-banner small-copy", t("billableWarning", lang)));
        dom.externalAgentsList.append(card);
      }
      for (const sess of sessions) {
        const card = el("article", "record-card");
        const header = el("div", "card-header");
        header.append(
          el("h3", "card-title", sanitizeText(firstString(sess.goal, sess.objective, sess.provider_id, sess.id, "Session"), 140)),
          makeBadge(firstString(sess.state, sess.status, "gated"), firstString(sess.state, sess.status, "pending")),
        );
        card.append(header);
        const contractSha = firstString(sess.contract_sha256, sess.expected_contract_sha256);
        if ((sess.state === "awaiting_approval" || sess.state === "pending") && SHA256_HEX_RE.test(contractSha) && actions.onAuthorizeExternalSession) {
          const btn = el("button", "action-btn small-btn", t("authorizeSession", lang));
          btn.type = "button";
          btn.addEventListener("click", async () => {
            btn.disabled = true;
            try {
              await actions.onAuthorizeExternalSession(sess);
            } finally {
              if (btn.isConnected) btn.disabled = false;
            }
          });
          card.append(btn);
        }
        dom.externalAgentsList.append(card);
      }
    }
  }
}

// ---- 4. Knowledge View ----
export function renderKnowledgeView(state, dom, actions = {}) {
  const lang = state?.language || "en";

  if (dom.knowledgeUnavailableNote) {
    dom.knowledgeUnavailableNote.hidden = false;
    dom.knowledgeUnavailableNote.textContent = L(
      lang,
      "Note: workspace-wide raw documents list and approved workspace memories list are unavailable in the current V1 API. Only authorized repositories, pending memory candidates, analysis reports, website targets, and read-only GitHub status are listed here.",
      "ملاحظة: قائمة المستندات الخام على مستوى المساحة وقائمة الذكريات المعتمدة غير متاحتين في واجهة V1 الحالية. تُعرض هنا المستودعات المصرح بها ومقترحات الذاكرة المعلقة وتقارير التحليل وأهداف المواقع وحالة GitHub للقراءة فقط.",
    );
  }

  // Clear legacy list to avoid duplicate rendering
  if (dom.memoriesList) dom.memoriesList.replaceChildren();

  // Repositories list using real backend fields
  if (dom.repositoriesList) {
    dom.repositoriesList.replaceChildren();
    const repos = Array.isArray(state?.data?.repositories) ? state.data.repositories : [];
    if (!repos.length) {
      dom.repositoriesList.append(buildEmptyGuide({
        title: t("emptyKnowledgeTitle", lang),
        body: t("emptyKnowledgeHint", lang),
        ctaLabel: t("createMemoryCandidate", lang),
        onCta: actions.onOpenCreateMemory,
      }));
    } else {
      for (const repo of repos) {
        const card = el("article", "record-card");
        const header = el("div", "card-header");
        const title = el("h3", "card-title", sanitizeText(firstString(repo.name, repo.display_name, repo.path, repo.id), 140));
        title.dir = "auto";
        const idxStatus = firstString(repo.index_status, repo.state, repo.status, "ready");
        header.append(title, makeBadge(idxStatus, idxStatus));
        card.append(header);

        const meta = el("div", "status-grid");
        if (repo.branch) meta.append(kvItem(L(lang, "Branch", "الفرع"), repo.branch, "ltr"));
        if (repo.commit_sha) meta.append(kvItem(L(lang, "Commit", "الإيداع"), formatShortDigest(repo.commit_sha), "ltr"));
        if (meta.childNodes.length) card.append(meta);

        if (actions.onExploreRepository) {
          const btns = el("div", "card-actions");
          const expBtn = el("button", "action-btn small-btn", t("explore", lang));
          expBtn.type = "button";
          expBtn.addEventListener("click", () => actions.onExploreRepository(repo.id));
          btns.append(expBtn);
          card.append(btns);
        }
        dom.repositoriesList.append(card);
      }
    }
  }

  // Repo explorer panel
  if (dom.repoExplorerPanel) {
    const panel = dom.repoExplorerPanel;
    const activeRepoId = state?.activeRepoId || null;
    const repo = activeRepoId
      ? (state?.data?.repositories || []).find((r) => r && r.id === activeRepoId) || null
      : null;
    panel.replaceChildren();
    if (!repo) {
      panel.hidden = true;
    } else {
      panel.hidden = false;
      const header = el("div", "card-header");
      header.append(
        el("h2", "card-title", sanitizeText(firstString(repo.name, repo.id), 140)),
      );
      const closeBtn = el("button", "quiet-btn icon-only", "×");
      closeBtn.type = "button";
      closeBtn.setAttribute("aria-label", t("close", lang));
      closeBtn.addEventListener("click", () => actions.onCloseRepoExplorer?.());
      header.append(closeBtn);
      panel.append(header);

      const searchForm = el("form", "header-actions");
      const searchInput = el("input", "inline-input");
      searchInput.type = "search";
      searchInput.maxLength = 120;
      searchInput.value = sanitizeText(state?.activeRepoFileQuery || "", 120);
      searchInput.placeholder = L(lang, "Search files…", "ابحث في الملفات…");
      searchInput.setAttribute("aria-label", L(lang, "Search repository files", "ابحث في ملفات المستودع"));
      searchInput.dir = "ltr";
      const searchBtn = el("button", "quiet-btn small-btn", L(lang, "Filter", "تصفية"));
      searchBtn.type = "submit";
      searchForm.append(searchInput, searchBtn);
      searchForm.addEventListener("submit", (e) => {
        e.preventDefault();
        actions.onSearchRepoFiles?.(repo.id, searchInput.value.trim());
      });
      panel.append(searchForm);

      panel.append(el("h3", "section-heading", t("repoFiles", lang)));
      const files = Array.isArray(state?.data?.activeRepoFiles) ? state.data.activeRepoFiles : [];
      if (!files.length) {
        panel.append(el("p", "muted small-copy", t("scopeEmpty", lang)));
      } else {
        const ul = el("ul", "path-list");
        for (const f of files.slice(0, 60)) {
          const text = typeof f === "string" ? f : firstString(f?.path, f?.name, f?.relative_path);
          if (!text) continue;
          const li = el("li", "small-copy", sanitizeText(text, 320));
          li.dir = "ltr";
          ul.append(li);
        }
        panel.append(ul);
      }

      panel.append(el("h3", "section-heading", t("repoCommits", lang)));
      const commits = Array.isArray(state?.data?.activeRepoCommits) ? state.data.activeRepoCommits : [];
      if (!commits.length) {
        panel.append(el("p", "muted small-copy", t("scopeEmpty", lang)));
      } else {
        for (const c of commits.slice(0, 15)) {
          const row = el("div", "kv-item");
          row.append(
            el("small", null, sanitizeText(formatShortDigest(c.sha || c.commit_sha || c.id), 32)),
            el("span", "small-copy", sanitizeText(firstString(c.message, c.subject, c.summary, "commit"), 200)),
          );
          panel.append(row);
        }
      }
    }
  }

  // Memory candidates list with click-only Approve & Reject
  if (dom.memoryCandidatesList) {
    dom.memoryCandidatesList.replaceChildren();
    const candidates = Array.isArray(state?.data?.memoryCandidates) ? state.data.memoryCandidates : [];
    if (!candidates.length) {
      dom.memoryCandidatesList.append(el("p", "muted", t("noMemoriesYet", lang)));
    } else {
      for (const cand of candidates) {
        if (!cand || !cand.id) continue;
        const status = firstString(cand.state, cand.status, "pending");
        const isPending = status === "pending";
        const card = el("article", `record-card${isPending ? " is-approval" : ""}`);
        const header = el("div", "card-header");
        header.append(
          el("span", "small-copy muted", `rev ${cand.revision ?? "?"}`),
          makeBadge(status, status),
        );
        card.append(header);

        const content = el("p", "small-copy", sanitizeText(cand.content || "", 600));
        content.dir = "auto";
        card.append(content);

        if (cand.content_sha256) {
          const cd = el("p", "digest-line", `content SHA-256: ${sanitizeText(cand.content_sha256, 64)}`);
          cd.dir = "ltr";
          card.append(cd);
        }
        if (cand.evidence_sha256) {
          const ed = el("p", "digest-line", `evidence SHA-256: ${sanitizeText(cand.evidence_sha256, 64)}`);
          ed.dir = "ltr";
          card.append(ed);
        }

        if (isPending) {
          card.append(el("p", "warning-banner small-copy", t("memorySnapshotRequired", lang)));
          const btns = el("div", "card-actions");
          const appBtn = el("button", "action-btn small-btn", t("approveMemory", lang));
          appBtn.type = "button";
          const rejBtn = el("button", "action-btn danger-btn small-btn", t("rejectMemory", lang));
          rejBtn.type = "button";

          const handleDecision = async (decision, btn) => {
            if (!actions.onDecideMemoryCandidate) return;
            const built = buildMemoryCandidateDecisionPayload(cand, decision, {
              triggerSource: "ui_click",
              confirmed: true,
              workspaceId: cand.workspace_id || state?.scope?.workspaceId || "",
              revision: cand.revision,
              content_sha256: cand.content_sha256,
              evidence_sha256: cand.evidence_sha256,
            });
            if (!built.ok) {
              actions.onError?.(built.error);
              return;
            }
            btn.disabled = true;
            try {
              await actions.onDecideMemoryCandidate(cand, decision, built.body);
            } finally {
              if (btn.isConnected) btn.disabled = false;
            }
          };

          appBtn.addEventListener("click", () => handleDecision("approve", appBtn));
          rejBtn.addEventListener("click", () => handleDecision("reject", rejBtn));
          btns.append(appBtn, rejBtn);
          card.append(btns);
        }
        dom.memoryCandidatesList.append(card);
      }
    }
  }

  // M12-D analysis reports
  if (dom.m12dReportsList) {
    dom.m12dReportsList.replaceChildren();
    const reports = Array.isArray(state?.data?.m12dReports) ? state.data.m12dReports : [];
    if (!reports.length) {
      dom.m12dReportsList.append(el("p", "muted small-copy", t("noReportsYet", lang)));
    } else {
      for (const rep of reports) {
        const card = el("article", "record-card");
        const header = el("div", "card-header");
        const title = el("h3", "card-title", sanitizeText(firstString(rep.title, rep.summary, rep.kind, L(lang, "Report", "تقرير")), 160));
        title.dir = "auto";
        header.append(title, makeBadge(firstString(rep.kind, rep.report_kind, "report"), "ready"));
        card.append(header);
        if (rep.created_at) card.append(el("small", "muted", sanitizeText(rep.created_at, 48)));
        dom.m12dReportsList.append(card);
      }
    }
  }

  // Website targets
  if (dom.websiteTargetsList) {
    dom.websiteTargetsList.replaceChildren();
    const targets = Array.isArray(state?.data?.websiteTargets) ? state.data.websiteTargets : [];
    if (!targets.length) {
      dom.websiteTargetsList.append(el("p", "muted small-copy", t("noWebsiteTargets", lang)));
    } else {
      for (const tgt of targets) {
        const card = el("article", "record-card");
        const title = el("h3", "card-title", sanitizeText(firstString(tgt.name, tgt.origin, tgt.url, tgt.id), 180));
        title.dir = "ltr";
        card.append(title);
        if (tgt.status) card.append(makeBadge(tgt.status, tgt.status));
        dom.websiteTargetsList.append(card);
      }
    }
  }

  // GitHub status (read-only; only show HTTP 503 diagnosis note when connected)
  if (dom.githubStatusPanel) {
    const panel = dom.githubStatusPanel;
    panel.replaceChildren();
    const gh = state?.data?.githubStatus;
    const ghRepos = Array.isArray(state?.data?.githubRepositories) ? state.data.githubRepositories : [];
    const connected = isGitHubConnected(gh);
    const header = el("div", "card-header");
    header.append(
      el("h3", "card-title", t("githubStatus", lang)),
      makeBadge(connected ? L(lang, "Connected (Read-only)", "متصل (للقراءة فقط)") : L(lang, "Not connected", "غير متصل"), connected ? "approved" : "pending"),
    );
    panel.append(header);
    const accountName = firstString(
      gh?.account,
      gh?.login,
      Array.isArray(gh?.connections) ? gh.connections.find((c) => c && c.state !== "disconnected" && c.state !== "revoked")?.login : "",
    );
    if (accountName) {
      panel.append(kvItem(L(lang, "Account", "الحساب"), accountName, "ltr"));
    }
    if (connected) {
      panel.append(el("p", "permission-note small-copy", L(lang, "Read-only GitHub view. Workflow diagnosis is currently unavailable (HTTP 503).", "عرض GitHub للقراءة فقط. تشخيص مسارات العمل غير متاح حاليًا (HTTP 503).")));
    } else {
      panel.append(el("p", "muted small-copy", gh ? t("githubNotConnected", lang) : t("githubNotConfigured", lang)));
    }
    if (ghRepos.length) {
      panel.append(el("h4", "section-heading", t("githubRepositories", lang)));
      const ul = el("ul", "path-list");
      for (const gr of ghRepos.slice(0, 20)) {
        const label = firstString(gr.full_name, gr.name, gr.id);
        const li = el("li", "small-copy", sanitizeText(label, 180));
        li.dir = "ltr";
        ul.append(li);
      }
      panel.append(ul);
    }
  }
}

// ---- 5. Tools & Skills View ----
export function renderToolsView(state, dom, actions = {}) {
  const lang = state?.language || "en";
  const skills = Array.isArray(state?.data?.skills) ? state.data.skills : [];

  if (dom.skillsList) {
    dom.skillsList.replaceChildren();
    if (!skills.length) {
      dom.skillsList.append(buildEmptyGuide({
        title: t("emptyToolsTitle", lang),
        body: t("emptyToolsHint", lang),
        ctaLabel: state?.ui?.showPendingSkills ? t("refresh", lang) : t("showPendingSkills", lang),
        onCta: state?.ui?.showPendingSkills ? actions.onRefresh : actions.onShowPendingSkills,
      }));
    } else {
      for (const skill of skills) {
        const skillId = firstString(skill.id, skill.name);
        if (!skillId) continue;
        const status = firstString(skill.state, skill.status, "pending");
        const card = el("article", "record-card");
        const header = el("div", "card-header");
        const title = el("h3", "card-title", sanitizeText(firstString(skill.name, skill.title, skillId), 140));
        title.dir = "auto";
        header.append(title, makeBadge(status, status));
        card.append(header);
        if (skill.description || skill.summary) {
          const desc = el("p", "small-copy muted", sanitizeText(firstString(skill.description, skill.summary), 240));
          desc.dir = "auto";
          card.append(desc);
        }
        const btns = el("div", "card-actions");
        if (actions.onInspectSkill) {
          const inspBtn = el("button", "quiet-btn small-btn", L(lang, "Inspect", "فحص"));
          inspBtn.type = "button";
          inspBtn.addEventListener("click", () => actions.onInspectSkill(skillId));
          btns.append(inspBtn);
        }
        const sha = firstString(skill.sha256, skill.content_sha256, skill.expected_sha256);
        if (status === "pending" && SHA256_HEX_RE.test(sha) && actions.onApproveSkill) {
          const appBtn = el("button", "action-btn small-btn", t("approve", lang));
          appBtn.type = "button";
          appBtn.addEventListener("click", async () => {
            appBtn.disabled = true;
            try {
              await actions.onApproveSkill(skillId, sha);
            } finally {
              if (appBtn.isConnected) appBtn.disabled = false;
            }
          });
          btns.append(appBtn);
        }
        if (status === "approved" && actions.onRevokeSkill) {
          const revBtn = el("button", "action-btn danger-btn small-btn", t("revoke", lang));
          revBtn.type = "button";
          revBtn.addEventListener("click", async () => {
            revBtn.disabled = true;
            try {
              await actions.onRevokeSkill(skillId);
            } finally {
              if (revBtn.isConnected) revBtn.disabled = false;
            }
          });
          btns.append(revBtn);
        }
        if (btns.childNodes.length) card.append(btns);
        dom.skillsList.append(card);
      }
    }
  }

  // Skill detail panel (renders content_markdown safely via textContent in <pre>)
  if (dom.skillDetailPanel) {
    const panel = dom.skillDetailPanel;
    const detail = state?.data?.selectedSkillDetail;
    panel.replaceChildren();
    if (!detail) {
      panel.hidden = true;
    } else {
      panel.hidden = false;
      const skill = detail.skill && typeof detail.skill === "object" ? detail.skill : detail;
      const skillId = firstString(skill.id, skill.name);
      const status = firstString(skill.state, skill.status, "pending");
      const header = el("div", "card-header");
      header.append(el("h2", "card-title", sanitizeText(firstString(skill.name, skill.title, skillId), 140)));
      const closeBtn = el("button", "quiet-btn icon-only", "×");
      closeBtn.type = "button";
      closeBtn.setAttribute("aria-label", t("close", lang));
      closeBtn.addEventListener("click", () => actions.onCloseSkillDetail?.());
      header.append(closeBtn);
      panel.append(header, makeBadge(status, status));

      panel.append(el("p", "warning-banner small-copy", L(
        lang,
        "Untrusted, non-executable skill text. Displayed as plain text only — never executed automatically.",
        "نص مهارة غير موثوق وغير قابل للتنفيذ التلقائي. يُعرض كنص عادي فقط.",
      )));

      const sha = firstString(skill.sha256, skill.content_sha256, skill.expected_sha256);
      if (sha) {
        const d = el("p", "digest-line", `SHA-256: ${sanitizeText(sha, 64)}`);
        d.dir = "ltr";
        panel.append(d);
      }

      const mdBody = el("pre", "skill-markdown-prose");
      mdBody.dir = "auto";
      mdBody.textContent = sanitizeText(firstString(skill.content_markdown, skill.markdown, skill.content, L(lang, "(no markdown body)", "(لا يوجد محتوى نصي)")), 40000);
      panel.append(mdBody);

      const btns = el("div", "card-actions");
      if (status === "pending" && SHA256_HEX_RE.test(sha) && actions.onApproveSkill) {
        const appBtn = el("button", "action-btn small-btn", t("approveSkill", lang));
        appBtn.type = "button";
        appBtn.addEventListener("click", async () => {
          appBtn.disabled = true;
          try {
            await actions.onApproveSkill(skillId, sha);
          } finally {
            if (appBtn.isConnected) appBtn.disabled = false;
          }
        });
        btns.append(appBtn);
      }
      if (status === "approved" && actions.onRevokeSkill) {
        const revBtn = el("button", "action-btn danger-btn small-btn", t("revokeSkill", lang));
        revBtn.type = "button";
        revBtn.addEventListener("click", async () => {
          revBtn.disabled = true;
          try {
            await actions.onRevokeSkill(skillId);
          } finally {
            if (revBtn.isConnected) revBtn.disabled = false;
          }
        });
        btns.append(revBtn);
      }
      if (btns.childNodes.length) panel.append(btns);
    }
  }

  // Tools & capability gates summary
  if (dom.toolsGatesPanel) {
    dom.toolsGatesPanel.replaceChildren();
    dom.toolsGatesPanel.append(
      kvItem(L(lang, "Read-only inspection tools", "أدوات الفحص للقراءة فقط"), L(lang, "Available", "متاحة")),
      kvItem(L(lang, "WorkflowSupervisor planning", "تخطيط WorkflowSupervisor"), L(lang, "Available (click approvals)", "متاح (موافقات بالنقر)")),
    );
    for (const gate of extractSafetyGates(state?.data?.lifecycleHealth, lang)) {
      dom.toolsGatesPanel.append(kvItem(gate.label, gate.badge));
    }
  }
}

// ---- 6. Settings View ----
export function renderSettingsView(state, dom, actions = {}) {
  const lang = state?.language || "en";
  const lh = state?.data?.lifecycleHealth;
  const intel = state?.data?.intelligence;
  const voice = state?.data?.voice;

  // Clear legacy summary containers to avoid duplicate entries
  if (dom.legacyIntelSummary) dom.legacyIntelSummary.replaceChildren();
  if (dom.legacyVoiceSummary) dom.legacyVoiceSummary.replaceChildren();

  // Lifecycle health panel (friendly summary + collapsible technical diagnostics)
  if (dom.settingsLifecyclePanel) {
    dom.settingsLifecyclePanel.replaceChildren();
    if (lh && typeof lh === "object") {
      dom.settingsLifecyclePanel.append(
        kvItem(t("loopbackOnly", lang), lh.loopback_only === false ? L(lang, "No", "لا") : L(lang, "Yes (local only)", "نعم (محلي فقط)")),
        kvItem(L(lang, "Model lifecycle", "دورة حياة النموذج"), formatStatusLabel(firstString(lh.model_lifecycle?.state, lh.model_lifecycle, ""), lang)),
      );
      for (const rItem of formatResourcesSummary(lh.resources, lang)) {
        dom.settingsLifecyclePanel.append(kvItem(rItem.label, rItem.value, rItem.dir));
      }

      const diagEntries = [];
      diagEntries.push(["schema_version", String(lh.schema_version ?? "—")]);
      diagEntries.push(["recovery_policy", firstString(lh.recovery?.policy, lh.recovery_status, typeof lh.recovery === "string" ? lh.recovery : "", "never_resumed")]);
      if (lh.checked_at) diagEntries.push(["checked_at", String(lh.checked_at)]);
      if (lh.host || lh.port) diagEntries.push(["bind", `${lh.host || "127.0.0.1"}:${lh.port ?? "—"}`]);
      if (lh.model_lifecycle?.machine_wide_exclusivity_enforceable !== undefined) {
        diagEntries.push(["machine_wide_exclusivity_enforceable", String(lh.model_lifecycle.machine_wide_exclusivity_enforceable)]);
      }
      if (lh.resources && typeof lh.resources === "object") {
        for (const [k, v] of Object.entries(lh.resources)) {
          if (v === null || v === undefined) continue;
          diagEntries.push([k, typeof v === "object" ? JSON.stringify(v) : String(v)]);
        }
      }
      if (diagEntries.length) {
        const diagDetails = el("details", "galaxy-panel");
        diagDetails.append(el("summary", null, t("diagnosticsLabel", lang)));
        const diagGrid = el("div", "status-grid");
        for (const [dk, dv] of diagEntries) {
          diagGrid.append(kvItem(dk, dv, "ltr"));
        }
        diagDetails.append(diagGrid);
        dom.settingsLifecyclePanel.append(diagDetails);
      }
    } else {
      dom.settingsLifecyclePanel.append(kvItem(t("lifecycleHealthHeading", lang), t("statusUnavailable", lang)));
    }
  }

  // All 4 safety gates
  if (dom.settingsGatesList) {
    dom.settingsGatesList.replaceChildren();
    for (const gate of extractSafetyGates(lh, lang)) {
      const card = el("article", "record-card");
      const header = el("div", "card-header");
      const badgeKey = gate.status === "active"
        ? "approved"
        : gate.status === "unavailable"
          ? "unavailable"
          : gate.status === "disabled"
            ? "disabled"
            : "pending";
      header.append(
        el("strong", "small-copy", gate.label),
        makeBadge(gate.badge, badgeKey),
      );
      card.append(header, el("p", "small-copy muted", gate.detail));
      dom.settingsGatesList.append(card);
    }
  }

  // Intelligence summary (real fields)
  if (dom.settingsIntelSummary) {
    dom.settingsIntelSummary.replaceChildren();
    if (intel && typeof intel === "object") {
      const lc = intel.lifecycle && typeof intel.lifecycle === "object" ? intel.lifecycle : {};
      dom.settingsIntelSummary.append(
        kvItem(L(lang, "Configured model", "النموذج المُعدّ"), firstString(intel.configured_model, state?.session?.model, "—"), "ltr"),
        kvItem(L(lang, "Lifecycle state", "حالة الدورة"), firstString(lc.state, intel.lifecycle_state, "—"), "ltr"),
        kvItem(L(lang, "Active model", "النموذج النشط"), firstString(lc.active_model, intel.active_model, "—"), "ltr"),
      );
      if (intel.last_turn !== undefined && intel.last_turn !== null) {
        const lt = typeof intel.last_turn === "object"
          ? firstString(intel.last_turn.status, intel.last_turn.state, intel.last_turn.completed_at, "recorded")
          : String(intel.last_turn);
        dom.settingsIntelSummary.append(kvItem(L(lang, "Last turn", "آخر جولة"), lt, "ltr"));
      }
    }
  }

  // Voice summary (real fields)
  if (dom.settingsVoiceSummary) {
    dom.settingsVoiceSummary.replaceChildren();
    if (voice && typeof voice === "object") {
      const langs = Array.isArray(voice.tts_languages) ? voice.tts_languages.join(", ") : "—";
      dom.settingsVoiceSummary.append(
        kvItem(L(lang, "STT ready", "تحويل الكلام لنص"), voice.stt_ready ? L(lang, "Ready", "جاهز") : L(lang, "Unavailable", "غير متاح")),
        kvItem(L(lang, "TTS ready", "تحويل النص لكلام"), voice.tts_ready ? L(lang, "Ready", "جاهز") : L(lang, "Unavailable", "غير متاح")),
        kvItem(L(lang, "TTS languages", "لغات الصوت"), langs || "—", "ltr"),
        kvItem(L(lang, "Max audio size", "أقصى حجم صوت"), formatBytes(voice.max_audio_bytes), "ltr"),
      );
    }
  }

  // Sync FPS toggle buttons
  const fps = state?.ui?.renderFps === 60 ? 60 : 30;
  if (dom.settingsFps30) dom.settingsFps30.setAttribute("aria-pressed", String(fps === 30));
  if (dom.settingsFps60) dom.settingsFps60.setAttribute("aria-pressed", String(fps === 60));

  // Populate settings forms without clobbering active focus inside each form
  const isEditing = (formEl) => Boolean(formEl && formEl.contains(document.activeElement));

  if (dom.settingsProactivityForm && !isEditing(dom.settingsProactivityForm)) {
    const form = dom.settingsProactivityForm;
    form.replaceChildren();
    const prefs = state?.data?.proactivity?.preferences || state?.data?.proactivity || {};
    const label = el("label", "setting-row");
    label.append(el("span", null, t("proactivityEnabled", lang)));
    const enabledCb = el("input");
    enabledCb.type = "checkbox";
    enabledCb.name = "enabled";
    enabledCb.checked = Boolean(prefs.enabled);
    label.append(enabledCb);
    form.append(label);

    const saveBtn = el("button", "action-btn small-btn", t("save", lang));
    saveBtn.type = "submit";
    form.append(saveBtn);
    form.onsubmit = async (e) => {
      e.preventDefault();
      if (!actions.onSaveProactivityPreferences) return;
      saveBtn.disabled = true;
      try {
        await actions.onSaveProactivityPreferences({ enabled: enabledCb.checked });
      } finally {
        if (saveBtn.isConnected) saveBtn.disabled = false;
      }
    };
  }

  if (dom.settingsMemoryForm && !isEditing(dom.settingsMemoryForm)) {
    const form = dom.settingsMemoryForm;
    form.replaceChildren();
    const settings = state?.data?.conversationMemory?.settings || {};
    const label = el("label", "setting-row");
    label.append(el("span", null, t("persistenceEnabled", lang)));
    const enabledCb = el("input");
    enabledCb.type = "checkbox";
    enabledCb.name = "enabled";
    enabledCb.checked = settings.enabled !== false && settings.persistence_paused !== true;
    label.append(enabledCb);
    form.append(label);

    const retField = el("label", "form-field");
    retField.append(el("span", null, t("retentionDays", lang)));
    const retInput = el("input");
    retInput.type = "number";
    retInput.min = "1";
    retInput.max = "365";
    retInput.value = String(settings.retention_days ?? 30);
    retField.append(retInput);
    form.append(retField);

    const saveBtn = el("button", "action-btn small-btn", t("save", lang));
    saveBtn.type = "submit";
    form.append(saveBtn);
    form.onsubmit = async (e) => {
      e.preventDefault();
      if (!actions.onSaveConversationMemorySettings) return;
      saveBtn.disabled = true;
      const days = Number.parseInt(retInput.value, 10);
      try {
        await actions.onSaveConversationMemorySettings({
          enabled: enabledCb.checked,
          retention_days: Number.isFinite(days) ? Math.min(365, Math.max(1, days)) : 30,
        });
      } finally {
        if (saveBtn.isConnected) saveBtn.disabled = false;
      }
    };
  }

  if (dom.settingsPersonalForm && !isEditing(dom.settingsPersonalForm)) {
    const form = dom.settingsPersonalForm;
    form.replaceChildren();
    const rawPrefs = state?.data?.personalPreferences;
    const prefs = (rawPrefs && typeof rawPrefs.preferences === "object" && rawPrefs.preferences !== null)
      ? rawPrefs.preferences
      : (rawPrefs && typeof rawPrefs === "object" ? rawPrefs : {});
    const notifLabel = el("label", "setting-row");
    notifLabel.append(el("span", null, t("nativeNotifications", lang)));
    const notifCb = el("input");
    notifCb.type = "checkbox";
    notifCb.name = "notifications_enabled";
    notifCb.checked = Boolean(prefs.notifications_enabled);
    notifLabel.append(notifCb);
    form.append(notifLabel);

    if (prefs.native_notifications_available === false) {
      form.append(el("p", "muted small-copy", L(
        lang,
        "Native OS notifications are not available on this host.",
        "الإشعارات المحلية للنظام غير متاحة على هذا الجهاز.",
      )));
    }

    const saveBtn = el("button", "action-btn small-btn", t("save", lang));
    saveBtn.type = "submit";
    form.append(saveBtn);
    form.onsubmit = async (e) => {
      e.preventDefault();
      if (!actions.onSavePersonalPreferences) return;
      saveBtn.disabled = true;
      try {
        await actions.onSavePersonalPreferences({
          notifications_enabled: Boolean(notifCb.checked),
        });
      } finally {
        if (saveBtn.isConnected) saveBtn.disabled = false;
      }
    };
  }
}
