// Chart types and their encoding roles, mirroring `_CHART_SPECS` in
// praxis/analytics/visualize.py. Kept apart from charts.tsx so the editor does
// not load recharts.

/** An encoding maps a role to one column, or (for multi roles) several. */
export type Encoding = Record<string, string | string[]>;

interface ChartTypeInfo { label: string; required: string[]; optional: string[]; multi?: string[]; drawn: boolean }

// Same roles as `_CHART_SPECS` in praxis/analytics/visualize.py. `drawn` marks the
// types the console draws as a chart; the rest are shown as a table.
export const CHART_TYPES: Record<string, ChartTypeInfo> = {
  kpi_card: { label: "KPI card", required: ["value"], optional: ["label", "delta"], drawn: true },
  table: { label: "Table", required: [], optional: [], drawn: true },
  line: { label: "Line", required: ["x", "y"], optional: ["color"], multi: ["y"], drawn: true },
  bar: { label: "Bar", required: ["x", "y"], optional: ["color"], multi: ["y"], drawn: true },
  area: { label: "Area", required: ["x", "y"], optional: ["color"], multi: ["y"], drawn: true },
  pie: { label: "Pie", required: ["names", "values"], optional: ["color"], drawn: true },
  donut: { label: "Donut", required: ["names", "values"], optional: ["color"], drawn: true },
  scatter: { label: "Scatter", required: ["x", "y"], optional: ["color", "size"], drawn: true },
  funnel: { label: "Funnel", required: ["x", "y"], optional: ["color"], drawn: false },
  cohort: { label: "Cohort", required: ["cohort", "period", "value"], optional: [], drawn: false },
  heatmap: { label: "Heatmap", required: ["x", "y", "z"], optional: [], drawn: false },
  map: { label: "Map", required: ["lat", "lon"], optional: ["size", "color"], drawn: false },
  waterfall: { label: "Waterfall", required: ["x", "y"], optional: ["measure"], drawn: false },
  box: { label: "Box", required: ["y"], optional: ["x", "color"], drawn: false },
  treemap: { label: "Treemap", required: ["names", "values"], optional: ["parents", "color"], drawn: false },
  sankey: { label: "Sankey", required: ["source", "target", "value"], optional: [], drawn: false },
};

export const ROLE_HINT: Record<string, string> = {
  value: "Column with the number to show",
  label: "Column with a caption for the number",
  delta: "Column with the change since the last period",
  x: "Column for the horizontal axis",
  y: "Column for the vertical axis",
  color: "Column that splits rows into series",
  names: "Column with the slice names",
  values: "Column with the slice sizes",
  size: "Column that sets the point size",
  cohort: "Column naming each cohort",
  period: "Column with the period since start",
  z: "Column with the cell value",
  lat: "Column with latitude",
  lon: "Column with longitude",
  measure: "Column marking relative or total steps",
  parents: "Column with each node's parent",
  source: "Column with the flow's source",
  target: "Column with the flow's target",
};

export const chartLabel = (t: string) => CHART_TYPES[t]?.label ?? t;
