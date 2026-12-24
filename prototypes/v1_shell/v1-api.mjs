/**
 * Same-origin /api/v1/* adapter for the Jarvis V1 Unified Conversational Shell.
 *
 * Security invariants:
 * - Only same-origin relative /api/v1/... URLs are allowed (fails closed otherwise).
 * - credentials: "same-origin" and cache: "no-store" on every request.
 * - Attaches X-Jarvis-CSRF on all mutating methods (POST/PUT/DELETE/PATCH)
 *   except /api/v1/session/pair.
 * - Approval calls run fail-closed payload builders/guards before issuing fetch().
 * - Voice triggers are rejected client-side before fetch() on approval mutations.
 */

import {
  SHA256_HEX_RE,
  buildEngineeringAuthorizationPayload,
  buildWorkflowApprovalPayload,
  safeSameOriginPath,
} from "./v1-state.mjs";

const MUTATING_METHODS = new Set(["POST", "PUT", "DELETE", "PATCH"]);

export class JarvisApiError extends Error {
  constructor(code, status = 0) {
    super(code || "api_error");
    this.name = "JarvisApiError";
    this.code = code || "api_error";
    this.status = status;
  }
}

function normalizeVoiceLanguage(language) {
  if (language === "ar") return "ar";
  if (language === "en") return "en";
  return "auto";
}

function rejectVoiceAndExtractBody(body, { requireConfirmed = true, digestKey = null } = {}) {
  if (!body || typeof body !== "object") {
    throw new JarvisApiError("approval_confirmation_required", 403);
  }
  if (body.triggerSource === "voice" || body.trigger_source === "voice") {
    throw new JarvisApiError("voice_approval_forbidden", 403);
  }
  if (body.triggerSource !== "ui_click") {
    throw new JarvisApiError("explicit_click_required", 403);
  }
  if (requireConfirmed && body.confirmed !== true) {
    throw new JarvisApiError("approval_confirmation_required", 403);
  }
  if (digestKey) {
    const digest = body[digestKey];
    if (typeof digest !== "string" || !SHA256_HEX_RE.test(digest)) {
      throw new JarvisApiError("approval_digest_invalid", 403);
    }
  }
  const clean = { ...body };
  delete clean.triggerSource;
  delete clean.trigger_source;
  return clean;
}

function validateMemoryDecisionPayload(candidateId, decision, payload) {
  if (typeof candidateId !== "string" || !candidateId.trim()) {
    throw new JarvisApiError("candidate_unavailable", 400);
  }
  if (decision !== "approve" && decision !== "reject") {
    throw new JarvisApiError("invalid_request", 400);
  }
  if (!payload || typeof payload !== "object") {
    throw new JarvisApiError("explicit_review_required", 400);
  }
  if (payload.triggerSource === "voice" || payload.trigger_source === "voice") {
    throw new JarvisApiError("voice_approval_forbidden", 403);
  }
  if (payload.triggerSource !== "ui_click") {
    throw new JarvisApiError("explicit_click_required", 403);
  }
  if (payload.confirmed_snapshot !== true) {
    throw new JarvisApiError("approval_confirmation_required", 403);
  }
  const workspaceId = typeof payload.expected_workspace_id === "string"
    ? payload.expected_workspace_id.trim()
    : "";
  if (!workspaceId) {
    throw new JarvisApiError("workspace_selection_required", 400);
  }
  if (!Number.isInteger(payload.expected_revision)) {
    throw new JarvisApiError("explicit_review_required", 400);
  }
  if (typeof payload.content_sha256 !== "string" || !SHA256_HEX_RE.test(payload.content_sha256)) {
    throw new JarvisApiError("approval_digest_invalid", 403);
  }
  if (typeof payload.evidence_sha256 !== "string" || !SHA256_HEX_RE.test(payload.evidence_sha256)) {
    throw new JarvisApiError("approval_digest_invalid", 403);
  }
  return {
    expected_workspace_id: workspaceId,
    expected_revision: payload.expected_revision,
    content_sha256: payload.content_sha256,
    evidence_sha256: payload.evidence_sha256,
    confirmed_snapshot: true,
  };
}

function buildQuery(entries) {
  const parts = [];
  for (const [key, value] of entries) {
    if (value === undefined || value === null || value === "") continue;
    parts.push(`${encodeURIComponent(key)}=${encodeURIComponent(String(value))}`);
  }
  return parts.length ? `?${parts.join("&")}` : "";
}

export function createV1Api({ fetchImpl = globalThis.fetch, getCsrfToken = () => null } = {}) {
  if (typeof fetchImpl !== "function") {
    throw new TypeError("fetch implementation is required");
  }

  async function performFetch(method, path, { body, headers: extraHeaders, requireCsrf = true } = {}) {
    const safePath = safeSameOriginPath(path);
    if (!safePath || !safePath.startsWith("/api/v1/")) {
      throw new JarvisApiError("cross_origin_rejected", 0);
    }

    const upperMethod = String(method || "GET").toUpperCase();
    const headers = { ...(extraHeaders || {}) };
    const isMutating = MUTATING_METHODS.has(upperMethod);

    if (isMutating && requireCsrf) {
      const token = getCsrfToken();
      if (typeof token !== "string" || !token) {
        throw new JarvisApiError("authentication_required", 401);
      }
      headers["X-Jarvis-CSRF"] = token;
    }

    let encodedBody;
    if (body !== undefined) {
      if (typeof Blob !== "undefined" && body instanceof Blob) {
        encodedBody = body;
      } else {
        headers["Content-Type"] = "application/json";
        encodedBody = JSON.stringify(body);
      }
    }

    return fetchImpl(safePath, {
      method: upperMethod,
      credentials: "same-origin",
      cache: "no-store",
      headers,
      body: encodedBody,
    });
  }

  async function request(method, path, options = {}) {
    const response = await performFetch(method, path, options);
    const contentType = response.headers?.get?.("content-type") || "";
    const payload = contentType.includes("application/json")
      ? await response.json().catch(() => ({}))
      : await response.text().catch(() => "");

    if (!response.ok) {
      const errorCode = payload && typeof payload === "object" && typeof payload.error === "string"
        ? payload.error
        : `http_${response.status}`;
      throw new JarvisApiError(errorCode, response.status);
    }
    return payload;
  }

  async function requestBlob(method, path, options = {}) {
    const response = await performFetch(method, path, options);
    if (!response.ok) {
      const contentType = response.headers?.get?.("content-type") || "";
      const payload = contentType.includes("application/json")
        ? await response.json().catch(() => ({}))
        : await response.text().catch(() => "");
      const errorCode = payload && typeof payload === "object" && typeof payload.error === "string"
        ? payload.error
        : `http_${response.status}`;
      throw new JarvisApiError(errorCode, response.status);
    }
    const blob = typeof response.blob === "function"
      ? await response.blob()
      : null;
    return {
      blob,
      backend: response.headers?.get?.("X-Jarvis-Voice-Backend") || "",
      language: response.headers?.get?.("X-Jarvis-Voice-Language") || "",
    };
  }

  return {
    request,

    // Lifecycle
    getLifecycleHealth: () => request("GET", "/api/v1/lifecycle/health"),

    // Session & pairing
    getSession: () => request("GET", "/api/v1/session"),
    pair: (pairingCode) => request("POST", "/api/v1/session/pair", {
      body: { pairing_code: String(pairingCode || "") },
      requireCsrf: false,
    }),
    signOut: () => request("DELETE", "/api/v1/session"),

    // Scope & records
    listWorkspaces: () => request("GET", "/api/v1/workspaces"),
    selectWorkspace: (workspaceId) => request("PUT", "/api/v1/session/workspace", {
      body: { workspace_id: workspaceId },
    }),
    clearWorkspace: () => request("DELETE", "/api/v1/session/workspace"),

    // Projects & Tasks
    listProjects: ({ includeArchived } = {}) => {
      const qs = includeArchived === true ? "?include_archived=true" : "";
      return request("GET", `/api/v1/projects${qs}`);
    },
    getProject: (id) => request("GET", `/api/v1/projects/${encodeURIComponent(id)}`),
    createProject: (body) => request("POST", "/api/v1/projects", { body }),
    discussProject: (body) => request("POST", "/api/v1/projects/discuss", { body }),
    getProjectMemories: (id) =>
      request("GET", `/api/v1/projects/${encodeURIComponent(id)}/memories`),
    addProjectMemory: (id, body) =>
      request("POST", `/api/v1/projects/${encodeURIComponent(id)}/memories`, { body }),
    deleteProjectMemory: (id, memId) =>
      request("DELETE", `/api/v1/projects/${encodeURIComponent(id)}/memories/${encodeURIComponent(memId)}`),
    proposeProjectPlan: (id, body = {}) =>
      request("POST", `/api/v1/projects/${encodeURIComponent(id)}/plan/propose`, { body }),
    approveProjectPlan: async (id, body) => {
      const cleanBody = rejectVoiceAndExtractBody(body, {
        requireConfirmed: true,
        digestKey: "expected_plan_sha256",
      });
      return request("POST", `/api/v1/projects/${encodeURIComponent(id)}/plan/approve`, {
        body: cleanBody,
      });
    },
    listTasks: (limit = 25, offset = 0, options = {}) => {
      const qs = buildQuery([
        ["limit", Number(limit)],
        ["offset", Number(offset)],
        ["include_history", typeof options?.includeHistory === "boolean" ? options.includeHistory : undefined],
        ["include_archived", typeof options?.includeArchived === "boolean" ? options.includeArchived : undefined],
        ["status", options?.status],
      ]);
      return request("GET", `/api/v1/tasks${qs}`);
    },
    getTaskDetail: (id) => request("GET", `/api/v1/tasks/${encodeURIComponent(id)}`),
    getTaskPlans: (id, options = {}) => {
      const qs = buildQuery([
        ["limit", options?.limit],
        ["offset", options?.offset],
        ["revision", options?.revision],
      ]);
      return request("GET", `/api/v1/tasks/${encodeURIComponent(id)}/plans${qs}`);
    },
    getTaskEvents: (id, options = {}) => {
      const qs = buildQuery([
        ["limit", options?.limit],
        ["offset", options?.offset],
      ]);
      return request("GET", `/api/v1/tasks/${encodeURIComponent(id)}/events${qs}`);
    },

    // Memory candidates (fail-closed snapshot review)
    listMemoryCandidates: () => request("GET", "/api/v1/memory-candidates"),
    createMemoryCandidate: (body) =>
      request("POST", "/api/v1/memory-candidates", { body }),
    updateMemoryCandidate: (id, body) =>
      request("PUT", `/api/v1/memory-candidates/${encodeURIComponent(id)}`, { body }),
    decideMemoryCandidate: async (candidateId, decision, payload = {}) => {
      const body = validateMemoryDecisionPayload(candidateId, decision, payload);
      return request("POST", `/api/v1/memory-candidates/${encodeURIComponent(candidateId.trim())}/${decision}`, {
        body,
      });
    },

    // Unified conversation, developer chat & persistent conversation memory
    sendChat: ({ message, mode = "general", voiceMode = false }) => {
      const normalizedMode = mode === "evidence" ? "evidence" : "general";
      return request("POST", "/api/v1/chat", {
        body: {
          message: String(message || ""),
          mode: normalizedMode,
          ...(voiceMode ? { voice_mode: true } : {}),
        },
      });
    },
    sendDeveloperChat: (body) => request("POST", "/api/v1/developer/chat", { body }),
    getConversationMemory: () => request("GET", "/api/v1/conversation-memory"),
    getConversationDetail: (id) =>
      request("GET", `/api/v1/conversation-memory/${encodeURIComponent(id)}`),
    updateConversationMemorySettings: (body) =>
      request("PUT", "/api/v1/conversation-memory/settings", { body }),
    deleteConversation: (id) =>
      request("DELETE", `/api/v1/conversation-memory/conversations/${encodeURIComponent(id)}`),

    // WorkflowSupervisor
    listWorkflows: () => request("GET", "/api/v1/workflows"),
    getWorkflow: (runId) => request("GET", `/api/v1/workflows/${encodeURIComponent(runId)}`),
    createWorkflowFromGoal: (goal, { autoRun = true } = {}) =>
      request("POST", "/api/v1/workflows/from-message", {
        body: { goal: String(goal || ""), auto_run: Boolean(autoRun) },
      }),
    approveWorkflowStep: async ({ workflow, step, confirmed, triggerSource }) => {
      const built = buildWorkflowApprovalPayload({ workflow, step, confirmed, triggerSource });
      if (!built.ok) {
        throw new JarvisApiError(built.error, 403);
      }
      return request("POST", built.url, { body: built.body });
    },
    advanceWorkflow: (runId) =>
      request("POST", `/api/v1/workflows/${encodeURIComponent(runId)}/advance`, { body: {} }),
    workflowAction: (runId, op) => {
      if (!["advance", "pause", "resume", "cancel"].includes(op)) {
        throw new JarvisApiError("invalid_request", 400);
      }
      return request("POST", `/api/v1/workflows/${encodeURIComponent(runId)}/${op}`, { body: {} });
    },

    // Engineering jobs & artifacts
    listEngineeringJobs: () => request("GET", "/api/v1/engineering/jobs"),
    createEngineeringJob: (body) => request("POST", "/api/v1/engineering/jobs", { body }),
    getEngineeringJob: (jobId) =>
      request("GET", `/api/v1/engineering/jobs/${encodeURIComponent(jobId)}`),
    getEngineeringJobEvents: (jobId) =>
      request("GET", `/api/v1/engineering/jobs/${encodeURIComponent(jobId)}/events`),
    getEngineeringArtifacts: (jobId) =>
      request("GET", `/api/v1/engineering/jobs/${encodeURIComponent(jobId)}/artifacts`),
    authorizeEngineeringJob: async ({ job, confirmed, triggerSource }) => {
      const built = buildEngineeringAuthorizationPayload({ job, confirmed, triggerSource });
      if (!built.ok) {
        throw new JarvisApiError(built.error, 403);
      }
      return request("POST", built.url, { body: built.body });
    },
    verifyEngineeringJob: (jobId) =>
      request("POST", `/api/v1/engineering/jobs/${encodeURIComponent(jobId)}/verify`, {
        body: { confirmed: true },
      }),
    cancelEngineeringJob: (jobId) =>
      request("POST", `/api/v1/engineering/jobs/${encodeURIComponent(jobId)}/cancel`, {
        body: { confirmed: true },
      }),

    // Coding file changes & External agents
    getCodingFileChanges: (repoId, limit = 20) => {
      const qs = buildQuery([
        ["repository_id", repoId],
        ["limit", repoId ? Number(limit) : undefined],
      ]);
      return request("GET", `/api/v1/coding/file-changes${qs}`);
    },
    approveCodingFileChange: async (id, body) => {
      const cleanBody = rejectVoiceAndExtractBody(body, {
        requireConfirmed: true,
        digestKey: "patch_sha256",
      });
      return request("POST", `/api/v1/coding/file-changes/${encodeURIComponent(id)}/approve`, {
        body: cleanBody,
      });
    },
    rejectCodingFileChange: async (id, body) => {
      const cleanBody = rejectVoiceAndExtractBody(body, {
        requireConfirmed: true,
        digestKey: "patch_sha256",
      });
      return request("POST", `/api/v1/coding/file-changes/${encodeURIComponent(id)}/reject`, {
        body: cleanBody,
      });
    },
    getExternalAgentProviders: () => request("GET", "/api/v1/external-agents/providers"),
    getExternalAgentSessions: (projectId) => {
      const qs = buildQuery([["project_id", projectId]]);
      return request("GET", `/api/v1/external-agents/sessions${qs}`);
    },
    authorizeExternalAgentSession: async (id, body) => {
      const cleanBody = rejectVoiceAndExtractBody(body, {
        requireConfirmed: true,
        digestKey: "expected_contract_sha256",
      });
      return request("POST", `/api/v1/external-agents/sessions/${encodeURIComponent(id)}/authorize`, {
        body: cleanBody,
      });
    },

    // Repositories, M12-D Knowledge, Skills & GitHub
    listRepositories: () => request("GET", "/api/v1/developer/repositories"),
    getRepositoryGraph: (id, limit = 150) =>
      request("GET", `/api/v1/developer/repositories/${encodeURIComponent(id)}/graph?limit=${Number(limit)}`),
    getRepositoryFiles: (id, q = "") =>
      request("GET", `/api/v1/developer/repositories/${encodeURIComponent(id)}/files?q=${encodeURIComponent(String(q || ""))}`),
    getRepositoryCommits: (id) =>
      request("GET", `/api/v1/developer/repositories/${encodeURIComponent(id)}/commits`),
    getM12dReports: (projectId) => {
      const qs = buildQuery([["project_id", projectId]]);
      return request("GET", `/api/v1/m12d/reports${qs}`);
    },
    getM12dWebsiteTargets: () => request("GET", "/api/v1/m12d/website-targets"),
    listSkills: ({ includePending } = {}) => {
      const qs = typeof includePending === "boolean"
        ? `?include_pending=${includePending ? "true" : "false"}`
        : "";
      return request("GET", `/api/v1/m12d/skills${qs}`);
    },
    getSkillDetail: (id) => request("GET", `/api/v1/m12d/skills/${encodeURIComponent(id)}`),
    approveSkill: async (id, body) => {
      const cleanBody = rejectVoiceAndExtractBody(body, {
        requireConfirmed: true,
        digestKey: "expected_sha256",
      });
      return request("POST", `/api/v1/m12d/skills/${encodeURIComponent(id)}/approve`, {
        body: cleanBody,
      });
    },
    revokeSkill: (id) =>
      request("POST", `/api/v1/m12d/skills/${encodeURIComponent(id)}/revoke`, { body: {} }),
    getGitHubStatus: () => request("GET", "/api/v1/github/status"),
    getGitHubRepositories: () => request("GET", "/api/v1/github/repositories"),

    // Local intelligence, voice & proactivity
    getIntelligenceStatus: () => request("GET", "/api/v1/intelligence/status"),
    getVoiceStatus: () => request("GET", "/api/v1/voice/status"),
    transcribeVoice: (wavBlob, language = "auto") =>
      request("POST", "/api/v1/voice/transcribe", {
        body: wavBlob,
        headers: {
          "Content-Type": "audio/wav",
          "X-Jarvis-Voice-Language": normalizeVoiceLanguage(language),
        },
      }),
    synthesizeVoice: ({ text, language = "auto" } = {}) =>
      requestBlob("POST", "/api/v1/voice/synthesize", {
        body: {
          text: String(text || ""),
          language: normalizeVoiceLanguage(language),
        },
      }),
    getProactivity: () => request("GET", "/api/v1/proactivity"),
    updateProactivityPreferences: (body) =>
      request("PUT", "/api/v1/proactivity/preferences", { body }),
    decideProactivitySuggestion: (id, action, body = {}) => {
      if (!["accept", "dismiss", "snooze"].includes(action)) {
        throw new JarvisApiError("invalid_request", 400);
      }
      const payload = action === "snooze" ? body : {};
      return request("POST", `/api/v1/proactivity/suggestions/${encodeURIComponent(id)}/${action}`, {
        body: payload,
      });
    },

    // Personal assistant
    getPersonalTasks: () => request("GET", "/api/v1/personal/tasks"),
    createPersonalTask: (body) => request("POST", "/api/v1/personal/tasks", { body }),
    completePersonalTask: (id) =>
      request("POST", `/api/v1/personal/tasks/${encodeURIComponent(id)}/complete`, { body: {} }),
    getPersonalReminders: () => request("GET", "/api/v1/personal/reminders"),
    ackPersonalReminder: (id) =>
      request("POST", `/api/v1/personal/reminders/${encodeURIComponent(id)}/ack`, { body: {} }),
    getPersonalFolders: () => request("GET", "/api/v1/personal/folders"),
    getPersonalPreferences: () => request("GET", "/api/v1/personal/preferences"),
    updatePersonalPreferences: (body) =>
      request("POST", "/api/v1/personal/preferences", { body }),
    confirmPersonalAction: async (id, body) => {
      const cleanBody = rejectVoiceAndExtractBody(body, {
        requireConfirmed: true,
        digestKey: "sha256",
      });
      return request("POST", `/api/v1/personal/actions/${encodeURIComponent(id)}/confirm`, {
        body: cleanBody,
      });
    },
    cancelPersonalAction: (id) =>
      request("POST", `/api/v1/personal/actions/${encodeURIComponent(id)}/cancel`, { body: {} }),
  };
}
