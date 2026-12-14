import { useMutation } from "@tanstack/react-query";
import { AlertTriangle, Check, CircleDashed, Flag, Microscope, X } from "lucide-react";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { investigate } from "@/api/endpoints";
import type { Investigation, InvestigationIteration, InvestigationRequest, Json } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import {
  Button, Card, CodeView, Empty, ErrorNotice, Notice, PageHeader, StatusBadge, TextArea, TextField, Time,
} from "@/components/ui";
import "@/styles/pages/investigations.css";

const MAX_ITERATIONS = 10;
const HYPOTHESIS_KEY = "__hypothesis__";
const OBJECTIVE_ID = "investigation-objective";

const STOP: Record<string, { label: string; detail: string }> = {
  goal_reached: { label: "answered the question", detail: "The loop decided it had enough to answer." },
  max_iterations: { label: "used every iteration", detail: "It ran out of iterations before it could answer. Raise the limit or narrow the objective." },
  budget_exhausted: { label: "hit the model-call limit", detail: "The model-call ceiling stopped it before it could answer." },
  deadline_exceeded: { label: "ran out of time", detail: "The time limit stopped it before it could answer." },
  stalled: { label: "repeated itself", detail: "It took the same action and got the same result several times, so it stopped." },
  cancelled: { label: "was cancelled", detail: "The run was cancelled before it finished." },
  failed: { label: "failed", detail: "The loop stopped on an error." },
};

const KIND: Record<string, string> = {
  skill: "Ran a skill",
  chain: "Ran a chain of skills",
  delegate: "Asked an agent",
  finish: "Finished",
};

interface Run {
  id: number;
  request: InvestigationRequest;
  startedAt: string;
  startedMs: number;
  finishedAt?: string;
  result?: Investigation;
  error?: unknown;
}

interface FormErrors { objective?: string; maxIter?: string; maxCalls?: string; inputs?: string }

function isRecord(v: unknown): v is Record<string, Json> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function stopInfo(reason: string) {
  return STOP[reason] ?? { label: reason.replace(/_/g, " "), detail: "" };
}

function OutcomeBadge({ result }: { result: Investigation }) {
  if (result.succeeded) return <StatusBadge status="completed" label="Succeeded" />;
  if (result.stop_reason === "failed") return <StatusBadge status="failed" label="Failed" />;
  return <span className="badge warn"><AlertTriangle aria-hidden />Not answered</span>;
}

function RunBadge({ run }: { run: Run }) {
  if (run.error) return <StatusBadge status="failed" label="Error" />;
  if (!run.result) return <StatusBadge status="running" label="Running" />;
  return <OutcomeBadge result={run.result} />;
}

function Elapsed({ since }: { since: number }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  const s = Math.max(0, Math.floor((now - since) / 1000));
  return <>{s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`}</>;
}

// ---------- one iteration ----------

function IterationItem({ it, position, cited }: { it: InvestigationIteration; position: number; cited: boolean }) {
  const action = (isRecord(it.action) ? it.action : {}) as { kind?: string; target?: string; args?: unknown; rationale?: unknown };
  const kind = typeof action.kind === "string" ? action.kind : "unknown";
  const args = isRecord(action.args) ? action.args : {};
  const hypothesis = typeof args[HYPOTHESIS_KEY] === "string" ? (args[HYPOTHESIS_KEY] as string) : null;
  const shownArgs = Object.fromEntries(Object.entries(args).filter(([k]) => k !== HYPOTHESIS_KEY));
  const rationale = typeof action.rationale === "string" && action.rationale
    ? action.rationale
    : typeof it.rationale === "string" ? it.rationale : "";

  const obs = it.observation;
  const obsObj = isRecord(obs) ? obs : null;
  const ok = obsObj && typeof obsObj.succeeded === "boolean" ? obsObj.succeeded : null;
  const obsError = obsObj && typeof obsObj.error === "string" && obsObj.error ? obsObj.error : null;
  const content: Json | undefined = obsObj && "content" in obsObj ? obsObj.content : obs;
  const isFinish = kind === "finish";
  const index = typeof it.index === "number" ? it.index : position;

  const mark = isFinish ? { cls: "ok", icon: <Flag aria-hidden /> }
    : ok === true ? { cls: "ok", icon: <Check aria-hidden /> }
    : ok === false ? { cls: "bad", icon: <X aria-hidden /> }
    : { cls: "", icon: <CircleDashed aria-hidden /> };

  return (
    <li>
      <span className={`mark ${mark.cls}`}>{mark.icon}</span>
      <div className="body">
        <div className="inv-iter-head">
          <span className="meta">Iteration {index + 1}</span>
          <strong className="small">{KIND[kind] ?? kind.replace(/_/g, " ")}</strong>
          {action.target && <span className="chip">{action.target}</span>}
          {!isFinish && ok !== null && <span className="meta">{ok ? "worked" : "failed"}</span>}
          {cited && <span className="badge ok"><Check aria-hidden />Cited in the answer</span>}
        </div>
        {rationale && <p className="small inv-text">{rationale}</p>}
        {hypothesis && (
          <p className="small inv-hypothesis"><span className="muted">Hypothesis: </span>{hypothesis}</p>
        )}
        {obsError && <p className="small inv-error">Error: {obsError}</p>}
        {Object.keys(shownArgs).length > 0 && (
          <details className="inv-details">
            <summary>Arguments</summary>
            <CodeView value={shownArgs} maxHeight={240} />
          </details>
        )}
        {content !== undefined && content !== null && (
          <details className="inv-details">
            <summary>Observation{ok === false ? " (failed)" : ""}</summary>
            <CodeView value={content} maxHeight={320} />
          </details>
        )}
      </div>
    </li>
  );
}

// ---------- a run's result ----------

function ResultView({ result, request }: { result: Investigation; request: InvestigationRequest }) {
  const stop = stopInfo(result.stop_reason);
  const iterations = Array.isArray(result.iterations) ? result.iterations : [];
  const cited = new Set(Array.isArray(result.evidence) ? (result.evidence as unknown[]).filter((n): n is number => typeof n === "number") : []);
  const errors = Array.isArray(result.errors) ? (result.errors as unknown[]).map(String).filter(Boolean) : [];
  const answer = result.answer as unknown;
  const hasAnswer = answer !== undefined && answer !== null && answer !== "";

  return (
    <div className="stack-lg">
      <Card title="Outcome">
        <div className="stack">
          <div className="row">
            <OutcomeBadge result={result} />
            <span className="badge"><Flag aria-hidden />Stop reason: {stop.label}</span>
            <span className="meta">{iterations.length} of {request.max_iterations} iterations used</span>
          </div>
          {stop.detail && <p className="small muted">{stop.detail}</p>}
          {hasAnswer ? (
            typeof answer === "string"
              ? <p className="prose inv-answer">{answer}</p>
              : <CodeView value={answer as Json} />
          ) : (
            <p className="small muted">No answer. The iterations below show what it found before it stopped.</p>
          )}
          {hasAnswer && (cited.size > 0
            ? <p className="meta">Based on iteration {[...cited].sort((a, b) => a - b).map((n) => n + 1).join(", ")}.</p>
            : <Notice tone="warn" title="The answer cites no iteration">Nothing in the trace is marked as its basis. Check the observations before relying on it.</Notice>)}
          {errors.length > 0 && (
            <Notice tone="bad" title={errors.length === 1 ? "An error during the run" : `${errors.length} errors during the run`}>
              {errors.join(" · ")}
            </Notice>
          )}
          <details className="inv-details">
            <summary>Spend and full response</summary>
            <CodeView value={result as unknown as Json} />
          </details>
        </div>
      </Card>
      <Card title="Iterations">
        {iterations.length ? (
          <ol className="timeline" aria-label="Iterations">
            {iterations.map((it, i) => (
              <IterationItem key={i} it={it} position={i} cited={cited.has(typeof it.index === "number" ? it.index : i)} />
            ))}
          </ol>
        ) : (
          <p className="muted small">The loop stopped before its first iteration.</p>
        )}
      </Card>
    </div>
  );
}

function RunView({ run, onReuse }: { run: Run; onReuse: () => void }) {
  return (
    <section className="stack" aria-labelledby={`run-${run.id}`}>
      <div className="inv-run-head">
        <div className="stack" style={{ gap: 4, flex: 1, minWidth: 240 }}>
          <span className="meta">Started <Time iso={run.startedAt} /> · up to {run.request.max_iterations} iterations
            {run.request.max_llm_calls ? ` · at most ${run.request.max_llm_calls} model calls` : ""}</span>
          <h2 id={`run-${run.id}`} className="inv-run-title">{run.request.objective}</h2>
        </div>
        <Button size="sm" onClick={onReuse}>Copy settings to form</Button>
      </div>
      {run.error ? (
        <ErrorNotice error={run.error} title="The investigation did not run" />
      ) : run.result ? (
        <ResultView result={run.result} request={run.request} />
      ) : (
        <Card>
          <div className="inv-running" role="status" aria-live="polite">
            <span className="spinner" aria-hidden />
            <div className="stack" style={{ gap: 4 }}>
              <strong>Investigating · <Elapsed since={run.startedMs} /></strong>
              <span className="small muted">
                The loop runs inside this request. Each iteration is a model call and a read-only tool call, so
                {" "}{run.request.max_iterations} {run.request.max_iterations === 1 ? "iteration" : "iterations"} can take a minute or more.
                Keep this page open; the result appears here.
              </span>
            </div>
          </div>
        </Card>
      )}
    </section>
  );
}

// ---------- page ----------

export default function Investigations() {
  const { can } = useAuth();
  const allowed = can("task:create");
  const [objective, setObjective] = useState("");
  const [maxIter, setMaxIter] = useState("3");
  const [maxCalls, setMaxCalls] = useState("");
  const [inputs, setInputs] = useState("");
  const [errors, setErrors] = useState<FormErrors>({});
  const [runs, setRuns] = useState<Run[]>([]);
  const [selected, setSelected] = useState<number | null>(null);
  const nextId = useRef(1);

  const run = useMutation({ mutationFn: (req: InvestigationRequest) => investigate(req) });

  function validate(): { request?: InvestigationRequest; errs: FormErrors } {
    const errs: FormErrors = {};
    const text = objective.trim();
    if (!text) errs.objective = "Say what to investigate.";
    const iterText = maxIter.trim();
    const iterations = Number(iterText);
    if (!/^\d+$/.test(iterText) || iterations < 1 || iterations > MAX_ITERATIONS) {
      errs.maxIter = `Enter a whole number from 1 to ${MAX_ITERATIONS}.`;
    }
    const callsText = maxCalls.trim();
    let calls: number | null = null;
    if (callsText) {
      calls = Number(callsText);
      if (!/^\d+$/.test(callsText) || calls < 1) errs.maxCalls = "Enter a whole number of 1 or more, or leave it empty.";
    }
    let parsed: Record<string, Json> | undefined;
    if (inputs.trim()) {
      try {
        const value: unknown = JSON.parse(inputs);
        if (isRecord(value)) parsed = value;
        else errs.inputs = 'Inputs must be a JSON object, for example {"attachment_id": "…"}.';
      } catch (e) {
        errs.inputs = `This is not valid JSON: ${(e as Error).message}`;
      }
    }
    if (Object.keys(errs).length) return { errs };
    return {
      errs,
      request: { objective: text, max_iterations: iterations, max_llm_calls: calls, ...(parsed ? { inputs: parsed } : {}) },
    };
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (run.isPending || !allowed) return;
    const { request, errs } = validate();
    setErrors(errs);
    if (!request) return;
    const id = nextId.current++;
    const now = new Date();
    setRuns((all) => [{ id, request, startedAt: now.toISOString(), startedMs: now.getTime() }, ...all]);
    setSelected(id);
    const finish = (patch: Partial<Run>) =>
      setRuns((all) => all.map((r) => (r.id === id ? { ...r, ...patch, finishedAt: new Date().toISOString() } : r)));
    try {
      finish({ result: await run.mutateAsync(request) });
    } catch (err) {
      finish({ error: err });
    }
  }

  function reuse(r: Run) {
    setObjective(r.request.objective);
    setMaxIter(String(r.request.max_iterations));
    setMaxCalls(r.request.max_llm_calls ? String(r.request.max_llm_calls) : "");
    setInputs(r.request.inputs && Object.keys(r.request.inputs).length ? JSON.stringify(r.request.inputs, null, 2) : "");
    setErrors({});
    const field = document.getElementById(OBJECTIVE_ID);
    field?.focus();
    field?.scrollIntoView({ block: "center" });
  }

  const current = runs.find((r) => r.id === selected) ?? null;

  return (
    <>
      <PageHeader
        eyebrow="Run"
        title="Investigations"
        lead="For open questions. Praxis observes, decides the next step and acts, one iteration at a time, with read-only tools only. Every step comes back with the answer."
      />
      {!allowed && <div style={{ marginBottom: 24 }}><Notice tone="warn">Your role cannot start investigations; ask an operator or admin.</Notice></div>}
      <div className="split">
        <div className="stack-lg">
          <Card>
            <form className="form" onSubmit={submit} noValidate>
              <TextArea
                id={OBJECTIVE_ID}
                label="Objective"
                value={objective}
                onChange={(e) => setObjective(e.target.value)}
                error={errors.objective}
                placeholder="e.g. Why did checkout latency rise on Tuesday afternoon?"
                rows={3}
                disabled={!allowed}
                required
              />
              <div className="form-row">
                <TextField
                  label="Iterations"
                  type="number"
                  inputMode="numeric"
                  min={1}
                  max={MAX_ITERATIONS}
                  step={1}
                  value={maxIter}
                  onChange={(e) => setMaxIter(e.target.value)}
                  error={errors.maxIter}
                  hint={`At most this many steps, 1 to ${MAX_ITERATIONS}.`}
                  disabled={!allowed}
                />
                <TextField
                  label="Model calls (optional)"
                  type="number"
                  inputMode="numeric"
                  min={1}
                  step={1}
                  value={maxCalls}
                  onChange={(e) => setMaxCalls(e.target.value)}
                  error={errors.maxCalls}
                  hint="Stops the run when it has made this many model calls."
                  disabled={!allowed}
                />
              </div>
              <TextArea
                label="Inputs (optional JSON)"
                code
                value={inputs}
                onChange={(e) => setInputs(e.target.value)}
                error={errors.inputs}
                hint="Starting facts as a JSON object, such as an attachment id."
                placeholder={'{\n  "attachment_id": "…"\n}'}
                rows={5}
                style={{ minHeight: 120 }}
                disabled={!allowed}
              />
              <div className="form-actions">
                <Button type="submit" variant="primary" icon={<Microscope size={16} aria-hidden />} busy={run.isPending} disabled={!allowed}>
                  Start investigation
                </Button>
                {run.isPending && <span className="meta" aria-live="polite">One investigation at a time. This one is still running.</span>}
              </div>
            </form>
          </Card>

          {current ? (
            <RunView run={current} onReuse={() => reuse(current)} />
          ) : (
            <Empty icon={<Microscope aria-hidden />} title="No investigation yet">
              Write an objective and start one. The answer, the reason it stopped and every iteration appear here.
            </Empty>
          )}
        </div>

        <Card title="This session">
          {runs.length === 0 ? (
            <p className="muted small">Runs you start appear here until you leave or reload the page. Nothing is saved.</p>
          ) : (
            <ul className="plain-list" aria-label="Investigations in this session">
              {runs.map((r) => (
                <li key={r.id}>
                  <button
                    type="button"
                    className="list-row inv-history-row"
                    aria-current={r.id === selected ? "true" : undefined}
                    onClick={() => setSelected(r.id)}
                  >
                    <span className="inv-history-text">
                      <span className="truncate">{r.request.objective}</span>
                      <span className="meta"><Time iso={r.startedAt} /> · {r.result ? `${r.result.iterations?.length ?? 0} iterations` : r.error ? "did not run" : "in progress"}</span>
                    </span>
                    <RunBadge run={r} />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
    </>
  );
}
