// A `praxis code` session as a full-height workspace: sessions on the left,
// the streamed transcript and prompt in the middle, todos / files / tasks on
// the right, and a status strip with model, mode, context and tokens.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Eye, EyeOff, GitFork, Pencil, Plus, Trash2 } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, NavLink, useNavigate, useParams } from "react-router";
import { ApiError, errorMessage } from "@/api/client";
import {
  codeCancel, codeCreateSession, codeDeleteSession, codeExport, codeFork, codePatchSession, codeSend, codeSession,
  codeSessionList, codeTranscript,
} from "@/api/endpoints";
import type { CodeTodo } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { useToast } from "@/components/toast";
import { Button, Dialog, ErrorNotice, Notice, PageHeader, Skeleton } from "@/components/ui";
import { Composer, MODE_CYCLE } from "./Composer";
import { type Item, type NoteItem, type UserItem, applyEvent, closeStreaming, fromTranscript, isObj, num, str } from "./model";
import { CODE_MODES, CodeGate, detailOf } from "./shared";
import { type SideTab, SidePanel } from "./SidePanel";
import { TranscriptItem } from "./Transcript";
import "@/styles/pages/code.css";

export default function CodeSessionPage() {
  const { me, can } = useAuth();
  if (!me?.features.code_api || !can("code:execute")) {
    return (
      <>
        <PageHeader eyebrow={<><Link to="/code">Code</Link> · session</>} title="Session" />
        <CodeGate>{null}</CodeGate>
      </>
    );
  }
  return <Workspace />;
}

function SessionsRail({ current }: { current: string }) {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [filter, setFilter] = useState("");
  const list = useQuery({ queryKey: ["code", "sessions", "detail"], queryFn: codeSessionList, refetchInterval: 10_000 });
  const create = useMutation({
    mutationFn: () => codeCreateSession({}),
    onSuccess: (s) => { qc.invalidateQueries({ queryKey: ["code", "sessions"] }); navigate(`/code/${s.id}`); },
  });
  const needle = filter.trim().toLowerCase();
  const sessions = (list.data?.sessions ?? []).filter((s) => !needle || s.title.toLowerCase().includes(needle) || s.id.includes(needle));
  return (
    <nav className="code-sessions" aria-label="Code sessions">
      <Button size="sm" variant="primary" icon={<Plus size={14} aria-hidden />} busy={create.isPending} onClick={() => create.mutate()}>New session</Button>
      {create.isError && <p className="small bad-text">{errorMessage(create.error)}</p>}
      <input className="input session-search" type="search" placeholder="Search sessions" aria-label="Search sessions" value={filter} onChange={(e) => setFilter(e.target.value)} />
      <div className="rail-label" style={{ paddingLeft: 0, marginTop: 8 }}>Sessions</div>
      <ul className="plain-list">
        {sessions.map((s) => (
          <li key={s.id}>
            <NavLink to={`/code/${s.id}`} className="session-link" aria-current={s.id === current ? "page" : undefined} title={s.id}>
              <span className="session-title truncate">{s.title}</span>
              <span className="session-meta">
                {s.pending > 0 ? <span className="badge warn">waiting</span> : s.busy ? <span className="dot running" aria-label="running" /> : null}
                {s.forked_from && <GitFork size={12} aria-label="fork" />}
                <span className="meta">{s.messages} msg</span>
              </span>
            </NavLink>
          </li>
        ))}
        {list.isSuccess && !sessions.length && <li className="meta small">{needle ? "No session matches." : "No sessions yet."}</li>}
      </ul>
      <Link className="meta" to="/code" style={{ marginTop: 12 }}>All sessions</Link>
    </nav>
  );
}

function TitleEditor({ sessionId, title }: { sessionId: string; title: string }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(title);
  const save = useMutation({
    mutationFn: (t: string) => codePatchSession(sessionId, { title: t }),
    onSuccess: () => { setEditing(false); qc.invalidateQueries({ queryKey: ["code"] }); },
  });
  if (!editing) {
    return (
      <button type="button" className="session-name" onClick={() => { setValue(title); setEditing(true); }} title="Rename session">
        <span className="truncate">{title}</span><Pencil size={12} aria-hidden />
        <span className="visually-hidden">Rename session</span>
      </button>
    );
  }
  return (
    <form className="session-name-form" onSubmit={(e) => { e.preventDefault(); if (value.trim()) save.mutate(value.trim()); }}>
      <input className="input" aria-label="Session title" value={value} autoFocus maxLength={120} onChange={(e) => setValue(e.target.value)} onKeyDown={(e) => { if (e.key === "Escape") setEditing(false); }} />
      <Button size="sm" type="submit" busy={save.isPending}>Save title</Button>
      {save.isError && <span className="small bad-text">{errorMessage(save.error)}</span>}
    </form>
  );
}

function Workspace() {
  const { sessionId = "" } = useParams();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const toast = useToast();
  const [confirmDelete, setConfirmDelete] = useState(false);
  const status = useQuery({
    queryKey: ["code", "session", sessionId],
    queryFn: () => codeSession(sessionId),
    refetchInterval: 15_000,
    retry: (count, err) => !(err instanceof ApiError && err.status === 404) && count < 2,
  });
  const transcript = useQuery({
    queryKey: ["code", "transcript", sessionId],
    queryFn: () => codeTranscript(sessionId),
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });
  const history = useMemo(() => (transcript.data ? fromTranscript(transcript.data.messages) : []), [transcript.data]);
  const [live, setLive] = useState<Item[]>([]);
  const [draft, setDraft] = useState("");
  const [composerError, setComposerError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [turnUsage, setTurnUsage] = useState({ input: 0, output: 0 });
  const [liveTodos, setLiveTodos] = useState<CodeTodo[] | null>(null);
  const [focus, setFocus] = useState(false);
  const [tab, setTab] = useState<SideTab>("todos");
  const abortRef = useRef<AbortController | null>(null);
  const stopTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const keyRef = useRef(0);
  const logRef = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true);
  const nextKey = () => `l${keyRef.current++}`;

  useEffect(() => { setLive([]); setLiveTodos(null); }, [sessionId]);
  useEffect(() => () => { abortRef.current?.abort(); clearTimeout(stopTimer.current); }, []);
  const items = useMemo(() => [...history, ...live], [history, live]);
  useEffect(() => {
    const el = logRef.current;
    if (el && stickRef.current) el.scrollTop = el.scrollHeight;
  }, [items]);

  const append = (item: Omit<NoteItem, "key"> | Omit<UserItem, "key">) => {
    const key = nextKey();
    setLive((all) => [...all, { ...item, key } as Item]);
    return key;
  };

  async function send(text: string) {
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    stickRef.current = true;
    setRunning(true);
    setStopping(false);
    setComposerError(null);
    setDraft("");
    setTurnUsage({ input: 0, output: 0 });
    const userKey = append({ kind: "user", text });
    let sawEnd = false;
    let sawEvent = false;
    try {
      for await (const ev of codeSend(sessionId, text, ctrl.signal)) {
        sawEvent = true;
        if (ev.kind === "usage") setTurnUsage((u) => ({ input: u.input + num(ev.data?.input_tokens), output: u.output + num(ev.data?.output_tokens) }));
        if (ev.kind === "turn_end" || ev.kind === "cancelled") sawEnd = true;
        if (ev.kind === "tool_start" && ev.data?.name === "todo_write" && isObj(ev.data.input) && Array.isArray(ev.data.input.todos)) {
          setLiveTodos(ev.data.input.todos.filter(isObj).map((t) => ({ content: str(t.content), status: str(t.status) })));
        }
        if (ev.kind === "mode_changed" || ev.kind === "session_renamed") qc.invalidateQueries({ queryKey: ["code"] });
        if (ev.kind === "subagent_start") setTab("agents");
        if (ev.kind === "subagent_end") qc.invalidateQueries({ queryKey: ["code", "subagents", sessionId] });
        const key = nextKey();
        setLive((all) => applyEvent(all, ev, key));
      }
    } catch (err) {
      if (ctrl.signal.aborted) {
        if (!sawEnd) append({ kind: "note", tone: "info", text: "Stopped. The server cancels the turn." });
      } else if (err instanceof ApiError && err.status === 409) {
        setLive((all) => all.filter((i) => i.key !== userKey));
        setDraft(text);
        setComposerError("This session is already running a turn (perhaps in another tab). Wait for it or stop it, then send again.");
      } else {
        append({ kind: "note", tone: "bad", text: sawEvent ? `The stream broke off: ${detailOf(err)}` : `Not sent: ${detailOf(err)}` });
      }
    } finally {
      clearTimeout(stopTimer.current);
      abortRef.current = null;
      setRunning(false);
      setStopping(false);
      setLive((all) => closeStreaming(all));
      qc.invalidateQueries({ queryKey: ["code", "session", sessionId] });
      qc.invalidateQueries({ queryKey: ["code", "files", sessionId] });
      qc.invalidateQueries({ queryKey: ["code", "tasks", sessionId] });
      qc.invalidateQueries({ queryKey: ["code", "context", sessionId] });
      qc.invalidateQueries({ queryKey: ["code", "checkpoints", sessionId] });
      qc.invalidateQueries({ queryKey: ["code", "sessions"] });
    }
  }

  async function stop() {
    const ctrl = abortRef.current;
    setStopping(true);
    try {
      await codeCancel(sessionId);
    } catch (err) {
      append({ kind: "note", tone: "warn", text: `The server did not confirm the stop (${errorMessage(err)}); closing the stream.` });
      ctrl?.abort();
      return;
    }
    if (ctrl && !ctrl.signal.aborted && abortRef.current === ctrl) stopTimer.current = setTimeout(() => ctrl.abort(), 3000);
  }

  const setMode = useMutation({
    mutationFn: (mode: string) => codePatchSession(sessionId, { mode }),
    onSuccess: (r) => {
      setLive((all) => [...all, { kind: "note", key: nextKey(), tone: "info", text: `Permission mode is now ${CODE_MODES.find((m) => m.value === r.mode)?.label ?? r.mode}.` }]);
      qc.invalidateQueries({ queryKey: ["code", "session", sessionId] });
    },
    onError: (err) => toast({ tone: "bad", title: "Mode not changed", detail: errorMessage(err) }),
  });
  const fork = useMutation({
    mutationFn: () => codeFork(sessionId),
    onSuccess: (r) => {
      qc.invalidateQueries({ queryKey: ["code", "sessions"] });
      toast({ tone: "ok", title: "Session forked", detail: "The copy starts with this conversation." });
      navigate(`/code/${r.id}`);
    },
    onError: (err) => toast({ tone: "bad", title: "Not forked", detail: errorMessage(err) }),
  });
  const exportMd = useMutation({
    mutationFn: () => codeExport(sessionId),
    onSuccess: (md) => {
      const url = URL.createObjectURL(new Blob([md], { type: "text/markdown" }));
      const a = document.createElement("a");
      a.href = url;
      a.download = `praxis-${sessionId}.md`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    },
    onError: (err) => toast({ tone: "bad", title: "Export failed", detail: errorMessage(err) }),
  });
  const onRewound = () => {
    setLive([]);
    setLiveTodos(null);
    void transcript.refetch();
    qc.invalidateQueries({ queryKey: ["code", "session", sessionId] });
    qc.invalidateQueries({ queryKey: ["code", "files", sessionId] });
    qc.invalidateQueries({ queryKey: ["code", "context", sessionId] });
  };

  const remove = useMutation({
    mutationFn: () => codeDeleteSession(sessionId),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["code", "sessions"] });
      qc.removeQueries({ queryKey: ["code", "session", sessionId] });
      toast({ tone: "ok", title: "Session deleted" });
      navigate("/code");
    },
  });

  if (status.isPending) return <Skeleton lines={8} />;
  if (status.isError) {
    const gone = status.error instanceof ApiError && status.error.status === 404;
    return (
      <>
        <PageHeader eyebrow={<Link to="/code">Code</Link>} title="Session" />
        {gone ? (
          <Notice tone="warn" title="This session no longer exists">
            It was deleted, closed after a period without use, or the server restarted. <Link to="/code">Start a new session</Link>.
          </Notice>
        ) : <ErrorNotice error={status.error} title="Could not load this session" onRetry={() => status.refetch()} />}
      </>
    );
  }
  const s = status.data;
  const todos = liveTodos ?? s.todos ?? [];
  const ctx = s.context;
  const pct = ctx && ctx.window_tokens ? Math.min(100, Math.round((ctx.used_tokens / ctx.window_tokens) * 100)) : 0;
  const cycleMode = () => {
    if (running || setMode.isPending) return;
    const i = MODE_CYCLE.indexOf(s.mode as (typeof MODE_CYCLE)[number]);
    setMode.mutate(MODE_CYCLE[(i + 1) % MODE_CYCLE.length]);
  };
  const toolCount = items.filter((i) => i.kind === "tool" || i.kind === "subagent").length;
  const shown = focus ? items.filter((i) => i.kind !== "tool" && i.kind !== "subagent" && i.kind !== "output" && i.kind !== "summary") : items;

  return (
    <div className="code-app">
      <SessionsRail current={sessionId} />
      <section className="code-main" aria-label="Agent">
        <header className="code-strip">
          <div className="strip-id">
            <TitleEditor key={s.title} sessionId={sessionId} title={s.title || "New session"} />
            <span className="mono truncate meta strip-cwd" title={s.cwd}>{s.cwd}</span>
          </div>
          {s.model && <span className="chip" title="Model">{s.model.provider}:{s.model.name}</span>}
          <label className="mode-select">
            <span className="visually-hidden">Permission mode</span>
            <select value={s.mode} disabled={running || setMode.isPending} onChange={(e) => setMode.mutate(e.target.value)} title={CODE_MODES.find((m) => m.value === s.mode)?.help ?? "Shift+Tab in the prompt cycles the mode"}>
              {CODE_MODES.map((m) => <option key={m.value} value={m.value}>{m.label} mode</option>)}
              {!CODE_MODES.some((m) => m.value === s.mode) && <option value={s.mode}>{s.mode} mode</option>}
            </select>
          </label>
          {ctx && (
            <button type="button" className="ctx" onClick={() => setTab("context")} title={`${ctx.used_tokens.toLocaleString()} of ${ctx.window_tokens.toLocaleString()} context tokens: show breakdown`}>
              <span className="ctx-bar" aria-hidden><span style={{ width: `${pct}%` }} /></span>
              <span className="meta">{pct}% context</span>
            </button>
          )}
          <span className="meta" title="Tokens this session">{(s.usage?.input_tokens ?? 0).toLocaleString()} in · {(s.usage?.output_tokens ?? 0).toLocaleString()} out</span>
        </header>
        <div className="code-actions" role="toolbar" aria-label="Session actions">
          <Button size="sm" variant="quiet" aria-pressed={focus} icon={focus ? <EyeOff size={14} aria-hidden /> : <Eye size={14} aria-hidden />} onClick={() => setFocus((f) => !f)}>
            {focus ? "Show tool calls" : "Focus view"}
          </Button>
          <Button size="sm" variant="quiet" icon={<GitFork size={14} aria-hidden />} busy={fork.isPending} disabled={running || !s.messages} onClick={() => fork.mutate()}>Fork session</Button>
          <Button size="sm" variant="quiet" icon={<Download size={14} aria-hidden />} busy={exportMd.isPending} disabled={!s.messages} onClick={() => exportMd.mutate()}>Export</Button>
          <span className="spacer" />
          <Button size="sm" variant="quiet" icon={<Trash2 size={14} aria-hidden />} onClick={() => setConfirmDelete(true)}>Delete session</Button>
        </div>
        {s.busy && !running && (
          <Notice tone="warn" title="Another client is running a turn in this session">Messages are refused until it finishes.</Notice>
        )}
        <div
          ref={logRef}
          className="code-log"
          tabIndex={0}
          aria-label="Conversation with the agent"
          aria-live="polite"
          onScroll={(e) => {
            const el = e.currentTarget;
            stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
          }}
        >
          {transcript.isPending ? <Skeleton lines={4} /> : transcript.isError ? (
            <ErrorNotice error={transcript.error} title="Could not load earlier messages" onRetry={() => transcript.refetch()} />
          ) : null}
          {!transcript.isPending && items.length === 0 && (
            <div className="code-welcome">
              <p className="lead">What should we work on?</p>
              <p className="meta">Ask for a change in this workspace, or type <kbd>/</kbd> for commands (try <span className="mono">/help</span>, <span className="mono">/plan</span>, <span className="mono">/status</span>) and <kbd>@</kbd> to mention a file.</p>
            </div>
          )}
          {focus && toolCount > 0 && <div className="turn-summary">Focus view: {toolCount} tool call{toolCount === 1 ? "" : "s"} hidden</div>}
          {shown.map((item) => <TranscriptItem key={item.key} item={item} sessionId={sessionId} running={running} />)}
          {running && (
            <div className="working" role="status">
              <span className="spinner" aria-hidden /> Working…
              {(turnUsage.input > 0 || turnUsage.output > 0) && <span className="meta"> {turnUsage.input.toLocaleString()} in / {turnUsage.output.toLocaleString()} out tokens</span>}
              <span className="meta"> · Esc to stop</span>
            </div>
          )}
        </div>
        <Composer
          sessionId={sessionId}
          running={running}
          stopping={stopping}
          mode={s.mode}
          error={composerError}
          draft={draft}
          setDraft={(v) => { setDraft(v); if (composerError) setComposerError(null); }}
          onSend={(t) => void send(t)}
          onStop={() => void stop()}
          onCycleMode={cycleMode}
        />
      </section>
      <SidePanel sessionId={sessionId} cwd={s.cwd} todos={todos} running={running} tab={tab} setTab={setTab} onRewound={onRewound} />
      {confirmDelete && (
        <Dialog
          open
          onClose={() => { if (!remove.isPending) setConfirmDelete(false); }}
          title="Delete this session?"
          footer={
            <>
              <Button variant="quiet" onClick={() => setConfirmDelete(false)}>Keep session</Button>
              <Button variant="danger" busy={remove.isPending} onClick={() => remove.mutate()}>Delete session</Button>
            </>
          }
        >
          <p className="small">The agent stops any running turn and the session closes. Files it changed stay as they are.</p>
          {remove.isError && <Notice tone="bad" title="The session was not deleted">{errorMessage(remove.error)}</Notice>}
        </Dialog>
      )}
    </div>
  );
}
