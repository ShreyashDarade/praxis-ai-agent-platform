// Workspace file browser and editor for a code session (list, open, edit, save).
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Check, File, Folder, FolderUp } from "lucide-react";
import { type KeyboardEvent, useState } from "react";
import { ApiError, errorMessage } from "@/api/client";
import { codeFiles, codeReadFile, codeWriteFile } from "@/api/endpoints";
import { useToast } from "@/components/toast";
import { Button, Card, Dialog, ErrorNotice, Notice, Skeleton, TextArea, formatBytes } from "@/components/ui";

export const joinPath = (dir: string, name: string) => (dir === "." ? name : `${dir}/${name}`);

function readError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 413) return "This file is larger than the runtime's file size limit (tools.max_file_bytes), so it cannot open here.";
    if (err.status === 415) return "This is a binary file. Only text files open in the editor.";
    if (err.status === 404) return "File not found. It may have been moved or deleted.";
    if (err.status === 403) return `The session's permission rules do not allow reading this path (${err.detail}).`;
  }
  return errorMessage(err);
}

function saveError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 409) return "The agent is running a turn. Save again when it finishes.";
    if (err.status === 403) return `The session's permission rules refused this write (${err.detail}).`;
    if (err.status === 413) return "The file is larger than the server accepts in one request.";
  }
  return errorMessage(err);
}

interface OpenFile { path: string; original: string; draft: string }

export function FileBrowser({ sessionId, cwd }: { sessionId: string; cwd: string }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [dir, setDir] = useState(".");
  const [file, setFile] = useState<OpenFile | null>(null);
  const [loadErr, setLoadErr] = useState<{ path: string; message: string } | null>(null);
  const [saveErr, setSaveErr] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<{ next: string | null } | null>(null);
  const files = useQuery({ queryKey: ["code", "files", sessionId, dir], queryFn: () => codeFiles(sessionId, dir) });
  const rootName = cwd.split(/[\\/]/).filter(Boolean).pop() ?? "workspace";
  const segments = dir === "." ? [] : dir.split("/");
  const dirty = Boolean(file && file.draft !== file.original);

  const read = useMutation({
    mutationFn: (path: string) => codeReadFile(sessionId, path),
    onSuccess: (d, path) => { setFile({ path, original: d.content, draft: d.content }); setLoadErr(null); setSaveErr(null); },
    onError: (err, path) => setLoadErr({ path, message: readError(err) }),
  });
  const save = useMutation({
    mutationFn: (v: { path: string; content: string }) => codeWriteFile(sessionId, v.path, v.content),
    onSuccess: (_d, v) => {
      setFile((f) => (f && f.path === v.path ? { ...f, original: v.content } : f));
      setSaveErr(null);
      toast({ tone: "ok", title: `Saved ${v.path}` });
      qc.invalidateQueries({ queryKey: ["code", "files", sessionId] });
    },
    onError: (err) => setSaveErr(saveError(err)),
  });

  function openFile(path: string) {
    if (dirty && file && path !== file.path) { setConfirm({ next: path }); return; }
    read.mutate(path);
  }
  function closeFile() {
    if (dirty) { setConfirm({ next: null }); return; }
    setFile(null); setSaveErr(null);
  }
  function doSave() {
    if (file && dirty && !save.isPending) save.mutate({ path: file.path, content: file.draft });
  }
  function onEditorKey(e: KeyboardEvent<HTMLTextAreaElement>) {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); doSave(); }
  }

  return (
    <>
      <Card title="Files" actions={<Button size="sm" variant="quiet" onClick={() => files.refetch()} busy={files.isFetching}>Reload list</Button>}>
        <div className="stack" style={{ gap: 12 }}>
          <nav className="crumbs" aria-label="Folder path">
            <button type="button" onClick={() => setDir(".")} aria-current={dir === "." ? "location" : undefined}>{rootName}</button>
            {segments.map((seg, i) => {
              const target = segments.slice(0, i + 1).join("/");
              return (
                <span key={target} style={{ display: "contents" }}>
                  <span className="sep" aria-hidden>/</span>
                  <button type="button" onClick={() => setDir(target)} aria-current={target === dir ? "location" : undefined}>{seg}</button>
                </span>
              );
            })}
          </nav>
          {files.isPending ? <Skeleton lines={5} /> : files.isError ? (
            <ErrorNotice error={files.error} title="Could not list this folder" onRetry={() => files.refetch()} />
          ) : (
            <ul className="file-list" aria-label={`Contents of ${dir === "." ? rootName : dir}`}>
              {dir !== "." && (
                <li>
                  <button type="button" className="file-row" onClick={() => setDir(segments.slice(0, -1).join("/") || ".")}>
                    <FolderUp aria-hidden /><span className="name">Up one folder</span>
                  </button>
                </li>
              )}
              {files.data.entries.length === 0 && <li className="muted small" style={{ padding: 12 }}>This folder is empty.</li>}
              {files.data.entries.map((e) => {
                const path = joinPath(dir, e.name);
                return (
                  <li key={e.name}>
                    <button
                      type="button"
                      className="file-row"
                      aria-current={!e.dir && file?.path === path ? "true" : undefined}
                      onClick={() => (e.dir ? setDir(path) : openFile(path))}
                    >
                      {e.dir ? <Folder aria-hidden /> : <File aria-hidden />}
                      <span className="name">{e.name}{e.dir ? "/" : ""}</span>
                      {e.dir ? <span className="visually-hidden">folder</span> : e.size !== null && <span className="size">{formatBytes(e.size)}</span>}
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </Card>

      {(file || read.isPending || loadErr) && (
        <Card className="editor">
          <div className="stack" style={{ gap: 12 }}>
            {read.isPending ? <Skeleton lines={6} /> : loadErr && (!file || loadErr.path !== file.path) ? (
              <Notice tone="bad" title={`Could not open ${loadErr.path}`}>{loadErr.message}</Notice>
            ) : file && (
              <>
                <div className="editor-head">
                  <span className="path">{file.path}</span>
                  {dirty ? <span className="badge warn"><AlertTriangle aria-hidden />Unsaved changes</span> : <span className="badge"><Check aria-hidden />Saved</span>}
                </div>
                <TextArea
                  label={`Contents of ${file.path}`}
                  code
                  value={file.draft}
                  onChange={(e) => setFile({ ...file, draft: e.target.value })}
                  onKeyDown={onEditorKey}
                  error={saveErr}
                  hint="Ctrl+S or ⌘+S saves. Saving goes through the session's write rules, as if the agent wrote the file."
                  rows={18}
                  wrap="off"
                />
                <div className="form-actions">
                  <Button variant="primary" onClick={doSave} busy={save.isPending} disabled={!dirty}>Save file</Button>
                  {dirty && <Button variant="quiet" onClick={() => { setFile({ ...file, draft: file.original }); setSaveErr(null); }}>Revert changes</Button>}
                  <Button variant="quiet" onClick={closeFile}>Close file</Button>
                </div>
              </>
            )}
          </div>
        </Card>
      )}

      {confirm && file && (
        <Dialog
          open
          onClose={() => setConfirm(null)}
          title={`Discard changes to ${file.path}?`}
          footer={
            <>
              <Button variant="quiet" onClick={() => setConfirm(null)}>Keep editing</Button>
              <Button
                variant="danger"
                onClick={() => {
                  const next = confirm.next;
                  setConfirm(null);
                  setSaveErr(null);
                  if (next) read.mutate(next); else setFile(null);
                }}
              >
                Discard changes
              </Button>
            </>
          }
        >
          <p className="small">Your edits to this file have not been saved. They will be lost.</p>
        </Dialog>
      )}
    </>
  );
}

// ------------------------------------------------------------------ chat

