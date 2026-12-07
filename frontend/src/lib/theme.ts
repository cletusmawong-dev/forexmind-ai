/** Appearance tokens. Stored under the existing `fm_theme` key.
 *  Legacy palette ids migrate to the nearest curated theme on read. */

export const THEME_STORAGE_KEY = "fm_theme";

export type ThemeId =
  | "midnight"
  | "aurora"
  | "graphite"
  | "pearl"
  | "sand"
  | "emerald"
  | "oled";

export type ThemeChoice = ThemeId | "system";

export type Swatch = {
  canvas: string;
  card: string;
  ink: string;
  accent: string;
  up: string;
  down: string;
  /** Atmospheric wash shown behind the mini card. */
  glow: string;
};

export type ThemeSpec = {
  id: ThemeId;
  label: string;
  blurb: string;
  /** Android/Chrome status-bar color. */
  bar: string;
  swatch: Swatch;
};

export const THEMES: ThemeSpec[] = [
  {
    id: "midnight",
    label: "Midnight",
    blurb: "Deep navy",
    bar: "#070b16",
    swatch: { canvas: "#070b16", card: "#162038", ink: "#e8eefc", accent: "#9aafff", up: "#3ddc97", down: "#ff6b81", glow: "#3a4e9a" },
  },
  {
    id: "aurora",
    label: "Aurora",
    blurb: "Teal and violet",
    bar: "#071216",
    swatch: { canvas: "#071216", card: "#132830", ink: "#e7f7f4", accent: "#7ee0d0", up: "#3ddc97", down: "#ff7a8a", glow: "#5a3d8a" },
  },
  {
    id: "graphite",
    label: "Graphite",
    blurb: "Steel dark",
    bar: "#14171c",
    swatch: { canvas: "#14171c", card: "#242a33", ink: "#f3f5f7", accent: "#d7dee8", up: "#3dd68c", down: "#ff6b7a", glow: "#3d5168" },
  },
  {
    id: "pearl",
    label: "Pearl",
    blurb: "Cool light",
    bar: "#e7eef6",
    swatch: { canvas: "#e7eef6", card: "#ffffff", ink: "#121826", accent: "#1c3d66", up: "#0c7a52", down: "#c4233a", glow: "#b7ccea" },
  },
  {
    id: "sand",
    label: "Sand",
    blurb: "Warm light",
    bar: "#f4ecdf",
    swatch: { canvas: "#f4ecdf", card: "#fffaf3", ink: "#2a2118", accent: "#6e4b2c", up: "#0d7a4f", down: "#c4233a", glow: "#e8c49a" },
  },
  {
    id: "emerald",
    label: "Emerald",
    blurb: "Deep green",
    bar: "#071410",
    swatch: { canvas: "#071410", card: "#143026", ink: "#e7f6ee", accent: "#5dcca0", up: "#3ee08f", down: "#ff6b7a", glow: "#1d6b48" },
  },
  {
    id: "oled",
    label: "OLED",
    blurb: "True black",
    bar: "#000000",
    swatch: { canvas: "#000000", card: "#141414", ink: "#f5f5f5", accent: "#ffffff", up: "#3ee08f", down: "#ff5c5c", glow: "#1a2a40" },
  },
];

const BY_ID: Record<ThemeId, ThemeSpec> = Object.fromEntries(THEMES.map((t) => [t.id, t])) as Record<ThemeId, ThemeSpec>;

/** Old palette ids -> nearest curated theme. */
const LEGACY: Record<string, ThemeChoice> = {
  ivory: "pearl",
  light: "pearl",
  pearl: "pearl",
  sand: "sand",
  copper: "sand",
  onyx: "oled",
  oled: "oled",
  navy: "midnight",
  harbor: "midnight",
  midnight: "midnight",
  ink: "graphite",
  slate: "graphite",
  graphite: "graphite",
  aurora: "aurora",
  emerald: "emerald",
  system: "system",
};

export function readThemeChoice(): ThemeChoice {
  try {
    const raw = localStorage.getItem(THEME_STORAGE_KEY) || "";
    return LEGACY[raw] || "pearl";
  } catch {
    return "pearl";
  }
}

export function resolveTheme(choice: ThemeChoice): ThemeId {
  if (choice !== "system") return choice;
  try {
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "midnight" : "pearl";
  } catch {
    return "pearl";
  }
}

export function themeSpec(id: ThemeId): ThemeSpec {
  return BY_ID[id];
}

/** Apply a choice immediately and persist it. Dispatches `fm-theme`. */
export function applyTheme(choice: ThemeChoice) {
  const resolved = resolveTheme(choice);
  const root = document.documentElement;
  root.setAttribute("data-theme", resolved);
  root.setAttribute("data-theme-choice", choice);
  root.style.colorScheme = resolved === "pearl" || resolved === "sand" ? "light" : "dark";
  const bar = BY_ID[resolved].bar;
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", bar);
  try {
    localStorage.setItem(THEME_STORAGE_KEY, choice);
  } catch {
    /* private mode */
  }
  window.dispatchEvent(new CustomEvent("fm-theme", { detail: { choice, resolved } }));
}

let detachSystem: (() => void) | null = null;

/** Boot hook: migrate legacy ids, apply the saved choice, follow the OS when asked. */
export function installTheme() {
  applyTheme(readThemeChoice());
  detachSystem?.();
  const mq = window.matchMedia("(prefers-color-scheme: dark)");
  const onChange = () => {
    if (readThemeChoice() === "system") applyTheme("system");
  };
  mq.addEventListener?.("change", onChange);
  detachSystem = () => mq.removeEventListener?.("change", onChange);
}
