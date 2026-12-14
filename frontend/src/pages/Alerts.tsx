import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Send } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Link } from "react-router";
import { sendAlert } from "@/api/endpoints";
import type { Json } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { Button, Card, CodeView, ErrorNotice, Notice, PageHeader, SelectField, Skeleton, StatusBadge, TextField } from "@/components/ui";
import { useTaskLive } from "@/lib/useTaskLive";

const SEVERITIES = [
  { value: "critical", label: "critical" },
  { value: "warning", label: "warning" },
  { value: "info", label: "info" },
];

function buildPayload(f: { alertname: string; service: string; severity: string; summary: string }): Record<string, Json> {
  const labels: Record<string, Json> = { alertname: f.alertname.trim() };
  if (f.service.trim()) labels.service = f.service.trim();
  if (f.severity) labels.severity = f.severity;
  return { alerts: [{ labels, annotations: { summary: f.summary.trim() } }] };
}

function FollowTask({ taskId }: { taskId: string }) {
  const { can } = useAuth();
  const allowed = can("task:read");
  const task = useTaskLive(allowed ? taskId : undefined);
  return (
    <Card title="The task it created" actions={<Link className="btn btn-secondary btn-sm" to={`/tasks/${taskId}`}>Open task <ArrowRight size={14} aria-hidden /></Link>}>
      <div className="stack">
        <div className="row">
          <span className="chip">{taskId.slice(0, 8)}</span>
          {allowed && task.data && <StatusBadge status={task.data.status} />}
          {allowed && task.data && <span className="meta">{task.transport === "live" ? "Updating live" : task.transport === "polling" ? "Checking every 2 s" : task.transport === "done" ? "Finished" : "Connecting"}</span>}
        </div>
        {!allowed ? (
          <p className="muted small">Your role cannot read tasks, so its progress is not shown here.</p>
        ) : task.isPending ? <Skeleton lines={2} /> : task.isError ? <ErrorNotice error={task.error} title="Could not load the task" onRetry={() => task.refetch()} /> : (
          <>
            {task.data.intent_text && <p className="small" style={{ overflowWrap: "anywhere" }}>{task.data.intent_text}</p>}
            {task.data.pending_input && <Notice tone="warn" title="The task is waiting for a person">Open it to approve the step or answer its question.</Notice>}
          </>
        )}
      </div>
    </Card>
  );
}

export default function Alerts() {
  const qc = useQueryClient();
  const url = `${location.origin}/webhook/alert`;
  const [form, setForm] = useState({ alertname: "HighErrorRate", service: "billing", severity: "critical", summary: "5xx responses above 5% for 10 minutes" });
  const [errors, setErrors] = useState<{ alertname?: string; summary?: string }>({});
  const payload = buildPayload(form);
  const set = (patch: Partial<typeof form>) => setForm((f) => ({ ...f, ...patch }));

  const send = useMutation({
    mutationFn: () => sendAlert(payload),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["tasks"] }),
  });

  function submit(e: FormEvent) {
    e.preventDefault();
    const found: typeof errors = {};
    if (!form.alertname.trim()) found.alertname = "Name the alert, e.g. HighErrorRate.";
    if (!form.summary.trim()) found.summary = "Write the summary Praxis will investigate.";
    setErrors(found);
    if (Object.keys(found).length) return;
    send.mutate();
  }

  const receiver = `receivers:\n  - name: praxis\n    webhook_configs:\n      - url: ${url}\n        send_resolved: false`;

  return (
    <>
      <PageHeader
        eyebrow="Govern"
        title="Alerts"
        lead="Alertmanager posts firing alerts to Praxis, and each alert becomes a task that investigates it."
      />
      <div className="split">
        <div className="stack-lg">
          <Card title="Send a test alert">
            <form className="form" onSubmit={submit} noValidate>
              <div className="form-row">
                <TextField label="Alert name" value={form.alertname} onChange={(e) => set({ alertname: e.target.value })} error={errors.alertname} hint="The alertname label." spellCheck={false} />
                <TextField label="Service (optional)" value={form.service} onChange={(e) => set({ service: e.target.value })} hint="The service label." spellCheck={false} />
                <SelectField label="Severity" value={form.severity} options={SEVERITIES} onChange={(e) => set({ severity: e.target.value })} hint="The severity label." />
              </div>
              <TextField label="Summary" value={form.summary} onChange={(e) => set({ summary: e.target.value })} error={errors.summary} hint="The summary annotation; it becomes part of the task's request." />
              <div className="stack" style={{ gap: 8 }}>
                <span className="field-label">Payload Praxis receives</span>
                <CodeView value={payload} maxHeight={260} />
                <p className="meta">Creates a task with the request: Investigate alert '{form.alertname.trim() || "unknown_alert"}': {form.summary.trim() || "no summary provided"}</p>
              </div>
              {send.isError && <ErrorNotice error={send.error} title="The alert was not accepted" />}
              <div className="form-actions">
                <Button type="submit" variant="primary" icon={<Send size={16} aria-hidden />} busy={send.isPending}>Send test alert</Button>
                <span className="meta">Starts a real task; planning it calls the model, which costs money.</span>
              </div>
            </form>
          </Card>
          {send.isSuccess && <FollowTask key={send.data.task_id} taskId={send.data.task_id} />}
        </div>
        <Card title="Connect Alertmanager">
          <div className="stack">
            <p className="small">Add a webhook receiver that posts to this URL:</p>
            <CodeView value={url} />
            <p className="small">
              Praxis reads the first alert in each post. Its <code>alertname</code> label and <code>summary</code> annotation
              (or <code>description</code>) become the task's request. Later alerts in the same batch are not turned into tasks.
            </p>
            <CodeView value={receiver} />
            <Notice tone="warn" title="Restrict who can reach this URL">
              The webhook does not take an API key; its tasks run as the system principal. Allow only Alertmanager to reach it at your ingress.
            </Notice>
          </div>
        </Card>
      </div>
    </>
  );
}
