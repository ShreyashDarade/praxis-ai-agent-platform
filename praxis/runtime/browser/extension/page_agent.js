// Injected into the page (isolated world) on demand. Gives the service worker a small API:
// an accessibility-style outline with stable refs, text search, page text, form filling,
// and ref -> element lookups. Refs live in this world only; the page cannot see them.
(() => {
  if (window.__praxis) return;
  const refs = new Map(); // "ref_12" -> WeakRef(element)
  const ids = new WeakMap(); // element -> "ref_12"
  let next = 1;

  const refFor = (el) => {
    let id = ids.get(el);
    if (!id) { id = `ref_${next++}`; ids.set(el, id); refs.set(id, new WeakRef(el)); }
    return id;
  };
  const byRef = (id) => {
    const el = refs.get(id)?.deref();
    if (!el || !el.isConnected) throw new Error(`${id} is no longer on the page; read the page again`);
    return el;
  };

  const ROLE_BY_TAG = {
    A: "link", BUTTON: "button", SELECT: "combobox", TEXTAREA: "textbox", IMG: "img", H1: "heading", H2: "heading",
    H3: "heading", H4: "heading", H5: "heading", H6: "heading", NAV: "navigation", MAIN: "main", HEADER: "banner",
    FOOTER: "contentinfo", FORM: "form", TABLE: "table", UL: "list", OL: "list", LI: "listitem", DIALOG: "dialog",
    LABEL: "label", SUMMARY: "button", OPTION: "option", ASIDE: "complementary", SECTION: "region", P: "paragraph",
  };
  const INPUT_ROLE = { checkbox: "checkbox", radio: "radio", range: "slider", button: "button", submit: "button", reset: "button", search: "searchbox", file: "button" };
  const INTERACTIVE = new Set(["link", "button", "textbox", "searchbox", "combobox", "checkbox", "radio", "slider", "option", "menuitem", "tab", "switch"]);

  const role = (el) => {
    const explicit = el.getAttribute("role");
    if (explicit) return explicit.split(" ")[0];
    if (el.tagName === "INPUT") return INPUT_ROLE[(el.type || "text").toLowerCase()] || "textbox";
    if (el.isContentEditable && el.parentElement && !el.parentElement.isContentEditable) return "textbox";
    return ROLE_BY_TAG[el.tagName] || "";
  };
  const visible = (el) => {
    const s = getComputedStyle(el);
    if (s.display === "none" || s.visibility === "hidden" || Number(s.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const name = (el) => {
    const label = el.getAttribute("aria-label");
    if (label) return label.trim();
    const by = el.getAttribute("aria-labelledby");
    if (by) {
      const t = by.split(" ").map((id) => document.getElementById(id)?.innerText || "").join(" ").trim();
      if (t) return t;
    }
    if (el.labels && el.labels.length) {
      return [...el.labels].map((l) => {
        const copy = l.cloneNode(true);
        copy.querySelectorAll("input, select, textarea, option").forEach((c) => c.remove());
        return copy.textContent;
      }).join(" ").replace(/\s+/g, " ").trim();
    }
    if (el.tagName === "IMG") return (el.alt || "").trim();
    const placeholder = el.getAttribute("placeholder") || el.getAttribute("title");
    if (["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName)) return (placeholder || el.name || "").trim();
    const text = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
    return text.length > 100 ? text.slice(0, 97) + "..." : text || (placeholder || "").trim();
  };
  const state = (el) => {
    const bits = [];
    if (el.disabled) bits.push("disabled");
    if (el.checked) bits.push("checked");
    if (el.getAttribute("aria-expanded") === "true") bits.push("expanded");
    if (el.getAttribute("aria-selected") === "true") bits.push("selected");
    if (document.activeElement === el) bits.push("focused");
    if (["INPUT", "TEXTAREA"].includes(el.tagName) && !["password", "checkbox", "radio", "file"].includes(el.type) && el.value) bits.push(`value="${String(el.value).slice(0, 60)}"`);
    if (el.tagName === "SELECT") bits.push(`value="${el.options[el.selectedIndex]?.text || ""}"`);
    if (el.tagName === "A" && el.href) bits.push(`href="${el.getAttribute("href").slice(0, 80)}"`);
    return bits.length ? " " + bits.join(" ") : "";
  };

  function readPage({ filter = "all", ref_id, depth = 25, max_lines = 600 } = {}) {
    const root = ref_id ? byRef(ref_id) : document.body;
    const lines = [];
    const walk = (el, level, d) => {
      if (lines.length >= max_lines || d > depth || !(el instanceof Element)) return;
      if (["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE", "SVG"].includes(el.tagName.toUpperCase())) return;
      if (el.getAttribute("aria-hidden") === "true" || !visible(el)) return;
      const r = role(el);
      const show = filter === "interactive" ? INTERACTIVE.has(r) : !!r && !(r === "paragraph" && !name(el));
      if (show) {
        const n = name(el);
        lines.push(`${"  ".repeat(level)}- ${r}${n ? ` "${n.replace(/"/g, "'")}"` : ""} [${refFor(el)}]${state(el)}`);
      }
      const kids = el.shadowRoot ? [...el.shadowRoot.children, ...el.children] : [...el.children];
      for (const c of kids) walk(c, show ? level + 1 : level, d + 1);
    };
    walk(root, 0, 0);
    const vp = { width: innerWidth, height: innerHeight, scrollY: Math.round(scrollY), scrollHeight: document.documentElement.scrollHeight };
    return { text: `${document.title}\n${location.href}\nviewport ${vp.width}x${vp.height}, scrolled ${vp.scrollY}/${vp.scrollHeight}\n\n${lines.join("\n") || "(nothing visible)"}${lines.length >= max_lines ? "\n[outline cut; pass ref_id to read one part]" : ""}` };
  }

  function find({ query, limit = 20 }) {
    const words = String(query || "").toLowerCase().split(/\s+/).filter(Boolean);
    if (!words.length) throw new Error("find needs a query");
    const scored = [];
    for (const el of document.querySelectorAll("body *")) {
      const r = role(el);
      if (!r || !visible(el)) continue;
      const hay = `${r} ${name(el)} ${el.getAttribute("placeholder") || ""} ${el.id} ${el.getAttribute("name") || ""}`.toLowerCase();
      const hits = words.filter((w) => hay.includes(w)).length;
      if (hits) scored.push({ el, score: hits * 10 + (INTERACTIVE.has(r) ? 5 : 0) - Math.min(hay.length / 100, 4) });
    }
    scored.sort((a, b) => b.score - a.score);
    const rows = scored.slice(0, limit).map(({ el }) => {
      const b = el.getBoundingClientRect();
      return `- ${role(el)} "${name(el).replace(/"/g, "'")}" [${refFor(el)}] at ${Math.round(b.x + b.width / 2)},${Math.round(b.y + b.height / 2)}${state(el)}`;
    });
    return { text: rows.join("\n") || `nothing matches "${query}"` };
  }

  function pageText({ max_chars = 60000 } = {}) {
    const main = document.querySelector("main, article, [role=main]") || document.body;
    const text = (main.innerText || "").replace(/\n{3,}/g, "\n\n").trim();
    return { text: `${document.title}\n${location.href}\n\n${text.slice(0, max_chars)}${text.length > max_chars ? "\n[cut]" : ""}` };
  }

  function formInput({ ref, value }) {
    const el = byRef(ref);
    el.scrollIntoView({ block: "center" });
    if (el.tagName === "SELECT") {
      const opt = [...el.options].find((o) => o.value === String(value) || o.text.trim() === String(value));
      if (!opt) throw new Error(`no option "${value}"; options: ${[...el.options].map((o) => o.text.trim()).join(", ")}`);
      el.value = opt.value;
    } else if (el.type === "checkbox" || el.type === "radio") {
      el.checked = value === true || value === "true" || value === "on";
    } else if (el.isContentEditable) {
      el.focus(); el.textContent = String(value);
    } else {
      const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto, "value").set.call(el, String(value)); // works with React
    }
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return { text: `set ${ref} to ${el.type === "password" ? "(hidden)" : JSON.stringify(String(value)).slice(0, 80)}` };
  }

  function point({ ref }) {
    const el = byRef(ref);
    el.scrollIntoView({ block: "center", inline: "center" });
    const b = el.getBoundingClientRect();
    return { x: Math.round(b.x + b.width / 2), y: Math.round(b.y + b.height / 2), selector: refSelector(el) };
  }

  function refSelector(el) {
    el.setAttribute("data-praxis-target", "1");
    return "[data-praxis-target]";
  }

  function clearTarget() {
    document.querySelectorAll("[data-praxis-target]").forEach((e) => e.removeAttribute("data-praxis-target"));
    return {};
  }

  function dropImage({ ref, data, media_type = "image/png", filename = "image.png" }) {
    const el = byRef(ref);
    const bytes = Uint8Array.from(atob(data), (c) => c.charCodeAt(0));
    const file = new File([bytes], filename, { type: media_type });
    const dt = new DataTransfer();
    dt.items.add(file);
    if (el.tagName === "INPUT" && el.type === "file") {
      el.files = dt.files;
      el.dispatchEvent(new Event("change", { bubbles: true }));
    } else {
      for (const type of ["dragenter", "dragover", "drop"]) el.dispatchEvent(new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt }));
    }
    return { text: `gave ${filename} to ${ref}` };
  }

  window.__praxis = { readPage, find, pageText, formInput, point, clearTarget, dropImage };
})();
