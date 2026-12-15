// Chat model of a code session: transcript blocks and live server-sent events
// reduced into display items. Pure functions, no React.
import type { CodeEvent, CodeFinding, CodeProposal, CodeQuestion, Json } from "@/api/types";
import { modeLabel } from "./shared";

// ------------------------------------------------------------------ chat model

export type Tone = "info" | "warn" | "bad" | "ok";
export interface UserItem { kind: "user"; key: string; text: string }
export interface AssistantItem { kind: "assistant"; key: string; text: string; streaming: boolean }
export interface ToolItem { kind: "tool"; key: string; id: string; name: string; description: string; input: Json; output?: string; isError?: boolean; done: boolean }
export interface PermissionItem {
  kind: "permission"; key: string; id: string; tool: string; description: string; reason: string; plan: boolean;
  questions?: CodeQuestion[]; answers?: Record<string, string>; outcome?: "allowed" | "denied";
  proposal?: CodeProposal;
}
/** Things the agent hands the user directly (messages, files, findings, artifacts, workflow). */
export type CardKind = "message" | "file" | "findings" | "artifact" | "workflow" | "goal" | "agent_message" | "ended" | "auto";
export interface CardItem {
  kind: "card"; key: string; card: CardKind; at: number;
  title?: string; text?: string; level?: string; path?: string; size?: number; url?: string; id?: string;
  version?: number; findings?: CodeFinding[]; phases?: string[]; status?: string; agents?: number;
}
export interface SubagentItem {
  kind: "subagent"; key: string; id: string; description: string; readOnly: boolean;
  status: string; tools: number; lastTool: string; report: string;
}
export interface OutputItem { kind: "output"; key: string; text: string }
export interface NoteItem { kind: "note"; key: string; tone: Tone; text: string }
export interface SummaryItem { kind: "summary"; key: string; text: string }
export type Item = UserItem | AssistantItem | ToolItem | PermissionItem | SubagentItem | OutputItem | NoteItem | SummaryItem | CardItem;

/** Questions in the shape the runtime sends (ask_user_question), or undefined. */
export function parseQuestions(v: Json | undefined): CodeQuestion[] | undefined {
  if (!Array.isArray(v)) return undefined;
  const out = v.filter(isObj).map((q) => ({
    question: str(q.question),
    header: str(q.header),
    multi_select: Boolean(q.multi_select),
    options: (Array.isArray(q.options) ? q.options : []).filter(isObj).map((o) => ({ label: str(o.label), description: str(o.description) })),
  }));
  return out.length ? out : undefined;
}

export type Obj = { [k: string]: Json };
export const isObj = (v: Json | undefined): v is Obj => Boolean(v) && typeof v === "object" && !Array.isArray(v);
export const str = (v: Json | undefined): string => (typeof v === "string" ? v : v === null || v === undefined ? "" : JSON.stringify(v));
export const num = (v: Json | undefined): number => (typeof v === "number" && Number.isFinite(v) ? v : 0);

export function blockText(content: Json | undefined): string {
  if (typeof content === "string") return content;
  if (Array.isArray(content)) return content.map((b) => (isObj(b) ? str(b.text) : str(b))).join("");
  return str(content);
}

/** Turns the stored transcript (Anthropic-style content blocks) into chat items. */
export function fromTranscript(messages: { role: string; content: Json }[]): Item[] {
  const items: Item[] = [];
  const tools = new Map<string, ToolItem>();
  let n = 0;
  const key = () => `h${n++}`;
  for (const m of messages) {
    const blocks: Json[] = Array.isArray(m.content) ? m.content : typeof m.content === "string" ? [{ type: "text", text: m.content }] : [];
    for (const b of blocks) {
      if (!isObj(b)) continue;
      if (b.type === "text") {
        const text = str(b.text);
        if (!text.trim()) continue;
        items.push(m.role === "user" ? { kind: "user", key: key(), text } : { kind: "assistant", key: key(), text, streaming: false });
      } else if (b.type === "tool_use") {
        const t: ToolItem = { kind: "tool", key: key(), id: str(b.id), name: str(b.name) || "tool", description: str(b.name) || "tool", input: b.input ?? {}, done: false };
        tools.set(t.id, t);
        items.push(t);
      } else if (b.type === "tool_result") {
        const t = tools.get(str(b.tool_use_id));
        if (t) { t.output = blockText(b.content); t.isError = Boolean(b.is_error); t.done = true; }
      }
    }
  }
  for (const t of tools.values()) t.done = true; // a call with no stored result was interrupted
  return items;
}

export const closeStreaming = (items: Item[]): Item[] =>
  items.map((i) => (i.kind === "assistant" && i.streaming ? { ...i, streaming: false } : i));

/** Pure reducer: one server-sent event onto the live items. */
export function applyEvent(items: Item[], ev: CodeEvent, key: string): Item[] {
  const d: Obj = ev.data ?? {};
  switch (ev.kind) {
    case "text_delta": {
      const last = items[items.length - 1];
      if (last?.kind === "assistant" && last.streaming) return [...items.slice(0, -1), { ...last, text: last.text + str(d.text) }];
      return [...items, { kind: "assistant", key, text: str(d.text), streaming: true }];
    }
    case "assistant_message": {
      const text = str(d.text);
      const idx = items.findLastIndex((i) => i.kind === "assistant" && i.streaming);
      if (idx >= 0) {
        const cur = items[idx] as AssistantItem;
        const next = [...items];
        next[idx] = { ...cur, text: text || cur.text, streaming: false };
        return next;
      }
      return text ? [...items, { kind: "assistant", key, text, streaming: false }] : items;
    }
    case "tool_start":
      return [...closeStreaming(items), {
        kind: "tool", key, id: str(d.id), name: str(d.name) || "tool", description: str(d.description) || str(d.name), input: d.input ?? {}, done: false,
      }];
    case "tool_result": {
      const id = str(d.id);
      const idx = items.findLastIndex((i) => i.kind === "tool" && i.id === id && !i.done);
      const patch = { output: str(d.output), isError: Boolean(d.is_error), done: true };
      if (idx < 0) return [...items, { kind: "tool", key, id, name: str(d.name) || "tool", description: str(d.name), input: {}, ...patch }];
      const next = [...items];
      next[idx] = { ...(items[idx] as ToolItem), ...patch };
      return next;
    }
    case "permission_request":
      return [...closeStreaming(items), {
        kind: "permission", key, id: str(d.id), tool: str(d.tool), description: str(d.description), reason: str(d.reason), plan: d.kind === "plan",
        questions: d.kind === "question" ? parseQuestions(d.questions) : undefined,
        proposal: isObj(d.proposal) ? { path: str(d.proposal.path), before: str(d.proposal.before), after: str(d.proposal.after) } : undefined,
      }];
    case "permission_result": {
      const id = str(d.id);
      const answers = isObj(d.answers) ? Object.fromEntries(Object.entries(d.answers).map(([k, v]) => [k, str(v)])) : undefined;
      return items.map((i) => (i.kind === "permission" && i.id === id ? { ...i, outcome: d.allowed ? "allowed" : "denied", answers } : i));
    }
    case "subagent_start":
      return [...closeStreaming(items), {
        kind: "subagent", key, id: str(d.id), description: str(d.description), readOnly: Boolean(d.read_only),
        status: "running", tools: 0, lastTool: "", report: "",
      }];
    case "subagent_progress":
    case "subagent_end": {
      const id = str(d.id);
      return items.map((i) => (i.kind === "subagent" && i.id === id ? {
        ...i,
        tools: num(d.tools) || i.tools,
        lastTool: str(d.last_tool) || i.lastTool,
        status: ev.kind === "subagent_end" ? str(d.status) || "completed" : i.status,
        report: ev.kind === "subagent_end" ? str(d.report) : i.report,
      } : i));
    }
    case "user_message":
      return [...closeStreaming(items), { kind: "card", key, card: "message", at: Date.now(), text: str(d.message), level: str(d.level) }];
    case "user_file":
      return [...items, { kind: "card", key, card: "file", at: Date.now(), path: str(d.path), size: num(d.size), text: str(d.caption) }];
    case "findings":
      return [...items, { kind: "card", key, card: "findings", at: Date.now(), findings: Array.isArray(d.findings) ? (d.findings.filter(isObj) as unknown as CodeFinding[]) : [] }];
    case "artifact":
      return [...items, { kind: "card", key, card: "artifact", at: Date.now(), id: str(d.id), title: str(d.title), url: str(d.url), version: num(d.version) }];
    case "goal_set":
      return [...items, { kind: "card", key, card: "goal", at: Date.now(), text: str(d.goal), status: str(d.status) }];
    case "agent_message":
      return [...items, { kind: "card", key, card: "agent_message", at: Date.now(), title: str(d.name), text: str(d.text) }];
    case "conversation_ended":
      return [...closeStreaming(items), { kind: "card", key, card: "ended", at: Date.now(), text: str(d.reason) }];
    case "auto_mode_decision":
      return [...items, { kind: "card", key, card: "auto", at: Date.now(), title: str(d.tool), status: str(d.verdict), text: str(d.reason) }];
    case "workflow_start":
      return [...items, { kind: "card", key, card: "workflow", at: Date.now(), id: str(d.run_id), title: str(d.name), phases: [], status: "running", agents: 0 }];
    case "workflow_phase":
    case "workflow_agent":
    case "workflow_end": {
      const id = str(d.run_id);
      return items.map((i) => (i.kind === "card" && i.card === "workflow" && i.id === id ? {
        ...i,
        phases: ev.kind === "workflow_phase" ? [...(i.phases ?? []), str(d.title)] : i.phases,
        agents: ev.kind === "workflow_agent" ? (i.agents ?? 0) + 1 : ev.kind === "workflow_end" ? num(d.agents) : i.agents,
        status: ev.kind === "workflow_end" ? str(d.status) : i.status,
      } : i));
    }
    case "session_renamed":
      return [...items, { kind: "note", key, tone: "info", text: `Session renamed to “${str(d.title)}”.` }];
    case "command_output":
      return [...closeStreaming(items), { kind: "output", key, text: str(d.text) }];
    case "warning":
      return [...closeStreaming(items), { kind: "note", key, tone: "warn", text: str(d.message) || "Warning" }];
    case "error":
      return [...closeStreaming(items), { kind: "note", key, tone: "bad", text: `${d.type ? `${str(d.type)}: ` : ""}${str(d.message) || "the turn failed"}` }];
    case "blocked":
      return [...closeStreaming(items), { kind: "note", key, tone: "warn", text: `Blocked: ${str(d.reason) || "a hook or rule stopped this turn"}` }];
    case "cancelled":
      return [...closeStreaming(items), { kind: "note", key, tone: "info", text: "Turn cancelled." }];
    case "mode_changed":
      return [...items, { kind: "note", key, tone: "info", text: `Permission mode is now ${modeLabel(str(d.mode))}.` }];
    case "cwd_changed":
      return [...items, { kind: "note", key, tone: "info", text: `Working directory is now ${str(d.cwd)}.` }];
    case "compacted":
      return [...items, { kind: "note", key, tone: "info", text: `Context compacted from ${num(d.before).toLocaleString()} to ${num(d.after).toLocaleString()} tokens.` }];
    case "turn_end":
      return [...closeStreaming(items), {
        kind: "summary", key,
        text: `Turn finished · session total ${num(d.input_tokens).toLocaleString()} in / ${num(d.output_tokens).toLocaleString()} out tokens${d.mode ? ` · ${modeLabel(str(d.mode))} mode` : ""}`,
      }];
    default:
      return items; // usage, structured, exit and future kinds do not add a row
  }
}

