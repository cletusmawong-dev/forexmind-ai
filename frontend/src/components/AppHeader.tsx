/**
 * Compact native top bar. Brand mark, live account, notifications, profile.
 * Screen titles live in the page as large titles, not in this bar.
 */
import { Link, useLocation } from "react-router-dom";
import { Bell, UserRound } from "lucide-react";
import { LogoMark } from "./ui";
import { AccountSwitcher } from "./AccountSwitcher";
import { api, endpoints } from "../lib/api";
import { usePolling } from "../lib/usePolling";

export function AppHeader() {
  const location = useLocation();
  const notifs = usePolling<{ unread: number }>(() => api.get(endpoints.notifications), 60000);
  const unread = notifs.data?.unread ?? 0;
  const onNotifications = location.pathname.startsWith("/notifications");
  const onMore = location.pathname.startsWith("/more") || location.pathname.startsWith("/settings");

  return (
    <header className="appbar lg:hidden">
      <div className="appbar-row">
        <Link to="/" aria-label="ForexMind home" className="flex h-11 w-11 items-center justify-center">
          <LogoMark size={28} />
        </Link>
        <div className="appbar-actions">
          <AccountSwitcher />
          <Link to="/notifications" aria-label="Notifications" className={`icon-btn ${onNotifications ? "is-on" : ""}`}>
            <Bell size={20} strokeWidth={1.8} />
            {unread > 0 && <span className="badge">{unread > 99 ? "99+" : unread}</span>}
          </Link>
          <Link to="/more" aria-label="Profile and settings" className={`icon-btn ${onMore ? "is-on" : ""}`}>
            <UserRound size={20} strokeWidth={1.8} />
          </Link>
        </div>
      </div>
    </header>
  );
}
