import { lazy } from "react";
import { createBrowserRouter, Navigate, Outlet, RouterProvider, useLocation } from "react-router";
import { useAuth } from "@/auth/AuthContext";
import { Loading } from "@/components/ui";
import { Shell } from "@/layout/Shell";
import Login from "@/pages/Login";

const Overview = lazy(() => import("@/pages/Overview"));
const TaskList = lazy(() => import("@/pages/tasks/TaskList"));
const TaskNew = lazy(() => import("@/pages/tasks/TaskNew"));
const TaskDetail = lazy(() => import("@/pages/tasks/TaskDetail"));
const ConversationList = lazy(() => import("@/pages/conversations/ConversationList"));
const ConversationThread = lazy(() => import("@/pages/conversations/ConversationThread"));
const Investigations = lazy(() => import("@/pages/Investigations"));
const Knowledge = lazy(() => import("@/pages/Knowledge"));
const Memory = lazy(() => import("@/pages/Memory"));
const Semantic = lazy(() => import("@/pages/Semantic"));
const SkillList = lazy(() => import("@/pages/skills/SkillList"));
const SkillNew = lazy(() => import("@/pages/skills/SkillNew"));
const Agents = lazy(() => import("@/pages/Agents"));
const DashboardList = lazy(() => import("@/pages/dashboards/DashboardList"));
const DashboardView = lazy(() => import("@/pages/dashboards/DashboardView"));
const DashboardEditor = lazy(() => import("@/pages/dashboards/DashboardEditor"));
const ScheduleList = lazy(() => import("@/pages/schedules/ScheduleList"));
const ScheduleDetail = lazy(() => import("@/pages/schedules/ScheduleDetail"));
const Alerts = lazy(() => import("@/pages/Alerts"));
const Admin = lazy(() => import("@/pages/admin/Admin"));
const Observability = lazy(() => import("@/pages/Observability"));
const CodeHome = lazy(() => import("@/pages/code/CodeHome"));
const CodeSession = lazy(() => import("@/pages/code/CodeSession"));
const CodeSpaces = lazy(() => import("@/pages/code/Workspace").then((m) => ({ default: m.SpacesPage })));
const CodeBackground = lazy(() => import("@/pages/code/Workspace").then((m) => ({ default: m.BackgroundPage })));
const CodeArtifacts = lazy(() => import("@/pages/code/Workspace").then((m) => ({ default: m.ArtifactsPage })));
const CodeTriggers = lazy(() => import("@/pages/code/Workspace").then((m) => ({ default: m.TriggersPage })));
const CodeSecurity = lazy(() => import("@/pages/code/Security"));
const CodeSettingsPage = lazy(() => import("@/pages/code/Settings"));
const CodeUsage = lazy(() => import("@/pages/code/Workspace").then((m) => ({ default: m.UsagePage })));
const Settings = lazy(() => import("@/pages/Settings"));
const NotFound = lazy(() => import("@/pages/NotFound"));

function RequireAuth() {
  const { signedIn, loading } = useAuth();
  const location = useLocation();
  if (loading) return <div style={{ padding: 48 }}><Loading label="Signing in" /></div>;
  if (!signedIn) return <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />;
  return <Outlet />;
}

const router = createBrowserRouter(
  [
    { path: "/login", element: <Login /> },
    {
      element: <RequireAuth />,
      children: [
        {
          element: <Shell />,
          children: [
            { index: true, element: <Overview /> },
            { path: "tasks", element: <TaskList /> },
            { path: "tasks/new", element: <TaskNew /> },
            { path: "tasks/:taskId", element: <TaskDetail /> },
            { path: "conversations", element: <ConversationList /> },
            { path: "conversations/:conversationId", element: <ConversationThread /> },
            { path: "investigations", element: <Investigations /> },
            { path: "knowledge", element: <Knowledge /> },
            { path: "memory", element: <Memory /> },
            { path: "semantic", element: <Semantic /> },
            { path: "skills", element: <SkillList /> },
            { path: "skills/new", element: <SkillNew /> },
            { path: "agents", element: <Agents /> },
            { path: "dashboards", element: <DashboardList /> },
            { path: "dashboards/new", element: <DashboardEditor /> },
            { path: "dashboards/:dashboardId", element: <DashboardView /> },
            { path: "dashboards/:dashboardId/edit", element: <DashboardEditor /> },
            { path: "schedules", element: <ScheduleList /> },
            { path: "schedules/:scheduleId", element: <ScheduleDetail /> },
            { path: "alerts", element: <Alerts /> },
            { path: "admin", element: <Navigate to="/admin/users" replace /> },
            { path: "admin/:tab", element: <Admin /> },
            { path: "observability", element: <Observability /> },
            { path: "code", element: <CodeHome /> },
            { path: "code/spaces", element: <CodeSpaces /> },
            { path: "code/background", element: <CodeBackground /> },
            { path: "code/artifacts", element: <CodeArtifacts /> },
            { path: "code/triggers", element: <CodeTriggers /> },
            { path: "code/usage", element: <CodeUsage /> },
            { path: "code/security", element: <CodeSecurity /> },
            { path: "code/settings", element: <CodeSettingsPage /> },
            { path: "code/:sessionId", element: <CodeSession /> },
            { path: "settings", element: <Settings /> },
            { path: "*", element: <NotFound /> },
          ],
        },
      ],
    },
  ],
  { basename: "/app" },
);

export function App() {
  return <RouterProvider router={router} />;
}
