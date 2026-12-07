/**
 * Floating glass orbs: profile (start) and notifications (end).
 * The center pill holds the account switcher and collapses to the
 * page title once the large title has scrolled away.
 */
import { useEffect, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { Bell, UserRound } from "lucide-react";
import { AccountSwitcher } from "./AccountSwitcher";
import { api, endpoints } from "../lib/api";
import { usePolling } from "../lib/usePolling";

const TITLES: { test: (path: string) => boolean; title: string }[] = [
  { test: (p) => p.startsWith("/signals"), title: "Signals" },
  { test: (p) => p.startsWith("/positions"), title: "Positions" },
  { test: (p) => p.startsWith("/risk"), title: "Risk" },
  { test: (p) => p.startsWith("/charts"), title: "Charts" },
  { test: (p) => p.startsWith("/agent"), title: "AI Manager" },
  { test: (p) => p.startsWith("/execution"), title: "Execution" },
  { test: (p) => p.startsWith("/learning"), title: "Research" },
  { test: (p) => p.startsWith("/pipeline"), title: "Pipeline" },
  { test: (p) => p.startsWith("/strategies"), title: "Strategies" },
  { test: (p) => p.startsWith("/journal"), title: "Journal" },
  { test: (p) => p.startsWith("/analytics"), title: "Analytics" },
  { test: (p) => p.startsWith("/notifications"), title: "Notifications" },
  { test: (p) => p.startsWith("/settings"), title: "Settings" },
  { test: (p) => p.startsWith("/more"), title: "More" },
  { test: (p) => p.startsWith("/community"), title: "Community" },
  { test: (p) => p.startsWith("/news"), title: "News" },
  { test: (p) => p.startsWith("/admin"), title: "Admin" },
  { test: () => true, title: "Home" },
];

function useMeInitial() {
  const [state, setState] = useState<{ initial: string; loaded: boolean }>({ initial: "", loaded: false });
  useEffect(() => {
    let dead = false;
    api
      .get<{ email?: string; name?: string; full_name?: string }>("/api/me")
      .then((me) => {
        if (dead) return;
        const src = me?.name || me?.full_name || me?.email || "";
        const initial = String(src).trim().charAt(0).toUpperCase() || "";
        setState({ initial, loaded: true });
      })
      .catch(() => { if (!dead) setState({ initial: "", loaded: true }); });
    return () => { dead = true; };
  }, []);
  return state;
}

export function AppHeader() {
  const location = useLocation();
  const me = useMeInitial();
  const notifs = usePolling<{ unread: number }>(() => api.get(endpoints.notifications), 60000);
  const unread = notifs.data?.unread ?? 0;
  const onNotifications = location.pathname.startsWith("/notifications");
  const onProfile = location.pathname.startsWith("/more") || location.pathname.startsWith("/settings");
  const title = TITLES.find((row) => row.test(location.pathname))?.title ?? "ForexMind";

  return (
    <header className="float-chrome lg:hidden">
      <Link
        to="/more"
        aria-label="Profile and settings"
        aria-current={onProfile ? "page" : undefined}
        className={`orb orb-start ${onProfile ? "is-on" : ""}`}
      >
        {me.loaded && me.initial ? me.initial : <UserRound size={18} strokeWidth={1.8} />}
      </Link>

      <div className="center-pill">
        <div className="center-pill-account">
          <AccountSwitcher />
        </div>
        <p className="center-pill-title">{title}</p>
      </div>

      <Link
        to="/notifications"
        aria-label={unread > 0 ? `Notifications, ${unread} unread` : "Notifications"}
        aria-current={onNotifications ? "page" : undefined}
        className={`orb orb-end ${onNotifications ? "is-on" : ""}`}
      >
        <Bell size={18} strokeWidth={1.8} />
        {unread > 0 && (
          <span className="orb-badge">{unread > 99 ? "99+" : unread}</span>
        )}
      </Link>
    </header>
  );
}
