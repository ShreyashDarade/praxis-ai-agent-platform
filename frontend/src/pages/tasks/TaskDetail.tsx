import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createTwoFilesPatch } from "diff";
import { Check, CircleDashed, Hand, Loader2, Play, Radio, TerminalSquare, X } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { ApiError, errorMessage } from "@/api/client";
import { answerTaskHandoff, approveTask, cancelTask, clarifyTask, getTaskHandoff, runTaskPlan } from "@/api/endpoints";
import { TERMINAL, type ChecklistItem, type Json, type Ledger, type PendingInput, type HandoffQuestion, type PlanStep, type TaskState } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { useToast } from "@/components/toast";
import {
  Button, Card, CodeView, ErrorNotice, Notice, PageHeader, Skeleton, StatusBadge, TextArea, Time,
} from "@/components/ui";
import { useTaskLive } from "@/lib/useTaskLive";
import { StepOutput } from "./StepOutput";

const MODE_LABEL: Record<string, string> = { plan_only: "Plan only", read_only: "Read only", dry_run: "Dry run", execute: "Execute" };

function markFor(status: string) {
  if (status === "completed" || status === "done" || status === "succeeded") return { cls: "ok", icon: <Check aria-hidden /> };
  if (status === "failed" || status === "refused" || status === "denied") return { cls: "bad", icon: <X aria-hidden /> };
  if (status === "running" || status === "in_progress") return { cls: "live", icon: <Loader2 aria-hidden /> };
  if (status.startsWith("awaiting")) return { cls: "warn", icon: <Hand aria-hidden /> };
  return { cls: "", icon: <CircleDashed aria-hidden /> };
}

function Checklist({ items }: { items: ChecklistItem[] }) {
  if (!items.length) return <p className="muted small">The plan appears here once Praxis has made it.</p>;
  return (
    <ol className="timeline" aria-label="Plan steps">
      {items.map((item, i) => {
        const m = markFor(item.status);
        return (
          <li key={i}>
            <span className={`mark ${m.cls}`}>{m.icon}</span>
            <div className="body">
              <span className="small" style={{ overflowWrap: "anywhere" }}>{item.content}</span>
              <span className="meta">{item.status.replace(/_/g, " ")}{item.reason ? ` · ${item.reason}` : ""}</span>
            </div>
          </li>
        );
      })}
    </ol>
  );
}

function PendingPanel({ taskId, pending }: { taskId: string; pending: PendingInput }) {
  const { can } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [answer, setAnswer] = useState("");
  const [error, setError] = useState<string | null>(null);
  const done = (title: string) => {
    toast({ tone: "ok", title });
    qc.invalidateQueries({ queryKey: ["task", taskId] });
    qc.invalidateQueries({ queryKey: ["tasks"] });
  };
  const decide = useMutation({
    mutationFn: (approved: boolean) => approveTask(taskId, approved),
    onSuccess: (_d, approved) => done(approved ? "Approved. The step runs now." : "Denied. The step will not run."),
    onError: (err) => setError(errorMessage(err)),
  });
  const clarify = useMutation({
    mutationFn: (text: string) => clarifyTask(taskId, text),
    onSuccess: () => done("Answer sent. Praxis continues."),
    onError: (err) => setError(errorMessage(err)),
  });
  const allowed = can("task:approve");

  if (pending.kind === "approval") {
    return (
      <Card title="Waiting for your approval" className="pending-card">
        <div className="stack">
          <p className="small">This step changes something, so it does not run until a person approves it. Approval is bound to exactly these arguments.</p>
          <CodeView value={pending.detail} maxHeight={260} />
          {error && <Notice tone="bad">{error}</Notice>}
          {allowed ? (
            <div className="form-actions">
              <Button variant="primary" busy={decide.isPending && decide.variables === true} onClick={() => decide.mutate(true)}>Approve step</Button>
              <Button variant="danger" busy={decide.isPending && decide.variables === false} onClick={() => decide.mutate(false)}>Deny step</Button>
            </div>
          ) : <Notice tone="warn">Your role cannot approve; ask an operator or admin.</Notice>}
        </div>
      </Card>
    );
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!answer.trim()) { setError("Type an answer first."); return; }
    setError(null);
    clarify.mutate(answer.trim());
  }
  return (
    <Card title="Praxis needs an answer" className="pending-card">
      <form className="form" onSubmit={submit} noValidate>
        <p className="small" style={{ whiteSpace: "pre-wrap" }}>{pending.detail}</p>
        {pending.options?.length ? (
          <div className="row">
            {pending.options.map((o) => (
              <Button key={o} size="sm" disabled={!allowed} onClick={() => clarify.mutate(o)}>{o}</Button>
            ))}
          </div>
        ) : null}
        <TextArea label="Your answer" value={answer} onChange={(e) => setAnswer(e.target.value)} rows={3} error={error} disabled={!allowed} />
        <div className="form-actions"><Button type="submit" variant="primary" busy={clarify.isPending} disabled={!allowed}>Send answer</Button></div>
      </form>
    </Card>
  );
}

const HANDOFF_SKILL = "run_in_code_session";

/** A proposed file edit as a unified diff, the way the Code page reviews it. */
function editPreview(p: { path: string; before: string; after: string }): string {
  const patch = createTwoFilesPatch(p.path, p.path, p.before ?? "", p.after ?? "", "", "", { context: 3 });
  return patch.split("\n").slice(2).join("\n");
}

/** True while a step that hands work to a Code session is running. */
function handoffRunning(t: TaskState): boolean {
  if (TERMINAL.includes(t.status)) return false;
  return (t.plan ?? []).some((step, i) => step.skill_name === HANDOFF_SKILL && t.checklist?.[i]?.status === "in_progress");
}

/** A finished plan that never executed (plan only, dry run, read only) and has something to run. */
function runnablePlan(t: TaskState): PlanStep[] | null {
  const plan = t.plan ?? [];
  if (!TERMINAL.includes(t.status) || t.status === "cancelled" || t.mode === "execute" || !plan.length) return null;
  return plan.some((step) => step.skill_name === "cannot_fulfil") ? null : plan;
}

/** A Code session's ask_user_question, answered from the Task page: one option per question. */
function QuestionForm({ questions, picked, onPick, busy, onSend, onDecline }: {
  questions: HandoffQuestion[];
  picked: Record<string, string>;
  onPick: (question: string, label: string) => void;
  busy: boolean;
  onSend: (answers: Record<string, string>) => void;
  onDecline: () => void;
}) {
  const complete = questions.every((q) => picked[q.question]);
  return (
    <div className="stack" style={{ gap: 12 }}>
      {questions.map((q) => (
        <div key={q.question} className="stack" style={{ gap: 8 }}>
          <p className="small" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{q.question}</p>
          <div className="row" role="group" aria-label={q.header || q.question}>
            {q.options.map((o) => (
              <Button key={o.label} size="sm" variant={picked[q.question] === o.label ? "primary" : undefined} aria-pressed={picked[q.question] === o.label} onClick={() => onPick(q.question, o.label)} title={o.description || undefined}>
                {o.label}
              </Button>
            ))}
          </div>
        </div>
      ))}
      <div className="form-actions">
        <Button variant="primary" busy={busy} disabled={!complete} onClick={() => onSend(Object.fromEntries(questions.map((q) => [q.question, picked[q.question]])))}>Send answer</Button>
        <Button variant="danger" onClick={onDecline}>Decline</Button>
      </div>
    </div>
  );
}

function HandoffCard({ taskId }: { taskId: string }) {
  const { can } = useAuth();
  const toast = useToast();
  const [error, setError] = useState<string | null>(null);
  const handoff = useQuery({
    queryKey: ["task-handoff", taskId],
    queryFn: () => getTaskHandoff(taskId),
    refetchInterval: 1500,
    retry: false,
  });
  const [choices, setChoices] = useState<Record<string, Record<string, string>>>({});
  const decide = useMutation({
    mutationFn: ({ id, allow, answers }: { id: string; allow: boolean; answers?: Record<string, string> }) =>
      answerTaskHandoff(taskId, id, allow, answers),
    onSuccess: (_d, { allow, answers }) => {
      setError(null);
      toast({ tone: "ok", title: answers ? "Answer sent. The Code session continues." : allow ? "Allowed. The Code session continues." : "Denied. The Code session will not do it." });
      handoff.refetch();
    },
    onError: (err) => setError(errorMessage(err)),
  });
  const starting = handoff.isPending || (handoff.error instanceof ApiError && handoff.error.status === 404);
  const h = handoff.data;
  const allowed = can("task:approve");

  return (
    <Card title="Running in Code" className="pending-card">
      <div className="stack">
        <p className="small">
          This step was handed to a Code session on this computer. The session asks before every change it makes, and nothing changes until you allow it.
        </p>
        {starting && <p className="meta">Starting the Code session…</p>}
        {handoff.isError && !starting && <Notice tone="bad">{errorMessage(handoff.error)}</Notice>}
        {h && !h.pending.length && <p className="meta">Working… it will ask here when it wants to change something.</p>}
        {h?.pending.map((p) => {
          const answerable = !p.kind || p.kind === "tool" || p.kind === "question";
          const heading = p.proposal ? `The Code session asks to edit ${p.proposal.path}` : p.kind === "question" ? "The Code session has a question" : p.kind === "plan" ? "The Code session asks you to approve its plan" : "The Code session asks to run";
          return (
            <section key={p.id} className="stack" style={{ gap: 8 }} aria-label="Permission request">
              <div className="row"><strong className="small">{heading}</strong>{p.tool && <span className="chip">{p.tool}</span>}</div>
              {p.kind !== "question" && (
                <CodeView value={p.proposal ? editPreview(p.proposal) : p.description || p.target || ""} maxHeight={p.proposal ? 320 : 200} />
              )}
              {p.kind === "question" && p.questions?.length && allowed ? (
                <QuestionForm
                  questions={p.questions}
                  picked={choices[p.id] ?? {}}
                  onPick={(q, label) => setChoices((c) => ({ ...c, [p.id]: { ...(c[p.id] ?? {}), [q]: label } }))}
                  busy={decide.isPending && decide.variables?.id === p.id}
                  onSend={(answers) => decide.mutate({ id: p.id, allow: true, answers })}
                  onDecline={() => decide.mutate({ id: p.id, allow: false })}
                />
              ) : !answerable ? (
                <Link className="btn btn-primary" to={`/code/${p.session_id}`}>Answer in Code</Link>
              ) : allowed ? (
                <div className="form-actions">
                  <Button variant="primary" busy={decide.isPending && decide.variables?.id === p.id && decide.variables.allow} onClick={() => decide.mutate({ id: p.id, allow: true })}>Allow</Button>
                  <Button variant="danger" busy={decide.isPending && decide.variables?.id === p.id && !decide.variables.allow} onClick={() => decide.mutate({ id: p.id, allow: false })}>Deny</Button>
                </div>
              ) : <Notice tone="warn">Your role cannot approve; ask an admin.</Notice>}
            </section>
          );
        })}
        {error && <Notice tone="bad">{error}</Notice>}
        {h?.sessions.map((sid, i) => (
          <Link key={sid} className="meta" style={{ display: "inline-flex", alignItems: "center", gap: 6 }} to={`/code/${sid}`}>
            <TerminalSquare size={14} aria-hidden />Open {h.sessions.length > 1 ? `session ${i + 1}` : "the session"} in Code
          </Link>
        ))}
      </div>
    </Card>
  );
}

function ResultPanel({ task }: { task: TaskState }) {
  const r = task.result;
  if (!r) return null;
  const text = (r.answer ?? r.summary ?? r.error) as string | undefined;
  type StepResult = { step: number; skill: string; status: string; output: Json };
  const steps = (Array.isArray(r.steps) ? (r.steps as unknown as StepResult[]) : []).filter((s) => s.output !== null && s.output !== undefined);
  const hint = typeof r.hint === "string" ? r.hint : null;
  return (
    <Card title={task.status === "failed" ? "What went wrong" : "Result"}>
      <div className="stack">
        {text && <p style={{ whiteSpace: "pre-wrap" }} className={task.status === "failed" ? "" : "prose"}>{text}</p>}
        {hint && task.status === "failed" && !text?.includes(hint) && <Notice tone="warn">{hint}</Notice>}
        {steps.map((s) => (
          <section key={s.step} className="stack" style={{ gap: 8 }} aria-label={`Output of step ${s.step + 1}`}>
            <div className="row"><strong className="small">Step {s.step + 1}</strong><span className="chip">{s.skill}</span></div>
            <StepOutput output={s.output} />
          </section>
        ))}
        <details>
          <summary className="small muted" style={{ cursor: "pointer", minHeight: 32 }}>Full result</summary>
          <CodeView value={r} />
        </details>
      </div>
    </Card>
  );
}

function LedgerPanel({ ledger }: { ledger: Ledger }) {
  if (!ledger.attempts?.length && !ledger.blocker) return null;
  return (
    <Card title="Evidence ledger">
      <div className="stack">
        {ledger.attempts.map((a) => (
          <div key={a.index} className="stack" style={{ gap: 8 }}>
            <div className="row"><strong className="small">Attempt {a.index + 1}</strong>{a.outcome && <StatusBadge status={a.outcome} />}</div>
            {a.justification && <p className="meta">Why this retry differs: {a.justification}</p>}
            {a.claims.map((c, i) => (
              <div key={i} className="row small" style={{ alignItems: "flex-start" }}>
                <StatusBadge status={c.verdict === "confirmed" ? "completed" : c.verdict === "refuted" ? "failed" : "pending"} label={c.verdict} />
                <span style={{ flex: 1, minWidth: 200 }}>{c.statement}{c.reason && <span className="muted"> · {c.reason}</span>}</span>
              </div>
            ))}
          </div>
        ))}
        {ledger.stop_cause && <Notice tone="warn" title={`Stopped: ${ledger.stop_cause.replace(/_/g, " ")}`}>{typeof ledger.blocker === "object" && ledger.blocker ? JSON.stringify(ledger.blocker) : String(ledger.blocker ?? "")}</Notice>}
      </div>
    </Card>
  );
}

export default function TaskDetail() {
  const { taskId } = useParams();
  const { can } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const task = useTaskLive(taskId);
  const run = useMutation({
    mutationFn: () => runTaskPlan(taskId!),
    onSuccess: (r) => {
      toast({ tone: "ok", title: "Running this plan", detail: "Each step that changes something waits for your approval." });
      qc.invalidateQueries({ queryKey: ["tasks"] });
      navigate(`/tasks/${r.task_id}`);
    },
    onError: (err) => toast({ tone: "bad", title: "Could not run the plan", detail: errorMessage(err) }),
  });
  const cancel = useMutation({
    mutationFn: () => cancelTask(taskId!),
    onSuccess: (r) => {
      toast({ tone: r.cancelled ? "ok" : "bad", title: r.cancelled ? "Task cancelled" : "It had already finished" });
      qc.invalidateQueries({ queryKey: ["task", taskId] });
    },
    onError: (err) => toast({ tone: "bad", title: "Could not cancel", detail: errorMessage(err) }),
  });

  if (task.isPending) return <Skeleton lines={8} />;
  if (task.isError) return <ErrorNotice error={task.error} title="Could not load this task" onRetry={() => task.refetch()} />;
  const t = task.data;
  const finished = TERMINAL.includes(t.status);

  return (
    <>
      <PageHeader
        eyebrow={<><Link to="/tasks">Tasks</Link> · <span className="chip">{taskId?.slice(0, 8)}</span></>}
        title={<span style={{ fontSize: "var(--fs-h2)", lineHeight: "var(--lh-h2)", display: "block", maxWidth: "48ch", overflowWrap: "anywhere" }}>{t.intent_text ?? "Task"}</span>}
        actions={
          <>
            <span className="badge live" aria-live="polite" title="How this page receives updates">
              <Radio aria-hidden />{task.transport === "live" ? "Live" : task.transport === "polling" ? "Polling" : task.transport === "done" ? "Final" : "Connecting"}
            </span>
            {runnablePlan(t) && can("task:create") && (
              <Button variant="primary" busy={run.isPending} onClick={() => run.mutate()} title="Run exactly this plan in Execute mode; every change still waits for approval">
                <Play size={16} aria-hidden />Run this plan
              </Button>
            )}
            {!finished && can("task:cancel") && <Button variant="danger" busy={cancel.isPending} onClick={() => cancel.mutate()}>Cancel task</Button>}
          </>
        }
      />
      <div className="row" style={{ marginTop: -16, marginBottom: 32 }}>
        <StatusBadge status={t.status} />
        <span className="badge">{MODE_LABEL[t.mode] ?? t.mode}</span>
        {t.created_at && <span className="meta">Started <Time iso={t.created_at} /></span>}
        {t.conversation_id && <Link className="meta" to={`/conversations/${t.conversation_id}`}>Open its conversation</Link>}
      </div>
      <div className="split">
        <div className="stack-lg">
          {t.pending_input && taskId && <PendingPanel taskId={taskId} pending={t.pending_input} />}
          {taskId && handoffRunning(t) && can("code:execute") && <HandoffCard taskId={taskId} />}
          <ResultPanel task={t} />
          {t.ledger && <LedgerPanel ledger={t.ledger} />}
        </div>
        <Card title="Plan">
          <Checklist items={t.checklist ?? []} />
        </Card>
      </div>
    </>
  );
}
