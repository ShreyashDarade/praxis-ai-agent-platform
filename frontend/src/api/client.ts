// One way to call the API: same origin, X-API-Key, JSON, a timeout, and one
// error type. See frontend/SYSTEM_DESIGN.md section 4.1.

const KEY_STORAGE = "praxis.apiKey";
const TIMEOUT_MS = 30_000;

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: string,
    public body?: unknown,
  ) {
    super(detail);
    this.name = "ApiError";
  }
}

let unauthorizedHandler: (() => void) | null = null;
export function onUnauthorized(handler: () => void) {
  unauthorizedHandler = handler;
}

export const credentials = {
  get(): string | null {
    try {
      return sessionStorage.getItem(KEY_STORAGE);
    } catch {
      return null;
    }
  },
  set(key: string) {
    sessionStorage.setItem(KEY_STORAGE, key);
  },
  clear() {
    sessionStorage.removeItem(KEY_STORAGE);
  },
};

type Query = Record<string, string | number | boolean | null | undefined>;

export interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  query?: Query;
  form?: FormData;
  signal?: AbortSignal;
  raw?: boolean; // return the Response (streams, text)
  timeoutMs?: number | null;
}

export function buildUrl(path: string, query?: Query): string {
  if (!query) return path;
  const params = new URLSearchParams();
  for (const [k, v] of Object.entries(query)) {
    if (v !== undefined && v !== null && v !== "") params.set(k, String(v));
  }
  const qs = params.toString();
  return qs ? `${path}?${qs}` : path;
}

function detailOf(body: unknown, fallback: string): string {
  if (body && typeof body === "object" && "detail" in body) {
    const d = (body as { detail: unknown }).detail;
    if (typeof d === "string") return d;
    if (Array.isArray(d)) {
      // FastAPI validation errors: [{loc, msg}]
      return d
        .map((e) => {
          const loc = Array.isArray(e?.loc) ? e.loc.filter((p: unknown) => p !== "body").join(".") : "";
          return loc ? `${loc}: ${e?.msg}` : String(e?.msg ?? e);
        })
        .join("; ");
    }
    return JSON.stringify(d);
  }
  return fallback;
}

/** True inside the Praxis desktop app (Tauri), where the backend runs in-process. */
export const isDesktop = (): boolean => typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

/**
 * A streamed request through the desktop pipe: the shell forwards head/chunk/end events
 * from the in-process core over a Tauri channel; they become an ordinary fetch Response.
 * (Plain requests need nothing special: the window's praxis:// scheme serves them.)
 */
async function desktopStream(path: string, init: { method: string; headers: Record<string, string>; body?: BodyInit }): Promise<Response> {
  const { invoke, Channel } = await import("@tauri-apps/api/core");
  const bodyText = typeof init.body === "string" ? init.body : "";
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const stream = new ReadableStream<Uint8Array>({ start: (c) => { controller = c; } });
  return new Promise<Response>((resolve, reject) => {
    const channel = new Channel<{ type: string; status?: number; headers?: Record<string, string>; data?: string }>();
    channel.onmessage = (m) => {
      if (m.type === "head") resolve(new Response(stream, { status: m.status, headers: m.headers }));
      else if (m.type === "chunk" && m.data) controller.enqueue(Uint8Array.from(atob(m.data), (ch) => ch.charCodeAt(0)));
      else if (m.type === "end") controller.close();
    };
    invoke("stream_request", { method: init.method, path, headers: init.headers, body: btoa(unescape(encodeURIComponent(bodyText))), onEvent: channel })
      .catch((err) => reject(new ApiError(0, String(err))));
  });
}

export async function api<T = unknown>(path: string, opts: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  const key = credentials.get();
  if (key) headers["X-API-Key"] = key;
  let body: BodyInit | undefined;
  if (opts.form) body = opts.form;
  else if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }

  const controller = new AbortController();
  const timeout = opts.timeoutMs === null ? null : setTimeout(() => controller.abort(), opts.timeoutMs ?? TIMEOUT_MS);
  opts.signal?.addEventListener("abort", () => controller.abort(), { once: true });

  let res: Response;
  try {
    res = opts.raw && isDesktop()
      ? await desktopStream(buildUrl(path, opts.query), { method: opts.method ?? (body ? "POST" : "GET"), headers, body })
      : await fetch(buildUrl(path, opts.query), {
        method: opts.method ?? (body ? "POST" : "GET"),
        headers,
        body,
        signal: controller.signal,
        credentials: "same-origin",
      });
  } catch (err) {
    if (timeout) clearTimeout(timeout);
    if ((err as Error).name === "AbortError") {
      throw new ApiError(0, opts.signal?.aborted ? "request cancelled" : "the server took too long to answer");
    }
    throw new ApiError(0, "cannot reach the Praxis API (network error)");
  }
  if (timeout && !opts.raw) clearTimeout(timeout);

  if (opts.raw) {
    if (!res.ok) throw new ApiError(res.status, await res.text());
    if (timeout) clearTimeout(timeout);
    return res as unknown as T;
  }

  const text = await res.text();
  let parsed: unknown = undefined;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = text;
    }
  }
  if (!res.ok) {
    if (res.status === 401 && unauthorizedHandler) unauthorizedHandler();
    throw new ApiError(res.status, detailOf(parsed, `${res.status} ${res.statusText}`), parsed);
  }
  return parsed as T;
}

export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return `Your role cannot do this: ${err.detail}`;
    return err.detail;
  }
  return err instanceof Error ? err.message : String(err);
}
