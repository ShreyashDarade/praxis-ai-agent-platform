import {
  Activity, BookOpen, Bot, Boxes, Brain, Code2, Gauge, KeyRound, LayoutDashboard, ListChecks,
  MessagesSquare, Microscope, Settings, Siren, Sigma, Timer, type LucideIcon,
} from "lucide-react";
import type { Me } from "@/api/types";

export interface NavItem {
  to: string;
  label: string;
  icon: LucideIcon;
  permission?: string;
  feature?: (me: Me) => boolean;
}
export interface NavGroup { label: string; items: NavItem[] }

// Grouped by the operator's job (DESIGN.md: Run, Know, Build, Govern, Operate).
export const NAV: NavGroup[] = [
  {
    label: "Run",
    items: [
      { to: "/", label: "Overview", icon: Gauge },
      { to: "/tasks", label: "Tasks", icon: ListChecks, permission: "task:read" },
      { to: "/conversations", label: "Conversations", icon: MessagesSquare, permission: "task:read" },
      { to: "/investigations", label: "Investigations", icon: Microscope, permission: "task:create" },
    ],
  },
  {
    label: "Know",
    items: [
      { to: "/knowledge", label: "Knowledge", icon: BookOpen, permission: "attachment:read" },
      { to: "/memory", label: "Memory", icon: Brain, permission: "task:read" },
      { to: "/semantic", label: "Semantic layer", icon: Sigma, permission: "task:read" },
    ],
  },
  {
    label: "Build",
    items: [
      { to: "/skills", label: "Skills", icon: Boxes, permission: "skill:read" },
      { to: "/agents", label: "Agents", icon: Bot, permission: "skill:read" },
      { to: "/dashboards", label: "Dashboards", icon: LayoutDashboard, permission: "dashboard:read" },
      { to: "/schedules", label: "Schedules", icon: Timer, permission: "schedule:read" },
      { to: "/code", label: "Code", icon: Code2, permission: "code:execute", feature: (me) => me.features.code_api },
    ],
  },
  {
    label: "Govern",
    items: [
      { to: "/admin", label: "Admin", icon: KeyRound, permission: "tenant:admin" },
      { to: "/alerts", label: "Alerts", icon: Siren },
    ],
  },
  {
    label: "Operate",
    items: [
      { to: "/observability", label: "Observability", icon: Activity },
      { to: "/settings", label: "Settings", icon: Settings },
    ],
  },
];
