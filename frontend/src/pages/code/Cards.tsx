// Cards for what the agent hands the user directly: messages, files, findings,
// artifacts, workflow runs, goals, messages from other agents, auto-mode verdicts.
import { Bot, ExternalLink, FileDown, Flag, ListChecks, MessageSquare, ShieldCheck, Workflow, XCircle } from "lucide-react";
import { useEffect } from "react";
import { errorMessage } from "@/api/client";
import { codeArtifactUrl, codeReadFile } from "@/api/endpoints";
import { useToast } from "@/components/toast";
import { formatBytes } from "@/components/ui";
import type { CardItem } from "./model";
import { Markdown } from "./Transcript";

async function download(sessionId: string, path: string) {
  const file = await codeReadFile(sessionId, path);
  const url = URL.createObjectURL(new Blob([file.content], { type: "application/octet-stream" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = path.split("/").pop() || "file";
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function CardView({ item, sessionId }: { item: CardItem; sessionId: string }) {
  const toast = useToast();
  switch (item.card) {
    case "message":
      return (
        <div className={`agent-card message ${item.level || "info"}`} role="note">
          <MessageSquare size={15} aria-hidden />
          <div className="grow"><Markdown text={item.text ?? ""} /></div>
        </div>
      );
    case "file":
      return (
        <div className="agent-card file">
          <FileDown size={15} aria-hidden />
          <div className="grow">
            <div className="mono small">{item.path}</div>
            {item.text && <div className="meta small">{item.text}</div>}
          </div>
          <span className="meta small">{formatBytes(item.size ?? 0)}</span>
          <button type="button" className="btn btn-sm btn-quiet"
            onClick={() => download(sessionId, item.path ?? "").catch((e) => toast({ tone: "bad", title: "Download failed", detail: errorMessage(e) }))}>
            Download
          </button>
        </div>
      );
    case "findings":
      return (
        <div className="agent-card findings">
          <ListChecks size={15} aria-hidden />
          <div className="grow">
            <strong className="small">{item.findings?.length ?? 0} finding{item.findings?.length === 1 ? "" : "s"}</strong>
            <ol className="finding-list">
              {(item.findings ?? []).map((f, i) => (
                <li key={i} className={`finding ${f.severity ?? ""}`}>
                  <span className="mono small">{f.file}{f.line ? `:${f.line}` : ""}</span>
                  {f.severity && <span className={`badge ${f.severity === "important" ? "bad" : "neutral"}`}>{f.severity.replace("_", " ")}</span>}
                  <div className="small">{f.summary}</div>
                  {f.failure_scenario && <div className="meta small">{f.failure_scenario}</div>}
                </li>
              ))}
            </ol>
          </div>
        </div>
      );
    case "artifact":
      return (
        <div className="agent-card artifact">
          <ExternalLink size={15} aria-hidden />
          <div className="grow"><strong className="small">{item.title}</strong> <span className="meta small">version {item.version}</span></div>
          <a className="btn btn-sm btn-quiet" href={codeArtifactUrl(item.url ?? "")} target="_blank" rel="noreferrer noopener">Open page</a>
        </div>
      );
    case "workflow":
      return (
        <div className={`agent-card workflow ${item.status}`}>
          <Workflow size={15} aria-hidden />
          <div className="grow small">
            <strong>Workflow {item.title}</strong>{" "}
            <span className="meta">{item.status === "running" ? "running" : item.status} · {item.agents ?? 0} agent{item.agents === 1 ? "" : "s"}</span>
            {item.phases && item.phases.length > 0 && <div className="meta small">{item.phases.join(" → ")}</div>}
          </div>
        </div>
      );
    case "goal":
      return (
        <div className="agent-card goal"><Flag size={15} aria-hidden />
          <div className="grow small">Goal {item.status === "active" ? "set" : item.status}: <strong>{item.text}</strong></div>
        </div>
      );
    case "agent_message":
      return (
        <div className="agent-card agent-msg"><Bot size={15} aria-hidden />
          <div className="grow small"><strong>{item.title}</strong> says: {item.text}</div>
        </div>
      );
    case "ended":
      return (
        <div className="agent-card ended"><XCircle size={15} aria-hidden />
          <div className="grow small">The agent ended this conversation: {item.text}. Start a new session to continue.</div>
        </div>
      );
    case "auto":
      return (
        <div className={`turn-note ${item.status === "deny" ? "bad" : item.status === "ask" ? "warn" : ""}`}>
          <ShieldCheck size={13} aria-hidden /> Auto mode {item.status === "allow" ? "allowed" : item.status === "deny" ? "blocked" : "asks you about"} {item.title}: {item.text}
        </div>
      );
  }
}

/** Browser notification for push_notification events (asks permission once). */
export function useDesktopNotifications(event: { title: string; body: string } | null) {
  useEffect(() => {
    if (!event || typeof Notification === "undefined") return;
    const show = () => new Notification(event.title, { body: event.body });
    if (Notification.permission === "granted") show();
    else if (Notification.permission !== "denied") void Notification.requestPermission().then((p) => p === "granted" && show());
  }, [event]);
}
