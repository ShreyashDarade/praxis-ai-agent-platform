import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Download, MessagesSquare, Paperclip, RotateCw, Send, X, XCircle } from "lucide-react";
import { type KeyboardEvent, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router";
import { ApiError, errorMessage } from "@/api/client";
import { fetchArtifact, listConversations, listMessages, sendMessage, uploadAttachment } from "@/api/endpoints";
import { TERMINAL, type ExecutionMode, type Json, type Message, type TaskState } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { useToast } from "@/components/toast";
import {
  Button, CodeView, Empty, ErrorNotice, Notice, PageHeader, Segmented, Skeleton, StatusBadge, TextArea, Time, formatBytes,
} from "@/components/ui";
import { useTaskLive } from "@/lib/useTaskLive";
import { MODES } from "@/pages/tasks/TaskNew";
import "@/styles/pages/conversations.css";

// The reply is written after the task settles (the answer is composed from
// what ran, sometimes with a model call), so it can trail the task by a few
// seconds. After this long with no reply we stop waiting and say so.
const REPLY_GRACE_MS = 90_000;
// The server writes this limitation when a turn pauses for approval or an answer.
const PAUSED_MARK = /paused until you respond/i;

type SendBody = { text: string; mode: ExecutionMode; attachment_ids: string[] };

function conversationTitle(title: string | undefined): string {
  return title?.trim() || "Untitled conversation";
}

function isObject(v: Json): v is { [k: string]: Json } {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

// ---------- evidence and limitations ----------

/** Evidence summaries are JSON-encoded step outputs; show structure as code, a sentence as text. */
function SummaryView({ summary }: { summary: string }) {
  let parsed: Json | undefined;
  try {
    parsed = JSON.parse(summary) as Json;
  } catch {
    parsed = undefined; // truncated or plain text
  }
  const text = parsed === undefined ? summary : typeof parsed === "string" ? parsed : null;
  if (text !== null) {
    return text.length <= 280 && !text.includes("\n")
      ? <p className="small" style={{ overflowWrap: "anywhere" }}>{text}</p>
      : <CodeView value={text} maxHeight={260} />;
  }
  if (parsed === null || typeof parsed !== "object") return <p className="small">{String(parsed)}</p>;
  return <CodeView value={parsed} maxHeight={260} />;
}

function ArtifactButton({ artifactKey }: { artifactKey: string }) {
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  async function download() {
    setBusy(true);
    try {
      const blob = await fetchArtifact(artifactKey);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = artifactKey.split("/").pop() || "artifact";
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
    } catch (err) {
      toast({ tone: "bad", title: "Could not download the artifact", detail: errorMessage(err) });
    } finally {
      setBusy(false);
    }
  }
  return <Button size="sm" icon={<Download size={14} aria-hidden />} busy={busy} onClick={download}>Download artifact</Button>;
}

function EvidenceList({ items }: { items: Json[] }) {
  return (
    <details className="msg-extra">
      <summary>Evidence · {items.length} {items.length === 1 ? "step" : "steps"}</summary>
      <ol className="evidence-list">
        {items.map((item, i) => {
          if (!isObject(item)) return <li key={i}><CodeView value={item} maxHeight={260} /></li>;
          const step = typeof item.step === "number" ? item.step : null;
          const skill = typeof item.skill === "string" ? item.skill : null;
          const artifact = typeof item.artifact_key === "string" && item.artifact_key ? item.artifact_key : null;
          return (
            <li key={i}>
              <div className="row small">
                <strong>{step !== null ? `Step ${step + 1}` : `Item ${i + 1}`}</strong>
                {skill && <span className="chip">{skill}</span>}
              </div>
              {typeof item.summary === "string" ? <SummaryView summary={item.summary} />
                : item.summary !== undefined ? <CodeView value={item.summary} maxHeight={260} />
                : <CodeView value={item} maxHeight={260} />}
              {artifact && <div><ArtifactButton artifactKey={artifact} /></div>}
            </li>
          );
        })}
      </ol>
    </details>
  );
}

function LimitationList({ items }: { items: Json[] }) {
  return (
    <details className="msg-extra limits" open>
      <summary>What this reply could not do · {items.length}</summary>
      <ul className="limitations-list">
        {items.map((l, i) => <li key={i}>{typeof l === "string" ? l : <CodeView value={l} maxHeight={200} />}</li>)}
      </ul>
    </details>
  );
}

function TaskLink({ taskId }: { taskId: string }) {
  return (
    <Link to={`/tasks/${taskId}`} aria-label={`Open task ${taskId.slice(0, 8)}`}>
      Task <span className="mono">{taskId.slice(0, 8)}</span>
    </Link>
  );
}

function MessageItem({ m }: { m: Message }) {
  const isUser = m.role === "user";
  const who = isUser ? "You" : m.role === "assistant" ? "Praxis" : m.role;
  const files = m.attachment_ids?.length ?? 0;
  return (
    <article className={`msg ${isUser ? "user" : "assistant"}`}>
      <div className="who">
        <span>{who}</span>
        <span aria-hidden>·</span>
        <Time iso={m.created_at} />
        {m.task_id && <><span aria-hidden>·</span><TaskLink taskId={m.task_id} /></>}
      </div>
      <div className="bubble">{m.content}</div>
      {files > 0 && <span className="meta attach-note"><Paperclip size={12} aria-hidden />{files} {files === 1 ? "file" : "files"} attached</span>}
      {!isUser && m.limitations?.length > 0 && <LimitationList items={m.limitations} />}
      {!isUser && m.evidence?.length > 0 && <EvidenceList items={m.evidence} />}
    </article>
  );
}

// ---------- the in-flight turn ----------

function currentStep(task: TaskState | undefined): string | null {
  const item = task?.checklist?.find((c) => c.status === "running" || c.status === "in_progress");
  return item?.content ?? null;
}

function WorkingBubble({ taskId, task, label }: { taskId: string; task: TaskState | undefined; label: string }) {
  const step = currentStep(task);
  return (
    <div className="msg assistant working" role="status" aria-live="polite">
      <div className="who"><span>Praxis</span></div>
      <div className="bubble">
        <span className="spinner" aria-hidden />
        <span>{label}</span>
        <StatusBadge status={task?.status ?? "pending"} label={task ? undefined : "Starting"} />
      </div>
      {step && <span className="meta" style={{ overflowWrap: "anywhere" }}>Now: {step}</span>}
      <span className="meta"><Link to={`/tasks/${taskId}`}>Follow the task</Link></span>
    </div>
  );
}

// ---------- composer ----------

interface PendingFile {
  key: string;
  file: File;
  state: "uploading" | "ready" | "failed";
  attachmentId?: string;
  status?: string;
  error?: string;
}

function Composer({ canSend, blockedReason, sending, sendError, onSend }: {
  canSend: boolean;
  blockedReason: string | null;
  sending: boolean;
  sendError: string | null;
  onSend: (body: SendBody) => Promise<boolean>;
}) {
  const [text, setText] = useState("");
  const [mode, setMode] = useState<ExecutionMode>("read_only");
  const [files, setFiles] = useState<PendingFile[]>([]);
  const [error, setError] = useState<string | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  const patch = (key: string, next: Partial<PendingFile>) =>
    setFiles((all) => all.map((f) => (f.key === key ? { ...f, ...next } : f)));

  function upload(entry: PendingFile) {
    patch(entry.key, { state: "uploading", error: undefined });
    uploadAttachment(entry.file).then(
      (r) => patch(entry.key, { state: "ready", attachmentId: r.attachment_id, status: r.status }),
      (err) => patch(entry.key, { state: "failed", error: errorMessage(err) }),
    );
  }

  function pick(list: FileList | null) {
    if (!list?.length) return;
    const added: PendingFile[] = Array.from(list).map((file) => ({
      key: `${file.name}-${file.size}-${file.lastModified}-${Math.random().toString(36).slice(2)}`,
      file,
      state: "uploading",
    }));
    setFiles((all) => [...all, ...added]);
    added.forEach(upload);
    if (fileInput.current) fileInput.current.value = "";
  }

  const uploading = files.some((f) => f.state === "uploading");
  const failed = files.filter((f) => f.state === "failed");

  async function submit() {
    if (!canSend || sending || blockedReason) return;
    const t = text.trim();
    if (!t) { setError("Type a message first."); return; }
    if (uploading) { setError("Wait for the files to finish uploading."); return; }
    if (failed.length) { setError("Remove or retry the files that did not upload."); return; }
    setError(null);
    const ok = await onSend({ text: t, mode, attachment_ids: files.flatMap((f) => (f.attachmentId ? [f.attachmentId] : [])) });
    if (ok) {
      setText("");
      setFiles([]);
    }
  }

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void submit();
    }
  }

  const help = MODES.find((m) => m.value === mode)?.help;
  return (
    <form className="composer" onSubmit={(e) => { e.preventDefault(); void submit(); }} noValidate aria-label="Send a message">
      <TextArea
        label="Message"
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={onKeyDown}
        error={error ?? sendError}
        hint="Enter sends. Shift+Enter starts a new line."
        placeholder="Ask a question or follow up on the last answer"
        rows={3}
        disabled={!canSend}
      />
      {files.length > 0 && (
        <div className="stack" style={{ gap: 8 }}>
          <ul className="file-list" aria-label="Files for this message">
            {files.map((f) => (
              <li key={f.key} className={`file-chip ${f.state}`}>
                {f.state === "uploading" ? <span className="spinner" aria-hidden />
                  : f.state === "ready" ? <Check size={14} aria-hidden />
                  : <XCircle size={14} aria-hidden />}
                <span className="name" title={f.file.name}>{f.file.name}</span>
                <span className="state">
                  {f.state === "uploading" ? "Uploading…"
                    : f.state === "ready" ? `${formatBytes(f.file.size)} · ${(f.status ?? "uploaded").replace(/_/g, " ")}`
                    : "Upload failed"}
                </span>
                {f.state === "failed" && (
                  <Button size="sm" variant="quiet" icon={<RotateCw size={14} aria-hidden />} aria-label={`Retry uploading ${f.file.name}`} onClick={() => upload(f)} />
                )}
                <Button
                  size="sm"
                  variant="quiet"
                  icon={<X size={14} aria-hidden />}
                  aria-label={`Remove ${f.file.name}`}
                  onClick={() => setFiles((all) => all.filter((x) => x.key !== f.key))}
                />
              </li>
            ))}
          </ul>
          {failed.map((f) => (
            <span key={f.key} className="upload-error" role="alert">{f.file.name}: {f.error}</span>
          ))}
        </div>
      )}
      <div className="composer-bar">
        <Segmented label="How far may it go" value={mode} options={MODES.map(({ value, label }) => ({ value, label }))} onChange={setMode} />
        <div className="form-actions">
          <input
            ref={fileInput}
            type="file"
            multiple
            className="visually-hidden"
            tabIndex={-1}
            aria-hidden
            onChange={(e) => pick(e.target.files)}
          />
          <Button icon={<Paperclip size={16} aria-hidden />} disabled={!canSend} onClick={() => fileInput.current?.click()}>Attach files</Button>
          <Button
            type="submit"
            variant="primary"
            icon={<Send size={16} aria-hidden />}
            busy={sending}
            disabled={!canSend || Boolean(blockedReason) || uploading}
          >
            Send message
          </Button>
        </div>
      </div>
      <p className="meta" aria-live="polite">{blockedReason ?? (uploading ? "Uploading files. Send is available when they finish." : help)}</p>
    </form>
  );
}

// ---------- page ----------

function Thread({ conversationId }: { conversationId: string }) {
  const { can } = useAuth();
  const qc = useQueryClient();
  const messagesKey = useMemo(() => ["conversation", conversationId, "messages"], [conversationId]);
  const canSend = can("task:create");

  const convs = useQuery({ queryKey: ["conversations"], queryFn: listConversations });
  const conv = convs.data?.conversations.find((c) => c.id === conversationId);

  const [pollMs, setPollMs] = useState<number | false>(false);
  const msgs = useQuery({ queryKey: messagesKey, queryFn: () => listMessages(conversationId), refetchInterval: pollMs });
  const messages = useMemo(() => msgs.data?.messages ?? [], [msgs.data]);

  // The turn to follow: the one just sent, else the latest user message with a task.
  const [justSent, setJustSent] = useState<string | null>(null);
  const lastTurnTask = useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i--) if (messages[i].role === "user" && messages[i].task_id) return messages[i].task_id;
    return null;
  }, [messages]);
  const followId = justSent ?? lastTurnTask ?? undefined;
  const reply = useMemo(() => {
    if (!followId) return undefined;
    for (let i = messages.length - 1; i >= 0; i--) if (messages[i].role !== "user" && messages[i].task_id === followId) return messages[i];
    return undefined;
  }, [messages, followId]);

  const live = useTaskLive(followId);
  const task = live.data;
  const status = task?.status;
  const terminal = status ? TERMINAL.includes(status) : false;
  const awaiting = status === "awaiting_approval" || status === "awaiting_clarification";
  const pausedReply = Boolean(reply?.limitations?.some((l) => typeof l === "string" && PAUSED_MARK.test(l)));

  // Stop waiting for a reply that never comes.
  const [stuckFor, setStuckFor] = useState<string | null>(null);
  useEffect(() => {
    if (!followId || reply || !terminal) return;
    const updated = task?.updated_at ? Date.parse(task.updated_at) : NaN;
    const age = Number.isNaN(updated) ? 0 : Math.max(0, Date.now() - updated);
    const t = setTimeout(() => setStuckFor(followId), Math.max(0, REPLY_GRACE_MS - age));
    return () => clearTimeout(t);
  }, [followId, reply, terminal, task?.updated_at]);
  const stuck = Boolean(followId) && !reply && terminal && stuckFor === followId;

  // Waiting for the reply: the task is starting, running, or settled with the reply still being written.
  const working = Boolean(followId) && !reply && !awaiting && !stuck && !live.isError;

  // Poll messages only while a reply is due.
  const nextPoll: number | false = !followId || reply || stuck ? false : terminal ? 1500 : 4000;
  useEffect(() => setPollMs(nextPoll), [nextPoll]);

  // Fetch at once when the task settles or pauses, rather than at the next poll.
  useEffect(() => {
    if (terminal || awaiting) qc.invalidateQueries({ queryKey: messagesKey });
  }, [terminal, awaiting, followId, qc, messagesKey]);
  useEffect(() => {
    if (reply?.id) qc.invalidateQueries({ queryKey: ["conversations"] });
  }, [reply?.id, qc]);

  // Sending, with the user's text shown until the server's copy arrives.
  const [outbox, setOutbox] = useState<{ text: string; messageId?: string } | null>(null);
  const [sendError, setSendError] = useState<string | null>(null);
  const send = useMutation({ mutationFn: (body: SendBody) => sendMessage(conversationId, body) });
  async function onSend(body: SendBody): Promise<boolean> {
    setSendError(null);
    setOutbox({ text: body.text });
    try {
      const r = await send.mutateAsync(body);
      setOutbox({ text: body.text, messageId: r.message_id });
      setJustSent(r.task_id);
      qc.invalidateQueries({ queryKey: messagesKey });
      qc.invalidateQueries({ queryKey: ["conversations"] });
      qc.invalidateQueries({ queryKey: ["tasks"] });
      return true;
    } catch (err) {
      setOutbox(null);
      setSendError(errorMessage(err));
      return false;
    }
  }
  const outboxDelivered = Boolean(outbox?.messageId && messages.some((m) => m.id === outbox.messageId));
  useEffect(() => {
    if (outboxDelivered) setOutbox(null);
  }, [outboxDelivered]);
  const showOutbox = outbox && !outboxDelivered;

  // Keep the newest message in view.
  const endRef = useRef<HTMLDivElement>(null);
  const firstScroll = useRef(true);
  useEffect(() => {
    if (msgs.isPending) return;
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    endRef.current?.scrollIntoView({ block: "end", behavior: firstScroll.current || reduce ? "auto" : "smooth" });
    firstScroll.current = false;
  }, [msgs.isPending, messages.length, Boolean(showOutbox), working, awaiting, stuck]);

  const notFound = msgs.error instanceof ApiError && msgs.error.status === 404;

  return (
    <>
      <PageHeader
        eyebrow={<><Link to="/conversations">Conversations</Link>{conv?.connector_name && <> · <span className="chip">{conv.connector_name}</span></>}</>}
        title={
          <span style={{ fontSize: "var(--fs-h2)", lineHeight: "var(--lh-h2)", display: "block", maxWidth: "48ch", overflowWrap: "anywhere" }}>
            {convs.isPending ? "Conversation" : conversationTitle(conv?.title)}
          </span>
        }
        lead={conv ? <>Started <Time iso={conv.created_at} /></> : undefined}
      />

      {msgs.isPending ? <Skeleton lines={6} /> : msgs.isError ? (
        notFound
          ? <ErrorNotice error={msgs.error} title="This conversation does not exist, or it belongs to someone else" />
          : <ErrorNotice error={msgs.error} title="Could not load the messages" onRetry={() => msgs.refetch()} />
      ) : (
        <div className="conv-thread">
          {messages.length === 0 && !showOutbox ? (
            <Empty icon={<MessagesSquare aria-hidden />} title="No messages yet">
              {canSend
                ? "Ask a question below. Praxis plans it, runs what the selected mode allows, and replies with the evidence."
                : "Nothing has been said in this conversation."}
            </Empty>
          ) : (
            <div className="thread" aria-label="Messages">
              {messages.map((m) => <MessageItem key={m.id} m={m} />)}
              {showOutbox && (
                <article className="msg user msg-outbox" aria-busy>
                  <div className="who"><span>You</span><span aria-hidden>·</span><span>Sending…</span></div>
                  <div className="bubble">{outbox.text}</div>
                </article>
              )}
              {followId && working && (
                <WorkingBubble
                  taskId={followId}
                  task={task}
                  label={terminal ? "Writing the reply…" : "Praxis is working…"}
                />
              )}
              {followId && awaiting && (
                <Notice tone="warn" title={status === "awaiting_approval" ? "Waiting for your approval" : "Praxis needs an answer"}>
                  {status === "awaiting_approval"
                    ? "A step in this request changes something, so it does not run until a person approves it. "
                    : "Praxis asked a question it needs answered before it can go on. "}
                  <Link to={`/tasks/${followId}`}>{status === "awaiting_approval" ? "Open the task to approve or deny the step" : "Open the task to answer"}</Link>
                </Notice>
              )}
              {followId && pausedReply && !awaiting && !terminal && task && (
                <WorkingBubble taskId={followId} task={task} label="Continuing after your decision…" />
              )}
              {followId && pausedReply && terminal && (
                <Notice tone={status === "failed" ? "bad" : status === "completed" ? "ok" : "info"} title={`The paused request is now ${status === "completed" ? "complete" : status}`}>
                  Its result is on the task page, not in this thread. <Link to={`/tasks/${followId}`}>Open the task</Link>
                </Notice>
              )}
              {stuck && (
                <Notice tone="warn" title="The task finished, but no reply has arrived">
                  The result may still be on the task page. <Link to={`/tasks/${followId}`}>Open the task</Link>
                </Notice>
              )}
              {followId && live.isError && !reply && (
                <ErrorNotice error={live.error} title="Could not follow the task for this message" onRetry={() => live.refetch()} />
              )}
            </div>
          )}
        </div>
      )}

      {!msgs.isError && !msgs.isPending && (
        canSend ? (
          <Composer
            canSend={canSend}
            blockedReason={working ? "Praxis is still answering the last message. You can send the next one when the reply arrives." : null}
            sending={send.isPending}
            sendError={sendError}
            onSend={onSend}
          />
        ) : (
          <div className="composer"><Notice>Your role can read this conversation but cannot send messages.</Notice></div>
        )
      )}
      <div ref={endRef} aria-hidden />
    </>
  );
}

export default function ConversationThread() {
  const { conversationId } = useParams();
  if (!conversationId) return <ErrorNotice error="No conversation id in the address." title="Could not open the conversation" />;
  // Keyed so a different conversation starts with fresh turn state.
  return <Thread key={conversationId} conversationId={conversationId} />;
}
