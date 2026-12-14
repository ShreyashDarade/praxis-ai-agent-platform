import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { fileURLToPath } from "node:url";

// The console is served by the API at /app (praxis/api/web.py). In development
// Vite proxies every API path to the backend, so the browser stays same-origin.
const backend = process.env.PRAXIS_API ?? "http://127.0.0.1:8077";
const apiPaths = [
  "/me", "/health", "/readyz", "/livez", "/metrics", "/intent", "/tasks", "/webhook",
  "/conversations", "/investigations", "/attachments", "/artifacts", "/memory",
  "/semantic", "/skills", "/agents", "/dashboards", "/schedules", "/admin", "/code",
];

export default defineConfig({
  base: "/app/",
  plugins: [react()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  build: {
    outDir: "../praxis/web/console",
    emptyOutDir: true,
    sourcemap: false,
    chunkSizeWarningLimit: 700,
  },
  server: {
    port: 5173,
    proxy: Object.fromEntries(
      apiPaths.map((p) => [p, { target: backend, changeOrigin: false, ws: p === "/tasks" }]),
    ),
  },
});
