// Copies the static launch page (frontend/site) next to the console build,
// so the API serves it at "/" (see praxis/api/web.py).
import { cpSync, existsSync, rmSync } from "node:fs";
const src = new URL("../site/", import.meta.url);
const dest = new URL("../../praxis/web/site/", import.meta.url);
if (existsSync(new URL("index.html", src))) {
  rmSync(dest, { recursive: true, force: true });
  cpSync(src, dest, { recursive: true, filter: (p) => !p.includes(".taste-skill") && !p.includes("shots") });
  console.log("launch page copied to praxis/web/site");
} else {
  console.log("no launch page yet (frontend/site/index.html); skipped");
}
