import { NavLink } from "react-router-dom";
import { Activity, Bot, Briefcase, CandlestickChart, Home, LayoutGrid, Radar, Users } from "lucide-react";

const tabs = [
  { to: "/", label: "Home", icon: Home },
  { to: "/charts", label: "Charts", icon: CandlestickChart },
  { to: "/signals", label: "Signals", icon: Radar },
  { to: "/positions", label: "Positions", icon: Briefcase },
  { to: "/agent", label: "AI", icon: Bot },
  { to: "/community", label: "Community", icon: Users },
  { to: "/more", label: "More", icon: LayoutGrid },
];

export function BottomNav() {
  return (
    <nav className="tabbar lg:hidden" aria-label="Primary">
      <div className="tabbar-row">
        {tabs.map(({ to, label, icon: Icon }) => (
          <NavLink key={to} to={to} end={to === "/"} className="tabbar-link" aria-label={label}>
            {({ isActive }) => (
              <>
                <Icon size={22} strokeWidth={isActive ? 2.25 : 1.75} />
                <span>{label}</span>
              </>
            )}
          </NavLink>
        ))}
      </div>
    </nav>
  );
}
