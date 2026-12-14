import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { Link, useNavigate } from "react-router";
import { ApiError, errorMessage } from "@/api/client";
import { createSkill } from "@/api/endpoints";
import { useAuth } from "@/auth/AuthContext";
import { useToast } from "@/components/toast";
import { Button, Card, Notice, PageHeader, TextArea } from "@/components/ui";
import "@/styles/pages/skills.css";

// Same shape as praxis/capabilities/procedures/spreadsheet-chart/SKILL.md:
// one read-only step over a tool that already exists. `args` are fixed,
// `from` reads the procedure's own inputs ("$.name") or an earlier step's output.
const TEMPLATE = `---
name: revenue_by_region
description: Totals the revenue column of an uploaded spreadsheet by region
version: 1.0.0
owner: analytics
risk: read_only
keywords: [revenue, region, spreadsheet]
dependencies: [query_table]
inputs:
  attachment_id: id of the uploaded CSV/XLSX, which has region and revenue columns
outputs:
  outputs: the per-step outputs, including the totals per region
steps:
  - name: totals
    tool: query_table
    args:
      sql: SELECT region, SUM(revenue) AS revenue FROM data GROUP BY region ORDER BY revenue DESC
    from:
      attachment_id: "$.attachment_id"
---

# Revenue by region

Use this when someone asks how revenue splits across regions in a
spreadsheet they uploaded. It runs one exact SQL query over the file
(the uploaded table is named \`data\`), so the totals are computed, not
read out of similar-looking text.
`;

const STATUS_LABEL: Record<string, string> = { pending_approval: "Awaiting approval", active: "Active" };

/** The server's reason, as it sent it. A procedure error arrives as {message, reason, skill}. */
function serverError(err: unknown): string {
  if (err instanceof ApiError && err.body && typeof err.body === "object" && "detail" in err.body) {
    const d = (err.body as { detail: unknown }).detail;
    if (d && typeof d === "object" && !Array.isArray(d) && "message" in d) {
      const { message, reason } = d as { message?: unknown; reason?: unknown };
      return reason ? `${String(message)}\n(reason: ${String(reason)})` : String(message);
    }
  }
  return errorMessage(err);
}

export default function SkillNew() {
  const { can } = useAuth();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const toast = useToast();
  const allowed = can("skill:synthesize");
  const [markdown, setMarkdown] = useState(TEMPLATE);
  const [error, setError] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);

  const create = useMutation({
    mutationFn: () => createSkill(markdown),
    onSuccess: (s) => {
      const status = STATUS_LABEL[s.status] ?? s.status.replace(/_/g, " ");
      toast({
        tone: "ok",
        title: `Added ${s.name} v${s.version}: ${status}`,
        detail: s.active ? "It is callable now." : "Plans cannot call it until someone with approval rights approves it.",
      });
      qc.invalidateQueries({ queryKey: ["skills"] });
      navigate("/skills");
    },
    onError: (err) => {
      setConflict(err instanceof ApiError && err.status === 409);
      setError(serverError(err));
    },
  });

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!markdown.trim()) { setError("Paste a SKILL.md document: frontmatter between --- lines, then the description."); return; }
    setError(null);
    setConflict(false);
    create.mutate();
  }

  return (
    <>
      <PageHeader
        eyebrow={<><Link to="/skills">Skills</Link> · Build</>}
        title="Add a"
        accent="skill"
        lead="Write a capability as a SKILL.md that composes tools Praxis already has. No code and no redeploy; it waits for approval before any plan can call it."
      />
      <div className="split">
        <Card>
          <form className="form" onSubmit={submit} noValidate>
            {!allowed && <Notice tone="warn" title="Your role cannot add skills">Adding a skill needs the skill:synthesize permission. You can still draft one here.</Notice>}
            <TextArea
              label="SKILL.md"
              code
              rows={30}
              value={markdown}
              onChange={(e) => { setMarkdown(e.target.value); if (error) setError(null); }}
              hint="Checked when you add it: the frontmatter must parse, every step must name an existing tool, and the declared risk must cover what the tools do."
            />
            {error && (
              <div className="notice bad" role="alert">
                <div className="notice-body">
                  <strong>{conflict ? "A skill with this name and version already exists" : "Praxis refused this skill"}</strong>
                  <pre className="skill-error">{error}</pre>
                  {conflict && <span className="small">Raise the version in the frontmatter, or pick another name.</span>}
                </div>
              </div>
            )}
            <div className="form-actions">
              <Button type="submit" variant="primary" busy={create.isPending} disabled={!allowed}>Add skill</Button>
              <Button variant="quiet" onClick={() => { setMarkdown(TEMPLATE); setError(null); }} disabled={markdown === TEMPLATE}>Restore template</Button>
              <Link className="btn btn-quiet" to="/skills">Cancel</Link>
            </div>
          </form>
        </Card>
        <Card title="Format">
          <dl className="skill-fields">
            <div><dt className="mono">name</dt><dd className="small">Unique id, in snake_case.</dd></div>
            <div><dt className="mono">description</dt><dd className="small">One sentence the planner reads to choose it.</dd></div>
            <div><dt className="mono">risk</dt><dd className="small"><span className="mono">read_only</span> or <span className="mono">mutating</span>. Understating it is refused.</dd></div>
            <div><dt className="mono">inputs</dt><dd className="small">Name to description; steps read them as <span className="mono">"$.name"</span>.</dd></div>
            <div><dt className="mono">outputs</dt><dd className="small">What a caller gets back.</dd></div>
            <div><dt className="mono">steps</dt><dd className="small">In order. Each names a <span className="mono">tool</span>, fixed <span className="mono">args</span>, and <span className="mono">from</span> to wire inputs or an earlier step's output (<span className="mono">query.rows</span>).</dd></div>
            <div><dt className="mono">keywords</dt><dd className="small">Optional routing hints.</dd></div>
          </dl>
          <p className="meta" style={{ marginTop: 16 }}>Below the closing <span className="mono">---</span>, explain in plain words when to use it. Reviewers approve the whole document.</p>
        </Card>
      </div>
    </>
  );
}
