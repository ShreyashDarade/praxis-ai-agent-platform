import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { Code2 } from "lucide-react";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { ApiError, errorMessage } from "@/api/client";
import { codeCreateSession, codeSession, codeSessions } from "@/api/endpoints";
import type { CodeSession } from "@/api/types";
import {
  Button, Card, Empty, ErrorNotice, Notice, PageHeader, SelectField, Skeleton, StatusBadge, TextField,
} from "@/components/ui";
import { CODE_MODES, CodeGate, modeLabel } from "./shared";
import "@/styles/pages/code.css";
import { CodeSubNav } from "./Workspace";

// GET /code/v1/sessions returns bare session ids today (SessionManager.list); accept objects too.
type SessionEntry = string | CodeSession;

export default function CodeHome() {
  return (
    <>
      <PageHeader
        eyebrow="Build"
        title="Code"
        accent="sessions"
        lead="The praxis code runtime: an agent that reads and edits files and runs commands in a server-side workspace, asking you before anything it may not do on its own."
      />
      <CodeSubNav />
      <CodeGate>
        <div className="split">
          <SessionList />
          <StartSession />
        </div>
      </CodeGate>
    </>
  );
}

function SessionList() {
  const list = useQuery({ queryKey: ["code", "sessions"], queryFn: codeSessions, refetchInterval: 15_000 });
  const ids = ((list.data?.sessions ?? []) as SessionEntry[]).map((e) => (typeof e === "string" ? e : e.id));
  const details = useQueries({
    queries: ids.map((id) => ({ queryKey: ["code", "session", id], queryFn: () => codeSession(id), refetchInterval: 15_000 })),
  });

  if (list.isPending) return <Skeleton lines={5} />;
  if (list.isError) return <ErrorNotice error={list.error} title="Could not load code sessions" onRetry={() => list.refetch()} />;
  if (ids.length === 0) {
    return (
      <Empty icon={<Code2 aria-hidden />} title="No open sessions">
        Start one with the form. Sessions close by themselves after a period without use.
      </Empty>
    );
  }
  return (
    <div className="table-wrap">
      <table className="table">
        <thead>
          <tr>
            <th scope="col">Session</th><th scope="col">Working directory</th><th scope="col">Mode</th>
            <th scope="col">Status</th><th scope="col" className="num">Messages</th><th scope="col" className="num">Tokens in / out</th>
          </tr>
        </thead>
        <tbody>
          {ids.map((id, i) => {
            const d = details[i];
            const s = d?.data;
            return (
              <tr key={id}>
                <td><Link className="row-link" to={`/code/${encodeURIComponent(id)}`} title={id}>{s?.title || (id.length > 14 ? `${id.slice(0, 12)}…` : id)}</Link></td>
                <td className="code-cwd-cell"><span className="code-cwd">{s?.cwd ?? (d?.isError ? <span className="muted">Could not load</span> : "…")}</span></td>
                <td className="small">{s ? modeLabel(s.mode) : "—"}</td>
                <td>{s ? (s.busy ? <StatusBadge status="running" label="Running a turn" /> : <StatusBadge status="idle" label="Idle" />) : "—"}</td>
                <td className="num small">{s?.messages ?? "—"}</td>
                <td className="num small">{s?.usage ? `${s.usage.input_tokens.toLocaleString()} / ${s.usage.output_tokens.toLocaleString()}` : "—"}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function StartSession() {
  const navigate = useNavigate();
  const qc = useQueryClient();
  // A praxis://open?path=... link only fills in the folder; nothing starts until you click.
  const [params] = useSearchParams();
  const [cwd, setCwd] = useState(params.get("path") ?? "");
  const startRef = useRef<HTMLButtonElement>(null);
  useEffect(() => { if (params.get("path")) startRef.current?.focus(); }, [params]);
  const [mode, setMode] = useState("default");
  const [errors, setErrors] = useState<{ cwd?: string; form?: string }>({});

  const create = useMutation({
    mutationFn: () => codeCreateSession({ cwd: cwd.trim() || null, mode }),
    onSuccess: (s) => {
      qc.invalidateQueries({ queryKey: ["code", "sessions"] });
      navigate(`/code/${encodeURIComponent(s.id)}`);
    },
    onError: (err) => {
      if (err instanceof ApiError && err.status === 403 && err.detail.includes("allowed_cwd_roots")) {
        setErrors({ cwd: `This folder is outside the folders the server allows: ${err.detail}` });
      } else if (err instanceof ApiError && err.status === 400 && err.detail.startsWith("cwd")) {
        setErrors({ cwd: `${err.detail.charAt(0).toUpperCase()}${err.detail.slice(1)}.` });
      } else if (err instanceof ApiError && err.status === 429) {
        setErrors({ form: `The server has reached its session limit (${err.detail}). Delete an unused session and try again.` });
      } else {
        setErrors({ form: errorMessage(err) });
      }
    },
  });

  function submit(e: FormEvent) {
    e.preventDefault();
    setErrors({});
    create.mutate();
  }

  const help = CODE_MODES.find((m) => m.value === mode)?.help;
  return (
    <Card title="Start a session">
      <form className="form" onSubmit={submit} noValidate>
        <TextField
          label="Working directory (optional)"
          value={cwd}
          onChange={(e) => setCwd(e.target.value)}
          error={errors.cwd}
          placeholder="e.g. /srv/projects/api"
          hint="A folder on the server. Leave empty for the server's workspace. The server refuses folders outside its allowed roots."
          spellCheck={false}
          autoComplete="off"
        />
        <SelectField
          label="Permission mode"
          value={mode}
          onChange={(e) => setMode(e.target.value)}
          options={CODE_MODES.map(({ value, label }) => ({ value, label }))}
          hint={help}
        />
        {errors.form && <Notice tone="bad" title="The session did not start">{errors.form}</Notice>}
        <div className="form-actions">
          <Button ref={startRef} type="submit" variant="primary" busy={create.isPending}>Start session</Button>
        </div>
      </form>
    </Card>
  );
}
