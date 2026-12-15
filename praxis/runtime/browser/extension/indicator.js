// Shows that Praxis is acting on this page: a thin teal frame and a pill with a Stop button.
(() => {
  if (window.__praxisIndicator) return;
  let host = null, timer = null;
  window.__praxisIndicator = (on) => {
    clearTimeout(timer);
    if (!on) { timer = setTimeout(() => { host?.remove(); host = null; }, 900); return; }
    if (host) return;
    host = document.createElement("praxis-indicator");
    const root = host.attachShadow({ mode: "closed" });
    root.innerHTML = `
      <style>
        .frame { position: fixed; inset: 0; pointer-events: none; z-index: 2147483646;
                 box-shadow: inset 0 0 0 3px #0B6E5F, inset 0 0 22px rgba(11,110,95,.35); }
        .pill { position: fixed; bottom: 16px; left: 50%; transform: translateX(-50%); z-index: 2147483647;
                display: flex; gap: 10px; align-items: center; padding: 6px 6px 6px 14px; border-radius: 999px;
                background: #0f1714; color: #f2f1ec; font: 500 13px/1 system-ui, sans-serif; box-shadow: 0 6px 24px rgba(0,0,0,.25); }
        .dot { width: 8px; height: 8px; border-radius: 50%; background: #41C7B0; animation: pulse 1.2s ease-in-out infinite; }
        button { font: inherit; border: 0; border-radius: 999px; padding: 7px 12px; background: #f2f1ec; color: #0f1714; cursor: pointer; }
        button:focus-visible { outline: 2px solid #41C7B0; outline-offset: 2px; }
        @keyframes pulse { 50% { opacity: .35; } }
        @media (prefers-reduced-motion: reduce) { .dot { animation: none; } }
      </style>
      <div class="frame"></div>
      <div class="pill" role="status"><span class="dot"></span>Praxis is using this page<button type="button">Stop</button></div>`;
    root.querySelector("button").addEventListener("click", () => chrome.runtime.sendMessage({ type: "stop" }));
    document.documentElement.appendChild(host);
  };
})();
