/**
 * Same-origin /api/v1/* adapter for the Jarvis V1 Unified Conversational Shell.
 *
 * Security invariants:
 * - Only same-origin relative /api/v1/... URLs are allowed (fails closed otherwise).
 * - credentials: "same-origin" and cache: "no-store" on every request.
 * - Attaches X-Jarvis-CSRF on all mutating methods (POST/PUT/DELETE/PATCH)
 *   except /api/v1/session/pair.
 * - Approval calls run fail-closed payload builders before issuing fetch().
 */

import {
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

export function createV1Api({ fetchImpl = globalThis.fetch, getCsrfToken = () => null } = {}) {
  if (typeof fetchImpl !== "function") {
    throw new TypeError("fetch implementation is required");
  }

  async function request(method, path, { body, headers: extraHeaders, requireCsrf = true } = {}) {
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

    const response = await fetchImpl(safePath, {
      method: upperMethod,
      credentials: "same-origin",
      cache: "no-store",
      headers,
      body: encodedBody,
    });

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

  return {
    request,

    // Session & pairing
    getSession: () => request("GET", "/api/v1/session"),
    pair: (pairingCode) => request("POST", "/api/v1/session/pair", {
      body: { pairing_code: String(pairingCode || "") },
      requireCsrf: false,
    }),
    signOut: () => request("DELETE", "/api/v1/session"),

    // Scope & records (zero manual IDs required by users)
    listWorkspaces: () => request("GET", "/api/v1/workspaces"),
    selectWorkspace: (workspaceId) => request("PUT", "/api/v1/session/workspace", {
      body: { workspace_id: workspaceId },
    }),
    clearWorkspace: () => request("DELETE", "/api/v1/session/workspace"),
    listProjects: () => request("GET", "/api/v1/projects"),
    listRepositories: () => request("GET", "/api/v1/developer/repositories"),
    listSkills: () => request("GET", "/api/v1/m12d/skills"),
    listTasks: (limit = 25, offset = 0) =>
      request("GET", `/api/v1/tasks?limit=${Number(limit)}&offset=${Number(offset)}`),
    listMemoryCandidates: () => request("GET", "/api/v1/memory-candidates"),
    decideMemoryCandidate: (candidateId, action, body = {}) => {
      if (action !== "approve" && action !== "reject") {
        throw new JarvisApiError("invalid_request", 400);
      }
      return request("POST", `/api/v1/memory-candidates/${encodeURIComponent(candidateId)}/${action}`, {
        body,
      });
    },

    // Unified conversation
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
    workflowAction: (runId, op) => {
      if (!["advance", "pause", "resume", "cancel"].includes(op)) {
        throw new JarvisApiError("invalid_request", 400);
      }
      return request("POST", `/api/v1/workflows/${encodeURIComponent(runId)}/${op}`, { body: {} });
    },

    // Engineering jobs & artifacts
    listEngineeringJobs: () => request("GET", "/api/v1/engineering/jobs"),
    getEngineeringJob: (jobId) =>
      request("GET", `/api/v1/engineering/jobs/${encodeURIComponent(jobId)}`),
    getEngineeringArtifacts: (jobId) =>
      request("GET", `/api/v1/engineering/jobs/${encodeURIComponent(jobId)}/artifacts`),
    authorizeEngineeringJob: async ({ job, confirmed, triggerSource }) => {
      const built = buildEngineeringAuthorizationPayload({ job, confirmed, triggerSource });
      if (!built.ok) {
        throw new JarvisApiError(built.error, 403);
      }
      return request("POST", built.url, { body: built.body });
    },
    cancelEngineeringJob: (jobId) =>
      request("POST", `/api/v1/engineering/jobs/${encodeURIComponent(jobId)}/cancel`, { body: {} }),

    // Local intelligence, voice & proactivity
    getIntelligenceStatus: () => request("GET", "/api/v1/intelligence/status"),
    getVoiceStatus: () => request("GET", "/api/v1/voice/status"),
    transcribeVoice: (wavBlob, language = "auto") =>
      request("POST", "/api/v1/voice/transcribe", {
        body: wavBlob,
        headers: {
          "Content-Type": "audio/wav",
          "X-Jarvis-Voice-Language": language === "ar" ? "ar" : language === "en" ? "en" : "auto",
        },
      }),
    getProactivity: () => request("GET", "/api/v1/proactivity"),
  };
}
