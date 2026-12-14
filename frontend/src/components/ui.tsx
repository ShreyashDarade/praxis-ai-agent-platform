// Shared building blocks. Every page composes these; see /DESIGN.md "Components".
import {
  AlertTriangle, Check, CheckCircle2, CircleDashed, Clock, Copy, Hand, Inbox, Loader2, XCircle,
} from "lucide-react";
import {
  type ButtonHTMLAttributes, type InputHTMLAttributes, type ReactNode, type SelectHTMLAttributes,
  type TextareaHTMLAttributes, forwardRef, useEffect, useId, useRef, useState,
} from "react";
import { errorMessage } from "@/api/client";

type Variant = "primary" | "secondary" | "quiet" | "danger";

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant;
  size?: "md" | "sm";
  icon?: ReactNode;
  busy?: boolean;
}
export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { variant = "secondary", size = "md", icon, busy, children, className = "", disabled, type = "button", ...rest },
  ref,
) {
  const iconOnly = !children;
  return (
    <button
      ref={ref}
      type={type}
      className={`btn btn-${variant} ${size === "sm" ? "btn-sm" : ""} ${iconOnly ? "btn-icon" : ""} ${className}`}
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      {...rest}
    >
      {busy ? <Loader2 size={16} className="spin" style={{ animation: "spin 0.8s linear infinite" }} aria-hidden /> : icon}
      {children}
    </button>
  );
});

// ---- fields ----
interface FieldShell { label: string; hint?: ReactNode; error?: string | null; id?: string }
function useFieldIds(id?: string) {
  const auto = useId();
  const fid = id ?? `f${auto.replace(/:/g, "")}`;
  return { fid, hintId: `${fid}-hint`, errId: `${fid}-err` };
}
function describedBy(hint: unknown, error: unknown, hintId: string, errId: string) {
  return [hint ? hintId : null, error ? errId : null].filter(Boolean).join(" ") || undefined;
}

export function TextField({ label, hint, error, id, className = "", ...rest }: FieldShell & InputHTMLAttributes<HTMLInputElement>) {
  const { fid, hintId, errId } = useFieldIds(id);
  return (
    <div className={`field ${className}`}>
      <label htmlFor={fid}>{label}</label>
      <input id={fid} className="input" aria-invalid={error ? true : undefined} aria-describedby={describedBy(hint, error, hintId, errId)} {...rest} />
      {hint && <span id={hintId} className="hint">{hint}</span>}
      {error && <span id={errId} className="error" role="alert">{error}</span>}
    </div>
  );
}

export function TextArea({ label, hint, error, id, code, className = "", ...rest }: FieldShell & { code?: boolean } & TextareaHTMLAttributes<HTMLTextAreaElement>) {
  const { fid, hintId, errId } = useFieldIds(id);
  return (
    <div className={`field ${className}`}>
      <label htmlFor={fid}>{label}</label>
      <textarea id={fid} className={`textarea ${code ? "code" : ""}`} spellCheck={code ? false : undefined} aria-invalid={error ? true : undefined} aria-describedby={describedBy(hint, error, hintId, errId)} {...rest} />
      {hint && <span id={hintId} className="hint">{hint}</span>}
      {error && <span id={errId} className="error" role="alert">{error}</span>}
    </div>
  );
}

export function SelectField({ label, hint, error, id, options, className = "", ...rest }: FieldShell & { options: { value: string; label: string }[] } & SelectHTMLAttributes<HTMLSelectElement>) {
  const { fid, hintId, errId } = useFieldIds(id);
  return (
    <div className={`field ${className}`}>
      <label htmlFor={fid}>{label}</label>
      <select id={fid} className="select" aria-invalid={error ? true : undefined} aria-describedby={describedBy(hint, error, hintId, errId)} {...rest}>
        {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
      {hint && <span id={hintId} className="hint">{hint}</span>}
      {error && <span id={errId} className="error" role="alert">{error}</span>}
    </div>
  );
}

export function Segmented<T extends string>({ label, value, options, onChange }: { label: string; value: T; options: { value: T; label: string; disabled?: boolean }[]; onChange: (v: T) => void }) {
  return (
    <div className="field">
      <span className="field-label" id={`seg-${label}`}>{label}</span>
      <div className="segmented" role="group" aria-labelledby={`seg-${label}`}>
        {options.map((o) => (
          <button key={o.value} type="button" aria-pressed={o.value === value} disabled={o.disabled} onClick={() => onChange(o.value)}>{o.label}</button>
        ))}
      </div>
    </div>
  );
}

// ---- layout pieces ----
export function PageHeader({ eyebrow, title, accent, lead, actions }: { eyebrow?: ReactNode; title: ReactNode; accent?: string; lead?: ReactNode; actions?: ReactNode }) {
  return (
    <header className="page-head">
      <div className="titles">
        {eyebrow && <span className="eyebrow">{eyebrow}</span>}
        <h1>{title}{accent && <> <span className="accent">{accent}</span></>}</h1>
        {lead && <p className="lead">{lead}</p>}
      </div>
      {actions && <div className="actions">{actions}</div>}
    </header>
  );
}

export function Card({ title, actions, children, className = "", as: As = "section" }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; as?: "section" | "div" | "article" }) {
  return (
    <As className={`card ${className}`}>
      {(title || actions) && (
        <div className="card-head">
          {title && <h2>{title}</h2>}
          <span className="spacer" />
          {actions}
        </div>
      )}
      {children}
    </As>
  );
}

export function Stat({ label, value, sub }: { label: string; value: ReactNode; sub?: ReactNode }) {
  return (
    <div className="stat">
      <span className="label">{label}</span>
      <span className="value">{value}</span>
      {sub && <span className="sub">{sub}</span>}
    </div>
  );
}

// ---- states ----
export function Empty({ icon, title, children, action }: { icon?: ReactNode; title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="empty">
      {icon ?? <Inbox aria-hidden />}
      <h3>{title}</h3>
      {children && <p className="small">{children}</p>}
      {action}
    </div>
  );
}

export function ErrorNotice({ error, title = "That did not work", onRetry }: { error: unknown; title?: string; onRetry?: () => void }) {
  return (
    <div className="notice bad" role="alert">
      <XCircle aria-hidden />
      <div className="notice-body">
        <strong>{title}</strong>
        <span>{errorMessage(error)}</span>
        {onRetry && <div><Button size="sm" onClick={onRetry}>Try again</Button></div>}
      </div>
    </div>
  );
}

export function Notice({ tone = "info", title, children, icon }: { tone?: "info" | "ok" | "warn" | "bad"; title?: string; children?: ReactNode; icon?: ReactNode }) {
  const Icon = tone === "ok" ? CheckCircle2 : tone === "warn" ? AlertTriangle : tone === "bad" ? XCircle : Clock;
  return (
    <div className={`notice ${tone === "info" ? "" : tone}`}>
      {icon ?? <Icon aria-hidden />}
      <div className="notice-body">
        {title && <strong>{title}</strong>}
        {children && <span>{children}</span>}
      </div>
    </div>
  );
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <div className="row muted small" role="status" aria-live="polite">
      <span className="spinner" aria-hidden /> {label}…
    </div>
  );
}

export function Skeleton({ lines = 3 }: { lines?: number }) {
  return (
    <div className="stack" aria-hidden>
      {Array.from({ length: lines }, (_, i) => <div key={i} className="skeleton" style={{ width: `${90 - i * 12}%`, height: 18 }} />)}
    </div>
  );
}

// ---- status ----
const STATUS: Record<string, { tone: string; label: string; icon: ReactNode }> = {
  pending: { tone: "", label: "Pending", icon: <CircleDashed aria-hidden /> },
  planning: { tone: "live", label: "Planning", icon: <span className="dot" aria-hidden /> },
  running: { tone: "live", label: "Running", icon: <span className="dot" aria-hidden /> },
  awaiting_approval: { tone: "warn", label: "Needs approval", icon: <Hand aria-hidden /> },
  awaiting_clarification: { tone: "warn", label: "Needs an answer", icon: <Hand aria-hidden /> },
  completed: { tone: "ok", label: "Completed", icon: <Check aria-hidden /> },
  failed: { tone: "bad", label: "Failed", icon: <XCircle aria-hidden /> },
  cancelled: { tone: "", label: "Cancelled", icon: <XCircle aria-hidden /> },
  active: { tone: "ok", label: "Active", icon: <Check aria-hidden /> },
  paused: { tone: "", label: "Paused", icon: <Clock aria-hidden /> },
  approved: { tone: "ok", label: "Approved", icon: <Check aria-hidden /> },
  pending_approval: { tone: "warn", label: "Awaiting approval", icon: <Hand aria-hidden /> },
  indexed: { tone: "ok", label: "Indexed", icon: <Check aria-hidden /> },
  healthy: { tone: "ok", label: "Healthy", icon: <Check aria-hidden /> },
  unhealthy: { tone: "bad", label: "Unhealthy", icon: <XCircle aria-hidden /> },
};
export function StatusBadge({ status, label }: { status: string; label?: string }) {
  const s = STATUS[status] ?? { tone: "", label: status.replace(/_/g, " "), icon: <CircleDashed aria-hidden /> };
  return <span className={`badge ${s.tone}`}>{s.icon}{label ?? s.label}</span>;
}

// ---- code / json ----
export function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [done, setDone] = useState(false);
  return (
    <Button
      size="sm"
      variant="quiet"
      className="copy"
      aria-label={done ? "Copied" : label}
      icon={done ? <Check size={14} aria-hidden /> : <Copy size={14} aria-hidden />}
      onClick={async () => {
        await navigator.clipboard.writeText(text);
        setDone(true);
        setTimeout(() => setDone(false), 1500);
      }}
    />
  );
}

export function CodeView({ value, maxHeight }: { value: unknown; maxHeight?: number }) {
  const text = typeof value === "string" ? value : JSON.stringify(value, null, 2);
  return (
    <pre className="code-view" style={maxHeight ? { maxHeight } : undefined} tabIndex={0}>
      <CopyButton text={text} />
      {text}
    </pre>
  );
}

// ---- time ----
const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
export function relativeTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const diff = (new Date(iso).getTime() - Date.now()) / 1000;
  const abs = Math.abs(diff);
  if (abs < 45) return rtf.format(Math.round(diff), "second");
  if (abs < 2700) return rtf.format(Math.round(diff / 60), "minute");
  if (abs < 64800) return rtf.format(Math.round(diff / 3600), "hour");
  return rtf.format(Math.round(diff / 86400), "day");
}
export function Time({ iso }: { iso: string | null | undefined }) {
  if (!iso) return <span className="muted">—</span>;
  return <time dateTime={iso} title={new Date(iso).toLocaleString()}>{relativeTime(iso)}</time>;
}

export function Id({ value }: { value: string }) {
  return <span className="chip" title={value}>{value.slice(0, 8)}</span>;
}

// ---- dialog ----
export function Dialog({ open, onClose, title, children, footer }: { open: boolean; onClose: () => void; title: string; children: ReactNode; footer?: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) d.showModal();
    if (!open && d.open) d.close();
  }, [open]);
  return (
    <dialog ref={ref} className="dialog" onClose={onClose} aria-labelledby="dialog-title">
      <div className="dialog-body">
        <h2 id="dialog-title" style={{ fontSize: "var(--fs-h3)", lineHeight: "var(--lh-h3)" }}>{title}</h2>
        {children}
      </div>
      {footer && <div className="dialog-foot">{footer}</div>}
    </dialog>
  );
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}
