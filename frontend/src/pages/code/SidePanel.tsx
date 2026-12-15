// Right-hand panel of a code session: the agent's todo list, workspace files,
// background tasks, subagents (agent map), context use and rewind points.
import { useMutation, useQuery } from "@tanstack/react-query";
import { Bot, Check, CircleDashed, History, Loader2 } from "lucide-react";
import { useState } from "react";
import { errorMessage } from "@/api/client";
import {
  codeAddRule, codeCheckpoints, codeConfig, codeContext, codeForgetApprovals, codeMessageSubagent, codeRemoveRule,
  codeRewind, codeStopSubagent, codeSubagents, codeTasks,
} from "@/api/endpoints";
import { ArtifactsPanel, type BookmarkEntry, BookmarksPanel, McpPanel, PreviewPanel, SandboxSection, WorkPanel } from "./Panels";
import type { CodeCheckpoint, CodeTodo } from "@/api/types";
import { Button, Dialog, ErrorNotice, Notice, Segmented, Skeleton, StatusBadge } from "@/components/ui";
import { FileBrowser } from "./FileBrowser";
import { Markdown } from "./Transcript";

function Todos({ todos }: { todos: CodeTodo[] }) {
  if (!todos.length) return <p className="meta">The agent's todo list appears here when it plans multi-step work.</p>;
  const done = todos.filter((t) => t.status === "completed").length;
  return (
    <div className="stack" style={{ gap: 8 }}>
      <span className="meta">{done} of {todos.length} done</span>
      <ul className="todo-list">
        {todos.map((t, i) => (
          <li key={i} className={`todo ${t.status}`}>
            {t.status === "completed" ? <Check size={14} aria-label="done" /> : t.status === "in_progress" ? <Loader2 size={14} aria-label="in progress" /> : <CircleDashed size={14} aria-label="to do" />}
            <span>{t.content}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Tasks({ sessionId }: { sessionId: string }) {
  const q = useQuery({ queryKey: ["code", "tasks", sessionId], queryFn: () => codeTasks(sessionId), refetchInterval: 5000 });
  if (q.isPending) return <Skeleton lines={2} />;
  if (q.isError) return <ErrorNotice error={q.error} title="Could not load background tasks" />;
  if (!q.data.tasks.length) return <p className="meta">Commands the agent starts in the background (bash with background) show here.</p>;
  return (
    <ul className="plain-list">
      {q.data.tasks.map((t) => (
        <li key={t.id} className="list-row static">
          <span className="mono truncate" style={{ flex: 1 }} title={t.command}>{t.command}</span>
          <StatusBadge status={t.status === "running" ? "running" : t.exit_code === 0 ? "completed" : t.status === "running" ? "running" : "failed"} label={t.status + (t.exit_code !== null ? ` (${t.exit_code})` : "")} />
        </li>
      ))}
    </ul>
  );
}

function Agents({ sessionId, running }: { sessionId: string; running: boolean }) {
  const q = useQuery({ queryKey: ["code", "subagents", sessionId], queryFn: () => codeSubagents(sessionId), refetchInterval: running ? 2000 : 15_000 });
  const [openId, setOpenId] = useState<string | null>(null);
  if (q.isPending) return <Skeleton lines={2} />;
  if (q.isError) return <ErrorNotice error={q.error} title="Could not load subagents" />;
  const subs = q.data.subagents;
  if (!subs.length) return <p className="meta">Subagents the agent starts with its agent tool appear here, each with its own context and report.</p>;
  return (
    <div className="agent-map" aria-label="Agent map">
      <div className="agent-node root"><Bot size={14} aria-hidden /> <strong>Main agent</strong></div>
      <ul className="agent-branches">
        {subs.map((a) => (
          <li key={a.id} className={`agent-node ${a.status}`}>
            <button type="button" className="agent-row" aria-expanded={openId === a.id} onClick={() => setOpenId(openId === a.id ? null : a.id)}>
              <span className={`dot ${a.status === "running" ? "running" : a.status === "completed" ? "ok" : "error"}`} aria-hidden />
              <span className="grow truncate">{a.description}</span>
              <span className="meta">{a.tools} tools</span>
            </button>
            <div className="meta small">{a.read_only ? "Read only" : "Can edit"} · {a.status}{a.ended_at ? ` · ${Math.max(1, Math.round(a.ended_at - a.started_at))}s` : ""}</div>
            {openId === a.id && (
              <div className="stack" style={{ gap: 6 }}>
                {a.stats && <p className="meta small">{a.type ?? "agent"} · {a.stats.reads} reads · {a.stats.searches} searches · {a.stats.bash} commands · {a.stats.edits} edits (+{a.stats.lines_added} −{a.stats.lines_removed})</p>}
                {a.worktree && <p className="meta small mono">worktree {a.worktree.branch}{a.worktree.kept === false ? " (removed, no changes)" : ""}</p>}
                {a.report ? <Markdown text={a.report} /> : a.error ? <p className="small bad-text">{a.error}</p> : <p className="meta">Still working…</p>}
                {(a.status === "running" || a.status === "idle") && <AgentControls sessionId={sessionId} id={a.id} named={Boolean(a.name && a.background)} />}
              </div>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

function AgentControls({ sessionId, id, named }: { sessionId: string; id: string; named: boolean }) {
  const [text, setText] = useState("");
  const [result, setResult] = useState<string | null>(null);
  const stop = useMutation({ mutationFn: () => codeStopSubagent(sessionId, id), onSuccess: () => setResult("Stopped") });
  const send = useMutation({ mutationFn: () => codeMessageSubagent(sessionId, id, text.trim()), onSuccess: (r) => { setResult(r.result); setText(""); } });
  return (
    <div className="stack" style={{ gap: 6 }}>
      {named && (
        <form className="row" style={{ gap: 6 }} onSubmit={(e) => { e.preventDefault(); if (text.trim()) send.mutate(); }}>
          <input className="input grow" aria-label="Message this agent" value={text} onChange={(e) => setText(e.target.value)} placeholder="Send it a message" />
          <Button size="sm" type="submit" busy={send.isPending}>Send</Button>
        </form>
      )}
      <div><Button size="sm" variant="quiet" busy={stop.isPending} onClick={() => stop.mutate()}>Stop agent</Button></div>
      {result && <p className="meta small" role="status">{result}</p>}
    </div>
  );
}

function Context({ sessionId }: { sessionId: string }) {
  const q = useQuery({ queryKey: ["code", "context", sessionId], queryFn: () => codeContext(sessionId), refetchInterval: 10_000 });
  if (q.isPending) return <Skeleton lines={4} />;
  if (q.isError) return <ErrorNotice error={q.error} title="Could not load context use" />;
  const c = q.data;
  const pct = (t: number) => (c.window_tokens ? (100 * t) / c.window_tokens : 0);
  return (
    <div className="stack" style={{ gap: 12 }}>
      <div>
        <div className="ctx-total"><strong>{c.percent}%</strong> <span className="meta">of {c.window_tokens.toLocaleString()} tokens used</span></div>
        <div className="ctx-stack" role="img" aria-label={`${c.percent}% of the context window used`}>
          {c.categories.map((k, i) => <span key={k.name} className={`seg s${i}`} style={{ width: `${pct(k.tokens)}%` }} />)}
        </div>
        {c.compact_at_percent !== null && <p className="meta small">Compacts automatically at {c.compact_at_percent}%. Run <span className="mono">/compact</span> to do it now.</p>}
      </div>
      <table className="table compact">
        <tbody>
          {c.categories.map((k, i) => (
            <tr key={k.name}><td><span className={`swatch s${i}`} aria-hidden /> {k.name}</td><td className="num">{k.tokens.toLocaleString()}</td><td className="num meta">{pct(k.tokens).toFixed(1)}%</td></tr>
          ))}
          <tr><td>Free</td><td className="num">{c.free_tokens.toLocaleString()}</td><td className="num meta">{pct(c.free_tokens).toFixed(1)}%</td></tr>
        </tbody>
      </table>
      <p className="meta small">{c.messages} messages in the conversation.</p>
    </div>
  );
}

type Scope = "both" | "code" | "conversation";

function Rewind({ sessionId, running, onRewound }: { sessionId: string; running: boolean; onRewound: () => void }) {
  const q = useQuery({ queryKey: ["code", "checkpoints", sessionId], queryFn: () => codeCheckpoints(sessionId), refetchInterval: 15_000 });
  const [target, setTarget] = useState<CodeCheckpoint | null>(null);
  const [scope, setScope] = useState<Scope>("both");
  const [result, setResult] = useState<string | null>(null);
  const rewind = useMutation({
    mutationFn: () => codeRewind(sessionId, target!.turn, scope),
    onSuccess: (r) => { setResult(r.output); setTarget(null); onRewound(); q.refetch(); },
  });
  if (q.isPending) return <Skeleton lines={3} />;
  if (q.isError) return <ErrorNotice error={q.error} title="Could not load rewind points" />;
  if (!q.data.enabled) return <Notice tone="info" title="Checkpoints are off">Set <code>checkpoints.enabled = true</code> to rewind file changes.</Notice>;
  const turns = [...q.data.turns].reverse();
  return (
    <div className="stack" style={{ gap: 8 }}>
      {result && <Notice tone="ok" title="Rewound"><pre className="small" style={{ whiteSpace: "pre-wrap", margin: 0 }}>{result}</pre></Notice>}
      {!turns.length && <p className="meta">Each prompt that changes files becomes a rewind point here.</p>}
      <ul className="plain-list">
        {turns.map((t) => (
          <li key={t.turn} className="list-row static checkpoint">
            <History size={14} aria-hidden />
            <div className="grow" style={{ minWidth: 0 }}>
              <div className="truncate" title={t.label}>{t.label || `Turn ${t.turn}`}</div>
              <div className="meta small">{t.files.length} file{t.files.length === 1 ? "" : "s"}{t.files.length ? `: ${t.files.map((f) => f.split(/[\\/]/).pop()).join(", ")}` : ""}</div>
            </div>
            <Button size="sm" variant="quiet" disabled={running} onClick={() => { setScope("both"); setTarget(t); }}>Rewind</Button>
          </li>
        ))}
      </ul>
      {target && (
        <Dialog
          open
          onClose={() => { if (!rewind.isPending) setTarget(null); }}
          title={`Rewind to before “${target.label || `turn ${target.turn}`}”?`}
          footer={
            <>
              <Button variant="quiet" onClick={() => setTarget(null)}>Cancel</Button>
              <Button variant="danger" busy={rewind.isPending} onClick={() => rewind.mutate()}>Rewind {scope === "both" ? "code and conversation" : scope}</Button>
            </>
          }
        >
          <Segmented
            label="What to rewind"
            value={scope}
            onChange={(v) => setScope(v as Scope)}
            options={[
              { value: "both", label: "Code and conversation" },
              { value: "code", label: "Code only" },
              { value: "conversation", label: "Conversation only", disabled: !target.conversation },
            ]}
          />
          <p className="small">This turn and every later one are undone. Files changed outside the agent since are kept.</p>
          {rewind.isError && <Notice tone="bad" title="Nothing was rewound">{errorMessage(rewind.error)}</Notice>}
        </Dialog>
      )}
    </div>
  );
}

function Section({ title, count, children }: { title: string; count?: number; children: React.ReactNode }) {
  return (
    <details className="cfg-section" open={count === undefined || count > 0}>
      <summary><strong>{title}</strong>{count !== undefined && <span className="meta"> {count}</span>}</summary>
      <div className="cfg-body">{children}</div>
    </details>
  );
}

function RuleEditor({ sessionId, onChange }: { sessionId: string; onChange: () => void }) {
  const [kind, setKind] = useState<"allow" | "ask" | "deny">("allow");
  const [rule, setRule] = useState("");
  const [error, setError] = useState<string | null>(null);
  const add = useMutation({
    mutationFn: () => codeAddRule(sessionId, kind, rule.trim()),
    onSuccess: () => { setRule(""); setError(null); onChange(); },
    onError: (e) => setError(errorMessage(e)),
  });
  return (
    <form className="stack" style={{ gap: 6 }} onSubmit={(e) => { e.preventDefault(); if (rule.trim()) add.mutate(); }}>
      <div className="row" style={{ gap: 6 }}>
        <select className="input" aria-label="Rule kind" value={kind} onChange={(e) => setKind(e.target.value as "allow" | "ask" | "deny")}>
          <option value="allow">Allow</option><option value="ask">Ask</option><option value="deny">Deny</option>
        </select>
        <input className="input grow mono" aria-label="Rule" value={rule} onChange={(e) => setRule(e.target.value)} placeholder="bash(npm test*)" />
        <Button size="sm" type="submit" busy={add.isPending}>Add rule</Button>
      </div>
      {error && <p className="small bad-text" role="alert">{error}</p>}
    </form>
  );
}

function Config({ sessionId }: { sessionId: string }) {
  const q = useQuery({ queryKey: ["code", "config", sessionId], queryFn: () => codeConfig(sessionId), refetchInterval: 30_000 });
  const removeRule = useMutation({ mutationFn: ({ kind, rule }: { kind: string; rule: string }) => codeRemoveRule(sessionId, kind, rule), onSuccess: () => q.refetch() });
  const forget = useMutation({ mutationFn: () => codeForgetApprovals(sessionId), onSuccess: () => q.refetch() });
  if (q.isPending) return <Skeleton lines={5} />;
  if (q.isError) return <ErrorNotice error={q.error} title="Could not load the session's configuration" />;
  const c = q.data;
  const hookEvents = Object.entries(c.hooks);
  return (
    <div className="stack" style={{ gap: 4 }}>
      <Section title="Permissions">
        {(["allow", "ask", "deny"] as const).map((kind) => (
          <div key={kind} className="cfg-rules">
            <span className="meta small">{kind === "allow" ? "Allow" : kind === "ask" ? "Ask" : "Deny"}</span>
            {c.permissions[kind].length ? (
              <ul className="chips">{c.permissions[kind].map((r) => (
                <li key={r} className="chip mono">{r}
                  <button type="button" className="chip-x" aria-label={`Remove ${kind} rule ${r}`} onClick={() => removeRule.mutate({ kind, rule: r })}>×</button>
                </li>
              ))}</ul>
            ) : <span className="meta small">none</span>}
          </div>
        ))}
        <RuleEditor sessionId={sessionId} onChange={() => q.refetch()} />
        <div className="cfg-rules">
          <span className="meta small">Always allowed in this session</span>
          {c.permissions.session_allowed.length ? (
            <>
              <ul className="chips">{c.permissions.session_allowed.map((a) => <li key={a.tool + a.target} className="chip mono">{a.tool}({a.target})</li>)}</ul>
              <Button size="sm" variant="quiet" busy={forget.isPending} onClick={() => forget.mutate()}>Forget these approvals</Button>
            </>
          ) : <span className="meta small">none yet</span>}
        </div>
      </Section>
      <Section title="Sandbox"><SandboxSection sessionId={sessionId} /></Section>
      <Section title="Hooks" count={hookEvents.length}>
        {hookEvents.length ? hookEvents.map(([event, rows]) => (
          <div key={event} className="cfg-rules">
            <span className="mono small">{event}</span>
            <ul className="plain-list">{rows.map((h, i) => <li key={i} className="small mono truncate" title={h.command}>{h.matcher && h.matcher !== "*" ? `[${h.matcher}] ` : ""}{h.command}</li>)}</ul>
          </div>
        )) : <p className="meta small">No hooks configured. Add them under <span className="mono">[hooks]</span> in the runtime settings.</p>}
      </Section>
      <Section title="Skills" count={c.skills.length}>
        <ul className="plain-list">{c.skills.map((k) => <li key={k.name} className="small"><span className="mono">/{k.name}</span> <span className="meta">{k.description}</span></li>)}</ul>
      </Section>
      <Section title="Plugins" count={c.plugins.length}>
        <ul className="plain-list">{c.plugins.map((p) => <li key={p.name} className="small">{p.name} <span className="meta">v{p.version}{p.enabled ? "" : " · off"}</span></li>)}</ul>
      </Section>
      <Section title="Memory files" count={c.memory.files.length}>
        {c.memory.files.length ? <ul className="plain-list">{c.memory.files.map((f) => <li key={f} className="small mono truncate" title={f}>{f}</li>)}</ul>
          : <p className="meta small">No memory file loaded. Run <span className="mono">/init</span> to create one for this project.</p>}
      </Section>
      <Section title="Tools" count={c.tools.length}>
        <ul className="chips">{c.tools.map((t) => <li key={t.name} className="chip mono" title={t.category}>{t.name}</li>)}</ul>
      </Section>
    </div>
  );
}

export type SideTab = "todos" | "work" | "files" | "tasks" | "agents" | "preview" | "artifacts" | "context" | "rewind" | "mcp" | "bookmarks" | "config";
const TAB_LABEL: Record<SideTab, string> = {
  todos: "Todos", work: "Work", files: "Files", tasks: "Tasks", agents: "Agents", preview: "Preview",
  artifacts: "Artifacts", context: "Context", rewind: "Rewind", mcp: "MCP", bookmarks: "Bookmarks", config: "Config",
};

export function SidePanel({ sessionId, cwd, todos, running, tab, setTab, onRewound, previewUrls, bookmarks, onJump }: {
  sessionId: string; cwd: string; todos: CodeTodo[]; running: boolean;
  tab: SideTab; setTab: (t: SideTab) => void; onRewound: () => void;
  previewUrls: string[]; bookmarks: BookmarkEntry[]; onJump: (key: string) => void;
}) {
  return (
    <aside className="code-side" aria-label="Session details">
      <div className="tabs wrap" role="tablist" aria-label="Session details">
        {(Object.keys(TAB_LABEL) as SideTab[]).map((t) => (
          <button key={t} role="tab" aria-selected={tab === t} onClick={() => setTab(t)}>
            {t === "todos" && todos.length ? `Todos (${todos.filter((x) => x.status !== "completed").length})` : TAB_LABEL[t]}
          </button>
        ))}
      </div>
      <div className="code-side-body">
        {tab === "todos" && <Todos todos={todos} />}
        {tab === "files" && <FileBrowser sessionId={sessionId} cwd={cwd} />}
        {tab === "tasks" && <Tasks sessionId={sessionId} />}
        {tab === "agents" && <Agents sessionId={sessionId} running={running} />}
        {tab === "context" && <Context sessionId={sessionId} />}
        {tab === "rewind" && <Rewind sessionId={sessionId} running={running} onRewound={onRewound} />}
        {tab === "config" && <Config sessionId={sessionId} />}
        {tab === "work" && <WorkPanel sessionId={sessionId} running={running} />}
        {tab === "mcp" && <McpPanel sessionId={sessionId} />}
        {tab === "artifacts" && <ArtifactsPanel sessionId={sessionId} />}
        {tab === "preview" && <PreviewPanel candidates={previewUrls} />}
        {tab === "bookmarks" && <BookmarksPanel items={bookmarks} onJump={onJump} />}
      </div>
    </aside>
  );
}
