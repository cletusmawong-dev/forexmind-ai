import { BUILD_STAMP as __BUILD_STAMP__ } from "../lib/version";
import { NavLink } from "react-router-dom";
import { useEffect, useState } from "react";
import { Logo, StatusDot } from "./ui";
import { api, endpoints } from "../lib/api";
import { ADMIN_LINK, SIDEBAR_LINKS } from "../lib/nav";

export function Sidebar() {
  const [isAdmin, setIsAdmin] = useState(false);
  useEffect(() => {
    api.get(endpoints.me)
      .then((me) => setIsAdmin(me?.role === "admin"))
      .catch(() => setIsAdmin(false));
  }, []);
  const items = isAdmin ? [...SIDEBAR_LINKS, ADMIN_LINK] : SIDEBAR_LINKS;
  return (
    <aside className="glass-nav sticky top-0 hidden h-screen w-[250px] shrink-0 flex-col justify-between overflow-y-auto px-5 py-8 lg:flex">
      <div>
        <div className="mb-8 px-2">
          <Logo size={38} />
        </div>
        <nav className="space-y-1">
          {items.map(({ to, label, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              end={to === "/"}
              className={({ isActive }) =>
                `tap flex items-center gap-3 rounded-2xl border px-3.5 py-2.5 text-[13.5px] font-medium transition-colors duration-200 ${
                  isActive
                    ? "border-transparent bg-[var(--accent-soft)] text-[var(--text-primary)]"
                    : "border-transparent text-[var(--text-muted)] hover:bg-[var(--accent-soft)] hover:text-[var(--text-secondary)]"
                }`
              }
            >
              {({ isActive }) => (
                <>
                  <Icon size={17} strokeWidth={isActive ? 2.1 : 1.7} />
                  {label}
                </>
              )}
            </NavLink>
          ))}
        </nav>
      </div>
      <div className="mt-6 space-y-3 px-2">
        <div className="flex items-center gap-2 text-[11px] text-[var(--text-secondary)]">
          <StatusDot tone="green" /> Agent active
        </div>
        <p className="text-[10px] leading-relaxed text-[var(--text-muted)]">
          Research and signals. Execution stays behind the risk guards.
          <br />v0.1.0
        </p>
        <p className="font-mono text-[9.5px] uppercase tracking-[0.14em] text-[var(--text-faint)]">{__BUILD_STAMP__}</p>
      </div>
    </aside>
  );
}
