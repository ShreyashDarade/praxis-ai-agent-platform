import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Brain, Check, CircleDashed, Hand } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Link } from "react-router";
import { ApiError, errorMessage } from "@/api/client";
import { forgetMemory, listMemory, memoryHistory } from "@/api/endpoints";
import type { Json, Memory as MemoryRow } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { useToast } from "@/components/toast";
import {
  Button, CodeView, Dialog, Empty, ErrorNotice, Notice, PageHeader, SelectField, Skeleton, TextField, Time,
} from "@/components/ui";
import "@/styles/pages/memory.css";

// praxis/memory/memory_types.py MemoryKind
const KINDS: { value: string; label: string; help: string }[] = [
  { value: "episodic", label: "Episodic", help: "What happened the last times an intent ran." },
  { value: "preference", label: "Preference", help: "How a user likes things done." },
  { value: "workspace", label: "Workspace", help: "Facts about one workspace or project." },
  { value: "team", label: "Team", help: "Shared across the tenant." },
  { value: "agent", label: "Agent", help: "Notes one specialist keeps for itself." },
  { value: "procedural", label: "Procedural", help: "How a kind of task is done." },
  { value: "semantic", label: "Semantic", help: "Kept in the file index (Knowledge), so normally empty here." },
];
const KIND_LABEL = Object.fromEntries(KINDS.map((k) => [k.value, k.label]));

const SOURCE_LABEL: Record<string, string> = {
  user_stated: "Stated by a user",
  operator_configured: "Set by an operator",
  observed: "Observed by Praxis",
  agent_inferred: "Inferred by an agent",
};

interface Filters { kind: string; key: string; limit: number; trusted_only: boolean }
const DEFAULTS: Filters = { kind: "", key: "", limit: 50, trusted_only: false };

const str = (v: Json | undefined) => (typeof v === "string" ? v : null);
const num = (v: Json | undefined) => (typeof v === "number" ? v : null);

function scopeLabel(m: MemoryRow) {
  const scope = m.scope && typeof m.scope === "object" && !Array.isArray(m.scope) ? m.scope : null;
  if (scope?.agent_name) return `Agent: ${String(scope.agent_name)}`;
  if (scope?.workspace_id) return "Workspace";
  if (scope?.user_id) return "Yours";
  return "Shared in tenant";
}

function Primitive({ name, value }: { name?: string; value: Json }) {
  if (value === null) return <span className="muted">—</span>;
  if (name === "task_id" && typeof value === "string") return <Link to={`/tasks/${value}`} className="mono">{value.slice(0, 8)}</Link>;
  if (typeof value === "boolean") return <>{value ? "yes" : "no"}</>;
  return <>{String(value)}</>;
}

/** A memory's value, readable: text as text, a flat object as a list of fields, anything deeper as JSON. */
function ValueView({ value }: { value: Json | undefined }) {
  if (value === undefined || value === null) return <span className="muted">No value</span>;
  if (typeof value !== "object") return <span className="mem-text"><Primitive value={value} /></span>;
  if (Array.isArray(value)) {
    if (value.every((v) => v === null || typeof v !== "object")) return <span className="mem-text">{value.map(String).join(", ") || "Empty list"}</span>;
    return <CodeView value={value} maxHeight={200} />;
  }
  const entries = Object.entries(value);
  if (!entries.length) return <span className="muted">Empty</span>;
  return (
    <dl className="mem-fields">
      {entries.map(([k, v]) => (
        <div key={k}>
          <dt>{k.replace(/_/g, " ")}</dt>
          <dd>{v !== null && typeof v === "object" ? <code className="mem-json">{JSON.stringify(v)}</code> : <Primitive name={k} value={v} />}</dd>
        </div>
      ))}
    </dl>
  );
}

function TrustBadge({ m }: { m: MemoryRow }) {
  const confidence = num(m.confidence);
  const source = str(m.source);
  return (
    <div className="stack" style={{ gap: 4 }}>
      {m.trusted
        ? <span className="badge ok"><Check aria-hidden />Trusted</span>
        : <span className="badge warn"><Hand aria-hidden />Unverified</span>}
      <span className="meta">
        {source ? SOURCE_LABEL[source] ?? source.replace(/_/g, " ") : "Unknown source"}
        {confidence !== null && ` · ${Math.round(confidence * 100)}% confidence`}
      </span>
    </div>
  );
}

function HistoryDialog({ target, onClose }: { target: MemoryRow; onClose: () => void }) {
  const q = useQuery({ queryKey: ["memory-history", target.kind, target.key], queryFn: () => memoryHistory(target.kind, target.key) });
  return (
    <Dialog open onClose={onClose} title="Memory history" footer={<Button onClick={onClose}>Close history</Button>}>
      <p className="small"><span className="badge">{KIND_LABEL[target.kind] ?? target.kind}</span> <span className="mem-key">{target.key}</span></p>
      {q.isPending ? <Skeleton lines={4} /> : q.isError ? <ErrorNotice error={q.error} title="Could not load the history" onRetry={() => q.refetch()} /> : q.data.versions.length === 0 ? (
        <p className="muted small">No versions are on record. It may have been forgotten since this list loaded.</p>
      ) : (
        <>
          <p className="meta">Newest first. A correction supersedes the earlier version rather than deleting it, so every belief stays on record until the memory is forgotten.</p>
          <ol className="timeline" aria-label="Versions">
            {q.data.versions.map((v, i) => {
              const current = !v.superseded_by;
              const expires = str(v.expires_at);
              return (
                <li key={str(v.entry_id) ?? i}>
                  <span className={`mark ${current ? "ok" : ""}`}>{current ? <Check aria-hidden /> : <CircleDashed aria-hidden />}</span>
                  <div className="body">
                    <div className="row" style={{ gap: 8 }}>
                      <strong className="small">Version {q.data.versions.length - i}</strong>
                      <span className={`badge ${current ? "ok" : ""}`}>{current ? "Current" : "Superseded"}</span>
                      <span className="meta"><Time iso={str(v.created_at)} /></span>
                    </div>
                    <ValueView value={v.value} />
                    <span className="meta">
                      {SOURCE_LABEL[str(v.source) ?? ""] ?? str(v.source) ?? "Unknown source"}
                      {num(v.confidence) !== null && ` · ${Math.round(num(v.confidence)! * 100)}% confidence`}
                      {v.trusted ? " · trusted" : " · unverified"}
                      {expires && <> · expires <Time iso={expires} /></>}
                    </span>
                  </div>
                </li>
              );
            })}
          </ol>
        </>
      )}
    </Dialog>
  );
}

function ForgetDialog({ target, onClose }: { target: MemoryRow; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [error, setError] = useState<string | null>(null);
  const forget = useMutation({
    mutationFn: () => forgetMemory(target.kind, target.key),
    onSuccess: (r) => {
      const n = typeof r.versions_removed === "number" ? r.versions_removed : null;
      toast({ tone: "ok", title: "Memory forgotten", detail: n !== null ? `${n} version${n === 1 ? "" : "s"} deleted.` : undefined });
      qc.invalidateQueries({ queryKey: ["memory"] });
      qc.removeQueries({ queryKey: ["memory-history", target.kind, target.key] });
      onClose();
    },
    onError: (err) => {
      if (err instanceof ApiError && err.status === 404) {
        toast({ tone: "ok", title: "Already gone", detail: "This memory no longer exists in your scope." });
        qc.invalidateQueries({ queryKey: ["memory"] });
        onClose();
        return;
      }
      setError(errorMessage(err));
    },
  });
  return (
    <Dialog
      open
      onClose={onClose}
      title="Forget this memory?"
      footer={
        <>
          <Button variant="quiet" onClick={onClose}>Keep memory</Button>
          <Button variant="danger" busy={forget.isPending} onClick={() => { setError(null); forget.mutate(); }}>Forget memory</Button>
        </>
      }
    >
      <p className="small"><span className="badge">{KIND_LABEL[target.kind] ?? target.kind}</span> <span className="mem-key">{target.key}</span></p>
      <p className="small">This deletes every version of the memory, including its history. It cannot be undone. Praxis stops using it in future plans.</p>
      {error && <Notice tone="bad" title="Could not forget it">{error}</Notice>}
    </Dialog>
  );
}

export default function Memory() {
  const { can } = useAuth();
  const canForget = can("task:create");
  const [draft, setDraft] = useState<{ kind: string; key: string; limit: string; trusted_only: boolean }>({ ...DEFAULTS, limit: String(DEFAULTS.limit) });
  const [applied, setApplied] = useState<Filters>(DEFAULTS);
  const [limitError, setLimitError] = useState<string | null>(null);
  const [history, setHistory] = useState<MemoryRow | null>(null);
  const [forgetting, setForgetting] = useState<MemoryRow | null>(null);

  const q = useQuery({
    queryKey: ["memory", applied],
    queryFn: () => listMemory({
      kind: applied.kind || undefined,
      key: applied.key || undefined,
      limit: applied.limit,
      trusted_only: applied.trusted_only || undefined,
    }),
    staleTime: 60_000,
  });

  function apply(e: FormEvent) {
    e.preventDefault();
    const limit = Number(draft.limit);
    if (!Number.isInteger(limit) || limit < 1 || limit > 200) { setLimitError("Enter a whole number from 1 to 200."); return; }
    setLimitError(null);
    setApplied({ kind: draft.kind, key: draft.key.trim(), limit, trusted_only: draft.trusted_only });
  }
  function reset() {
    setDraft({ ...DEFAULTS, limit: String(DEFAULTS.limit) });
    setLimitError(null);
    setApplied(DEFAULTS);
  }

  const filtered = applied.kind !== "" || applied.key !== "" || applied.trusted_only;
  const kindHelp = KINDS.find((k) => k.value === draft.kind)?.help;

  return (
    <>
      <PageHeader
        eyebrow="Know"
        title="Memory"
        lead="What Praxis remembers between tasks: past runs of an intent, stated preferences and workspace facts. Planners read these before planning, so a wrong one is worth finding and forgetting."
      />
      <div className="stack-lg">
        <form className="card form" onSubmit={apply} noValidate aria-label="Filter memories">
          <div className="form-row">
            <SelectField
              label="Kind"
              value={draft.kind}
              onChange={(e) => setDraft({ ...draft, kind: e.target.value })}
              options={[{ value: "", label: "All kinds" }, ...KINDS.map(({ value, label }) => ({ value, label }))]}
              hint={kindHelp ?? "Every kind you can see."}
            />
            <TextField label="Exact key (optional)" value={draft.key} onChange={(e) => setDraft({ ...draft, key: e.target.value })} placeholder="e.g. report_currency" hint="Matches the whole key, not part of it." />
            <TextField label="Show at most" type="number" inputMode="numeric" min={1} max={200} value={draft.limit} onChange={(e) => setDraft({ ...draft, limit: e.target.value })} error={limitError} hint="1 to 200, newest first." />
          </div>
          <label className="check">
            <input type="checkbox" checked={draft.trusted_only} onChange={(e) => setDraft({ ...draft, trusted_only: e.target.checked })} />
            Trusted only: hide anything an agent inferred that nobody verified
          </label>
          <div className="form-actions">
            <Button type="submit" variant="primary">Show memories</Button>
            {filtered && <Button variant="quiet" onClick={reset}>Clear filters</Button>}
          </div>
        </form>

        {!canForget && <Notice tone="warn">Your role can read memories but not forget them; that needs the task:create permission.</Notice>}

        {q.isPending ? <Skeleton lines={6} /> : q.isError ? <ErrorNotice error={q.error} title="Could not load memories" onRetry={() => q.refetch()} /> : q.data.memories.length === 0 ? (
          filtered ? (
            <Empty icon={<Brain aria-hidden />} title="No memories match these filters" action={<Button onClick={reset}>Clear filters</Button>}>
              {applied.key ? "The key must match exactly, including case and any prefix such as episode:." : "Try another kind, or include unverified memories."}
            </Empty>
          ) : (
            <Empty icon={<Brain aria-hidden />} title="Nothing remembered yet">
              Praxis records an episode each time a task finishes, and keeps preferences and workspace facts when someone states them. They appear here once there are any.
            </Empty>
          )
        ) : (
          <div className="stack" style={{ gap: 8 }}>
            <p className="meta" aria-live="polite">{q.data.count} memor{q.data.count === 1 ? "y" : "ies"}{q.data.count >= applied.limit ? ` (the newest ${applied.limit}; raise "Show at most" to see more)` : ""}.</p>
            <div className="table-wrap">
              <table className="table mem-table">
                <thead>
                  <tr>
                    <th scope="col">Memory</th>
                    <th scope="col">Value</th>
                    <th scope="col">Trust</th>
                    <th scope="col">Recorded</th>
                    <th scope="col"><span className="visually-hidden">Actions</span></th>
                  </tr>
                </thead>
                <tbody>
                  {q.data.memories.map((m, i) => (
                    <tr key={str(m.entry_id) ?? `${m.kind}:${m.key}:${i}`}>
                      <td className="mem-key-cell">
                        <div className="stack" style={{ gap: 4 }}>
                          <span className="mem-key">{m.key}</span>
                          <span className="row" style={{ gap: 6 }}>
                            <span className="badge">{KIND_LABEL[m.kind] ?? m.kind}</span>
                            <span className="meta">{scopeLabel(m)}</span>
                          </span>
                        </div>
                      </td>
                      <td className="mem-value-cell"><ValueView value={m.value} /></td>
                      <td><TrustBadge m={m} /></td>
                      <td className="small muted"><Time iso={str(m.created_at)} /></td>
                      <td>
                        <div className="row" style={{ gap: 4, flexWrap: "nowrap", justifyContent: "flex-end" }}>
                          <Button size="sm" onClick={() => setHistory(m)} aria-label={`View history of ${m.key}`}>View history</Button>
                          {canForget && <Button size="sm" variant="danger" onClick={() => setForgetting(m)} aria-label={`Forget ${m.key}`}>Forget memory</Button>}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>
      {history && <HistoryDialog target={history} onClose={() => setHistory(null)} />}
      {forgetting && <ForgetDialog target={forgetting} onClose={() => setForgetting(null)} />}
    </>
  );
}
