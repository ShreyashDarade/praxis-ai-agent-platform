// Praxis browser extension: the service worker.
// Connects to Praxis through the native host, runs the browser tools Praxis asks for, and
// keeps the agent inside its own "Praxis" tab group so it never touches your other tabs.

const HOST = "ai.praxis.browser";
const MAX_SIDE = 1280;
const state = {
  port: null, connected: false, detail: "", stopped: false,
  groupId: null, attached: new Set(), console: {}, network: {}, scale: {},
  recording: false, frames: [], log: [], chunks: {},
};

// ---------------------------------------------------------------- bridge

function connect() {
  try {
    state.port = chrome.runtime.connectNative(HOST);
  } catch (e) {
    state.detail = String(e); broadcast(); return;
  }
  state.port.onMessage.addListener(onHostMessage);
  state.port.onDisconnect.addListener(() => {
    state.detail = chrome.runtime.lastError?.message || "native host closed";
    state.port = null; state.connected = false; broadcast();
    setTimeout(connect, 5000);
  });
  const ua = navigator.userAgent;
  const browser = ua.includes("Edg/") ? "edge" : ua.includes("Brave") ? "brave" : "chrome";
  state.port.postMessage({ type: "hello", browser, version: chrome.runtime.getManifest().version });
}

function onHostMessage(msg) {
  if (msg.type === "chunk") {
    const parts = (state.chunks[msg.cid] ||= []);
    parts[msg.seq] = msg.data;
    if (!msg.last) return;
    delete state.chunks[msg.cid];
    msg = JSON.parse(parts.join(""));
  }
  if (msg.type === "status") { state.connected = !!msg.connected; state.detail = msg.detail || ""; broadcast(); return; }
  if (msg.type === "call") runCall(msg);
}

function reply(id, ok, payload) {
  state.port?.postMessage(ok ? { type: "result", id, ok: true, result: payload } : { type: "result", id, ok: false, error: String(payload) });
}

function event(name, data = {}) {
  state.port?.postMessage({ type: "event", name, ...data });
}

function broadcast() {
  chrome.runtime.sendMessage({ type: "state", state: publicState() }).catch(() => {});
}

function publicState() {
  return { connected: state.connected, native: !!state.port, detail: state.detail, stopped: state.stopped, groupId: state.groupId, recording: state.recording, frames: state.frames.length, log: state.log.slice(-30) };
}

async function runCall({ id, tool, args }) {
  const started = Date.now();
  try {
    if (state.stopped && tool !== "shortcuts_list") throw new Error("You stopped Praxis in the browser. Resume it from the Praxis side panel to continue.");
    const fn = TOOLS[tool];
    if (!fn) throw new Error(`unknown browser tool ${tool}`);
    await indicator(true, args?.tab_id);
    const result = await fn(args || {});
    reply(id, true, result);
    note(tool, args, true, Date.now() - started);
  } catch (e) {
    reply(id, false, e?.message || e);
    note(tool, args, false, Date.now() - started, e?.message);
  } finally {
    indicator(false, args?.tab_id).catch(() => {});
  }
}

function note(tool, args, ok, ms, error) {
  const what = args?.action || args?.url || args?.query || args?.ref || "";
  state.log.push({ at: Date.now(), tool, what: String(what).slice(0, 80), ok, ms, error: error?.slice(0, 120) });
  state.log = state.log.slice(-100);
  broadcast();
}

// ---------------------------------------------------------------- policy and tabs

async function blocked(url) {
  try {
    const { blockedUrlPatterns = [] } = await chrome.storage.managed.get("blockedUrlPatterns");
    const { userBlocked = [] } = await chrome.storage.local.get("userBlocked");
    return [...blockedUrlPatterns, ...userBlocked].find((p) => new RegExp("^" + p.split("*").map((s) => s.replace(/[.+?^${}()|[\]\\]/g, "\\$&")).join(".*") + "$").test(url));
  } catch { return null; }
}

async function ensureGroup(tabId) {
  if (state.groupId !== null) {
    try { await chrome.tabGroups.get(state.groupId); } catch { state.groupId = null; }
  }
  if (state.groupId === null) {
    state.groupId = await chrome.tabs.group({ tabIds: [tabId] });
    await chrome.tabGroups.update(state.groupId, { title: "Praxis", color: "green" });
    await chrome.storage.session.set({ groupId: state.groupId });
  } else {
    await chrome.tabs.group({ tabIds: [tabId], groupId: state.groupId });
  }
}

async function groupTabs() {
  if (state.groupId === null) return [];
  try { return await chrome.tabs.query({ groupId: state.groupId }); } catch { return []; }
}

async function tabFor(args) {
  if (args.tab_id !== undefined && args.tab_id !== null) {
    const tab = await chrome.tabs.get(Number(args.tab_id));
    if (tab.groupId !== state.groupId) throw new Error(`tab ${tab.id} is not in the Praxis tab group; use tabs_context to see the tabs you may use`);
    return tab;
  }
  const tabs = await groupTabs();
  const tab = tabs.find((t) => t.active) || tabs[0];
  if (tab) return tab;
  const created = await chrome.tabs.create({ url: "about:blank", active: true });
  await ensureGroup(created.id);
  return chrome.tabs.get(created.id);
}

async function checkUrl(tab) {
  const hit = tab.url && (await blocked(tab.url));
  if (hit) throw new Error(`this page is blocked by policy (${hit})`);
}

async function page(tab, fn, args = {}) {
  await checkUrl(tab);
  await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["page_agent.js"] });
  const [res] = await chrome.scripting.executeScript({
    target: { tabId: tab.id },
    func: (name, a) => { try { return { ok: true, value: window.__praxis[name](a) }; } catch (e) { return { ok: false, error: String(e.message || e) }; } },
    args: [fn, args],
  });
  if (!res?.result?.ok) throw new Error(res?.result?.error || "the page did not answer");
  return res.result.value;
}

function waitForLoad(tabId, timeout = 20000) {
  return new Promise((resolve) => {
    const done = () => { chrome.tabs.onUpdated.removeListener(listener); clearTimeout(timer); resolve(); };
    const listener = (id, info) => { if (id === tabId && info.status === "complete") done(); };
    const timer = setTimeout(done, timeout);
    chrome.tabs.onUpdated.addListener(listener);
  });
}

// ---------------------------------------------------------------- debugger (input, console, network)

async function attach(tabId) {
  if (state.attached.has(tabId)) return;
  await chrome.debugger.attach({ tabId }, "1.3");
  state.attached.add(tabId);
  state.console[tabId] = state.console[tabId] || [];
  state.network[tabId] = state.network[tabId] || {};
  await cdp(tabId, "Runtime.enable");
  await cdp(tabId, "Log.enable");
  await cdp(tabId, "Network.enable");
}

function cdp(tabId, method, params = {}) {
  return chrome.debugger.sendCommand({ tabId }, method, params);
}

chrome.debugger.onDetach.addListener(({ tabId }) => state.attached.delete(tabId));
chrome.debugger.onEvent.addListener(({ tabId }, method, p) => {
  const logs = (state.console[tabId] ||= []);
  if (method === "Runtime.consoleAPICalled") {
    logs.push({ level: p.type, text: p.args.map((a) => a.value ?? a.description ?? a.type).join(" "), at: Date.now(), url: p.stackTrace?.callFrames?.[0]?.url });
  } else if (method === "Runtime.exceptionThrown") {
    logs.push({ level: "exception", text: p.exceptionDetails?.exception?.description || p.exceptionDetails?.text, at: Date.now(), url: p.exceptionDetails?.url });
  } else if (method === "Log.entryAdded") {
    logs.push({ level: p.entry.level, text: p.entry.text, at: Date.now(), url: p.entry.url });
  } else if (method.startsWith("Network.")) {
    const reqs = (state.network[tabId] ||= {});
    if (method === "Network.requestWillBeSent") reqs[p.requestId] = { method: p.request.method, url: p.request.url, type: p.type, at: Date.now() };
    else if (method === "Network.responseReceived" && reqs[p.requestId]) Object.assign(reqs[p.requestId], { status: p.response.status, mime: p.response.mimeType });
    else if (method === "Network.loadingFailed" && reqs[p.requestId]) Object.assign(reqs[p.requestId], { failed: p.errorText });
    const ids = Object.keys(reqs);
    if (ids.length > 500) for (const k of ids.slice(0, ids.length - 500)) delete reqs[k];
  }
  if (logs.length > 500) logs.splice(0, logs.length - 500);
});

const KEYS = {
  enter: [13, "Enter", "\r"], tab: [9, "Tab"], escape: [27, "Escape"], esc: [27, "Escape"], backspace: [8, "Backspace"],
  delete: [46, "Delete"], space: [32, " ", " "], arrowup: [38, "ArrowUp"], arrowdown: [40, "ArrowDown"], arrowleft: [37, "ArrowLeft"],
  arrowright: [39, "ArrowRight"], up: [38, "ArrowUp"], down: [40, "ArrowDown"], left: [37, "ArrowLeft"], right: [39, "ArrowRight"],
  home: [36, "Home"], end: [35, "End"], pageup: [33, "PageUp"], pagedown: [34, "PageDown"],
};
const MODS = { alt: 1, ctrl: 2, control: 2, meta: 4, cmd: 4, shift: 8 };

async function pressKeys(tabId, combo) {
  for (const chord of String(combo).split(" ").filter(Boolean)) {
    const parts = chord.split("+");
    const main = parts.pop();
    const modifiers = parts.reduce((m, p) => m | (MODS[p.toLowerCase()] || 0), 0);
    const known = KEYS[main.toLowerCase()];
    const code = known ? known[0] : main.toUpperCase().charCodeAt(0);
    const key = known ? known[1] : main;
    const text = modifiers & ~8 ? undefined : known ? known[2] : main.length === 1 ? main : undefined;
    await cdp(tabId, "Input.dispatchKeyEvent", { type: text ? "keyDown" : "rawKeyDown", key, windowsVirtualKeyCode: code, modifiers, text });
    await cdp(tabId, "Input.dispatchKeyEvent", { type: "keyUp", key, windowsVirtualKeyCode: code, modifiers });
  }
}

async function mouse(tabId, type, x, y, extra = {}) {
  await cdp(tabId, "Input.dispatchMouseEvent", { type, x, y, button: "left", clickCount: 1, ...extra });
}

// ---------------------------------------------------------------- screenshots and GIF frames

async function shot(tab, { quality = 70, region } = {}) {
  await checkUrl(tab);
  if (!tab.active) { await chrome.tabs.update(tab.id, { active: true }); await new Promise((r) => setTimeout(r, 150)); }
  let dataUrl;
  for (let attempt = 0; ; attempt++) {
    try { dataUrl = await chrome.tabs.captureVisibleTab(tab.windowId, { format: "jpeg", quality }); break; }
    catch (e) {
      // Chrome allows two captures a second; wait out the quota rather than fail.
      if (attempt < 4 && /MAX_CAPTURE|quota/i.test(String(e?.message))) { await new Promise((r) => setTimeout(r, 600)); continue; }
      throw e;
    }
  }
  const bitmap = await createImageBitmap(await (await fetch(dataUrl)).blob());
  const [{ result: vp }] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: () => ({ w: innerWidth, h: innerHeight }) });
  const dpr = bitmap.width / vp.w;
  let sx = 0, sy = 0, sw = bitmap.width, sh = bitmap.height, outW = vp.w, outH = vp.h;
  if (region) {
    [sx, sy] = [region[0] * dpr, region[1] * dpr];
    [sw, sh] = [(region[2] - region[0]) * dpr, (region[3] - region[1]) * dpr];
    outW = Math.round(sw); outH = Math.round(sh);
  }
  const scale = Math.min(1, MAX_SIDE / Math.max(outW, outH));
  outW = Math.round(outW * scale); outH = Math.round(outH * scale);
  const canvas = new OffscreenCanvas(outW, outH);
  canvas.getContext("2d").drawImage(bitmap, sx, sy, sw, sh, 0, 0, outW, outH);
  const blob = await canvas.convertToBlob({ type: "image/jpeg", quality: quality / 100 });
  const buf = new Uint8Array(await blob.arrayBuffer());
  let bin = ""; for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode(...buf.subarray(i, i + 0x8000));
  if (!region) state.scale[tab.id] = scale;
  return { data: btoa(bin), media_type: "image/jpeg", width: outW, height: outH, viewport: vp };
}

async function frame(tab, action) {
  if (!state.recording) return;
  try {
    const img = await shot(tab, { quality: 55 });
    state.frames.push({ ...img, action, at: Date.now() });
    if (state.frames.length > 80) state.frames.shift();
  } catch { /* a frame is best effort */ }
}

const toPage = (tab, xy) => {
  const s = state.scale[tab.id] || 1;
  return [Math.round(xy[0] / s), Math.round(xy[1] / s)];
};

// ---------------------------------------------------------------- tools

const TOOLS = {
  async tabs_context() {
    const tabs = await groupTabs();
    return { text: tabs.length ? tabs.map((t) => `${t.active ? "*" : " "} ${t.id}  ${t.title}  ${t.url}`).join("\n") : "The Praxis tab group is empty. tabs_create opens a tab in it.", tabs: tabs.map((t) => ({ id: t.id, title: t.title, url: t.url, active: t.active })) };
  },

  async tabs_create({ url = "about:blank" }) {
    if (await blocked(url)) throw new Error("that address is blocked by policy");
    const tab = await chrome.tabs.create({ url, active: true });
    await ensureGroup(tab.id);
    if (url !== "about:blank") await waitForLoad(tab.id);
    return { text: `opened tab ${tab.id}`, tab_id: tab.id };
  },

  async tabs_close({ tab_id }) {
    const tab = await tabFor({ tab_id });
    await chrome.tabs.remove(tab.id);
    return { text: `closed tab ${tab.id}` };
  },

  async navigate({ url, tab_id }) {
    const tab = await tabFor({ tab_id });
    if (url === "back") await chrome.tabs.goBack(tab.id);
    else if (url === "forward") await chrome.tabs.goForward(tab.id);
    else {
      const target = /^[a-z]+:/i.test(url) ? url : `https://${url}`;
      if (await blocked(target)) throw new Error("that address is blocked by policy");
      await chrome.tabs.update(tab.id, { url: target });
    }
    await waitForLoad(tab.id);
    const now = await chrome.tabs.get(tab.id);
    await frame(now, { type: "navigate", url: now.url });
    return { text: `${now.title}\n${now.url}` };
  },

  async read_page({ tab_id, filter, ref_id, depth }) {
    return page(await tabFor({ tab_id }), "readPage", { filter, ref_id, depth });
  },

  async find({ tab_id, query }) {
    return page(await tabFor({ tab_id }), "find", { query });
  },

  async get_page_text({ tab_id }) {
    return page(await tabFor({ tab_id }), "pageText");
  },

  async form_input({ tab_id, ref, value }) {
    const tab = await tabFor({ tab_id });
    const out = await page(tab, "formInput", { ref, value });
    await frame(tab, { type: "input", ref });
    return out;
  },

  async computer(args) {
    const tab = await tabFor(args);
    const a = args.action;
    if (a === "screenshot") {
      const img = await shot(tab);
      return { text: `screenshot ${img.width}x${img.height} of a ${img.viewport.w}x${img.viewport.h} viewport; give coordinates in the screenshot's pixels`, images: [{ media_type: img.media_type, data: img.data }] };
    }
    if (a === "zoom") {
      if (!args.region) throw new Error("zoom needs region [x0, y0, x1, y1] in screenshot pixels");
      const s = state.scale[tab.id] || 1;
      const img = await shot(tab, { region: args.region.map((v) => v / s), quality: 85 });
      return { text: `zoomed ${args.region.join(",")}`, images: [{ media_type: img.media_type, data: img.data }] };
    }
    if (a === "wait") { await new Promise((r) => setTimeout(r, Math.min(10, Number(args.duration || 1)) * 1000)); return { text: "waited" }; }
    await checkUrl(tab);
    await attach(tab.id);
    let x, y;
    if (args.ref) ({ x, y } = await page(tab, "point", { ref: args.ref }));
    else if (args.coordinate) [x, y] = toPage(tab, args.coordinate);
    const needsPoint = ["left_click", "right_click", "double_click", "triple_click", "hover", "left_click_drag", "scroll"].includes(a);
    if (needsPoint && x === undefined) throw new Error(`${a} needs coordinate [x, y] or ref`);
    if (["left_click", "right_click", "double_click", "triple_click"].includes(a)) {
      const button = a === "right_click" ? "right" : "left";
      const count = a === "double_click" ? 2 : a === "triple_click" ? 3 : 1;
      const modifiers = String(args.text || "").split("+").reduce((m, p) => m | (MODS[p.toLowerCase()] || 0), 0);
      await mouse(tab.id, "mouseMoved", x, y);
      for (let i = 1; i <= count; i++) {
        await mouse(tab.id, "mousePressed", x, y, { button, clickCount: i, modifiers });
        await mouse(tab.id, "mouseReleased", x, y, { button, clickCount: i, modifiers });
      }
      await new Promise((r) => setTimeout(r, 300));
      await frame(tab, { type: "click", x, y });
      return { text: `${a} at ${args.coordinate || args.ref}` };
    }
    if (a === "hover") { await mouse(tab.id, "mouseMoved", x, y, { button: "none" }); return { text: "hovered" }; }
    if (a === "left_click_drag") {
      if (!args.to_coordinate) throw new Error("left_click_drag needs to_coordinate [x, y]");
      const [tx, ty] = toPage(tab, args.to_coordinate);
      await mouse(tab.id, "mouseMoved", x, y, { button: "none" });
      await mouse(tab.id, "mousePressed", x, y);
      for (let i = 1; i <= 8; i++) await mouse(tab.id, "mouseMoved", x + ((tx - x) * i) / 8, y + ((ty - y) * i) / 8);
      await mouse(tab.id, "mouseReleased", tx, ty);
      await frame(tab, { type: "drag", x: tx, y: ty });
      return { text: "dragged" };
    }
    if (a === "scroll") {
      const amount = Number(args.scroll_amount || 3) * 100;
      const dir = args.scroll_direction || "down";
      const [dx, dy] = dir === "up" ? [0, -amount] : dir === "left" ? [-amount, 0] : dir === "right" ? [amount, 0] : [0, amount];
      await mouse(tab.id, "mouseWheel", x, y, { button: "none", deltaX: dx, deltaY: dy });
      await new Promise((r) => setTimeout(r, 250));
      await frame(tab, { type: "scroll", x, y });
      return { text: `scrolled ${dir}` };
    }
    if (a === "scroll_to") {
      if (!args.ref) throw new Error("scroll_to needs ref");
      await page(tab, "point", { ref: args.ref });
      return { text: `scrolled ${args.ref} into view` };
    }
    if (a === "type") {
      if (!args.text) throw new Error("type needs text");
      await cdp(tab.id, "Input.insertText", { text: String(args.text) });
      await frame(tab, { type: "type" });
      return { text: `typed ${String(args.text).length} characters` };
    }
    if (a === "key") {
      if (!args.text) throw new Error("key needs text, e.g. 'Enter' or 'ctrl+a'");
      const times = Math.min(50, Number(args.repeat || 1));
      for (let i = 0; i < times; i++) await pressKeys(tab.id, args.text);
      await frame(tab, { type: "key", key: args.text });
      return { text: `pressed ${args.text}` };
    }
    throw new Error(`unknown computer action ${a}`);
  },

  async javascript({ tab_id, code }) {
    const tab = await tabFor({ tab_id });
    await checkUrl(tab);
    await attach(tab.id);
    const res = await cdp(tab.id, "Runtime.evaluate", { expression: `(async () => { ${code} })()`, awaitPromise: true, returnByValue: true, userGesture: true, timeout: 20000 });
    if (res.exceptionDetails) throw new Error(res.exceptionDetails.exception?.description || res.exceptionDetails.text);
    const value = res.result?.value;
    return { text: value === undefined ? "(no value; end your code with return to see a result)" : typeof value === "string" ? value : JSON.stringify(value, null, 2).slice(0, 50000) };
  },

  async read_console_messages({ tab_id, pattern, only_errors, clear, limit = 100 }) {
    const tab = await tabFor({ tab_id });
    await attach(tab.id);
    let logs = state.console[tab.id] || [];
    if (only_errors) logs = logs.filter((l) => ["error", "exception"].includes(l.level));
    if (pattern) { const re = new RegExp(pattern, "i"); logs = logs.filter((l) => re.test(l.text || "")); }
    const out = logs.slice(-limit).map((l) => `[${l.level}] ${l.text}${l.url ? `  (${l.url})` : ""}`).join("\n");
    if (clear) state.console[tab.id] = [];
    return { text: out || "no console messages yet (they are captured from the first browser tool call on this tab)" };
  },

  async read_network_requests({ tab_id, url_pattern, clear, limit = 100 }) {
    const tab = await tabFor({ tab_id });
    await attach(tab.id);
    let reqs = Object.values(state.network[tab.id] || {});
    if (url_pattern) reqs = reqs.filter((r) => r.url.includes(url_pattern));
    const out = reqs.slice(-limit).map((r) => `${r.method} ${r.status ?? (r.failed ? "failed" : "...")} ${r.url}${r.failed ? `  (${r.failed})` : ""}`).join("\n");
    if (clear) state.network[tab.id] = {};
    return { text: out || "no requests captured yet (reload the page after the first browser tool call)" };
  },

  async resize_window({ tab_id, width, height }) {
    const tab = await tabFor({ tab_id });
    await chrome.windows.update(tab.windowId, { width: Number(width), height: Number(height), state: "normal" });
    return { text: `window resized to ${width}x${height}` };
  },

  async file_upload({ tab_id, ref, paths }) {
    const tab = await tabFor({ tab_id });
    await checkUrl(tab);
    await attach(tab.id);
    await page(tab, "point", { ref });
    const { root } = await cdp(tab.id, "DOM.getDocument", { depth: 0 });
    const { nodeId } = await cdp(tab.id, "DOM.querySelector", { nodeId: root.nodeId, selector: "[data-praxis-target]" });
    await page(tab, "clearTarget");
    if (!nodeId) throw new Error(`${ref} was not found`);
    await cdp(tab.id, "DOM.setFileInputFiles", { nodeId, files: paths });
    return { text: `attached ${paths.length} file(s) to ${ref}` };
  },

  async upload_image({ tab_id, ref, data, media_type, filename }) {
    const tab = await tabFor({ tab_id });
    return page(tab, "dropImage", { ref, data, media_type, filename });
  },

  async gif({ action }) {
    if (action === "start") { state.recording = true; state.frames = []; broadcast(); return { text: "recording: every action now adds a frame" }; }
    if (action === "stop") { state.recording = false; broadcast(); return { text: `stopped with ${state.frames.length} frames` }; }
    if (action === "frames") { return { text: `${state.frames.length} frames`, frames: state.frames }; }
    if (action === "clear") { state.frames = []; broadcast(); return { text: "frames cleared" }; }
    throw new Error("gif action is start, stop, frames or clear");
  },

  async shortcuts_list() {
    const { shortcuts = [] } = await chrome.storage.local.get("shortcuts");
    return { text: shortcuts.length ? shortcuts.map((s) => `- ${s.name}${s.url ? ` (starts at ${s.url})` : ""}: ${s.prompt.slice(0, 120)}`).join("\n") : "No shortcuts saved. You can add them in the Praxis side panel.", shortcuts };
  },

  async shortcuts_execute({ name }) {
    const { shortcuts = [] } = await chrome.storage.local.get("shortcuts");
    const s = shortcuts.find((x) => x.name.toLowerCase() === String(name).toLowerCase());
    if (!s) throw new Error(`no shortcut named "${name}"`);
    if (s.url) await TOOLS.navigate({ url: s.url });
    return { text: `Follow this saved workflow "${s.name}":\n${s.prompt}`, shortcut: s };
  },

  async batch({ actions = [] }) {
    const results = [];
    for (const step of actions.slice(0, 20)) {
      if (step.tool === "batch") throw new Error("batches cannot nest");
      const fn = TOOLS[step.tool];
      if (!fn) throw new Error(`unknown tool in batch: ${step.tool}`);
      try { results.push({ tool: step.tool, ok: true, ...(await fn(step.args || {})) }); }
      catch (e) { results.push({ tool: step.tool, ok: false, error: e.message }); break; }
    }
    const images = results.flatMap((r) => r.images || []).slice(-2);
    return { text: results.map((r, i) => `${i + 1}. ${r.tool}: ${r.ok ? r.text : "failed: " + r.error}`).join("\n"), images };
  },
};

// ---------------------------------------------------------------- visual indicator

async function indicator(on, tabId) {
  const tabs = tabId ? [{ id: Number(tabId) }] : await groupTabs();
  for (const t of tabs.slice(0, 5)) {
    try {
      const tab = await chrome.tabs.get(t.id);
      if (!/^https?:|^file:/.test(tab.url || "")) continue;
      await chrome.scripting.executeScript({ target: { tabId: t.id }, files: ["indicator.js"] });
      await chrome.scripting.executeScript({ target: { tabId: t.id }, func: (v) => window.__praxisIndicator?.(v), args: [on] });
    } catch { /* restricted page */ }
  }
}

// ---------------------------------------------------------------- side panel and page messages

chrome.runtime.onMessage.addListener((msg, sender, respond) => {
  if (msg.type === "get_state") { respond(publicState()); return; }
  if (msg.type === "stop") { state.stopped = true; event("user_stopped"); broadcast(); respond({ ok: true }); return; }
  if (msg.type === "resume") { state.stopped = false; event("user_resumed"); broadcast(); respond({ ok: true }); return; }
  if (msg.type === "reconnect") { if (!state.port) connect(); respond({ ok: true }); return; }
});

chrome.action.onClicked.addListener((tab) => chrome.sidePanel.open({ windowId: tab.windowId }));
chrome.tabGroups.onRemoved.addListener((g) => { if (g.id === state.groupId) state.groupId = null; });
chrome.storage.session.get("groupId").then(({ groupId }) => { if (groupId !== undefined) state.groupId = groupId; });
chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});

connect();
