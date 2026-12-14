import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, ChevronDown, ChevronRight, Clock, KeyRound, ScrollText, UserPlus, Users, XCircle } from "lucide-react";
import { type FormEvent, Fragment, useId, useMemo, useState } from "react";
import { Navigate, NavLink, useParams, useSearchParams } from "react-router";
import { errorMessage } from "@/api/client";
import { auditLog, createUser, currentTenant, issueKey, listKeys, listUsers, revokeKey } from "@/api/endpoints";
import type { ApiKeyRow, AuditEntry, IssuedKey, User } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { useToast } from "@/components/toast";
import {
  Button, Card, CodeView, CopyButton, Dialog, Empty, ErrorNotice, Id, Notice, PageHeader, Segmented, SelectField,
  Skeleton, StatusBadge, TextField, Time,
} from "@/components/ui";
import "@/styles/pages/admin.css";

// Assignable roles, from praxis/security/policy.py (Role). "system" is the CLI's own
// principal and is deliberately not offered here.
const ROLES = [
  { value: "viewer", label: "Viewer", help: "Reads tasks, files, skills, dashboards and schedules." },
  { value: "analyst", label: "Analyst", help: "Viewer, plus starts and cancels tasks, uploads files, drafts skills, edits dashboards and schedules." },
  { value: "operator", label: "Operator", help: "Analyst, plus approves changes, deletes files and lets connectors write." },
  { value: "admin", label: "Admin", help: "Every permission: users, keys, the audit log and the code runtime." },
];

// Permission values, from praxis/security/policy.py (Permission).
const PERMISSION_GROUPS: { label: string; values: string[] }[] = [
  { label: "Tasks", values: ["task:read", "task:create", "task:approve", "task:cancel"] },
  { label: "Knowledge", values: ["attachment:read", "attachment:upload", "attachment:delete"] },
  { label: "Connectors", values: ["connector:read", "connector:write"] },
  { label: "Skills", values: ["skill:read", "skill:synthesize", "skill:approve"] },
  { label: "Dashboards and schedules", values: ["dashboard:read", "dashboard:write", "schedule:read", "schedule:write"] },
  { label: "Administration", values: ["tenant:admin", "audit:read", "code:execute"] },
];
const ALL_PERMISSIONS = PERMISSION_GROUPS.flatMap((g) => g.values);

const TABS = [
  { tab: "users", label: "Users", permission: "tenant:admin" },
  { tab: "keys", label: "API keys", permission: "tenant:admin" },
  { tab: "audit", label: "Audit log", permission: "audit:read" },
  { tab: "tenant", label: "Tenant", permission: "tenant:admin" },
] as const;

const usersQuery = { queryKey: ["admin", "users"], queryFn: listUsers };

export default function Admin() {
  const { tab = "users" } = useParams();
  const { can } = useAuth();
  const current = TABS.find((t) => t.tab === tab);
  if (!current) return <Navigate to="/admin/users" replace />;
  const visible = TABS.filter((t) => can(t.permission));

  return (
    <>
      <PageHeader
        eyebrow="Govern"
        title="Admin"
        lead="People, API keys and the audit trail of your tenant. Everything on this page applies to this tenant only."
      />
      {visible.length === 0 ? (
        <Notice tone="warn" title="Your role cannot administer this tenant">
          Users, keys and tenant details need the tenant:admin permission; the audit log needs audit:read. Both come with the admin role. Ask an admin of this tenant.
        </Notice>
      ) : (
        <>
          <nav className="tabs" aria-label="Admin sections">
            {visible.map((t) => <NavLink key={t.tab} to={`/admin/${t.tab}`}>{t.label}</NavLink>)}
          </nav>
          {!can(current.permission) ? (
            <Notice tone="warn" title={`Your role cannot open ${current.label.toLowerCase()}`}>
              This section needs the {current.permission} permission. Ask an admin of this tenant.
            </Notice>
          ) : current.tab === "users" ? <UsersTab />
            : current.tab === "keys" ? <KeysTab />
            : current.tab === "audit" ? <AuditTab />
            : <TenantTab />}
        </>
      )}
    </>
  );
}

// ---------------------------------------------------------------- shared bits

interface CheckOption { value: string; label: string; help?: string }

function CheckGroup({ legend, hint, groups, value, onChange, error, scroll }: {
  legend: string; hint?: string; groups: { label?: string; options: CheckOption[] }[];
  value: string[]; onChange: (v: string[]) => void; error?: string; scroll?: boolean;
}) {
  const base = `cg${useId().replace(/:/g, "")}`;
  const described = [hint ? `${base}-hint` : null, error ? `${base}-err` : null].filter(Boolean).join(" ") || undefined;
  const toggle = (v: string, on: boolean) => onChange(on ? [...value, v] : value.filter((x) => x !== v));
  return (
    <fieldset className="field fieldset" aria-describedby={described} aria-invalid={error ? true : undefined}>
      <legend className="field-label">{legend}</legend>
      {hint && <span id={`${base}-hint`} className="hint">{hint}</span>}
      <div className={`check-grid ${scroll ? "check-scroll" : ""}`}>
        {groups.map((g, gi) => (
          <Fragment key={g.label ?? gi}>
            {g.label && <span className="check-group-label" aria-hidden>{g.label}</span>}
            {g.options.map((o) => (
              <label key={o.value} className="check">
                <input type="checkbox" checked={value.includes(o.value)} onChange={(e) => toggle(o.value, e.target.checked)} />
                <span>
                  <span className={o.help ? "" : "mono"}>{o.label}</span>
                  {o.help && <span className="meta">{o.help}</span>}
                </span>
              </label>
            ))}
          </Fragment>
        ))}
      </div>
      {error && <span id={`${base}-err`} className="error" role="alert">{error}</span>}
    </fieldset>
  );
}

function Chips({ values, max = 4 }: { values: string[]; max?: number }) {
  const shown = values.slice(0, max);
  const rest = values.length - shown.length;
  return (
    <span className="chips" title={values.join(", ")}>
      {shown.map((v) => <span key={v} className="chip">{v}</span>)}
      {rest > 0 && <span className="meta">+{rest} more</span>}
    </span>
  );
}

// ---------------------------------------------------------------- users

function UsersTab() {
  const users = useQuery(usersQuery);
  const [adding, setAdding] = useState(false);
  const sorted = useMemo(() => [...(users.data?.users ?? [])].sort((a, b) => a.email.localeCompare(b.email)), [users.data]);

  return (
    <div className="stack">
      <div className="row admin-toolbar">
        <p className="small muted grow">
          {users.data ? `${sorted.length} user${sorted.length === 1 ? "" : "s"} in this tenant. ` : ""}
          A user signs in with an API key you issue on the API keys tab.
        </p>
        <Button variant="primary" icon={<UserPlus size={16} aria-hidden />} onClick={() => setAdding(true)}>Add user</Button>
      </div>
      {users.isPending ? <Skeleton lines={5} /> : users.isError ? (
        <ErrorNotice error={users.error} title="Could not load users" onRetry={() => users.refetch()} />
      ) : sorted.length === 0 ? (
        <Empty icon={<Users aria-hidden />} title="No users yet" action={<Button variant="primary" onClick={() => setAdding(true)}>Add user</Button>}>
          Add a person, give them a role, then issue them an API key.
        </Empty>
      ) : (
        <div className="table-wrap">
          <table className="table">
            <thead><tr><th scope="col">Email</th><th scope="col">Roles</th><th scope="col">Status</th><th scope="col">ID</th></tr></thead>
            <tbody>
              {sorted.map((u) => (
                <tr key={u.id}>
                  <td style={{ overflowWrap: "anywhere" }}>{u.email}</td>
                  <td>{u.roles.length ? <Chips values={u.roles} /> : <span className="muted small">No role</span>}</td>
                  <td>{u.active ? <StatusBadge status="active" /> : <StatusBadge status="inactive" label="Inactive" />}</td>
                  <td><Id value={u.id} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {adding && <AddUserDialog onClose={() => setAdding(false)} />}
    </div>
  );
}

function AddUserDialog({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [roles, setRoles] = useState<string[]>(["viewer"]);
  const [errors, setErrors] = useState<{ email?: string; roles?: string; form?: string }>({});

  const create = useMutation({
    mutationFn: () => createUser({ email: email.trim(), display_name: name.trim(), roles }),
    onSuccess: (u) => {
      qc.invalidateQueries({ queryKey: ["admin", "users"] });
      toast({ tone: "ok", title: `Added ${u.email}`, detail: "Issue an API key on the API keys tab so they can sign in." });
      onClose();
    },
    onError: (err) => setErrors({ form: errorMessage(err) }),
  });

  function submit(e: FormEvent) {
    e.preventDefault();
    const next: typeof errors = {};
    const v = email.trim();
    if (v.length < 3 || !v.includes("@")) next.email = "Enter an email address, e.g. ana@example.com.";
    if (!roles.length) next.roles = "Pick at least one role.";
    setErrors(next);
    if (!next.email && !next.roles) create.mutate();
  }

  return (
    <Dialog
      open
      onClose={onClose}
      title="Add user"
      footer={
        <>
          <Button variant="quiet" onClick={onClose}>Cancel</Button>
          <Button type="submit" form="add-user-form" variant="primary" busy={create.isPending}>Add user</Button>
        </>
      }
    >
      <form id="add-user-form" className="form" onSubmit={submit} noValidate>
        <TextField label="Email" type="email" autoComplete="off" value={email} onChange={(e) => setEmail(e.target.value)} error={errors.email} autoFocus />
        <TextField label="Display name (optional)" value={name} onChange={(e) => setName(e.target.value)} />
        <CheckGroup
          legend="Roles"
          hint="A user holds every permission of every role you tick."
          groups={[{ options: ROLES }]}
          value={roles}
          onChange={setRoles}
          error={errors.roles}
        />
        {errors.form && <Notice tone="bad" title="The user was not added">{errors.form}</Notice>}
      </form>
    </Dialog>
  );
}

// ---------------------------------------------------------------- API keys

function keyState(k: ApiKeyRow): "revoked" | "expired" | "active" {
  if (k.revoked) return "revoked";
  if (k.expires_at && new Date(k.expires_at).getTime() <= Date.now()) return "expired";
  return "active";
}

function KeyStateBadge({ state }: { state: ReturnType<typeof keyState> }) {
  if (state === "revoked") return <span className="badge bad"><XCircle aria-hidden />Revoked</span>;
  if (state === "expired") return <span className="badge warn"><Clock aria-hidden />Expired</span>;
  return <StatusBadge status="active" />;
}

function KeysTab() {
  const keys = useQuery({ queryKey: ["admin", "keys"], queryFn: listKeys });
  const users = useQuery(usersQuery);
  const [issuing, setIssuing] = useState(false);
  const [issued, setIssued] = useState<IssuedKey | null>(null);
  const [revoking, setRevoking] = useState<ApiKeyRow | null>(null);
  const emailOf = useMemo(() => new Map((users.data?.users ?? []).map((u) => [u.id, u.email])), [users.data]);
  const holder = (id: string) => emailOf.get(id) ?? <Id value={id} />;
  const live = keys.data?.api_keys.filter((k) => keyState(k) === "active").length ?? 0;

  return (
    <div className="stack">
      <div className="row admin-toolbar">
        <p className="small muted grow">
          {keys.data ? `${live} active of ${keys.data.api_keys.length}. ` : ""}
          Praxis stores only a hash of each key, so a key is shown once, when you issue it.
        </p>
        <Button variant="primary" icon={<KeyRound size={16} aria-hidden />} onClick={() => setIssuing(true)} disabled={!users.data}>Issue key</Button>
      </div>
      {users.isError && <ErrorNotice error={users.error} title="Could not load users, so key holders show as IDs" onRetry={() => users.refetch()} />}
      {keys.isPending ? <Skeleton lines={5} /> : keys.isError ? (
        <ErrorNotice error={keys.error} title="Could not load API keys" onRetry={() => keys.refetch()} />
      ) : keys.data.api_keys.length === 0 ? (
        <Empty icon={<KeyRound aria-hidden />} title="No API keys yet" action={users.data ? <Button variant="primary" onClick={() => setIssuing(true)}>Issue key</Button> : undefined}>
          Issue a key for a user; they paste it on the sign-in screen.
        </Empty>
      ) : (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Name</th><th scope="col">Holder</th><th scope="col">Scopes</th><th scope="col">Created</th>
                <th scope="col">Last used</th><th scope="col">Expires</th><th scope="col">Status</th><th scope="col"><span className="visually-hidden">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {keys.data.api_keys.map((k) => {
                const state = keyState(k);
                return (
                  <tr key={k.id}>
                    <td><span style={{ fontWeight: 500 }}>{k.name || "Unnamed"}</span><br /><Id value={k.id} /></td>
                    <td className="small" style={{ overflowWrap: "anywhere" }}>{holder(k.user_id)}</td>
                    <td>{k.scopes?.length ? <Chips values={k.scopes} max={3} /> : <span className="muted small">All of the holder's role</span>}</td>
                    <td className="small muted"><Time iso={k.created_at} /></td>
                    <td className="small muted">{k.last_used_at ? <Time iso={k.last_used_at} /> : "Never"}</td>
                    <td className="small muted">{k.expires_at ? <Time iso={k.expires_at} /> : "Never"}</td>
                    <td><KeyStateBadge state={state} /></td>
                    <td className="actions">
                      {state !== "revoked" && (
                        <Button size="sm" variant="danger" aria-label={`Revoke key ${k.name || k.id.slice(0, 8)}`} onClick={() => setRevoking(k)}>Revoke key</Button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {issuing && users.data && (
        <IssueKeyDialog
          users={users.data.users}
          onClose={() => setIssuing(false)}
          onIssued={(k) => { setIssuing(false); setIssued(k); }}
        />
      )}
      {issued && <IssuedKeyDialog issued={issued} holder={emailOf.get(issued.user_id) ?? issued.user_id} onClose={() => setIssued(null)} />}
      {revoking && <RevokeDialog apiKey={revoking} holder={emailOf.get(revoking.user_id) ?? revoking.user_id} onClose={() => setRevoking(null)} />}
    </div>
  );
}

function IssueKeyDialog({ users, onClose, onIssued }: { users: User[]; onClose: () => void; onIssued: (k: IssuedKey) => void }) {
  const qc = useQueryClient();
  const sorted = useMemo(() => [...users].sort((a, b) => Number(b.active) - Number(a.active) || a.email.localeCompare(b.email)), [users]);
  const [userId, setUserId] = useState("");
  const [name, setName] = useState("");
  const [scopes, setScopes] = useState<string[]>([]);
  const [days, setDays] = useState("");
  const [errors, setErrors] = useState<{ user?: string; days?: string; form?: string }>({});

  const issue = useMutation({
    mutationFn: () => issueKey({
      user_id: userId,
      name: name.trim(),
      scopes: scopes.length ? ALL_PERMISSIONS.filter((p) => scopes.includes(p)) : null,
      expires_in_days: days.trim() ? Number(days.trim()) : null,
    }),
    onSuccess: (k) => {
      qc.invalidateQueries({ queryKey: ["admin", "keys"] });
      onIssued(k);
    },
    onError: (err) => setErrors({ form: errorMessage(err) }),
  });

  function submit(e: FormEvent) {
    e.preventDefault();
    const next: typeof errors = {};
    if (!userId) next.user = "Choose who will hold this key.";
    const d = days.trim();
    if (d && (!/^\d+$/.test(d) || Number(d) < 1 || Number(d) > 3650)) {
      next.days = "Enter a whole number of days from 1 to 3650, or leave it empty for a key that does not expire.";
    }
    setErrors(next);
    if (!next.user && !next.days) issue.mutate();
  }

  return (
    <Dialog
      open
      onClose={onClose}
      title="Issue API key"
      footer={
        <>
          <Button variant="quiet" onClick={onClose}>Cancel</Button>
          <Button type="submit" form="issue-key-form" variant="primary" busy={issue.isPending} disabled={!users.length}>Issue key</Button>
        </>
      }
    >
      {!users.length ? (
        <Notice tone="warn" title="No users to issue a key to">Add a user on the Users tab first.</Notice>
      ) : (
        <form id="issue-key-form" className="form" onSubmit={submit} noValidate>
          <SelectField
            label="Holder"
            value={userId}
            onChange={(e) => setUserId(e.target.value)}
            error={errors.user}
            options={[
              { value: "", label: "Choose a user" },
              ...sorted.map((u) => ({ value: u.id, label: `${u.email} · ${u.roles.join(", ") || "no role"}${u.active ? "" : " (inactive)"}` })),
            ]}
            autoFocus
          />
          <TextField label="Name (optional)" value={name} onChange={(e) => setName(e.target.value)} hint="Helps you recognise the key later, e.g. ci-pipeline or ana-laptop." maxLength={128} />
          <TextField
            label="Expires after (days, optional)"
            type="number"
            inputMode="numeric"
            min={1}
            max={3650}
            value={days}
            onChange={(e) => setDays(e.target.value)}
            error={errors.days}
            hint="From 1 to 3650. Leave empty for a key that does not expire."
          />
          <CheckGroup
            legend="Scopes (optional)"
            hint="Leave all unticked to give the key every permission of the holder's roles. Ticked scopes narrow the key; they never add a permission the roles lack."
            groups={PERMISSION_GROUPS.map((g) => ({ label: g.label, options: g.values.map((v) => ({ value: v, label: v })) }))}
            value={scopes}
            onChange={setScopes}
            scroll
          />
          {errors.form && <Notice tone="bad" title="The key was not issued">{errors.form}</Notice>}
        </form>
      )}
    </Dialog>
  );
}

function IssuedKeyDialog({ issued, holder, onClose }: { issued: IssuedKey; holder: string; onClose: () => void }) {
  const warning = issued.warning ? issued.warning.charAt(0).toUpperCase() + issued.warning.slice(1) : "Store this key now";
  return (
    <Dialog open onClose={onClose} title="Copy the new API key" footer={<Button variant="primary" onClick={onClose}>Close and hide key</Button>}>
      <Notice tone="warn" title={warning}>
        This is the only time the key is shown. After you close this dialog it cannot be shown again; if it is lost, revoke it and issue a new one.
      </Notice>
      <div className="secret-box">
        <code aria-label="New API key">{issued.api_key}</code>
        <CopyButton text={issued.api_key} label="Copy API key" />
      </div>
      <dl className="kv">
        <dt>Holder</dt><dd>{holder}</dd>
        <dt>Scopes</dt><dd>{issued.scopes?.length ? <Chips values={issued.scopes} max={6} /> : "All of the holder's role"}</dd>
        <dt>Expires</dt><dd>{issued.expires_at ? new Date(issued.expires_at).toLocaleString() : "Never"}</dd>
      </dl>
    </Dialog>
  );
}

function RevokeDialog({ apiKey, holder, onClose }: { apiKey: ApiKeyRow; holder: string; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [error, setError] = useState<string | null>(null);
  const revoke = useMutation({
    mutationFn: () => revokeKey(apiKey.id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["admin", "keys"] });
      toast({ tone: "ok", title: `Revoked “${apiKey.name || apiKey.id.slice(0, 8)}”`, detail: "Requests with this key are refused from now on." });
      onClose();
    },
    onError: (err) => setError(errorMessage(err)),
  });
  return (
    <Dialog
      open
      onClose={onClose}
      title={`Revoke “${apiKey.name || apiKey.id.slice(0, 8)}”?`}
      footer={
        <>
          <Button variant="quiet" onClick={onClose}>Keep key</Button>
          <Button variant="danger" busy={revoke.isPending} onClick={() => revoke.mutate()}>Revoke key</Button>
        </>
      }
    >
      <p className="small">
        Anything using this key is refused from its next request. Revoking cannot be undone; issue a new key if {holder} still needs access.
      </p>
      <p className="meta">Held by {holder} · created <Time iso={apiKey.created_at} /> · last used {apiKey.last_used_at ? <Time iso={apiKey.last_used_at} /> : "never"}</p>
      {error && <Notice tone="bad" title="The key was not revoked">{error}</Notice>}
    </Dialog>
  );
}

// ---------------------------------------------------------------- audit

const LIMITS = ["50", "100", "200", "500", "1000"];
type DecisionFilter = "" | "allowed" | "denied";

function DecisionBadge({ decision }: { decision: string }) {
  if (decision === "allowed") return <span className="badge ok"><Check aria-hidden />Allowed</span>;
  if (decision === "denied") return <span className="badge bad"><XCircle aria-hidden />Denied</span>;
  return <span className="badge">{decision}</span>;
}

function AuditTab() {
  const { can } = useAuth();
  const [params, setParams] = useSearchParams();
  const applied = {
    action: params.get("action") ?? "",
    resource: params.get("resource") ?? "",
    limit: LIMITS.includes(params.get("limit") ?? "") ? params.get("limit")! : "100",
  };
  const [action, setAction] = useState(applied.action);
  const [resource, setResource] = useState(applied.resource);
  const [limit, setLimit] = useState(applied.limit);
  const [decision, setDecision] = useState<DecisionFilter>("");
  const [open, setOpen] = useState<Set<string>>(() => new Set());

  const q = useQuery({
    queryKey: ["admin", "audit", applied],
    queryFn: () => auditLog({ action: applied.action || undefined, resource_id: applied.resource || undefined, limit: Number(applied.limit) }),
    refetchInterval: 15_000,
  });
  const users = useQuery({ ...usersQuery, enabled: can("tenant:admin") });
  const emailOf = useMemo(() => new Map((users.data?.users ?? []).map((u) => [u.id, u.email])), [users.data]);

  function apply(e: FormEvent) {
    e.preventDefault();
    const next: Record<string, string> = {};
    if (action.trim()) next.action = action.trim();
    if (resource.trim()) next.resource = resource.trim();
    if (limit !== "100") next.limit = limit;
    setParams(next);
  }
  function clear() {
    setAction(""); setResource(""); setLimit("100"); setDecision("");
    setParams({});
  }
  const toggle = (id: string) => setOpen((s) => {
    const n = new Set(s);
    if (n.has(id)) n.delete(id); else n.add(id);
    return n;
  });

  const rows: AuditEntry[] = (q.data?.entries ?? []).filter((r) => !decision || r.decision === decision);
  const filtered = Boolean(applied.action || applied.resource);

  return (
    <div className="stack-lg">
      <Card>
        <form className="form" onSubmit={apply} noValidate>
          <div className="form-row audit-filters">
            <TextField label="Action" list="audit-actions" value={action} onChange={(e) => setAction(e.target.value)} placeholder="e.g. tenant:admin" hint="Exact match. Actions are permission names." />
            <TextField label="Resource ID" value={resource} onChange={(e) => setResource(e.target.value)} placeholder="e.g. a task or key ID" hint="Exact match." />
            <SelectField label="Rows" value={limit} onChange={(e) => setLimit(e.target.value)} options={LIMITS.map((l) => ({ value: l, label: `Newest ${l}` }))} />
          </div>
          <datalist id="audit-actions">{ALL_PERMISSIONS.map((p) => <option key={p} value={p} />)}</datalist>
          <div className="form-actions">
            <Button type="submit" variant="primary">Apply filters</Button>
            <Button variant="quiet" onClick={clear}>Clear filters</Button>
          </div>
        </form>
      </Card>

      <Segmented<DecisionFilter>
        label="Decision"
        value={decision}
        options={[{ value: "", label: "All" }, { value: "allowed", label: "Allowed" }, { value: "denied", label: "Denied" }]}
        onChange={setDecision}
      />

      {q.isPending ? <Skeleton lines={6} /> : q.isError ? (
        <ErrorNotice error={q.error} title="Could not load the audit log" onRetry={() => q.refetch()} />
      ) : rows.length === 0 ? (
        <Empty icon={<ScrollText aria-hidden />} title={filtered || decision ? "No entries match these filters" : "No audit entries yet"}>
          {filtered || decision ? "Try a broader filter or clear them." : "Every allowed and denied permission check is written here."}
        </Empty>
      ) : (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">When</th><th scope="col">Action</th><th scope="col">Decision</th><th scope="col">Actor</th>
                <th scope="col">Resource</th><th scope="col">Reason</th><th scope="col"><span className="visually-hidden">Detail</span></th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => {
                const isOpen = open.has(r.id);
                return (
                  <Fragment key={r.id}>
                    <tr>
                      <td className="small muted" style={{ whiteSpace: "nowrap" }}><Time iso={r.created_at} /></td>
                      <td><span className="chip">{r.action}</span></td>
                      <td><DecisionBadge decision={r.decision} /></td>
                      <td className="small" style={{ overflowWrap: "anywhere" }}>
                        {r.actor_user_id ? (emailOf.get(r.actor_user_id) ?? <Id value={r.actor_user_id} />) : <span className="muted">System</span>}
                      </td>
                      <td className="small">
                        <span className="row" style={{ gap: 6 }}>
                          <span>{r.resource_type || "—"}</span>
                          {r.resource_id && <Id value={r.resource_id} />}
                        </span>
                      </td>
                      <td className="small"><span className="reason truncate" title={r.reason}>{r.reason || "—"}</span></td>
                      <td className="actions">
                        <Button
                          size="sm"
                          variant="quiet"
                          aria-expanded={isOpen}
                          aria-controls={`audit-${r.id}`}
                          icon={isOpen ? <ChevronDown size={14} aria-hidden /> : <ChevronRight size={14} aria-hidden />}
                          onClick={() => toggle(r.id)}
                        >
                          {isOpen ? "Hide detail" : "Show detail"}
                        </Button>
                      </td>
                    </tr>
                    {isOpen && (
                      <tr className="audit-detail" id={`audit-${r.id}`}>
                        <td colSpan={7}>
                          <div className="stack" style={{ gap: 8 }}>
                            {r.reason && <p className="small" style={{ overflowWrap: "anywhere" }}><strong>Reason:</strong> {r.reason}</p>}
                            <CodeView value={{ detail: r.detail, resource_type: r.resource_type, resource_id: r.resource_id, actor_user_id: r.actor_user_id, correlation_id: r.correlation_id, id: r.id, created_at: r.created_at }} />
                          </div>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {q.data && <p className="meta">Showing {rows.length} of the newest {q.data.entries.length} entries{decision ? `, ${decision} only` : ""}. Refreshes every 15 seconds.</p>}
    </div>
  );
}

// ---------------------------------------------------------------- tenant

function TenantTab() {
  const t = useQuery({ queryKey: ["admin", "tenant"], queryFn: currentTenant });
  return (
    <div className="grid grid-2" style={{ alignItems: "start" }}>
      <Card title="This tenant">
        {t.isPending ? <Skeleton lines={4} /> : t.isError ? (
          <ErrorNotice error={t.error} title="Could not load the tenant" onRetry={() => t.refetch()} />
        ) : (
          <dl className="kv">
            <dt>Name</dt><dd>{t.data.name}</dd>
            <dt>Slug</dt><dd><span className="chip">{t.data.slug}</span></dd>
            <dt>ID</dt><dd><code style={{ overflowWrap: "anywhere" }}>{t.data.id}</code><CopyButton text={t.data.id} label="Copy tenant ID" /></dd>
            <dt>Status</dt><dd>{t.data.active ? <StatusBadge status="active" /> : <StatusBadge status="inactive" label="Inactive" />}</dd>
          </dl>
        )}
      </Card>
      <Card title="New tenants">
        <div className="stack">
          <p className="small">
            New tenants are created only from the command line, on purpose. A tenant admin works inside one tenant; letting them create sibling tenants would break the isolation between tenants.
          </p>
          <CodeView value={'praxis tenant-create <slug> --name "<display name>"'} />
          <p className="meta">The command runs as the system principal. Give the new tenant its first admin with <code>praxis user-create</code> and <code>praxis key-issue</code>.</p>
        </div>
      </Card>
    </div>
  );
}
