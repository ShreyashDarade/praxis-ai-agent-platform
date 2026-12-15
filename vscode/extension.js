// Praxis Code for VS Code. Starts `praxis code serve --stdio` and speaks its JSON-RPC:
// chat in a side view, proposed edits in a diff editor (revert any hunk you do not want,
// then accept), "Fix with Praxis" on problems, and answers to the agent's ide/* questions.
const vscode = require("vscode");
const cp = require("child_process");
const path = require("path");
const crypto = require("crypto");
const fs = require("fs");
const os = require("os");

// The Praxis desktop app writes how to start its own runtime here (Settings > Editors), so
// the extension works without a `praxis` command on PATH. A praxis.command you set wins.
function launchSpec(cfg) {
  const set = cfg.inspect("command");
  let command = cfg.get("command", "praxis"), args = cfg.get("args", ["code", "serve", "--stdio"]), env = {};
  if (!set.globalValue && !set.workspaceValue && !set.workspaceFolderValue) {
    const base = process.env.PRAXIS_DESKTOP_HOME || path.join(process.env.LOCALAPPDATA || path.join(os.homedir(), ".local", "share"), "Praxis");
    try {
      const spec = JSON.parse(fs.readFileSync(path.join(base, "ide-launch.json"), "utf8"));
      if (spec.command) ({ command, args = [], env = {} } = spec);
    } catch { /* no desktop app: use the settings */ }
  }
  return { command, args, env };
}

let output;

// What went wrong starting Praxis, in words a person can act on.
function explain(raw, client) {
  const cmd = client.spec?.command || "praxis";
  if (/ENOENT/.test(raw)) {
    return `Praxis is not set up for this editor: "${cmd}" was not found. Install the Praxis desktop app and choose Code > Settings > VS Code > Install extension, or set "praxis.command" to a Praxis install.`;
  }
  const missing = /No module named '([^']+)'/.exec(client.stderr || "");
  if (missing) {
    return `The Python at "${cmd}" is missing Praxis's packages (no module "${missing[1]}"). Point "praxis.command" at the Python that has Praxis installed, or reinstall the extension from the Praxis app's Settings.`;
  }
  const last = (client.stderr || "").trim().split("\n").filter((l) => /error/i.test(l)).pop();
  return `Praxis stopped (${raw})${last ? `: ${last.trim().slice(0, 300)}` : ""}. Choose Praxis: Show logs for details.`;
}

function offerFix(message) {
  if (!/not set up|missing Praxis|stopped/.test(message)) return;
  vscode.window.showErrorMessage(message, "Open setting", "Show logs").then((pick) => {
    if (pick === "Open setting") vscode.commands.executeCommand("workbench.action.openSettings", "praxis.command");
    if (pick === "Show logs") output.show();
  });
}

// ------------------------------------------------------------------ JSON-RPC client

class PraxisClient {
  constructor(onEvent, onRequest, onExit) {
    this.onEvent = onEvent;
    this.onRequest = onRequest;
    this.onExit = onExit;
    this.pending = new Map();
    this.next = 1;
    this.buffer = "";
  }

  start() {
    const cfg = vscode.workspace.getConfiguration("praxis");
    const cwd = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
    const spec = launchSpec(cfg);
    this.spec = spec;
    this.stderr = "";
    const env = { ...process.env, ...spec.env, ...cfg.get("environmentVariables", {}), PYTHONIOENCODING: "utf-8" };
    this.proc = cp.spawn(spec.command, spec.args, { cwd, env, windowsHide: true });
    this.proc.stdout.setEncoding("utf8");
    this.proc.stdout.on("data", (chunk) => this.receive(chunk));
    this.proc.stderr.on("data", (d) => { output.append(String(d)); this.stderr = (this.stderr + String(d)).slice(-4000); });
    this.proc.on("error", (e) => { output.appendLine(`could not start Praxis: ${e.message}`); this.fail(explain(e.message, this)); });
    this.proc.on("exit", (code) => { output.appendLine(`Praxis exited (${code})`); this.fail(explain(`exit ${code}`, this)); this.onExit(code); });
  }

  fail(reason) {
    for (const { reject } of this.pending.values()) reject(new Error(reason));
    this.pending.clear();
  }

  receive(chunk) {
    this.buffer += chunk;
    let nl;
    while ((nl = this.buffer.indexOf("\n")) >= 0) {
      const line = this.buffer.slice(0, nl).trim();
      this.buffer = this.buffer.slice(nl + 1);
      if (!line) continue;
      let msg;
      try { msg = JSON.parse(line); } catch { output.appendLine(`not JSON: ${line.slice(0, 200)}`); continue; }
      if (msg.method && msg.id !== undefined) this.answer(msg);
      else if (msg.method) { if (msg.method === "session/event") this.onEvent(msg.params); }
      else if (this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        msg.error ? reject(new Error(msg.error.message)) : resolve(msg.result);
      }
    }
  }

  async answer(msg) {
    try {
      const result = await this.onRequest(msg.method, msg.params || {});
      this.write({ jsonrpc: "2.0", id: msg.id, result });
    } catch (e) {
      this.write({ jsonrpc: "2.0", id: msg.id, error: { code: -32000, message: e.message } });
    }
  }

  write(obj) {
    if (this.proc?.stdin.writable) this.proc.stdin.write(JSON.stringify(obj) + "\n");
  }

  call(method, params = {}) {
    const id = this.next++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.write({ jsonrpc: "2.0", id, method, params });
    });
  }

  stop() {
    try { this.write({ jsonrpc: "2.0", id: this.next++, method: "shutdown" }); } catch {}
    setTimeout(() => this.proc?.kill(), 1500);
  }
}

// ------------------------------------------------------------------ the extension

class Praxis {
  constructor(context) {
    this.context = context;
    this.view = null;
    this.client = null;
    this.sessionId = null;
    this.items = []; // what the chat shows, replayed when the view opens again
    this.busy = false;
    this.diffs = new Map(); // permission id -> {proposal, doc, uri}
    this.activeDiff = null;
    this.ready = null;
    this.status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 100);
    this.status.command = "praxis.focus";
    this.setStatus("idle");
    this.status.show();
  }

  setStatus(s) {
    this.state = s;
    this.status.text = s === "working" ? "$(sync~spin) Praxis" : s === "waiting" ? "$(bell) Praxis needs you" : s === "off" ? "$(circle-slash) Praxis" : "$(sparkle) Praxis";
    this.status.tooltip = s === "waiting" ? "Praxis is waiting for your answer" : "Open the Praxis chat";
  }

  ensureClient() {
    if (this.ready) return this.ready;
    this.client = new PraxisClient((p) => this.onEvent(p), (m, p) => this.onRequest(m, p), () => { this.ready = null; this.sessionId = null; this.busy = false; this.setStatus("off"); this.post({ type: "busy", busy: false }); });
    this.client.start();
    this.ready = (async () => {
      await this.client.call("initialize", { client: "vscode", capabilities: { ide: true } });
      return this.client;
    })();
    return this.ready;
  }

  async ensureSession() {
    await this.ensureClient();
    if (!this.sessionId) {
      const mode = vscode.workspace.getConfiguration("praxis").get("initialPermissionMode");
      const res = await this.client.call("session/new", { cwd: vscode.workspace.workspaceFolders?.[0]?.uri.fsPath, mode: mode === "default" ? undefined : mode });
      this.sessionId = res.session_id;
    }
    return this.sessionId;
  }

  push(item) {
    this.items.push(item);
    if (this.items.length > 500) this.items.shift();
    this.post({ type: "item", item });
  }

  post(msg) { this.view?.webview.postMessage(msg); }

  async newSession() {
    if (this.sessionId && this.client) await this.client.call("session/close", { session_id: this.sessionId }).catch(() => {});
    this.sessionId = null;
    this.items = [];
    this.post({ type: "reset" });
  }

  context_() {
    const cfg = vscode.workspace.getConfiguration("praxis");
    const ed = vscode.window.activeTextEditor;
    if (!ed || ed.document.uri.scheme !== "file") return undefined;
    const ctx = { file: vscode.workspace.asRelativePath(ed.document.uri) };
    if (cfg.get("attachSelection") && !ed.selection.isEmpty) {
      ctx.selection = { text: ed.document.getText(ed.selection), startLine: ed.selection.start.line + 1, endLine: ed.selection.end.line + 1 };
    }
    return ctx;
  }

  async send(text, extra) {
    if (!text.trim() || this.busy) return;
    try {
      const sid = await this.ensureSession();
      this.busy = true; this.setStatus("working"); this.post({ type: "busy", busy: true });
      this.push({ kind: "user", text });
      const context = { ...(this.context_() || {}), ...(extra || {}) };
      await this.client.call("session/prompt", { session_id: sid, text, context: Object.keys(context).length ? context : undefined });
    } catch (e) {
      this.push({ kind: "error", text: e.message });
      offerFix(e.message);
      this.ready = null; // try to start again on the next message
    } finally {
      this.busy = false; this.setStatus(this.diffs.size ? "waiting" : "idle"); this.post({ type: "busy", busy: false });
    }
  }

  onEvent({ event }) {
    const d = event.data || {};
    switch (event.kind) {
      case "text_delta": this.post({ type: "delta", text: d.text || "" }); this.appendDelta(d.text || ""); break;
      case "assistant_message": this.closeDelta(d.text); break;
      case "tool_start": this.closeDelta(); this.push({ kind: "tool", id: d.id, name: d.name, description: d.description || d.name }); break;
      case "tool_result": this.post({ type: "tool_result", id: d.id, output: String(d.output || "").slice(0, 4000), isError: !!d.is_error }); this.markTool(d); break;
      case "permission_request": this.closeDelta(); this.onPermission(d); break;
      case "permission_result": this.post({ type: "permission_result", id: d.id, allowed: !!d.allowed }); this.markPermission(d); break;
      case "error": case "blocked": case "warning": this.push({ kind: event.kind === "warning" ? "note" : "error", text: d.message || d.reason || JSON.stringify(d) }); break;
      case "turn_end": this.closeDelta(); break;
    }
  }

  appendDelta(t) {
    const last = this.items[this.items.length - 1];
    if (last?.kind === "assistant" && last.streaming) last.text += t;
    else this.items.push({ kind: "assistant", text: t, streaming: true });
  }

  closeDelta(finalText) {
    const last = this.items[this.items.length - 1];
    if (last?.kind === "assistant" && last.streaming) { last.streaming = false; if (finalText) last.text = finalText; this.post({ type: "assistant_done", text: last.text }); }
    else if (finalText) this.push({ kind: "assistant", text: finalText });
  }

  markTool(d) { const t = this.items.findLast?.((i) => i.kind === "tool" && i.id === d.id); if (t) { t.output = String(d.output || "").slice(0, 4000); t.isError = !!d.is_error; t.done = true; } }
  markPermission(d) { const p = this.items.findLast?.((i) => i.kind === "permission" && i.id === d.id); if (p) p.outcome = d.allowed ? "allowed" : "denied"; }

  onPermission(d) {
    const item = { kind: "permission", id: d.id, tool: d.tool, description: d.description, reason: d.reason, plan: d.kind === "plan", hasDiff: !!d.proposal };
    this.push(item);
    this.setStatus("waiting");
    if (d.proposal) {
      this.diffs.set(d.id, { proposal: d.proposal });
      if (vscode.workspace.getConfiguration("praxis").get("autoOpenDiff")) this.openDiff(d.id);
    }
    if (!this.view?.visible) {
      vscode.window.showInformationMessage(`Praxis wants to ${d.description}`, "Open chat").then((c) => c && vscode.commands.executeCommand("praxis.focus"));
    }
  }

  async openDiff(id) {
    const entry = this.diffs.get(id);
    if (!entry) return;
    const { proposal } = entry;
    const fileUri = vscode.Uri.file(proposal.path);
    let left = fileUri;
    try { await vscode.workspace.fs.stat(fileUri); }
    catch { left = vscode.Uri.parse(`untitled:${proposal.path}.before`); } // a new file: compare with empty
    const lang = (await vscode.workspace.openTextDocument(fileUri).then((d) => d.languageId, () => "plaintext"));
    entry.doc = entry.doc || (await vscode.workspace.openTextDocument({ content: proposal.after, language: lang }));
    this.activeDiff = id;
    await vscode.commands.executeCommand("vscode.diff", left, entry.doc.uri, `Praxis: ${path.basename(proposal.path)} (current ↔ proposed, revert any hunk you don't want)`, { preview: false });
    vscode.commands.executeCommand("setContext", "praxis.diffOpen", true);
  }

  async answer(id, allow, remember = false) {
    const entry = this.diffs.get(id);
    let content;
    if (entry?.doc && allow) {
      const kept = entry.doc.getText();
      if (kept !== entry.proposal.after) content = kept; // some hunks reverted or edited by hand
    }
    try {
      await this.ensureClient();
      await this.client.call("permission/respond", { session_id: this.sessionId, request_id: id, allow, remember, ...(content !== undefined ? { content } : {}) });
    } catch (e) { this.push({ kind: "error", text: e.message }); }
    if (entry?.doc) await this.closeDoc(entry.doc);
    this.diffs.delete(id);
    if (this.activeDiff === id) { this.activeDiff = null; vscode.commands.executeCommand("setContext", "praxis.diffOpen", false); }
    this.setStatus(this.busy ? "working" : "idle");
  }

  async closeDoc(doc) {
    for (const group of vscode.window.tabGroups.all) {
      for (const tab of group.tabs) {
        const input = tab.input;
        const uris = [input?.uri, input?.modified, input?.original].filter(Boolean).map(String);
        if (uris.includes(String(doc.uri))) {
          await vscode.window.tabGroups.close(tab, true).catch(() => {});
        }
      }
    }
    // An untitled document with edits would ask to be saved; drop its changes first.
    if (doc.isDirty) {
      await vscode.window.showTextDocument(doc, { preview: true, preserveFocus: true }).then(() => vscode.commands.executeCommand("workbench.action.revertAndCloseActiveEditor"), () => {});
    }
  }

  // The agent's questions to the editor (ide_* tools).
  async onRequest(method, p) {
    if (method === "ide/getDiagnostics") {
      const sev = ["error", "warning", "info", "hint"];
      const all = p.path ? [[vscode.Uri.file(p.path), vscode.languages.getDiagnostics(vscode.Uri.file(p.path))]] : vscode.languages.getDiagnostics();
      return all.flatMap(([uri, list]) => list.map((d) => ({ file: vscode.workspace.asRelativePath(uri), line: d.range.start.line + 1, column: d.range.start.character + 1, severity: sev[d.severity], message: d.message, source: d.source }))).slice(0, 500);
    }
    if (method === "ide/getSelection") {
      const ed = vscode.window.activeTextEditor;
      if (!ed) return null;
      return { file: ed.document.uri.fsPath, language: ed.document.languageId, selection: ed.selection.isEmpty ? null : { text: ed.document.getText(ed.selection), startLine: ed.selection.start.line + 1, endLine: ed.selection.end.line + 1 } };
    }
    if (method === "ide/openFile") {
      const doc = await vscode.workspace.openTextDocument(vscode.Uri.file(p.path));
      const ed = await vscode.window.showTextDocument(doc, { preview: false });
      if (p.line) { const pos = new vscode.Position(Math.max(0, p.line - 1), 0); ed.selection = new vscode.Selection(pos, pos); ed.revealRange(new vscode.Range(pos, pos), vscode.TextEditorRevealType.InCenter); }
      return { ok: true };
    }
    if (method === "ide/debug") return debugAction(p);
    throw new Error(`unknown request ${method}`);
  }
}

// ------------------------------------------------------------------ debugger bridge (ide_debug)

const debugState = { stopped: null, waiters: [] };

function trackDebugEvents(context) {
  context.subscriptions.push(vscode.debug.registerDebugAdapterTrackerFactory("*", {
    createDebugAdapterTracker: () => ({
      onDidSendMessage: (m) => {
        if (m.type !== "event") return;
        if (m.event === "stopped") {
          debugState.stopped = { reason: m.body.reason, threadId: m.body.threadId, text: m.body.text };
          debugState.waiters.splice(0).forEach((w) => w(debugState.stopped));
        } else if (m.event === "continued") debugState.stopped = null;
        else if (m.event === "terminated" || m.event === "exited") {
          debugState.stopped = null;
          debugState.waiters.splice(0).forEach((w) => w({ reason: "terminated" }));
        }
      },
    }),
  }));
}

function waitForStop(seconds) {
  if (debugState.stopped) return Promise.resolve(debugState.stopped);
  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve({ reason: "still running", waited: seconds }), seconds * 1000);
    debugState.waiters.push((s) => { clearTimeout(timer); resolve(s); });
  });
}

async function threadId(session) {
  if (debugState.stopped?.threadId) return debugState.stopped.threadId;
  const r = await session.customRequest("threads");
  return r.threads?.[0]?.id;
}

async function topFrame(session, index = 0) {
  const r = await session.customRequest("stackTrace", { threadId: await threadId(session), levels: index + 1 });
  const frame = r.stackFrames?.[index];
  if (!frame) throw new Error("the program is not stopped, so there is no stack (use wait first)");
  return frame;
}

async function debugAction(p) {
  const folder = vscode.workspace.workspaceFolders?.[0];
  const session = vscode.debug.activeDebugSession;
  const need = () => { if (!session) throw new Error("no debug session is running; use start first"); return session; };
  switch (p.action) {
    case "configurations": {
      const launch = vscode.workspace.getConfiguration("launch", folder?.uri).get("configurations", []);
      return launch.length ? launch.map((c) => `${c.name} (${c.type}, ${c.request})`).join("\n") : "no launch configurations; start with a program path instead";
    }
    case "start": {
      let config = p.name;
      if (p.program) {
        const ext = path.extname(p.program).toLowerCase();
        const type = [".js", ".mjs", ".cjs", ".ts"].includes(ext) ? "node" : ext === ".py" ? "debugpy" : null;
        if (!type) throw new Error(`no debugger is known for ${ext} files; use a launch configuration name`);
        config = { type, request: "launch", name: `Praxis: ${path.basename(p.program)}`, program: p.program, cwd: folder?.uri.fsPath, console: "internalConsole" };
      }
      if (!config) throw new Error("start needs a launch configuration name or a program path");
      debugState.stopped = null;
      const ok = await vscode.debug.startDebugging(folder, config);
      if (!ok) throw new Error("the debugger did not start (is the language's debugger extension installed?)");
      return `started ${typeof config === "string" ? config : config.name}`;
    }
    case "stop": {
      // Some debuggers run a parent and a child session: stop them all, then wait.
      await vscode.debug.stopDebugging();
      for (let i = 0; i < 50 && vscode.debug.activeDebugSession; i++) await new Promise((r) => setTimeout(r, 100));
      debugState.stopped = null;
      return vscode.debug.activeDebugSession ? "asked the debugger to stop" : "stopped";
    }
    case "breakpoints":
      return vscode.debug.breakpoints.filter((b) => b.location).map((b) => `${vscode.workspace.asRelativePath(b.location.uri)}:${b.location.range.start.line + 1}${b.condition ? ` if ${b.condition}` : ""}${b.enabled ? "" : " (disabled)"}`).join("\n") || "no breakpoints";
    case "set_breakpoint": {
      if (!p.path || !p.line) throw new Error("set_breakpoint needs path and line");
      const loc = new vscode.Location(vscode.Uri.file(p.path), new vscode.Position(p.line - 1, 0));
      vscode.debug.addBreakpoints([new vscode.SourceBreakpoint(loc, true, p.condition || undefined)]);
      return `breakpoint at ${vscode.workspace.asRelativePath(loc.uri)}:${p.line}`;
    }
    case "remove_breakpoint": {
      const hits = vscode.debug.breakpoints.filter((b) => b.location && b.location.uri.fsPath.toLowerCase() === String(p.path || "").toLowerCase() && b.location.range.start.line === p.line - 1);
      vscode.debug.removeBreakpoints(hits);
      return `removed ${hits.length} breakpoint(s)`;
    }
    case "continue": case "step_over": case "step_into": case "step_out": case "pause": {
      const s = need();
      const request = { continue: "continue", step_over: "next", step_into: "stepIn", step_out: "stepOut", pause: "pause" }[p.action];
      const tid = await threadId(s);
      if (p.action !== "pause") debugState.stopped = null;
      await s.customRequest(request, { threadId: tid });
      return p.action === "continue" ? "running" : JSON.stringify(await waitForStop(10));
    }
    case "wait": return JSON.stringify(await waitForStop(Math.min(120, Number(p.seconds || 10))));
    case "stack": {
      const s = need();
      const r = await s.customRequest("stackTrace", { threadId: await threadId(s), levels: 20 });
      return (r.stackFrames || []).map((f, i) => `#${i} ${f.name}  ${f.source?.path ? vscode.workspace.asRelativePath(f.source.path) : "?"}:${f.line}`).join("\n") || "no frames";
    }
    case "variables": {
      const s = need();
      const frame = await topFrame(s, p.frame || 0);
      const { scopes } = await s.customRequest("scopes", { frameId: frame.id });
      const out = [];
      for (const scope of (scopes || []).slice(0, 2)) {
        const { variables } = await s.customRequest("variables", { variablesReference: scope.variablesReference });
        out.push(`${scope.name}:`, ...(variables || []).slice(0, 60).map((v) => `  ${v.name} = ${String(v.value).slice(0, 200)}`));
      }
      return out.join("\n");
    }
    case "evaluate": {
      const s = need();
      if (!p.expression) throw new Error("evaluate needs an expression");
      const frame = await topFrame(s, p.frame || 0).catch(() => null);
      const r = await s.customRequest("evaluate", { expression: p.expression, frameId: frame?.id, context: "repl" });
      return String(r.result);
    }
  }
  throw new Error(`unknown debug action ${p.action}`);
}

// ------------------------------------------------------------------ the chat view

class ChatView {
  constructor(praxis, extensionUri) { this.praxis = praxis; this.extensionUri = extensionUri; }

  resolveWebviewView(view) {
    this.praxis.view = view;
    view.webview.options = { enableScripts: true, localResourceRoots: [vscode.Uri.joinPath(this.extensionUri, "media")] };
    const nonce = crypto.randomBytes(16).toString("base64");
    const asset = (f) => view.webview.asWebviewUri(vscode.Uri.joinPath(this.extensionUri, "media", f));
    const ctrlEnter = vscode.workspace.getConfiguration("praxis").get("useCtrlEnterToSend");
    view.webview.html = `<!doctype html><html lang="en"><head><meta charset="utf-8">
      <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src ${view.webview.cspSource}; script-src 'nonce-${nonce}';">
      <link rel="stylesheet" href="${asset("chat.css")}"></head>
      <body data-ctrl-enter="${ctrlEnter ? "1" : "0"}">
      <main id="log" aria-live="polite" aria-label="Conversation"></main>
      <form id="composer"><label class="sr" for="input">Message Praxis</label>
        <textarea id="input" rows="3" placeholder="Ask Praxis to change, explain or fix something"></textarea>
        <div class="bar"><span id="hint">${ctrlEnter ? "Ctrl+Enter" : "Enter"} to send</span>
        <button type="button" id="stop" hidden>Stop</button><button type="submit" id="send">Send</button></div></form>
      <script nonce="${nonce}" src="${asset("chat.js")}"></script></body></html>`;
    view.webview.onDidReceiveMessage((m) => {
      if (m.type === "send") this.praxis.send(m.text);
      else if (m.type === "answer") this.praxis.answer(m.id, m.allow, m.remember);
      else if (m.type === "diff") this.praxis.openDiff(m.id);
      else if (m.type === "stop") vscode.commands.executeCommand("praxis.cancel");
      else if (m.type === "ready") view.webview.postMessage({ type: "replay", items: this.praxis.items, busy: this.praxis.busy });
    });
  }
}

// ------------------------------------------------------------------ quick fixes

class FixProvider {
  provideCodeActions(document, range, context) {
    if (!vscode.workspace.getConfiguration("praxis").get("showFixActions")) return [];
    return context.diagnostics.slice(0, 3).map((d) => {
      const action = new vscode.CodeAction(`Fix with Praxis: ${d.message.slice(0, 60)}`, vscode.CodeActionKind.QuickFix);
      action.command = { command: "praxis.fixProblem", title: "Fix with Praxis", arguments: [document.uri, d] };
      action.diagnostics = [d];
      return action;
    });
  }
}

// ------------------------------------------------------------------ activation

function activate(context) {
  output = vscode.window.createOutputChannel("Praxis");
  const praxis = new Praxis(context);
  trackDebugEvents(context);
  context.subscriptions.push(
    output, praxis.status,
    vscode.window.registerWebviewViewProvider("praxis.chat", new ChatView(praxis, context.extensionUri), { webviewOptions: { retainContextWhenHidden: true } }),
    vscode.languages.registerCodeActionsProvider({ scheme: "file" }, new FixProvider(), { providedCodeActionKinds: [vscode.CodeActionKind.QuickFix] }),
    vscode.commands.registerCommand("praxis.focus", () => vscode.commands.executeCommand("praxis.chat.focus")),
    vscode.commands.registerCommand("praxis.newSession", async () => { await praxis.newSession(); vscode.commands.executeCommand("praxis.chat.focus"); }),
    vscode.commands.registerCommand("praxis.addSelection", () => {
      const ed = vscode.window.activeTextEditor;
      if (!ed) return;
      const rel = vscode.workspace.asRelativePath(ed.document.uri);
      const s = ed.selection;
      const mention = s.isEmpty ? `@${rel}` : `@${rel}#L${s.start.line + 1}-${s.end.line + 1}`;
      vscode.commands.executeCommand("praxis.chat.focus").then(() => praxis.post({ type: "insert", text: mention + " " }));
    }),
    vscode.commands.registerCommand("praxis.fixProblem", (uri, diag) => {
      const sev = ["error", "warning", "info", "hint"];
      const file = vscode.workspace.asRelativePath(uri);
      return praxis.send(`Fix this ${sev[diag.severity]} in ${file} at line ${diag.range.start.line + 1}: ${diag.message}`, {
        file, diagnostics: [{ file, line: diag.range.start.line + 1, severity: sev[diag.severity], message: diag.message }],
      });
    }),
    vscode.commands.registerCommand("praxis.acceptDiff", () => praxis.activeDiff && praxis.answer(praxis.activeDiff, true)),
    vscode.commands.registerCommand("praxis.rejectDiff", () => praxis.activeDiff && praxis.answer(praxis.activeDiff, false)),
    vscode.commands.registerCommand("praxis.cancel", async () => { if (praxis.sessionId && praxis.client) await praxis.client.call("session/cancel", { session_id: praxis.sessionId }).catch(() => {}); }),
    vscode.commands.registerCommand("praxis.showLogs", () => output.show()),
    vscode.commands.registerCommand("praxis.resolveMergeConflicts", () => {
      const ed = vscode.window.activeTextEditor;
      if (!ed) return;
      const text = ed.document.getText();
      const count = (text.match(/^<{7}( |$)/gm) || []).length;
      if (!count) { vscode.window.showInformationMessage("This file has no merge conflict markers."); return; }
      const file = vscode.workspace.asRelativePath(ed.document.uri);
      vscode.commands.executeCommand("praxis.chat.focus");
      return praxis.send(`Resolve the ${count} merge conflict(s) in ${file}. Read both sides of each conflict, keep what each side meant to do (combine them when both changes are needed), remove every conflict marker, and check the file still builds.`, { file });
    }),
    vscode.commands.registerCommand("praxis.addCellToChat", (cellArg) => {
      const nb = vscode.window.activeNotebookEditor;
      const cell = cellArg?.document ? cellArg : nb?.notebook.cellAt(nb.selections[0]?.start ?? 0);
      if (!cell) return;
      const name = vscode.workspace.asRelativePath(cell.notebook.uri);
      const lang = cell.document.languageId;
      vscode.commands.executeCommand("praxis.chat.focus").then(() =>
        praxis.post({ type: "insert", text: `From ${name}, cell ${cell.index + 1}:\n\`\`\`${lang}\n${cell.document.getText()}\n\`\`\`\n` }));
    }),
    { dispose: () => praxis.client?.stop() },
  );
  return praxis; // for tests
}

function deactivate() {}

module.exports = { activate, deactivate };
