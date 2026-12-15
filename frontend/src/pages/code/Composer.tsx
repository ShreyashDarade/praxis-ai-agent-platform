// The prompt box: Enter sends, Shift+Enter breaks a line, "/" completes the
// session's real slash commands, "@" completes workspace files, Shift+Tab
// cycles the permission mode, Esc stops a running turn.
import { useQuery } from "@tanstack/react-query";
import { ArrowUp, Mic, MicOff, Square } from "lucide-react";
import { type KeyboardEvent, useEffect, useId, useMemo, useRef, useState } from "react";
import { errorMessage, isDesktop } from "@/api/client";
import { codeCommands, codeDictationPoll, codeDictationStart, codeDictationStop, codeFiles } from "@/api/endpoints";
import { Button } from "@/components/ui";
import { modeLabel } from "./shared";

export const MODE_CYCLE = ["default", "accept_edits", "plan", "auto"] as const;

interface Suggestion { value: string; label: string; detail: string }

export function Composer({
  sessionId, running, stopping, mode, error, onSend, onStop, onCycleMode, draft, setDraft,
}: {
  sessionId: string;
  running: boolean;
  stopping: boolean;
  mode: string;
  error: string | null;
  onSend: (text: string) => void;
  onStop: () => void;
  onCycleMode: () => void;
  draft: string;
  setDraft: (v: string) => void;
}) {
  const ref = useRef<HTMLTextAreaElement>(null);
  const listId = useId();
  const [active, setActive] = useState(0);
  const [dismissed, setDismissed] = useState<string | null>(null);
  const commands = useQuery({ queryKey: ["code", "commands", sessionId], queryFn: () => codeCommands(sessionId), staleTime: 60_000 });

  // The token being completed: "/name" at the start, or the last "@path" word.
  const token = useMemo(() => {
    const slash = draft.match(/^\/([\w:-]*)$/);
    if (slash) return { kind: "slash" as const, text: slash[1], start: 0 };
    const at = draft.match(/(^|\s)@([\w./-]*)$/);
    if (at) return { kind: "file" as const, text: at[2], start: draft.length - at[2].length - 1 };
    return null;
  }, [draft]);

  const dir = token?.kind === "file" && token.text.includes("/") ? token.text.slice(0, token.text.lastIndexOf("/")) : ".";
  const files = useQuery({
    queryKey: ["code", "files", sessionId, dir],
    queryFn: () => codeFiles(sessionId, dir),
    enabled: token?.kind === "file",
    staleTime: 15_000,
  });

  const suggestions: Suggestion[] = useMemo(() => {
    if (!token || dismissed === draft) return [];
    if (token.kind === "slash") {
      return (commands.data?.commands ?? [])
        .filter((c) => c.name.startsWith(token.text))
        .sort((a, b) => a.name.localeCompare(b.name))
        .slice(0, 12)
        .map((c) => ({ value: `/${c.name} `, label: `/${c.name}`, detail: c.source === "built-in" ? c.help : `${c.help} · ${c.source}` }));
    }
    const prefix = dir === "." ? "" : `${dir}/`;
    const leaf = token.text.slice(prefix.length).toLowerCase();
    return (files.data?.entries ?? [])
      .filter((e) => e.name.toLowerCase().startsWith(leaf))
      .slice(0, 12)
      .map((e) => ({ value: `@${prefix}${e.name}${e.dir ? "/" : " "}`, label: `${prefix}${e.name}${e.dir ? "/" : ""}`, detail: e.dir ? "folder" : "file" }));
  }, [token, commands.data, files.data, dir, dismissed, draft]);

  useEffect(() => setActive(0), [suggestions.length, token?.text]);
  useEffect(() => { if (!running) ref.current?.focus(); }, [running]);

  function choose(s: Suggestion) {
    if (!token) return;
    setDraft(draft.slice(0, token.start) + s.value);
    ref.current?.focus();
  }

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (suggestions.length) {
      if (e.key === "ArrowDown") { e.preventDefault(); setActive((a) => (a + 1) % suggestions.length); return; }
      if (e.key === "ArrowUp") { e.preventDefault(); setActive((a) => (a - 1 + suggestions.length) % suggestions.length); return; }
      if (e.key === "Tab" && !e.shiftKey) { e.preventDefault(); choose(suggestions[active]); return; }
      if (e.key === "Enter" && !e.shiftKey && token?.kind === "file") { e.preventDefault(); choose(suggestions[active]); return; }
      if (e.key === "Escape") { e.preventDefault(); setDismissed(draft); return; }
    }
    if (e.key === "Tab" && e.shiftKey) { e.preventDefault(); onCycleMode(); return; }
    if (e.key === "Escape" && running) { e.preventDefault(); onStop(); return; }
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      if (!running && draft.trim()) onSend(draft.trim());
    }
  }

  const open = suggestions.length > 0;
  return (
    <div className="composer-box">
      {open && (
        <ul className="suggest" id={listId} role="listbox" aria-label={token?.kind === "slash" ? "Commands" : "Files"}>
          {suggestions.map((s, i) => (
            <li key={s.value} role="option" aria-selected={i === active} className={i === active ? "active" : ""}
                onMouseDown={(e) => { e.preventDefault(); choose(s); }} onMouseEnter={() => setActive(i)}>
              <span className="mono">{s.label}</span><span className="meta">{s.detail}</span>
            </li>
          ))}
        </ul>
      )}
      <div className={`prompt-box ${running ? "busy" : ""}`}>
        <span className="caret" aria-hidden>›</span>
        <label className="visually-hidden" htmlFor={`${listId}-input`}>Message the agent</label>
        <textarea
          id={`${listId}-input`}
          ref={ref}
          className="prompt-input"
          rows={Math.min(8, Math.max(1, draft.split("\n").length))}
          value={draft}
          placeholder={running ? "The agent is working… (Esc to stop)" : "Ask for a change, or type / for commands and @ for files"}
          onChange={(e) => { setDraft(e.target.value); setDismissed(null); }}
          onKeyDown={onKeyDown}
          role="combobox"
          aria-expanded={open}
          aria-controls={open ? listId : undefined}
          aria-autocomplete="list"
          aria-activedescendant={undefined}
          aria-invalid={error ? true : undefined}
        />
        {running ? (
          <Button size="sm" variant="danger" icon={<Square size={13} aria-hidden />} busy={stopping} onClick={onStop}>Stop turn</Button>
        ) : (
          <>
            <Dictation onText={(t) => setDraft((draft ? draft + " " : "") + t)} />
            <Button size="sm" variant="primary" icon={<ArrowUp size={15} aria-hidden />} disabled={!draft.trim()} onClick={() => onSend(draft.trim())}>Send message</Button>
          </>
        )}
      </div>
      {error && <p className="small bad-text" role="alert">{error}</p>}
      <div className="prompt-hints meta">
        <button type="button" className="mode-pill" onClick={onCycleMode} title="Shift+Tab cycles the mode">
          {modeLabel(mode)} mode
        </button>
        <span><kbd>Enter</kbd> send</span>
        <span><kbd>Shift</kbd>+<kbd>Enter</kbd> new line</span>
        <span><kbd>/</kbd> commands</span>
        <span><kbd>@</kbd> files</span>
        <span><kbd>Shift</kbd>+<kbd>Tab</kbd> mode</span>
        <span><kbd>Esc</kbd> stop</span>
      </div>
    </div>
  );
}


// Voice dictation with the browser's speech recognition (Chrome/Edge/WebView2).
type Recognition = { start: () => void; stop: () => void; continuous: boolean; interimResults: boolean; lang: string;
  onresult: ((e: { resultIndex: number; results: ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }> }) => void) | null; onend: (() => void) | null };

function Dictation({ onText }: { onText: (text: string) => void }) {
  const [on, setOn] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const rec = useRef<Recognition | null>(null);
  const poll = useRef<number | null>(null);
  const Ctor = (window as unknown as { SpeechRecognition?: new () => Recognition; webkitSpeechRecognition?: new () => Recognition }).SpeechRecognition
    ?? (window as unknown as { webkitSpeechRecognition?: new () => Recognition }).webkitSpeechRecognition;
  // The desktop window has no Web Speech recognition: use the core's offline recognizer.
  const native = isDesktop() || !Ctor;
  useEffect(() => () => { if (poll.current) window.clearInterval(poll.current); }, []);

  const stopNative = async () => {
    if (poll.current) window.clearInterval(poll.current);
    poll.current = null;
    setOn(false);
    await codeDictationStop().catch(() => undefined);
  };

  const toggle = async () => {
    setProblem(null);
    if (native) {
      if (on) { await stopNative(); return; }
      try {
        const st = await codeDictationStart();
        let next = st.next;
        setOn(true);
        poll.current = window.setInterval(async () => {
          const r = await codeDictationPoll(next).catch(() => null);
          if (!r) return;
          next = r.next;
          r.phrases.forEach((p) => onText(p.text));
          if (!r.running) { if (r.error) setProblem(r.error); stopNative(); }
        }, 700);
      } catch (e) {
        setProblem(errorMessage(e));
      }
      return;
    }
    if (on) { rec.current?.stop(); return; }
    const r = new Ctor!();
    r.continuous = true;
    r.interimResults = false;
    r.lang = navigator.language || "en-US";
    r.onresult = (e) => {
      for (let i = e.resultIndex; i < e.results.length; i++) if (e.results[i].isFinal) onText(e.results[i][0].transcript.trim());
    };
    r.onend = () => setOn(false);
    rec.current = r;
    r.start();
    setOn(true);
  };
  return (
    <button type="button" className={`btn btn-sm btn-quiet btn-icon dictate${on ? " live" : ""}`} aria-pressed={on}
      aria-label={problem ? `Dictation unavailable: ${problem}` : on ? "Stop dictation" : "Dictate with your voice"}
      title={problem ?? undefined} onClick={toggle}>
      {on ? <MicOff size={15} aria-hidden /> : <Mic size={15} aria-hidden />}
    </button>
  );
}
