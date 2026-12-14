// One typed function per endpoint. Pages call these, never fetch directly.
import { ApiError, api, buildUrl, credentials } from "./client";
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
export const approveTask = (id: string, approved: boolean) =>
  api<Record<string, T.Json>>(`/tasks/${encodeURIComponent(id)}/approve`, { method: "POST", body: { approved } });
export const clarifyTask = (id: string, answer: string) =>
  api<Record<string, T.Json>>(`/tasks/${encodeURIComponent(id)}/clarify`, { method: "POST", body: { answer } });
export const cancelTask = (id: string) =>
  api<{ task_id: string; cancelled: boolean }>(`/tasks/${encodeURIComponent(id)}/cancel`, { method: "POST" });
export const sendAlert = (payload: Record<string, T.Json>) =>
  api<{ task_id: string; task_ids?: string[] }>("/webhook/alert", { method: "POST", body: payload });

/** WebSocket URL for a task's live state; the key travels as a subprotocol. */
export function taskStreamSocket(id: string): WebSocket {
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
export const codeAnswer = (id: string, rid: string, allow: boolean, message = "", remember = false) =>
  api<{ ok: boolean }>(code(`/sessions/${id}/permissions/${rid}`), { method: "POST", body: { allow, remember, message } });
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
