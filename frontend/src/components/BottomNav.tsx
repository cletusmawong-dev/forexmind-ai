import { useEffect, useState } from "react";
import { NavLink, useLocation, useNavigate } from "react-router-dom";
import { MORE_LINKS, PRIMARY_TABS } from "../lib/nav";

function tabIndex(pathname: string): number {
  if (pathname === "/") return 0;
  if (pathname.startsWith("/signals")) return 1;
  if (pathname.startsWith("/positions")) return 2;
  if (pathname.startsWith("/charts")) return 3;
  return 4;
}

export function BottomNav() {
  const location = useLocation();
  const navigate = useNavigate();
  const [sheet, setSheet] = useState(false);
  const active = tabIndex(location.pathname);

  useEffect(() => {
    setSheet(false);
  }, [location.pathname]);

  useEffect(() => {
    if (!sheet) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setSheet(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [sheet]);

  return (
    <>
      {sheet && (
        <button
          type="button"
          className="sheet-backdrop lg:hidden"
          aria-label="Close menu"
          onClick={() => setSheet(false)}
        />
      )}
      <div className={`more-sheet lg:hidden ${sheet ? "is-open" : ""}`} role="dialog" aria-modal={sheet} aria-label="More" aria-hidden={!sheet}>
        <div className="more-sheet-handle" aria-hidden="true" />
        <p className="more-sheet-title">More</p>
        <div className="more-sheet-grid">
          {MORE_LINKS.map(({ to, label, icon: Icon }) => (
            <button
              key={to}
              type="button"
              className="more-sheet-item"
              onClick={() => {
                setSheet(false);
                navigate(to);
              }}
            >
              <span className="more-sheet-icon" aria-hidden="true"><Icon size={18} strokeWidth={1.75} /></span>
              <span>{label}</span>
            </button>
          ))}
        </div>
      </div>

      <nav className="tabbar lg:hidden" aria-label="Primary" style={{ ["--tab-i" as string]: sheet ? 4 : active }}>
        <span className="tab-indicator" aria-hidden="true" />
        {PRIMARY_TABS.map(({ to, label, icon: Icon }, i) => {
          if (i === 4) {
            return (
              <button
                key={to}
                type="button"
                className="tab-btn"
                aria-label={label}
                aria-expanded={sheet}
                aria-current={active === 4 && !sheet ? "page" : undefined}
                onClick={() => setSheet((open) => !open)}
              >
                <Icon size={20} strokeWidth={active === 4 || sheet ? 2.2 : 1.75} />
                <span>{label}</span>
              </button>
            );
          }
          return (
            <NavLink key={to} to={to} end={to === "/"} className="tab-btn" aria-label={label}>
              {({ isActive }) => (
                <>
                  <Icon size={20} strokeWidth={isActive ? 2.2 : 1.75} />
                  <span>{label}</span>
                </>
              )}
            </NavLink>
          );
        })}
      </nav>
    </>
  );
}
