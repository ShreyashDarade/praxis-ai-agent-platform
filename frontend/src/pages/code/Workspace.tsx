// Console pages for the code runtime beyond a single session: Spaces, Artifacts,
// background agents, triggers and usage. Each is a thin view over the runtime API.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, NavLink, useNavigate } from "react-router";
import { errorMessage } from "@/api/client";
import {
  codeArtifacts, codeBundle, codeCreateSessionIn, codeCreateSpace, codeCreateTrigger, codeDeleteArtifact,
  codeDeleteSpace, codeDeleteTrigger, codeForget, codeImport, codeRegistry, codeRespawn, codeRunTrigger, codeSpaces,
  codeTriggers, codeUpdateSpace, codeUpdateTrigger, codeUsage, codeDeleteSession,
} from "@/api/endpoints";
import type { CodeSpace } from "@/api/types";
import { useToast } from "@/components/toast";
import { Button, Empty, ErrorNotice, Notice, PageHeader, Skeleton, TextArea, TextField } from "@/components/ui";
import { ArtifactDetail } from "./Panels";
import { CodeGate } from "./shared";
import "@/styles/pages/code.css";

export function CodeSubNav() {
  const links = [
    ["/code", "Sessions"], ["/code/spaces", "Spaces"], ["/code/background", "Background"],
    ["/code/artifacts", "Artifacts"], ["/code/triggers", "Triggers"], ["/code/usage", "Usage"], ["/code/security", "Security"], ["/code/settings", "Settings"],
  ];
  return (
    <nav className="tabs code-subnav" aria-label="Code">
      {links.map(([to, label]) => <NavLink key={to} to={to} end className={({ isActive }) => (isActive ? "active" : "")} aria-current={undefined}>{label}</NavLink>)}
    </nav>
  );
}

function Frame({ title, intro, children }: { title: string; intro: string; children: React.ReactNode }) {
  return (
    <>
      <PageHeader eyebrow={<Link to="/code">Code</Link>} title={title} lead={intro} />
      <CodeSubNav />
      <CodeGate>{children}</CodeGate>
    </>
  );
}

// ------------------------------------------------------------------ Spaces

export function SpacesPage() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const toast = useToast();
  const q = useQuery({ queryKey: ["code", "spaces"], queryFn: codeSpaces });
  const [draft, setDraft] = useState({ name: "", folders: "", links: "", memory: "" });
  const [editing, setEditing] = useState<CodeSpace | null>(null);
  const lines = (t: string) => t.split("\n").map((x) => x.trim()).filter(Boolean);
  const create = useMutation({
    mutationFn: () => codeCreateSpace({ name: draft.name, folders: lines(draft.folders), links: lines(draft.links), memory: draft.memory }),
    onSuccess: () => { setDraft({ name: "", folders: "", links: "", memory: "" }); qc.invalidateQueries({ queryKey: ["code", "spaces"] }); toast({ tone: "ok", title: "Space created" }); },
    onError: (e) => toast({ tone: "bad", title: "Space not created", detail: errorMessage(e) }),
  });
  const save = useMutation({
    mutationFn: (sp: CodeSpace) => codeUpdateSpace(sp.id, { name: sp.name, folders: sp.folders, links: sp.links, memory: sp.memory }),
    onSuccess: () => { setEditing(null); qc.invalidateQueries({ queryKey: ["code", "spaces"] }); toast({ tone: "ok", title: "Space saved" }); },
    onError: (e) => toast({ tone: "bad", title: "Space not saved", detail: errorMessage(e) }),
  });
  const remove = useMutation({ mutationFn: (id: string) => codeDeleteSpace(id), onSuccess: () => qc.invalidateQueries({ queryKey: ["code", "spaces"] }) });
  const start = useMutation({
    mutationFn: (id: string) => codeCreateSessionIn({ space_id: id }),
    onSuccess: (s) => navigate(`/code/${s.id}`),
    onError: (e) => toast({ tone: "bad", title: "Session not started", detail: errorMessage(e) }),
  });
  return (
    <Frame title="Spaces" intro="A Space bundles the folders, links and notes of one project. Sessions started in it open in its folder and know its memory.">
      <div className="split-2">
        <section className="stack">
          {q.isPending ? <Skeleton lines={4} /> : q.isError ? <ErrorNotice error={q.error} title="Could not load Spaces" /> :
            q.data.spaces.length === 0 ? <Empty title="No Spaces yet">Create one with the form.</Empty> : q.data.spaces.map((sp) => (
              <article key={sp.id} className="card space-card">
                {editing?.id === sp.id ? (
                  <form className="stack" onSubmit={(e) => { e.preventDefault(); save.mutate(editing); }}>
                    <TextField label="Name" value={editing.name} onChange={(e) => setEditing({ ...editing, name: e.target.value })} />
                    <TextArea label="Folders, one per line" rows={3} value={editing.folders.join("\n")} onChange={(e) => setEditing({ ...editing, folders: lines(e.target.value) })} />
                    <TextArea label="Links, one per line" rows={2} value={editing.links.join("\n")} onChange={(e) => setEditing({ ...editing, links: lines(e.target.value) })} />
                    <TextArea label="Space memory (MEMORY.md)" rows={5} value={editing.memory} onChange={(e) => setEditing({ ...editing, memory: e.target.value })} />
                    <div className="row" style={{ gap: 8 }}><Button size="sm" variant="primary" type="submit" busy={save.isPending}>Save Space</Button><Button size="sm" variant="quiet" onClick={() => setEditing(null)}>Cancel</Button></div>
                  </form>
                ) : (
                  <>
                    <h2 className="card-title">{sp.name}</h2>
                    <ul className="plain-list small mono">{sp.folders.map((f) => <li key={f} className="truncate" title={f}>{f}</li>)}</ul>
                    {sp.links.length > 0 && <ul className="plain-list small">{sp.links.map((l) => <li key={l}><a href={l} target="_blank" rel="noreferrer noopener">{l}</a></li>)}</ul>}
                    {sp.memory && <p className="small meta space-memory">{sp.memory.slice(0, 240)}</p>}
                    <div className="row" style={{ gap: 8 }}>
                      <Button size="sm" variant="primary" busy={start.isPending} onClick={() => start.mutate(sp.id)}>Start a session here</Button>
                      <Button size="sm" variant="quiet" onClick={() => setEditing(sp)}>Edit</Button>
                      <Button size="sm" variant="quiet" onClick={() => remove.mutate(sp.id)}>Delete</Button>
                    </div>
                  </>
                )}
              </article>
            ))}
        </section>
        <form className="card stack" onSubmit={(e) => { e.preventDefault(); create.mutate(); }}>
          <h2 className="card-title">New Space</h2>
          <TextField label="Name" required value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} placeholder="Billing service" />
          <TextArea label="Folders, one per line (the first is where sessions start)" rows={3} value={draft.folders} onChange={(e) => setDraft({ ...draft, folders: e.target.value })} placeholder="C:\\projects\\billing" />
          <TextArea label="Links, one per line" rows={2} value={draft.links} onChange={(e) => setDraft({ ...draft, links: e.target.value })} placeholder="https://wiki.example/billing" />
          <TextArea label="Space memory" rows={4} value={draft.memory} onChange={(e) => setDraft({ ...draft, memory: e.target.value })} placeholder="Conventions, owners, how to run the tests" />
          <div><Button variant="primary" type="submit" busy={create.isPending} disabled={!draft.name.trim()}>Create Space</Button></div>
        </form>
      </div>
    </Frame>
  );
}

// ------------------------------------------------------------------ Background agents

export function BackgroundPage() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const toast = useToast();
  const q = useQuery({ queryKey: ["code", "registry"], queryFn: codeRegistry, refetchInterval: 5000 });
  const respawn = useMutation({ mutationFn: (id: string) => codeRespawn(id), onSuccess: (r) => { qc.invalidateQueries({ queryKey: ["code"] }); navigate(`/code/${r.id}`); } });
  const stop = useMutation({ mutationFn: (id: string) => codeDeleteSession(id), onSuccess: () => qc.invalidateQueries({ queryKey: ["code"] }) });
  const forget = useMutation({ mutationFn: (id: string) => codeForget(id), onSuccess: () => qc.invalidateQueries({ queryKey: ["code"] }) });
  const [target, setTarget] = useState({ url: "", token: "" });
  const teleport = useMutation({
    mutationFn: async (id: string) => {
      const bundle = await codeBundle(id);
      const res = await fetch(`${target.url.replace(/\/$/, "")}/v1/import`, {
        method: "POST", headers: { "Content-Type": "application/json", ...(target.token ? { Authorization: `Bearer ${target.token}` } : {}) },
        body: JSON.stringify({ transcript: bundle.transcript, meta: bundle.meta, keep_id: id }),
      });
      if (!res.ok) throw new Error(`${res.status}: ${await res.text()}`);
    },
    onSuccess: () => toast({ tone: "ok", title: "Session moved", detail: "It continues on the other server." }),
    onError: (e) => toast({ tone: "bad", title: "Session not moved", detail: errorMessage(e) }),
  });
  const [file, setFile] = useState<File | null>(null);
  const importOne = useMutation({
    mutationFn: async () => { const data = JSON.parse(await file!.text()); return codeImport({ transcript: data.transcript, meta: data.meta ?? {} }); },
    onSuccess: (r) => navigate(`/code/${r.id}`),
    onError: (e) => toast({ tone: "bad", title: "Import failed", detail: errorMessage(e) }),
  });
  return (
    <Frame title="Background agents" intro="Sessions keep running here after you close their tab. Stopped ones keep their conversation and can be reopened.">
      {q.isPending ? <Skeleton lines={5} /> : q.isError ? <ErrorNotice error={q.error} title="Could not load sessions" /> : (
        <div className="table-wrap">
          <table className="table">
            <thead><tr><th scope="col">Session</th><th scope="col">Status</th><th scope="col">Folder</th><th scope="col" className="num">Messages</th><th scope="col">Actions</th></tr></thead>
            <tbody>
              {q.data.sessions.map((r) => (
                <tr key={r.id}>
                  <td>{r.status === "running" ? <Link className="row-link" to={`/code/${r.id}`}>{r.title || r.id}</Link> : (r.title || r.id)}</td>
                  <td className="small">{r.status}{r.busy ? " · working" : ""}{r.pending ? ` · ${r.pending} waiting for you` : ""}</td>
                  <td className="small mono truncate" title={r.cwd}>{r.cwd}</td>
                  <td className="num small">{r.messages ?? "—"}</td>
                  <td className="row" style={{ gap: 6 }}>
                    {r.status === "running"
                      ? <Button size="sm" variant="quiet" onClick={() => stop.mutate(r.id)}>Stop</Button>
                      : <Button size="sm" variant="quiet" onClick={() => respawn.mutate(r.id)}>Reopen</Button>}
                    {target.url && r.status === "running" && <Button size="sm" variant="quiet" busy={teleport.isPending} onClick={() => teleport.mutate(r.id)}>Move</Button>}
                    <Button size="sm" variant="quiet" onClick={() => forget.mutate(r.id)}>Remove</Button>
                  </td>
                </tr>
              ))}
              {q.data.sessions.length === 0 && <tr><td colSpan={5} className="meta">No sessions yet. Start one from Sessions, or run praxis code --bg "a task".</td></tr>}
            </tbody>
          </table>
        </div>
      )}
      <div className="split-2" style={{ marginTop: 24 }}>
        <section className="card stack">
          <h2 className="card-title">Move sessions to another server</h2>
          <p className="small meta">Teleport sends the conversation of a running session to another Praxis server, which continues it.</p>
          <TextField label="Server address" value={target.url} onChange={(e) => setTarget({ ...target, url: e.target.value })} placeholder="http://10.0.0.5:8787" />
          <TextField label="Its token" type="password" value={target.token} onChange={(e) => setTarget({ ...target, token: e.target.value })} />
        </section>
        <section className="card stack">
          <h2 className="card-title">Import a session</h2>
          <p className="small meta">Continue a conversation exported from another Praxis server (its bundle JSON).</p>
          <input type="file" accept="application/json" aria-label="Session bundle file" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          <div><Button size="sm" disabled={!file} busy={importOne.isPending} onClick={() => importOne.mutate()}>Import session</Button></div>
        </section>
      </div>
    </Frame>
  );
}

// ------------------------------------------------------------------ Artifacts

export function ArtifactsPage() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["code", "artifacts"], queryFn: codeArtifacts, refetchInterval: 15_000 });
  const [openId, setOpenId] = useState<string | null>(null);
  const remove = useMutation({ mutationFn: (id: string) => codeDeleteArtifact(id), onSuccess: () => { setOpenId(null); qc.invalidateQueries({ queryKey: ["code", "artifacts"] }); } });
  return (
    <Frame title="Artifacts" intro="Live pages the agent publishes: reports, dashboards and small tools. Each keeps its versions, its own saved data and your comments.">
      {q.isPending ? <Skeleton lines={4} /> : q.isError ? <ErrorNotice error={q.error} title="Could not load artifacts" /> :
        q.data.artifacts.length === 0 ? <Empty title="No artifacts yet">Ask the agent to publish a page, for example "make a dashboard of the test results as an artifact".</Empty> : (
          <div className="split-2 artifacts-split">
            <ul className="plain-list">
              {q.data.artifacts.map((a) => (
                <li key={a.id}>
                  <button type="button" className="agent-row" aria-current={openId === a.id ? "true" : undefined} onClick={() => setOpenId(a.id)}>
                    <span className="grow truncate">{a.title}</span><span className="meta small">v{a.versions.length} · {a.created.slice(0, 10)}</span>
                  </button>
                </li>
              ))}
            </ul>
            <section aria-label="Artifact">
              {openId ? (
                <div className="stack">
                  <ArtifactDetail id={openId} />
                  <div><Button size="sm" variant="quiet" onClick={() => remove.mutate(openId)}>Delete artifact</Button></div>
                </div>
              ) : <p className="meta">Choose an artifact to preview it.</p>}
            </section>
          </div>
        )}
    </Frame>
  );
}

// ------------------------------------------------------------------ Triggers

export function TriggersPage() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const toast = useToast();
  const q = useQuery({ queryKey: ["code", "triggers"], queryFn: codeTriggers });
  const [draft, setDraft] = useState({ name: "", prompt: "", cwd: "" });
  const [secret, setSecret] = useState<{ webhook: string; secret: string } | null>(null);
  const refresh = () => qc.invalidateQueries({ queryKey: ["code", "triggers"] });
  const create = useMutation({
    mutationFn: () => codeCreateTrigger({ name: draft.name, prompt: draft.prompt, cwd: draft.cwd || null }),
    onSuccess: (t) => { setSecret({ webhook: t.webhook, secret: t.secret }); setDraft({ name: "", prompt: "", cwd: "" }); refresh(); },
    onError: (e) => toast({ tone: "bad", title: "Trigger not created", detail: errorMessage(e) }),
  });
  const run = useMutation({ mutationFn: (id: string) => codeRunTrigger(id), onSuccess: (r) => navigate(`/code/${r.session_id}`) });
  const toggle = useMutation({ mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) => codeUpdateTrigger(id, { enabled }), onSuccess: refresh });
  const remove = useMutation({ mutationFn: (id: string) => codeDeleteTrigger(id), onSuccess: refresh });
  return (
    <Frame title="Triggers" intro="A trigger is a saved prompt. Running it, by hand or from a webhook, starts a background session that works on it.">
      {secret && (
        <Notice tone="warn" title="Copy the webhook secret now">
          POST to <code>/code{secret.webhook}</code> with header <code>X-Praxis-Trigger-Secret: {secret.secret}</code>. It is not shown again.
        </Notice>
      )}
      <div className="split-2">
        <section>
          {q.isPending ? <Skeleton lines={3} /> : q.isError ? <ErrorNotice error={q.error} title="Could not load triggers" /> :
            q.data.triggers.length === 0 ? <Empty title="No triggers">Create one with the form.</Empty> : (
              <ul className="plain-list stack">
                {q.data.triggers.map((t) => (
                  <li key={t.id} className="card">
                    <h2 className="card-title">{t.name} <span className="meta small">{t.enabled ? "on" : "off"} · {t.runs} run{t.runs === 1 ? "" : "s"}</span></h2>
                    <p className="small">{t.prompt}</p>
                    <div className="row" style={{ gap: 8 }}>
                      <Button size="sm" variant="primary" disabled={!t.enabled} busy={run.isPending} onClick={() => run.mutate(t.id)}>Run now</Button>
                      <Button size="sm" variant="quiet" onClick={() => toggle.mutate({ id: t.id, enabled: !t.enabled })}>{t.enabled ? "Turn off" : "Turn on"}</Button>
                      <Button size="sm" variant="quiet" onClick={() => remove.mutate(t.id)}>Delete</Button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
        </section>
        <form className="card stack" onSubmit={(e) => { e.preventDefault(); create.mutate(); }}>
          <h2 className="card-title">New trigger</h2>
          <TextField label="Name" required value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} placeholder="Nightly dependency check" />
          <TextArea label="Prompt" required rows={4} value={draft.prompt} onChange={(e) => setDraft({ ...draft, prompt: e.target.value })} placeholder="Check for outdated dependencies and open a summary" />
          <TextField label="Folder (optional)" value={draft.cwd} onChange={(e) => setDraft({ ...draft, cwd: e.target.value })} />
          <div><Button variant="primary" type="submit" busy={create.isPending} disabled={!draft.name.trim() || !draft.prompt.trim()}>Create trigger</Button></div>
        </form>
      </div>
    </Frame>
  );
}

// ------------------------------------------------------------------ Usage

export function UsagePage() {
  const q = useQuery({ queryKey: ["code", "usage"], queryFn: codeUsage, refetchInterval: 30_000 });
  return (
    <Frame title="Usage" intro="Model use across every session on this machine. Limits are set under usage in the runtime settings.">
      {q.isPending ? <Skeleton lines={3} /> : q.isError ? <ErrorNotice error={q.error} title="Could not load usage" /> : (
        <div className="stack">
          <div className="grid grid-4">
            {(["today", "week"] as const).map((span) => (
              <article key={span} className="card stat-card">
                <h2 className="card-title">{span === "today" ? "Today" : "Last 7 days"}</h2>
                <p className="stat-value">{q.data[span].tokens.toLocaleString()}</p>
                <p className="small meta">tokens in {q.data[span].calls} calls ({q.data[span].input.toLocaleString()} in, {q.data[span].output.toLocaleString()} out)</p>
                {q.data[span].usd != null && <p className="small">${q.data[span].usd!.toFixed(4)}</p>}
              </article>
            ))}
          </div>
          <section className="card">
            <h2 className="card-title">Limits</h2>
            <ul className="plain-list small">
              {Object.entries(q.data.limits).filter(([k]) => k !== "ledger").map(([k, v]) => (
                <li key={k}>{k.replace(/_/g, " ")}: {v === null ? "none" : String(v)}</li>
              ))}
            </ul>
          </section>
        </div>
      )}
    </Frame>
  );
}
