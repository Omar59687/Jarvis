import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { boundedContext, JarvisApi, validateBackendUrl, validateCitation } from "./api";

test("only numeric loopback HTTP endpoints are accepted", () => {
  assert.equal(validateBackendUrl("http://127.0.0.1:8765"), "http://127.0.0.1:8765");
  assert.equal(validateBackendUrl("http://[::1]:8765"), "http://[::1]:8765");
  for (const url of ["http://localhost:8765", "https://127.0.0.1", "http://127.0.0.2", "http://127.0.0.1/x", "http://user@127.0.0.1"]) {
    assert.throws(() => validateBackendUrl(url));
  }
});

test("authenticated writes carry session cookie and CSRF; caller identity is never added", async () => {
  let observed: RequestInit | undefined;
  const api = new JarvisApi("http://127.0.0.1:8765", { cookie: "jarvis_local_session=opaque", csrf: "csrf" },
    async (_input, init) => { observed = init; return new Response("{}", { status: 200 }); });
  await api.request("/api/v1/session/workspace", { method: "PUT", body: { workspace_id: "authorized" } });
  const headers = observed!.headers as Record<string, string>;
  assert.equal(headers.Cookie, "jarvis_local_session=opaque");
  assert.equal(headers["X-Jarvis-CSRF"], "csrf");
  assert.equal(headers.Origin, "http://127.0.0.1:8765");
  assert.deepEqual(JSON.parse(String(observed!.body)), { workspace_id: "authorized" });
});

test("proposal preview and approval paths are narrowly allowed and CSRF-bound", async () => {
  const observed: RequestInit[] = [];
  const api = new JarvisApi("http://127.0.0.1:8765", { cookie: "jarvis_local_session=opaque", csrf: "csrf" },
    async (_input, init) => { observed.push(init ?? {}); return new Response("{}", { status: 200 }); });
  await api.request("/api/v1/coding/file-changes/0123456789abcdef0123456789abcdef/preview?path=src%2Fmain.py");
  await api.request("/api/v1/coding/file-changes/0123456789abcdef0123456789abcdef/approve", { method: "POST", body: { confirmed: true } });
  assert.equal((observed[1].headers as Record<string, string>)["X-Jarvis-CSRF"], "csrf");
  await assert.rejects(api.request("/api/v1/coding/file-changes/not-a-proposal/approve", { method: "POST", body: {} }), /Unsupported/);
  await assert.rejects(api.request("/api/v1/coding/file-changes/0123456789abcdef0123456789abcdef/approve"), /Unsupported/);
});

test("redirects and cross-workspace endpoint paths are rejected; abort propagates", async () => {
  const api = new JarvisApi("http://127.0.0.1:8765", undefined, async () => { throw new TypeError("redirect"); });
  await assert.rejects(api.request("/api/v1/workspaces"), /disconnected/);
  await assert.rejects(api.request("/api/v1/other-workspace/data"), /Unsupported/);
  const abort = new AbortController(); abort.abort();
  const aborting = new JarvisApi("http://127.0.0.1:8765", undefined,
    async () => { const e = new Error("aborted"); e.name = "AbortError"; throw e; });
  await assert.rejects(aborting.request("/api/v1/chat", { method: "POST", body: { message: "x" }, signal: abort.signal }), { name: "AbortError" });
});

test("selected context is bounded by configured limit and hard cap", () => {
  assert.equal(boundedContext("x".repeat(30_000), 5000).length, 5000);
  assert.equal(boundedContext("x".repeat(30_000), 50_000).length, 20_000);
  assert.equal(boundedContext("x".repeat(30_000), 500).length, 500);
});

test("source citations require normalized repository-relative paths and valid lines", () => {
  assert.equal(validateCitation({ relative_path: "src/file.py", start_line: 4, end_line: 6, excerpt: "x" }), true);
  assert.equal(validateCitation({ relative_path: "../secret", start_line: 1, end_line: 2 }), false);
  assert.equal(validateCitation({ relative_path: "C:/secret", start_line: 1, end_line: 2 }), false);
  assert.equal(validateCitation({ relative_path: "src/file.py", start_line: 0, end_line: 2 }), false);
});

test("malformed or untrusted response bodies are not treated as success", async () => {
  const api = new JarvisApi("http://127.0.0.1:8765", undefined,
    async () => new Response("<script>bad</script>", { status: 200 }));
  await assert.rejects(api.request("/api/v1/chat", { method: "POST", body: { message: "x" } }), /invalid response/);
});

test("sidebar view is declared as a webview matching registerWebviewViewProvider", () => {
  const root = join(__dirname, "..");
  const manifest = JSON.parse(readFileSync(join(root, "package.json"), "utf8")) as {
    main?: string;
    activationEvents?: string[];
    contributes?: { views?: { jarvis?: Array<{ id?: string; type?: string }> } };
  };
  const sidebar = manifest.contributes?.views?.jarvis?.find(v => v.id === "jarvis.sidebar");
  assert.ok(sidebar, "jarvis.sidebar view contribution must exist");
  assert.equal(sidebar.type, "webview");
  assert.ok(manifest.activationEvents?.includes("onView:jarvis.sidebar"));
  assert.equal(manifest.main, "./out/extension.js");
  const entry = readFileSync(join(root, "out", "extension.js"), "utf8");
  assert.match(entry, /registerWebviewViewProvider\("jarvis\.sidebar"/);
});

test("sidebar chat uses general mode, selection uses selected_code, repo Q&A uses developer chat", () => {
  const root = join(__dirname, "..");
  const entry = readFileSync(join(root, "out", "extension.js"), "utf8");
  assert.match(entry, /mode:\s*"general"/);
  assert.match(entry, /mode:\s*"selected_code"/);
  assert.match(entry, /selected_context:\s*\{/);
  assert.match(entry, /"\/api\/v1\/developer\/chat"/);
});

test("resource admission and model lifecycle 503/504 errors produce distinct actionable messages", async () => {
  const cases: Array<[number, string, RegExp]> = [
    [503, "insufficient_ram", /free system RAM/i],
    [503, "insufficient_vram", /free GPU VRAM/i],
    [503, "external_gpu_conflict", /Another GPU application/i],
    [503, "model_load_failed", /failed to load/i],
    [503, "model_unavailable", /unreachable or unavailable/i],
    [504, "generation_timeout", /timed out/i],
  ];
  for (const [status, code, pattern] of cases) {
    const api = new JarvisApi("http://127.0.0.1:8765", undefined,
      async () => new Response(JSON.stringify({ error: code }), { status }));
    await assert.rejects(api.request("/api/v1/chat", { method: "POST", body: { mode: "general", message: "hi" } }), pattern);
  }
});
