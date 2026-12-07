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
  accent2: string;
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
    blurb: "Navy, cyan, violet",
    bar: "#07091c",
    swatch: { canvas: "#07091c", card: "#161b40", ink: "#eef6ff", accent: "#3ee0ff", accent2: "#8d7bff", up: "#3ee6a8", down: "#ff6b8a", glow: "#6a4cff" },
  },
  {
    id: "aurora",
    label: "Aurora",
    blurb: "Teal into purple",
    bar: "#081018",
    swatch: { canvas: "#081018", card: "#162033", ink: "#f3fffb", accent: "#6dffd0", accent2: "#c084fc", up: "#5dffa8", down: "#ff7a9a", glow: "#a050e6" },
  },
  {
    id: "graphite",
    label: "Graphite",
    blurb: "Charcoal and amber",
    bar: "#141210",
    swatch: { canvas: "#141210", card: "#2a2622", ink: "#f6f1ea", accent: "#f0b429", accent2: "#e7d3b0", up: "#5ee0a0", down: "#ff6d6d", glow: "#c47a20" },
  },
  {
    id: "pearl",
    label: "Pearl",
    blurb: "Lilac and indigo",
    bar: "#f3eef8",
    swatch: { canvas: "#f3eef8", card: "#ffffff", ink: "#1c1730", accent: "#3949ab", accent2: "#9b8fd4", up: "#0b7a4b", down: "#c2183a", glow: "#c4b0ea" },
  },
  {
    id: "sand",
    label: "Sand",
    blurb: "Beige and terracotta",
    bar: "#f6efe3",
    swatch: { canvas: "#f6efe3", card: "#fffaf3", ink: "#2c2118", accent: "#c45c38", accent2: "#8c6239", up: "#1a7a45", down: "#b42338", glow: "#e8a078" },
  },
  {
    id: "emerald",
    label: "Emerald",
    blurb: "Green and gold",
    bar: "#04140e",
    swatch: { canvas: "#04140e", card: "#123024", ink: "#eefaf3", accent: "#e4c56a", accent2: "#3dcca0", up: "#5ee0a0", down: "#ff7a86", glow: "#c9a24a" },
  },
  {
    id: "oled",
    label: "OLED",
    blurb: "Black and lime",
    bar: "#000000",
    swatch: { canvas: "#000000", card: "#101010", ink: "#f5f5f5", accent: "#c8ff4a", accent2: "#7dffc3", up: "#b6f25a", down: "#ff5c6a", glow: "#8adf20" },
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
