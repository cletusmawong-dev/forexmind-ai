import logoMark from "../assets/logo-mark.png";

export function Splash() {
  return (
    <div className="splash-screen">
      <img src={logoMark} alt="" className="h-[72px] w-[72px] rounded-[18px] object-cover" />
      <div className="mt-5 text-[22px] font-bold tracking-[-0.03em] text-[var(--text-primary)]">ForexMind</div>
      <div className="mt-6 h-[3px] w-24 overflow-hidden rounded-full bg-[var(--bg-secondary)]">
        <div className="skel h-full w-full !rounded-full" />
      </div>
    </div>
  );
}
