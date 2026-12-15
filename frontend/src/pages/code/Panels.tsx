// Inspector panels for a code session: work (goal, task graph, monitors, findings),
// MCP servers, artifacts, live preview and bookmarks.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bookmark, ExternalLink, Plug, RefreshCw, Trash2 } from "lucide-react";
import { useState } from "react";
import { errorMessage } from "@/api/client";
import {
  codeAddMcp, codeArtifact, codeArtifacts, codeArtifactUrl, codeCommentArtifact, codeMcp, codeReconnectMcp,
  codeRemoveMcp, codeSandbox, codeSetSandbox, codeState,
} from "@/api/endpoints";
import type { Json } from "@/api/types";
import { Button, ErrorNotice, Skeleton, TextField } from "@/components/ui";

export function WorkPanel({ sessionId, running }: { sessionId: string; running: boolean }) {
  const q = useQuery({ queryKey: ["code", "state", sessionId], queryFn: () => codeState(sessionId), refetchInterval: running ? 2000 : 10_000 });
  if (q.isPending) return <Skeleton lines={4} />;
  if (q.isError) return <ErrorNotice error={q.error} title="Could not load the session's work" />;
  const st = q.data;
  const empty = !st.goal && !st.task_graph.length && !st.monitors.length && !st.findings.length;
  return (
    <div className="stack" style={{ gap: 14 }}>
      {empty && <p className="meta">The agent's goal, task graph, monitors and review findings show here as it creates them.</p>}
      {st.goal && (
        <section aria-label="Goal">
          <h3 className="panel-h">Goal <span className="meta small">{st.goal.status}</span></h3>
          <p className="small">{st.goal.goal}</p>
          {st.goal.criteria.length > 0 && <ul className="small plain-bullets">{st.goal.criteria.map((c) => <li key={c}>{c}</li>)}</ul>}
        </section>
      )}
      {st.task_graph.length > 0 && (
        <section aria-label="Task graph">
          <h3 className="panel-h">Task graph</h3>
          <ul className="plain-list graph-list">
            {st.task_graph.filter((t) => t.status !== "deleted").map((t) => {
              const waiting = t.blocked_by.filter((b) => st.task_graph.find((x) => x.id === b)?.status !== "completed");
              return (
                <li key={t.id} className={`graph-item ${t.status}`}>
                  <span className={`dot ${t.status === "completed" ? "ok" : t.status === "in_progress" ? "running" : ""}`} aria-hidden />
                  <span className="grow small">#{t.id} {t.subject}{t.owner ? <span className="meta"> · {t.owner}</span> : null}</span>
                  {waiting.length > 0 && <span className="meta small">waits on {waiting.map((w) => `#${w}`).join(", ")}</span>}
                </li>
              );
            })}
          </ul>
        </section>
      )}
      {st.monitors.length > 0 && (
        <section aria-label="Monitors">
          <h3 className="panel-h">Monitors</h3>
          {st.monitors.map((m) => (
            <details key={m.id} className="monitor">
              <summary className="small"><span className="mono">{m.id}</span> {m.description || m.command} <span className="meta">{m.status} · {m.lines} lines</span></summary>
              <pre className="terminal small">{m.recent.join("\n") || "(no output yet)"}</pre>
            </details>
          ))}
        </section>
      )}
      {st.findings.length > 0 && (
        <section aria-label="Findings">
          <h3 className="panel-h">Findings</h3>
          <ol className="finding-list">
            {st.findings.map((f, i) => (
              <li key={i} className="finding small"><span className="mono">{f.file}{f.line ? `:${f.line}` : ""}</span> {f.summary}</li>
            ))}
          </ol>
        </section>
      )}
    </div>
  );
}

export function McpPanel({ sessionId }: { sessionId: string }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["code", "mcp", sessionId], queryFn: () => codeMcp(sessionId), refetchInterval: 15_000 });
  const [form, setForm] = useState({ name: "", target: "", type: "stdio" });
  const [msg, setMsg] = useState<string | null>(null);
  const refresh = () => { void qc.invalidateQueries({ queryKey: ["code", "mcp", sessionId] }); void qc.invalidateQueries({ queryKey: ["code", "config", sessionId] }); };
  const add = useMutation({
    mutationFn: () => {
      const parts = form.target.trim().split(/\s+/);
      const body: Record<string, Json> = form.type === "stdio"
        ? { name: form.name.trim(), type: "stdio", command: parts[0], args: parts.slice(1) }
        : { name: form.name.trim(), type: form.type, url: form.target.trim() };
      return codeAddMcp(sessionId, body);
    },
    onSuccess: (r) => { setMsg(r.result); setForm({ name: "", target: "", type: form.type }); refresh(); },
    onError: (e) => setMsg(errorMessage(e)),
  });
  const remove = useMutation({ mutationFn: (name: string) => codeRemoveMcp(sessionId, name), onSuccess: refresh });
  const reconnect = useMutation({ mutationFn: (name: string) => codeReconnectMcp(sessionId, name), onSuccess: (r) => { setMsg(r.result); refresh(); } });
  return (
    <div className="stack" style={{ gap: 12 }}>
      {q.isPending ? <Skeleton lines={2} /> : q.isError ? <ErrorNotice error={q.error} title="Could not load MCP servers" /> : (
        q.data.servers.length === 0 ? <p className="meta">No MCP servers. Add one below, or put an mcpServers block in .mcp.json.</p> : (
          <ul className="plain-list">
            {q.data.servers.map((srv) => (
              <li key={srv.name} className="mcp-row">
                <span className={`dot ${srv.status === "connected" ? "ok" : srv.status === "failed" ? "error" : ""}`} aria-hidden />
                <div className="grow" style={{ minWidth: 0 }}>
                  <div className="small"><strong>{srv.name}</strong> <span className="meta">{srv.type} · {srv.tools.length} tools · {srv.status}</span></div>
                  <div className="mono small meta truncate" title={srv.target}>{srv.target}</div>
                  {srv.error && <div className="small bad-text">{srv.error}</div>}
                </div>
                <button type="button" className="btn btn-sm btn-quiet btn-icon" aria-label={`Reconnect ${srv.name}`} onClick={() => reconnect.mutate(srv.name)}><RefreshCw size={13} /></button>
                <button type="button" className="btn btn-sm btn-quiet btn-icon" aria-label={`Remove ${srv.name}`} onClick={() => remove.mutate(srv.name)}><Trash2 size={13} /></button>
              </li>
            ))}
          </ul>
        )
      )}
      <form className="stack" style={{ gap: 6 }} onSubmit={(e) => { e.preventDefault(); if (form.name && form.target) add.mutate(); }}>
        <h3 className="panel-h"><Plug size={13} aria-hidden /> Add a server</h3>
        <div className="segmented" role="group" aria-label="Transport">
          {["stdio", "http", "sse"].map((t) => (
            <button key={t} type="button" aria-pressed={form.type === t} onClick={() => setForm({ ...form, type: t })}>{t}</button>
          ))}
        </div>
        <TextField label="Name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="docs" />
        <TextField label={form.type === "stdio" ? "Command" : "URL"} value={form.target}
          onChange={(e) => setForm({ ...form, target: e.target.value })} placeholder={form.type === "stdio" ? "npx -y @modelcontextprotocol/server-filesystem ." : "https://example.com/mcp"} />
        <div><Button size="sm" type="submit" busy={add.isPending}>Add server</Button></div>
        {msg && <p className="small meta" role="status">{msg}</p>}
      </form>
    </div>
  );
}

export function ArtifactsPanel({ sessionId }: { sessionId: string }) {
  const q = useQuery({ queryKey: ["code", "artifacts"], queryFn: codeArtifacts, refetchInterval: 15_000 });
  const [openId, setOpenId] = useState<string | null>(null);
  if (q.isPending) return <Skeleton lines={3} />;
  if (q.isError) return <ErrorNotice error={q.error} title="Could not load artifacts" />;
  const list = q.data.artifacts.filter((a) => !sessionId || a.session === sessionId || true);
  if (!list.length) return <p className="meta">Pages the agent publishes with artifact_create show here.</p>;
  return (
    <div className="stack" style={{ gap: 8 }}>
      {list.map((a) => (
        <div key={a.id} className="artifact-row">
          <button type="button" className="agent-row" aria-expanded={openId === a.id} onClick={() => setOpenId(openId === a.id ? null : a.id)}>
            <span className="grow truncate">{a.title}</span><span className="meta small">v{a.versions.length}</span>
          </button>
          {openId === a.id && <ArtifactDetail id={a.id} />}
        </div>
      ))}
    </div>
  );
}

export function ArtifactDetail({ id }: { id: string }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["code", "artifact", id], queryFn: () => codeArtifact(id) });
  const [version, setVersion] = useState<number | undefined>();
  const [comment, setComment] = useState("");
  const send = useMutation({
    mutationFn: () => codeCommentArtifact(id, comment.trim()),
    onSuccess: () => { setComment(""); void qc.invalidateQueries({ queryKey: ["code", "artifact", id] }); },
  });
  if (q.isPending) return <Skeleton lines={3} />;
  if (q.isError) return <ErrorNotice error={q.error} title="Could not load the artifact" />;
  const a = q.data;
  const src = codeArtifactUrl(a.url, version);
  return (
    <div className="stack" style={{ gap: 8 }}>
      <div className="row" style={{ gap: 6 }}>
        <label className="small">Version{" "}
          <select className="input" value={version ?? a.versions.length} onChange={(e) => setVersion(Number(e.target.value))}>
            {a.versions.map((v) => <option key={v.n} value={v.n}>v{v.n}{v.note ? ` · ${v.note}` : ""}</option>)}
          </select>
        </label>
        <span className="spacer" />
        <a className="btn btn-sm btn-quiet" href={src} target="_blank" rel="noreferrer noopener"><ExternalLink size={13} aria-hidden /> Open</a>
      </div>
      <iframe className="artifact-frame" title={a.title} src={src} sandbox="allow-scripts allow-forms" />
      <ul className="plain-list small">{(a.comments ?? []).map((c) => <li key={c.id}><span className="meta">{c.at.slice(11, 16)}</span> {c.text}</li>)}</ul>
      <form className="row" style={{ gap: 6 }} onSubmit={(e) => { e.preventDefault(); if (comment.trim()) send.mutate(); }}>
        <input className="input grow" aria-label="Comment for the agent" value={comment} onChange={(e) => setComment(e.target.value)} placeholder="Leave a comment for the agent" />
        <Button size="sm" type="submit" busy={send.isPending}>Comment</Button>
      </form>
    </div>
  );
}

const PORT_RE = /https?:\/\/(?:localhost|127\.0\.0\.1|0\.0\.0\.0):(\d{2,5})[^\s"')]*/g;

/** Detects dev-server URLs in text (tool output, background tasks). */
export function detectUrls(texts: string[]): string[] {
  const found = new Set<string>();
  for (const t of texts) for (const m of t.matchAll(PORT_RE)) found.add(m[0].replace("0.0.0.0", "localhost"));
  return [...found].slice(-6);
}

export function PreviewPanel({ candidates }: { candidates: string[] }) {
  const [url, setUrl] = useState(candidates[candidates.length - 1] ?? "");
  const [shown, setShown] = useState(url);
  const [width, setWidth] = useState<"100%" | "768px" | "390px">("100%");
  const [key, setKey] = useState(0);
  return (
    <div className="stack" style={{ gap: 8 }}>
      <form className="row" style={{ gap: 6 }} onSubmit={(e) => { e.preventDefault(); setShown(url); setKey((k) => k + 1); }}>
        <input className="input grow" aria-label="Preview address" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="http://localhost:5173" />
        <Button size="sm" type="submit">Load</Button>
      </form>
      {candidates.length > 0 && (
        <div className="chips">{candidates.map((c) => <button key={c} type="button" className="chip mono" onClick={() => { setUrl(c); setShown(c); setKey((k) => k + 1); }}>{c}</button>)}</div>
      )}
      <div className="segmented" role="group" aria-label="Viewport">
        {(["100%", "768px", "390px"] as const).map((w) => <button key={w} type="button" aria-pressed={width === w} onClick={() => setWidth(w)}>{w === "100%" ? "Fit" : w}</button>)}
      </div>
      {shown ? <iframe key={key} className="preview-frame" style={{ width }} title="Preview" src={shown} /> :
        <p className="meta">Start a dev server (the agent's background tasks are scanned for addresses) or type an address.</p>}
    </div>
  );
}

export interface BookmarkEntry { key: string; text: string; at: number }

export function useBookmarks(sessionId: string) {
  const storageKey = `praxis.bookmarks.${sessionId}`;
  const read = (): BookmarkEntry[] => { try { return JSON.parse(localStorage.getItem(storageKey) ?? "[]"); } catch { return []; } };
  const [items, setItems] = useState<BookmarkEntry[]>(read);
  const save = (next: BookmarkEntry[]) => { setItems(next); localStorage.setItem(storageKey, JSON.stringify(next)); };
  const toggle = (key: string, text: string) =>
    save(items.some((b) => b.key === key) ? items.filter((b) => b.key !== key) : [...items, { key, text: text.slice(0, 300), at: Date.now() }]);
  return { items, toggle, has: (key: string) => items.some((b) => b.key === key) };
}

export function BookmarksPanel({ items, onJump }: { items: BookmarkEntry[]; onJump: (key: string) => void }) {
  if (!items.length) return <p className="meta">Bookmark an agent reply with its <Bookmark size={12} aria-label="bookmark" /> button to find it again here.</p>;
  return (
    <ul className="plain-list">
      {items.map((b) => (
        <li key={b.key}><button type="button" className="agent-row" onClick={() => onJump(b.key)}>
          <span className="grow small truncate">{b.text}</span><span className="meta small">{new Date(b.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</span>
        </button></li>
      ))}
    </ul>
  );
}

/** Where the agent's commands run: on this machine, or in the isolated sandbox VM. */
export function SandboxSection({ sessionId }: { sessionId: string }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["code", "sandbox", sessionId], queryFn: () => codeSandbox(sessionId) });
  const set = useMutation({
    mutationFn: (body: Partial<{ sandbox: string; network: string; allowed_domains: string[] }>) => codeSetSandbox(sessionId, body),
    onSuccess: (r) => qc.setQueryData(["code", "sandbox", sessionId], r),
  });
  const [domains, setDomains] = useState<string | null>(null);
  if (q.isPending) return <Skeleton lines={2} />;
  if (q.isError) return <ErrorNotice error={q.error} title="Could not load sandbox settings" />;
  const sb = q.data;
  return (
    <div className="stack" style={{ gap: 8 }}>
      <div className="segmented" role="group" aria-label="Where commands run">
        <button type="button" aria-pressed={sb.sandbox === "none"} onClick={() => set.mutate({ sandbox: "none" })}>This machine</button>
        <button type="button" aria-pressed={sb.sandbox === "wsl"} onClick={() => set.mutate({ sandbox: "wsl" })}>Sandbox VM</button>
      </div>
      {sb.sandbox === "wsl" && (
        <>
          <p className="meta small">Commands run in the {sb.distro} VM: the workspace is the only writable folder, secret files read as empty and nothing from Windows is visible.</p>
          <div className="segmented" role="group" aria-label="Sandbox network">
            {(["none", "proxy", "full"] as const).map((n) => (
              <button key={n} type="button" aria-pressed={sb.network === n} onClick={() => set.mutate({ network: n })}>
                {n === "none" ? "No network" : n === "proxy" ? "Allowed sites only" : "Full network"}
              </button>
            ))}
          </div>
          {sb.network === "proxy" && (
            <form className="stack" style={{ gap: 6 }} onSubmit={(e) => { e.preventDefault(); if (domains !== null) set.mutate({ allowed_domains: domains.split(/[\s,]+/).filter(Boolean) }); }}>
              <label className="small">Allowed sites
                <textarea className="input mono" rows={3} value={domains ?? sb.allowed_domains.join("\n")} onChange={(e) => setDomains(e.target.value)} />
              </label>
              <div><Button size="sm" type="submit" busy={set.isPending}>Save sites</Button></div>
            </form>
          )}
        </>
      )}
    </div>
  );
}
