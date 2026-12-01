import { URL } from "node:url";

export type Session = { cookie: string; csrf: string };
export type Workspace = { id: string; name: string; kind: string };
export type Citation = { relative_path: string; start_line: number; end_line: number; excerpt?: string };
export type Reply = { reply: string; citations?: Citation[]; outcome?: string };
export type ApiError = Error & { status?: number; code?: string };

export function boundedContext(value: string, configuredLimit: number): string {
  return value.slice(0, Math.min(20_000, Math.max(0, configuredLimit)));
}

export function validateCitation(value: unknown): value is Citation {
  if (!value || typeof value !== "object") return false;
  const citation = value as Partial<Citation>;
  const path = citation.relative_path;
  return typeof path === "string" && path.length > 0 && path.length <= 500 &&
    !path.startsWith("/") && !/^[A-Za-z]:/.test(path) && !path.includes("\\") &&
    !/[\u0000-\u001f<>:"|?*]/.test(path) &&
    path.split("/").every(part => part !== "" && part !== "." && part !== "..") &&
    Number.isSafeInteger(citation.start_line) && Number.isSafeInteger(citation.end_line) &&
    (citation.start_line as number) >= 1 && (citation.end_line as number) >= (citation.start_line as number) &&
    (citation.end_line as number) <= 100_000 &&
    (citation.excerpt === undefined || (typeof citation.excerpt === "string" && citation.excerpt.length <= 1400));
}

export function validateBackendUrl(value: string): string {
  let url: URL;
  try { url = new URL(value); } catch { throw new Error("Backend URL is invalid."); }
  if (url.protocol !== "http:" || !["127.0.0.1", "[::1]"].includes(url.hostname) ||
      url.username || url.password || url.pathname !== "/" || url.search || url.hash) {
    throw new Error("Jarvis accepts only plain HTTP numeric loopback URLs (127.0.0.1 or ::1).");
  }
  return url.origin;
}

export class JarvisApi {
  constructor(private readonly base: string, private session?: Session,
              private readonly fetcher: typeof fetch = fetch) {}

  setSession(session?: Session): void { this.session = session; }
  getSession(): Session | undefined { return this.session; }

  async request<T>(path: string, options: { method?: string; body?: unknown; signal?: AbortSignal } = {}): Promise<T> {
    const allowed = path === "/health" ||
      ["/api/v1/session", "/api/v1/session/pair", "/api/v1/session/workspace", "/api/v1/workspaces", "/api/v1/chat", "/api/v1/developer/chat", "/api/v1/developer/repositories"].includes(path) ||
      /^\/api\/v1\/developer\/repositories\/[A-Za-z0-9_-]+\/(?:files|commits|graph|changes)(?:\?.*)?$/.test(path) ||
      /^\/api\/v1\/github\/[A-Za-z0-9_./?=&%-]+$/.test(path) ||
      /^\/api\/v1\/coding\/file-changes(?:\?.*)?$/.test(path) ||
      /^\/api\/v1\/coding\/file-changes\/[0-9a-f]{32}(?:\/(?:preview|approve|reject))?(?:\?.*)?$/.test(path);
    if (!allowed || path.includes("..") || !allowedMethod(path, options.method ?? "GET")) throw new Error("Unsupported Jarvis API path or method.");
    const headers: Record<string, string> = { "Accept": "application/json", "Origin": this.base };
    if (options.body !== undefined) headers["Content-Type"] = "application/json";
    if (this.session) {
      headers["Cookie"] = this.session.cookie;
      if (options.method && options.method !== "GET") headers["X-Jarvis-CSRF"] = this.session.csrf;
    }
    let response: Response;
    try {
      response = await this.fetcher(`${this.base}${path}`, {
        method: options.method ?? "GET", headers,
        body: options.body === undefined ? undefined : JSON.stringify(options.body),
        signal: options.signal, redirect: "error", credentials: "omit",
      });
    } catch (e) {
      if ((e as Error).name === "AbortError") throw e;
      throw Object.assign(new Error("Jarvis backend is disconnected."), { code: "disconnected" });
    }
    const raw = await readBoundedText(response, 1_000_000);
    let data: Record<string, unknown> = {};
    try { data = raw ? JSON.parse(raw) as Record<string, unknown> : {}; } catch { throw new Error("Jarvis returned an invalid response."); }
    if (!response.ok) {
      const code = typeof data.error === "string" ? data.error : "request_failed";
      throw Object.assign(new Error(messageFor(response.status, code)), { status: response.status, code }) as ApiError;
    }
    return data as T;
  }

  async pair(code: string): Promise<Session> {
    const response = await this.fetcher(`${this.base}/api/v1/session/pair`, {
      method: "POST", headers: { "Accept": "application/json", "Content-Type": "application/json", "Origin": this.base },
      body: JSON.stringify({ pairing_code: code }), redirect: "error", credentials: "omit",
    });
    const pairText = await readBoundedText(response, 16_384);
    let data: { csrf_token?: unknown; error?: unknown };
    try { data = JSON.parse(pairText) as typeof data; } catch { throw new Error("Jarvis returned an invalid pairing response."); }
    if (!response.ok) throw Object.assign(new Error(messageFor(response.status, String(data.error ?? "pairing_rejected"))), { status: response.status });
    if (typeof data.csrf_token !== "string" || !data.csrf_token) throw new Error("Pairing response was incomplete.");
    const cookieHeader = response.headers.get("set-cookie");
    if (!cookieHeader) throw new Error("Backend did not issue an authenticated session cookie.");
    const match = /(?:^|,\s*)jarvis_local_session=([^;,\s]+)/.exec(cookieHeader);
    if (!match) throw new Error("Backend session cookie was not recognized.");
    return { cookie: `jarvis_local_session=${match[1]}`, csrf: data.csrf_token };
  }
}

function allowedMethod(path: string, method: string): boolean {
  const route = path.split("?", 1)[0];
  if (route === "/health" || route === "/api/v1/workspaces" || route === "/api/v1/developer/repositories" ||
      route.startsWith("/api/v1/developer/repositories/") || route.startsWith("/api/v1/github/")) return method === "GET";
  if (route === "/api/v1/session") return method === "GET" || method === "DELETE";
  if (route === "/api/v1/session/pair" || route === "/api/v1/chat" || route === "/api/v1/developer/chat") return method === "POST";
  if (route === "/api/v1/session/workspace") return method === "PUT" || method === "DELETE";
  if (route === "/api/v1/coding/file-changes") return method === "GET" || method === "POST";
  if (/^\/api\/v1\/coding\/file-changes\/[0-9a-f]{32}$/.test(route) ||
      /^\/api\/v1\/coding\/file-changes\/[0-9a-f]{32}\/preview$/.test(route)) return method === "GET";
  if (/^\/api\/v1\/coding\/file-changes\/[0-9a-f]{32}\/(?:approve|reject)$/.test(route)) return method === "POST";
  return false;
}

async function readBoundedText(response: Response, maxBytes: number): Promise<string> {
  const advertised = Number(response.headers.get("content-length") ?? 0);
  if (advertised > maxBytes) throw new Error("Jarvis response exceeded the client limit.");
  if (!response.body) return "";
  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > maxBytes) { await reader.cancel(); throw new Error("Jarvis response exceeded the client limit."); }
    chunks.push(value);
  }
  const joined = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) { joined.set(chunk, offset); offset += chunk.byteLength; }
  return new TextDecoder("utf-8", { fatal: true }).decode(joined);
}

function messageFor(status: number, code: string): string {
  if (status === 401) return "Jarvis session expired or pairing was rejected. Pair again.";
  if (status === 403 || status === 404) return "Jarvis denied access to this workspace or resource.";
  if (status === 409) return "Jarvis requires an available model, selected workspace, or idle chat session.";
  if (status === 423) return "This operation is disabled by the production security gate.";
  if (status === 503 && code === "feature_unavailable") return "This Jarvis feature is unavailable.";
  if (status === 503 && code === "insufficient_ram") return "Not enough free system RAM to load or run the local Jarvis model (resource admission denied).";
  if (status === 503 && code === "insufficient_vram") return "Not enough free GPU VRAM to load the local Jarvis model (resource admission denied).";
  if (status === 503 && code === "external_gpu_conflict") return "Another GPU application is occupying VRAM; Jarvis blocked model loading to protect it.";
  if (status === 503 && code === "model_load_failed") return "Jarvis failed to load the configured local model.";
  if (status === 503 && code === "model_not_installed") return "The configured Jarvis model is not installed or unsupported.";
  if (status === 503 && code === "model_unavailable") return "The local model runtime is unreachable or unavailable.";
  if (status === 504) return "The local Jarvis model request timed out.";
  if (status === 503) return "Jarvis service or configured model is unavailable.";
  return `Jarvis request failed (${status}, ${code}).`;
}
