// Renders one plan step's output in the most readable form its shape allows:
// search hits as linked sources, page text as text, rows as a table, and raw
// JSON only for anything else.
import { ExternalLink } from "lucide-react";
import type { Json } from "@/api/types";
import { CodeView } from "@/components/ui";

type Hit = { title?: string; url?: string; content?: string };

function isHitList(v: unknown): v is Hit[] {
  return Array.isArray(v) && v.length > 0 && v.every((h) => h && typeof h === "object" && typeof (h as Hit).url === "string");
}
function isRows(v: unknown): v is Record<string, Json>[] {
  return Array.isArray(v) && v.length > 0 && v.every((r) => r && typeof r === "object" && !Array.isArray(r));
}
function host(url: string): string {
  try { return new URL(url).host.replace(/^www\./, ""); } catch { return url; }
}

export function Sources({ hits }: { hits: Hit[] }) {
  return (
    <ol className="sources">
      {hits.map((h, i) => (
        <li key={`${h.url}-${i}`}>
          <a href={h.url} target="_blank" rel="noreferrer noopener" className="source-title">
            {h.title || h.url} <ExternalLink size={13} aria-label="opens in a new tab" />
          </a>
          <span className="meta">{host(h.url ?? "")}</span>
          {h.content && <p className="small source-snippet">{h.content.replace(/\s+/g, " ").slice(0, 280)}</p>}
        </li>
      ))}
    </ol>
  );
}

function Rows({ rows }: { rows: Record<string, Json>[] }) {
  const cols = Object.keys(rows[0]).slice(0, 8);
  return (
    <div className="table-wrap">
      <table className="table">
        <thead><tr>{cols.map((c) => <th key={c} scope="col">{c}</th>)}</tr></thead>
        <tbody>
          {rows.slice(0, 50).map((r, i) => (
            <tr key={i}>{cols.map((c) => <td key={c} className="small">{typeof r[c] === "object" ? JSON.stringify(r[c]) : String(r[c] ?? "")}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function StepOutput({ output }: { output: Json }) {
  if (output === null || output === undefined) return <p className="meta">No output.</p>;
  if (typeof output === "string") return <p className="small" style={{ whiteSpace: "pre-wrap" }}>{output}</p>;
  if (typeof output === "object" && !Array.isArray(output)) {
    const o = output as Record<string, Json>;
    if (isHitList(o.results)) return <Sources hits={o.results} />;
    if (typeof o.content === "string") return <p className="small" style={{ whiteSpace: "pre-wrap" }}>{o.content}</p>;
    if (isRows(o.rows)) return <Rows rows={o.rows} />;
  }
  if (isHitList(output)) return <Sources hits={output} />;
  if (isRows(output)) return <Rows rows={output} />;
  return <CodeView value={output} maxHeight={320} />;
}
