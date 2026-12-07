import { useEffect, useState } from "react";
import {
  THEMES,
  applyTheme,
  readThemeChoice,
  resolveTheme,
  type Swatch,
  type ThemeChoice,
  type ThemeSpec,
} from "../lib/theme";

function Mini({ swatch, system = false }: { swatch?: Swatch; system?: boolean }) {
  if (system) {
    return (
      <span className="theme-swatch theme-swatch-system" aria-hidden="true">
        <span className="theme-swatch-card" style={{ background: "#f3eef8" }}>
          <span className="theme-swatch-line" style={{ background: "#3949ab", width: "62%" }} />
          <span className="theme-swatch-line" style={{ background: "#0b7a4b", width: "38%" }} />
        </span>
        <span className="theme-swatch-card" style={{ background: "#07091c" }}>
          <span className="theme-swatch-line" style={{ background: "#3ee0ff", width: "62%" }} />
          <span className="theme-swatch-line" style={{ background: "#ff6b8a", width: "34%" }} />
        </span>
      </span>
    );
  }
  const s = swatch!;
  return (
    <span className="theme-swatch" style={{ background: `radial-gradient(120% 80% at 0% 0%, ${s.glow}, transparent 58%), ${s.canvas}` }} aria-hidden="true">
      <span className="theme-swatch-bar" style={{ background: `linear-gradient(90deg, ${s.accent}, ${s.accent2})` }} />
      <span className="theme-swatch-card" style={{ background: s.card, boxShadow: "inset 0 1px 0 rgba(255,255,255,0.35)" }}>
        <span className="theme-swatch-line" style={{ background: s.ink, width: "68%" }} />
        <span className="theme-swatch-row">
          <span className="theme-swatch-line" style={{ background: s.up, width: "36%" }} />
          <span className="theme-swatch-line" style={{ background: s.down, width: "28%" }} />
        </span>
      </span>
    </span>
  );
}

export function ThemePicker() {
  const [choice, setChoice] = useState<ThemeChoice>(() => readThemeChoice());

  useEffect(() => {
    const sync = () => setChoice(readThemeChoice());
    window.addEventListener("fm-theme", sync);
    return () => window.removeEventListener("fm-theme", sync);
  }, []);

  const pick = (next: ThemeChoice) => {
    setChoice(next);
    applyTheme(next);
  };

  const resolved = resolveTheme(choice);
  const resolvedLabel = THEMES.find((t) => t.id === resolved)?.label ?? "Pearl";

  return (
    <section className="theme-panel" aria-labelledby="appearance-heading">
      <div className="screen-head" style={{ marginBottom: 8 }}>
        <div>
          <h2 id="appearance-heading" className="theme-heading">Appearance</h2>
          <p className="screen-sub">
            {choice === "system" ? `Following this phone · ${resolvedLabel}` : "Saved on this phone"}
          </p>
        </div>
      </div>
      <div className="theme-grid" role="listbox" aria-label="Theme">
        <button
          type="button"
          role="option"
          aria-selected={choice === "system"}
          className="theme-option theme-option-system"
          onClick={() => pick("system")}
        >
          <Mini system />
          <span className="theme-option-copy">
            <span className="theme-option-name">System</span>
            <span className="theme-option-blurb">Match this phone</span>
          </span>
        </button>
        {THEMES.map((t: ThemeSpec) => (
          <button
            key={t.id}
            type="button"
            role="option"
            aria-selected={choice === t.id}
            className="theme-option"
            onClick={() => pick(t.id)}
          >
            <Mini swatch={t.swatch} />
            <span className="theme-option-copy">
              <span className="theme-option-name">{t.label}</span>
              <span className="theme-option-blurb">{t.blurb}</span>
            </span>
          </button>
        ))}
      </div>
    </section>
  );
}
