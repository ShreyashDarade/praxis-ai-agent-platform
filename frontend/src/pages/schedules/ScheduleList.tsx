import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pause, Play, Plus, Timer } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Link } from "react-router";
import { errorMessage } from "@/api/client";
import { createSchedule, listSchedules, updateSchedule } from "@/api/endpoints";
import type { Schedule } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { useToast } from "@/components/toast";
import { Button, Dialog, Empty, ErrorNotice, Notice, PageHeader, Skeleton, StatusBadge, Time } from "@/components/ui";
import {
  Cadence, type FormErrors, ScheduleFields, type ScheduleFormState, bodyFrom, emptyForm, errorsFromServer, validateForm,
} from "./shared";

function CreateDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [form, setForm] = useState<ScheduleFormState>(emptyForm);
  const [errors, setErrors] = useState<FormErrors>({});
  const [serverError, setServerError] = useState<string | null>(null);

  const create = useMutation({
    mutationFn: () => createSchedule(bodyFrom(form)),
    onSuccess: (s) => {
      qc.invalidateQueries({ queryKey: ["schedules"] });
      toast({ tone: "ok", title: "Schedule created", detail: s.next_run_at ? `First run ${new Date(s.next_run_at).toLocaleString()}.` : undefined });
      setForm(emptyForm());
      onClose();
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
    create.mutate();
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="New schedule"
      footer={
        <>
          <Button variant="quiet" onClick={onClose}>Cancel</Button>
          <Button type="submit" form="schedule-create" variant="primary" busy={create.isPending}>Create schedule</Button>
        </>
      }
    >
      <form id="schedule-create" className="form" onSubmit={submit} noValidate style={{ gap: 16 }}>
        <ScheduleFields form={form} errors={errors} onChange={setForm} />
        {serverError && <Notice tone="bad" title="The server did not accept this schedule">{serverError}</Notice>}
      </form>
    </Dialog>
  );
}

function PauseButton({ s }: { s: Schedule }) {
  const qc = useQueryClient();
  const toast = useToast();
  const active = s.state === "active";
  const m = useMutation({
    mutationFn: () => updateSchedule(s.id, { state: active ? "paused" : "active" }),
    onSuccess: (r) => {
      qc.invalidateQueries({ queryKey: ["schedules"] });
      qc.invalidateQueries({ queryKey: ["schedule", s.id] });
      toast({ tone: "ok", title: r.state === "paused" ? `Paused ${s.name}` : `Resumed ${s.name}` });
    },
    onError: (err) => toast({ tone: "bad", title: active ? "Could not pause" : "Could not resume", detail: errorMessage(err) }),
  });
  return (
    <Button size="sm" busy={m.isPending} icon={active ? <Pause size={14} aria-hidden /> : <Play size={14} aria-hidden />} onClick={() => m.mutate()} aria-label={`${active ? "Pause" : "Resume"} schedule ${s.name}`}>
      {active ? "Pause schedule" : "Resume schedule"}
    </Button>
  );
}

export default function ScheduleList() {
  const { can } = useAuth();
  const [creating, setCreating] = useState(false);
  const q = useQuery({ queryKey: ["schedules"], queryFn: listSchedules, refetchInterval: 15_000 });
  const canWrite = can("schedule:write");

  return (
    <>
      <PageHeader
        eyebrow="Build"
        title="Schedules"
        lead="Requests that run on their own, on an interval or a cron expression. Each run plans the request fresh and creates a task."
        actions={canWrite && <Button variant="primary" icon={<Plus size={16} aria-hidden />} onClick={() => setCreating(true)}>New schedule</Button>}
      />
      {q.isPending ? <Skeleton lines={6} /> : q.isError ? <ErrorNotice error={q.error} title="Could not load schedules" onRetry={() => q.refetch()} /> : q.data.schedules.length === 0 ? (
        <Empty
          icon={<Timer aria-hidden />}
          title="No schedules yet"
          action={canWrite ? <Button variant="primary" onClick={() => setCreating(true)}>Create a schedule</Button> : undefined}
        >
          A schedule runs a plain-language request every few minutes or at set times, such as a summary every weekday at 09:00.
        </Empty>
      ) : (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Name</th>
                <th scope="col">What it runs</th>
                <th scope="col">Cadence</th>
                <th scope="col">State</th>
                <th scope="col">Next run</th>
                <th scope="col">Last run</th>
                <th scope="col"><span className="visually-hidden">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {q.data.schedules.map((s) => (
                <tr key={s.id}>
                  <td><Link className="row-link" to={`/schedules/${s.id}`}>{s.name}</Link></td>
                  <td style={{ maxWidth: 320 }}><span className="truncate small" style={{ display: "block" }} title={s.intent_text}>{s.intent_text}</span></td>
                  <td className="small" style={{ whiteSpace: "nowrap" }}><Cadence s={s} /></td>
                  <td><StatusBadge status={s.state} /></td>
                  <td className="small muted" style={{ whiteSpace: "nowrap" }}>{s.state === "active" ? <Time iso={s.next_run_at} /> : "—"}</td>
                  <td className="small muted" style={{ whiteSpace: "nowrap" }}><Time iso={s.last_run_at} /></td>
                  <td>
                    <div className="row" style={{ flexWrap: "nowrap", justifyContent: "flex-end", gap: 4 }}>
                      {canWrite && <PauseButton s={s} />}
                      <Link className="btn btn-quiet btn-sm" to={`/schedules/${s.id}`} aria-label={`View runs of ${s.name}`}>View runs</Link>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {canWrite && <CreateDialog open={creating} onClose={() => setCreating(false)} />}
    </>
  );
}
