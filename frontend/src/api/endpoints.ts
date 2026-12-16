// One typed function per endpoint. Pages call these, never fetch directly.
import { ApiError, api, buildUrl, credentials, isDesktop } from "./client";
import type * as T from "./types";

export const me = () => api<T.Me>("/me");

// health & metrics
/** Readiness. A failing component makes the server answer 503 with the same
 *  body, so that body is returned rather than thrown. */
export const health = async (): Promise<T.Health> => {
  try {
    return await api<T.Health>("/readyz");
  } catch (err) {
    if (err instanceof ApiError && err.status === 503 && err.body && typeof err.body === "object") return err.body as T.Health;
    throw err;
  }
};
export const liveness = () => api<{ status: string }>("/livez");
export const metricsText = async () => {
  const res = await api<Response>("/metrics", { raw: true });
  return res.text();
};

// tasks
export const listTasks = (q: { status?: string; conversation_id?: string; limit?: number } = {}) =>
  api<{ tasks: T.TaskSummary[] }>("/tasks", { query: q });
export const getTask = (id: string) => api<T.TaskState>(`/tasks/${encodeURIComponent(id)}`);
export const createIntent = (body: T.IntentRequest) =>
  api<{ task_id: string; status?: string }>("/intent", { method: "POST", body });
// No client timeout: the server runs the approved step inside this request, and a
// step handed to a Code session waits for the person to answer its prompts.
export const approveTask = (id: string, approved: boolean) =>
  api<Record<string, T.Json>>(`/tasks/${encodeURIComponent(id)}/approve`, { method: "POST", body: { approved }, timeoutMs: null });
/** Runs a finished plan-only / dry-run / read-only plan as-is, as a new Execute task.
 *  No client timeout: the server runs it until its first pause, and a timeout here
 *  only invited a second click that started a duplicate task. */
export const runTaskPlan = (id: string) =>
  api<{ task_id: string; status?: string; source_task_id: string }>(`/tasks/${encodeURIComponent(id)}/run`, { method: "POST", timeoutMs: null });
export const getTaskHandoff = (id: string) => api<T.TaskHandoff>(`/tasks/${encodeURIComponent(id)}/handoff`);
export const answerTaskHandoff = (id: string, requestId: string, allow: boolean, answers?: Record<string, string>) =>
  api<{ ok: boolean }>(`/tasks/${encodeURIComponent(id)}/handoff/permissions/${encodeURIComponent(requestId)}`, { method: "POST", body: answers ? { allow, answers } : { allow } });
export const clarifyTask = (id: string, answer: string) =>
  api<Record<string, T.Json>>(`/tasks/${encodeURIComponent(id)}/clarify`, { method: "POST", body: { answer } });
export const cancelTask = (id: string) =>
  api<{ task_id: string; cancelled: boolean }>(`/tasks/${encodeURIComponent(id)}/cancel`, { method: "POST" });
export const sendAlert = (payload: Record<string, T.Json>) =>
  api<{ task_id: string; task_ids?: string[] }>("/webhook/alert", { method: "POST", body: payload });

/** WebSocket URL for a task's live state; the key travels as a subprotocol. */
export function taskStreamSocket(id: string): WebSocket {
  // The desktop app has no network listener for sockets; task pages poll instead.
  if (isDesktop()) throw new Error("live task stream is not available in the desktop app");
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const url = `${proto}//${location.host}/tasks/${encodeURIComponent(id)}/stream`;
  const key = credentials.get();
  return key ? new WebSocket(url, ["praxis", key]) : new WebSocket(url);
}

// conversations
export const listConversations = () => api<{ conversations: T.Conversation[] }>("/conversations");
export const createConversation = (title: string, connector_name?: string | null) =>
  api<T.Conversation>("/conversations", { method: "POST", body: { title, connector_name: connector_name || null } });
export const listMessages = (id: string) =>
  api<{ conversation_id: string; messages: T.Message[] }>(`/conversations/${encodeURIComponent(id)}/messages`);
export const sendMessage = (id: string, body: { text: string; attachment_ids?: string[]; mode?: T.ExecutionMode }) =>
  api<{ conversation_id: string; message_id: string; task_id: string }>(
    `/conversations/${encodeURIComponent(id)}/messages`, { method: "POST", body },
  );

// investigations (synchronous: the loop runs inside the request)
export const investigate = (body: T.InvestigationRequest) =>
  api<T.Investigation>("/investigations", { method: "POST", body, timeoutMs: 300_000 });

// knowledge
export const listAttachments = (limit = 100) => api<{ attachments: T.AttachmentRow[] }>("/attachments", { query: { limit } });
export const uploadAttachment = (file: File) => {
  const form = new FormData();
  form.append("file", file);
  return api<{ attachment_id: string; status: string; [k: string]: T.Json }>("/attachments", { method: "POST", form, timeoutMs: 300_000 });
};
export const artifactUrl = (key: string) => buildUrl(`/artifacts/${key.split("/").map(encodeURIComponent).join("/")}`);
export const fetchArtifact = async (key: string) => {
  const res = await api<Response>(artifactUrl(key), { raw: true });
  return res.blob();
};

// memory
export const listMemory = (q: { kind?: string; key?: string; limit?: number; trusted_only?: boolean } = {}) =>
  api<{ memories: T.Memory[]; count: number }>("/memory", { query: q });
export const memoryHistory = (kind: string, key: string) =>
  api<{ key: string; versions: T.Memory[]; count: number }>("/memory/history", { query: { kind, key } });
export const forgetMemory = (kind: string, key: string) =>
  api<Record<string, T.Json>>("/memory", { method: "DELETE", query: { kind, key } });

// semantic layer
export const describeLayer = (layer: Record<string, T.Json>) =>
  api<Record<string, T.Json>>("/semantic/describe", { method: "POST", body: { layer } });
export const validateLayer = (layer: Record<string, T.Json>, metrics: string[], dimensions: string[]) =>
  api<T.SemanticValidation>("/semantic/validate", { method: "POST", body: { layer, metrics, dimensions } });

// skills & agents
export const listSkills = () => api<{ skills: T.Skill[] }>("/skills");
export const createSkill = (markdown: string) => api<T.Skill>("/skills", { method: "POST", body: { markdown } });
export const approveSkill = (name: string, version: number, expected_code_hash?: string | null) =>
  api<T.Skill>(`/skills/${encodeURIComponent(name)}/approve`, {
    method: "POST", body: { version, expected_code_hash: expected_code_hash || null },
  });
export const listAgents = () => api<{ agents: T.Agent[] }>("/agents");
export const getAgent = (name: string) => api<T.Agent>(`/agents/${encodeURIComponent(name)}`);
export const agentSkills = () => api<{ skills: T.AgentSkill[] }>("/agents/skills");
export const createAgent = (body: T.AgentDraft) => api<T.Agent>("/agents", { method: "POST", body });
export const updateAgent = (name: string, body: T.AgentDraft) => api<T.Agent>(`/agents/${encodeURIComponent(name)}`, { method: "PUT", body });
export const deleteAgent = (name: string) => api<{ deleted: string }>(`/agents/${encodeURIComponent(name)}`, { method: "DELETE" });

// dashboards
export const listDashboards = () => api<{ dashboards: T.DashboardSummary[] }>("/dashboards");
export const getDashboard = (id: string) => api<T.Dashboard>(`/dashboards/${encodeURIComponent(id)}`);
export const createDashboard = (spec: T.DashboardSpec, refresh_interval_seconds?: number | null) =>
  api<{ id: string; title: string; panels: number }>("/dashboards", { method: "POST", body: { spec, refresh_interval_seconds: refresh_interval_seconds ?? null } });
export const updateDashboard = (id: string, spec: T.DashboardSpec, refresh_interval_seconds?: number | null) =>
  api<{ id: string; title: string }>(`/dashboards/${encodeURIComponent(id)}`, { method: "PUT", body: { spec, refresh_interval_seconds: refresh_interval_seconds ?? null } });
export const refreshDashboard = (id: string, execute = true) =>
  api<T.RefreshResult>(`/dashboards/${encodeURIComponent(id)}/refresh`, { method: "POST", query: { execute }, timeoutMs: 120_000 });
export const deleteDashboard = (id: string) =>
  api<{ id: string; deleted: boolean }>(`/dashboards/${encodeURIComponent(id)}`, { method: "DELETE" });

// schedules
export const listSchedules = () => api<{ schedules: T.Schedule[] }>("/schedules");
export const getSchedule = (id: string) => api<T.Schedule>(`/schedules/${encodeURIComponent(id)}`);
export const createSchedule = (body: T.ScheduleCreate) => api<T.Schedule>("/schedules", { method: "POST", body });
export const updateSchedule = (id: string, body: Partial<T.ScheduleCreate> & { state?: string }) =>
  api<T.Schedule>(`/schedules/${encodeURIComponent(id)}`, { method: "PATCH", body });
export const deleteSchedule = (id: string) =>
  api<{ id: string; deleted: boolean }>(`/schedules/${encodeURIComponent(id)}`, { method: "DELETE" });

// admin
export const currentTenant = () => api<T.Tenant>("/admin/tenants/current");
export const listUsers = () => api<{ users: T.User[] }>("/admin/users");
export const createUser = (body: { email: string; display_name?: string; roles: string[] }) =>
  api<{ id: string; tenant_id: string; email: string; roles: string[] }>("/admin/users", { method: "POST", body });
export const listKeys = () => api<{ api_keys: T.ApiKeyRow[] }>("/admin/api-keys");
export const issueKey = (body: { user_id: string; name?: string; scopes?: string[] | null; expires_in_days?: number | null }) =>
  api<T.IssuedKey>("/admin/api-keys", { method: "POST", body });
export const revokeKey = (id: string) =>
  api<{ id: string; revoked: boolean }>(`/admin/api-keys/${encodeURIComponent(id)}`, { method: "DELETE" });
export const auditLog = (q: { limit?: number; action?: string; resource_id?: string } = {}) =>
  api<{ entries: T.AuditEntry[] }>("/admin/audit", { query: q });

// code runtime (mounted at /code when enabled)
const code = (p: string) => `/code/v1${p}`;
export const codeSessions = () => api<{ sessions: (string | T.CodeSession)[] }>(code("/sessions")); // ids today
export const codeCreateSession = (body: { cwd?: string | null; mode?: string | null }) =>
  api<T.CodeSession>(code("/sessions"), { method: "POST", body });
export const codeSession = (id: string) => api<T.CodeSession>(code(`/sessions/${id}`));
export const codeCommands = (id: string) => api<{ commands: T.CodeCommand[] }>(code(`/sessions/${id}/commands`));
export const codeTasks = (id: string) => api<{ tasks: T.CodeTask[] }>(code(`/sessions/${id}/tasks`));
export const codeTranscript = (id: string) =>
  api<{ messages: { role: string; content: T.Json }[] }>(code(`/sessions/${id}/transcript`));
export const codeAnswer = (id: string, rid: string, allow: boolean, message = "", remember = false, content: string | null = null) =>
  api<{ ok: boolean }>(code(`/sessions/${id}/permissions/${rid}`), { method: "POST", body: { allow, remember, message, content } });
export const codeCancel = (id: string) => api<{ ok: boolean }>(code(`/sessions/${id}/cancel`), { method: "POST" });
export const codeFiles = (id: string, path = ".") =>
  api<{ path: string; entries: T.CodeFileEntry[] }>(code(`/sessions/${id}/files`), { query: { path } });
export const codeReadFile = (id: string, path: string) =>
  api<{ path: string; content: string }>(code(`/sessions/${id}/file`), { query: { path } });
export const codeWriteFile = (id: string, path: string, content: string) =>
  api<Record<string, T.Json>>(code(`/sessions/${id}/file`), { method: "PUT", body: { path, content } });
export const codeSessionList = () =>
  api<{ sessions: T.CodeSessionSummary[] }>(code("/sessions"), { query: { detail: true } });
export const codePatchSession = (id: string, body: { title?: string; mode?: string }) =>
  api<T.CodeSessionSummary>(code(`/sessions/${id}`), { method: "PATCH", body });
export const codeFork = (id: string) => api<T.CodeSessionSummary>(code(`/sessions/${id}/fork`), { method: "POST" });
export const codeExport = (id: string) => api<string>(code(`/sessions/${id}/export`), { query: { format: "md" } });
export const codeContext = (id: string) => api<T.CodeContext>(code(`/sessions/${id}/context`));
export const codeCheckpoints = (id: string) =>
  api<{ enabled: boolean; turns: T.CodeCheckpoint[] }>(code(`/sessions/${id}/checkpoints`));
export const codeRewind = (id: string, turn: number, scope: "code" | "conversation" | "both", force = false) =>
  api<{ output: string; messages: number }>(code(`/sessions/${id}/rewind`), { method: "POST", body: { turn, scope, force } });
export const codeConfig = (id: string) => api<T.CodeConfig>(code(`/sessions/${id}/config`));
export const codeForgetApprovals = (id: string) =>
  api<{ forgotten: number }>(code(`/sessions/${id}/approvals`), { method: "DELETE" });
export const codeSubagents = (id: string) => api<{ subagents: T.CodeSubagent[] }>(code(`/sessions/${id}/subagents`));
export const codeDeleteSession = (id: string) => api<Record<string, T.Json>>(code(`/sessions/${id}`), { method: "DELETE" });

/** Streams a turn: yields each server-sent event as it arrives. */
export async function* codeSend(id: string, text: string, signal?: AbortSignal): AsyncGenerator<T.CodeEvent> {
  const res = await api<Response>(code(`/sessions/${id}/messages`), {
    method: "POST", body: { text, stream: true }, raw: true, signal, timeoutMs: null,
  });
  const reader = res.body!.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let cut: number;
    while ((cut = buffer.indexOf("\n\n")) >= 0) {
      const chunk = buffer.slice(0, cut);
      buffer = buffer.slice(cut + 2);
      const data = chunk.split("\n").filter((l) => l.startsWith("data:")).map((l) => l.slice(5).trimStart()).join("\n");
      if (data) {
        try {
          yield JSON.parse(data) as T.CodeEvent;
        } catch {
          /* a keep-alive or partial line: skip */
        }
      }
    }
  }
}

// code runtime: phase 3 (rules, MCP, usage, spaces, artifacts, background, triggers, state)
export const codeState = (id: string) => api<T.CodeState>(code(`/sessions/${id}/state`));
export const codeAddRule = (id: string, kind: string, rule: string) =>
  api<T.CodeConfig["permissions"]>(code(`/sessions/${id}/rules`), { method: "POST", body: { kind, rule } });
export const codeRemoveRule = (id: string, kind: string, rule: string) =>
  api<T.CodeConfig["permissions"]>(code(`/sessions/${id}/rules`), { method: "DELETE", query: { kind, rule } });
export const codeMcp = (id: string) => api<{ servers: T.CodeMcpServer[] }>(code(`/sessions/${id}/mcp`));
export const codeAddMcp = (id: string, body: Record<string, T.Json>) =>
  api<{ result: string; servers: T.CodeMcpServer[] }>(code(`/sessions/${id}/mcp`), { method: "POST", body, timeoutMs: 60_000 });
export const codeRemoveMcp = (id: string, name: string) =>
  api<{ result: string }>(code(`/sessions/${id}/mcp/${encodeURIComponent(name)}`), { method: "DELETE" });
export const codeReconnectMcp = (id: string, name: string) =>
  api<{ result: string }>(code(`/sessions/${id}/mcp/${encodeURIComponent(name)}/reconnect`), { method: "POST", timeoutMs: 60_000 });
export const codeSuggestions = (id: string) => api<{ suggestions: string[] }>(code(`/sessions/${id}/suggestions`), { method: "POST" });
export const codeSubagent = (id: string, aid: string) => api<T.CodeSubagent>(code(`/sessions/${id}/subagents/${aid}`));
export const codeStopSubagent = (id: string, aid: string) =>
  api<{ stopped: boolean }>(code(`/sessions/${id}/subagents/${aid}/stop`), { method: "POST" });
export const codeMessageSubagent = (id: string, aid: string, text: string) =>
  api<{ result: string }>(code(`/sessions/${id}/subagents/${aid}/message`), { method: "POST", body: { text } });
export const codeUsage = () => api<T.CodeUsage>(code("/usage"));
export const codeSpaces = () => api<{ spaces: T.CodeSpace[] }>(code("/spaces"));
export const codeCreateSpace = (body: Partial<T.CodeSpace>) => api<T.CodeSpace>(code("/spaces"), { method: "POST", body });
export const codeUpdateSpace = (sid: string, body: Partial<T.CodeSpace>) =>
  api<T.CodeSpace>(code(`/spaces/${sid}`), { method: "PATCH", body });
export const codeDeleteSpace = (sid: string) => api<{ ok: boolean }>(code(`/spaces/${sid}`), { method: "DELETE" });
export const codeCreateSessionIn = (body: { cwd?: string | null; mode?: string | null; space_id?: string | null }) =>
  api<T.CodeSession>(code("/sessions"), { method: "POST", body });
export const codeArtifacts = () => api<{ artifacts: T.CodeArtifact[] }>(code("/artifacts"));
export const codeArtifact = (aid: string) => api<T.CodeArtifact>(code(`/artifacts/${aid}`));
export const codeCommentArtifact = (aid: string, text: string) =>
  api<T.CodeArtifactComment>(code(`/artifacts/${aid}/comments`), { method: "POST", body: { text } });
export const codeDeleteArtifact = (aid: string) => api<{ ok: boolean }>(code(`/artifacts/${aid}`), { method: "DELETE" });
export const codeArtifactUrl = (url: string, version?: number) => buildUrl(`/code${url}`, version ? { v: version } : undefined);
export const codeRegistry = () => api<{ sessions: T.CodeRegistryEntry[] }>(code("/registry"));
export const codeRespawn = (sid: string) => api<T.CodeSessionSummary>(code(`/sessions/${sid}/respawn`), { method: "POST", timeoutMs: 60_000 });
export const codeForget = (sid: string) => api<{ ok: boolean }>(code(`/registry/${sid}`), { method: "DELETE" });
export const codeTriggers = () => api<{ triggers: T.CodeTrigger[] }>(code("/triggers"));
export const codeCreateTrigger = (body: { name: string; prompt: string; cwd?: string | null; mode?: string | null }) =>
  api<T.CodeTrigger & { secret: string; webhook: string }>(code("/triggers"), { method: "POST", body });
export const codeUpdateTrigger = (tid: string, body: Partial<T.CodeTrigger>) =>
  api<T.CodeTrigger>(code(`/triggers/${tid}`), { method: "PATCH", body });
export const codeDeleteTrigger = (tid: string) => api<{ ok: boolean }>(code(`/triggers/${tid}`), { method: "DELETE" });
export const codeRunTrigger = (tid: string) =>
  api<{ session_id: string; turn_id: string }>(code(`/triggers/${tid}/run`), { method: "POST", timeoutMs: 60_000 });
export const codeBundle = (sid: string) => api<{ id: string; transcript: string; meta: Record<string, T.Json> }>(code(`/sessions/${sid}/bundle`));
export const codeImport = (body: { transcript: string; meta: Record<string, T.Json>; cwd?: string | null; keep_id?: string | null }) =>
  api<T.CodeSessionSummary>(code("/import"), { method: "POST", body });
export const codeSandbox = (sid: string) => api<T.CodeSandbox>(code(`/sessions/${sid}/sandbox`));
export const codeSetSandbox = (sid: string, body: Partial<{ sandbox: string; network: string; allowed_domains: string[] }>) =>
  api<T.CodeSandbox>(code(`/sessions/${sid}/sandbox`), { method: "PATCH", body });
export type CodeKey = { name: string; env: string; stored: boolean; hint: string | null; in_environment: boolean };
export type CodeHost = { host: string; user?: string | null; port: number; identity_file?: string | null };
export type CodeSettings = {
  model: { provider: string; name: string; base_url: string | null; region?: string | null; project_id?: string | null; effort: string | null; reasoning_effort: string | null; max_budget_usd: number | null; price_input_per_mtok: number | null; price_output_per_mtok: number | null; fast_model: string | null };
  tools: {
    computer: { enabled: boolean; max_side: number };
    android: { enabled: boolean; adb_path: string | null; adb_found: boolean };
    browser: { enabled: boolean; headless: boolean };
    chrome: { enabled: boolean; blocked_hosts: string[]; timeout_seconds: number };
    remote: { hosts: Record<string, CodeHost>; ssh_found: boolean };
  };
  keys: CodeKey[];
  platform_models: { available: boolean; models?: Record<string, string>; defaults?: Record<string, string>; overridden?: string[] };
  sources: Record<string, string>;
  file: string | null;
};
export const codeSettings = () => api<CodeSettings>(code("/settings"));
export const codePatchSettings = (patch: Record<string, T.Json>) => api<CodeSettings>(code("/settings"), { method: "PATCH", body: { patch } });
export const codeSetPlatformModels = (models: Record<string, string>) => api<CodeSettings>(code("/settings/platform-models"), { method: "PUT", body: { models } });
export type CodeModelOption = { id: string; name: string };
export type CodeModels = { providers: Record<string, { available: boolean; models: CodeModelOption[]; error: string | null }> };
export const codeModels = (fresh = false) => api<CodeModels>(code(`/models${fresh ? "?fresh=true" : ""}`), { timeoutMs: 45_000 });
export const codeSetKey = (name: string, key: string, verify = true) =>
  api<CodeSettings & { models?: CodeModelOption[] | null; applied?: string | null }>(code(`/credentials/${encodeURIComponent(name)}${verify ? "" : "?verify=false"}`), { method: "PUT", body: { key }, timeoutMs: 45_000 });
export const codeRemoveKey = (name: string) => api<CodeSettings>(code(`/credentials/${encodeURIComponent(name)}`), { method: "DELETE" });
export type CodeBrowser = {
  listening: boolean; error: string | null; enabled: boolean; installed: boolean; registered: string[];
  extension_id: string; extension_folder: string; active: string | null;
  browsers: { id: string; browser: string; version: string; connected_at: number; active: boolean }[];
};
export const codeBrowser = () => api<CodeBrowser>(code("/browser"));
export const codeBrowserInstall = () => api<CodeBrowser>(code("/browser/install"), { method: "POST" });
export const codeBrowserUninstall = () => api<CodeBrowser>(code("/browser/uninstall"), { method: "POST" });
export const codeBrowserSwitch = (id: string) => api<CodeBrowser>(code(`/browser/switch/${encodeURIComponent(id)}`), { method: "POST" });
export type CodeEditor = { editors: { name: string; cli: string; installed: boolean }[]; code_cli: string | null; installed: boolean; launch_file: string; launch_ready: boolean; failures?: string[] };
export const codeEditor = () => api<CodeEditor>(code("/editor"), { timeoutMs: 90_000 });
export const codeEditorInstall = () => api<CodeEditor>(code("/editor/install"), { method: "POST", timeoutMs: 240_000 });
export type CodeDictation = { running: boolean; ready: boolean; language: string | null; error: string | null; phrases: { text: string; confidence: number }[]; next: number };
export const codeDictationStart = () => api<CodeDictation>(code("/dictation/start"), { method: "POST", timeoutMs: 20_000 });
export const codeDictationPoll = (since: number) => api<CodeDictation>(code(`/dictation?since=${since}`));
export const codeDictationStop = () => api<CodeDictation>(code("/dictation/stop"), { method: "POST" });
export type CodeHostEvent = { record: number; at: string | null; event_id: number; rule: string; suspicious: boolean; output: string; image: string; user: string };
export type CodeHostSensor = { available: boolean; installed: boolean; running: boolean; detail: string | null; error: string | null; events: CodeHostEvent[] };
export const codeEdrHost = (suspicious = false) => api<CodeHostSensor>(code(`/edr/host?limit=60&suspicious=${suspicious}`), { timeoutMs: 60_000 });
export type CodeGoogle = { connected: boolean; email: string | null; signin: { status: string; email?: string; error?: string } | null; auth_url?: string };
export const codeGoogle = () => api<CodeGoogle>(code("/google"));
export const codeGoogleConnect = (client_id: string, client_secret: string) => api<CodeGoogle>(code("/google/connect"), { method: "POST", body: { client_id, client_secret } });
export const codeGoogleDisconnect = () => api<CodeGoogle>(code("/google"), { method: "DELETE" });
export type CodeBuddy = { running: boolean; pin: string | null; advertising: string | null; locked: boolean; pending: { session: string; id: string; tool: string; what: string }[]; decisions: { id: string; verdict: string }[] };
export const codeBuddy = () => api<CodeBuddy>(code("/buddy"));
export const codeBuddyStart = () => api<CodeBuddy>(code("/buddy/start"), { method: "POST", timeoutMs: 30_000 });
export const codeBuddyPageUrl = () => buildUrl("/code/buddy");
export const codeBuddyStop = () => api<{ running: boolean }>(code("/buddy/stop"), { method: "POST" });
export const codeEdr = () => api<{ sensors: T.CodeSensor[]; trusted_keys: string[]; revoked: string[] }>(code("/edr"), { timeoutMs: 60_000 });
export const codeEdrTrust = (key: string) => api<{ fingerprints: string[] }>(code("/edr/trust"), { method: "POST", body: { key }, timeoutMs: 60_000 });
export const codeEdrRevoke = (fingerprint: string) => api<{ revoked: string[] }>(code("/edr/revoke"), { method: "POST", body: { fingerprint } });
export const codeEdrInstall = (body: { name: string; bundle: string; signature: string; command: string; files?: Record<string, string> }) =>
  api<T.CodeSensor>(code("/edr/sensors"), { method: "POST", body, timeoutMs: 300_000 });
export const codeEdrStart = (name: string) => api<T.CodeSensor>(code(`/edr/sensors/${name}/start`), { method: "POST" });
export const codeEdrStop = (name: string) => api<{ stopped: boolean }>(code(`/edr/sensors/${name}/stop`), { method: "POST" });
export const codeEdrRemove = (name: string) => api<{ ok: boolean }>(code(`/edr/sensors/${name}`), { method: "DELETE", timeoutMs: 120_000 });
export const codeEdrEvents = () => api<{ events: T.CodeEdrEvent[] }>(code("/edr/events"));
