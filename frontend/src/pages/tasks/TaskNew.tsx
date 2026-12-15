import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { useNavigate, useSearchParams } from "react-router";
import { errorMessage } from "@/api/client";
import { createIntent } from "@/api/endpoints";
import type { ExecutionMode } from "@/api/types";
import { Button, Card, PageHeader, Segmented, TextArea, TextField } from "@/components/ui";

export const MODES: { value: ExecutionMode; label: string; help: string }[] = [
  { value: "plan_only", label: "Plan only", help: "Produces the plan and stops. Nothing runs." },
  { value: "read_only", label: "Read only", help: "Real reads; any step that would change something is refused." },
  { value: "dry_run", label: "Dry run", help: "Reads for real and simulates every change." },
  { value: "execute", label: "Execute", help: "Runs the plan. Every change waits for your approval first." },
];

export default function TaskNew() {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [params] = useSearchParams();
  const [text, setText] = useState(params.get("intent") ?? "");
  const [mode, setMode] = useState<ExecutionMode>("plan_only");
  const [connector, setConnector] = useState("");
  const [error, setError] = useState<string | null>(null);

  const create = useMutation({
    mutationFn: () => createIntent({ text: text.trim(), mode, connector: connector.trim() || null }),
    onSuccess: ({ task_id }) => {
      qc.invalidateQueries({ queryKey: ["tasks"] });
      navigate(`/tasks/${task_id}`);
    },
    onError: (err) => setError(errorMessage(err)),
  });

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!text.trim()) { setError("Describe what you want done."); return; }
    setError(null);
    create.mutate();
  }

  const help = MODES.find((m) => m.value === mode)?.help;
  return (
    <>
      <PageHeader eyebrow="Run · Tasks" title="New" accent="task" lead="Say what you need. Praxis turns it into a checked plan, runs what it may, and stops to ask before any change." />
      <Card>
        <form className="form" onSubmit={submit} noValidate>
          <TextArea
            label="What should Praxis do?"
            value={text}
            onChange={(e) => setText(e.target.value)}
            error={error}
            placeholder="e.g. Which services had the most failed health checks yesterday, and what changed before them?"
            rows={5}
            autoFocus
          />
          <Segmented label="How far may it go" value={mode} options={MODES.map(({ value, label }) => ({ value, label }))} onChange={setMode} />
          <p className="meta" aria-live="polite">{help}</p>
          <TextField label="Connector (optional)" value={connector} onChange={(e) => setConnector(e.target.value)} hint="Limit the task to one configured connector, e.g. postgres." />
          <div className="form-actions">
            <Button type="submit" variant="primary" busy={create.isPending}>Run task</Button>
            <Button variant="quiet" onClick={() => navigate(-1)}>Cancel</Button>
          </div>
        </form>
      </Card>
    </>
  );
}
