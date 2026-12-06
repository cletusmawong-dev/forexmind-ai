/**
 * Compact native top bar. Account, alerts and profile stay wired to the
 * same endpoints. Desktop uses the sidebar instead.
 */
import { useEffect, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { Bell, UserRound } from "lucide-react";
import { LogoMark } from "./ui";
import { AccountSwitcher } from "./AccountSwitcher";
import { api, endpoints } from "../lib/api";
import { usePolling } from "../lib/usePolling";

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
  const onMore = location.pathname.startsWith("/more") || location.pathname.startsWith("/settings");

  return (
    <header className="topbar lg:hidden">
      <div className="topbar-row">
        <Link to="/" aria-label="ForexMind home" className="flex min-w-0 items-center gap-2">
          <LogoMark size={28} />
          <span className="wordmark hidden min-[400px]:inline">ForexMind</span>
        </Link>

        <div className="flex min-w-0 items-center gap-0.5">
          <div className="min-w-0 max-w-[128px]">
            <AccountSwitcher />
          </div>

          <Link
            to="/notifications"
            aria-label="Notifications"
            aria-current={onNotifications ? "page" : undefined}
            className={`icon-btn relative ${onNotifications ? "is-on" : ""}`}
          >
            <Bell size={20} strokeWidth={1.8} />
            {unread > 0 && (
              <span className="absolute right-1 top-1 flex h-4 min-w-4 items-center justify-center rounded-full bg-[var(--neg)] px-1 text-[9px] font-bold text-[#1a0508]">
                {unread > 99 ? "99+" : unread}
              </span>
            )}
          </Link>

          <Link
            to="/more"
            aria-label="Profile and settings"
            aria-current={onMore ? "page" : undefined}
            className={`icon-btn text-[14px] font-bold ${onMore ? "is-on" : ""}`}
          >
            {me.loaded && me.initial ? me.initial : <UserRound size={18} strokeWidth={1.8} />}
          </Link>
        </div>
      </div>
    </header>
  );
}
