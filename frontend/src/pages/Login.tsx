import { KeyRound } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Navigate, useLocation, useNavigate } from "react-router";
import { errorMessage } from "@/api/client";
import { useAuth } from "@/auth/AuthContext";
import { Button, TextField } from "@/components/ui";

export default function Login() {
  const { signIn, signedIn } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [key, setKey] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const from = (location.state as { from?: string } | null)?.from ?? "/";

  if (signedIn) return <Navigate to={from} replace />;

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!key.trim()) { setError("Paste the API key you were issued."); return; }
    setBusy(true);
    setError(null);
    try {
      await signIn(key);
      navigate(from, { replace: true });
    } catch (err) {
      setError(errorMessage(err).includes("authentication") ? "That key was not accepted. Check it has not been revoked or expired." : errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login">
      <div className="login-mark">
        <h1 className="wordmark" aria-label="Praxis Console">
          <span className="wm-model">Praxis</span>
          <span className="wm-title">Console</span>
        </h1>
        <p className="lead">Run agent tasks, approve what they change, and see the evidence behind every answer.</p>
      </div>
      <form className="card login-card form" onSubmit={submit} noValidate>
        <div className="row"><KeyRound size={18} aria-hidden /><h2 style={{ fontSize: "var(--fs-lead)" }}>Sign in with an API key</h2></div>
        <TextField
          label="API key"
          type="password"
          autoComplete="off"
          value={key}
          onChange={(e) => setKey(e.target.value)}
          error={error}
          hint="Issued with `praxis key-issue` or by an admin under Admin → API keys. Kept for this tab only."
          autoFocus
        />
        <div className="form-actions">
          <Button type="submit" variant="primary" busy={busy}>Sign in</Button>
          <a className="btn btn-quiet" href="/site/">About Praxis</a>
        </div>
      </form>
    </div>
  );
}
