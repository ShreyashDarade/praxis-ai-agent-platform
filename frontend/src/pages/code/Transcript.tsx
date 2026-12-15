// The session transcript, rendered the way a terminal coding agent reads:
// your prompts, the agent's markdown, and one compact card per tool call
// (edits as diffs, shell commands as a terminal, reads and searches folded).
import { diffLines } from "diff";
import {
  Bookmark, Bot, Check, ChevronRight, CircleDashed, FilePen, FilePlus2, FileSearch, FileText, Globe, Hand, ListTodo,
  Loader2, MessageCircleQuestion, Search, SquareTerminal, Trash2, Wrench, X,
} from "lucide-react";
import { useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { errorMessage } from "@/api/client";
import { codeAnswer } from "@/api/endpoints";
import type { Json } from "@/api/types";
import { Button, TextField } from "@/components/ui";
import { CardView } from "./Cards";
import { HunkReview, PlanReview } from "./HunkReview";
import { type Item, type Obj, type PermissionItem, type SubagentItem, type ToolItem, isObj, str } from "./model";

const OUTPUT_LIMIT = 4000;

export function Markdown({ text }: { text: string }) {
  return (
    <div className="md">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={{ a: ({ node: _n, ...p }) => <a {...p} target="_blank" rel="noreferrer noopener" /> }}>
        {text}
      </ReactMarkdown>
    </div>
  );
}

function clip(text: string, limit = OUTPUT_LIMIT): string {
  return text.length > limit ? `${text.slice(0, limit)}\n… ${(text.length - limit).toLocaleString()} more characters` : text;
}

function Diff({ before, after }: { before: string; after: string }) {
  const parts = diffLines(before, after);
  return (
    <pre className="diff" tabIndex={0} aria-label="Changes">
      {parts.flatMap((p, i) =>
        p.value.replace(/\n$/, "").split("\n").map((line, j) => (
          <span key={`${i}-${j}`} className={p.added ? "add" : p.removed ? "del" : "ctx"}>
            <span className="sign" aria-hidden>{p.added ? "+" : p.removed ? "-" : " "}</span>
            {line || " "}
            {"\n"}
          </span>
        )),
      )}
    </pre>
  );
}

function TodoList({ todos }: { todos: Json }) {
  const list = Array.isArray(todos) ? todos.filter(isObj) : [];
  return (
    <ul className="todo-list">
      {list.map((t, i) => (
        <li key={i} className={`todo ${str(t.status)}`}>
          {t.status === "completed" ? <Check size={14} aria-label="done" /> : t.status === "in_progress" ? <Loader2 size={14} aria-label="in progress" /> : <CircleDashed size={14} aria-label="to do" />}
          <span>{str(t.content)}</span>
        </li>
      ))}
    </ul>
  );
}

const TOOL_META: Record<string, { label: string; icon: typeof Wrench; target: (i: Obj) => string }> = {
  read_file: { label: "Read", icon: FileText, target: (i) => str(i.path) },
  write_file: { label: "Write", icon: FilePlus2, target: (i) => str(i.path) },
  edit_file: { label: "Update", icon: FilePen, target: (i) => str(i.path) },
  delete_file: { label: "Delete", icon: Trash2, target: (i) => str(i.path) },
  bash: { label: "Bash", icon: SquareTerminal, target: (i) => str(i.command) },
  glob: { label: "Search files", icon: FileSearch, target: (i) => str(i.pattern) },
  grep: { label: "Search text", icon: Search, target: (i) => str(i.pattern) },
  todo_write: { label: "Update todos", icon: ListTodo, target: () => "" },
  exit_plan_mode: { label: "Plan", icon: ListTodo, target: () => "" },
  web_fetch: { label: "Fetch", icon: Globe, target: (i) => str(i.url) },
  web_search: { label: "Web search", icon: Search, target: (i) => str(i.query) },
  agent: { label: "Agent", icon: Bot, target: (i) => str(i.description) },
  ask_user_question: { label: "Question", icon: MessageCircleQuestion, target: () => "" },
};

export function ToolCard({ item }: { item: ToolItem }) {
  const input: Obj = isObj(item.input) ? item.input : {};
  const meta = TOOL_META[item.name];
  const Icon = meta?.icon ?? Wrench;
  const target = meta ? meta.target(input) : item.description;
  const startsOpen = item.name === "edit_file" || item.name === "write_file" || item.name === "todo_write" || item.name === "exit_plan_mode" || Boolean(item.isError);
  const [open, setOpen] = useState(startsOpen);
  const state = !item.done ? "running" : item.isError ? "error" : "ok";

  let body: React.ReactNode = null;
  if (item.name === "edit_file") body = <Diff before={str(input.old_string)} after={str(input.new_string)} />;
  else if (item.name === "write_file") body = <Diff before="" after={str(input.content)} />;
  else if (item.name === "todo_write") body = <TodoList todos={input.todos ?? []} />;
  else if (item.name === "exit_plan_mode") body = <Markdown text={str(input.plan)} />;
  else if (item.name === "bash") body = (
    <pre className="terminal" tabIndex={0}><span className="prompt">$ </span>{str(input.command)}{item.output !== undefined ? `\n${clip(item.output)}` : ""}</pre>
  );
  else if (item.output !== undefined) body = <pre className="tool-output" tabIndex={0}>{clip(item.output)}</pre>;
  const showResult = item.output !== undefined && item.isError && item.name !== "bash";

  return (
    <div className={`tool-card ${state}`}>
      <button type="button" className="tool-head" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <span className={`dot ${state}`} aria-hidden />
        <Icon size={15} aria-hidden />
        <strong>{meta?.label ?? item.name}</strong>
        {target && <span className="tool-target">{target}</span>}
        <span className="spacer" />
        <span className="meta">{state === "running" ? "running…" : state === "error" ? "failed" : ""}</span>
        <ChevronRight size={14} className="chev" aria-hidden />
      </button>
      {open && (
        <div className="tool-body">
          {body}
          {showResult && (item.name === "edit_file" || item.name === "write_file" || item.name === "todo_write") && (
            <pre className="tool-output error">{clip(item.output ?? "")}</pre>
          )}
        </div>
      )}
    </div>
  );
}

export function PermissionPrompt({ sessionId, item, active }: { sessionId: string; item: PermissionItem; active: boolean }) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [applied, setApplied] = useState<string | null>(null);
  const answer = async (allow: boolean, remember: boolean, which: string, content: string | null = null, message?: string) => {
    setBusy(which);
    setError(null);
    try {
      await codeAnswer(sessionId, item.id, allow, message ?? note.trim(), remember, content);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(null);
    }
  };
  const open = active && !item.outcome;
  // Number keys answer the prompt, as in a terminal agent: 1 yes, 2 always, 3 no.
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement;
      if (el.tagName === "TEXTAREA" || (el.tagName === "INPUT" && (el as HTMLInputElement).type !== "button")) return;
      if (e.key === "1") void answer(true, false, "yes");
      else if (e.key === "2" && !item.plan) void answer(true, true, "always");
      else if (e.key === "3") void answer(false, false, "no");
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  return (
    <div className={`permission ${item.outcome ?? (open ? "open" : "closed")}`} role="group" aria-label={item.plan ? "Plan approval" : "Permission request"}>
      <div className="row"><Hand size={16} aria-hidden /><strong>{item.plan ? "Approve this plan?" : "Do you want to allow this?"}</strong></div>
      {item.plan && open ? (
        <PlanReview plan={item.description} disabled={busy !== null}
          onApprove={() => answer(true, false, "yes")} onReject={(fb) => answer(false, false, "no", null, fb)} />
      ) : item.plan ? <Markdown text={item.description} /> : <p className="small mono-line">{item.description}</p>}
      {item.reason && <p className="meta">{item.reason}</p>}
      {item.proposal && open && (
        <HunkReview proposal={item.proposal} disabled={busy !== null}
          onSubmit={(content, summary) => { setApplied(summary); void answer(true, false, "yes", content); }} />
      )}
      {item.outcome ? (
        <p className={`small ${item.outcome === "allowed" ? "ok-text" : "bad-text"}`}>{item.outcome === "allowed" ? `Allowed${applied ? ` (${applied})` : ""}` : "Denied"}</p>
      ) : open && item.plan ? null : open ? (
        <>
          <ol className="choices">
            <li><Button size="sm" variant="primary" busy={busy === "yes"} onClick={() => answer(true, false, "yes")}>{item.plan ? "Approve plan" : "Allow this action"}</Button><kbd>1</kbd></li>
            {!item.plan && <li><Button size="sm" busy={busy === "always"} onClick={() => answer(true, true, "always")}>Always allow {item.tool}</Button><kbd>2</kbd></li>}
            <li><Button size="sm" variant="danger" busy={busy === "no"} onClick={() => answer(false, false, "no")}>{item.plan ? "Reject plan" : "Deny this action"}</Button><kbd>3</kbd></li>
          </ol>
          <TextField label="Note to the agent (optional)" value={note} onChange={(e) => setNote(e.target.value)} placeholder="Tell it what to do differently" />
          {error && <p className="small bad-text" role="alert">{error}</p>}
        </>
      ) : <p className="meta">No longer waiting for an answer.</p>}
    </div>
  );
}

/** Structured questions from ask_user_question: pick an option per question, or type your own. */
export function QuestionPrompt({ sessionId, item, active }: { sessionId: string; item: PermissionItem; active: boolean }) {
  const questions = item.questions ?? [];
  const [picked, setPicked] = useState<Record<string, string[]>>({});
  const [other, setOther] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const open = active && !item.outcome;
  const toggle = (q: string, label: string, multi: boolean) =>
    setPicked((p) => {
      const cur = p[q] ?? [];
      return { ...p, [q]: multi ? (cur.includes(label) ? cur.filter((l) => l !== label) : [...cur, label]) : [label] };
    });
  const answerFor = (q: string) => [...(picked[q] ?? []), ...(other[q]?.trim() ? [other[q].trim()] : [])];
  const complete = questions.every((q) => answerFor(q.question).length > 0);
  const submit = async (skip = false) => {
    setBusy(true);
    setError(null);
    try {
      const answers = Object.fromEntries(questions.map((q) => [q.question, answerFor(q.question)]));
      await codeAnswer(sessionId, item.id, !skip, skip ? "" : JSON.stringify(answers));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className={`permission question ${item.outcome ?? (open ? "open" : "closed")}`} role="group" aria-label="Question from the agent">
      <div className="row"><MessageCircleQuestion size={16} aria-hidden /><strong>The agent has {questions.length === 1 ? "a question" : `${questions.length} questions`}</strong></div>
      {questions.map((q, qi) => (
        <fieldset key={qi} className="q-block" disabled={!open || busy}>
          <legend><span className="chip">{q.header}</span> {q.question}</legend>
          {item.outcome ? (
            <p className="small ok-text">{item.answers?.[q.question] ?? "No answer"}</p>
          ) : (
            <>
              <div className="q-options">
                {q.options.map((o) => {
                  const on = (picked[q.question] ?? []).includes(o.label);
                  return (
                    <button key={o.label} type="button" className={`q-option${on ? " on" : ""}`} aria-pressed={on} onClick={() => toggle(q.question, o.label, q.multi_select)}>
                      <strong>{o.label}</strong>
                      {o.description && <span className="meta">{o.description}</span>}
                    </button>
                  );
                })}
              </div>
              <TextField label="Other answer" value={other[q.question] ?? ""} onChange={(e) => setOther((p) => ({ ...p, [q.question]: e.target.value }))} placeholder="Type your own answer" />
            </>
          )}
        </fieldset>
      ))}
      {open && (
        <div className="row" style={{ gap: 8 }}>
          <Button size="sm" variant="primary" busy={busy} disabled={!complete} onClick={() => submit(false)}>Send answers</Button>
          <Button size="sm" variant="quiet" disabled={busy} onClick={() => submit(true)}>Skip questions</Button>
        </div>
      )}
      {item.outcome === "denied" && <p className="small meta">Skipped: the agent goes on with its own judgement.</p>}
      {!open && !item.outcome && <p className="meta">No longer waiting for an answer.</p>}
      {error && <p className="small bad-text" role="alert">{error}</p>}
    </div>
  );
}

export function SubagentCard({ item }: { item: SubagentItem }) {
  const [open, setOpen] = useState(false);
  const state = item.status === "running" ? "running" : item.status === "completed" ? "ok" : "error";
  return (
    <div className={`tool-card subagent ${state}`}>
      <button type="button" className="tool-head" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <span className={`dot ${state}`} aria-hidden />
        <Bot size={15} aria-hidden />
        <strong>Subagent</strong>
        <span className="tool-target">{item.description}</span>
        <span className="spacer" />
        <span className="meta">
          {item.readOnly ? "read only · " : ""}{item.tools} tool{item.tools === 1 ? "" : "s"}
          {state === "running" ? (item.lastTool ? ` · ${item.lastTool}` : " · starting") : ` · ${item.status}`}
        </span>
        <ChevronRight size={14} className="chev" aria-hidden />
      </button>
      {open && <div className="tool-body">{item.report ? <Markdown text={item.report} /> : <p className="meta">The report appears when the subagent finishes.</p>}</div>}
    </div>
  );
}

const CARD_TOOLS = new Set([
  "send_user_message", "send_user_file", "set_goal", "report_findings", "artifact_create", "artifact_update",
  "push_notification", "end_conversation",
]);

export function TranscriptItem({ item, sessionId, running, at, bookmarked, onBookmark }: {
  item: Item; sessionId: string; running: boolean; at?: number; bookmarked?: boolean; onBookmark?: () => void;
}) {
  const time = at ? <time className="turn-time meta" dateTime={new Date(at).toISOString()}>{new Date(at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</time> : null;
  switch (item.kind) {
    case "user":
      return <div className="turn-user" id={`item-${item.key}`}><span className="caret" aria-hidden>›</span><span className="user-text">{item.text}</span>{time}</div>;
    case "assistant":
      return (
        <div className="turn-assistant" id={`item-${item.key}`}>
          <span className="bullet" aria-hidden>●</span>
          <div className="grow"><Markdown text={item.text} />{item.streaming && <span className="cursor" aria-hidden />}</div>
          {time}
          {onBookmark && !item.streaming && (
            <button type="button" className={`bookmark-btn${bookmarked ? " on" : ""}`} aria-pressed={bookmarked} aria-label={bookmarked ? "Remove bookmark" : "Bookmark this reply"} onClick={onBookmark}>
              <Bookmark size={13} aria-hidden />
            </button>
          )}
        </div>
      );
    case "tool":
      // Tools that hand the user a card show only the card (unless they failed).
      if (CARD_TOOLS.has(item.name) && !item.isError) return null;
      return <ToolCard item={item} />;
    case "permission":
      return item.questions
        ? <QuestionPrompt sessionId={sessionId} item={item} active={running} />
        : <PermissionPrompt sessionId={sessionId} item={item} active={running} />;
    case "subagent":
      return <SubagentCard item={item} />;
    case "output":
      return <pre className="command-output" tabIndex={0}>{item.text}</pre>;
    case "note":
      return <div className={`turn-note ${item.tone}`}>{item.tone === "bad" ? <X size={14} aria-hidden /> : null}{item.text}</div>;
    case "summary":
      return <div className="turn-summary">{item.text}</div>;
    case "card":
      return <CardView item={item} sessionId={sessionId} />;
  }
}
