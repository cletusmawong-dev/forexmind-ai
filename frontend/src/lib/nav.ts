import type { LucideIcon } from "lucide-react";
import {
  BarChart3,
  Bell,
  BookOpen,
  Bot,
  CandlestickChart,
  FlaskConical,
  Home,
  Layers,
  LayoutGrid,
  Newspaper,
  Radio,
  Settings,
  Shield,
  ShieldCheck,
  Users,
  Wallet,
  Zap,
  Network,
} from "lucide-react";

export type NavItem = {
  to: string;
  label: string;
  desc?: string;
  icon: LucideIcon;
};

/** Primary destinations in the floating pill. Everything else lives in More. */
export const PRIMARY_TABS: NavItem[] = [
  { to: "/", label: "Home", icon: Home },
  { to: "/signals", label: "Signals", icon: Radio },
  { to: "/positions", label: "Positions", icon: Wallet },
  { to: "/charts", label: "Charts", icon: CandlestickChart },
  { to: "/more", label: "More", icon: LayoutGrid },
];

/** Secondary destinations. Every screen in the router is listed here or in PRIMARY_TABS. */
export const MORE_LINKS: NavItem[] = [
  { to: "/risk", label: "Risk", desc: "Challenge limits and the kill switch", icon: Shield },
  { to: "/agent", label: "AI Manager", desc: "Decisions and the live agent", icon: Bot },
  { to: "/news", label: "News", desc: "Calendar and event risk", icon: Newspaper },
  { to: "/journal", label: "Journal", desc: "Trade log and lessons", icon: BookOpen },
  { to: "/strategies", label: "Strategies", desc: "Live, sleeping, research", icon: Layers },
  { to: "/analytics", label: "Analytics", desc: "Performance deep-dive", icon: BarChart3 },
  { to: "/execution", label: "Execution", desc: "Bridge, orders, ledger", icon: Zap },
  { to: "/learning", label: "Research Lab", desc: "Experiments and evidence", icon: FlaskConical },
  { to: "/pipeline", label: "Pipeline", desc: "Strategy research", icon: Network },
  { to: "/community", label: "Community", desc: "Ideas and setups", icon: Users },
  { to: "/notifications", label: "Notifications", desc: "History and Telegram", icon: Bell },
  { to: "/settings", label: "Settings", desc: "Accounts, risk, appearance", icon: Settings },
  { to: "/admin", label: "Admin", desc: "Users and owner tools", icon: ShieldCheck },
];

export const SIDEBAR_LINKS: NavItem[] = [
  { to: "/", label: "Dashboard", icon: Home },
  { to: "/signals", label: "Signals", icon: Radio },
  { to: "/positions", label: "Positions", icon: Wallet },
  { to: "/risk", label: "Risk", icon: Shield },
  { to: "/charts", label: "Charts", icon: CandlestickChart },
  { to: "/agent", label: "AI Manager", icon: Bot },
  { to: "/strategies", label: "Strategies", icon: Layers },
  { to: "/analytics", label: "Analytics", icon: BarChart3 },
  { to: "/journal", label: "Journal", icon: BookOpen },
  { to: "/news", label: "News", icon: Newspaper },
  { to: "/execution", label: "Execution", icon: Zap },
  { to: "/learning", label: "Research", icon: FlaskConical },
  { to: "/pipeline", label: "Pipeline", icon: Network },
  { to: "/community", label: "Community", icon: Users },
  { to: "/notifications", label: "Notifications", icon: Bell },
  { to: "/settings", label: "Settings", icon: Settings },
];

export const ADMIN_LINK: NavItem = { to: "/admin", label: "Admin", icon: Shield };
