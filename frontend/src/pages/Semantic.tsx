import { useMutation } from "@tanstack/react-query";
import { AlertTriangle, Check, XCircle } from "lucide-react";
import { type FormEvent, useState } from "react";
import { describeLayer, validateLayer } from "@/api/endpoints";
import type { Json, SemanticIssue, SemanticValidation } from "@/api/types";
import { Button, Card, ErrorNotice, Notice, PageHeader, TextArea, TextField } from "@/components/ui";
import "@/styles/pages/semantic.css";

// A small but complete layer in the shape praxis/semantic/loader.py reads.
// Orders roll up to customers, so revenue may be sliced by region; the
// line-item join fans out, so revenue by product_category is refused.
const EXAMPLE = {
  entities: [
    { name: "order", source: "orders", primary_key: "order_id", rolls_up_to: ["customer"] },
    { name: "customer", source: "customers", primary_key: "customer_id" },
    { name: "line_item", source: "line_items", primary_key: "line_item_id", rolls_up_to: ["order"] },
  ],
  metrics: [
    {
      name: "revenue", expression: "sum(orders.amount)", type: "sum", grain: "order/day", source: "orders",
      currency: "USD", filters: ["orders.status = 'completed'"], description: "Completed order value",
    },
    { name: "order_count", expression: "count(orders.order_id)", type: "count", grain: "order/day", source: "orders" },
    { name: "avg_order_value", expression: "avg(orders.amount)", type: "average", grain: "order", source: "orders", currency: "USD" },
    { name: "active_customers", expression: "count(distinct orders.customer_id)", type: "count_distinct", grain: "customer", source: "orders" },
  ],
  dimensions: [
    { name: "region", expression: "customers.region", grain: "customer", source: "customers" },
    { name: "order_date", expression: "date(orders.created_at)", grain: "order/day", source: "orders", data_type: "date", time_unit: "day" },
    { name: "product_category", expression: "line_items.category", grain: "line_item", source: "line_items" },
  ],
  joins: [
    { left: "orders", right: "customers", type: "many_to_one", on: "orders.customer_id = customers.customer_id" },
    { left: "orders", right: "line_items", type: "one_to_many", on: "orders.order_id = line_items.order_id" },
  ],
  glossary: [
    { term: "sales", definition: "Completed order value; see revenue", synonyms: ["turnover"], related_metrics: ["revenue"] },
  ],
};
const EXAMPLE_TEXT = JSON.stringify(EXAMPLE, null, 2);

type Layer = Record<string, Json>;
function parseLayer(text: string): { layer: Layer } | { error: string } {
  if (!text.trim()) return { error: "Paste a layer definition: a JSON object with metrics and dimensions." };
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch (err) {
    return { error: `Not valid JSON: ${(err as Error).message}` };
  }
  if (!value || typeof value !== "object" || Array.isArray(value)) return { error: "The layer must be a JSON object, like { \"metrics\": [...], \"dimensions\": [...] }." };
  return { layer: value as Layer };
}

const splitNames = (s: string) => s.split(",").map((x) => x.trim()).filter(Boolean);

// Shapes returned by POST /semantic/describe (layer_to_dict plus two summaries).
interface DescribedMetric {
  name: string; expression: string; type: string; grain: string; description: string; source: string;
  filters: string[]; unit: string | null; currency: string | null; additive: boolean; allowed_dimensions: string[];
  freshness_sla_seconds: number | null; trust_score: number; owner: string;
}
interface DescribedDimension { name: string; expression: string; grain: string; description: string; source: string; data_type: string; time_unit: string | null }
interface DescribedJoin { left: string; right: string; type: string; on: string; fans_out: boolean }
interface DescribedTerm { term: string; definition: string; synonyms: string[]; related_metrics: string[] }
interface Described {
  metrics?: DescribedMetric[]; dimensions?: DescribedDimension[]; joins?: DescribedJoin[]; glossary?: DescribedTerm[];
  non_additive_metrics?: string[]; fan_out_joins?: string[];
}

// KeyError messages arrive wrapped in quotes ("\"no metric named ...\""); show them plainly.
const plain = (s: string) => s.replace(/^"(.*)"$/s, "$1");
const human = (s: string) => s.replace(/_/g, " ");

function DescribeResult({ d }: { d: Described }) {
  const metrics = d.metrics ?? [];
  const dims = d.dimensions ?? [];
  const joins = d.joins ?? [];
  const glossary = d.glossary ?? [];
  return (
    <Card title="What Praxis understood">
      <div className="stack-lg">
        <p className="small">
          {metrics.length} metric{metrics.length === 1 ? "" : "s"}, {dims.length} dimension{dims.length === 1 ? "" : "s"}, {joins.length} join{joins.length === 1 ? "" : "s"}.
          Check that each grain and additivity flag reads the way you meant before relying on a verdict.
        </p>
        {(d.non_additive_metrics?.length || d.fan_out_joins?.length) ? (
          <div className="stack" style={{ gap: 8 }}>
            {d.non_additive_metrics?.length ? (
              <Notice tone="warn" title="Not additive">
                {d.non_additive_metrics.join(", ")}: per-slice values must not be summed to get a total.
              </Notice>
            ) : null}
            {d.fan_out_joins?.length ? (
              <Notice tone="warn" title="Joins that multiply rows">
                {d.fan_out_joins.join(", ")}: an additive metric summed across these counts rows more than once.
              </Notice>
            ) : null}
          </div>
        ) : null}

        <section className="stack" aria-labelledby="sem-metrics">
          <h3 id="sem-metrics" className="sem-h">Metrics</h3>
          {metrics.length === 0 ? <p className="muted small">No metrics defined.</p> : (
            <div className="table-wrap">
              <table className="table sem-table">
                <thead><tr><th scope="col">Name</th><th scope="col">Type</th><th scope="col">Additive</th><th scope="col">Grain</th><th scope="col">Unit</th><th scope="col">Expression</th><th scope="col">May be sliced by</th></tr></thead>
                <tbody>
                  {metrics.map((m) => (
                    <tr key={m.name}>
                      <td><span className="mono">{m.name}</span>{m.description && <span className="meta" style={{ display: "block" }}>{m.description}</span>}</td>
                      <td className="small">{human(m.type)}</td>
                      <td>{m.additive ? <span className="badge ok"><Check aria-hidden />Yes</span> : <span className="badge warn"><AlertTriangle aria-hidden />No</span>}</td>
                      <td className="mono small">{m.grain}</td>
                      <td className="small">{[m.currency, m.unit].filter(Boolean).join(" · ") || <span className="muted">—</span>}</td>
                      <td>
                        <code className="sem-expr">{m.expression}</code>
                        {m.filters?.length ? <span className="meta" style={{ display: "block" }}>where {m.filters.join(" and ")}</span> : null}
                      </td>
                      <td className="small">{m.allowed_dimensions?.length ? m.allowed_dimensions.join(", ") : <span className="muted">Any dimension</span>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="stack" aria-labelledby="sem-dims">
          <h3 id="sem-dims" className="sem-h">Dimensions</h3>
          {dims.length === 0 ? <p className="muted small">No dimensions defined.</p> : (
            <div className="table-wrap">
              <table className="table sem-table">
                <thead><tr><th scope="col">Name</th><th scope="col">Grain</th><th scope="col">Data type</th><th scope="col">Expression</th><th scope="col">Source</th></tr></thead>
                <tbody>
                  {dims.map((x) => (
                    <tr key={x.name}>
                      <td><span className="mono">{x.name}</span>{x.description && <span className="meta" style={{ display: "block" }}>{x.description}</span>}</td>
                      <td className="mono small">{x.grain}</td>
                      <td className="small">{x.data_type}{x.time_unit ? ` (by ${x.time_unit})` : ""}</td>
                      <td><code className="sem-expr">{x.expression}</code></td>
                      <td className="small">{x.source || <span className="muted">—</span>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        {joins.length > 0 && (
          <section className="stack" aria-labelledby="sem-joins">
            <h3 id="sem-joins" className="sem-h">Joins</h3>
            <div className="table-wrap">
              <table className="table sem-table">
                <thead><tr><th scope="col">Between</th><th scope="col">Type</th><th scope="col">Multiplies rows</th><th scope="col">On</th></tr></thead>
                <tbody>
                  {joins.map((j, i) => (
                    <tr key={`${j.left}-${j.right}-${i}`}>
                      <td className="mono small">{j.left} → {j.right}</td>
                      <td className="small">{human(j.type)}</td>
                      <td>{j.fans_out ? <span className="badge warn"><AlertTriangle aria-hidden />Yes</span> : <span className="badge"><Check aria-hidden />No</span>}</td>
                      <td><code className="sem-expr">{j.on || "—"}</code></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        )}

        {glossary.length > 0 && (
          <section className="stack" aria-labelledby="sem-glossary">
            <h3 id="sem-glossary" className="sem-h">Glossary</h3>
            <dl className="sem-glossary">
              {glossary.map((t) => (
                <div key={t.term}>
                  <dt>{t.term}{t.synonyms?.length ? <span className="meta"> · also {t.synonyms.join(", ")}</span> : null}</dt>
                  <dd className="small">{t.definition}{t.related_metrics?.length ? <span className="muted"> (metrics: {t.related_metrics.join(", ")})</span> : null}</dd>
                </div>
              ))}
            </dl>
          </section>
        )}
      </div>
    </Card>
  );
}

function IssueList({ issues, blocking }: { issues: SemanticIssue[]; blocking: boolean }) {
  return (
    <ul className="plain-list sem-issues">
      {issues.map((issue, i) => (
        <li key={`${issue.code}-${i}`} className="sem-issue">
          <div className="row" style={{ gap: 8 }}>
            {blocking ? <span className="badge bad"><XCircle aria-hidden />Blocking</span> : <span className="badge warn"><AlertTriangle aria-hidden />Advisory</span>}
            <span className="chip">{issue.code}</span>
          </div>
          <p className="small">{plain(issue.message)}</p>
        </li>
      ))}
    </ul>
  );
}

function ValidationResult({ v }: { v: SemanticValidation }) {
  const checked = (v.checked && typeof v.checked === "object" && !Array.isArray(v.checked) ? v.checked : {}) as Record<string, Json>;
  const list = (x: Json | undefined) => (Array.isArray(x) && x.length ? x.map(String).join(", ") : "none");
  return (
    <div className="stack" aria-live="polite">
      {!v.valid ? (
        <Notice tone="bad" title={`Not sound: ${v.blocking.length} blocking issue${v.blocking.length === 1 ? "" : "s"}`}>The number this aggregation produces would be wrong, not merely questionable.</Notice>
      ) : v.advisory.length ? (
        <Notice tone="ok" title="Sound, with notes">Nothing blocks it. Read the advisory notes before using the result.</Notice>
      ) : (
        <Notice tone="ok" title="Sound">No issues found against these definitions.</Notice>
      )}
      {v.blocking.length > 0 && <IssueList issues={v.blocking} blocking />}
      {v.advisory.length > 0 && <IssueList issues={v.advisory} blocking={false} />}
      <p className="meta">
        Checked metrics: {list(checked.metrics)} · dimensions: {list(checked.dimensions)} · joins declared in the layer: {list(checked.joins_declared_in_layer)}
      </p>
    </div>
  );
}

export default function Semantic() {
  const [text, setText] = useState(EXAMPLE_TEXT);
  const [parseError, setParseError] = useState<string | null>(null);
  const [metrics, setMetrics] = useState("revenue, avg_order_value");
  const [dimensions, setDimensions] = useState("region");
  const [metricsError, setMetricsError] = useState<string | null>(null);

  const describe = useMutation({ mutationFn: (layer: Layer) => describeLayer(layer) });
  const validate = useMutation({ mutationFn: (a: { layer: Layer; metrics: string[]; dimensions: string[] }) => validateLayer(a.layer, a.metrics, a.dimensions) });

  function readLayer(): Layer | null {
    const parsed = parseLayer(text);
    if ("error" in parsed) { setParseError(parsed.error); return null; }
    setParseError(null);
    return parsed.layer;
  }

  function onDescribe() {
    const layer = readLayer();
    if (layer) describe.mutate(layer);
  }

  function onValidate(e: FormEvent) {
    e.preventDefault();
    const m = splitNames(metrics);
    if (!m.length) { setMetricsError("Enter at least one metric name."); return; }
    setMetricsError(null);
    const layer = readLayer();
    if (layer) validate.mutate({ layer, metrics: m, dimensions: splitNames(dimensions) });
  }

  return (
    <>
      <PageHeader
        eyebrow="Know"
        title="Semantic"
        accent="layer"
        lead="Declare what your metrics mean (grain, additivity, joins) and check an aggregation against it. Praxis refuses sums that would double-count, average an average or add distinct counts."
      />
      <div className="stack-lg">
        <div className="split">
          <Card title="Layer definition">
            <div className="stack">
              <TextArea
                label="Layer (JSON)"
                code
                rows={24}
                value={text}
                onChange={(e) => { setText(e.target.value); if (parseError) setParseError(null); }}
                error={parseError}
                hint="An object with entities, metrics, dimensions, joins and glossary. Every metric and dimension needs a name, an expression and a grain such as order/day. Nothing is saved: the layer is sent with each check."
              />
              <div className="form-actions">
                <Button variant="primary" busy={describe.isPending} onClick={onDescribe}>Describe layer</Button>
                <Button variant="quiet" onClick={() => { setText(EXAMPLE_TEXT); setParseError(null); }} disabled={text === EXAMPLE_TEXT}>Restore example</Button>
              </div>
            </div>
          </Card>

          <Card title="Check an aggregation">
            <form className="form" onSubmit={onValidate} noValidate>
              <TextField label="Metrics" value={metrics} onChange={(e) => setMetrics(e.target.value)} error={metricsError} hint="Comma-separated metric names, e.g. revenue, order_count." />
              <TextField label="Group by dimensions" value={dimensions} onChange={(e) => setDimensions(e.target.value)} hint="Comma-separated; leave empty for a single total. Try revenue by product_category to see a refusal." />
              <div className="form-actions">
                <Button type="submit" variant="primary" busy={validate.isPending}>Validate query</Button>
              </div>
              {validate.isError && <ErrorNotice error={validate.error} title="Praxis could not check this" />}
              {validate.isSuccess && <ValidationResult v={validate.data} />}
            </form>
          </Card>
        </div>

        {describe.isError && <ErrorNotice error={describe.error} title="Praxis could not read this layer" />}
        {describe.isSuccess && <DescribeResult d={describe.data as unknown as Described} />}
      </div>
    </>
  );
}
