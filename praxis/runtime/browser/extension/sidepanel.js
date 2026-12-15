const $ = (id) => document.getElementById(id);

function render(s) {
  if (!s) return;
  $("dot").classList.toggle("on", s.connected && !s.stopped);
  $("conn").textContent = s.stopped ? "Stopped by you" : s.connected ? "Connected to Praxis" : s.native ? "Waiting for Praxis to start" : "Praxis is not installed for this browser";
  $("detail").textContent = s.connected ? (s.recording ? `Recording a GIF: ${s.frames} frames` : "Praxis works only in the green Praxis tab group.")
    : s.native ? "Open the Praxis app. This panel connects by itself." : "In Praxis, open Settings and choose Connect browser.";
  $("stop").hidden = s.stopped;
  $("resume").hidden = !s.stopped;
  $("reconnect").hidden = s.native;
  const log = $("log");
  log.replaceChildren(...(s.log.length ? [...s.log].reverse().map((l) => {
    const li = document.createElement("li");
    li.className = "log" + (l.ok ? "" : " fail");
    li.innerHTML = `<time></time><span></span>`;
    li.querySelector("time").textContent = new Date(l.at).toLocaleTimeString();
    li.querySelector("span").textContent = `${l.tool} ${l.what}${l.ok ? "" : ` (failed: ${l.error})`}`;
    return li;
  }) : [Object.assign(document.createElement("li"), { className: "muted", textContent: "Nothing yet." })]));
}

async function refreshShortcuts() {
  const { shortcuts = [] } = await chrome.storage.local.get("shortcuts");
  const ul = $("shortcuts");
  ul.replaceChildren(...shortcuts.map((s, i) => {
    const li = document.createElement("li");
    li.className = "short";
    li.innerHTML = `<strong></strong><span class="muted"></span><div><button type="button" class="danger">Delete</button></div>`;
    li.querySelector("strong").textContent = s.name;
    li.querySelector("span").textContent = (s.url ? `${s.url} · ` : "") + s.prompt;
    li.querySelector("button").onclick = async () => { shortcuts.splice(i, 1); await chrome.storage.local.set({ shortcuts }); refreshShortcuts(); };
    return li;
  }));
}

$("add").addEventListener("submit", async (e) => {
  e.preventDefault();
  const { shortcuts: list = [] } = await chrome.storage.local.get("shortcuts");
  const name = $("sc-name").value.trim();
  const next = list.filter((s) => s.name.toLowerCase() !== name.toLowerCase());
  next.push({ name, url: $("sc-url").value.trim() || null, prompt: $("sc-prompt").value.trim(), saved_at: Date.now() });
  await chrome.storage.local.set({ shortcuts: next });
  e.target.reset();
  refreshShortcuts();
});
$("stop").onclick = () => chrome.runtime.sendMessage({ type: "stop" });
$("resume").onclick = () => chrome.runtime.sendMessage({ type: "resume" });
$("reconnect").onclick = () => chrome.runtime.sendMessage({ type: "reconnect" });
chrome.runtime.onMessage.addListener((m) => { if (m.type === "state") render(m.state); });
chrome.runtime.sendMessage({ type: "get_state" }).then(render);
refreshShortcuts();
