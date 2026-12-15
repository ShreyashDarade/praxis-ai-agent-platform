// EDR sensors in the sandbox VM: trusted vendor keys, signed sensor installs, live events.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { errorMessage } from "@/api/client";
import {
  codeBuddy, codeBuddyPageUrl, codeEdrHost, codeBuddyStart, codeBuddyStop, codeEdr, codeEdrEvents, codeEdrInstall, codeEdrRemove, codeEdrRevoke, codeEdrStart, codeEdrStop, codeEdrTrust,
} from "@/api/endpoints";
import { useToast } from "@/components/toast";
import { Button, Empty, ErrorNotice, Notice, PageHeader, Skeleton, TextArea, TextField } from "@/components/ui";
import { CodeSubNav } from "./Workspace";
import { CodeGate } from "./shared";
import "@/styles/pages/code.css";

export default function SecurityPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["code", "edr"], queryFn: codeEdr, refetchInterval: 5000 });
  const events = useQuery({ queryKey: ["code", "edr", "events"], queryFn: codeEdrEvents, refetchInterval: 4000 });
  const refresh = () => qc.invalidateQueries({ queryKey: ["code", "edr"] });
  const [key, setKey] = useState("");
  const [form, setForm] = useState({ name: "", bundle: "", signature: "", command: "" });
  const fail = (title: string) => (e: unknown) => toast({ tone: "bad", title, detail: errorMessage(e) });
  const trust = useMutation({ mutationFn: () => codeEdrTrust(key), onSuccess: (r) => { setKey(""); refresh(); toast({ tone: "ok", title: "Key trusted", detail: r.fingerprints.join(", ") }); }, onError: fail("Key not trusted") });
  const revoke = useMutation({ mutationFn: (fp: string) => codeEdrRevoke(fp), onSuccess: refresh });
  const install = useMutation({ mutationFn: () => codeEdrInstall(form), onSuccess: () => { setForm({ name: "", bundle: "", signature: "", command: "" }); refresh(); toast({ tone: "ok", title: "Sensor installed" }); }, onError: fail("Sensor not installed") });
  const start = useMutation({ mutationFn: (n: string) => codeEdrStart(n), onSuccess: refresh, onError: fail("Sensor did not start") });
  const stop = useMutation({ mutationFn: (n: string) => codeEdrStop(n), onSuccess: refresh });
  const remove = useMutation({ mutationFn: (n: string) => codeEdrRemove(n), onSuccess: refresh });
  const [onlyFlagged, setOnlyFlagged] = useState(true);
  const host = useQuery({ queryKey: ["code", "edr", "host", onlyFlagged], queryFn: () => codeEdrHost(onlyFlagged), refetchInterval: 10_000 });
  const buddy = useQuery({ queryKey: ["code", "buddy"], queryFn: codeBuddy, refetchInterval: 4000 });
  const buddyStart = useMutation({ mutationFn: codeBuddyStart, onSuccess: () => qc.invalidateQueries({ queryKey: ["code", "buddy"] }), onError: fail("Buddy did not start") });
  const buddyStop = useMutation({ mutationFn: codeBuddyStop, onSuccess: () => qc.invalidateQueries({ queryKey: ["code", "buddy"] }) });
  return (
    <>
      <PageHeader title="Security" lead="Detection sensors run inside the sandbox VM. A sensor installs only with a valid signature from a key you trust, and every detection it raises is kept here." />
      <CodeSubNav />
      <CodeGate>
        <div className="split-2">
          <section className="stack">
            <h2 className="card-title">Sensors</h2>
            {q.isPending ? <Skeleton lines={3} /> : q.isError ? <ErrorNotice error={q.error} title="Could not load sensors" /> :
              q.data.sensors.length === 0 ? <Empty title="No sensors installed">Trust the vendor's key, then install a signed sensor bundle.</Empty> :
              q.data.sensors.map((s) => (
                <article key={s.name} className="card stack" style={{ gap: 6 }}>
                  <h3 className="card-title">{s.name} <span className="meta small">{s.running ? "running" : "stopped"} · {s.events} events</span></h3>
                  <p className="mono small meta truncate" title={s.fingerprint}>signed by {s.fingerprint}</p>
                  {s.log.length > 0 && <pre className="terminal small">{s.log.join("\n")}</pre>}
                  <div className="row" style={{ gap: 8 }}>
                    {s.running ? <Button size="sm" onClick={() => stop.mutate(s.name)}>Stop sensor</Button>
                      : <Button size="sm" variant="primary" busy={start.isPending} onClick={() => start.mutate(s.name)}>Start sensor</Button>}
                    <Button size="sm" variant="quiet" onClick={() => remove.mutate(s.name)}>Remove</Button>
                  </div>
                </article>
              ))}
            <h2 className="card-title">This computer</h2>
            {host.isPending ? <Skeleton lines={2} /> : host.isError ? <ErrorNotice error={host.error} title="Could not read the host sensor" /> : !host.data.running ? (
              <Empty title={host.data.installed ? "Sysmon is installed but not running" : "No host sensor"}>
                {host.data.available ? "Install Microsoft Sysmon (as administrator) to see what starts, connects and persists on this PC." : "The host sensor needs Windows."}
              </Empty>
            ) : (
              <section className="card stack" aria-label="Sysmon events" style={{ gap: 8 }}>
                <div className="row" style={{ gap: 8, justifyContent: "space-between" }}>
                  <span className="small"><span className="status-dot ok" aria-hidden="true" /> Sysmon is running</span>
                  <label className="check small"><input type="checkbox" checked={onlyFlagged} onChange={(e) => setOnlyFlagged(e.target.checked)} /> Only flagged events</label>
                </div>
                {host.data.error && <Notice tone="bad" title="Sysmon log not readable">{host.data.error}</Notice>}
                {host.data.events.length === 0 ? <p className="meta small">{onlyFlagged ? "Nothing suspicious so far." : "No events yet."}</p> : (
                  <ol className="plain-list stack" style={{ gap: 6 }}>
                    {host.data.events.slice(0, 30).map((e) => (
                      <li key={e.record} className={`small host-event${e.suspicious ? " flagged" : ""}`}>
                        <strong>{e.rule}</strong> <span className="meta">{e.at ? new Date(e.at).toLocaleTimeString() : ""}</span>
                        <div className="mono truncate" title={e.output}>{e.output}</div>
                      </li>
                    ))}
                  </ol>
                )}
              </section>
            )}
            <h2 className="card-title">Sandbox detections</h2>
            {events.data && events.data.events.length > 0 ? (
              <ol className="plain-list stack" style={{ gap: 6 }}>
                {[...events.data.events].reverse().slice(0, 50).map((e, i) => (
                  <li key={i} className="card small">
                    <strong>{String(e.event.rule ?? "event")}</strong> <span className="meta">{e.sensor} · {new Date(e.at * 1000).toLocaleTimeString()}</span>
                    <div>{String(e.event.output ?? "")}</div>
                  </li>
                ))}
              </ol>
            ) : <p className="meta">No detections yet.</p>}
          </section>
          <section className="stack">
            <article className="card stack buddy-card" aria-labelledby="buddy-h">
              <h2 className="card-title" id="buddy-h">Approve from your phone</h2>
              <p className="small meta">Praxis Buddy answers permission requests over Bluetooth. Save the Buddy page on an Android phone, open it in Chrome, enter the PIN and connect.</p>
              {buddy.data?.running ? (
                <>
                  <div className="buddy-pin" aria-label={`Pairing PIN ${buddy.data.pin}`}>{buddy.data.pin}</div>
                  <p className="small meta">{buddy.data.locked ? "Locked after three wrong PINs. Stop and start Buddy to get a new PIN." : `Advertising: ${buddy.data.advertising?.toLowerCase() ?? "unknown"} · ${buddy.data.pending.length} waiting`}</p>
                  {buddy.data.decisions.length > 0 && <p className="small">Last answer from the phone: {buddy.data.decisions[buddy.data.decisions.length - 1].verdict}</p>}
                  <div className="row" style={{ gap: 8 }}><Button size="sm" onClick={() => buddyStop.mutate()}>Stop Buddy</Button></div>
                </>
              ) : (
                <div className="row" style={{ gap: 8 }}>
                  <Button size="sm" variant="primary" busy={buddyStart.isPending} onClick={() => buddyStart.mutate()}>Start Buddy</Button>
                  <a className="btn btn-sm btn-quiet" href={codeBuddyPageUrl()} download="praxis-buddy.html">Download the Buddy page</a>
                </div>
              )}
            </article>
            <form className="card stack" onSubmit={(e) => { e.preventDefault(); trust.mutate(); }}>
              <h2 className="card-title">Trusted vendor keys</h2>
              <ul className="plain-list small mono">
                {(q.data?.trusted_keys ?? []).map((fp) => (
                  <li key={fp} className="row" style={{ gap: 6 }}>
                    <span className="truncate" title={fp}>{fp}</span>
                    {q.data?.revoked.includes(fp) ? <span className="badge bad">revoked</span> : <Button size="sm" variant="quiet" onClick={() => revoke.mutate(fp)}>Revoke</Button>}
                  </li>
                ))}
              </ul>
              <TextArea label="Public key (ASCII armored)" rows={4} code value={key} onChange={(e) => setKey(e.target.value)} placeholder="-----BEGIN PGP PUBLIC KEY BLOCK-----" />
              <div><Button size="sm" type="submit" busy={trust.isPending} disabled={!key.trim()}>Trust key</Button></div>
            </form>
            <form className="card stack" onSubmit={(e) => { e.preventDefault(); install.mutate(); }}>
              <h2 className="card-title">Install a sensor</h2>
              <TextField label="Name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="falco" />
              <TextField label="Bundle file (.tar.gz)" value={form.bundle} onChange={(e) => setForm({ ...form, bundle: e.target.value })} placeholder="C:\\Downloads\\falco-static-x86_64.tar.gz" />
              <TextField label="Signature file (.asc)" value={form.signature} onChange={(e) => setForm({ ...form, signature: e.target.value })} />
              <TextField label="Command (run inside the sensor's folder)" value={form.command} onChange={(e) => setForm({ ...form, command: e.target.value })} />
              <div><Button size="sm" variant="primary" type="submit" busy={install.isPending} disabled={!form.name || !form.bundle || !form.signature || !form.command}>Verify and install</Button></div>
            </form>
          </section>
        </div>
      </CodeGate>
    </>
  );
}
