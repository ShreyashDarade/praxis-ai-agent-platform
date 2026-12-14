// Helpers shared by the two code runtime pages (CodeHome, CodeSession).
import type { ReactNode } from "react";
import { ApiError } from "@/api/client";
import { useAuth } from "@/auth/AuthContext";
import { Notice } from "@/components/ui";

// Permission modes a console user may pick (praxis/runtime/config/schema.py). "bypass" is
// deliberately absent: it switches every check off and is not offered from the browser.
export const CODE_MODES = [
  { value: "default", label: "Default", help: "Asks before every edit and every command." },
  { value: "accept_edits", label: "Accept edits", help: "Edits inside the workspace run without asking; commands still ask." },
  { value: "plan", label: "Plan", help: "Read only until you approve its plan; after that, edits run without asking." },
  { value: "auto", label: "Auto", help: "Edits and read-only or test commands run; anything else asks." },
  { value: "dont_ask", label: "Don't ask", help: "Never asks: anything not allowed by a rule is refused." },
  { value: "read_only", label: "Read only", help: "Nothing may change." },
];

export const modeLabel = (mode: string | undefined) =>
  CODE_MODES.find((m) => m.value === mode)?.label ?? (mode ? mode.replace(/_/g, " ") : "—");

/** Errors from raw (streaming) requests carry the response body as text; pull out `detail`. */
export function detailOf(err: unknown): string {
  if (err instanceof ApiError) {
    try {
      const parsed = JSON.parse(err.detail) as { detail?: unknown };
      if (typeof parsed.detail === "string") return parsed.detail;
    } catch {
      /* not JSON: use as is */
    }
    return err.detail;
  }
  return err instanceof Error ? err.message : String(err);
}

/** Shows why the runtime is unavailable instead of calling it. */
export function CodeGate({ children }: { children: ReactNode }) {
  const { me, can } = useAuth();
  if (!me?.features.code_api) {
    return (
      <Notice tone="warn" title="The code API is off on this server">
        This server does not mount the <code>praxis code</code> runtime, so there are no sessions to open. To turn it on, set{" "}
        <code>PRAXIS_CODE_API_ENABLED=true</code> with authentication on (<code>PRAXIS_AUTH_ENABLED=true</code>) and restart the API.
        Set <code>PRAXIS_CODE_API_WORKSPACE</code> to confine sessions to one project folder.
      </Notice>
    );
  }
  if (!can("code:execute")) {
    return (
      <Notice tone="warn" title="Your role cannot use the code runtime">
        Sessions read and write files and run commands on the server, so they need the code:execute permission, which only the admin role has.
      </Notice>
    );
  }
  return <>{children}</>;
}
