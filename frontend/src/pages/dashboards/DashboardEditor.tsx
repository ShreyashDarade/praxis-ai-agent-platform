import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Plus, Trash2 } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { ApiError, errorMessage } from "@/api/client";
import { createDashboard, getDashboard, updateDashboard } from "@/api/endpoints";
import type { Dashboard, DashboardSpec } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { useToast } from "@/components/toast";
import {
  Button, Card, ErrorNotice, Notice, PageHeader, Segmented, SelectField, Skeleton, TextArea, TextField,
} from "@/components/ui";
import { CHART_TYPES, ROLE_HINT } from "./chartTypes";
import "@/styles/pages/dashboards.css";

// ---- draft model ----
interface DraftPanel {
  key: string;
  title: string;
  chart_type: string;
  connector: string;
  query: string;
  encoding: Record<string, string>; // form text; a multi role may hold "a, b"
  alt_text: string;
  extra: Record<string, unknown>; // every other stored field (panel_id, provenance, width…), kept as is
}
interface Draft { title: string; description: string; panels: DraftPanel[]; extra: Record<string, unknown> }

let seq = 0;
const newKey = () => `p${++seq}`;
const blankPanel = (): DraftPanel => ({
  key: newKey(), title: "", chart_type: "bar", connector: "postgres", query: "", encoding: {}, alt_text: "", extra: {},
});
const str = (v: unknown) => (typeof v === "string" ? v : v == null ? "" : String(v));
const isObject = (v: unknown): v is Record<string, unknown> => Boolean(v) && typeof v === "object" && !Array.isArray(v);

const PANEL_FIELDS = new Set(["title", "chart_type", "connector", "query", "encoding", "alt_text"]);
const SPEC_FIELDS = new Set(["title", "description", "panels"]);

function fromSpec(spec: Record<string, unknown>): Draft {
  const panels = Array.isArray(spec.panels) ? spec.panels.filter(isObject) : [];
  return {
    title: str(spec.title),
    description: str(spec.description),
    extra: Object.fromEntries(Object.entries(spec).filter(([k]) => !SPEC_FIELDS.has(k))),
    panels: panels.map((p) => ({
      key: newKey(),
      title: str(p.title),
      chart_type: str(p.chart_type) || "table",
      connector: str(p.connector),
      query: str(p.query),
      alt_text: str(p.alt_text),
      encoding: Object.fromEntries(
        Object.entries(isObject(p.encoding) ? p.encoding : {}).map(([role, col]) => [role, Array.isArray(col) ? col.map(str).join(", ") : str(col)]),
      ),
      extra: Object.fromEntries(Object.entries(p).filter(([k]) => !PANEL_FIELDS.has(k))),
    })),
  };
}

function encodingOut(p: DraftPanel): Record<string, string | string[]> {
  const info = CHART_TYPES[p.chart_type];
  // Unknown chart type (from JSON): pass every role through for the server to judge.
  const roles = info ? [...info.required, ...info.optional] : Object.keys(p.encoding);
  const out: Record<string, string | string[]> = {};
  for (const role of roles) {
    const raw = (p.encoding[role] ?? "").trim();
    if (!raw) continue;
    if (info?.multi?.includes(role) && raw.includes(",")) out[role] = raw.split(",").map((s) => s.trim()).filter(Boolean);
    else out[role] = raw;
  }
  return out;
}

function toSpec(d: Draft): DashboardSpec {
  return {
    ...d.extra,
    title: d.title.trim(),
    description: d.description.trim(),
    panels: d.panels.map((p) => ({
      ...p.extra,
      title: p.title.trim(),
      chart_type: p.chart_type,
      connector: p.connector.trim(),
      query: p.query.trim(),
      encoding: encodingOut(p),
      alt_text: p.alt_text.trim(),
    })),
  } as unknown as DashboardSpec;
}

type Errors = Record<string, string>;

function validate(d: Draft, refresh: string): Errors {
  const e: Errors = {};
  if (!d.title.trim()) e.title = "Give the dashboard a title.";
  const r = refresh.trim();
  if (r && (!/^\d+$/.test(r) || Number(r) < 60 || Number(r) > 86_400)) e.refresh = "Enter whole seconds from 60 to 86400, or leave it empty.";
  if (!d.panels.length) e.panels = "Add at least one panel.";
  for (const p of d.panels) {
    const k = p.key;
    if (!p.title.trim()) e[`${k}.title`] = "Give the panel a title.";
    if (!p.connector.trim()) e[`${k}.connector`] = "Name the connector the query runs on.";
    if (!p.query.trim()) e[`${k}.query`] = "Write the SQL query for this panel.";
    if (!p.alt_text.trim()) e[`${k}.alt_text`] = "Describe what the chart shows; screen readers read this.";
    for (const role of CHART_TYPES[p.chart_type]?.required ?? []) {
      if (!(p.encoding[role] ?? "").trim()) e[`${k}.enc.${role}`] = `Name the column for ${role}.`;
    }
  }
  return e;
}

function serverError(err: unknown): { message: string; problems: string[] } {
  if (err instanceof ApiError && isObject(err.body)) {
    const d = err.body.detail;
    if (isObject(d)) {
      return {
        message: typeof d.message === "string" ? d.message : errorMessage(err),
        problems: Array.isArray(d.problems) ? d.problems.map(str) : [],
      };
    }
  }
  return { message: errorMessage(err), problems: [] };
}

// ---- panel editor ----
function PanelEditor({ panel, index, count, errors, onChange, onMove, onRemove }: {
  panel: DraftPanel; index: number; count: number; errors: Errors;
  onChange: (p: DraftPanel) => void; onMove: (dir: -1 | 1) => void; onRemove: () => void;
}) {
  const info = CHART_TYPES[panel.chart_type];
  const set = (patch: Partial<DraftPanel>) => onChange({ ...panel, ...patch });
  const err = (f: string) => errors[`${panel.key}.${f}`];
  const typeOptions = Object.entries(CHART_TYPES).map(([value, t]) => ({ value, label: t.drawn ? t.label : `${t.label} (shown as a table)` }));
  if (!info) typeOptions.push({ value: panel.chart_type, label: `${panel.chart_type} (unknown to the console)` });
  const name = panel.title.trim() || "Untitled";
  const roles = info ? [...info.required.map((r) => [r, true] as const), ...info.optional.map((r) => [r, false] as const)] : [];

  return (
    <li className="panel-edit">
      <div className="panel-edit-head">
        <h3>Panel {index + 1} · {name}</h3>
        <Button size="sm" variant="quiet" icon={<ArrowUp size={16} aria-hidden />} aria-label={`Move panel ${index + 1} up`} disabled={index === 0} onClick={() => onMove(-1)} />
        <Button size="sm" variant="quiet" icon={<ArrowDown size={16} aria-hidden />} aria-label={`Move panel ${index + 1} down`} disabled={index === count - 1} onClick={() => onMove(1)} />
        <Button size="sm" variant="danger" icon={<Trash2 size={14} aria-hidden />} onClick={onRemove}>Remove panel</Button>
      </div>
      <div className="form-row">
        <TextField label="Panel title" value={panel.title} onChange={(e) => set({ title: e.target.value })} error={err("title")} />
        <SelectField label="Chart type" value={panel.chart_type} options={typeOptions} onChange={(e) => set({ chart_type: e.target.value })} />
        <TextField label="Connector" value={panel.connector} onChange={(e) => set({ connector: e.target.value })} error={err("connector")} hint="A configured connector name." />
      </div>
      <TextArea
        label="SQL query" code rows={6} value={panel.query} onChange={(e) => set({ query: e.target.value })} error={err("query")}
        hint="Read-only. The SQL guard refuses anything that writes, and may append a row limit."
        placeholder="select status, count(*) as tasks from tasks group by status"
        style={{ minHeight: 140 }}
      />
      {roles.length > 0 ? (
        <fieldset style={{ border: 0, padding: 0, margin: 0, display: "grid", gap: 8 }}>
          <legend className="field-label" style={{ padding: 0, marginBottom: 8 }}>Columns for each role</legend>
          <div className="form-row">
            {roles.map(([role, required]) => (
              <TextField
                key={role}
                label={required ? role : `${role} (optional)`}
                value={panel.encoding[role] ?? ""}
                onChange={(e) => set({ encoding: { ...panel.encoding, [role]: e.target.value } })}
                error={err(`enc.${role}`)}
                hint={`${ROLE_HINT[role] ?? "Column name"}${info?.multi?.includes(role) ? ". Separate several with commas." : "."}`}
                spellCheck={false}
              />
            ))}
          </div>
        </fieldset>
      ) : info ? (
        <p className="meta">A table shows every column the query returns; it needs no column roles.</p>
      ) : (
        <Notice tone="warn">The console does not know this chart type. Edit its encoding in JSON mode.</Notice>
      )}
      <TextArea
        label="Alt text" rows={2} value={panel.alt_text} onChange={(e) => set({ alt_text: e.target.value })} error={err("alt_text")}
        hint="One or two sentences on what the chart shows, read by screen readers. Required."
      />
    </li>
  );
}

// ---- page ----
function EditorForm({ id, initial }: { id?: string; initial: Dashboard | null }) {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const toast = useToast();
  const [mode, setMode] = useState<"form" | "json">("form");
  const [draft, setDraft] = useState<Draft>(() => (initial ? fromSpec(initial.spec as Record<string, unknown>) : { title: "", description: "", panels: [blankPanel()], extra: {} }));
  const [json, setJson] = useState("");
  const [jsonError, setJsonError] = useState<string | null>(null);
  const [refresh, setRefresh] = useState(initial?.refresh_interval_seconds ? String(initial.refresh_interval_seconds) : "");
  const [errors, setErrors] = useState<Errors>({});

  const save = useMutation({
    mutationFn: (spec: DashboardSpec) => {
      const interval = refresh.trim() ? Number(refresh.trim()) : null;
      return id ? updateDashboard(id, spec, interval) : createDashboard(spec, interval);
    },
    onSuccess: (r) => {
      qc.invalidateQueries({ queryKey: ["dashboards"] });
      qc.invalidateQueries({ queryKey: ["dashboard", r.id] });
      toast({ tone: "ok", title: id ? "Dashboard saved" : "Dashboard created" });
      navigate(`/dashboards/${r.id}`);
    },
  });

  function parseJson(): Record<string, unknown> | null {
    try {
      const v: unknown = JSON.parse(json);
      if (!isObject(v)) { setJsonError("The spec must be a JSON object."); return null; }
      setJsonError(null);
      return v;
    } catch (e) {
      setJsonError(`Not valid JSON: ${(e as Error).message}`);
      return null;
    }
  }

  function switchMode(next: "form" | "json") {
    if (next === mode) return;
    if (next === "json") {
      setJson(JSON.stringify(toSpec(draft), null, 2));
      setJsonError(null);
      setMode("json");
    } else {
      const parsed = parseJson();
      if (!parsed) return; // stay in JSON until it parses
      setDraft(fromSpec(parsed));
      setErrors({});
      setMode("form");
    }
  }

  function updatePanel(key: string, p: DraftPanel) {
    setDraft((d) => ({ ...d, panels: d.panels.map((x) => (x.key === key ? p : x)) }));
  }
  function movePanel(index: number, dir: -1 | 1) {
    setDraft((d) => {
      const panels = [...d.panels];
      const [p] = panels.splice(index, 1);
      panels.splice(index + dir, 0, p);
      return { ...d, panels };
    });
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    save.reset();
    if (mode === "json") {
      const parsed = parseJson();
      const r = refresh.trim();
      if (r && (!/^\d+$/.test(r) || Number(r) < 60 || Number(r) > 86_400)) { setErrors({ refresh: "Enter whole seconds from 60 to 86400, or leave it empty." }); return; }
      setErrors({});
      if (parsed) save.mutate(parsed as unknown as DashboardSpec);
      return;
    }
    const found = validate(draft, refresh);
    setErrors(found);
    if (Object.keys(found).length) return;
    save.mutate(toSpec(draft));
  }

  const problem = save.isError ? serverError(save.error) : null;
  const errorCount = Object.keys(errors).length;

  return (
    <Card>
      <form className="form" onSubmit={submit} noValidate>
        <Segmented label="Editor"value={mode} options={[{ value: "form", label: "Form" }, { value: "json", label: "JSON" }]} onChange={switchMode} />
        <TextField
          label="Refresh interval in seconds (optional)" type="number" inputMode="numeric" min={60} max={86_400} step={1}
          value={refresh} onChange={(e) => setRefresh(e.target.value)} error={errors.refresh}
          hint={id ? "From 60 to 86400. Leave empty to keep the current schedule." : "From 60 to 86400. Leave empty for no scheduled refresh."}
          style={{ maxWidth: 240 }}
        />
        {mode === "form" ? (
          <>
            <TextField label="Title" value={draft.title} onChange={(e) => setDraft({ ...draft, title: e.target.value })} error={errors.title} autoFocus={!id} />
            <TextArea label="Description (optional)" rows={2} value={draft.description} onChange={(e) => setDraft({ ...draft, description: e.target.value })} />
            <section className="stack" aria-labelledby="panels-heading">
              <div className="row">
                <h2 id="panels-heading" style={{ fontSize: "var(--fs-lead)", lineHeight: "var(--lh-lead)", flex: 1 }}>Panels</h2>
                <span className="meta">{draft.panels.length} panel{draft.panels.length === 1 ? "" : "s"}</span>
              </div>
              {errors.panels && <p className="small" style={{ color: "var(--bad)" }} role="alert">{errors.panels}</p>}
              <ol className="stack" style={{ listStyle: "none", margin: 0, padding: 0 }}>
                {draft.panels.map((p, i) => (
                  <PanelEditor
                    key={p.key} panel={p} index={i} count={draft.panels.length} errors={errors}
                    onChange={(next) => updatePanel(p.key, next)}
                    onMove={(dir) => movePanel(i, dir)}
                    onRemove={() => setDraft((d) => ({ ...d, panels: d.panels.filter((x) => x.key !== p.key) }))}
                  />
                ))}
              </ol>
              <div><Button icon={<Plus size={16} aria-hidden />} onClick={() => setDraft((d) => ({ ...d, panels: [...d.panels, blankPanel()] }))}>Add panel</Button></div>
            </section>
          </>
        ) : (
          <TextArea
            label="Dashboard spec (JSON)" code rows={24} value={json} onChange={(e) => setJson(e.target.value)} error={jsonError}
            hint="The whole spec: title, description and panels. Switching back to Form keeps your edits."
          />
        )}
        {problem && (
          <div className="notice bad" role="alert">
            <div className="notice-body">
              <strong>The server did not accept this dashboard</strong>
              <span>{problem.message}</span>
              {problem.problems.length > 0 && <ul className="problem-list small">{problem.problems.map((p, i) => <li key={i}>{p}</li>)}</ul>}
            </div>
          </div>
        )}
        <div className="form-actions editor-actions">
          <Button type="submit" variant="primary" busy={save.isPending}>{id ? "Save dashboard" : "Create dashboard"}</Button>
          <Link className="btn btn-quiet" to={id ? `/dashboards/${id}` : "/dashboards"}>Cancel</Link>
          {errorCount > 0 && <span className="meta" role="status">Fix the {errorCount} highlighted field{errorCount === 1 ? "" : "s"} first.</span>}
        </div>
      </form>
    </Card>
  );
}

export default function DashboardEditor() {
  const { dashboardId } = useParams();
  const { can } = useAuth();
  const editing = Boolean(dashboardId);
  const q = useQuery({ queryKey: ["dashboard", dashboardId], queryFn: () => getDashboard(dashboardId!), enabled: editing && can("dashboard:write"), staleTime: 60_000 });

  const header = (
    <PageHeader
      eyebrow={<><Link to="/dashboards">Dashboards</Link>{editing && dashboardId && <> · <Link to={`/dashboards/${dashboardId}`} className="chip">{dashboardId.slice(0, 8)}</Link></>}</>}
      title={editing ? "Edit" : "New"}
      accent="dashboard"
      lead="Each panel is one read-only SQL query and a chart type. Name which returned column fills each role of the chart."
    />
  );

  if (!can("dashboard:write")) {
    return <>{header}<Notice tone="warn" title="Your role cannot change dashboards">Ask an admin for the dashboard:write permission.</Notice></>;
  }
  if (editing) {
    if (q.isPending) return <>{header}<Skeleton lines={8} /></>;
    if (q.isError) return <>{header}<ErrorNotice error={q.error} title="Could not load this dashboard" onRetry={() => q.refetch()} /></>;
    return <>{header}<EditorForm key={dashboardId} id={dashboardId} initial={q.data} /></>;
  }
  return <>{header}<EditorForm key="new" initial={null} /></>;
}
