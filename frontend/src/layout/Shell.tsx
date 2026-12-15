import { useQuery } from "@tanstack/react-query";
import { LogOut, Menu, Moon, Sun } from "lucide-react";
import { Suspense, useEffect, useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router";
import { isDesktop } from "@/api/client";
import { codeCreateSession, listTasks } from "@/api/endpoints";
import { useAuth } from "@/auth/AuthContext";
import { Button, Loading } from "@/components/ui";
import { useTheme } from "@/lib/theme";
import { NAV } from "./nav";

export function Shell() {
  const { me, can, signOut } = useAuth();
  const { theme, toggle } = useTheme();
  const [open, setOpen] = useState(false);
  const location = useLocation();
  useEffect(() => setOpen(false), [location.pathname]);
  const navigate = useNavigate();

  // Desktop quick entry (Ctrl+Alt+Space from anywhere): a fresh session, composer ready.
  useEffect(() => {
    if (!isDesktop()) return;
    const quick = async () => {
      try {
        const s = await codeCreateSession({ cwd: null, mode: "default" });
        navigate(`/code/${encodeURIComponent(s.id)}`);
      } catch {
        navigate("/code");
      }
    };
    window.addEventListener("praxis:quick-entry", quick);
    return () => window.removeEventListener("praxis:quick-entry", quick);
  }, [navigate]);

  // Waiting tasks badge on "Tasks": the queue that needs a person.
  const waiting = useQuery({
    queryKey: ["tasks", "waiting-count"],
    queryFn: async () => {
      const [a, c] = await Promise.all([
        listTasks({ status: "awaiting_approval", limit: 200 }),
        listTasks({ status: "awaiting_clarification", limit: 200 }),
      ]);
      return a.tasks.length + c.tasks.length;
    },
    enabled: can("task:read"),
    refetchInterval: 15_000,
  });

  return (
    <div className="shell">
      <a className="skip-link" href="#main">Skip to content</a>
      <nav className="rail" aria-label="Primary" data-open={open} id="primary-nav">
        <NavLink to="/" className="rail-brand" aria-label="Praxis Console home">
          <span className="wm-model">Praxis</span>
          <span className="wm-title">Console</span>
        </NavLink>
        {NAV.map((group) => {
          const items = group.items.filter((i) => (!i.permission || can(i.permission)) && (!i.feature || (me && i.feature(me))));
          if (!items.length) return null;
          return (
            <div className="rail-group" key={group.label}>
              <div className="rail-label">{group.label}</div>
              {items.map((item) => (
                <NavLink key={item.to} to={item.to} end={item.to === "/"} className="rail-link" title={item.label}>
                  <item.icon size={18} strokeWidth={1.5} aria-hidden />
                  <span className="label">{item.label}</span>
                  {item.to === "/tasks" && waiting.data ? (
                    <span className="count" aria-label={`${waiting.data} waiting for you`}>{waiting.data}</span>
                  ) : null}
                </NavLink>
              ))}
            </div>
          );
        })}
        <div className="rail-foot">
          <div className="rail-user" title={me?.email}>
            {me?.email || "System principal"}
            <br />
            {me?.roles.join(", ")}
          </div>
          <a className="btn btn-quiet btn-sm" href="/site/">About Praxis</a>
          <Button variant="quiet" size="sm" icon={<LogOut size={14} aria-hidden />} onClick={signOut}>Sign out</Button>
        </div>
      </nav>
      {open && <div className="scrim" onClick={() => setOpen(false)} aria-hidden />}
      <div className="main">
        <header className="topbar">
          <Button
            variant="quiet"
            className="menu-btn"
            aria-label={open ? "Close menu" : "Open menu"}
            aria-expanded={open}
            aria-controls="primary-nav"
            icon={<Menu size={18} aria-hidden />}
            onClick={() => setOpen((o) => !o)}
          />
          {!isDesktop() && <span className="meta">Tenant <span className="chip">{me?.tenant_id.slice(0, 8)}</span></span>}
          <span className="spacer" />
          <Button
            variant="quiet"
            aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
            icon={theme === "dark" ? <Sun size={16} aria-hidden /> : <Moon size={16} aria-hidden />}
            onClick={toggle}
          />
        </header>
        <main id="main" className="content" tabIndex={-1}>
          <Suspense fallback={<Loading />}>
            <Outlet />
          </Suspense>
        </main>
      </div>
    </div>
  );
}
