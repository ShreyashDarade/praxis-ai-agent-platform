// Per-hunk review of a proposed file change: accept or reject each change, then
// send the file as you want it. The agent writes exactly that content.
import { structuredPatch } from "diff";
import { Check, Undo2 } from "lucide-react";
import { useMemo, useState } from "react";
import type { CodeProposal } from "@/api/types";

interface Hunk { oldStart: number; oldLines: number; newStart: number; newLines: number; lines: string[] }

/** The text after applying only the accepted hunks of before -> after. */
export function applyHunks(before: string, hunks: Hunk[], accepted: boolean[]): string {
  const eol = before.includes("\r\n") ? "\r\n" : "\n";
  const src = before.split(/\r?\n/);
  const out: string[] = [];
  let cursor = 0; // index into src
  hunks.forEach((h, i) => {
    const start = Math.max(h.oldStart - 1, 0);
    out.push(...src.slice(cursor, start));
    if (accepted[i]) {
      for (const line of h.lines) if (line[0] === "+" || line[0] === " ") out.push(line.slice(1));
    } else {
      for (const line of h.lines) if (line[0] === "-" || line[0] === " ") out.push(line.slice(1));
    }
    cursor = start + h.oldLines;
  });
  out.push(...src.slice(cursor));
  return out.join(eol);
}

export function useHunks(proposal: CodeProposal) {
  return useMemo(() => {
    const patch = structuredPatch(proposal.path, proposal.path, proposal.before, proposal.after, "", "", { context: 3 });
    // structuredPatch reports "\ No newline" markers as lines; keep only real ones.
    return patch.hunks.map((h) => ({ ...h, lines: h.lines.filter((l) => !l.startsWith("\\")) }));
  }, [proposal]);
}

export function HunkReview({ proposal, disabled, onSubmit }: {
  proposal: CodeProposal;
  disabled: boolean;
  onSubmit: (content: string | null, summary: string) => void; // null = accept everything as proposed
}) {
  const hunks = useHunks(proposal);
  const [accepted, setAccepted] = useState<boolean[]>(() => hunks.map(() => true));
  const kept = accepted.filter(Boolean).length;
  const toggle = (i: number) => setAccepted((a) => a.map((v, j) => (j === i ? !v : v)));
  const submit = () => {
    if (kept === hunks.length) onSubmit(null, "all changes");
    else onSubmit(applyHunks(proposal.before, hunks, accepted), `${kept} of ${hunks.length} changes`);
  };
  if (!hunks.length) return <p className="meta small">No textual change.</p>;
  return (
    <div className="hunk-review" aria-label={`Changes to ${proposal.path}`}>
      {hunks.map((h, i) => (
        <section key={i} className={`hunk ${accepted[i] ? "on" : "off"}`} aria-label={`Change ${i + 1} of ${hunks.length}`}>
          <header className="hunk-head">
            <span className="mono small">@@ {h.oldStart},{h.oldLines} → {h.newStart},{h.newLines}</span>
            <span className="spacer" />
            <button type="button" className="hunk-toggle" aria-pressed={accepted[i]} disabled={disabled} onClick={() => toggle(i)}>
              {accepted[i] ? <><Check size={13} aria-hidden /> Keep change</> : <><Undo2 size={13} aria-hidden /> Change rejected</>}
            </button>
          </header>
          <pre className="diff hunk-body" tabIndex={0}>
            {h.lines.map((line, j) => (
              <span key={j} className={line[0] === "+" ? "add" : line[0] === "-" ? "del" : "ctx"}>
                <span className="sign" aria-hidden>{line[0] === " " ? " " : line[0]}</span>
                {line.slice(1) || " "}
                {"\n"}
              </span>
            ))}
          </pre>
        </section>
      ))}
      <div className="hunk-actions">
        <span className="meta small">{kept} of {hunks.length} change{hunks.length === 1 ? "" : "s"} kept</span>
        <span className="spacer" />
        <button type="button" className="btn btn-sm btn-quiet" disabled={disabled} onClick={() => setAccepted(hunks.map(() => false))}>Reject all</button>
        <button type="button" className="btn btn-sm btn-quiet" disabled={disabled} onClick={() => setAccepted(hunks.map(() => true))}>Keep all</button>
        <button type="button" className="btn btn-sm btn-primary" disabled={disabled || kept === 0} onClick={submit}>
          {kept === hunks.length ? "Apply all changes" : `Apply ${kept} change${kept === 1 ? "" : "s"}`}
        </button>
      </div>
    </div>
  );
}

/** Plan review: comment on any paragraph, then approve or send the comments back. */
export function PlanReview({ plan, disabled, onApprove, onReject }: {
  plan: string; disabled: boolean; onApprove: () => void; onReject: (feedback: string) => void;
}) {
  const blocks = useMemo(() => plan.split(/\n{2,}/).filter((b) => b.trim()), [plan]);
  const [notes, setNotes] = useState<Record<number, string>>({});
  const [open, setOpen] = useState<number | null>(null);
  const count = Object.values(notes).filter((n) => n.trim()).length;
  const feedback = () => blocks
    .map((b, i) => (notes[i]?.trim() ? `On "${b.trim().slice(0, 80)}":\n${notes[i].trim()}` : ""))
    .filter(Boolean).join("\n\n");
  return (
    <div className="plan-review">
      {blocks.map((b, i) => (
        <div key={i} className={`plan-block${notes[i]?.trim() ? " noted" : ""}`}>
          <div className="plan-text">{b}</div>
          <button type="button" className="plan-note-btn" disabled={disabled} aria-expanded={open === i} onClick={() => setOpen(open === i ? null : i)}>
            {notes[i]?.trim() ? "Edit comment" : "Comment"}
          </button>
          {open === i && (
            <textarea className="input plan-note" aria-label="Comment on this part of the plan" autoFocus value={notes[i] ?? ""}
              onChange={(e) => setNotes((n) => ({ ...n, [i]: e.target.value }))} placeholder="What should change here?" rows={2} />
          )}
        </div>
      ))}
      <div className="hunk-actions">
        <span className="meta small">{count ? `${count} comment${count === 1 ? "" : "s"}` : "Comment on any part, or approve as is"}</span>
        <span className="spacer" />
        <button type="button" className="btn btn-sm btn-danger" disabled={disabled || !count} onClick={() => onReject(feedback())}>Send comments</button>
        <button type="button" className="btn btn-sm btn-primary" disabled={disabled} onClick={onApprove}>Approve plan</button>
      </div>
    </div>
  );
}
