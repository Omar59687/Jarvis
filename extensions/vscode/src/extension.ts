import * as vscode from "vscode";
import { randomUUID } from "node:crypto";
import { boundedContext, JarvisApi, Reply, Session, validateBackendUrl, validateCitation, Workspace } from "./api";

const SECRET_KEY = "jarvis.session.v1";

export function activate(context: vscode.ExtensionContext): void {
  const api = createApi(context);
  const provider = new SidebarProvider(context, api);
  const previewProvider = new ProposalPreviewProvider();
  context.subscriptions.push(
    vscode.window.registerWebviewViewProvider("jarvis.sidebar", provider, { webviewOptions: { retainContextWhenHidden: true } }),
    vscode.workspace.registerTextDocumentContentProvider("jarvis-proposal", previewProvider),
    vscode.commands.registerCommand("jarvis.pair", () => pair(context, api, provider)),
    vscode.commands.registerCommand("jarvis.selectWorkspace", () => selectWorkspace(api, provider)),
    vscode.commands.registerCommand("jarvis.explainSelection", () => explain(api, "Explain this explicitly selected code. Use only the provided context; cite source lines when available.")),
    vscode.commands.registerCommand("jarvis.askJarvis", () => explain(api)),
    vscode.commands.registerCommand("jarvis.searchRepository", () => searchRepository(api)),
    vscode.commands.registerCommand("jarvis.askRepository", () => askRepository(api)),
    vscode.commands.registerCommand("jarvis.browseGithub", () => browseGithub(api)),
    vscode.commands.registerCommand("jarvis.proposeChange", () => proposeChange(api, previewProvider)),
    vscode.commands.registerCommand("jarvis.reviewProposal", () => reviewProposal(api, previewProvider)),
    vscode.commands.registerCommand("jarvis.cancel", () => provider.cancel()),
    vscode.commands.registerCommand("jarvis.disconnect", () => disconnect(context, api, provider)),
  );
}

function createApi(context: vscode.ExtensionContext): JarvisApi {
  const base = validateBackendUrl(vscode.workspace.getConfiguration("jarvis").get("backendUrl", "http://127.0.0.1:8765"));
  const api = new JarvisApi(base);
  void context.secrets.get(SECRET_KEY).then(value => {
    if (!value) return;
    try {
      const session = JSON.parse(value) as Session;
      if (typeof session.cookie === "string" && typeof session.csrf === "string") api.setSession(session);
    } catch { void context.secrets.delete(SECRET_KEY); }
  });
  return api;
}

async function pair(context: vscode.ExtensionContext, api: JarvisApi, provider: SidebarProvider): Promise<void> {
  const backend = await api.request<{ status?: string }>("/health").catch(() => undefined);
  if (!backend || backend.status !== "ok") { provider.notice("Jarvis backend is disconnected."); return; }
  const code = await vscode.window.showInputBox({ prompt: "Enter the one-time pairing code shown by your running Jarvis backend", password: true, ignoreFocusOut: true, validateInput: v => v.trim().length > 0 && v.length <= 256 ? undefined : "Enter a valid pairing code." });
  if (!code) return;
  try {
    const session = await api.pair(code.trim());
    api.setSession(session);
    await context.secrets.store(SECRET_KEY, JSON.stringify(session));
    provider.notice("Paired securely with Jarvis.");
    await provider.refresh();
  } catch (e) { provider.notice(errorText(e)); }
}

async function disconnect(context: vscode.ExtensionContext, api: JarvisApi, provider: SidebarProvider): Promise<void> {
  try {
    if (api.getSession()) await api.request("/api/v1/session", { method: "DELETE" });
    provider.notice("Jarvis session revoked.");
  } catch (e) { provider.notice(`Local credentials cleared; backend revocation could not be confirmed: ${errorText(e)}`); }
  finally { api.setSession(undefined); await context.secrets.delete(SECRET_KEY); }
}

async function selectWorkspace(api: JarvisApi, provider: SidebarProvider): Promise<void> {
  if (!vscode.workspace.isTrusted) { provider.notice("Trust this VS Code workspace before selecting a Jarvis workspace."); return; }
  try {
    const result = await api.request<{ workspaces: Workspace[] }>("/api/v1/workspaces");
    const rows = Array.isArray(result.workspaces) ? result.workspaces : [];
    if (!rows.length) { provider.notice("No workspaces are authorized for this paired principal."); return; }
    const picked = await vscode.window.showQuickPick(rows.map(w => ({ label: w.name, description: w.kind, detail: w.id })), { placeHolder: "Select an authorized Jarvis workspace" });
    if (!picked) return;
    await api.request("/api/v1/session/workspace", { method: "PUT", body: { workspace_id: picked.detail } });
    provider.notice(`Selected authorized workspace: ${picked.label}`);
    await provider.refresh();
  } catch (e) { provider.notice(errorText(e)); }
}

async function explain(api: JarvisApi, instruction?: string): Promise<void> {
  if (!vscode.workspace.isTrusted) { void vscode.window.showWarningMessage("Trust this VS Code workspace before sending selected source to Jarvis."); return; }
  const editor = vscode.window.activeTextEditor;
  if (!editor || editor.selection.isEmpty) { void vscode.window.showInformationMessage("Select code first; Jarvis never uploads the entire file automatically."); return; }
  const cap = vscode.workspace.getConfiguration("jarvis").get<number>("maxContextCharacters", 12000);
  const relative = vscode.workspace.asRelativePath(editor.document.uri, false).replace(/\\/g, "/");
  const fallbackName = relative.split("/").pop() || "selection.txt";
  const safePath = isSafeRepositoryPath(relative) ? relative : (isSafeRepositoryPath(fallbackName) ? fallbackName : "selection.txt");
  const question = instruction ?? await vscode.window.showInputBox({ prompt: "Ask Jarvis about the selected text", placeHolder: "What would you like to know?", ignoreFocusOut: true, validateInput: v => v.length <= 500 ? undefined : "Keep the question under 500 characters." });
  if (!question) return;
  const selected = boundedContext(editor.document.getText(editor.selection), Math.min(cap, 12000));
  if (!selected.trim()) { void vscode.window.showInformationMessage("Select non-empty code first; Jarvis never uploads the entire file automatically."); return; }
  const apiBase = api;
  const controller = new AbortController();
  try {
    const result = await apiBase.request<Reply>("/api/v1/chat", {
      method: "POST",
      body: {
        mode: "selected_code",
        message: question.trim().slice(0, 500),
        selected_context: {
          relative_path: safePath,
          start_line: editor.selection.start.line + 1,
          end_line: editor.selection.end.line + 1,
          code: selected,
        },
      },
      signal: controller.signal,
    });
    void vscode.window.showInformationMessage(result.reply.slice(0, 1000), "Open Answer").then(choice => {
      if (choice === "Open Answer") void vscode.workspace.openTextDocument({ content: formatReply(result), language: "markdown" }).then(vscode.window.showTextDocument);
    });
  } catch (e) { void vscode.window.showErrorMessage(errorText(e)); }
}

async function searchRepository(api: JarvisApi): Promise<void> {
  if (!vscode.workspace.isTrusted) { void vscode.window.showWarningMessage("Workspace Trust is required."); return; }
  try {
    const response = await api.request<{ repositories: Array<{ id: string; name: string }> }>("/api/v1/developer/repositories");
    const repos = Array.isArray(response.repositories) ? response.repositories : [];
    if (!repos.length) { void vscode.window.showInformationMessage("No authorized, registered repositories in the selected Jarvis workspace."); return; }
    const selected = await vscode.window.showQuickPick(repos.map(r => ({ label: r.name, description: r.id })), { placeHolder: "Select an authorized registered repository" });
    if (!selected) return;
    const query = await vscode.window.showInputBox({ prompt: "Search indexed repository evidence", placeHolder: "Search terms", ignoreFocusOut: true });
    if (!query?.trim()) return;
    const results = await api.request<{ results: Array<{ relative_path: string; start_line: number; end_line: number; excerpt: string }> }>(`/api/v1/developer/repositories/${encodeURIComponent(selected.description!)}/files?q=${encodeURIComponent(query.trim())}`);
    const lines = (results.results ?? []).map(r => `${r.relative_path}:${r.start_line}-${r.end_line}\n${r.excerpt}`);
    const doc = await vscode.workspace.openTextDocument({ content: lines.join("\n\n---\n\n") || "No source-grounded matches.", language: "markdown" });
    void vscode.window.showTextDocument(doc);
  } catch (e) { void vscode.window.showErrorMessage(errorText(e)); }
}

async function askRepository(api: JarvisApi): Promise<void> {
  if (!vscode.workspace.isTrusted) { void vscode.window.showWarningMessage("Workspace Trust is required."); return; }
  try {
    const response = await api.request<{ repositories: Array<{ id: string; name: string }> }>("/api/v1/developer/repositories");
    const selected = await vscode.window.showQuickPick((response.repositories ?? []).map(r => ({ label: r.name, description: r.id })), { placeHolder: "Choose an authorized, registered repository" });
    if (!selected?.description) return;
    const message = await vscode.window.showInputBox({ prompt: "Ask a source-grounded question about this registered repository", ignoreFocusOut: true, validateInput: v => v.trim().length > 0 && v.length <= 1000 ? undefined : "Enter a question of 1–1,000 characters." });
    if (!message) return;
    const answer = await api.request<Reply>("/api/v1/developer/chat", {
      method: "POST", body: { repository_id: selected.description, message: message.trim() },
    });
    const document = await vscode.workspace.openTextDocument({ content: safeText(formatReply(answer)).slice(0, 20_000), language: "markdown" });
    void vscode.window.showTextDocument(document, { preview: true });
  } catch (e) { void vscode.window.showErrorMessage(errorText(e)); }
}

async function browseGithub(api: JarvisApi): Promise<void> {
  if (!vscode.workspace.isTrusted) { void vscode.window.showWarningMessage("Workspace Trust is required."); return; }
  try {
    const response = await api.request<{ repositories: Array<{ id: number; full_name: string; private: boolean }> }>("/api/v1/github/repositories");
    const repos = Array.isArray(response.repositories) ? response.repositories : [];
    const selected = await vscode.window.showQuickPick(repos.map(r => ({ label: r.full_name, description: `ID ${r.id}${r.private ? " · private" : ""}`, id: r.id })), { placeHolder: "Select an authorized GitHub repository (read-only)" });
    if (!selected) return;
    const kind = await vscode.window.showQuickPick([
      { label: "Pull requests", route: "pulls", key: "pull_requests" },
      { label: "Issues", route: "issues", key: "issues" },
      { label: "Commits", route: "commits", key: "commits" },
      { label: "Branches", route: "branches", key: "branches" },
      { label: "CI workflow runs", route: "actions/runs", key: "workflow_runs" },
      { label: "CI check runs for a commit", route: "checks", key: "check_runs" },
      { label: "Repository metadata", route: "", key: "" },
    ], { placeHolder: "Choose read-only evidence" });
    if (!kind) return;
    let route = kind.route;
    if (route === "checks") {
      const sha = await vscode.window.showInputBox({ prompt: "Enter a commit SHA", validateInput: v => /^[0-9a-f]{40,64}$/i.test(v) ? undefined : "Enter a 40–64 character commit SHA." });
      if (!sha) return;
      route = `checks/${sha}`;
    }
    const data = await api.request<Record<string, unknown>>(`/api/v1/github/repositories/${selected.id}${route ? `/${route}` : ""}`);
    const items = kind.key ? data[kind.key] : data;
    const doc = await vscode.workspace.openTextDocument({ content: JSON.stringify(items, null, 2).slice(0, 100_000), language: "json" });
    void vscode.window.showTextDocument(doc, { preview: true });
  } catch (e) { void vscode.window.showErrorMessage(errorText(e)); }
}

type Proposal = {
  id: string; repository_id: string; base_commit: string; patch_sha256: string;
  status: string; diff: string; operations: Array<{ path: string; operation: string }>;
};
type FilePreview = {
  proposal_id: string; patch_sha256: string; path: string; operation: string;
  before_content: string | null; after_content: string | null;
};

async function proposeChange(api: JarvisApi, previews: ProposalPreviewProvider): Promise<void> {
  if (!vscode.workspace.isTrusted) { void vscode.window.showWarningMessage("Workspace Trust is required."); return; }
  const editor = vscode.window.activeTextEditor;
  if (!editor || editor.selection.isEmpty) { void vscode.window.showInformationMessage("Select code before proposing a repository change."); return; }
  const pathGuess = vscode.workspace.asRelativePath(editor.document.uri, false).replace(/\\/g, "/");
  const repos = await api.request<{ repositories: Array<{ id: string; name: string }> }>("/api/v1/developer/repositories").catch(e => {
    void vscode.window.showErrorMessage(errorText(e)); return undefined;
  });
  if (!repos) return;
  const repo = await vscode.window.showQuickPick((repos.repositories ?? []).map(r => ({ label: r.name, description: r.id })), { placeHolder: "Choose an authorized, registered repository" });
  if (!repo?.description) return;
  const path = await vscode.window.showInputBox({
    prompt: "Confirm the selected file's path relative to the registered repository",
    value: pathGuess, ignoreFocusOut: true,
    validateInput: value => isSafeRepositoryPath(value) ? undefined : "Use a normalized repository-relative path without '..', absolute roots, or backslashes.",
  });
  if (!path) return;
  const request = await vscode.window.showInputBox({
    prompt: "Describe the proposed change (Jarvis will create a review-only proposal)",
    ignoreFocusOut: true,
    validateInput: value => value.trim().length > 0 && value.length <= 500 ? undefined : "Enter a request of 1–500 characters.",
  });
  if (!request) return;
  try {
    const result = await api.request<{ id: string }>("/api/v1/coding/file-changes", {
      method: "POST", body: { repository_id: repo.description, request: request.trim(), paths: [path] },
    });
    if (!/^[0-9a-f]{32}$/.test(result.id)) throw new Error("Jarvis returned an invalid proposal reference.");
    await reviewProposalById(api, previews, result.id);
  } catch (e) { void vscode.window.showErrorMessage(errorText(e)); }
}

async function reviewProposal(api: JarvisApi, previews: ProposalPreviewProvider): Promise<void> {
  const id = await vscode.window.showInputBox({
    prompt: "Enter a pending Jarvis proposal ID",
    validateInput: value => /^[0-9a-f]{32}$/.test(value) ? undefined : "Enter the 32-character proposal ID.",
  });
  if (id) await reviewProposalById(api, previews, id);
}

async function reviewProposalById(api: JarvisApi, previews: ProposalPreviewProvider, id: string): Promise<void> {
  try {
    const proposal = await api.request<Proposal>(`/api/v1/coding/file-changes/${id}`);
    if (proposal.id !== id || typeof proposal.status !== "string" || typeof proposal.repository_id !== "string" ||
        !Array.isArray(proposal.operations) || typeof proposal.diff !== "string" ||
        proposal.diff.length > 1_000_000 || !/^[0-9a-f]{64}$/.test(proposal.patch_sha256)) {
      throw new Error("Jarvis returned an invalid proposal review.");
    }
    const operations = proposal.operations.filter(op => op && isSafeRepositoryPath(op.path) && ["create", "modify", "delete"].includes(op.operation));
    if (!operations.length || operations.length !== proposal.operations.length) throw new Error("Proposal paths or operations failed validation.");
    const selected = await vscode.window.showQuickPick(operations.map(op => ({ label: op.path, description: op.operation, path: op.path })), { placeHolder: "Choose a proposal file for native Diff preview" });
    if (!selected) return;
    const preview = await api.request<FilePreview>(`/api/v1/coding/file-changes/${id}/preview?path=${encodeURIComponent(selected.path)}`);
    if (preview.proposal_id !== id || preview.patch_sha256 !== proposal.patch_sha256 || preview.path !== selected.path ||
        preview.operation !== selected.description ||
        (preview.before_content !== null && typeof preview.before_content !== "string") ||
        (preview.after_content !== null && typeof preview.after_content !== "string") ||
        new TextEncoder().encode(preview.before_content ?? "").length > 256 * 1024 ||
        new TextEncoder().encode(preview.after_content ?? "").length > 256 * 1024) {
      throw new Error("Proposal snapshot did not match its reviewed digest or bounds.");
    }
    const left = previews.add(preview.path, "before", preview.before_content ?? "");
    const right = previews.add(preview.path, "after", preview.after_content ?? "");
    const patchDoc = await vscode.workspace.openTextDocument({ content: safeText(proposal.diff).slice(0, 100_000), language: "diff" });
    await vscode.window.showTextDocument(patchDoc, { preview: true });
    await vscode.commands.executeCommand("vscode.diff", left, right, `${preview.path} · Jarvis proposal`, { preview: true });
    if (proposal.status !== "pending_approval") {
      void vscode.window.showInformationMessage(`Proposal status is ${safeText(proposal.status)}; only pending proposals can be applied.`);
      return;
    }
    const deletePresent = operations.some(op => op.operation === "delete");
    const label = deletePresent ? "Confirm delete and apply" : "Apply in task workspace";
    const choice = await vscode.window.showWarningMessage(
      `Proposal ${id} · SHA-256 ${proposal.patch_sha256}\n${operations.length} file(s): ${operations.map(op => op.path).join(", ")}\n\nApply the exact reviewed proposal only to Jarvis's private proposal workspace? The registered repository is not modified; no commands, commits, or pushes run.`,
      { modal: true }, label,
    );
    if (choice !== label) return;
    const applied = await api.request<{ status?: string }>(`/api/v1/coding/file-changes/${id}/approve`, {
      method: "POST",
      body: { patch_sha256: proposal.patch_sha256, confirmed: true, ...(deletePresent ? { delete_confirmed: true } : {}) },
    });
    void vscode.window.showInformationMessage(`Jarvis proposal result: ${safeText(String(applied.status ?? "completed"))}. The registered source repository was not changed.`);
  } catch (e) { void vscode.window.showErrorMessage(errorText(e)); }
}

function isSafeRepositoryPath(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value.length <= 500 &&
    !value.startsWith("/") && !/^[A-Za-z]:/.test(value) && !value.includes("\\") &&
    value.split("/").every(part => part !== "" && part !== "." && part !== "..");
}

class ProposalPreviewProvider implements vscode.TextDocumentContentProvider {
  private readonly contents = new Map<string, string>();
  onDidChange?: vscode.Event<vscode.Uri>;
  add(path: string, side: "before" | "after", content: string): vscode.Uri {
    const uri = vscode.Uri.from({ scheme: "jarvis-proposal", path: `/${randomUUID()}/${side}/${encodeURIComponent(path)}` });
    this.contents.set(uri.toString(), content);
    while (this.contents.size > 40) this.contents.delete(this.contents.keys().next().value!);
    return uri;
  }
  provideTextDocumentContent(uri: vscode.Uri): string { return this.contents.get(uri.toString()) ?? ""; }
}

function formatReply(result: Reply): string {
  const refs = (Array.isArray(result.citations) ? result.citations : []).filter(validateCitation).map(c => `- \`${c.relative_path}:${c.start_line}-${c.end_line}\`${c.excerpt ? `\n\n  > ${c.excerpt.replace(/\n/g, "\n  > ")}` : ""}`).join("\n");
  return `${result.reply}${refs ? `\n\n### Sources\n${refs}` : ""}`;
}

function errorText(error: unknown): string { return error instanceof Error ? error.message : "Jarvis request failed."; }

class SidebarProvider implements vscode.WebviewViewProvider {
  private view?: vscode.WebviewView;
  private controller?: AbortController;
  constructor(private readonly context: vscode.ExtensionContext, private readonly api: JarvisApi) {}
  resolveWebviewView(view: vscode.WebviewView): void {
    this.view = view;
    view.webview.options = { enableScripts: true, localResourceRoots: [] };
    view.webview.html = this.html(view.webview);
    view.webview.onDidReceiveMessage((message: unknown) => { void this.onMessage(message); }, undefined, this.context.subscriptions);
    void this.refresh();
  }
  notice(text: string): void { void this.view?.webview.postMessage({ type: "status", text: safeText(text) }); }
  cancel(): void {
    const active = this.controller;
    if (!active) { this.notice("No request is active."); return; }
    active.abort();
    this.controller = undefined;
    this.notice("Cancelled locally; Jarvis may finish the already-started backend request.");
  }
  async refresh(): Promise<void> {
    if (!this.view) return;
    try {
      const health = await this.api.request<{ status?: string }>("/health");
      const session = await this.api.request<{ authenticated?: boolean; active_workspace_id?: string }>("/api/v1/session");
      this.notice(`Connected${session.authenticated ? ` · paired${session.active_workspace_id ? " · workspace selected" : " · select a workspace"}` : " · pair required"}`);
      if (health.status !== "ok") this.notice("Jarvis backend is unavailable.");
    } catch (e) { this.notice(errorText(e)); }
  }
  private async onMessage(message: unknown): Promise<void> {
    if (!message || typeof message !== "object") return;
    const value = message as Record<string, unknown>;
    if (value.type === "pair" && Object.keys(value).length === 1) return pair(this.context, this.api, this);
    if (value.type === "disconnect" && Object.keys(value).length === 1) return disconnect(this.context, this.api, this);
    if (value.type === "workspace" && Object.keys(value).length === 1) return selectWorkspace(this.api, this);
    if (value.type === "cancel" && Object.keys(value).length === 1) { this.cancel(); return; }
    if (value.type !== "chat" || Object.keys(value).some(k => !["type", "text"].includes(k)) || typeof value.text !== "string" || !value.text.trim() || value.text.length > 1000) {
      this.notice("Rejected invalid sidebar message."); return;
    }
    if (!vscode.workspace.isTrusted) { this.notice("Workspace Trust is required."); return; }
    this.controller?.abort();
    const controller = this.controller = new AbortController();
    this.notice("Jarvis is thinking…");
    try {
      const result = await this.api.request<Reply>("/api/v1/chat", { method: "POST", body: { mode: "general", message: value.text.trim() }, signal: controller.signal });
      if (controller.signal.aborted) return;
      await this.view?.webview.postMessage({ type: "answer", text: safeText(formatReply(result)) });
      this.notice("Ready.");
    } catch (e) { if (!controller.signal.aborted) this.notice(errorText(e)); }
    finally { if (this.controller === controller) this.controller = undefined; }
  }
  private html(webview: vscode.Webview): string {
    const nonce = cryptoNonce();
    return `<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src ${webview.cspSource} 'nonce-${nonce}'; script-src 'nonce-${nonce}';"><meta name="viewport" content="width=device-width,initial-scale=1"><style nonce="${nonce}">body{font:var(--vscode-font-size) var(--vscode-font-family);color:var(--vscode-foreground);padding:8px}textarea{width:100%;box-sizing:border-box;min-height:90px}button{margin:4px 4px 4px 0}.answer{white-space:pre-wrap;overflow-wrap:anywhere;margin-top:12px}</style></head><body><div id="status" role="status">Checking Jarvis…</div><button id="pair">Pair</button><button id="workspace">Select workspace</button><button id="disconnect">Disconnect</button><textarea id="input" maxlength="1000" aria-label="Message to Jarvis" placeholder="Ask Jarvis…"></textarea><button id="send">Send</button><button id="cancel">Cancel</button><div id="answer" class="answer" aria-live="polite"></div><script nonce="${nonce}">const vscode=acquireVsCodeApi();const status=document.getElementById('status'),answer=document.getElementById('answer'),input=document.getElementById('input');document.getElementById('pair').onclick=()=>vscode.postMessage({type:'pair'});document.getElementById('workspace').onclick=()=>vscode.postMessage({type:'workspace'});document.getElementById('disconnect').onclick=()=>vscode.postMessage({type:'disconnect'});document.getElementById('send').onclick=()=>vscode.postMessage({type:'chat',text:input.value});document.getElementById('cancel').onclick=()=>vscode.postMessage({type:'cancel'});window.addEventListener('message',e=>{const m=e.data;if(!m||typeof m!=='object')return;if(m.type==='status'&&typeof m.text==='string')status.textContent=m.text;if(m.type==='answer'&&typeof m.text==='string')answer.textContent=m.text});</script></body></html>`;
  }
}

function safeText(value: string): string { return value.replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/g, "").slice(0, 20_000); }
function cryptoNonce(): string { return require("node:crypto").randomBytes(18).toString("base64"); }

export function deactivate(): void {}
