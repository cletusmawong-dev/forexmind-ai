import logoMark from "../assets/logo-mark.png";

export function Splash() {
  return (
    <div
      className="flex min-h-screen flex-col items-center justify-center bg-[var(--bg-primary)]"
      style={{ paddingTop: "env(safe-area-inset-top)", paddingBottom: "env(safe-area-inset-bottom)" }}
    >
      <img src={logoMark} alt="" className="h-[72px] w-[72px] rounded-[20px] object-cover" />
      <div className="mt-5 text-[20px] font-bold tracking-[-0.03em] text-[var(--text-primary)]">ForexMind</div>
      <div className="mt-6 h-1 w-16 overflow-hidden rounded-full bg-[var(--bg-secondary)]">
        <div className="h-full w-1/2 rounded-full bg-[var(--accent)] anim-pulse" />
      </div>
    </div>
  );
}
