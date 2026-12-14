// Minimal Prometheus text-format parser for the console's metric tiles.
export interface Sample { name: string; labels: Record<string, string>; value: number }
export interface Family { name: string; type: string; help: string; samples: Sample[] }

export function parsePrometheus(text: string): Family[] {
  const families = new Map<string, Family>();
  const family = (name: string) => {
    let f = families.get(name);
    if (!f) { f = { name, type: "untyped", help: "", samples: [] }; families.set(name, f); }
    return f;
  };
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    if (!line) continue;
    if (line.startsWith("# HELP ")) { const [, , n, ...h] = line.split(" "); family(n).help = h.join(" "); continue; }
    if (line.startsWith("# TYPE ")) { const [, , n, t] = line.split(" "); family(n).type = t; continue; }
    if (line.startsWith("#")) continue;
    const m = line.match(/^([a-zA-Z_:][\w:]*)(\{([^}]*)\})?\s+(\S+)/);
    if (!m) continue;
    const labels: Record<string, string> = {};
    if (m[3]) for (const pair of m[3].matchAll(/(\w+)="((?:[^"\\]|\\.)*)"/g)) labels[pair[1]] = pair[2];
    const base = m[1].replace(/_(bucket|sum|count|total|created)$/, "");
    const f = families.get(m[1]) ?? families.get(base) ?? family(m[1]);
    f.samples.push({ name: m[1], labels, value: Number(m[4]) });
  }
  return [...families.values()];
}

export function sumMetric(families: Family[], prefix: string): number {
  return families
    .filter((f) => f.name.startsWith(prefix))
    .flatMap((f) => f.samples)
    .filter((s) => !/_(bucket|created)$/.test(s.name))
    .reduce((acc, s) => acc + (Number.isFinite(s.value) ? s.value : 0), 0);
}
