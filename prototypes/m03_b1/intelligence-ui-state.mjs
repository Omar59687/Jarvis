/** Pure, safe bilingual UI state for Jarvis M10 Local Intelligence status panel. */

export function createIntelligenceState() {
  return {
    generation: 0,
    loaded: false,
    activeModel: null,
    defaultModel: null,
    lifecycleState: "idle",
    switchingInProgress: false,
    switchingStep: null,
    switchingTarget: null,
    autoSwitchEnabled: false,
    machineWideExclusivityEnforceable: false,
    installedModels: [],
    telemetry: null,
    lastClassification: null,
    lastValidationStatus: null,
    lastEvidenceQuality: null,
    lastUncertainty: [],
    inferenceBudget: { used_calls: 0, max_calls: 3 },
  };
}

export function beginIntelligenceLoad(state) {
  state.generation += 1;
  return state.generation;
}

export function clearIntelligenceState(state) {
  state.generation += 1;
  state.loaded = false;
  state.activeModel = null;
  state.lifecycleState = "idle";
  state.switchingInProgress = false;
  state.switchingStep = null;
  state.switchingTarget = null;
  state.installedModels = [];
  state.telemetry = null;
  state.lastClassification = null;
  state.lastValidationStatus = null;
  state.lastEvidenceQuality = null;
  state.lastUncertainty = [];
  state.inferenceBudget = { used_calls: 0, max_calls: 3 };
}

export function applyIntelligenceStatus(state, generation, payload) {
  if (generation !== state.generation || !payload || typeof payload !== "object") {
    return false;
  }
  const lc = payload.lifecycle && typeof payload.lifecycle === "object" ? payload.lifecycle : {};
  state.loaded = true;
  state.activeModel = typeof lc.active_model === "string" ? lc.active_model : (typeof payload.configured_model === "string" ? payload.configured_model : null);
  state.defaultModel = typeof lc.default_model === "string" ? lc.default_model : null;
  state.lifecycleState = typeof lc.state === "string" ? lc.state : "unknown";
  state.switchingInProgress = Boolean(lc.switching_in_progress);
  state.switchingStep = typeof lc.switching_step === "string" ? lc.switching_step : null;
  state.switchingTarget = typeof lc.switching_target === "string" ? lc.switching_target : null;
  state.autoSwitchEnabled = Boolean(lc.auto_switch_enabled);
  state.machineWideExclusivityEnforceable = Boolean(lc.machine_wide_exclusivity_enforceable);
  state.installedModels = Array.isArray(lc.installed_models) ? lc.installed_models : [];
  state.telemetry = lc.telemetry && typeof lc.telemetry === "object" ? lc.telemetry : null;
  if (payload.last_turn && typeof payload.last_turn === "object") {
    applyTurnIntelligence(state, payload.last_turn);
  }
  return true;
}

export function applyTurnIntelligence(state, turnInfo) {
  if (!turnInfo || typeof turnInfo !== "object") return false;
  if (turnInfo.task_classification && typeof turnInfo.task_classification === "object") {
    state.lastClassification = turnInfo.task_classification;
  }
  if (typeof turnInfo.validation_status === "string") {
    state.lastValidationStatus = turnInfo.validation_status;
  }
  if (typeof turnInfo.evidence_quality === "string") {
    state.lastEvidenceQuality = turnInfo.evidence_quality;
  }
  if (Array.isArray(turnInfo.uncertainty)) {
    state.lastUncertainty = turnInfo.uncertainty.filter((item) => typeof item === "string" && item.trim());
  }
  if (turnInfo.inference_budget && typeof turnInfo.inference_budget === "object") {
    const used = Number(turnInfo.inference_budget.used_calls);
    const max = Number(turnInfo.inference_budget.max_calls);
    state.inferenceBudget = {
      used_calls: Number.isFinite(used) ? used : 0,
      max_calls: Number.isFinite(max) && max > 0 ? max : 3,
    };
  }
  return true;
}

export function formatBytesGiB(bytes, lang = "en") {
  if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes < 0) {
    return lang === "ar" ? "غير متوفر" : "Unavailable";
  }
  const gib = bytes / (1024 ** 3);
  return `${gib.toFixed(2)} GiB`;
}

export function formatLifecycleLabel(lifecycleState, lang = "en") {
  const map = {
    idle: ["Idle (no LLM loaded)", "خامل (لا يوجد نموذج محمّل)"],
    ready: ["Ready (exclusive)", "جاهز (حصري)"],
    checking_residency: ["Checking residency", "فحص الإقامة في الذاكرة"],
    draining_inference: ["Draining active inference", "إنهاء الاستدلال النشط"],
    unloading: ["Unloading current model", "تفريغ النموذج الحالي"],
    verifying_unload: ["Verifying unload", "التحقق من التفريغ"],
    loading: ["Loading target model", "تحميل النموذج المطلوب"],
    verifying_ready: ["Verifying readiness", "التحقق من الجاهزية"],
    switch_failed: ["Switch failed (blocked)", "فشل التبديل (محظور)"],
    external_conflict: ["External app conflict", "تعارض مع تطبيق خارجي"],
    provider_unavailable: ["Provider unavailable", "المزود غير متاح"],
    unknown_residency: ["Unknown residency (manual only)", "إقامة غير معروفة (يدوي فقط)"],
  };
  const pair = map[lifecycleState] || [String(lifecycleState || "unknown"), String(lifecycleState || "غير معروف")];
  return lang === "ar" ? pair[1] : pair[0];
}
