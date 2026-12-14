import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { History, Pause, Pencil, Play, Trash2 } from "lucide-react";
import { type FormEvent, type ReactNode, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { errorMessage } from "@/api/client";
import { deleteSchedule, getSchedule, updateSchedule } from "@/api/endpoints";
import type { Schedule } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { useToast } from "@/components/toast";
import {
  Button, Card, Dialog, Empty, ErrorNotice, Notice, PageHeader, Skeleton, StatusBadge, Time,
} from "@/components/ui";
import {
  Cadence, type FormErrors, MISSED_OPTIONS, OVERLAP_OPTIONS, ScheduleFields, type ScheduleFormState, bodyFrom,
  errorsFromServer, formFrom, optionLabel, validateForm,
} from "./shared";

function EditForm({ s, onDone }: { s: Schedule; onDone: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [form, setForm] = useState<ScheduleFormState>(() => formFrom(s));
  const [errors, setErrors] = useState<FormErrors>({});
  const [serverError, setServerError] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: () => updateSchedule(s.id, bodyFrom(form)),
    onSuccess: (r) => {
      qc.setQueryData<Schedule>(["schedule", s.id], (prev) => ({ ...r, recent_runs: prev?.recent_runs }));
      qc.invalidateQueries({ queryKey: ["schedules"] });
      toast({ tone: "ok", title: "Schedule saved" });
      onDone();
    },
    onError: (err) => {
      const msg = errorMessage(err);
      const fieldErrors = errorsFromServer(msg, form.kind);
      if (Object.keys(fieldErrors).length) { setErrors(fieldErrors); setServerError(null); } else setServerError(msg);
    },
  });
  function submit(e: FormEvent) {
    e.preventDefault();
    const found = validateForm(form);
    setErrors(found);
    setServerError(null);
    if (Object.keys(found).length) return;
    save.mutate();
  }
  return (
    <form className="form" onSubmit={submit} noValidate style={{ gap: 16 }}>
      <ScheduleFields form={form} errors={errors} onChange={setForm} />
      {serverError && <Notice tone="bad" title="The server did not accept this change">{serverError}</Notice>}
      <p className="meta">Saving a new cadence or timezone recomputes the next run.</p>
      <div className="form-actions">
        <Button type="submit" variant="primary" busy={save.isPending}>Save schedule</Button>
        <Button variant="quiet" onClick={onDone}>Cancel</Button>
      </div>
    </form>
  );
}

function Details({ s }: { s: Schedule }) {
  const items: [string, ReactNode][] = [
    ["Runs", <span style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{s.intent_text}</span>],
    ["Cadence", <Cadence s={s} />],
    ["Timezone", s.timezone_name],
    ["If the previous run is still going", optionLabel(OVERLAP_OPTIONS, s.overlap)],
    ["After downtime", optionLabel(MISSED_OPTIONS, s.missed_run)],
    ["Connector", s.connector_name ?? <span className="muted">Any</span>],
  ];
  return (
    <dl className="stack" style={{ margin: 0, gap: 12 }}>
      {items.map(([k, v]) => (
        <div key={k} style={{ display: "grid", gap: 2 }}>
          <dt className="meta">{k}</dt>
          <dd className="small" style={{ margin: 0 }}>{v}</dd>
        </div>
      ))}
    </dl>
  );
}

export default function ScheduleDetail() {
  const { scheduleId } = useParams();
  const id = scheduleId!;
  const { can } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [editing, setEditing] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const q = useQuery({ queryKey: ["schedule", id], queryFn: () => getSchedule(id), refetchInterval: 15_000 });

  const toggle = useMutation({
    mutationFn: (state: "active" | "paused") => updateSchedule(id, { state }),
    onSuccess: (r) => {
      qc.setQueryData<Schedule>(["schedule", id], (prev) => ({ ...r, recent_runs: prev?.recent_runs }));
      qc.invalidateQueries({ queryKey: ["schedules"] });
      toast({ tone: "ok", title: r.state === "paused" ? "Schedule paused" : "Schedule resumed" });
    },
    onError: (err) => toast({ tone: "bad", title: "Could not change the state", detail: errorMessage(err) }),
  });
  const remove = useMutation({
    mutationFn: () => deleteSchedule(id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["schedules"] });
      qc.removeQueries({ queryKey: ["schedule", id] });
      toast({ tone: "ok", title: "Schedule deleted" });
      navigate("/schedules");
    },
  });

  if (q.isPending) return <Skeleton lines={8} />;
  if (q.isError) return <ErrorNotice error={q.error} title="Could not load this schedule" onRetry={() => q.refetch()} />;
  const s = q.data;
  const canWrite = can("schedule:write");
  const active = s.state === "active";
  const runs = s.recent_runs ?? [];

  return (
    <>
      <PageHeader
        eyebrow={<><Link to="/schedules">Schedules</Link> · <span className="chip">{id.slice(0, 8)}</span></>}
        title={s.name}
        actions={canWrite && (
          <>
            <Button
              variant={active ? "secondary" : "primary"}
              icon={active ? <Pause size={16} aria-hidden /> : <Play size={16} aria-hidden />}
              busy={toggle.isPending}
              onClick={() => toggle.mutate(active ? "paused" : "active")}
            >
              {active ? "Pause schedule" : "Resume schedule"}
            </Button>
            <Button variant="danger" icon={<Trash2 size={16} aria-hidden />} onClick={() => { remove.reset(); setConfirmDelete(true); }}>Delete schedule</Button>
          </>
        )}
      />
      <div className="row" style={{ marginTop: -16, marginBottom: 32 }}>
        <StatusBadge status={s.state} />
        <span className="small"><Cadence s={s} /></span>
        <span className="meta">Next run {active ? <Time iso={s.next_run_at} /> : "— paused schedules do not run"}</span>
        <span className="meta">Last run <Time iso={s.last_run_at} /></span>
      </div>
      <div className="split">
        <Card title="Recent runs">
          {runs.length === 0 ? (
            <Empty icon={<History aria-hidden />} title="No runs yet">
              {active ? "The first run appears here after its time passes." : "Resume the schedule to start running it."}
            </Empty>
          ) : (
            <div className="table-wrap">
              <table className="table">
                <thead><tr><th scope="col">Scheduled for</th><th scope="col">Status</th><th scope="col">Task</th></tr></thead>
                <tbody>
                  {runs.map((r, i) => {
                    const when = typeof r.scheduled_for === "string" ? r.scheduled_for : typeof r.started_at === "string" ? r.started_at : null;
                    const status = typeof r.status === "string" ? r.status : "pending";
                    return (
                      <tr key={`${when ?? ""}-${i}`}>
                        <td className="small">{when ? <time dateTime={when}>{new Date(when).toLocaleString()}</time> : "—"}</td>
                        <td><StatusBadge status={status} /></td>
                        <td>{r.task_id ? <Link className="row-link small" to={`/tasks/${r.task_id}`}>Open task <span className="chip">{String(r.task_id).slice(0, 8)}</span></Link> : <span className="muted small">No task</span>}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </Card>
        <Card
          title={editing ? "Edit schedule" : "Details"}
          actions={canWrite && !editing && <Button size="sm" variant="quiet" icon={<Pencil size={14} aria-hidden />} onClick={() => setEditing(true)}>Edit schedule</Button>}
        >
          {editing ? <EditForm s={s} onDone={() => setEditing(false)} /> : <Details s={s} />}
        </Card>
      </div>
      <Dialog
        open={confirmDelete}
        onClose={() => setConfirmDelete(false)}
        title="Delete this schedule?"
        footer={
          <>
            <Button variant="quiet" onClick={() => setConfirmDelete(false)}>Keep schedule</Button>
            <Button variant="danger" busy={remove.isPending} onClick={() => remove.mutate()}>Delete schedule</Button>
          </>
        }
      >
        <p className="small">“{s.name}” stops running and is removed. Tasks it already created stay in the task list.</p>
        {remove.isError && <ErrorNotice error={remove.error} title="Could not delete" />}
      </Dialog>
    </>
  );
}
