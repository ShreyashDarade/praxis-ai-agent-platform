// Schedule form, cadence wording and policy values shared by the list and detail pages.
// Policy values mirror praxis/scheduling/schedules.py (OverlapPolicy, MissedRunPolicy).
import { useId } from "react";
import type { Schedule, ScheduleCreate } from "@/api/types";
import { Segmented, SelectField, TextArea, TextField } from "@/components/ui";

export const OVERLAP_OPTIONS = [
  { value: "skip", label: "Skip the new run" },
  { value: "queue", label: "Queue it until the previous run ends" },
  { value: "concurrent", label: "Run both at the same time" },
];
export const MISSED_OPTIONS = [
  { value: "run_once", label: "Run once to catch up" },
  { value: "run_all", label: "Run every missed time" },
  { value: "skip", label: "Skip missed times" },
];
export const optionLabel = (opts: { value: string; label: string }[], v: string) => opts.find((o) => o.value === v)?.label ?? v;

export function intervalText(seconds: number): string {
  if (seconds % 3600 === 0 && seconds >= 3600) return `every ${seconds / 3600} h`;
  if (seconds % 60 === 0) return `every ${seconds / 60} min`;
  return `every ${seconds} s`;
}

export function Cadence({ s }: { s: Pick<Schedule, "interval_seconds" | "cron" | "timezone_name"> }) {
  if (s.interval_seconds != null) return <span>{intervalText(s.interval_seconds)}</span>;
  if (s.cron) return <span><code className="chip">{s.cron}</code> <span className="muted">{s.timezone_name}</span></span>;
  return <span className="muted">—</span>;
}

export interface ScheduleFormState {
  name: string;
  intent: string;
  kind: "interval" | "cron";
  minutes: string;
  cron: string;
  timezone: string;
  overlap: string;
  missed: string;
}
export type FormErrors = Partial<Record<keyof ScheduleFormState, string>>;

export const emptyForm = (): ScheduleFormState => ({
  name: "", intent: "", kind: "interval", minutes: "60", cron: "0 9 * * 1-5", timezone: "UTC", overlap: "skip", missed: "run_once",
});

export function formFrom(s: Schedule): ScheduleFormState {
  return {
    name: s.name,
    intent: s.intent_text,
    kind: s.cron ? "cron" : "interval",
    minutes: s.interval_seconds != null ? String(Math.round((s.interval_seconds / 60) * 100) / 100) : "60",
    cron: s.cron ?? "0 9 * * 1-5",
    timezone: s.timezone_name || "UTC",
    overlap: s.overlap,
    missed: s.missed_run,
  };
}

export function validateForm(f: ScheduleFormState): FormErrors {
  const e: FormErrors = {};
  if (!f.name.trim()) e.name = "Give the schedule a name.";
  if (!f.intent.trim()) e.intent = "Describe what the schedule should run.";
  if (f.kind === "interval") {
    const m = Number(f.minutes);
    if (!f.minutes.trim() || !Number.isFinite(m) || Math.round(m * 60) < 1) e.minutes = "Enter a number of minutes above zero.";
  } else if (f.cron.trim().split(/\s+/).length !== 5) {
    e.cron = "Use five fields: minute hour day month weekday.";
  }
  if (!f.timezone.trim()) e.timezone = "Enter a timezone, e.g. UTC or Europe/Berlin.";
  return e;
}

/** Puts a server message under the field it is about; empty when it fits none. */
export function errorsFromServer(message: string, kind: ScheduleFormState["kind"]): FormErrors {
  if (/timezone/i.test(message)) return { timezone: message };
  if (kind === "cron" && /^invalid cron|^cron/i.test(message)) return { cron: message };
  if (kind === "interval" && /^interval/i.test(message)) return { minutes: message };
  if (/^intent_text/i.test(message)) return { intent: message };
  if (/^name/i.test(message)) return { name: message };
  return {};
}

/** The request body; the unused cadence is sent as null so a PATCH can switch between them. */
export function bodyFrom(f: ScheduleFormState): ScheduleCreate {
  return {
    name: f.name.trim(),
    intent_text: f.intent.trim(),
    interval_seconds: f.kind === "interval" ? Math.round(Number(f.minutes) * 60) : null,
    cron: f.kind === "cron" ? f.cron.trim().replace(/\s+/g, " ") : null,
    timezone_name: f.timezone.trim(),
    overlap: f.overlap,
    missed_run: f.missed,
  };
}

const ZONES: string[] = (() => {
  try {
    return Intl.supportedValuesOf("timeZone");
  } catch {
    return ["UTC"];
  }
})();

export function ScheduleFields({ form, errors, onChange }: { form: ScheduleFormState; errors: FormErrors; onChange: (f: ScheduleFormState) => void }) {
  const set = (patch: Partial<ScheduleFormState>) => onChange({ ...form, ...patch });
  const zonesId = `zones${useId().replace(/:/g, "")}`;
  return (
    <>
      <TextField label="Name" value={form.name} onChange={(e) => set({ name: e.target.value })} error={errors.name} placeholder="e.g. Weekday health summary" />
      <TextArea label="What should it run?" rows={3} value={form.intent} onChange={(e) => set({ intent: e.target.value })} error={errors.intent} hint="Plain language, like a new task. Praxis plans it fresh at every run." />
      <Segmented label="Cadence" value={form.kind} options={[{ value: "interval", label: "Interval" }, { value: "cron", label: "Cron" }]} onChange={(kind) => set({ kind })} />
      {form.kind === "interval" ? (
        <TextField label="Every how many minutes" type="number" inputMode="decimal" min={1} value={form.minutes} onChange={(e) => set({ minutes: e.target.value })} error={errors.minutes} />
      ) : (
        <TextField label="Cron expression" value={form.cron} onChange={(e) => set({ cron: e.target.value })} error={errors.cron} hint="min hour day month weekday, e.g. 0 9 * * 1-5 is 09:00 on weekdays." spellCheck={false} style={{ fontFamily: "var(--font-mono)" }} />
      )}
      <TextField label="Timezone" value={form.timezone} onChange={(e) => set({ timezone: e.target.value })} error={errors.timezone} list={zonesId} hint="An IANA name. Cron times are read in this zone, across daylight-saving changes." spellCheck={false} />
      <datalist id={zonesId}>{ZONES.map((z) => <option key={z} value={z} />)}</datalist>
      <div className="form-row">
        <SelectField label="If the previous run is still going" value={form.overlap} options={OVERLAP_OPTIONS} onChange={(e) => set({ overlap: e.target.value })} />
        <SelectField label="After downtime, for missed times" value={form.missed} options={MISSED_OPTIONS} onChange={(e) => set({ missed: e.target.value })} />
      </div>
    </>
  );
}
