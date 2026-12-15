// The chat view: renders what the extension sends, and sends back messages and answers.
const vscode = acquireVsCodeApi();
const log = document.getElementById("log");
const input = document.getElementById("input");
const stopBtn = document.getElementById("stop");
const sendBtn = document.getElementById("send");
const ctrlEnter = document.body.dataset.ctrlEnter === "1";
let streaming = null;

const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; };

// Minimal, safe Markdown: code fences, inline code, bold, paragraphs. Text only, no HTML.
function markdown(target, text) {
  target.replaceChildren();
  const parts = String(text).split(/```(\w*)\n?([\s\S]*?)```/g);
  for (let i = 0; i < parts.length; i++) {
    if (i % 3 === 1) continue;
    if (i % 3 === 2) { const pre = el("pre"); pre.appendChild(el("code", "", parts[i].replace(/\n$/, ""))); target.appendChild(pre); continue; }
    for (const para of parts[i].split(/\n{2,}/)) {
      if (!para.trim()) continue;
      const p = el("p");
      for (const bit of para.split(/(`[^`]+`|\*\*[^*]+\*\*)/g)) {
        if (bit.startsWith("`") && bit.endsWith("`") && bit.length > 1) p.appendChild(el("code", "", bit.slice(1, -1)));
        else if (bit.startsWith("**") && bit.endsWith("**")) p.appendChild(el("strong", "", bit.slice(2, -2)));
        else p.appendChild(document.createTextNode(bit));
      }
      target.appendChild(p);
    }
  }
}

function render(item) {
  if (item.kind === "user") { log.appendChild(el("div", "msg user", item.text)); }
  else if (item.kind === "assistant") { const d = el("div", "msg assistant"); markdown(d, item.text); log.appendChild(d); if (item.streaming) streaming = { node: d, text: item.text }; }
  else if (item.kind === "tool") {
    const d = el("details", "tool" + (item.isError ? " bad" : "")); d.dataset.id = item.id;
    const s = el("summary"); s.appendChild(el("span", "tname", item.name)); s.appendChild(el("span", "tdesc", item.description || ""));
    d.appendChild(s); const pre = el("pre", "tout", item.output || (item.done ? "" : "running...")); d.appendChild(pre); log.appendChild(d);
  } else if (item.kind === "permission") {
    const card = el("section", "perm"); card.dataset.id = item.id; card.setAttribute("aria-label", "Permission request");
    card.appendChild(el("strong", "", item.plan ? "Approve this plan?" : `Allow ${item.tool}?`));
    card.appendChild(el("p", "", item.description || ""));
    if (item.reason) card.appendChild(el("p", "dim", item.reason));
    const row = el("div", "row");
    if (item.hasDiff) { const b = el("button", "secondary", "Review diff"); b.onclick = () => vscode.postMessage({ type: "diff", id: item.id }); row.appendChild(b); }
    const allow = el("button", "", item.hasDiff ? "Accept" : "Allow"); allow.onclick = () => vscode.postMessage({ type: "answer", id: item.id, allow: true });
    const always = el("button", "secondary", "Always allow"); always.onclick = () => vscode.postMessage({ type: "answer", id: item.id, allow: true, remember: true });
    const deny = el("button", "secondary", item.hasDiff ? "Reject" : "Deny"); deny.onclick = () => vscode.postMessage({ type: "answer", id: item.id, allow: false });
    row.append(allow, ...(item.plan || item.hasDiff ? [] : [always]), deny);
    card.appendChild(row);
    if (item.outcome) settle(card, item.outcome === "allowed");
    log.appendChild(card);
    if (!item.outcome) allow.focus();
  } else if (item.kind === "error" || item.kind === "note") { log.appendChild(el("div", "msg " + item.kind, item.text)); }
  log.scrollTop = log.scrollHeight;
}

function settle(card, allowed) {
  card.querySelector(".row")?.remove();
  card.classList.add("settled");
  card.appendChild(el("p", "dim", allowed ? "Allowed" : "Denied"));
}

window.addEventListener("message", ({ data: m }) => {
  if (m.type === "item") render(m.item);
  else if (m.type === "delta") {
    if (!streaming) { const d = el("div", "msg assistant"); log.appendChild(d); streaming = { node: d, text: "" }; }
    streaming.text += m.text; markdown(streaming.node, streaming.text); log.scrollTop = log.scrollHeight;
  } else if (m.type === "assistant_done") { if (streaming) markdown(streaming.node, m.text || streaming.text); else render({ kind: "assistant", text: m.text }); streaming = null; }
  else if (m.type === "tool_result") {
    const d = log.querySelector(`details.tool[data-id="${CSS.escape(m.id)}"]`);
    if (d) { d.querySelector(".tout").textContent = m.output || "(no output)"; if (m.isError) d.classList.add("bad"); }
  } else if (m.type === "permission_result") {
    const c = log.querySelector(`section.perm[data-id="${CSS.escape(m.id)}"]`);
    if (c && !c.classList.contains("settled")) settle(c, m.allowed);
  } else if (m.type === "busy") { stopBtn.hidden = !m.busy; sendBtn.disabled = m.busy; if (!m.busy) streaming = null; }
  else if (m.type === "reset") { log.replaceChildren(); streaming = null; }
  else if (m.type === "replay") { log.replaceChildren(); streaming = null; m.items.forEach(render); stopBtn.hidden = !m.busy; sendBtn.disabled = m.busy; }
  else if (m.type === "insert") { input.value += m.text; input.focus(); }
});

document.getElementById("composer").addEventListener("submit", (e) => {
  e.preventDefault();
  const text = input.value.trim();
  if (!text) return;
  vscode.postMessage({ type: "send", text });
  input.value = "";
});
input.addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  const send = ctrlEnter ? e.ctrlKey || e.metaKey : !e.shiftKey;
  if (send) { e.preventDefault(); document.getElementById("composer").requestSubmit(); }
});
stopBtn.onclick = () => vscode.postMessage({ type: "stop" });
vscode.postMessage({ type: "ready" });
