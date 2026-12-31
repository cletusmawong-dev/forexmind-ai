import { useEffect, useRef, useState } from "react";
import { Check, ChevronDown, Plus } from "lucide-react";
import { api } from "../lib/api";
import { usePolling } from "../lib/usePolling";

type Account = {
  id: string; label: string; login?: string; mode: string; is_active: boolean;
  is_default: boolean; trading_enabled: boolean; connected: boolean;
};

/** Final build section 43: the active trading account is ALWAYS visible and
 *  switchable. Switching re-loads the whole app context (dashboard, signals,
 *  positions, risk) - the backend stamps every execution with the selected
 *  account, so the UI can never show one account while another executes. */
export function AccountSwitcher() {
  const { data, refresh } = usePolling<{ accounts: Account[] }>(
    () => api.get("/api/accounts"), 30000);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [adding, setAdding] = useState(false);
  const [label, setLabel] = useState("");
  const [mode, setMode] = useState("own_pc");
  const box = useRef<HTMLDivElement>(null);

  const accounts = data?.accounts ?? [];
  const active = accounts.find((a) => a.is_active);

  useEffect(() => {
    const close = (e: MouseEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);

  const select = async (id: string) => {
    if (busy) return;
    setBusy(true);
    try {
      await api.post(`/api/accounts/${id}/select`);
      window.location.reload();   // full context switch (section 43)
    } finally {
      setBusy(false);
    }
  };

  const setTrading = async (id: string, want: boolean) => {
    if (busy) return;
    setBusy(true);
    try {
      await api.post(`/api/accounts/${id}/trading`, { enabled: want });
      refresh();   // optimistic UI: dropdown re-renders from fresh poll
    } catch { /* surfaced by the request layer */ }
    setBusy(false);
  };

  const add = async () => {
    if (!label.trim() || busy) return;
    setBusy(true);
    try {
      await api.post("/api/accounts", { label: label.trim(), mode });
      setLabel(""); setAdding(false); setOpen(true); refresh();
    } catch { /* surfaced by the request layer */ }
    setBusy(false);
  };

  return (
    <div ref={box} className="relative">
      <button
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        aria-label="Switch trading account"
        className="tap flex h-11 max-w-full items-center gap-1.5 rounded-xl px-2 text-left">
        <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${active?.trading_enabled ? "bg-pos" : "bg-[var(--text-faint)]"}`} />
        <span className="min-w-0 truncate text-[11.5px] font-semibold text-txt-hi">
          {active ? active.label : "No account"}
        </span>
        <ChevronDown size={13} className={`shrink-0 text-txt-faint transition-transform ${open ? "rotate-180" : ""}`} />
      </button>

      {open && (
        <div className="glass-float absolute right-0 top-[calc(100%+8px)] z-50 w-[300px] rounded-2xl p-2.5 animate-fadeUp">
          <div className="px-2 pb-1.5 pt-0.5 text-[9px] font-bold uppercase tracking-widest text-txt-faint">
            Trading accounts
          </div>
          <div className="flex flex-col gap-1.5">
            {accounts.map((a) => {
              const isActive = !!a.is_active;
              return (
                <div
                  key={a.id}
                  className={`flex items-center gap-2.5 rounded-xl border p-2.5 transition-colors ${
                    isActive
                      ? "border-[rgba(var(--pos-rgb),0.45)] bg-[rgba(var(--pos-rgb),0.08)]"
                      : "border-[var(--glass-border)] bg-[var(--bg-secondary)] hover:border-[rgba(var(--p-rgb),0.35)]"
                  }`}>
                  <button disabled={busy} onClick={() => select(a.id)}
                          className="flex min-w-0 flex-1 items-center gap-2.5 text-left"
                          aria-label={`Switch to ${a.label}`}>
                    <span className={`flex h-6 w-6 shrink-0 items-center justify-center rounded-full border ${
                      isActive
                        ? "border-[rgba(var(--pos-rgb),0.6)] bg-[rgba(var(--pos-rgb),0.18)] text-pos"
                        : "border-[var(--glass-border)] text-transparent"
                    }`} aria-hidden="true">
                      <Check size={13} strokeWidth={3} />
                    </span>
                    <span className="min-w-0">
                      <span className="block truncate text-[12px] font-bold text-txt-hi">{a.label}</span>
                      <span className="mt-0.5 flex items-center gap-1.5">
                        <span className="rounded-full bg-[rgba(var(--p-rgb),0.10)] px-1.5 py-0.5 text-[8.5px] font-bold uppercase tracking-wide text-txt-muted">
                          {a.mode.replace("_", " ")}
                        </span>
                        {a.login ? (
                          <span className="text-[9px] text-txt-faint">#{a.login}</span>
                        ) : null}
                        <span className={`text-[9px] font-semibold ${a.trading_enabled ? "text-pos" : "text-txt-faint"}`}>
                          {a.trading_enabled ? "Trading ON" : "Trading OFF"}
                        </span>
                      </span>
                    </span>
                  </button>
                  <button
                    onClick={() => setTrading(a.id, !a.trading_enabled)}
                    disabled={busy}
                    aria-label={`${a.trading_enabled ? "Disable" : "Enable"} trading for ${a.label}`}
                    className={`shrink-0 rounded-full border px-2 py-1 text-[9px] font-bold transition-colors ${
                      a.trading_enabled
                        ? "border-[rgba(var(--pos-rgb),0.4)] bg-[rgba(var(--pos-rgb),0.12)] text-[var(--pos)]"
                        : "border-[var(--glass-border)] bg-[var(--bg-secondary)] text-[var(--text-muted)]"
                    }`}>
                    {a.trading_enabled ? "ON" : "OFF"}
                  </button>
                </div>
              );
            })}
          </div>
          {!adding ? (
            <button onClick={() => setAdding(true)} disabled={busy}
                    className="mt-2 flex w-full items-center gap-2 rounded-xl border border-dashed border-[var(--glass-border)] px-3 py-2.5 text-left text-[12px] font-semibold text-acc-cyan hover:border-[rgba(var(--p-rgb),0.4)]">
              <Plus size={14} /> Add trading account
            </button>
          ) : (
            <div className="mt-2 rounded-xl border border-[rgba(var(--warm-rgb),0.12)] p-2.5">
              <input value={label} onChange={(e) => setLabel(e.target.value)}
                     placeholder="e.g. Exness Live"
                     className="input mb-2 !px-2.5 !py-2 text-[12px]" />
              <select value={mode} onChange={(e) => setMode(e.target.value)}
                      className="input mb-2 !px-2.5 !py-2 text-[12px]">
                <option value="own_pc">My PC connector (MT5 on this PC)</option>
                <option value="signals_only">Signals only</option>
              </select>
              <div className="flex gap-2">
                <button onClick={add} disabled={busy || !label.trim()}
                        className="btn-ghost flex-1 !py-1.5 text-[11px]">{busy ? "Adding..." : "Add"}</button>
                <button onClick={() => setAdding(false)}
                        className="btn-ghost flex-1 !py-1.5 text-[11px]">Cancel</button>
              </div>
              <p className="mt-1.5 text-[9px] leading-relaxed text-txt-faint">
                New accounts start signals-only and trading OFF.
              </p>
            </div>
          )}
          {active && (
            <p className="px-2 pt-1.5 text-[9px] text-txt-faint">
              Showing <span className="font-semibold text-txt-muted">{active.label}</span>
              {active.login ? ` (#${active.login})` : ""} - switch cards to change the whole app context.
            </p>
          )}
        </div>
      )}
    </div>
  );
}
