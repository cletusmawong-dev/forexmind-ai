import logoMark from "../assets/logo-mark.png";
import { useState } from "react";
import { api, endpoints, setToken } from "../lib/api";
import { BUILD_STAMP } from "../lib/version";

export function LoginScreen({ onAuthed }: { onAuthed: () => void }) {
  const invite = (() => {
    try {
      const u = new URLSearchParams(window.location.search).get("invite") || "";
      if (u) sessionStorage.setItem("fm_invite", u);
      return u || sessionStorage.getItem("fm_invite") || "";
    } catch { return ""; }
  })();
  const [mode, setMode] = useState<"login" | "register">(invite ? "register" : "login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    setBusy(true);
    setError("");
    try {
      const res =
        mode === "login"
          ? await api.post(endpoints.login, { email, password })
          : await api.post(endpoints.register, { email, password, display_name: name || email.split("@")[0], invite });
      setToken(res.token);
      try { sessionStorage.removeItem("fm_invite"); } catch {}
      onAuthed();
    } catch (e: any) {
      setError(
        e?.status
          ? e.message || "Login failed"
          : "Can't reach the server right now - it may be waking up. Try again in a few seconds."
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login-screen">
      <div className="mx-auto flex w-full max-w-[420px] flex-1 flex-col">
        <img src={logoMark} alt="" className="mb-6 h-14 w-14 rounded-[16px] object-cover" />
        <h1 className="app-title">ForexMind</h1>
        <p className="mt-2 text-[15px] text-[var(--text-secondary)]">
          {mode === "login" ? "Sign in to your desk." : "Create your account."}
        </p>

        <div className="seg-track mt-8" role="tablist">
          {(["login", "register"] as const).map((m) => (
            <button
              key={m}
              type="button"
              role="tab"
              aria-selected={mode === m}
              onClick={() => setMode(m)}
              className={`seg-btn ${mode === m ? "seg-btn-active" : ""}`}
            >
              {m === "login" ? "Sign in" : "Create account"}
            </button>
          ))}
        </div>

        <div className="mt-5 space-y-3">
          {mode === "register" && (
            <input className="input" placeholder="Display name" autoComplete="name" value={name} onChange={(e) => setName(e.target.value)} />
          )}
          <input className="input" placeholder="Email" type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} />
          <input className="input" placeholder="Password" type="password" autoComplete={mode === "login" ? "current-password" : "new-password"} value={password} onChange={(e) => setPassword(e.target.value)} />
        </div>

        {mode === "register" && (
          <div className={`mt-4 rounded-2xl border px-4 py-3 text-[13px] ${invite ? "border-[rgba(var(--pos-rgb),0.35)] bg-[rgba(var(--pos-rgb),0.1)] text-[var(--accent-green)]" : "border-[rgba(var(--amber-rgb),0.35)] bg-[rgba(var(--amber-rgb),0.1)] text-[var(--accent-amber)]"}`}>
            {invite
              ? "You've been invited. Create your account below. Execution stays with the owner."
              : "Registration is by invite only. Ask the owner for a link."}
          </div>
        )}
        {error && (
          <div className="mt-4 rounded-2xl border border-[rgba(var(--neg-rgb),0.35)] bg-[rgba(var(--neg-rgb),0.1)] px-4 py-3 text-[13px] text-[var(--accent-red)]">{error}</div>
        )}

        <button className="btn-primary mt-6 w-full" disabled={busy} onClick={submit}>
          {busy ? "Connecting..." : mode === "login" ? "Sign in" : "Create account"}
        </button>

        <p className="mt-auto pt-10 text-[12px] leading-relaxed text-[var(--text-muted)]">
          Research and signals only. ForexMind never places a trade for you.
        </p>
        <p className="mt-3 text-[11px] uppercase tracking-[0.12em] text-[var(--text-faint)]">{BUILD_STAMP}</p>
      </div>
    </div>
  );
}
