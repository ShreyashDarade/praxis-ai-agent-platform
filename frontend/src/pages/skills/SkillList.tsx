import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Boxes, Plus, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { ApiError, errorMessage } from "@/api/client";
import { approveSkill, listSkills } from "@/api/endpoints";
import type { Skill } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { useToast } from "@/components/toast";
import {
  Button, CopyButton, Dialog, Empty, ErrorNotice, Notice, PageHeader, Segmented, Skeleton, StatusBadge, Time,
} from "@/components/ui";
import "@/styles/pages/skills.css";

const STATUS_LABEL: Record<string, string> = {
  pending_approval: "Awaiting approval",
  active: "Active",
  deprecated: "Deprecated",
  revoked: "Revoked",
};
const FILTERS = [
  { value: "", label: "All" },
  { value: "pending_approval", label: "Awaiting approval" },
  { value: "active", label: "Active" },
] as const;
type Filter = (typeof FILTERS)[number]["value"];

function RiskBadge({ risk }: { risk: string }) {
  return risk === "mutating"
    ? <span className="badge warn">Mutating</span>
    : <span className="badge">{risk === "read_only" ? "Read only" : risk.replace(/_/g, " ")}</span>;
}

function kindLabel(s: Skill) {
  return s.synthesized ? "Generated code" : "Procedure (SKILL.md)";
}

function Fields({ title, fields }: { title: string; fields: Record<string, string> }) {
  const entries = Object.entries(fields ?? {});
  return (
    <div className="stack" style={{ gap: 6 }}>
      <h3 className="skill-h">{title}</h3>
      {entries.length === 0 ? <p className="muted small">None declared.</p> : (
        <dl className="skill-fields">
          {entries.map(([k, v]) => (
            <div key={k}><dt className="mono">{k}</dt><dd className="small">{String(v)}</dd></div>
          ))}
        </dl>
      )}
    </div>
  );
}

function HashBlock({ hash }: { hash: string | null }) {
  if (!hash) return <p className="muted small">No code hash recorded for this version.</p>;
  return (
    <div className="skill-hash">
      <code>{hash}</code>
      <CopyButton text={hash} label="Copy code hash" />
    </div>
  );
}

function DetailDialog({ skill, onClose, onApprove }: { skill: Skill; onClose: () => void; onApprove?: () => void }) {
  return (
    <Dialog
      open
      onClose={onClose}
      title={`${skill.name} · v${skill.version}`}
      footer={
        <>
          <Button variant="quiet" onClick={onClose}>Close details</Button>
          {onApprove && <Button variant="primary" icon={<ShieldCheck size={16} aria-hidden />} onClick={onApprove}>Review and approve</Button>}
        </>
      }
    >
      <div className="row" style={{ gap: 8 }}>
        <StatusBadge status={skill.status} label={STATUS_LABEL[skill.status]} />
        <RiskBadge risk={skill.risk} />
        <span className="badge">{kindLabel(skill)}</span>
        {typeof skill.created_at === "string" && <span className="meta">Added <Time iso={skill.created_at} /></span>}
      </div>
      <p className="small" style={{ whiteSpace: "pre-wrap" }}>{skill.description || <span className="muted">No description.</span>}</p>
      <div className="stack" style={{ gap: 6 }}>
        <h3 className="skill-h">Tools it calls</h3>
        {skill.tools.length ? <div className="row" style={{ gap: 6 }}>{skill.tools.map((t) => <span key={t} className="chip">{t}</span>)}</div> : <p className="muted small">None.</p>}
      </div>
      <Fields title="Inputs" fields={skill.inputs} />
      <Fields title="Outputs" fields={skill.outputs} />
      <div className="stack" style={{ gap: 6 }}>
        <h3 className="skill-h">Code hash</h3>
        <HashBlock hash={skill.code_hash} />
      </div>
    </Dialog>
  );
}

function approveError(err: unknown): { title: string; detail: string } {
  if (err instanceof ApiError) {
    if (err.status === 404) return { title: "This version no longer exists", detail: `${err.detail}. Refresh the list and review what is there now.` };
    if (err.status === 409 && /hash/i.test(err.detail)) {
      return { title: "The skill changed after it was reviewed", detail: `${err.detail}. Nothing was approved. Open the current version and review it again.` };
    }
    if (err.status === 409) return { title: "It is no longer awaiting approval", detail: `${err.detail}. Someone may have approved or revoked it already.` };
  }
  return { title: "Could not approve", detail: errorMessage(err) };
}

function ApproveDialog({ skill, onClose }: { skill: Skill; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [error, setError] = useState<{ title: string; detail: string } | null>(null);
  const approve = useMutation({
    mutationFn: () => approveSkill(skill.name, skill.version, skill.code_hash),
    onSuccess: (r) => {
      toast({ tone: "ok", title: `Approved ${r.name} v${r.version}`, detail: r.active ? "It is callable now." : `Status: ${STATUS_LABEL[r.status] ?? r.status}.` });
      qc.invalidateQueries({ queryKey: ["skills"] });
      onClose();
    },
    onError: (err) => {
      setError(approveError(err));
      if (err instanceof ApiError && (err.status === 404 || err.status === 409)) qc.invalidateQueries({ queryKey: ["skills"] });
    },
  });
  return (
    <Dialog
      open
      onClose={onClose}
      title={`Approve ${skill.name}?`}
      footer={
        <>
          <Button variant="quiet" onClick={onClose}>Cancel</Button>
          <Button variant="primary" busy={approve.isPending} onClick={() => { setError(null); approve.mutate(); }}>Approve version {skill.version}</Button>
        </>
      }
    >
      <p className="small">
        Approving publishes version {skill.version}, so plans can call it. The approval carries this code hash and is bound to exactly that content:
        if the stored skill differs from what you reviewed, the server refuses.
      </p>
      <dl className="skill-fields">
        <div><dt>Skill</dt><dd className="mono small">{skill.name}</dd></div>
        <div><dt>Version</dt><dd className="small">{skill.version}</dd></div>
        <div><dt>Risk</dt><dd><RiskBadge risk={skill.risk} /></dd></div>
      </dl>
      <HashBlock hash={skill.code_hash} />
      {!skill.code_hash && <Notice tone="warn">Without a code hash the approval cannot be bound to specific content.</Notice>}
      {skill.risk === "mutating" && <Notice tone="warn" title="This skill changes things">Each step that changes something still stops for a person's approval when a task runs it.</Notice>}
      {error && <Notice tone="bad" title={error.title}>{error.detail}</Notice>}
    </Dialog>
  );
}

export default function SkillList() {
  const { can } = useAuth();
  const canApprove = can("skill:approve");
  const [filter, setFilter] = useState<Filter>("");
  const [viewing, setViewing] = useState<Skill | null>(null);
  const [approving, setApproving] = useState<Skill | null>(null);
  const q = useQuery({ queryKey: ["skills"], queryFn: listSkills, staleTime: 60_000 });

  const all = q.data?.skills ?? [];
  const rows = filter ? all.filter((s) => s.status === filter) : all;
  const pending = all.filter((s) => s.status === "pending_approval").length;
  const addLink = can("skill:synthesize") && <Link className="btn btn-primary" to="/skills/new"><Plus size={16} aria-hidden />Add skill</Link>;

  return (
    <>
      <PageHeader
        eyebrow="Build"
        title="Skills"
        lead="Capabilities plans can call. New ones, whether written as SKILL.md or generated by Praxis, wait here until someone with approval rights publishes them."
        actions={addLink}
      />
      <div className="stack-lg">
        {pending > 0 && !canApprove && <Notice tone="warn">{pending} skill version{pending === 1 ? " is" : "s are"} awaiting approval. Your role cannot approve skills; ask an admin.</Notice>}
        <Segmented label="Show" value={filter} options={[...FILTERS]} onChange={setFilter} />
        {q.isPending ? <Skeleton lines={6} /> : q.isError ? <ErrorNotice error={q.error} title="Could not load skills" onRetry={() => q.refetch()} /> : rows.length === 0 ? (
          <Empty icon={<Boxes aria-hidden />} title={filter ? "No skills with this status" : "No skills in the catalogue yet"} action={!filter ? addLink || undefined : undefined}>
            {filter ? "Try another filter." : "Add one as a SKILL.md that composes existing tools, or ask a task for a capability Praxis does not have yet."}
          </Empty>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th scope="col">Skill</th>
                  <th scope="col" className="num">Version</th>
                  <th scope="col">Status</th>
                  <th scope="col">Risk</th>
                  <th scope="col">Kind</th>
                  <th scope="col">Tools</th>
                  <th scope="col"><span className="visually-hidden">Actions</span></th>
                </tr>
              </thead>
              <tbody>
                {rows.map((s) => (
                  <tr key={s.id}>
                    <td style={{ maxWidth: 360 }}>
                      <span className="mono" style={{ fontWeight: 500 }}>{s.name}</span>
                      {s.description && <span className="meta truncate" style={{ display: "block" }} title={s.description}>{s.description}</span>}
                    </td>
                    <td className="num small">{s.version}</td>
                    <td><StatusBadge status={s.status} label={STATUS_LABEL[s.status]} /></td>
                    <td><RiskBadge risk={s.risk} /></td>
                    <td className="small muted">{s.synthesized ? "Generated" : "Procedure"}</td>
                    <td>
                      <div className="row" style={{ gap: 4 }}>
                        {s.tools.slice(0, 3).map((t) => <span key={t} className="chip">{t}</span>)}
                        {s.tools.length > 3 && <span className="meta">+{s.tools.length - 3} more</span>}
                        {s.tools.length === 0 && <span className="muted small">—</span>}
                      </div>
                    </td>
                    <td>
                      <div className="row" style={{ gap: 4, flexWrap: "nowrap", justifyContent: "flex-end" }}>
                        <Button size="sm" variant="quiet" onClick={() => setViewing(s)} aria-label={`View details of ${s.name} version ${s.version}`}>View details</Button>
                        {canApprove && s.status === "pending_approval" && (
                          <Button size="sm" onClick={() => setApproving(s)} aria-label={`Approve ${s.name} version ${s.version}`}>Approve skill</Button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
      {viewing && (
        <DetailDialog
          skill={viewing}
          onClose={() => setViewing(null)}
          onApprove={canApprove && viewing.status === "pending_approval" ? () => { const s = viewing; setViewing(null); setApproving(s); } : undefined}
        />
      )}
      {approving && <ApproveDialog skill={approving} onClose={() => setApproving(null)} />}
    </>
  );
}
