import { useQuery, useQueryClient } from "@tanstack/react-query";
import { BookOpen, Check, CircleDashed, Loader2, Upload, XCircle } from "lucide-react";
import { type DragEvent, type ReactNode, useRef, useState } from "react";
import { errorMessage } from "@/api/client";
import { listAttachments, uploadAttachment } from "@/api/endpoints";
import { useAuth } from "@/auth/AuthContext";
import {
  Button, Card, CopyButton, Empty, ErrorNotice, Id, Notice, PageHeader, Skeleton, StatusBadge, Time, formatBytes,
} from "@/components/ui";
import "@/styles/pages/knowledge.css";

// The server picks a parser from the upload's content type, and browsers
// report that inconsistently (a .csv can arrive as application/vnd.ms-excel,
// a .md or .log with no type at all). So the type is set here from the
// extension, using the same table as praxis/ingestion/parsers/archive_parser.py.
const MIME_BY_EXT: Record<string, { mime: string; label: string }> = {
  csv: { mime: "text/csv", label: "CSV" },
  xlsx: { mime: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", label: "XLSX" },
  pdf: { mime: "application/pdf", label: "PDF" },
  docx: { mime: "application/vnd.openxmlformats-officedocument.wordprocessingml.document", label: "DOCX" },
  pptx: { mime: "application/vnd.openxmlformats-officedocument.presentationml.presentation", label: "PPTX" },
  html: { mime: "text/html", label: "HTML" },
  htm: { mime: "text/html", label: "HTML" },
  txt: { mime: "text/plain", label: "Text" },
  md: { mime: "text/markdown", label: "Markdown" },
  markdown: { mime: "text/markdown", label: "Markdown" },
  json: { mime: "application/json", label: "JSON" },
  xml: { mime: "application/xml", label: "XML" },
  log: { mime: "text/x-log", label: "Log" },
  py: { mime: "text/x-python", label: "Python" },
  eml: { mime: "message/rfc822", label: "Email" },
  png: { mime: "image/png", label: "PNG" },
  jpg: { mime: "image/jpeg", label: "JPEG" },
  jpeg: { mime: "image/jpeg", label: "JPEG" },
  zip: { mime: "application/zip", label: "ZIP" },
};
const ACCEPT = Object.keys(MIME_BY_EXT).map((e) => `.${e}`).join(",");
const TYPE_LIST = "CSV, XLSX, PDF, DOCX, PPTX, HTML, TXT, Markdown, JSON, XML, log, Python, email (.eml), PNG, JPEG and ZIP";

const LABEL_BY_MIME: Record<string, string> = {
  ...Object.fromEntries(Object.values(MIME_BY_EXT).map((v) => [v.mime, v.label])),
  "text/xml": "XML",
};
function typeLabel(mime: string) {
  return LABEL_BY_MIME[mime] ?? mime;
}

function extensionOf(name: string) {
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(dot + 1).toLowerCase() : "";
}

type UploadState = "queued" | "uploading" | "done" | "failed";
interface UploadItem {
  key: number;
  file: File;
  state: UploadState;
  detail?: string;
  attachmentId?: string;
  retryable?: boolean;
}

const UPLOAD_BADGE: Record<UploadState, { tone: string; label: string; icon: ReactNode }> = {
  queued: { tone: "", label: "Queued", icon: <CircleDashed aria-hidden /> },
  uploading: { tone: "live", label: "Uploading and indexing", icon: <Loader2 className="spin" aria-hidden /> },
  done: { tone: "ok", label: "Indexed", icon: <Check aria-hidden /> },
  failed: { tone: "bad", label: "Failed", icon: <XCircle aria-hidden /> },
};

let nextKey = 1;

function Uploader() {
  const qc = useQueryClient();
  const inputRef = useRef<HTMLInputElement>(null);
  const chain = useRef<Promise<void>>(Promise.resolve());
  const [items, setItems] = useState<UploadItem[]>([]);
  const [over, setOver] = useState(false);

  const patch = (key: number, change: Partial<UploadItem>) =>
    setItems((all) => all.map((i) => (i.key === key ? { ...i, ...change } : i)));

  async function uploadOne(item: UploadItem) {
    const known = MIME_BY_EXT[extensionOf(item.file.name)];
    if (!known) return;
    patch(item.key, { state: "uploading", detail: undefined });
    try {
      const typed = new File([item.file], item.file.name, { type: known.mime, lastModified: item.file.lastModified });
      const res = await uploadAttachment(typed);
      patch(item.key, { state: "done", attachmentId: res.attachment_id, detail: undefined });
      qc.invalidateQueries({ queryKey: ["attachments"] });
    } catch (err) {
      patch(item.key, { state: "failed", detail: errorMessage(err), retryable: true });
    }
  }

  // One file at a time: each upload is parsed and embedded inside its request.
  function enqueue(batch: UploadItem[]) {
    chain.current = chain.current.then(async () => {
      for (const item of batch) await uploadOne(item);
    });
  }

  function addFiles(list: FileList | File[]) {
    const files = Array.from(list);
    if (!files.length) return;
    const batch: UploadItem[] = files.map((file) => {
      const ext = extensionOf(file.name);
      const known = MIME_BY_EXT[ext];
      return known
        ? { key: nextKey++, file, state: "queued" as const }
        : {
            key: nextKey++, file, state: "failed" as const, retryable: false,
            detail: ext ? `Praxis cannot read .${ext} files. Accepted: ${TYPE_LIST}.` : `This file has no extension, so its type is unknown. Accepted: ${TYPE_LIST}.`,
          };
    });
    setItems((all) => [...batch, ...all]);
    enqueue(batch.filter((i) => i.state === "queued"));
  }

  function retry(item: UploadItem) {
    patch(item.key, { state: "queued", detail: undefined });
    enqueue([{ ...item, state: "queued" }]);
  }

  function onDrag(e: DragEvent<HTMLDivElement>, entering: boolean) {
    e.preventDefault();
    if (entering) setOver(true);
    else if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setOver(false);
  }

  const active = items.some((i) => i.state === "queued" || i.state === "uploading");
  const isFinished = (i: UploadItem) => i.state === "done" || i.state === "failed";
  const finished = items.filter(isFinished).length;
  const counts = {
    done: items.filter((i) => i.state === "done").length,
    failed: items.filter((i) => i.state === "failed").length,
  };

  return (
    <Card title="Upload files">
      <div className="stack">
        <div
          className="dropzone"
          data-over={over}
          onDragEnter={(e) => onDrag(e, true)}
          onDragOver={(e) => onDrag(e, true)}
          onDragLeave={(e) => onDrag(e, false)}
          onDrop={(e) => {
            e.preventDefault();
            setOver(false);
            addFiles(e.dataTransfer.files);
          }}
        >
          <Upload className="dropzone-icon" aria-hidden />
          <p><strong>Drop files here</strong> <span className="muted">or</span></p>
          <Button variant="primary" icon={<Upload size={16} aria-hidden />} onClick={() => inputRef.current?.click()}>Choose files</Button>
          <p className="meta types">Accepted: {TYPE_LIST}. You can add several at once; they upload one after another.</p>
          <input
            ref={inputRef}
            type="file"
            multiple
            accept={ACCEPT}
            className="visually-hidden"
            tabIndex={-1}
            aria-label="Files to upload"
            onChange={(e) => {
              if (e.target.files) addFiles(e.target.files);
              e.target.value = "";
            }}
          />
        </div>

        {items.length > 0 && (
          <div className="stack" style={{ gap: 8 }}>
            <div className="row">
              <span className="small" aria-live="polite">
                {active ? `Uploading ${items.filter((i) => i.state === "uploading" || i.state === "queued").length} file(s)…` : `${counts.done} indexed${counts.failed ? `, ${counts.failed} failed` : ""}.`}
              </span>
              <span style={{ flex: 1 }} />
              {finished > 0 && (
                <Button size="sm" variant="quiet" onClick={() => setItems((all) => all.filter((i) => !isFinished(i)))}>
                  Clear finished uploads
                </Button>
              )}
            </div>
            <ul className="upload-list" aria-label="Uploads">
              {items.map((item) => {
                const b = UPLOAD_BADGE[item.state];
                return (
                  <li key={item.key}>
                    <div className="upload-row">
                      <span className="name">{item.file.name} <span className="meta">· {formatBytes(item.file.size)}</span></span>
                      <span className="row" style={{ gap: 8 }}>
                        <span className={`badge ${b.tone}`}>{b.icon}{b.label}</span>
                        {item.state === "failed" && item.retryable && (
                          <Button size="sm" onClick={() => retry(item)}>Retry upload</Button>
                        )}
                      </span>
                      {item.detail && <span className={`detail ${item.state === "failed" ? "bad" : ""}`} role={item.state === "failed" ? "alert" : undefined}>{item.detail}</span>}
                      {item.attachmentId && (
                        <span className="detail row" style={{ gap: 4 }}>Attachment ID <Id value={item.attachmentId} /><CopyButton text={item.attachmentId} label="Copy attachment ID" /></span>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          </div>
        )}
      </div>
    </Card>
  );
}

const LIMIT = 100;

function FileTable() {
  const q = useQuery({ queryKey: ["attachments"], queryFn: () => listAttachments(LIMIT), staleTime: 60_000 });
  if (q.isPending) return <Skeleton lines={5} />;
  if (q.isError) return <ErrorNotice error={q.error} title="Could not load your files" onRetry={() => q.refetch()} />;
  const rows = q.data.attachments;
  if (rows.length === 0) {
    return (
      <Empty icon={<BookOpen aria-hidden />} title="No files yet">
        Upload a spreadsheet, document or text file above. Once indexed, tasks and conversations can use it.
      </Empty>
    );
  }
  return (
    <div className="stack" style={{ gap: 8 }}>
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr>
              <th scope="col">Name</th>
              <th scope="col">Type</th>
              <th scope="col" className="num">Size</th>
              <th scope="col">Status</th>
              <th scope="col">Uploaded</th>
              <th scope="col">Attachment ID</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((a) => (
              <tr key={a.id}>
                <td style={{ maxWidth: 360 }}><span className="truncate" style={{ display: "block", fontWeight: 500 }} title={a.source}>{a.source}</span></td>
                <td className="small muted" title={a.mime_type}>{typeLabel(a.mime_type)}</td>
                <td className="num small">{formatBytes(a.size_bytes)}</td>
                <td><StatusBadge status={a.status} /></td>
                <td className="small muted"><Time iso={a.uploaded_at} /></td>
                <td><span className="row" style={{ gap: 4, flexWrap: "nowrap" }}><Id value={a.id} /><CopyButton text={a.id} label={`Copy attachment ID of ${a.source}`} /></span></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.length >= LIMIT && <p className="meta">Showing the latest {LIMIT} files.</p>}
    </div>
  );
}

export default function Knowledge() {
  const { can } = useAuth();
  const canUpload = can("attachment:upload");
  const canRead = can("attachment:read");
  return (
    <>
      <PageHeader
        eyebrow="Know"
        title="Knowledge"
        lead="Indexed files can be searched and queried by tasks and conversations: text is split into searchable passages, and spreadsheets become tables Praxis can run exact SQL over."
      />
      <div className="stack-lg">
        {canUpload ? <Uploader /> : <Notice tone="warn" title="Your role cannot upload files">Ask an operator or admin to upload, or for the attachment:upload permission.</Notice>}
        <section className="stack" aria-labelledby="files-heading">
          <h2 id="files-heading" style={{ fontSize: "var(--fs-lead)", lineHeight: "var(--lh-lead)" }}>Your files</h2>
          {canRead ? <FileTable /> : <Notice tone="warn" title="Your role cannot list files">Listing uploaded files needs the attachment:read permission.</Notice>}
        </section>
      </div>
    </>
  );
}
