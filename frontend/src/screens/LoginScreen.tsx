import logoMark from "../assets/logo-mark.png";
import { useState } from "react";
import { Eye, EyeOff, Lock, Mail, UserRound } from "lucide-react";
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
  const [showPassword, setShowPassword] = useState(false);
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
    <div className="auth-screen">
      <div className="auth-column page-enter">
        <header className="auth-brand">
          <img src={logoMark} alt="" className="auth-mark" />
          <h1 className="auth-title">ForexMind</h1>
          <p className="auth-sub">Research, signals, and your account.</p>
        </header>

        <form
          className="auth-sheet"
          onSubmit={(e) => {
            e.preventDefault();
            if (!busy) submit();
          }}
        >
          <div className="seg-track auth-seg" role="tablist">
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

          <div className="auth-fields">
            {mode === "register" && (
              <label className="auth-field">
                <UserRound size={18} strokeWidth={1.8} aria-hidden="true" />
                <input
                  className="auth-input"
                  placeholder="Display name"
                  autoComplete="name"
                  enterKeyHint="next"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                />
              </label>
            )}
            <label className="auth-field">
              <Mail size={18} strokeWidth={1.8} aria-hidden="true" />
              <input
                className="auth-input"
                placeholder="Email"
                type="email"
                inputMode="email"
                autoComplete="email"
                autoCapitalize="none"
                enterKeyHint="next"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </label>
            <label className="auth-field">
              <Lock size={18} strokeWidth={1.8} aria-hidden="true" />
              <input
                className="auth-input auth-input-secret"
                placeholder="Password"
                type={showPassword ? "text" : "password"}
                autoComplete={mode === "login" ? "current-password" : "new-password"}
                enterKeyHint="go"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
              <button
                type="button"
                className="auth-reveal"
                aria-label={showPassword ? "Hide password" : "Show password"}
                aria-pressed={showPassword}
                onClick={() => setShowPassword((v) => !v)}
              >
                {showPassword ? <EyeOff size={18} strokeWidth={1.8} /> : <Eye size={18} strokeWidth={1.8} />}
              </button>
            </label>
          </div>

          {mode === "register" && (
            <div className={`auth-note ${invite ? "auth-note-pos" : "auth-note-warn"}`}>
              {invite
                ? "You've been invited. Create your account below. Signals access; execution stays with the owner."
                : "Registration is by invite only. Ask the owner for a link."}
            </div>
          )}
          {error && <div className="auth-note auth-note-neg" role="alert">{error}</div>}

          <button className="auth-submit" type="submit" disabled={busy} aria-busy={busy}>
            {busy && <span className="auth-spinner" aria-hidden="true" />}
            {busy ? (mode === "login" ? "Signing in" : "Creating account") : mode === "login" ? "Sign in" : "Create account"}
          </button>
        </form>

        <footer className="auth-foot">
          <p>Research and signals. You stay in control of every decision.</p>
          <p className="auth-build">{BUILD_STAMP}</p>
        </footer>
      </div>
    </div>
  );
}
