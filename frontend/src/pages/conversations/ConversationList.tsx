import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { MessagesSquare, Plus } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Link, useNavigate } from "react-router";
import { errorMessage } from "@/api/client";
import { createConversation, listConversations } from "@/api/endpoints";
import type { Conversation } from "@/api/types";
import { useAuth } from "@/auth/AuthContext";
import { Button, Dialog, Empty, ErrorNotice, Notice, PageHeader, Skeleton, TextField, Time } from "@/components/ui";

const TITLE_MAX = 512;
const FORM_ID = "start-conversation-form";

function conversationTitle(c: Pick<Conversation, "title"> | undefined): string {
  return c?.title?.trim() || "Untitled conversation";
}

function StartConversationDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [title, setTitle] = useState("");
  const [connector, setConnector] = useState("");
  const [titleError, setTitleError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const create = useMutation({
    mutationFn: () => createConversation(title.trim(), connector.trim() || null),
    onSuccess: (c) => {
      qc.invalidateQueries({ queryKey: ["conversations"] });
      close();
      navigate(`/conversations/${c.id}`);
    },
    onError: (err) => setError(errorMessage(err)),
  });

  function close() {
    setTitle("");
    setConnector("");
    setTitleError(null);
    setError(null);
    onClose();
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    const t = title.trim();
    if (!t) { setTitleError("Give the conversation a title."); return; }
    if (t.length > TITLE_MAX) { setTitleError(`Keep the title under ${TITLE_MAX} characters (it has ${t.length}).`); return; }
    setTitleError(null);
    setError(null);
    create.mutate();
  }

  return (
    <Dialog
      open={open}
      onClose={close}
      title="Start a conversation"
      footer={
        <>
          <Button variant="quiet" onClick={close}>Cancel</Button>
          <Button type="submit" form={FORM_ID} variant="primary" busy={create.isPending}>Start conversation</Button>
        </>
      }
    >
      <form id={FORM_ID} className="form" onSubmit={submit} noValidate>
        <p className="small muted">A conversation keeps its history, so a follow-up such as "now group that by region" knows what came before.</p>
        <TextField
          label="Title"
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          error={titleError}
          placeholder="e.g. Failed health checks this week"
        />
        <TextField
          label="Connector (optional)"
          value={connector}
          onChange={(e) => setConnector(e.target.value)}
          hint="The data source this conversation is about, e.g. postgres. Follow-ups then need not name it."
        />
        {error && <Notice tone="bad" title="Could not start the conversation">{error}</Notice>}
      </form>
    </Dialog>
  );
}

export default function ConversationList() {
  const { can } = useAuth();
  const [open, setOpen] = useState(false);
  const q = useQuery({ queryKey: ["conversations"], queryFn: listConversations, refetchInterval: 15_000 });
  const canCreate = can("task:create");

  const rows = q.data
    ? [...q.data.conversations].sort((a, b) => (b.updated_at ?? "").localeCompare(a.updated_at ?? ""))
    : [];

  return (
    <>
      <PageHeader
        eyebrow="Run"
        title="Conversations"
        lead="Threads you can keep talking to. Each message runs as a task, and the reply shows what it rests on and what it could not do."
        actions={canCreate && <Button variant="primary" icon={<Plus size={16} aria-hidden />} onClick={() => setOpen(true)}>Start conversation</Button>}
      />
      {q.isPending ? <Skeleton lines={6} /> : q.isError ? (
        <ErrorNotice error={q.error} title="Could not load conversations" onRetry={() => q.refetch()} />
      ) : rows.length === 0 ? (
        <Empty
          icon={<MessagesSquare aria-hidden />}
          title="No conversations yet"
          action={canCreate ? <Button variant="primary" onClick={() => setOpen(true)}>Start conversation</Button> : undefined}
        >
          {canCreate ? "Start one to ask a question and follow up on the answer." : "Your role can read conversations but cannot start one."}
        </Empty>
      ) : (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr><th scope="col">Title</th><th scope="col">Connector</th><th scope="col">Started</th><th scope="col">Last activity</th></tr>
            </thead>
            <tbody>
              {rows.map((c) => (
                <tr key={c.id}>
                  <td style={{ maxWidth: 520 }}>
                    <Link className="row-link truncate" style={{ display: "block" }} to={`/conversations/${c.id}`}>{conversationTitle(c)}</Link>
                  </td>
                  <td className="small">{c.connector_name ? <span className="chip">{c.connector_name}</span> : <span className="muted">Any</span>}</td>
                  <td className="small muted"><Time iso={c.created_at} /></td>
                  <td className="small muted"><Time iso={c.updated_at} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {canCreate && <StartConversationDialog open={open} onClose={() => setOpen(false)} />}
    </>
  );
}
