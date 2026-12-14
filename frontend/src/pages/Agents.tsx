import { useQuery } from "@tanstack/react-query";
import { Bot } from "lucide-react";
import { useState } from "react";
import { getAgent, listAgents } from "@/api/endpoints";
import type { Agent, Budget, Json } from "@/api/types";
import { Button, CodeView, Dialog, Empty, ErrorNotice, PageHeader, Skeleton } from "@/components/ui";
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

export default function Agents() {
  const [open, setOpen] = useState<string | null>(null);
  const q = useQuery({ queryKey: ["agents"], queryFn: listAgents, staleTime: 60_000 });
  const extras = (q.data ?? {}) as ListExtras;
  const limits = extras.limits;

  return (
    <>
      <PageHeader
        eyebrow="Build"
        title="Agents"
        lead="Specialists a plan can delegate to. Each may call only its listed tools and spends against its own budget; delegation goes through the same approvals as any other step."
      />
      <div className="stack-lg">
        {limits && (
          <p className="meta">
            Delegation limits: depth {limits.max_depth ?? "—"}, {limits.max_concurrency ?? "—"} at once, {limits.max_children_per_task ?? "—"} per task.
            Invoked through a task plan, not directly.
          </p>
        )}
        {q.isPending ? <Skeleton lines={6} /> : q.isError ? <ErrorNotice error={q.error} title="Could not load agents" onRetry={() => q.refetch()} /> : q.data.agents.length === 0 ? (
          <Empty icon={<Bot aria-hidden />} title="No agents registered">Specialists are registered by the server at start-up; none were found.</Empty>
        ) : (
          <div className="grid grid-3">
            {q.data.agents.map((a) => (
              <article key={a.name} className="card agent-card">
                <div className="card-head">
                  <h2 className="agent-name">{a.name}</h2>
                  <span className="spacer" />
                  <span className="chip">v{a.version}</span>
                </div>
                <div className="stack">
                  <p className="small agent-desc">{a.description}</p>
                  <AgentFacts a={a} />
                  <div className="stack" style={{ gap: 6 }}>
                    <h3 className="agent-h">Default budget</h3>
                    <BudgetList b={a.default_budget} />
                  </div>
                  <div>
                    <Button size="sm" onClick={() => setOpen(a.name)} aria-label={`View manifest of ${a.name}`}>View manifest</Button>
                  </div>
                </div>
              </article>
            ))}
          </div>
        )}
      </div>
      {open && <AgentDialog name={open} onClose={() => setOpen(null)} />}
    </>
  );
}
