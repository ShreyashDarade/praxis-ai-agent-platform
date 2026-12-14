import { useQuery } from "@tanstack/react-query";
import { Activity, Pause, Play, RefreshCw, Search } from "lucide-react";
import { useMemo, useState } from "react";
import { ApiError } from "@/api/client";
import { health, liveness, metricsText } from "@/api/endpoints";
import type { Health } from "@/api/types";
import {
  Button, Card, Empty, ErrorNotice, PageHeader, Skeleton, Stat, StatusBadge, TextField,
} from "@/components/ui";
import { type Family, type Sample, parsePrometheus } from "@/lib/prometheus";
import "@/styles/pages/observability.css";

const REFRESH_MS = 15_000;

function isHealth(v: unknown): v is Health {
  return Boolean(v) && typeof v === "object" && Array.isArray((v as Health).components);
}

/** /readyz answers 503 with the same body when a component is down; keep that body. */
async function readiness(): Promise<Health> {
  try {
    return await health();
  } catch (err) {
    if (err instanceof ApiError && err.status === 503 && isHealth(err.body)) return err.body;
    throw err;
  }
}

// ---- tiles: one per praxis_* family, grouped by the name's second segment ----
const AREAS: Record<string, string> = {
  llm: "Model calls", task: "Tasks", queue: "Queue", skill: "Skills", connector: "Connectors", cache: "Cache", dlq: "Dead letters",
};
const LABELS: Record<string, string> = {
  praxis_llm_tokens: "Tokens", praxis_llm_calls: "Calls", praxis_llm_cost_usd: "Spend", praxis_llm_latency_seconds: "Latency, p95",
  praxis_task_started: "Started", praxis_task_completed: "Completed", praxis_task_failed: "Failed", praxis_task_latency_seconds: "Duration, p95",
  praxis_queue_claimed: "Claimed", praxis_queue_completed: "Completed", praxis_queue_retried: "Retried", praxis_queue_failed: "Failed",
  praxis_skill_executions: "Runs", praxis_skill_failures: "Failures", praxis_skill_latency_seconds: "Duration, p95",
  praxis_connector_calls: "Calls", praxis_connector_failures: "Failures",
  praxis_cache_hits: "Hits", praxis_cache_misses: "Misses",
  praxis_dlq_depth: "Jobs dead-lettered",
};
const ORDER = Object.keys(LABELS);

interface Tile { key: string; name: string; label: string; value: string; sub: string }

function formatValue(name: string, v: number): string {
  if (!Number.isFinite(v)) return String(v);
  if (name.includes("cost_usd")) return `$${v.toFixed(v < 1 ? 4 : 2)}`;
  if (name.endsWith("_seconds")) return v < 1 ? `${Math.round(v * 1000)} ms` : `${v.toFixed(2)} s`;
  return Number.isInteger(v) ? v.toLocaleString() : v.toLocaleString(undefined, { maximumFractionDigits: 2 });
}

function humanize(name: string): string {
  const rest = name.split("_").slice(2).join(" ");
  return rest ? rest.charAt(0).toUpperCase() + rest.slice(1) : name;
}

const isPlainSeries = (s: Sample) => !/_(sum|count|bucket|created)$/.test(s.name) && !("quantile" in s.labels);

function tileFor(f: Family): Tile {
  const label = LABELS[f.name] ?? humanize(f.name);
  if (f.type === "summary" || f.type === "histogram") {
    const p95 = f.samples.filter((s) => s.labels.quantile === "0.95" && Number.isFinite(s.value)).map((s) => s.value);
    const count = f.samples.filter((s) => s.name.endsWith("_count")).reduce((a, s) => a + s.value, 0);
    return {
      key: f.name, name: f.name, label,
      value: p95.length ? formatValue(f.name, Math.max(...p95)) : "—",
      sub: `${count.toLocaleString()} observed${p95.length > 1 ? ", slowest series shown" : ""}`,
    };
  }
  const series = f.samples.filter(isPlainSeries);
  const total = series.reduce((a, s) => a + (Number.isFinite(s.value) ? s.value : 0), 0);
  return {
    key: f.name, name: f.name, label,
    value: formatValue(f.name, total),
    sub: series.length > 1 ? `total of ${series.length} series` : "since this server started",
  };
}

function buildAreas(families: Family[]): { area: string; title: string; tiles: Tile[] }[] {
  const praxis = families
    .filter((f) => f.name.startsWith("praxis_") && f.samples.length)
    .sort((a, b) => {
      const ia = ORDER.indexOf(a.name), ib = ORDER.indexOf(b.name);
      return (ia < 0 ? 999 : ia) - (ib < 0 ? 999 : ib) || a.name.localeCompare(b.name);
    });
  const groups = new Map<string, Tile[]>();
  for (const f of praxis) {
    const area = f.name.split("_")[1] ?? "other";
    if (!groups.has(area)) groups.set(area, []);
    groups.get(area)!.push(tileFor(f));
  }
  // Derived: cache hit rate, when both sides exist.
  const hits = families.find((f) => f.name === "praxis_cache_hits");
  const misses = families.find((f) => f.name === "praxis_cache_misses");
  if (hits || misses) {
    const sum = (f?: Family) => (f?.samples ?? []).filter(isPlainSeries).reduce((a, s) => a + s.value, 0);
    const h = sum(hits), m = sum(misses);
    if (h + m > 0) {
      groups.get("cache")?.unshift({ key: "cache_hit_rate", name: "hits / (hits + misses)", label: "Hit rate", value: `${Math.round((h / (h + m)) * 100)}%`, sub: `${(h + m).toLocaleString()} lookups` });
    }
  }
  return [...groups.entries()].map(([area, tiles]) => ({ area, title: AREAS[area] ?? area.charAt(0).toUpperCase() + area.slice(1), tiles }));
}

function labelText(labels: Record<string, string>): string {
  const pairs = Object.entries(labels).map(([k, v]) => `${k}="${v}"`);
  return pairs.length ? `{${pairs.join(", ")}}` : "";
}

function SampleList({ samples }: { samples: Sample[] }) {
  const row = (s: Sample, i: number) => (
    <li key={i}>
      <span className="labels">{s.name}{labelText(s.labels)}</span>
      <span className="value">{Number.isFinite(s.value) ? s.value.toLocaleString(undefined, { maximumFractionDigits: 6 }) : String(s.value)}</span>
    </li>
  );
  if (!samples.length) return <span className="muted small">No samples</span>;
  if (samples.length <= 4) return <ul className="samples">{samples.map(row)}</ul>;
  return (
    <>
      <ul className="samples">{samples.slice(0, 3).map(row)}</ul>
      <details className="samples-more">
        <summary>Show {samples.length - 3} more samples</summary>
        <ul className="samples">{samples.slice(3).map((s, i) => row(s, i + 3))}</ul>
      </details>
    </>
  );
}

export default function Observability() {
  const [paused, setPaused] = useState(false);
  const [search, setSearch] = useState("");
  const interval = paused ? false : REFRESH_MS;

  const live = useQuery({ queryKey: ["observability", "livez"], queryFn: liveness, refetchInterval: interval, retry: 0 });
  const ready = useQuery({ queryKey: ["observability", "readyz"], queryFn: readiness, refetchInterval: interval, retry: 0 });
  const metrics = useQuery({
    queryKey: ["observability", "metrics"],
    queryFn: async () => parsePrometheus(await metricsText()),
    refetchInterval: interval,
  });

  const updatedAt = Math.max(live.dataUpdatedAt, ready.dataUpdatedAt, metrics.dataUpdatedAt, live.errorUpdatedAt, ready.errorUpdatedAt, metrics.errorUpdatedAt);
  const fetching = live.isFetching || ready.isFetching || metrics.isFetching;
  const refreshAll = () => { live.refetch(); ready.refetch(); metrics.refetch(); };

  const families = useMemo(() => metrics.data ?? [], [metrics.data]);
  const areas = useMemo(() => buildAreas(families), [families]);
  const shown = useMemo(() => {
    const q = search.trim().toLowerCase();
    const sorted = [...families].sort((a, b) => a.name.localeCompare(b.name));
    if (!q) return sorted;
    return sorted.filter((f) =>
      f.name.toLowerCase().includes(q) || f.help.toLowerCase().includes(q) || f.type.toLowerCase().includes(q)
      || f.samples.some((s) => Object.values(s.labels).some((v) => v.toLowerCase().includes(q))));
  }, [families, search]);

  return (
    <>
      <PageHeader
        eyebrow="Operate"
        title="Observability"
        lead="Whether this server is up, whether its dependencies are ready, and what it has counted since it started."
        actions={
          <>
            <span className="obs-updated">
              <span className={`dot ${paused ? "paused" : ""}`} aria-hidden />
              {updatedAt ? <>Updated <time dateTime={new Date(updatedAt).toISOString()}>{new Date(updatedAt).toLocaleTimeString()}</time></> : "Loading"}
              {fetching && updatedAt ? " · refreshing" : ""}
              {paused ? " · auto-refresh paused" : " · every 15 s"}
            </span>
            <Button
              aria-pressed={paused}
              icon={paused ? <Play size={16} aria-hidden /> : <Pause size={16} aria-hidden />}
              onClick={() => setPaused((p) => !p)}
            >
              {paused ? "Resume auto-refresh" : "Pause auto-refresh"}
            </Button>
            <Button variant="quiet" icon={<RefreshCw size={16} aria-hidden />} onClick={refreshAll} busy={fetching}>Refresh now</Button>
          </>
        }
      />

      <div className="stack-lg">
        <div className="grid grid-2" style={{ alignItems: "start" }}>
          <Card title="Liveness">
            {live.isPending ? <Skeleton lines={2} /> : (
              <div className="stack" style={{ gap: 8 }}>
                <div className="probe-head">
                  {live.isError ? <StatusBadge status="unhealthy" label="Not answering" /> : <StatusBadge status="healthy" label={live.data.status === "alive" ? "Alive" : live.data.status} />}
                  <span className="meta">GET /livez</span>
                </div>
                {live.isError && <ErrorNotice error={live.error} title="The process did not answer" />}
                <p className="meta">Checks only that the process answers. It touches no dependency, so a failure here means the server itself is stuck or down.</p>
              </div>
            )}
          </Card>

          <Card title="Readiness">
            {ready.isPending ? <Skeleton lines={3} /> : ready.isError ? (
              <ErrorNotice error={ready.error} title="Could not read readiness" onRetry={() => ready.refetch()} />
            ) : (
              <div className="stack" style={{ gap: 8 }}>
                <div className="probe-head">
                  <StatusBadge status={ready.data.healthy ? "healthy" : "unhealthy"} label={ready.data.healthy ? "Ready" : "Not ready"} />
                  <span className="meta">GET /readyz · {ready.data.components.filter((c) => c.healthy).length} of {ready.data.components.length} components healthy</span>
                </div>
                {ready.data.components.length === 0 ? <p className="muted small">No readiness checks are registered.</p> : (
                  <ul className="plain-list probe-list">
                    {ready.data.components.map((c) => (
                      <li key={c.name} className="list-row">
                        <span style={{ flex: 1, minWidth: 0 }}>
                          {c.name}
                          {c.detail && <span className="detail">{c.detail}</span>}
                        </span>
                        <StatusBadge status={c.healthy ? "healthy" : "unhealthy"} />
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
          </Card>
        </div>

        {metrics.isPending ? <Skeleton lines={4} /> : metrics.isError ? (
          <ErrorNotice error={metrics.error} title="Could not read /metrics" onRetry={() => metrics.refetch()} />
        ) : families.length === 0 ? (
          <Empty icon={<Activity aria-hidden />} title="No metrics recorded yet">
            Counters appear after this server makes its first model call, runs a task or claims a queue job.
          </Empty>
        ) : (
          <>
            {areas.length > 0 && (
              <div className="stack-lg">
                <p className="meta" style={{ marginBottom: -16 }}>Counts are for the server that answered this page, since it last started. Each replica keeps its own.</p>
                {areas.map((a) => (
                  <section key={a.area} className="metric-area" aria-labelledby={`area-${a.area}`}>
                    <h2 id={`area-${a.area}`}>{a.title}</h2>
                    <div className="grid grid-4">
                      {a.tiles.map((t) => (
                        <Card as="div" key={t.key}>
                          <Stat label={t.label} value={t.value} sub={<>{t.sub}<br /><span className="name">{t.name}</span></>} />
                        </Card>
                      ))}
                    </div>
                  </section>
                ))}
              </div>
            )}

            <Card title="All metric families" actions={<span className="meta">{shown.length} of {families.length}</span>}>
              <div className="stack">
                <TextField
                  label="Find a metric"
                  type="search"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Name, help text, type or label value"
                />
                {shown.length === 0 ? (
                  <Empty icon={<Search aria-hidden />} title="No metric matches">Try part of a name, such as tokens or queue.</Empty>
                ) : (
                  <div className="table-wrap">
                    <table className="table metric-table">
                      <thead><tr><th scope="col">Name</th><th scope="col">Type</th><th scope="col">Help</th><th scope="col">Samples</th></tr></thead>
                      <tbody>
                        {shown.map((f) => (
                          <tr key={f.name}>
                            <td className="metric-name">{f.name}</td>
                            <td><span className="badge">{f.type}</span></td>
                            <td className="small" style={{ maxWidth: 280 }}>{f.help || <span className="muted">—</span>}</td>
                            <td style={{ minWidth: 280 }}><SampleList samples={f.samples} /></td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </Card>
          </>
        )}
      </div>
    </>
  );
}
