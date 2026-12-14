import { useAuth } from "@/auth/AuthContext";
import { Button, Card, PageHeader, Segmented } from "@/components/ui";
import { useTheme } from "@/lib/theme";

export default function Settings() {
  const { me, signOut } = useAuth();
  const { theme, setTheme } = useTheme();
  return (
    <>
      <PageHeader eyebrow="Operate" title="Settings" lead="Preferences for this browser, and what your key allows." />
      <div className="grid grid-2">
        <Card title="Appearance">
          <Segmented label="Theme" value={theme} options={[{ value: "light", label: "Light" }, { value: "dark", label: "Dark" }]} onChange={setTheme} />
        </Card>
        <Card title="Your access">
          <div className="stack small">
            <div><span className="muted">Signed in as</span> {me?.email || "system principal"}</div>
            <div><span className="muted">Roles</span> {me?.roles.join(", ") || "—"}</div>
            <div><span className="muted">Key scopes</span> {me?.scopes ? me.scopes.join(", ") : "not narrowed"}</div>
            <div className="row">{me?.permissions.map((p) => <span key={p} className="chip">{p}</span>)}</div>
            <div><Button onClick={signOut}>Sign out</Button></div>
          </div>
        </Card>
      </div>
    </>
  );
}
