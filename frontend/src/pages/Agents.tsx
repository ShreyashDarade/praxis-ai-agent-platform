import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bot, Plus } from "lucide-react";
import { type FormEvent, useState } from "react";
import { useNavigate } from "react-router";
import { errorMessage } from "@/api/client";
import { agentSkills, createAgent, deleteAgent, getAgent, listAgents, updateAgent } from "@/api/endpoints";
import type { Agent, AgentDraft, Budget, Json } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { useToast } from "@/components/toast";
import { Button, CodeView, Dialog, Empty, ErrorNotice, Notice, PageHeader, SelectField, Skeleton, TextArea, TextField } from "@/components/ui";
import "@/styles/pages/agents.css";

// GET /agents also returns these beside `agents` (praxis/api/routes/agents.py).
interface ListExtras {
  limits?: { max_depth?: number; max_concurrency?: number; max_children_per_task?: number };
  invoked_via?: string;
}

function duration(seconds: number) {
  if (seconds < 60) return `${seconds} s`;
  if (seconds < 3600) return `${+(seconds / 60).toFixed(1)} min`;
  return `${+(seconds / 3600).toFixed(1)} h`;
}

function budgetRows(b: Budget | null | undefined): { label: string; value: string }[] {
  const none = "No limit";
  return [
    { label: "Max tokens", value: b?.max_tokens == null ? none : b.max_tokens.toLocaleString() },
    { label: "Max cost", value: b?.max_cost_usd == null ? none : `$${b.max_cost_usd.toFixed(2)}` },
    { label: "Model calls", value: b?.max_llm_calls == null ? none : b.max_llm_calls === 0 ? "0 (works without a model)" : String(b.max_llm_calls) },
    { label: "Wall clock", value: b?.max_wall_clock_seconds == null ? none : duration(b.max_wall_clock_seconds) },
  ];
}

function Chips({ items, empty }: { items: string[] | undefined; empty: string }) {
  if (!items?.length) return <span className="muted small">{empty}</span>;
  return <div className="row" style={{ gap: 6 }}>{items.map((t) => <span key={t} className="chip">{t}</span>)}</div>;
}

function AgentFacts({ a }: { a: Agent }) {
  return (
    <dl className="agent-facts">
      <div><dt>Model purpose</dt><dd className="small">{a.model_purpose || "—"}</dd></div>
      <div><dt>Tools</dt><dd><Chips items={a.tools} empty="None" /></dd></div>
      <div><dt>Required permissions</dt><dd><Chips items={a.required_permissions} empty="None beyond the task's" /></dd></div>
      <div><dt>Connectors</dt><dd><Chips items={a.supported_connectors} empty="Any" /></dd></div>
    </dl>
  );
}

function BudgetList({ b }: { b: Budget | null | undefined }) {
  return (
    <dl className="agent-budget" aria-label="Default budget">
      {budgetRows(b).map((r) => (
        <div key={r.label}><dt>{r.label}</dt><dd>{r.value}</dd></div>
      ))}
    </dl>
  );
}

function AgentCard({ a, onView, actions }: { a: Agent; onView: () => void; actions?: React.ReactNode }) {
  return (
    <article className="card agent-card">
      <div className="card-head">
        <h3 className="agent-name">{a.name}</h3>
        <span className="spacer" />
        {a.custom && <span className="badge">Yours</span>}
        <span className="chip">v{a.version}</span>
      </div>
      <div className="stack">
        <p className="small agent-desc">{a.description}</p>
        <AgentFacts a={a} />
        <div className="stack" style={{ gap: 6 }}>
          <h4 className="agent-h">Default budget</h4>
          <BudgetList b={a.default_budget} />
        </div>
        {actions}
        <div>
          <Button size="sm" variant="quiet" onClick={onView} aria-label={`View manifest of ${a.name}`}>View manifest</Button>
        </div>
      </div>
    </article>
  );
}

function AgentDialog({ name, onClose }: { name: string; onClose: () => void }) {
  const q = useQuery({ queryKey: ["agent", name], queryFn: () => getAgent(name), staleTime: 60_000 });
  const keywords = q.data && Array.isArray(q.data.keywords) ? (q.data.keywords as Json[]).map(String) : [];
  return (
    <Dialog open onClose={onClose} title={name} footer={<Button onClick={onClose}>Close manifest</Button>}>
      {q.isPending ? <Skeleton lines={5} /> : q.isError ? <ErrorNotice error={q.error} title="Could not load this agent" onRetry={() => q.refetch()} /> : (
        <>
          <div className="row" style={{ gap: 8 }}>
            <span className="chip">v{q.data.version}</span>
            {q.data.owner && <span className="meta">Owner: {q.data.owner}</span>}
          </div>
          <p className="small">{q.data.description}</p>
          <AgentFacts a={q.data} />
          <div className="stack" style={{ gap: 6 }}>
            <h3 className="agent-h">Default budget</h3>
            <BudgetList b={q.data.default_budget} />
          </div>
          <div className="stack" style={{ gap: 6 }}>
            <h3 className="agent-h">Routing keywords</h3>
            <Chips items={keywords} empty="None declared" />
          </div>
          <details>
            <summary className="small muted" style={{ cursor: "pointer", minHeight: 32 }}>Full manifest</summary>
            <CodeView value={q.data} maxHeight={320} />
          </details>
        </>
      )}
    </Dialog>
  );
}

const PURPOSES = [
  { value: "planning", label: "Planning (strong model)" },
  { value: "diagnosis", label: "Diagnosis (strong model)" },
  { value: "routing", label: "Routing (fast, cheap model)" },
];

const list = (text: string) => text.split(",").map((t) => t.trim()).filter(Boolean);
const num = (text: string) => (text.trim() === "" ? null : Number(text));

function AgentEditor({ agent, onClose }: { agent: Agent | null; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const skills = useQuery({ queryKey: ["agents", "skills"], queryFn: agentSkills, staleTime: 60_000 });
  const b = agent?.default_budget;
  const [d, setD] = useState({
    name: agent?.name ?? "",
    description: agent?.description ?? "",
    instructions: (agent?.instructions as string | undefined) ?? "",
    tools: new Set<string>(agent?.tools ?? []),
    keywords: ((agent?.keywords as string[] | undefined) ?? []).join(", "),
    permissions: (agent?.required_permissions ?? []).join(", "),
    connectors: (agent?.supported_connectors ?? []).join(", "),
    purpose: agent?.model_purpose ?? "planning",
    steps: b?.max_llm_calls?.toString() ?? "6",
    cost: b?.max_cost_usd?.toString() ?? "",
    tokens: b?.max_tokens?.toString() ?? "",
  });
  const [error, setError] = useState<string | null>(null);
  const editing = agent !== null;
  const save = useMutation({
    mutationFn: () => {
      const body: AgentDraft = {
        name: editing ? undefined : d.name.trim(),
        description: d.description.trim(),
        instructions: d.instructions.trim(),
        tools: [...d.tools],
        keywords: list(d.keywords),
        required_permissions: list(d.permissions),
        supported_connectors: list(d.connectors),
        model_purpose: d.purpose,
        default_budget: { max_llm_calls: num(d.steps), max_cost_usd: num(d.cost), max_tokens: num(d.tokens) },
      };
      return editing ? updateAgent(agent.name, body) : createAgent(body);
    },
    onSuccess: (a) => {
      qc.invalidateQueries({ queryKey: ["agents"] });
      toast({ tone: "ok", title: editing ? `${a.name} updated` : `${a.name} created`, detail: "Plans can now delegate to it." });
      onClose();
    },
    onError: (e) => setError(errorMessage(e)),
  });
  const toggle = (name: string) => setD((x) => { const t = new Set(x.tools); if (t.has(name)) t.delete(name); else t.add(name); return { ...x, tools: t }; });
  const nameOk = editing || /^[a-z][a-z0-9_]{2,47}$/.test(d.name);
  const submit = (e: FormEvent) => { e.preventDefault(); setError(null); save.mutate(); };
  return (
    <Dialog open onClose={onClose} title={editing ? `Edit ${agent.name}` : "New agent"}
      footer={<>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" type="submit" form="agent-form" busy={save.isPending} disabled={!nameOk || d.description.trim().length < 10}>
          {editing ? "Save agent" : "Create agent"}
        </Button>
      </>}>
      <form id="agent-form" className="form agent-form" onSubmit={submit} noValidate>
        {!editing && (
          <TextField label="Name" value={d.name} onChange={(e) => setD({ ...d, name: e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, "_") })}
            placeholder="support_triager" hint="Lowercase letters, digits and underscores. Plans call the agent by this name."
            error={d.name && !nameOk ? "Use 3-48 characters, starting with a letter." : undefined} spellCheck={false} autoComplete="off" />
        )}
        <TextField label="What it is for" value={d.description} onChange={(e) => setD({ ...d, description: e.target.value })}
          placeholder="Finds the cause of failed payments from the logs and the orders table"
          hint="The planner reads this to decide when to hand work to the agent." />
        <TextArea label="Instructions" rows={5} value={d.instructions} onChange={(e) => setD({ ...d, instructions: e.target.value })}
          placeholder="How it should work: what to check first, what to avoid, what a good answer contains." />
        <fieldset className="agent-skills">
          <legend>Skills it may use</legend>
          {skills.isPending ? <Skeleton lines={3} /> : skills.isError ? <ErrorNotice error={skills.error} title="Could not load skills" /> : (
            <ul className="plain-list">
              {skills.data.skills.map((s) => (
                <li key={s.name}>
                  <label className="check agent-skill">
                    <input type="checkbox" checked={d.tools.has(s.name)} disabled={!s.allowed} onChange={() => toggle(s.name)} />
                    <span>
                      <span className="mono">{s.name}</span>
                      <span className="small muted agent-skill-note">
                        {s.allowed ? Object.keys(s.inputs).join(", ") || "no inputs"
                          : s.name === "delegate_to_specialist" ? "Agents cannot hand work to other agents"
                          : "Changes things, so it stays a separate step that needs approval"}
                      </span>
                    </span>
                  </label>
                </li>
              ))}
            </ul>
          )}
        </fieldset>
        <SelectField label="Model" value={d.purpose} onChange={(e) => setD({ ...d, purpose: e.target.value })} options={PURPOSES} />
        <div className="agent-budget-fields">
          <TextField label="Max steps" inputMode="numeric" value={d.steps} onChange={(e) => setD({ ...d, steps: e.target.value })} hint="Model calls, up to 20" />
          <TextField label="Max cost (USD)" inputMode="decimal" value={d.cost} onChange={(e) => setD({ ...d, cost: e.target.value })} hint="Empty for no limit" />
          <TextField label="Max tokens" inputMode="numeric" value={d.tokens} onChange={(e) => setD({ ...d, tokens: e.target.value })} hint="Empty for no limit" />
        </div>
        <details>
          <summary className="small muted" style={{ cursor: "pointer", minHeight: 32 }}>Routing and access</summary>
          <div className="stack" style={{ gap: 12, marginTop: 8 }}>
            <TextField label="Keywords" value={d.keywords} onChange={(e) => setD({ ...d, keywords: e.target.value })} hint="Comma separated words that suggest this agent" />
            <TextField label="Required permissions" value={d.permissions} onChange={(e) => setD({ ...d, permissions: e.target.value })} hint="For example connector:read" />
            <TextField label="Connectors" value={d.connectors} onChange={(e) => setD({ ...d, connectors: e.target.value })} hint="Empty means any connector" />
          </div>
        </details>
        {error && <Notice tone="bad" title={editing ? "The agent was not saved" : "The agent was not created"}>{error}</Notice>}
      </form>
    </Dialog>
  );
}

function CustomActions({ a, onEdit }: { a: Agent; onEdit: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const navigate = useNavigate();
  const [confirm, setConfirm] = useState(false);
  const remove = useMutation({
    mutationFn: () => deleteAgent(a.name),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["agents"] }); toast({ tone: "ok", title: `${a.name} deleted` }); },
    onError: (e) => toast({ tone: "bad", title: "Not deleted", detail: errorMessage(e) }),
  });
  if (confirm) {
    return (
      <div className="row" style={{ gap: 8 }} role="group" aria-label={`Delete ${a.name}?`}>
        <span className="small">Delete {a.name}?</span>
        <Button size="sm" variant="danger" busy={remove.isPending} onClick={() => remove.mutate()}>Delete agent</Button>
        <Button size="sm" variant="quiet" onClick={() => setConfirm(false)}>Keep it</Button>
      </div>
    );
  }
  return (
    <div className="row" style={{ gap: 8 }}>
      <Button size="sm" variant="primary" onClick={() => navigate(`/tasks/new?intent=${encodeURIComponent(`Use the ${a.name} agent to `)}`)}>Give it a task</Button>
      <Button size="sm" onClick={onEdit}>Edit</Button>
      <Button size="sm" variant="quiet" onClick={() => setConfirm(true)}>Delete</Button>
    </div>
  );
}

export default function Agents() {
  const [open, setOpen] = useState<string | null>(null);
  const [editing, setEditing] = useState<Agent | null | "new">(null);
  const { can } = useAuth();
  const canWrite = can("skill:synthesize");
  const q = useQuery({ queryKey: ["agents"], queryFn: listAgents, staleTime: 60_000 });
  const custom = q.data?.agents.filter((a) => a.custom) ?? [];
  const builtIn = q.data?.agents.filter((a) => !a.custom) ?? [];
  const extras = (q.data ?? {}) as ListExtras;
  const limits = extras.limits;

  return (
    <>
      <PageHeader
        eyebrow="Build"
        title="Agents"
        lead="Specialists a plan can delegate to. Each may call only its listed tools and spends against its own budget; delegation goes through the same approvals as any other step."
        actions={canWrite ? <Button variant="primary" icon={<Plus size={16} aria-hidden />} onClick={() => setEditing("new")}>New agent</Button> : undefined}
      />
      <div className="stack-lg">
        {limits && (
          <p className="meta">
            Delegation limits: depth {limits.max_depth ?? "—"}, {limits.max_concurrency ?? "—"} at once, {limits.max_children_per_task ?? "—"} per task.
            Invoked through a task plan, not directly.
          </p>
        )}
        {q.isPending ? <Skeleton lines={6} /> : q.isError ? <ErrorNotice error={q.error} title="Could not load agents" onRetry={() => q.refetch()} /> : (
          <>
            <section className="stack" aria-labelledby="custom-h">
              <h2 className="section-title" id="custom-h">Your agents</h2>
              {custom.length === 0 ? (
                <Empty icon={<Bot aria-hidden />} title="No agents of your own yet"
                  action={canWrite ? <Button variant="primary" onClick={() => setEditing("new")}>Create an agent</Button> : undefined}>
                  Give an agent instructions and pick the skills it may use. Plans can then hand it work, under the same budgets and approvals.
                </Empty>
              ) : (
                <div className="grid grid-3">
                  {custom.map((a) => <AgentCard key={a.name} a={a} onView={() => setOpen(a.name)} actions={canWrite ? <CustomActions a={a} onEdit={() => setEditing(a)} /> : undefined} />)}
                </div>
              )}
            </section>
            <section className="stack" aria-labelledby="builtin-h">
              <h2 className="section-title" id="builtin-h">Built in</h2>
              <div className="grid grid-3">
                {builtIn.map((a) => <AgentCard key={a.name} a={a} onView={() => setOpen(a.name)} />)}
              </div>
            </section>
          </>
        )}
      </div>
      {open && <AgentDialog name={open} onClose={() => setOpen(null)} />}
      {editing && <AgentEditor agent={editing === "new" ? null : editing} onClose={() => setEditing(null)} />}
    </>
  );
}
