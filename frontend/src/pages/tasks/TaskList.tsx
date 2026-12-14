import { useQuery } from "@tanstack/react-query";
import { ListChecks, Plus } from "lucide-react";
import { Link, useSearchParams } from "react-router";
import { listTasks } from "@/api/endpoints";
import { useAuth } from "@/auth/AuthContext";
import { Empty, ErrorNotice, PageHeader, Segmented, Skeleton, StatusBadge, Time } from "@/components/ui";

const FILTERS = [
  { value: "", label: "All" },
  { value: "awaiting_approval", label: "Needs approval" },
  { value: "awaiting_clarification", label: "Needs an answer" },
  { value: "running", label: "Running" },
  { value: "completed", label: "Completed" },
  { value: "failed", label: "Failed" },
] as const;

const MODE_LABEL: Record<string, string> = { plan_only: "Plan only", read_only: "Read only", dry_run: "Dry run", execute: "Execute" };

export default function TaskList() {
  const { can } = useAuth();
  const [params, setParams] = useSearchParams();
  const status = params.get("status") ?? "";
  const q = useQuery({
    queryKey: ["tasks", { status }],
    queryFn: () => listTasks({ status: status || undefined, limit: 100 }),
    refetchInterval: 15_000,
  });

  return (
    <>
      <PageHeader
        eyebrow="Run"
        title="Tasks"
        lead="Every request Praxis has planned or run. Open one to follow it live, approve a change or answer a question."
        actions={can("task:create") && <Link className="btn btn-primary" to="/tasks/new"><Plus size={16} aria-hidden />New task</Link>}
      />
      <div className="stack-lg">
        <Segmented
          label="Show"
          value={status as (typeof FILTERS)[number]["value"]}
          options={[...FILTERS]}
          onChange={(v) => setParams(v ? { status: v } : {})}
        />
        {q.isPending ? <Skeleton lines={6} /> : q.isError ? <ErrorNotice error={q.error} onRetry={() => q.refetch()} /> : q.data.tasks.length === 0 ? (
          <Empty icon={<ListChecks aria-hidden />} title={status ? "No tasks with this status" : "No tasks yet"} action={can("task:create") && !status ? <Link className="btn btn-primary" to="/tasks/new">Start a task</Link> : undefined}>
            {status ? "Try another filter." : "Describe what you need in plain language; Praxis plans it and asks before changing anything."}
          </Empty>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th scope="col">Request</th><th scope="col">Status</th><th scope="col">Mode</th><th scope="col">Started</th></tr></thead>
              <tbody>
                {q.data.tasks.map((t) => (
                  <tr key={t.id}>
                    <td style={{ maxWidth: 520 }}>
                      <Link className="row-link truncate" style={{ display: "block" }} to={`/tasks/${t.id}`}>{t.intent_text}</Link>
                      {t.conversation_id && <span className="meta">from a conversation</span>}
                    </td>
                    <td><StatusBadge status={t.status} /></td>
                    <td className="small muted">{MODE_LABEL[t.mode] ?? t.mode}</td>
                    <td className="small muted"><Time iso={t.created_at} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </>
  );
}
