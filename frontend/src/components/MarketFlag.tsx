/**
 * Instrument marks. Gold is a metallic coin. FX pairs are two overlapping
 * circular flags (base in front, quote behind). Unknown symbols are a
 * monogram. Inline SVG only — no emoji and no remote images.
 */
import { useId, type ReactNode } from "react";

type Props = { market: string; size?: number };

function disc(id: string, size: number, body: ReactNode) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" className="pair-badge" aria-hidden="true">
      <defs>
        <clipPath id={id}><circle cx="16" cy="16" r="14.5" /></clipPath>
      </defs>
      <g clipPath={`url(#${id})`}>{body}</g>
      <circle cx="16" cy="16" r="14.5" fill="none" stroke="rgba(255,255,255,0.88)" strokeWidth="1.4" />
    </svg>
  );
}

function stripes(colors: [string, string], count = 6) {
  const h = 32 / count;
  return (
    <>
      {Array.from({ length: count }).map((_, i) => (
        <rect key={i} y={i * h} width="32" height={h + 0.4} fill={i % 2 ? colors[1] : colors[0]} />
      ))}
    </>
  );
}

function flagBody(code: string) {
  switch (code) {
    case "USD":
      return (
        <>
          {stripes(["#b22234", "#ffffff"], 7)}
          <rect width="14" height="15" fill="#3c3b6e" />
          <circle cx="4" cy="4" r="0.7" fill="#fff" />
          <circle cx="8" cy="4" r="0.7" fill="#fff" />
          <circle cx="12" cy="4" r="0.7" fill="#fff" />
          <circle cx="6" cy="7.5" r="0.7" fill="#fff" />
          <circle cx="10" cy="7.5" r="0.7" fill="#fff" />
          <circle cx="4" cy="11" r="0.7" fill="#fff" />
          <circle cx="8" cy="11" r="0.7" fill="#fff" />
          <circle cx="12" cy="11" r="0.7" fill="#fff" />
        </>
      );
    case "EUR":
      return (
        <>
          <rect width="32" height="32" fill="#003399" />
          {Array.from({ length: 8 }).map((_, i) => {
            const a = (i / 8) * Math.PI * 2 - Math.PI / 2;
            return <circle key={i} cx={16 + Math.cos(a) * 8} cy={16 + Math.sin(a) * 8} r="1.35" fill="#fc0" />;
          })}
        </>
      );
    case "GBP":
      return (
        <>
          <rect width="32" height="32" fill="#012169" />
          <path d="M0 0l32 32M32 0L0 32" stroke="#fff" strokeWidth="6" />
          <path d="M0 0l32 32M32 0L0 32" stroke="#c8102e" strokeWidth="2.4" />
          <path d="M16 0v32M0 16h32" stroke="#fff" strokeWidth="10" />
          <path d="M16 0v32M0 16h32" stroke="#c8102e" strokeWidth="6" />
        </>
      );
    case "JPY":
      return (
        <>
          <rect width="32" height="32" fill="#ffffff" />
          <circle cx="16" cy="16" r="7.2" fill="#bc002d" />
        </>
      );
    case "AUD":
      return (
        <>
          <rect width="32" height="32" fill="#012169" />
          <path d="M0 0l14 10M14 0L0 10" stroke="#fff" strokeWidth="2.2" />
          <path d="M0 0l14 10M14 0L0 10" stroke="#c8102e" strokeWidth="1" />
          <path d="M7 0v10M0 5h14" stroke="#fff" strokeWidth="3.2" />
          <path d="M7 0v10M0 5h14" stroke="#c8102e" strokeWidth="1.6" />
          <circle cx="22" cy="20" r="1.5" fill="#fff" />
          <circle cx="26" cy="15" r="1.1" fill="#fff" />
          <circle cx="18" cy="15" r="1.1" fill="#fff" />
          <circle cx="23" cy="11" r="1.3" fill="#fff" />
        </>
      );
    case "NZD":
      return (
        <>
          <rect width="32" height="32" fill="#012169" />
          <path d="M0 0l14 10M14 0L0 10" stroke="#fff" strokeWidth="2.2" />
          <path d="M7 0v10M0 5h14" stroke="#fff" strokeWidth="3.2" />
          <path d="M7 0v10M0 5h14" stroke="#c8102e" strokeWidth="1.6" />
          <circle cx="22" cy="12" r="1.5" fill="#c8102e" stroke="#fff" strokeWidth="0.6" />
          <circle cx="26" cy="18" r="1.3" fill="#c8102e" stroke="#fff" strokeWidth="0.6" />
          <circle cx="20" cy="20" r="1.2" fill="#c8102e" stroke="#fff" strokeWidth="0.6" />
          <circle cx="23" cy="24" r="1.15" fill="#c8102e" stroke="#fff" strokeWidth="0.6" />
        </>
      );
    case "CAD":
      return (
        <>
          <rect width="32" height="32" fill="#fff" />
          <rect width="8" height="32" fill="#d80621" />
          <rect x="24" width="8" height="32" fill="#d80621" />
          <path d="M16 8l1.4 4.2h4.2l-3.4 2.6 1.3 4.2L16 16.6 12.5 19l1.3-4.2-3.4-2.6h4.2z" fill="#d80621" />
        </>
      );
    case "CHF":
      return (
        <>
          <rect width="32" height="32" fill="#d52b1e" />
          <rect x="13" y="6" width="6" height="20" fill="#fff" />
          <rect x="6" y="13" width="20" height="6" fill="#fff" />
        </>
      );
    default:
      return (
        <>
          <rect width="32" height="32" fill="#2c3344" />
          <text x="16" y="20" textAnchor="middle" fontSize="9" fontWeight="700" fill="#f4f6fb">
            {code.slice(0, 3)}
          </text>
        </>
      );
  }
}

function GoldMark({ size, id }: { size: number; id: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 40 40" className="pair-badge" aria-hidden="true">
      <defs>
        <radialGradient id={`${id}-coin`} cx="35%" cy="30%" r="70%">
          <stop offset="0%" stopColor="#fff4c8" />
          <stop offset="28%" stopColor="#f3d36a" />
          <stop offset="62%" stopColor="#d4a017" />
          <stop offset="100%" stopColor="#8a5a0c" />
        </radialGradient>
        <linearGradient id={`${id}-bar`} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor="#fff6d0" />
          <stop offset="45%" stopColor="#e8b83a" />
          <stop offset="100%" stopColor="#a56b10" />
        </linearGradient>
      </defs>
      <circle cx="20" cy="20" r="18.5" fill={`url(#${id}-coin)`} />
      <circle cx="20" cy="20" r="15" fill="none" stroke="#fff6d2" strokeWidth="0.8" opacity="0.85" />
      <rect x="11" y="17.2" width="18" height="6.2" rx="1.2" fill={`url(#${id}-bar)`} />
      <rect x="12.2" y="18.2" width="15.6" height="1.1" rx="0.5" fill="#fff8dc" opacity="0.8" />
      <circle cx="20" cy="20" r="18.5" fill="none" stroke="rgba(255,255,255,0.7)" strokeWidth="1.2" />
    </svg>
  );
}

function SilverMark({ size, id }: { size: number; id: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 40 40" className="pair-badge" aria-hidden="true">
      <defs>
        <radialGradient id={`${id}-ag`} cx="35%" cy="30%" r="70%">
          <stop offset="0%" stopColor="#ffffff" />
          <stop offset="40%" stopColor="#d5dbe3" />
          <stop offset="100%" stopColor="#7d8794" />
        </radialGradient>
      </defs>
      <circle cx="20" cy="20" r="18.5" fill={`url(#${id}-ag)`} />
      <circle cx="20" cy="20" r="14.5" fill="none" stroke="#fff" strokeWidth="0.8" opacity="0.8" />
      <text x="20" y="24" textAnchor="middle" fontSize="9" fontWeight="700" fill="#3c4552">Ag</text>
    </svg>
  );
}

function Monogram({ text, size }: { text: string; size: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 40 40" className="pair-badge" aria-hidden="true">
      <circle cx="20" cy="20" r="18.5" fill="#1c2433" />
      <circle cx="20" cy="20" r="18.5" fill="none" stroke="rgba(255,255,255,0.7)" strokeWidth="1.2" />
      <text x="20" y="24.5" textAnchor="middle" fontSize="11" fontWeight="700" fill="#f4f7fb">
        {text.slice(0, 3)}
      </text>
    </svg>
  );
}

export function MarketFlag({ market, size = 38 }: Props) {
  const uid = useId().replace(/:/g, "");
  const m = (market || "").toUpperCase().replace(/[^A-Z]/g, "");
  if (m === "XAUUSD" || m === "XAU" || m === "GOLD") return <GoldMark size={size} id={uid} />;
  if (m === "XAGUSD" || m === "XAG") return <SilverMark size={size} id={uid} />;
  if (m.length >= 6) {
    const base = m.slice(0, 3);
    const quote = m.slice(3, 6);
    const badge = Math.round(size * 0.68);
    return (
      <span className="pair-mark" style={{ width: size, height: size }} aria-hidden="true">
        <span className="pair-quote">{disc(`${uid}-q`, badge, flagBody(quote))}</span>
        <span className="pair-base">{disc(`${uid}-b`, badge, flagBody(base))}</span>
      </span>
    );
  }
  return <Monogram text={m || "FX"} size={size} />;
}
