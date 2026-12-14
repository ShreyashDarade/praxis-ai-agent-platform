import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BarChart3, Pencil, RefreshCw, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { errorMessage } from "@/api/client";
import { deleteDashboard, getDashboard, listDashboards, refreshDashboard } from "@/api/endpoints";
import type { PanelResult, PanelSpec, RefreshResult } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { useToast } from "@/components/toast";
import {
  Button, Card, CodeView, Dialog, Empty, ErrorNotice, Notice, PageHeader, Skeleton, StatusBadge, Time,
} from "@/components/ui";
import { DataTable, PanelChart, missingColumns } from "./charts";
import { CHART_TYPES, type Encoding, chartLabel } from "./chartTypes";
import "@/styles/pages/dashboards.css";

function hasProvenance(p: unknown): boolean {
  if (!p || typeof p !== "object") return false;
  const o = p as Record<string, unknown>;
  return Boolean(o.query || o.executed_at);
}

function PanelView({ panel, result, refreshing }: { panel: PanelSpec; result: PanelResult | undefined; refreshing: boolean }) {
  const encoding = (panel.encoding ?? {}) as unknown as Encoding;
  const rows = result?.rows ?? [];
  const missing = result?.succeeded ? missingColumns(rows, encoding, panel.chart_type) : [];
  const provenance = result?.succeeded ? result.provenance : panel.provenance;
  const drawn = CHART_TYPES[panel.chart_type]?.drawn && panel.chart_type !== "table" && panel.chart_type !== "kpi_card";
  const full = panel.chart_type !== "kpi_card" && typeof panel.width === "number" && panel.width > 6;

  let body;
  if (!result) {
    body = (
      <div className="chart-prompt">
        {refreshing ? <span className="spinner" aria-hidden /> : <BarChart3 aria-hidden />}
        <span>{refreshing ? "Running this panel's query…" : "Refresh the data to draw this panel."}</span>
      </div>
    );
  } else if (result.skipped_reason) {
    body = <Notice title="Skipped">{result.skipped_reason}</Notice>;
  } else if (!result.succeeded) {
    body = <Notice tone="bad" title="This panel failed">{result.error || "The query did not run."}</Notice>;
  } else if (rows.length === 0) {
    body = <p className="muted small">The query ran and returned no rows.</p>;
  } else if (missing.length) {
    body = (
      <div className="stack">
        <Notice tone="warn" title="The encoding does not match the result">
          The query did not return the column{missing.length > 1 ? "s" : ""} {missing.join(", ")}. Showing the rows as a table.
        </Notice>
        <DataTable rows={rows} label={`${panel.title}: data`} />
      </div>
    );
  } else {
    body = <PanelChart chartType={panel.chart_type} encoding={encoding} rows={rows} title={panel.title} altText={panel.alt_text} />;
  }

  return (
    <Card as="article" className={`panel-card ${full ? "span-full" : ""}`} title={panel.title} actions={
      <>
        <span className="chip">{chartLabel(panel.chart_type)}</span>
        {result && (result.skipped_reason ? <StatusBadge status="skipped" label="Skipped" /> : <StatusBadge status={result.succeeded ? "completed" : "failed"} label={result.succeeded ? `${result.row_count.toLocaleString()} row${result.row_count === 1 ? "" : "s"}` : "Failed"} />)}
      </>
    }>
      {body}
      {result?.succeeded && result.row_count > rows.length && (
        <p className="meta">Drawn from the first {rows.length.toLocaleString()} of {result.row_count.toLocaleString()} rows.</p>
      )}
      {result?.succeeded && rows.length > 0 && drawn && !missing.length && (
        <details className="disclosure">
          <summary>Show the data as a table</summary>
          <DataTable rows={rows} label={`${panel.title}: data`} />
        </details>
      )}
      {hasProvenance(provenance) && (
        <details className="disclosure">
          <summary>Provenance{result?.succeeded ? "" : " of the last successful run"}</summary>
          <CodeView value={provenance} maxHeight={260} />
        </details>
      )}
    </Card>
  );
}

export default function DashboardView() {
  const { dashboardId } = useParams();
  const id = dashboardId!;
  const { can } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [lastResult, setRefreshed] = useState<RefreshResult | null>(null);
  // The route can change to another dashboard without remounting this page.
  const refreshed = lastResult?.id === id ? lastResult : null;

  const q = useQuery({ queryKey: ["dashboard", id], queryFn: () => getDashboard(id), staleTime: 60_000 });
  const list = useQuery({ queryKey: ["dashboards"], queryFn: listDashboards, staleTime: 60_000 });
  const lastRefreshed = refreshed?.last_refreshed_at ?? list.data?.dashboards.find((d) => d.id === id)?.last_refreshed_at ?? null;

  const refresh = useMutation({
    mutationFn: () => refreshDashboard(id, true),
    onSuccess: (r) => {
      setRefreshed(r);
      qc.invalidateQueries({ queryKey: ["dashboard", id] }); // provenance written back
      qc.invalidateQueries({ queryKey: ["dashboards"] });
      if (r.fully_succeeded === false) toast({ tone: "bad", title: "Refreshed with failures", detail: `${r.failed ?? 0} panel${r.failed === 1 ? "" : "s"} failed.` });
    },
    onError: (err) => toast({ tone: "bad", title: "Could not refresh", detail: errorMessage(err) }),
  });

  const remove = useMutation({
    mutationFn: () => deleteDashboard(id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["dashboards"] });
      qc.removeQueries({ queryKey: ["dashboard", id] });
      toast({ tone: "ok", title: "Dashboard deleted" });
      navigate("/dashboards");
    },
  });

  if (q.isPending) return <Skeleton lines={8} />;
  if (q.isError) return <ErrorNotice error={q.error} title="Could not load this dashboard" onRetry={() => q.refetch()} />;
  const spec = q.data.spec;
  const panels = spec.panels ?? [];
  const results = new Map((refreshed?.panels ?? []).map((p) => [p.panel_id, p]));
  const canWrite = can("dashboard:write");

  return (
    <>
      <PageHeader
        eyebrow={<><Link to="/dashboards">Dashboards</Link> · <span className="chip">{id.slice(0, 8)}</span></>}
        title={spec.title}
        lead={spec.description || undefined}
        actions={
          <>
            <Button variant="primary" icon={<RefreshCw size={16} aria-hidden />} busy={refresh.isPending} onClick={() => refresh.mutate()} disabled={!panels.length}>Refresh data</Button>
            {canWrite && <Link className="btn btn-secondary" to={`/dashboards/${id}/edit`}><Pencil size={16} aria-hidden />Edit dashboard</Link>}
            {canWrite && <Button variant="danger" icon={<Trash2 size={16} aria-hidden />} onClick={() => { remove.reset(); setConfirmDelete(true); }}>Delete dashboard</Button>}
          </>
        }
      />
      <div className="dash-summary" aria-live="polite">
        <span className="meta">{lastRefreshed ? <>Last refreshed <Time iso={lastRefreshed} /></> : "Never refreshed"}</span>
        {refreshed && (
          <>
            <StatusBadge status={refreshed.fully_succeeded === false ? "failed" : "completed"} label={refreshed.fully_succeeded === false ? "Some panels failed" : "All panels ran"} />
            <span className="meta">
              {refreshed.succeeded ?? 0} drawn · {refreshed.failed ?? 0} failed · {refreshed.skipped ?? 0} skipped
            </span>
          </>
        )}
      </div>
      {refreshed && refreshed.executed === false && <Notice tone="warn">The server stamped the time without running the queries.</Notice>}
      {panels.length === 0 ? (
        <Empty icon={<BarChart3 aria-hidden />} title="This dashboard has no panels" action={canWrite ? <Link className="btn btn-primary" to={`/dashboards/${id}/edit`}>Add a panel</Link> : undefined} />
      ) : (
        <div className="dash-grid">
          {panels.map((p, i) => (
            <PanelView key={p.panel_id ?? i} panel={p} result={p.panel_id ? results.get(p.panel_id) : undefined} refreshing={refresh.isPending} />
          ))}
        </div>
      )}
      <Dialog
        open={confirmDelete}
        onClose={() => setConfirmDelete(false)}
        title="Delete this dashboard?"
        footer={
          <>
            <Button variant="quiet" onClick={() => setConfirmDelete(false)}>Keep dashboard</Button>
            <Button variant="danger" busy={remove.isPending} onClick={() => remove.mutate()}>Delete dashboard</Button>
          </>
        }
      >
        <p className="small">“{spec.title}” and its {panels.length} panel{panels.length === 1 ? "" : "s"} are removed for everyone in your tenant. This cannot be undone.</p>
        {remove.isError && <ErrorNotice error={remove.error} title="Could not delete" />}
      </Dialog>
    </>
  );
}
