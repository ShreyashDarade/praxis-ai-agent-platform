// Response and request shapes of the Praxis API, taken from the routes and
// from recorded real responses (reports/execution-evidence.jsonl).

export type Json = string | number | boolean | null | Json[] | { [k: string]: Json };

export interface Me {
  tenant_id: string;
  user_id: string | null;
  email: string;
  roles: string[];
  scopes: string[] | null;
  is_system: boolean;
  permissions: string[];
  features: { auth_enabled: boolean; execution_mode: "inline" | "queued"; code_api: boolean; web_tools: boolean };
}

export interface HealthComponent { name: string; healthy: boolean; detail: string }
export interface Health { healthy: boolean; components: HealthComponent[] }

// ---- tasks ----
export type ExecutionMode = "plan_only" | "read_only" | "dry_run" | "execute";
export type TaskStatus =
  | "pending" | "planning" | "running" | "awaiting_approval" | "awaiting_clarification"
  | "completed" | "failed" | "cancelled";
export const TERMINAL: TaskStatus[] = ["completed", "failed", "cancelled"];

export interface TaskSummary {
  id: string;
  intent_text: string;
  status: TaskStatus;
  mode: ExecutionMode;
  conversation_id: string | null;
  connector_name: string | null;
  awaiting: "approval" | "clarification" | null;
  created_at: string | null;
  updated_at: string | null;
}
export interface ChecklistItem { content: string; status: string; reason: string | null }
export interface PendingInput { kind: "approval" | "clarification"; detail: string; options: string[] | null }
export interface LedgerClaim { step: number; skill: string; statement: string; verdict: string; reason: string; evidence: Json }
export interface LedgerAttempt { index: number; fingerprint: string; plan: Json; outcome: string | null; justification: string; claims: LedgerClaim[]; started_at: string }
export interface Ledger { task_id: string; attempts: LedgerAttempt[]; stop_cause: string | null; blocker: Json; verification: Json }
export interface TaskState {
  id?: string;
  intent_text?: string;
  conversation_id?: string | null;
  connector_name?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  status: TaskStatus;
  mode: ExecutionMode;
  checklist: ChecklistItem[];
  plan?: PlanStep[];
  pending_input: PendingInput | null;
  result: ({ summary?: string; answer?: string; plan?: Json; error?: string } & Record<string, Json>) | null;
  ledger: Ledger | null;
}
export interface PlanStep { skill_name: string; args: Record<string, Json>; depends_on: number[] }
export interface HandoffRequest {
  id: string;
  session_id: string;
  tool?: string;
  target?: string;
  description?: string;
  kind?: string; // tool | question | plan
  proposal?: { path: string; before: string; after: string };
  questions?: HandoffQuestion[];
}
export interface HandoffQuestion {
  question: string;
  header?: string;
  multi_select?: boolean;
  options: { label: string; description?: string }[];
}
export interface TaskHandoff {
  task_id: string;
  session_id: string;
  sessions: string[];
  turn: { status: string; final: string; error: string | null };
  pending: HandoffRequest[];
}
export interface IntentRequest { text: string; mode: ExecutionMode; connector?: string | null }

// ---- conversations ----
export interface Conversation { id: string; title: string; connector_name: string | null; created_at: string; updated_at: string }
export interface Message {
  id: string;
  role: "user" | "assistant" | string;
  content: string;
  task_id: string | null;
  attachment_ids: string[];
  evidence: Json[];
  limitations: Json[];
  created_at: string;
}

// ---- investigations ----
export interface InvestigationRequest { objective: string; inputs?: Record<string, Json>; max_iterations: number; max_llm_calls?: number | null }
export interface InvestigationIteration { index: number; action: { kind: string; target: string; args: Record<string, Json>; rationale?: string }; observation?: { succeeded: boolean; content: Json; error: string | null }; [k: string]: unknown }
export interface Investigation { stop_reason: string; succeeded: boolean; iterations: InvestigationIteration[]; answer?: Json; evidence?: number[]; errors?: Json[]; spend?: Json; iteration_count?: number; thread_id?: string; [k: string]: unknown }

// ---- knowledge ----
export interface AttachmentRow { id: string; source: string; mime_type: string; size_bytes: number; status: string; uploaded_at: string | null }

// ---- memory ----
export interface Memory { entry_id?: string; kind: string; key: string; value: Json; source?: string; confidence?: number; trusted?: boolean; created_at?: string; superseded_by?: string | null; scope?: Json; expires_at?: string | null; [k: string]: Json | undefined }

// ---- skills / agents ----
export interface Skill {
  id: string; name: string; version: number; status: string; risk: string; synthesized: boolean;
  description: string; tools: string[]; inputs: Record<string, string>; outputs: Record<string, string>;
  code_hash: string | null; [k: string]: Json | undefined;
}
export interface Budget { max_tokens: number | null; max_cost_usd: number | null; max_llm_calls: number | null; max_wall_clock_seconds?: number | null }
export interface Agent {
  name: string; description: string; version: string; owner: string; tools: string[];
  required_permissions: string[]; supported_connectors: string[]; model_purpose: string;
  default_budget: Budget | null; custom?: boolean; instructions?: string; keywords?: string[];
  [k: string]: Json | undefined | Budget | null;
}
export interface AgentSkill { name: string; risk: string; inputs: Record<string, string>; description: string; allowed: boolean }
export interface AgentDraft {
  name?: string; description: string; instructions: string; tools: string[]; keywords: string[];
  required_permissions: string[]; supported_connectors: string[]; model_purpose: string;
  default_budget: { max_llm_calls?: number | null; max_cost_usd?: number | null; max_tokens?: number | null; max_wall_clock_seconds?: number | null };
}

// ---- dashboards ----
export interface DashboardSummary { id: string; title: string; description: string; panels: number; last_refreshed_at: string | null }
export interface PanelSpec {
  panel_id?: string; title: string; chart_type: string; encoding: Record<string, string>;
  connector: string; query: string; alt_text: string; [k: string]: Json | undefined;
}
export interface DashboardSpec { title: string; description?: string; panels: PanelSpec[]; filters?: Json[]; [k: string]: unknown }
export interface Dashboard { id: string; spec: DashboardSpec; refresh_interval_seconds?: number | null; last_refreshed_at?: string | null }
export interface PanelResult { panel_id: string; title: string; succeeded: boolean; row_count: number; rows: Record<string, Json>[]; provenance: Json; error: string | null; skipped_reason: string | null }
export interface RefreshResult { id: string; last_refreshed_at: string; executed?: boolean; dashboard_id?: string; succeeded?: number; failed?: number; skipped?: number; fully_succeeded?: boolean; panels?: PanelResult[] }

// ---- schedules ----
export interface Schedule {
  id: string; name: string; intent_text: string; interval_seconds: number | null; cron: string | null;
  timezone_name: string; state: "active" | "paused" | string; overlap: string; missed_run: string;
  connector_name: string | null; last_run_at: string | null; next_run_at: string | null;
  recent_runs?: { scheduled_for?: string; status?: string; task_id?: string | null; started_at?: string; [k: string]: Json | undefined }[];
}
export interface ScheduleCreate {
  name: string; intent_text: string; interval_seconds?: number | null; cron?: string | null;
  timezone_name?: string; overlap?: string; missed_run?: string; connector_name?: string | null;
}

// ---- admin ----
export interface Tenant { id: string; slug: string; name: string; active: boolean }
export interface User { id: string; email: string; roles: string[]; active: boolean }
export interface ApiKeyRow { id: string; user_id: string; name: string; scopes: string[] | null; revoked: boolean; last_used_at: string | null; expires_at: string | null; created_at: string }
export interface IssuedKey { id: string; api_key: string; user_id: string; scopes: string[] | null; expires_at: string | null; warning: string }
export interface AuditEntry {
  id: string; action: string; resource_type: string; resource_id: string | null; decision: string;
  reason: string; actor_user_id: string | null; detail: Json; correlation_id: string | null; created_at: string;
}

// ---- semantic ----
export interface SemanticIssue { code: string; severity: string; message: string; detail: Json }
export interface SemanticValidation { valid: boolean; blocking: SemanticIssue[]; advisory: SemanticIssue[]; checked: Json }

// ---- code runtime ----
export interface CodeTodo { content: string; status: "pending" | "in_progress" | "completed" | string }
export interface CodeSession {
  id: string; cwd: string; mode: string; busy?: boolean; messages?: number;
  usage?: { input_tokens: number; output_tokens: number };
  model?: { provider: string; name: string };
  context?: { used_tokens: number; window_tokens: number };
  todos?: CodeTodo[];
  title?: string;
  subagents?: number;
}
export interface CodeSessionSummary {
  id: string; title: string; cwd: string; mode: string; busy: boolean; messages: number;
  pending: number; forked_from: string | null;
}
export interface CodeContext {
  window_tokens: number; used_tokens: number; free_tokens: number; percent: number;
  compact_at_percent: number | null; messages: number;
  categories: { name: string; tokens: number }[];
}
export interface CodeCheckpoint { turn: number; label: string; files: string[]; conversation: boolean }
export interface CodeSubagent {
  id: string; description: string; read_only: boolean; status: string; tools: number; last_tool: string;
  started_at: number; ended_at: number | null; report: string; error: string | null;
  name?: string; team?: string; type?: string; background?: boolean; model?: string;
  stats?: { reads: number; searches: number; bash: number; edits: number; lines_added: number; lines_removed: number };
  worktree?: { name: string; branch: string; path: string; kept?: boolean } | null;
  transcript?: { role: string; text: string }[];
}
export interface CodeConfig {
  permissions: {
    mode: string; allow: string[]; ask: string[]; deny: string[]; additional_dirs: string[];
    session_allowed: { tool: string; target: string }[]; bypass_allowed: boolean;
  };
  hooks: Record<string, { command: string; matcher?: string; when?: string | null; on_failure?: string }[]>;
  skills: { name: string; description: string; source: string }[];
  plugins: { name: string; version: string; description: string; enabled: boolean }[];
  memory: { files: string[]; chars: number };
  tools: { name: string; category: string }[];
  model: { provider: string; name: string };
}
export interface CodeQuestionOption { label: string; description: string }
export interface CodeQuestion { question: string; header: string; multi_select: boolean; options: CodeQuestionOption[] }
export interface CodeCommand { name: string; help: string; source: string }
export interface CodeTask { id: string; status: string; command: string; exit_code: number | null }
export interface CodeEvent { v?: string; kind: string; data: Record<string, Json>; seq?: number }
export interface CodeFileEntry { name: string; dir: boolean; size: number | null }

// ---- code runtime: phase 3 ----
export interface CodeRule { kind: "allow" | "ask" | "deny"; rule: string }
export interface CodeMcpServer { name: string; type: string; status: string; error: string | null; tools: string[]; resources: number; trust: string; target: string }
export interface CodeUsageTotals { calls: number; tokens: number; input: number; output: number; usd: number | null }
export interface CodeUsage { today: CodeUsageTotals; week: CodeUsageTotals; limits: Record<string, number | boolean | null> }
export interface CodeSpace { id: string; name: string; description: string; folders: string[]; links: string[]; memory: string; created: string }
export interface CodeArtifactVersion { n: number; at: string; note: string }
export interface CodeArtifactComment { id: string; text: string; author: string; at: string; resolved: boolean }
export interface CodeArtifact {
  id: string; title: string; url: string; versions: CodeArtifactVersion[]; session: string; created: string;
  comments?: CodeArtifactComment[]; db?: Record<string, Json>;
}
export interface CodeRegistryEntry {
  id: string; status: "running" | "stopped"; cwd?: string; mode?: string; title?: string; busy?: boolean;
  messages?: number; pending?: number; updated?: string;
}
export interface CodeTrigger { id: string; name: string; prompt: string; cwd: string | null; mode: string | null; enabled: boolean; runs: number; created: string; last_run: string | null }
export interface CodeTaskItem { id: string; subject: string; description: string; status: string; owner: string; blocked_by: string[]; blocks: string[] }
export interface CodeMonitor { id: string; command: string; description: string; status: string; lines: number; recent: string[] }
export interface CodeGoal { goal: string; criteria: string[]; status: string; set_at: string }
export interface CodeFinding { file: string; line?: number; summary: string; failure_scenario?: string; severity?: string; category?: string }
export interface CodeState {
  goal: CodeGoal | null; findings: CodeFinding[]; notifications: { title: string; body: string; at: number; read: boolean }[];
  task_graph: CodeTaskItem[]; monitors: CodeMonitor[]; output_style: string; brief: boolean; effort: string | null; theme: string;
}
export interface CodeProposal { path: string; before: string; after: string }
export interface CodeSandbox { sandbox: "none" | "wsl"; network: "none" | "proxy" | "full"; distro: string; allowed_domains: string[] }
export interface CodeSensor { name: string; fingerprint: string; command: string; path: string; bundle: string; installed: string; running: boolean; events: number; log: string[] }
export interface CodeEdrEvent { sensor: string; at: number; event: Record<string, Json> }
