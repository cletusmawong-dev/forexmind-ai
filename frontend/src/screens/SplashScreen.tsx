import logoMark from "../assets/logo-mark.png";

/** Same mark as the pre-JS splash in index.html. Kept for a direct handoff if a gate returns. */
export function Splash() {
  return (
    <div
      className="auth-splash"
      role="status"
      aria-label="Opening ForexMind"
      style={{ paddingTop: "env(safe-area-inset-top)", paddingBottom: "env(safe-area-inset-bottom)" }}
    >
      <img src={logoMark} alt="" width={84} height={84} />
      <strong>ForexMind</strong>
    </div>
  );
}
