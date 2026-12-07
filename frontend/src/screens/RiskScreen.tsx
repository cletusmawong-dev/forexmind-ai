import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { Glass, Spinner } from "../components/ui";

type Gauges = {
  ok?: boolean;
  daily_used?: number;
  daily_left?: number;
  daily_limit?: number;
  daily_frac?: number;
  max_used?: number;
  max_left?: number;
  max_limit?: number;
  max_frac?: number;
  profit?: number;
  target?: number | null;
  target_frac?: number | null;
  phase?: string;
  trading_days?: number;
  min_trading_days?: number;
};

type State = {
  rules?: Record<string, any>;
  gauges?: Gauges;
  level?: string;
  reason?: string;
  exposure_usd?: number;
  positions?: number;
  locked?: boolean;
  kill?: { level?: number; name?: string; reason?: string };
  presets?: Record<string, { label: string }>;
  snapshot_ok?: boolean;
};

function money(n?: number | null) {
  if (n == null || Number.isNaN(n)) return "-";
  return `$${Number(n).toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
}

function Gauge({ label, frac, left, limit, tone }: {
  label: string; frac?: number; left?: number; limit?: number; tone: "pos" | "warn" | "neg";
}) {
  const pct = Math.max(0, Math.min(1, frac ?? 0));
  const color = tone === "neg" ? "var(--neg)" : tone === "warn" ? "var(--warn)" : "var(--pos)";
  return (
    <div>
      <div className="mb-1.5 flex items-baseline justify-between gap-2">
        <span className="text-[13px] font-semibold">{label}</span>
        <span className="num text-[13px]" style={{ color }}>{money(left)} left</span>
      </div>
      <div className="h-2 overflow-hidden rounded-full bg-[var(--bg-secondary)]">
        <div className="h-full rounded-full" style={{ width: `${pct * 100}%`, background: color }} />
      </div>
      <p className="mt-1 text-[12px] text-[var(--text-muted)]">
        Used {money((limit ?? 0) - (left ?? 0))} of {money(limit)}
      </p>
    </div>
  );
}

export function RiskScreen() {
  const [state, setState] = useState<State | null>(null);
  const [error, setError] = useState("");
  const [form, setForm] = useState<Record<string, any> | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [cockpit, setCockpit] = useState<any>(null);

  const load = () => {
    api.get<State>("/api/risk")
      .then((d) => {
        setState(d);
        setForm(d.rules || {});
        setError("");
      })
      .catch((e) => setError(e?.message || "Risk state unavailable"));
    api.get("/api/risk/cockpit").then(setCockpit).catch(() => setCockpit(null));
  };

  useEffect(() => { load(); }, []);

  const save = async () => {
    if (!form) return;
    setBusy(true);
    setNote("");
    try {
      await api.post("/api/risk/rules", {
        enabled: !!form.enabled,
        preset: form.preset,
        start_balance: Number(form.start_balance),
        daily_loss_usd: Number(form.daily_loss_usd),
        daily_basis: form.daily_basis,
        reset_time: form.reset_time,
        timezone: form.timezone,
        max_dd_usd: Number(form.max_dd_usd),
        max_dd_type: form.max_dd_type,
        phase: form.phase,
        min_trading_days: Number(form.min_trading_days),
        consistency_enabled: !!form.consistency_enabled,
        consistency_pct: Number(form.consistency_pct),
        risk_pct: Number(form.risk_pct),
        safety_margin: Number(form.safety_margin),
        warn_fraction: Number(form.warn_fraction),
        max_positions: Number(form.max_positions),
        max_usd_exposure: Number(form.max_usd_exposure),
        max_spread_pips: Number(form.max_spread_pips),
        news_blackout: !!form.news_blackout,
        loss_cooldown_n: Number(form.loss_cooldown_n),
      });
      setNote("Rules saved.");
      load();
    } catch (e: any) {
      setNote(e?.message || "Save failed");
    } finally {
      setBusy(false);
    }
  };

  const kill = async (engaged: boolean) => {
    setBusy(true);
    setNote("");
    try {
      await api.post("/api/risk/kill", { engaged });
      load();
    } catch (e: any) {
      setNote(e?.message || "Kill switch unchanged");
    } finally {
      setBusy(false);
    }
  };

  if (!state && !error) return <Spinner label="Reading the challenge book..." />;

  const g = state?.gauges;
  const killOn = (state?.kill?.level ?? 0) > 0 || !!state?.locked;
  const dailyTone = (g?.daily_frac ?? 0) >= 1 ? "neg" : (g?.daily_frac ?? 0) >= 0.8 ? "warn" : "pos";
  const maxTone = (g?.max_frac ?? 0) >= 1 ? "neg" : (g?.max_frac ?? 0) >= 0.8 ? "warn" : "pos";

  return (
    <div className="anim-fadeUp space-y-4">
      <header className="screen-head">
        <div>
          <h1 className="screen-title">Risk</h1>
          <p className="screen-sub">Daily buffer, drawdown, and the kill switch</p>
        </div>
      </header>

      {error && <Glass><p className="text-[14px] text-[var(--neg)]">{error}</p></Glass>}

      <button
        type="button"
        disabled={busy}
        onClick={() => kill(!killOn)}
        className="tap flex w-full items-center justify-between rounded-[22px] px-5 py-4 text-left"
        style={{
          background: killOn ? "var(--neg)" : "var(--glass-fallback)",
          color: killOn ? "#1a0508" : "var(--text-primary)",
          border: "1px solid var(--glass-hairline)",
        }}
      >
        <span>
          <span className="block text-[16px] font-bold">{killOn ? "Kill switch on" : "Kill switch off"}</span>
          <span className="block text-[12px] opacity-80">
            {killOn ? "New entries are stopped" : "Entries follow the challenge rules"}
          </span>
        </span>
        <span className="text-[13px] font-bold">{killOn ? "Resume" : "Stop entries"}</span>
      </button>

      {cockpit && (
        <Glass className="space-y-2">
          <div className="flex items-baseline justify-between">
            <span className="text-[15px] font-bold">Challenge</span>
            <span className="text-[12px] uppercase tracking-wide text-[var(--text-muted)]">{cockpit.phase || "phase"}</span>
          </div>
          <div className="flex justify-between text-[13px]">
            <span className="text-[var(--text-muted)]">Days left</span>
            <span className="num">{cockpit.days_left == null ? "No deadline" : cockpit.days_left}</span>
          </div>
          <div className="flex justify-between text-[13px]">
            <span className="text-[var(--text-muted)]">Required per day</span>
            <span className="num">{cockpit.required_daily == null ? "-" : money(cockpit.required_daily)}</span>
          </div>
          <div className="flex justify-between text-[13px]">
            <span className="text-[var(--text-muted)]">Pass probability</span>
            <span className="num">
              {cockpit.pass?.probability == null ? (cockpit.pass?.reason || "-") : `${Math.round(cockpit.pass.probability * 100)}%`}
            </span>
          </div>
        </Glass>
      )}

      <Glass className="space-y-4">
        {state?.level === "unreadable" && (
          <p className="text-[13px] text-[var(--neg)]">{state.reason}</p>
        )}
        {state?.reason && state.level !== "ok" && state.level !== "off" && state.level !== "unreadable" && (
          <p className="text-[13px] font-semibold text-[var(--warn)]">{state.reason}</p>
        )}
        <Gauge label="Daily buffer" frac={g?.daily_frac} left={g?.daily_left} limit={g?.daily_limit} tone={dailyTone} />
        <Gauge label="Max drawdown" frac={g?.max_frac} left={g?.max_left} limit={g?.max_limit} tone={maxTone} />
        <Gauge
          label="Progress to target"
          frac={g?.target_frac ?? 0}
          left={g?.target != null && g?.profit != null ? Math.max(0, g.target - g.profit) : undefined}
          limit={g?.target ?? undefined}
          tone="pos"
        />
        <div className="flex justify-between text-[13px]">
          <span className="text-[var(--text-muted)]">Open exposure</span>
          <span className="num">{money(state?.exposure_usd)} · {state?.positions ?? 0} positions</span>
        </div>
        <div className="flex justify-between text-[13px]">
          <span className="text-[var(--text-muted)]">Trading days</span>
          <span className="num">{g?.trading_days ?? 0} / {g?.min_trading_days ?? form?.min_trading_days ?? 0}</span>
        </div>
        {!form?.enabled && (
          <p className="text-[13px] text-[var(--text-secondary)]">
            Enforcement is off. Saving with the switch on arms the $250 daily and $500 max defaults.
          </p>
        )}
      </Glass>

      {form && (
        <Glass className="space-y-3">
          <div className="flex items-center justify-between">
            <span className="text-[15px] font-bold">Rules</span>
            <button type="button" className="text-[13px] font-bold" onClick={() => setForm({ ...form, enabled: !form.enabled })}>
              {form.enabled ? "Enforcing" : "Not enforcing"}
            </button>
          </div>
          <label className="block text-[12px] text-[var(--text-muted)]">
            Preset
            <select className="input mt-1" value={form.preset || "custom"} onChange={(e) => setForm({ ...form, preset: e.target.value })}>
              <option value="custom">Custom</option>
              <option value="aqua">Aqua Funded</option>
              <option value="goat">Goat Funded Traders</option>
            </select>
          </label>
          <div className="grid grid-cols-2 gap-3">
            <Field label="Daily loss $" value={form.daily_loss_usd} onChange={(v) => setForm({ ...form, daily_loss_usd: v })} />
            <Field label="Max drawdown $" value={form.max_dd_usd} onChange={(v) => setForm({ ...form, max_dd_usd: v })} />
            <Field label="Risk % " value={form.risk_pct} onChange={(v) => setForm({ ...form, risk_pct: v })} />
            <Field label="Max positions" value={form.max_positions} onChange={(v) => setForm({ ...form, max_positions: v })} />
            <Field label="USD exposure $" value={form.max_usd_exposure} onChange={(v) => setForm({ ...form, max_usd_exposure: v })} />
            <Field label="Max spread pips" value={form.max_spread_pips} onChange={(v) => setForm({ ...form, max_spread_pips: v })} />
            <Field label="Loss cooldown" value={form.loss_cooldown_n} onChange={(v) => setForm({ ...form, loss_cooldown_n: v })} />
            <Field label="Min trading days" value={form.min_trading_days} onChange={(v) => setForm({ ...form, min_trading_days: v })} />
          </div>
          <label className="block text-[12px] text-[var(--text-muted)]">
            Daily basis
            <select className="input mt-1" value={form.daily_basis} onChange={(e) => setForm({ ...form, daily_basis: e.target.value })}>
              <option value="equity">Equity</option>
              <option value="balance">Balance</option>
            </select>
          </label>
          <label className="block text-[12px] text-[var(--text-muted)]">
            Max drawdown
            <select className="input mt-1" value={form.max_dd_type} onChange={(e) => setForm({ ...form, max_dd_type: e.target.value })}>
              <option value="static">Static</option>
              <option value="trailing">Trailing</option>
            </select>
          </label>
          <div className="grid grid-cols-2 gap-3">
            <label className="block text-[12px] text-[var(--text-muted)]">
              Reset time
              <input className="input mt-1" value={form.reset_time || ""} onChange={(e) => setForm({ ...form, reset_time: e.target.value })} />
            </label>
            <label className="block text-[12px] text-[var(--text-muted)]">
              Timezone
              <input className="input mt-1" value={form.timezone || ""} onChange={(e) => setForm({ ...form, timezone: e.target.value })} />
            </label>
          </div>
          <label className="block text-[12px] text-[var(--text-muted)]">
            Phase
            <select className="input mt-1" value={form.phase} onChange={(e) => setForm({ ...form, phase: e.target.value })}>
              <option value="phase1">Phase 1</option>
              <option value="phase2">Phase 2</option>
              <option value="funded">Funded</option>
            </select>
          </label>
          <label className="flex items-center justify-between text-[13px]">
            <span>Consistency rule</span>
            <input type="checkbox" checked={!!form.consistency_enabled} onChange={(e) => setForm({ ...form, consistency_enabled: e.target.checked })} />
          </label>
          <label className="flex items-center justify-between text-[13px]">
            <span>News blackout</span>
            <input type="checkbox" checked={form.news_blackout !== false} onChange={(e) => setForm({ ...form, news_blackout: e.target.checked })} />
          </label>
          <button type="button" disabled={busy} onClick={save} className="btn btn-primary w-full">
            {busy ? "Saving" : "Save rules"}
          </button>
          {note && <p className="text-[13px] text-[var(--text-secondary)]">{note}</p>}
        </Glass>
      )}
    </div>
  );
}

function Field({ label, value, onChange }: { label: string; value: any; onChange: (v: string) => void }) {
  return (
    <label className="block text-[12px] text-[var(--text-muted)]">
      {label}
      <input className="input mt-1" inputMode="decimal" value={value ?? ""} onChange={(e) => onChange(e.target.value)} />
    </label>
  );
}
