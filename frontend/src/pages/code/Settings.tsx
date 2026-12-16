// Settings for this machine: which model answers, the provider keys (kept encrypted with
// Windows DPAPI), and the tools that reach outside the workspace.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { ApiError, errorMessage } from "@/api/client";
import { codeGoogle, codeGoogleConnect, codeGoogleDisconnect, codeModels, type CodeHost, type CodeModels, type CodeSettings, codeBrowser, codeBrowserInstall, codeEditor, codeEditorInstall, codeBrowserSwitch, codeBrowserUninstall, codePatchSettings, codeRemoveKey, codeSetKey, codeSetPlatformModels, codeSettings } from "@/api/endpoints";
import type { Json } from "@/api/types";
import { useToast } from "@/components/toast";
import { Button, CopyButton, ErrorNotice, Notice, PageHeader, Segmented, SelectField, Skeleton, TextArea, TextField } from "@/components/ui";
import { CodeSubNav } from "./Workspace";
import { CodeGate } from "./shared";
import "@/styles/pages/code.css";

const KEY_LABELS: Record<string, string> = {
  openai: "OpenAI", anthropic: "Anthropic", tavily: "Tavily web search", platform: "Praxis platform",
  aws_access_key_id: "AWS access key ID (Bedrock)", aws_secret_access_key: "AWS secret access key (Bedrock)",
  google_application_credentials: "Google service account key file path (Vertex AI)",
};

export default function SettingsPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["code", "settings"], queryFn: codeSettings });
  const put = (data: CodeSettings) => qc.setQueryData(["code", "settings"], data);
  const fail = (title: string) => (e: unknown) => toast({ tone: "bad", title, detail: errorMessage(e) });
  const patch = useMutation({ mutationFn: codePatchSettings, onSuccess: (d) => { put(d); toast({ tone: "ok", title: "Settings saved", detail: "New sessions use them." }); }, onError: fail("Settings not saved") });
  return (
    <>
      <PageHeader title="Settings" lead="The model Praxis uses, the keys it signs in with, and the tools that can reach past the workspace. Changes apply to sessions you start from now on." />
      <CodeSubNav />
      <CodeGate>
        {q.isPending ? <Skeleton lines={6} /> : q.isError ? <ErrorNotice error={q.error} title="Could not load settings" /> : (
          <div className="split-2">
            <section className="stack">
              <ModelSetup data={q.data} onChange={put} />
              <KeysCard data={q.data} onChange={put} />
            </section>
            <section className="stack">
              <BrowserCard data={q.data} busy={patch.isPending} onSave={(t) => patch.mutate({ tools: t })} />
              <EditorCard />
              <GoogleCard />
              <ToolsCard data={q.data} busy={patch.isPending} onSave={(t) => patch.mutate({ tools: t })} />
              <HostsCard data={q.data} busy={patch.isPending} onSave={(hosts) => patch.mutate({ tools: { remote: { hosts } } })} />
              {q.data.file && <p className="small meta settings-file">Saved to <span className="mono">{q.data.file}</span></p>}
            </section>
          </div>
        )}
      </CodeGate>
    </>
  );
}


const PROVIDER_NAMES: Record<string, string> = { openai: "OpenAI", anthropic: "Anthropic" };
const OTHER = "__other__";

function useModels() {
  return useQuery({ queryKey: ["code", "models"], queryFn: () => codeModels(), staleTime: 300_000 });
}

/** A dropdown of the models your keys can use; "Other…" opens a text box for any other ID. */
function ModelPicker({ label, value, onChange, models, providers, hint }: {
  label: string; value: string; onChange: (v: string) => void; models: CodeModels | undefined; providers: string[]; hint?: string;
}) {
  const groups = providers
    .map((p) => ({ p, list: models?.providers[p]?.available ? models.providers[p].models : [] }))
    .filter((g) => g.list.length);
  const known = groups.some((g) => g.list.some((m) => m.id === value));
  const [other, setOther] = useState(false);
  if (!groups.length) {
    return <TextField label={label} value={value} onChange={(e) => onChange(e.target.value)} spellCheck={false}
      hint={hint ?? "Add a key under Provider keys to choose from the models it can use."} />;
  }
  const showOther = other || (!!value && !known);
  const options = [
    ...groups.flatMap((g) => g.list.map((m) => ({ value: m.id, label: groups.length > 1 ? `${PROVIDER_NAMES[g.p] ?? g.p}: ${m.name}` : m.name }))),
    { value: OTHER, label: "Other…" },
  ];
  return (
    <div className="stack" style={{ gap: 6 }}>
      <SelectField label={label} value={showOther ? OTHER : value} options={value ? options : [{ value: "", label: "Choose a model" }, ...options]}
        hint={hint} onChange={(e) => { if (e.target.value === OTHER) { setOther(true); } else { setOther(false); onChange(e.target.value); } }} />
      {showOther && <TextField label={`${label}: model ID`} value={value} onChange={(e) => onChange(e.target.value)} spellCheck={false}
        hint="Any model ID, for example one served by a gateway." />}
    </div>
  );
}


type SetupProvider = "openai" | "anthropic" | "bedrock" | "vertex";
const SETUP_PROVIDERS: { value: SetupProvider; label: string }[] = [
  { value: "openai", label: "OpenAI" }, { value: "anthropic", label: "Anthropic" },
  { value: "bedrock", label: "AWS Bedrock" }, { value: "vertex", label: "Google Vertex" },
];

/** The newest general model in a key's list (not a niche variant), as the server picks it. */
function recommendedModel(provider: string, ids: string[]): string {
  if (provider === "openai") return ids.find((i) => /^gpt-\d+(\.\d+)?(-[a-z]+)?$/.test(i)) ?? ids[0] ?? "";
  if (provider === "anthropic") return ids.find((i) => i.includes("sonnet")) ?? ids[0] ?? "";
  return ids[0] ?? "";
}

/** One guided card: add your key, then choose from the models that key can use. */
function ModelSetup({ data, onChange }: { data: CodeSettings; onChange: (d: CodeSettings) => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const models = useModels();
  const keyOf = (name: string) => data.keys.find((k) => k.name === name);
  // Start on the provider the person actually has a key for (the built-in default model is
  // not a choice they made); cloud providers stay as configured; otherwise OpenAI.
  const [provider, setProvider] = useState<SetupProvider>(() => {
    const current = data.model.provider;
    if (current === "bedrock" || current === "vertex") return current;
    if ((current === "openai" || current === "anthropic") && keyOf(current)?.stored) return current;
    if (keyOf("openai")?.stored) return "openai";
    if (keyOf("anthropic")?.stored) return "anthropic";
    return "openai";
  });
  const cloud = provider === "bedrock" || provider === "vertex";
  const key = keyOf(provider);
  const hasKey = !!(key?.stored || key?.in_environment);
  const entry = models.data?.providers[provider];
  const ids = entry?.available ? entry.models.map((m) => m.id) : [];
  const names = Object.fromEntries((entry?.models ?? []).map((m) => [m.id, m.name]));
  const purposes = data.platform_models?.models ?? {};
  const everywhereNow = Object.keys(purposes).length > 0 && Object.values(purposes).every((m) => m === data.model.name || m === `${data.model.provider}/${data.model.name}`);

  const [draft, setDraft] = useState("");
  const [replacing, setReplacing] = useState(false);
  const [unchecked, setUnchecked] = useState(false);
  const [choice, setChoice] = useState("");
  const [cloudId, setCloudId] = useState(cloud ? data.model.name : "");
  const [region, setRegion] = useState(data.model.region ?? "");
  const [project, setProject] = useState(data.model.project_id ?? "");
  const [everywhere, setEverywhere] = useState(true);
  useEffect(() => {
    // Preselect: the model in use if this key offers it, otherwise the key's best general model.
    if (data.model.provider === provider && ids.includes(data.model.name)) setChoice(data.model.name);
    else setChoice(recommendedModel(provider, ids));
  }, [provider, ids.join(","), data.model.provider, data.model.name]);  // eslint-disable-line react-hooks/exhaustive-deps

  const saveKey = useMutation({
    mutationFn: (verify: boolean) => codeSetKey(provider, draft.trim(), verify),
    onSuccess: (d, verify) => {
      onChange(d); setDraft(""); setReplacing(false); setUnchecked(false);
      qc.invalidateQueries({ queryKey: ["code", "models"] });
      const label = KEY_LABELS[provider] ?? provider;
      if (d.applied) toast({ tone: "ok", title: `${label} key works`, detail: `Praxis now uses ${d.applied} for everything. You can choose another model below.` });
      else if (d.models) toast({ tone: "ok", title: `${label} key works`, detail: `${d.models.length} models available. Choose one below.` });
      else toast({ tone: "ok", title: `${label} key saved`, detail: verify ? undefined : "Saved without checking." });
    },
    onError: (e) => { setUnchecked(e instanceof ApiError && e.status === 503); toast({ tone: "bad", title: "Key not saved", detail: errorMessage(e) }); },
  });
  const removeKey = useMutation({
    mutationFn: () => codeRemoveKey(provider),
    onSuccess: (d) => { onChange(d); qc.invalidateQueries({ queryKey: ["code", "models"] }); },
  });
  const useModel = useMutation({
    mutationFn: async () => {
      const name = cloud ? cloudId.trim() : choice;
      let d = await codePatchSettings({ model: { provider, name, ...(cloud ? { region: region.trim() || null, project_id: provider === "vertex" ? project.trim() || null : null } : {}) } });
      if (everywhere && Object.keys(purposes).length) {
        const platformId = cloud ? `${provider}/${name}` : name;
        d = await codeSetPlatformModels(Object.fromEntries(Object.keys(purposes).map((p) => [p, platformId])));
      }
      return d;
    },
    onSuccess: (d) => {
      onChange(d);
      const name = cloud ? cloudId.trim() : choice;
      toast({ tone: "ok", title: `Praxis now uses ${names[name] ?? name}`, detail: everywhere ? "For Code sessions, tasks, conversations and agents." : "For Code sessions." });
    },
    onError: (e) => toast({ tone: "bad", title: "Model not saved", detail: errorMessage(e) }),
  });

  return (
    <section className="card stack setup-card" aria-labelledby="setup-h">
      <h2 className="card-title" id="setup-h">AI model</h2>
      <p className="small setup-status">
        {(data.model.provider === "openai" || data.model.provider === "anthropic") && !keyOf(data.model.provider)?.stored && !keyOf(data.model.provider)?.in_environment
          ? "Not set up yet: add a key below and Praxis picks a model for you."
          : <>Using <strong>{data.model.name}</strong> ({SETUP_PROVIDERS.find((p) => p.value === data.model.provider)?.label ?? data.model.provider})
              {everywhereNow ? " for everything." : " for Code sessions."}</>}
      </p>
      <Segmented label="Provider" value={provider} options={SETUP_PROVIDERS} onChange={(v) => { setProvider(v); setReplacing(false); setDraft(""); }} />

      <h3 className="setup-step">1. {cloud ? "Your cloud account" : `Your ${KEY_LABELS[provider]} key`}</h3>
      {cloud ? (
        <>
          <p className="small meta">{provider === "bedrock" ? "Uses your AWS credentials: add the access keys under More keys, or use your AWS profile." : "Uses Google credentials: add the key file path under More keys, or gcloud application default credentials."}</p>
          <div className="row" style={{ gap: 8 }}>
            <TextField label="Region" value={region} onChange={(e) => setRegion(e.target.value)} placeholder={provider === "bedrock" ? "us-east-1" : "us-east5"} />
            {provider === "vertex" && <TextField label="Google Cloud project" value={project} onChange={(e) => setProject(e.target.value)} />}
          </div>
        </>
      ) : key?.stored && !replacing ? (
        <div className="row" style={{ gap: 8, alignItems: "center" }}>
          <span className="small"><span className="status-dot ok" aria-hidden="true" /> Key saved ({key.hint})</span>
          <Button size="sm" variant="quiet" onClick={() => setReplacing(true)}>Replace key</Button>
          <Button size="sm" variant="quiet" busy={removeKey.isPending} onClick={() => removeKey.mutate()}>Remove</Button>
        </div>
      ) : (
        <form className="stack" style={{ gap: 6 }} onSubmit={(e) => { e.preventDefault(); saveKey.mutate(true); }}>
          <TextField type="password" autoComplete="off" label={`${KEY_LABELS[provider]} API key`} value={draft} onChange={(e) => setDraft(e.target.value)}
            placeholder={provider === "openai" ? "sk-..." : "sk-ant-..."}
            hint={key?.in_environment ? `A key is also set by the ${key.env} environment variable; a saved key takes its place.` : "Praxis checks it with the provider and lists the models it can use."} />
          <div className="row" style={{ gap: 8 }}>
            <Button size="sm" variant="primary" type="submit" busy={saveKey.isPending && saveKey.variables === true} disabled={!draft.trim()}>Save and check key</Button>
            {unchecked && draft.trim() && <Button size="sm" variant="quiet" onClick={() => saveKey.mutate(false)}>Save without checking</Button>}
            {replacing && <Button size="sm" variant="quiet" onClick={() => { setReplacing(false); setDraft(""); }}>Cancel</Button>}
          </div>
        </form>
      )}

      <h3 className="setup-step">2. Choose a model</h3>
      {cloud ? (
        <TextField label="Model ID" value={cloudId} onChange={(e) => setCloudId(e.target.value)} spellCheck={false}
          hint={provider === "bedrock" ? "For example anthropic.claude-sonnet-5-v1:0" : "For example claude-sonnet-5@20260101"} />
      ) : !hasKey ? (
        <p className="small meta">Add your key above to see the models you can use.</p>
      ) : models.isPending ? <Skeleton lines={1} /> : entry?.error ? (
        <Notice tone="bad" title="Could not list the models">{entry.error}</Notice>
      ) : ids.length === 0 ? (
        <p className="small meta">This key offers no chat models.</p>
      ) : (
        <SelectField label={`Model (${ids.length} available with your key)`} value={choice} onChange={(e) => setChoice(e.target.value)}
          options={ids.map((id) => ({ value: id, label: names[id] && names[id] !== id ? `${names[id]} (${id})` : id }))} />
      )}
      {(cloud || ids.length > 0) && (
        <>
          <label className="check small"><input type="checkbox" checked={everywhere} onChange={(e) => setEverywhere(e.target.checked)} />
            Also use it for tasks, conversations and agents</label>
          <div>
            <Button size="sm" variant="primary" busy={useModel.isPending} disabled={cloud ? !cloudId.trim() : !choice}
              onClick={() => useModel.mutate()}>Use this model</Button>
          </div>
        </>
      )}

      <details className="setup-advanced">
        <summary className="small">Advanced: thinking effort, spending cap, gateway, a model per kind of work</summary>
        <AdvancedModel data={data} onChange={onChange} />
      </details>
    </section>
  );
}

function AdvancedModel({ data, onChange }: { data: CodeSettings; onChange: (d: CodeSettings) => void }) {
  const toast = useToast();
  const available = useModels();
  const [a, setA] = useState({ effort: data.model.effort ?? "", budget: data.model.max_budget_usd?.toString() ?? "", base: data.model.base_url ?? "" });
  const pm = data.platform_models ?? { available: false };
  const [per, setPer] = useState<Record<string, string>>(pm.models ?? {});
  useEffect(() => setPer(pm.models ?? {}), [pm.models]);
  const budget = a.budget.trim() ? Number(a.budget) : null;
  const badBudget = budget !== null && !(budget > 0);
  const save = useMutation({
    mutationFn: async () => {
      let d = await codePatchSettings({ model: { effort: a.effort || null, max_budget_usd: budget, base_url: a.base.trim() || null } });
      if (pm.available) d = await codeSetPlatformModels(per);
      return d;
    },
    onSuccess: (d) => { onChange(d); toast({ tone: "ok", title: "Advanced settings saved" }); },
    onError: (e) => toast({ tone: "bad", title: "Not saved", detail: errorMessage(e) }),
  });
  return (
    <form className="stack" style={{ gap: 10, marginTop: 10 }} onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
      <SelectField label="Thinking effort" value={a.effort} onChange={(e) => setA({ ...a, effort: e.target.value })}
        options={[{ value: "", label: "Model default" }, ...["low", "medium", "high", "xhigh", "max"].map((v) => ({ value: v, label: v }))]} />
      <TextField label="Spending cap (USD)" inputMode="decimal" value={a.budget} onChange={(e) => setA({ ...a, budget: e.target.value })}
        hint="Praxis stops calling the model once estimated spend reaches this." error={badBudget ? "Enter an amount above zero, or leave it empty." : undefined} />
      <TextField label="Gateway URL" value={a.base} onChange={(e) => setA({ ...a, base: e.target.value })} hint="Only for a gateway or a local server. Leave empty for the provider's own API." />
      {pm.available && Object.keys(per).map((purpose) => (
        <ModelPicker key={purpose} label={PURPOSE_LABELS[purpose] ?? purpose} value={per[purpose]} models={available.data}
          providers={["openai", "anthropic"]} onChange={(v) => setPer({ ...per, [purpose]: v })} />
      ))}
      <div><Button size="sm" type="submit" busy={save.isPending} disabled={badBudget}>Save advanced settings</Button></div>
    </form>
  );
}

function KeysCard({ data, onChange }: { data: CodeSettings; onChange: (d: CodeSettings) => void }) {
  const toast = useToast();
  const qc = useQueryClient();
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [unchecked, setUnchecked] = useState<Record<string, boolean>>({});  // provider not reachable: offer to save anyway
  const save = useMutation({
    mutationFn: ({ name, key, verify }: { name: string; key: string; verify: boolean }) => codeSetKey(name, key, verify),
    onSuccess: (d, v) => {
      onChange(d);
      setDraft((x) => ({ ...x, [v.name]: "" }));
      setUnchecked((x) => ({ ...x, [v.name]: false }));
      qc.invalidateQueries({ queryKey: ["code", "models"] });
      const n = d.models?.length;
      toast({ tone: "ok", title: `${KEY_LABELS[v.name] ?? v.name} key saved`,
        detail: n !== undefined && n !== null ? `It works: ${n} chat model${n === 1 ? "" : "s"} available. Choose one under Model.` : v.verify ? undefined : "Saved without checking." });
    },
    onError: (e, v) => {
      const offline = e instanceof ApiError && e.status === 503;
      setUnchecked((x) => ({ ...x, [v.name]: offline }));
      toast({ tone: "bad", title: "Key not saved", detail: errorMessage(e) });
    },
  });
  const remove = useMutation({ mutationFn: codeRemoveKey, onSuccess: onChange });
  return (
    <details className="card stack more-keys">
      <summary><span className="card-title">More keys</span> <span className="small meta">web search, AWS, Google, Praxis platform</span></summary>
      <p className="small meta">Keys are encrypted for your Windows account and never shown again after you save them.</p>
      {data.keys.filter((k) => k.name !== "openai" && k.name !== "anthropic").map((k) => (
        <form key={k.name} className="key-row" onSubmit={(e) => { e.preventDefault(); save.mutate({ name: k.name, key: draft[k.name] ?? "", verify: true }); }}>
          <TextField type="password" autoComplete="off" label={KEY_LABELS[k.name] ?? k.name}
            hint={k.stored ? `Saved (${k.hint})` : k.in_environment ? `Set by the ${k.env} environment variable` : "Not set"}
            value={draft[k.name] ?? ""} onChange={(e) => setDraft({ ...draft, [k.name]: e.target.value })} placeholder={k.stored ? "Paste a new key to replace it" : "Paste key"} />
          <div className="row" style={{ gap: 6 }}>
            <Button size="sm" type="submit" disabled={!(draft[k.name] ?? "").trim()} busy={save.isPending && save.variables?.name === k.name}>Save key</Button>
            {unchecked[k.name] && (draft[k.name] ?? "").trim() && (
              <Button size="sm" variant="quiet" onClick={() => save.mutate({ name: k.name, key: draft[k.name] ?? "", verify: false })}>Save without checking</Button>
            )}
            {k.stored && <Button size="sm" variant="quiet" onClick={() => remove.mutate(k.name, { onSuccess: () => qc.invalidateQueries({ queryKey: ["code", "models"] }) })}>Remove</Button>}
          </div>
        </form>
      ))}
    </details>
  );
}

function ToolsCard({ data, busy, onSave }: { data: CodeSettings; busy: boolean; onSave: (t: Record<string, Json>) => void }) {
  const t = data.tools;
  const [adb, setAdb] = useState(t.android.adb_path ?? "");
  useEffect(() => setAdb(t.android.adb_path ?? ""), [t.android.adb_path]);
  const toggle = (section: string, enabled: boolean) => onSave({ [section]: { enabled } });
  return (
    <section className="card stack" aria-labelledby="tools-h">
      <h2 className="card-title" id="tools-h">Tools beyond the workspace</h2>
      <p className="small meta">Each of these asks before every action unless you allow it with a rule.</p>
      <label className="check"><input type="checkbox" checked={t.computer.enabled} disabled={busy} onChange={(e) => toggle("computer", e.target.checked)} />
        Computer use: screenshots, mouse and keyboard on this PC</label>
      <label className="check"><input type="checkbox" checked={t.browser.enabled} disabled={busy} onChange={(e) => toggle("browser", e.target.checked)} />
        Built-in browser (Playwright)</label>
      <label className="check"><input type="checkbox" checked={t.android.enabled} disabled={busy} onChange={(e) => toggle("android", e.target.checked)} />
        Android device over adb</label>
      {t.android.enabled && !t.android.adb_found && (
        <Notice tone="warn" title="adb was not found">Install Android SDK platform-tools and add adb to PATH, or give its full path here.</Notice>
      )}
      {t.android.enabled && (
        <form className="row" style={{ gap: 8, alignItems: "end" }} onSubmit={(e) => { e.preventDefault(); onSave({ android: { adb_path: adb.trim() || null } }); }}>
          <TextField label="adb path" value={adb} onChange={(e) => setAdb(e.target.value)} placeholder="C:\\Android\\platform-tools\\adb.exe" />
          <Button size="sm" type="submit" busy={busy}>Save path</Button>
        </form>
      )}
    </section>
  );
}

function HostsCard({ data, busy, onSave }: { data: CodeSettings; busy: boolean; onSave: (hosts: Record<string, Json>) => void }) {
  const hosts = data.tools.remote.hosts;
  const empty = { name: "", host: "", user: "", port: "22", identity_file: "" };
  const [d, setD] = useState(empty);
  const clean = (h: CodeHost): Record<string, Json> => ({ host: h.host, port: h.port, ...(h.user ? { user: h.user } : {}), ...(h.identity_file ? { identity_file: h.identity_file } : {}) });
  const all = (): Record<string, Json> => Object.fromEntries(Object.entries(hosts).map(([k, h]) => [k, clean(h)]));
  const port = Number(d.port);
  const valid = /^[\w.-]+$/.test(d.name) && d.host.trim() && port > 0 && port < 65536;
  return (
    <section className="card stack" aria-labelledby="hosts-h">
      <h2 className="card-title" id="hosts-h">SSH hosts</h2>
      <p className="small meta">The agent can run commands and copy files only on hosts listed here. Sign-in uses SSH keys; Praxis never asks for passwords.</p>
      {!data.tools.remote.ssh_found && <Notice tone="warn" title="OpenSSH client not found">Turn it on in Windows Settings, under Optional features.</Notice>}
      {Object.keys(hosts).length === 0 ? <p className="meta small">No hosts yet.</p> : (
        <ul className="plain-list stack" style={{ gap: 6 }}>
          {Object.entries(hosts).map(([name, h]) => (
            <li key={name} className="row" style={{ gap: 8, justifyContent: "space-between" }}>
              <span><strong>{name}</strong> <span className="mono small meta">{h.user ? `${h.user}@` : ""}{h.host}:{h.port}</span></span>
              <Button size="sm" variant="quiet" disabled={busy} onClick={() => { const next = all(); delete next[name]; onSave(next); }}>Remove</Button>
            </li>
          ))}
        </ul>
      )}
      <form className="stack" style={{ gap: 8 }} onSubmit={(e) => { e.preventDefault(); onSave({ ...all(), [d.name]: clean({ host: d.host.trim(), user: d.user.trim() || null, port, identity_file: d.identity_file.trim() || null }) }); setD(empty); }}>
        <div className="row" style={{ gap: 8 }}>
          <TextField label="Name" value={d.name} onChange={(e) => setD({ ...d, name: e.target.value })} placeholder="build-box" />
          <TextField label="Host" value={d.host} onChange={(e) => setD({ ...d, host: e.target.value })} placeholder="10.0.0.12" />
        </div>
        <div className="row" style={{ gap: 8 }}>
          <TextField label="User" value={d.user} onChange={(e) => setD({ ...d, user: e.target.value })} />
          <TextField label="Port" inputMode="numeric" value={d.port} onChange={(e) => setD({ ...d, port: e.target.value })} />
        </div>
        <TextField label="Key file" value={d.identity_file} onChange={(e) => setD({ ...d, identity_file: e.target.value })} placeholder="~/.ssh/id_ed25519" />
        <div><Button size="sm" type="submit" busy={busy} disabled={!valid}>Add host</Button></div>
      </form>
    </section>
  );
}

function BrowserCard({ data, busy, onSave }: { data: CodeSettings; busy: boolean; onSave: (t: Record<string, Json>) => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const b = useQuery({ queryKey: ["code", "browser"], queryFn: codeBrowser, refetchInterval: 3000 });
  const done = (d: unknown) => { qc.setQueryData(["code", "browser"], d); qc.invalidateQueries({ queryKey: ["code", "settings"] }); };
  const connect = useMutation({ mutationFn: codeBrowserInstall, onSuccess: (d) => { done(d); toast({ tone: "ok", title: "Browser bridge installed" }); }, onError: (e) => toast({ tone: "bad", title: "Bridge not installed", detail: errorMessage(e) }) });
  const disconnect = useMutation({ mutationFn: codeBrowserUninstall, onSuccess: done });
  const pick = useMutation({ mutationFn: codeBrowserSwitch, onSuccess: done });
  const [blocked, setBlocked] = useState(data.tools.chrome.blocked_hosts.join("\n"));
  useEffect(() => setBlocked(data.tools.chrome.blocked_hosts.join("\n")), [data.tools.chrome.blocked_hosts]);
  const st = b.data;
  return (
    <section className="card stack" aria-labelledby="browser-h">
      <h2 className="card-title" id="browser-h">Your browser</h2>
      <p className="small meta">Praxis can read and use pages in Chrome or Edge through its extension. It works only in a green Praxis tab group, never in your other tabs, and you can stop it from the page or the side panel.</p>
      {!st ? <Skeleton lines={2} /> : !st.installed ? (
        <div><Button size="sm" variant="primary" busy={connect.isPending} onClick={() => connect.mutate()}>Connect browser</Button></div>
      ) : (
        <>
          {st.browsers.length > 0 ? (
            <ul className="plain-list stack" style={{ gap: 6 }} aria-label="Connected browsers">
              {st.browsers.map((br) => (
                <li key={br.id} className="row" style={{ gap: 8, justifyContent: "space-between" }}>
                  <span><span className="status-dot ok" aria-hidden="true" /> <strong>{br.browser === "edge" ? "Edge" : br.browser === "brave" ? "Brave" : "Chrome"}</strong> <span className="meta small">extension {br.version}</span></span>
                  {br.active ? <span className="badge">In use</span> : <Button size="sm" variant="quiet" onClick={() => pick.mutate(br.id)}>Use this browser</Button>}
                </li>
              ))}
            </ul>
          ) : (
            <ol className="small stack setup-steps" style={{ gap: 4 }}>
              <li>Open <span className="mono">chrome://extensions</span> (or <span className="mono">edge://extensions</span>) and turn on Developer mode.</li>
              <li>Choose Load unpacked and pick this folder: <span className="mono setup-path">{st.extension_folder}</span> <CopyButton text={st.extension_folder} label="Copy folder" /></li>
              <li>Keep Praxis open. The extension connects by itself within a few seconds.</li>
            </ol>
          )}
          {st.error && <Notice tone="bad" title="The bridge could not start">{st.error}</Notice>}
          <form className="stack" style={{ gap: 6 }} onSubmit={(e) => { e.preventDefault(); onSave({ chrome: { blocked_hosts: blocked.split(/[\s,]+/).map((h) => h.trim()).filter(Boolean) } }); }}>
            <TextArea label="Sites Praxis may not use" hint="One per line. Covers subdomains too." rows={3} value={blocked} onChange={(e) => setBlocked(e.target.value)} placeholder="bank.example" />
            <div className="row" style={{ gap: 8 }}>
              <Button size="sm" type="submit" busy={busy}>Save sites</Button>
              <Button size="sm" variant="quiet" busy={disconnect.isPending} onClick={() => disconnect.mutate()}>Disconnect browser</Button>
            </div>
          </form>
        </>
      )}
    </section>
  );
}

function EditorCard() {
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["code", "editor"], queryFn: codeEditor, staleTime: 30_000 });
  const install = useMutation({
    mutationFn: codeEditorInstall,
    onSuccess: (d) => { qc.setQueryData(["code", "editor"], d); toast({ tone: "ok", title: "Editor extension installed", detail: d.failures?.length ? `Some editors failed: ${d.failures.join("; ")}` : "Open your editor and choose the Praxis icon in the activity bar." }); },
    onError: (e) => toast({ tone: "bad", title: "Extension not installed", detail: errorMessage(e) }),
  });
  return (
    <section className="card stack" aria-labelledby="editor-h">
      <h2 className="card-title" id="editor-h">Code editors</h2>
      <p className="small meta">Chat with Praxis inside VS Code, Cursor, Antigravity or Windsurf, review each edit as a diff, and send problems to it with Fix with Praxis. The editor uses this app's model, keys and settings.</p>
      {q.isPending ? <Skeleton lines={1} /> : q.isError ? <ErrorNotice error={q.error} title="Could not check your editors" /> : q.data.editors.length === 0 ? (
        <Notice tone="warn" title="No editor found">Install VS Code (or Cursor, Antigravity or Windsurf), then come back to this page.</Notice>
      ) : (
        <>
          <ul className="plain-list stack" style={{ gap: 6 }} aria-label="Editors on this computer">
            {q.data.editors.map((e) => (
              <li key={e.name} className="row" style={{ gap: 8, justifyContent: "space-between" }}>
                <strong>{e.name}</strong>
                <span className={e.installed ? "badge" : "meta small"}>{e.installed ? "Installed" : "Not installed"}</span>
              </li>
            ))}
          </ul>
          <div>
            <Button size="sm" variant={q.data.installed ? "quiet" : "primary"} busy={install.isPending} onClick={() => install.mutate()}>
              {q.data.installed ? "Update in all editors" : "Install in all editors"}
            </Button>
          </div>
        </>
      )}
    </section>
  );
}

const PURPOSE_LABELS: Record<string, string> = {
  planning: "Planning tasks", answering: "Writing answers", diagnosis: "Diagnosing problems",
  routing: "Routing (quick choices)", code_synthesis: "Writing new skills", vision: "Reading images",
};

function GoogleCard() {
  const qc = useQueryClient();
  const toast = useToast();
  const [waiting, setWaiting] = useState(false);
  const q = useQuery({ queryKey: ["code", "google"], queryFn: codeGoogle, refetchInterval: waiting ? 2000 : false });
  const [id, setId] = useState("");
  const [secret, setSecret] = useState("");
  const [link, setLink] = useState<string | null>(null);
  useEffect(() => {
    const st = q.data?.signin?.status;
    if (waiting && st && st !== "waiting") {
      setWaiting(false);
      if (st === "connected") toast({ tone: "ok", title: "Google connected", detail: q.data?.email ?? undefined });
      else toast({ tone: "bad", title: "Google sign-in did not finish", detail: q.data?.signin?.error });
    }
  }, [q.data, waiting, toast]);
  const connect = useMutation({
    mutationFn: () => codeGoogleConnect(id, secret),
    onSuccess: (d) => { setWaiting(true); setLink(d.auth_url ?? null); setSecret(""); },
    onError: (e) => toast({ tone: "bad", title: "Could not start Google sign-in", detail: errorMessage(e) }),
  });
  const disconnect = useMutation({ mutationFn: codeGoogleDisconnect, onSuccess: (d) => qc.setQueryData(["code", "google"], d) });
  return (
    <section className="card stack" aria-labelledby="google-h">
      <h2 className="card-title" id="google-h">Google Workspace</h2>
      <p className="small meta">Lets the agent search and read Gmail, save drafts (never send), read and add Calendar events, search Drive, and read or write Docs and Sheets, with your approval for each action.</p>
      {q.isPending ? <Skeleton lines={1} /> : q.data?.connected ? (
        <div className="row" style={{ gap: 8, justifyContent: "space-between" }}>
          <span className="small"><span className="status-dot ok" aria-hidden="true" /> Connected{q.data.email ? ` as ${q.data.email}` : ""}</span>
          <Button size="sm" variant="quiet" busy={disconnect.isPending} onClick={() => disconnect.mutate()}>Disconnect Google</Button>
        </div>
      ) : (
        <form className="stack" style={{ gap: 8 }} onSubmit={(e) => { e.preventDefault(); connect.mutate(); }}>
          <p className="small meta">Use your own OAuth client: in Google Cloud Console create an OAuth client of type Desktop app, and enable the Gmail, Calendar, Drive, Docs and Sheets APIs.</p>
          <TextField label="OAuth client ID" value={id} onChange={(e) => setId(e.target.value)} placeholder="123-abc.apps.googleusercontent.com" spellCheck={false} />
          <TextField label="Client secret" type="password" autoComplete="off" value={secret} onChange={(e) => setSecret(e.target.value)} />
          <div className="row" style={{ gap: 8 }}>
            <Button size="sm" variant="primary" type="submit" busy={connect.isPending || waiting} disabled={!id.trim() || !secret.trim()}>Connect Google</Button>
            {waiting && <span className="small meta">Finish signing in in your browser.</span>}
          </div>
          {waiting && link && <p className="small">If no browser opened, <a href={link} target="_blank" rel="noreferrer">open Google sign-in</a>.</p>}
        </form>
      )}
    </section>
  );
}
