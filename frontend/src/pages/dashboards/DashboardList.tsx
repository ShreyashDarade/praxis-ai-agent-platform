import { useQuery } from "@tanstack/react-query";
import { LayoutDashboard, Plus } from "lucide-react";
import { Link } from "react-router";
import { listDashboards } from "@/api/endpoints";
import { useAuth } from "@/auth/AuthContext";
import { Empty, ErrorNotice, PageHeader, Skeleton, Time } from "@/components/ui";
import "@/styles/pages/dashboards.css";

export default function DashboardList() {
  const { can } = useAuth();
  const q = useQuery({ queryKey: ["dashboards"], queryFn: listDashboards, staleTime: 60_000 });
  const canWrite = can("dashboard:write");

  return (
    <>
      <PageHeader
        eyebrow="Build"
        title="Dashboards"
        lead="Saved panels of SQL queries. Open one and refresh it to run every query read-only and draw the results."
        actions={canWrite && <Link className="btn btn-primary" to="/dashboards/new"><Plus size={16} aria-hidden />New dashboard</Link>}
      />
      {q.isPending ? <Skeleton lines={5} /> : q.isError ? <ErrorNotice error={q.error} title="Could not load dashboards" onRetry={() => q.refetch()} /> : q.data.dashboards.length === 0 ? (
        <Empty
          icon={<LayoutDashboard aria-hidden />}
          title="No dashboards yet"
          action={canWrite ? <Link className="btn btn-primary" to="/dashboards/new">Build a dashboard</Link> : undefined}
        >
          {canWrite ? "A dashboard is a list of panels, each one a read-only query and a chart type." : "Nobody in your tenant has saved a dashboard yet."}
        </Empty>
      ) : (
        <ul className="dash-list" style={{ listStyle: "none", margin: 0, padding: 0 }}>
          {q.data.dashboards.map((d) => (
            <li key={d.id} style={{ display: "grid" }}>
              <Link className="card dash-card" to={`/dashboards/${d.id}`}>
                <h2>{d.title}</h2>
                {d.description ? <p className="desc">{d.description}</p> : <p className="desc muted">No description</p>}
                <div className="foot">
                  <span className="badge">{d.panels} panel{d.panels === 1 ? "" : "s"}</span>
                  <span className="meta">{d.last_refreshed_at ? <>Refreshed <Time iso={d.last_refreshed_at} /></> : "Never refreshed"}</span>
                </div>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}
