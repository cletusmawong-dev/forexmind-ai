import { Link } from "react-router-dom";
import { ChevronRight, LogOut } from "lucide-react";
import { Glass } from "../components/ui";
import { Logo } from "../components/Logo";
import { MORE_LINKS } from "../lib/nav";

export function MoreScreen() {
  return (
    <div className="anim-fadeUp">
      <header className="screen-head">
        <div>
          <h1 className="screen-title">More</h1>
          <p className="screen-sub">Journal, research, alerts, and settings</p>
        </div>
      </header>
      <Glass pad={false} className="overflow-hidden">
        {MORE_LINKS.map(({ to, label, desc, icon: Icon }) => (
          <Link key={to} to={to} className="list-row active:bg-[var(--accent-soft)]">
            <span className="icon-chip shrink-0" aria-hidden="true"><Icon size={17} /></span>
            <span className="min-w-0 flex-1">
              <span className="block text-[15px] font-semibold text-txt-hi">{label}</span>
              <span className="block text-[12px] text-txt-low">{desc}</span>
            </span>
            <ChevronRight size={16} className="shrink-0 text-txt-faint" />
          </Link>
        ))}
      </Glass>
      <button
        onClick={() => {
          try { localStorage.removeItem("fm_token"); } catch { /* noop */ }
          window.location.href = "/";
        }}
        className="tap mt-4 flex w-full items-center justify-center gap-2 rounded-[22px] border border-[rgba(var(--neg-rgb),0.3)] bg-[rgba(var(--neg-rgb),0.06)] px-4 py-3.5 text-[14px] font-semibold text-[var(--accent-red)]"
      >
        <LogOut size={15} /> Log out
      </button>
      <p className="mt-8 flex justify-center pb-4 text-[12px] text-[var(--text-faint)]">
        <Logo subtitle="Trade · Learn · Grow" />
      </p>
    </div>
  );
}
