/** Appearance tokens. Stored under the existing `fm_theme` key.
 *  Legacy values (ivory, onyx, navy) migrate to the new ids on read. */

export const THEME_STORAGE_KEY = "fm_theme";

export type ThemeId = "light" | "ink" | "oled" | "harbor" | "slate" | "copper";
export type ThemeChoice = ThemeId | "system";

export type Swatch = {
  canvas: string;
  card: string;
  ink: string;
  accent: string;
  up: string;
  down: string;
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
    id: "light",
    label: "Day",
    blurb: "Clean light",
    bar: "#f3f4f6",
    swatch: { canvas: "#f3f4f6", card: "#ffffff", ink: "#12141a", accent: "#12141a", up: "#0c7a52", down: "#c4233a" },
  },
  {
    id: "ink",
    label: "Ink",
    blurb: "Premium dark",
    bar: "#101218",
    swatch: { canvas: "#101218", card: "#1b1e28", ink: "#f4f5f7", accent: "#f4f5f7", up: "#3dd68c", down: "#ff6b7a" },
  },
  {
    id: "oled",
    label: "OLED",
    blurb: "True black",
    bar: "#000000",
    swatch: { canvas: "#000000", card: "#161616", ink: "#f5f5f5", accent: "#ffffff", up: "#3ee08f", down: "#ff6b6b" },
  },
  {
    id: "harbor",
    label: "Harbor",
    blurb: "Navy desk",
    bar: "#0c1522",
    swatch: { canvas: "#0c1522", card: "#162436", ink: "#eef3f9", accent: "#e4c48a", up: "#3dd68c", down: "#ff6b7a" },
  },
  {
    id: "slate",
    label: "Slate",
    blurb: "Cool gray",
    bar: "#161c26",
    swatch: { canvas: "#161c26", card: "#232b38", ink: "#f2f4f7", accent: "#d7e2ee", up: "#3dd68c", down: "#ff7a88" },
  },
  {
    id: "copper",
    label: "Copper",
    blurb: "Warm desk",
    bar: "#14110e",
    swatch: { canvas: "#14110e", card: "#241f1a", ink: "#f6f1ea", accent: "#e0b07a", up: "#3dd68c", down: "#ff6b6b" },
  },
];

const BY_ID: Record<ThemeId, ThemeSpec> = Object.fromEntries(THEMES.map((t) => [t.id, t])) as Record<ThemeId, ThemeSpec>;

const LEGACY: Record<string, ThemeChoice> = {
  ivory: "light",
  light: "light",
  onyx: "oled",
  oled: "oled",
  navy: "harbor",
  harbor: "harbor",
  slate: "slate",
  ink: "ink",
  copper: "copper",
  system: "system",
};

export function readThemeChoice(): ThemeChoice {
  try {
    const raw = localStorage.getItem(THEME_STORAGE_KEY) || "";
    return LEGACY[raw] || "light";
  } catch {
    return "light";
  }
}

export function resolveTheme(choice: ThemeChoice): ThemeId {
  if (choice !== "system") return choice;
  try {
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "ink" : "light";
  } catch {
    return "light";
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
  root.style.colorScheme = resolved === "light" ? "light" : "dark";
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
