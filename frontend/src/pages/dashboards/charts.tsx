// The recharts renderer the dashboard view uses to draw refreshed rows.
import { ArrowDownRight, ArrowUpRight, Minus } from "lucide-react";
import { type ReactNode, useEffect, useId, useState } from "react";
import {
  Area, AreaChart, Bar, BarChart, CartesianGrid, Legend, Line, LineChart, Pie, PieChart,
  ResponsiveContainer, Scatter, ScatterChart, Tooltip, XAxis, YAxis, ZAxis,
} from "recharts";
import type { Json } from "@/api/types";
import { CHART_TYPES, type Encoding, chartLabel } from "./chartTypes";

export type Row = Record<string, Json>;

// ---- colour from tokens ----
// Monochrome by design (DESIGN.md): four series slots, in fixed order, then
// "Other". Checked for adjacent-pair separation in light and dark.
const MAX_SERIES = 4;

interface ChartTheme { ink2: string; ink3: string; line: string; bg: string; series: string[]; other: string }

function parseHex(c: string): [number, number, number] | null {
  const m = c.trim().match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i);
  if (!m) return null;
  const h = m[1].length === 3 ? m[1].split("").map((ch) => ch + ch).join("") : m[1];
  return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16)) as [number, number, number];
}
/** `weight` of colour a, the rest b. Falls back to a when either is not hex. */
function mix(a: string, b: string, weight: number): string {
  const pa = parseHex(a);
  const pb = parseHex(b);
  if (!pa || !pb) return a;
  return `rgb(${pa.map((v, i) => Math.round(v * weight + pb[i] * (1 - weight))).join(" ")})`;
}

function readTheme(): ChartTheme {
  const cs = getComputedStyle(document.documentElement);
  const v = (name: string) => cs.getPropertyValue(name).trim();
  const accent = v("--accent");
  const ink = v("--ink");
  const ink3 = v("--ink-3");
  const bg = v("--bg");
  return {
    ink2: v("--ink-2"),
    ink3,
    line: v("--line"),
    bg,
    series: [accent, ink, ink3, mix(accent, bg, 0.45)],
    other: mix(ink3, bg, 0.5),
  };
}

/** Token colours, re-read when the theme switches. */
export function useChartTheme(): ChartTheme {
  const [theme, setTheme] = useState(readTheme);
  useEffect(() => {
    const obs = new MutationObserver(() => setTheme(readTheme()));
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme", "class", "style"] });
    return () => obs.disconnect();
  }, []);
  return theme;
}

function useReducedMotion(): boolean {
  const [reduced, setReduced] = useState(() => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false);
  useEffect(() => {
    const mq = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    if (!mq) return;
    const on = () => setReduced(mq.matches);
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, []);
  return reduced;
}

// ---- values ----
export function toNumber(v: unknown): number | null {
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  if (typeof v === "string" && v.trim() !== "" && Number.isFinite(Number(v))) return Number(v);
  return null;
}
const numberFmt = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });
const compactFmt = new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 });
const ISO_DATE = /^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}.*)?$/;

export function formatValue(v: unknown): string {
  if (v === null || v === undefined) return "—";
  if (typeof v === "number") return numberFmt.format(v);
  if (typeof v === "boolean") return v ? "true" : "false";
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}
function formatTick(v: unknown): string {
  if (typeof v === "number") return compactFmt.format(v);
  if (typeof v === "string" && ISO_DATE.test(v)) {
    const d = new Date(v);
    if (!Number.isNaN(d.getTime())) return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  }
  const s = formatValue(v);
  return s.length > 16 ? `${s.slice(0, 15)}…` : s;
}
const keyOf = (v: unknown) => (v === null || v === undefined ? "(empty)" : typeof v === "object" ? JSON.stringify(v) : String(v));

export function columnsOf(enc: Encoding, role: string): string[] {
  const v = enc[role];
  if (Array.isArray(v)) return v.filter(Boolean);
  return v ? [v] : [];
}

/** Columns the encoding names that the returned rows do not have. */
export function missingColumns(rows: Row[], enc: Encoding, chartType: string): string[] {
  const info = CHART_TYPES[chartType];
  if (!info || !rows.length) return [];
  const present = new Set(rows.slice(0, 50).flatMap((r) => Object.keys(r)));
  const roles = [...info.required, ...info.optional];
  return [...new Set(roles.flatMap((role) => columnsOf(enc, role)))].filter((c) => !present.has(c));
}

// ---- data table ----
export function DataTable({ rows, label }: { rows: Row[]; label: string }) {
  const cols = [...new Set(rows.slice(0, 50).flatMap((r) => Object.keys(r)))];
  if (!rows.length) return <p className="muted small">No rows.</p>;
  return (
    <div className="table-wrap data-table-wrap" tabIndex={0} role="region" aria-label={label}>
      <table className="table">
        <thead><tr>{cols.map((c) => <th key={c} scope="col">{c}</th>)}</tr></thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>
              {cols.map((c) => <td key={c} className={typeof r[c] === "number" ? "num" : undefined}>{formatValue(r[c])}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ---- shaping ----
interface Series { key: string; name: string }

function cartesian(rows: Row[], enc: Encoding) {
  const x = columnsOf(enc, "x")[0];
  const ys = columnsOf(enc, "y");
  const color = columnsOf(enc, "color")[0];
  if (color && ys.length === 1) {
    const y = ys[0];
    const totals = new Map<string, number>();
    for (const r of rows) totals.set(keyOf(r[color]), (totals.get(keyOf(r[color])) ?? 0) + Math.abs(toNumber(r[y]) ?? 0));
    const groups = [...totals.entries()].sort((a, b) => b[1] - a[1]).map(([g]) => g);
    const kept = groups.slice(0, MAX_SERIES);
    const slot = new Map(kept.map((g, i) => [g, `s${i}`]));
    const byX = new Map<string, Record<string, unknown>>();
    for (const r of rows) {
      const k = slot.get(keyOf(r[color]));
      if (!k) continue;
      const xk = keyOf(r[x]);
      const point = byX.get(xk) ?? { __x: r[x] };
      const n = toNumber(r[y]);
      if (n !== null) point[k] = ((point[k] as number | undefined) ?? 0) + n;
      byX.set(xk, point);
    }
    const series: Series[] = kept.map((g, i) => ({ key: `s${i}`, name: g }));
    return { data: [...byX.values()], series, dropped: groups.length - kept.length };
  }
  const shown = ys.slice(0, MAX_SERIES);
  const data = rows.map((r) => {
    const point: Record<string, unknown> = { __x: r[x] };
    shown.forEach((y, i) => { point[`s${i}`] = toNumber(r[y]); });
    return point;
  });
  return { data, series: shown.map((y, i) => ({ key: `s${i}`, name: y })), dropped: ys.length - shown.length };
}

function slices(rows: Row[], enc: Encoding, theme: ChartTheme) {
  const names = columnsOf(enc, "names")[0];
  const values = columnsOf(enc, "values")[0];
  const sums = new Map<string, number>();
  let skipped = 0;
  for (const r of rows) {
    const n = toNumber(r[values]);
    if (n === null || n <= 0) { skipped++; continue; }
    sums.set(keyOf(r[names]), (sums.get(keyOf(r[names])) ?? 0) + n);
  }
  let list = [...sums.entries()].sort((a, b) => b[1] - a[1]).map(([name, value]) => ({ name, value }));
  if (list.length > MAX_SERIES + 1) {
    const rest = list.slice(MAX_SERIES).reduce((s, d) => s + d.value, 0);
    list = [...list.slice(0, MAX_SERIES), { name: "Other", value: rest }];
  }
  return { data: list.map((d, i) => ({ ...d, fill: i < MAX_SERIES ? theme.series[i] : theme.other })), skipped };
}

function points(rows: Row[], enc: Encoding) {
  const x = columnsOf(enc, "x")[0];
  const y = columnsOf(enc, "y")[0];
  const color = columnsOf(enc, "color")[0];
  const size = columnsOf(enc, "size")[0];
  const xNumeric = rows.every((r) => toNumber(r[x]) !== null);
  const groups = new Map<string, { x: unknown; y: number; z?: number }[]>();
  for (const r of rows) {
    const yv = toNumber(r[y]);
    if (yv === null) continue;
    const g = color ? keyOf(r[color]) : y;
    const list = groups.get(g) ?? [];
    list.push({ x: xNumeric ? toNumber(r[x]) : r[x], y: yv, ...(size ? { z: toNumber(r[size]) ?? 0 } : {}) });
    groups.set(g, list);
  }
  const ordered = [...groups.entries()].sort((a, b) => b[1].length - a[1].length);
  return {
    groups: ordered.slice(0, MAX_SERIES).map(([name, pts]) => ({ name, pts })),
    dropped: Math.max(0, ordered.length - MAX_SERIES),
    xNumeric,
    size,
  };
}

// ---- renderer ----
const tooltipStyle = {
  background: "var(--bg)", border: "1px solid var(--line)", borderRadius: "var(--r-sm)",
  boxShadow: "var(--shadow-pop)", color: "var(--ink)", fontSize: 12,
};
const legendText = (value: unknown): ReactNode => <span style={{ color: "var(--ink-2)", fontSize: 12 }}>{String(value)}</span>;

function Kpi({ rows, enc }: { rows: Row[]; enc: Encoding }) {
  const row = rows[0];
  const value = row[columnsOf(enc, "value")[0]];
  const labelCol = columnsOf(enc, "label")[0];
  const deltaCol = columnsOf(enc, "delta")[0];
  const delta = deltaCol ? toNumber(row[deltaCol]) : null;
  const n = toNumber(value);
  return (
    <div className="kpi">
      <span className="kpi-value">{n === null ? formatValue(value) : numberFmt.format(n)}</span>
      {labelCol && row[labelCol] != null && <span className="kpi-label">{formatValue(row[labelCol])}</span>}
      {delta !== null && (
        <span className="kpi-delta">
          {delta > 0 ? <ArrowUpRight aria-hidden /> : delta < 0 ? <ArrowDownRight aria-hidden /> : <Minus aria-hidden />}
          {delta > 0 ? "Up " : delta < 0 ? "Down " : "No change "}
          {delta !== 0 && numberFmt.format(Math.abs(delta))}
          <span className="muted">· {deltaCol}</span>
        </span>
      )}
    </div>
  );
}

/**
 * Draws one panel from its rows. The panel's alt text is the accessible
 * description (visually hidden, referenced by aria-describedby).
 */
export function PanelChart({ chartType, encoding, rows, title, altText }: {
  chartType: string; encoding: Encoding; rows: Row[]; title: string; altText: string;
}) {
  const theme = useChartTheme();
  const reduced = useReducedMotion();
  const descId = useId();
  const info = CHART_TYPES[chartType];
  const animate = !reduced;

  let body: ReactNode;
  let note: string | null = null;

  if (chartType === "kpi_card") {
    body = <Kpi rows={rows} enc={encoding} />;
    if (rows.length > 1) note = `The query returned ${rows.length} rows; the card shows the first.`;
  } else if (!info?.drawn || chartType === "table") {
    body = <DataTable rows={rows} label={`${title}: data`} />;
    if (chartType !== "table") note = `The console shows ${chartLabel(chartType).toLowerCase()} panels as a table.`;
  } else {
    const axis = { stroke: theme.line, tick: { fill: theme.ink3, fontSize: 12 }, tickLine: false } as const;
    let chart: ReactNode;
    if (chartType === "pie" || chartType === "donut") {
      const { data, skipped } = slices(rows, encoding, theme);
      if (skipped) note = `${skipped} row${skipped > 1 ? "s" : ""} with no positive value left out.`;
      chart = (
        <PieChart>
          <Pie data={data} dataKey="value" nameKey="name" innerRadius={chartType === "donut" ? "55%" : 0} outerRadius="80%" stroke={theme.bg} strokeWidth={2} isAnimationActive={animate} />
          <Tooltip contentStyle={tooltipStyle} formatter={(v) => formatValue(v)} />
          {data.length > 1 && <Legend formatter={legendText} iconType="circle" />}
        </PieChart>
      );
    } else if (chartType === "scatter") {
      const p = points(rows, encoding);
      if (p.dropped) note = `${p.dropped} more series are in the data table.`;
      chart = (
        <ScatterChart margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
          <CartesianGrid stroke={theme.line} vertical={false} />
          <XAxis dataKey="x" type={p.xNumeric ? "number" : "category"} name={columnsOf(encoding, "x")[0]} tickFormatter={formatTick} {...axis} allowDuplicatedCategory={false} />
          <YAxis dataKey="y" type="number" name={columnsOf(encoding, "y")[0]} tickFormatter={formatTick} {...axis} axisLine={false} width={52} />
          {p.size && <ZAxis dataKey="z" type="number" range={[48, 400]} name={p.size} />}
          <Tooltip contentStyle={tooltipStyle} formatter={(v) => formatValue(v)} cursor={{ stroke: theme.ink3, strokeDasharray: "3 3" }} />
          {p.groups.map((g, i) => <Scatter key={g.name} name={g.name} data={g.pts} fill={theme.series[i]} isAnimationActive={animate} />)}
          {p.groups.length > 1 && <Legend formatter={legendText} iconType="circle" />}
        </ScatterChart>
      );
    } else {
      const { data, series, dropped } = cartesian(rows, encoding);
      if (dropped) note = `Showing the ${series.length} largest series; ${dropped} more are in the data table.`;
      const common = (
        <>
          <CartesianGrid stroke={theme.line} vertical={false} />
          <XAxis dataKey="__x" tickFormatter={formatTick} minTickGap={16} {...axis} />
          <YAxis tickFormatter={formatTick} {...axis} axisLine={false} width={52} />
          <Tooltip contentStyle={tooltipStyle} labelFormatter={(l) => formatValue(l)} formatter={(v) => formatValue(v)} cursor={chartType === "bar" ? { fill: theme.line, opacity: 0.4 } : { stroke: theme.ink3 }} />
          {series.length > 1 && <Legend formatter={legendText} />}
        </>
      );
      const margin = { top: 8, right: 8, bottom: 0, left: 0 };
      if (chartType === "bar") {
        chart = (
          <BarChart data={data} margin={margin}>
            {common}
            {series.map((s, i) => <Bar key={s.key} dataKey={s.key} name={s.name} fill={theme.series[i]} radius={[4, 4, 0, 0]} maxBarSize={48} isAnimationActive={animate} />)}
          </BarChart>
        );
      } else if (chartType === "area") {
        chart = (
          <AreaChart data={data} margin={margin}>
            {common}
            {series.map((s, i) => <Area key={s.key} type="monotone" dataKey={s.key} name={s.name} stroke={theme.series[i]} strokeWidth={2} fill={theme.series[i]} fillOpacity={0.12} connectNulls isAnimationActive={animate} />)}
          </AreaChart>
        );
      } else {
        chart = (
          <LineChart data={data} margin={margin}>
            {common}
            {series.map((s, i) => (
              <Line key={s.key} type="monotone" dataKey={s.key} name={s.name} stroke={theme.series[i]} strokeWidth={2}
                dot={data.length <= 24 ? { r: 3, fill: theme.series[i], stroke: theme.bg, strokeWidth: 1 } : false}
                activeDot={{ r: 5, stroke: theme.bg, strokeWidth: 2 }} connectNulls isAnimationActive={animate} />
            ))}
          </LineChart>
        );
      }
    }
    body = <div className="chart-frame"><ResponsiveContainer width="100%" height="100%">{chart}</ResponsiveContainer></div>;
  }

  return (
    <div className="chart" role="figure" aria-label={title} aria-describedby={descId}>
      <span id={descId} className="visually-hidden">{altText}</span>
      {body}
      {note && <p className="meta" style={{ marginTop: 8 }}>{note}</p>}
    </div>
  );
}
