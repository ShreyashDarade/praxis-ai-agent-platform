import { useQuery } from "@tanstack/react-query";
import { ArrowRight, Hand, Plus } from "lucide-react";
import { Link } from "react-router";
import { health, listTasks, metricsText } from "@/api/endpoints";
import { useAuth } from "@/auth/AuthContext";
import { Card, Empty, ErrorNotice, Skeleton, Stat, StatusBadge, Time } from "@/components/ui";
import { parsePrometheus, sumMetric } from "@/lib/prometheus";

export default function Overview() {
  const { me, can } = useAuth();
  const tasks = useQuery({ queryKey: ["tasks", { overview: true }], queryFn: () => listTasks({ limit: 50 }), enabled: can("task:read"), refetchInterval: 15_000 });
  const hc = useQuery({ queryKey: ["health"], queryFn: health, refetchInterval: 15_000 });
  const metrics = useQuery({ queryKey: ["metrics"], queryFn: async () => parsePrometheus(await metricsText()), refetchInterval: 15_000 });

  const all = tasks.data?.tasks ?? [];
  const waiting = all.filter((t) => t.status === "awaiting_approval" || t.status === "awaiting_clarification");
  const running = all.filter((t) => t.status === "running" || t.status === "planning" || t.status === "pending");
  const failed = all.filter((t) => t.status === "failed");
  const tokens = metrics.data ? sumMetric(metrics.data, "praxis_llm_tokens") : null;

  return (
    <div className="stack-lg">
      <header className="overview-hero">
        <h1 className="wordmark" aria-label="Praxis Console">
          <span className="wm-model">Praxis</span>
          <span className="wm-title">Console</span>
        </h1>
        <div className="overview-hero-side">
          <p className="lead">
            {waiting.length
              ? `${waiting.length} task${waiting.length > 1 ? "s are" : " is"} waiting for a decision.`
              : "Nothing is waiting for you."}{" "}
            Signed in as {me?.email || "the system principal"}.
          </p>
          {can("task:create") && <Link className="btn btn-primary" to="/tasks/new"><Plus size={16} aria-hidden />New task</Link>}
        </div>
      </header>

      <div className="grid grid-4">
        <Card as="div"><Stat label="Waiting for you" value={tasks.isPending ? "—" : waiting.length} sub="approvals and questions" /></Card>
        <Card as="div"><Stat label="In progress" value={tasks.isPending ? "—" : running.length} sub="of the latest 50 tasks" /></Card>
        <Card as="div"><Stat label="Failed" value={tasks.isPending ? "—" : failed.length} sub="of the latest 50 tasks" /></Card>
        <Card as="div"><Stat label="Model tokens" value={tokens === null ? "—" : tokens.toLocaleString()} sub="since this server started" /></Card>
      </div>

      <div className="split">
        <Card title="Needs a decision" actions={<Link className="btn btn-quiet btn-sm" to="/tasks?status=awaiting_approval">All waiting <ArrowRight size={14} aria-hidden /></Link>}>
          {tasks.isPending ? <Skeleton /> : tasks.isError ? <ErrorNotice error={tasks.error} /> : waiting.length === 0 ? (
            <Empty icon={<Hand aria-hidden />} title="No decisions pending">Approvals and clarification questions appear here the moment a task pauses.</Empty>
          ) : (
            <ul className="plain-list">
              {waiting.slice(0, 6).map((t) => (
                <li key={t.id}>
                  <Link className="list-row" to={`/tasks/${t.id}`}>
                    <span className="truncate" style={{ flex: 1 }}>{t.intent_text}</span>
                    <StatusBadge status={t.status} />
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </Card>
        <Card title="System">
          {hc.isPending ? <Skeleton lines={2} /> : hc.isError ? <ErrorNotice error={hc.error} /> : (
            <ul className="plain-list">
              {hc.data.components.map((c) => (
                <li key={c.name} className="list-row static">
                  <span style={{ flex: 1 }}>{c.name}</span>
                  <StatusBadge status={c.healthy ? "healthy" : "unhealthy"} />
                </li>
              ))}
              <li className="list-row static"><span style={{ flex: 1 }}>Execution</span><span className="badge">{me?.features.execution_mode === "queued" ? "Queued on workers" : "Inline"}</span></li>
            </ul>
          )}
        </Card>
      </div>

      <Card title="Recent tasks" actions={<Link className="btn btn-quiet btn-sm" to="/tasks">All tasks <ArrowRight size={14} aria-hidden /></Link>}>
        {tasks.isPending ? <Skeleton /> : all.length === 0 ? <p className="muted small">No tasks yet.</p> : (
          <ul className="plain-list">
            {all.slice(0, 8).map((t) => (
              <li key={t.id}>
                <Link className="list-row" to={`/tasks/${t.id}`}>
                  <span className="truncate" style={{ flex: 1 }}>{t.intent_text}</span>
                  <span className="meta"><Time iso={t.created_at} /></span>
                  <StatusBadge status={t.status} />
                </Link>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}
