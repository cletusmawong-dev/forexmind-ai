/** Device appearance. Stored under the existing key `fm_theme`.
 *  Legacy ids (ivory / onyx / slate) migrate the first time they are read. */

export const THEME_KEY = "fm_theme";

export type ThemeChoice = "system" | "light" | "oled" | "ink" | "navy" | "forest" | "graphite";
export type ResolvedTheme = Exclude<ThemeChoice, "system">;

const LEGACY: Record<string, ThemeChoice> = {
  ivory: "light",
  onyx: "ink",
  slate: "graphite",
  navy: "navy",
  light: "light",
  oled: "oled",
  ink: "ink",
  forest: "forest",
  graphite: "graphite",
  system: "system",
};

export const THEME_COLOR: Record<ResolvedTheme, string> = {
  light: "#F3F4F6",
  oled: "#000000",
  ink: "#0E1116",
  navy: "#07101C",
  forest: "#0C1210",
  graphite: "#16181D",
};

export type ThemePreview = {
  bg: string;
  card: string;
  ink: string;
  up: string;
  down: string;
  accent: string;
};

export const THEMES: {
  id: ThemeChoice;
  name: string;
  blurb: string;
  preview: ThemePreview;
}[] = [
  {
    id: "system",
    name: "System",
    blurb: "Match this phone",
    preview: { bg: "#F3F4F6", card: "#171C24", ink: "#101418", up: "#0C7A45", down: "#FF6B7A", accent: "#1255CC" },
  },
  {
    id: "light",
    name: "Paper",
    blurb: "Clean daylight",
    preview: { bg: "#F3F4F6", card: "#FFFFFF", ink: "#101418", up: "#0C7A45", down: "#C42336", accent: "#111418" },
  },
  {
    id: "oled",
    name: "OLED",
    blurb: "True black",
    preview: { bg: "#000000", card: "#141414", ink: "#F5F5F7", up: "#3DDC97", down: "#FF6B7A", accent: "#FFFFFF" },
  },
  {
    id: "ink",
    name: "Ink",
    blurb: "Premium dark",
    preview: { bg: "#0E1116", card: "#171C24", ink: "#F4F6F8", up: "#3DDC97", down: "#FF6B7A", accent: "#E7EDF5" },
  },
  {
    id: "navy",
    name: "Navy",
    blurb: "Night desk",
    preview: { bg: "#07101C", card: "#102038", ink: "#E8EEF8", up: "#3DDC97", down: "#FF6B7A", accent: "#8EB4FF" },
  },
  {
    id: "forest",
    name: "Grove",
    blurb: "Private bank",
    preview: { bg: "#0C1210", card: "#16201B", ink: "#E7F0EA", up: "#3DDC97", down: "#FF6B7A", accent: "#E4C98A" },
  },
  {
    id: "graphite",
    name: "Graphite",
    blurb: "Cool steel",
    preview: { bg: "#16181D", card: "#22262E", ink: "#F3F4F6", up: "#3DDC97", down: "#FF6B7A", accent: "#E6EBF2" },
  },
];

export function readThemeChoice(): ThemeChoice {
  try {
    const raw = localStorage.getItem(THEME_KEY) || "light";
    const next = LEGACY[raw] || "light";
    if (next !== raw) localStorage.setItem(THEME_KEY, next);
    return next;
  } catch {
    return "light";
  }
}

export function resolveTheme(choice: ThemeChoice = readThemeChoice()): ResolvedTheme {
  if (choice !== "system") return choice;
  const dark = typeof window !== "undefined" && window.matchMedia("(prefers-color-scheme: dark)").matches;
  return dark ? "ink" : "light";
}

export function applyTheme(choice: ThemeChoice) {
  const resolved = resolveTheme(choice);
  const root = document.documentElement;
  root.setAttribute("data-theme", resolved);
  root.setAttribute("data-theme-choice", choice);
  try { localStorage.setItem(THEME_KEY, choice); } catch { /* private mode */ }
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", THEME_COLOR[resolved]);
  window.dispatchEvent(new CustomEvent("fm-theme", { detail: { choice, resolved } }));
}

/** Apply the saved choice and keep System in sync with the phone. */
export function bindTheme() {
  applyTheme(readThemeChoice());
  const mq = window.matchMedia("(prefers-color-scheme: dark)");
  const onChange = () => {
    if (readThemeChoice() === "system") applyTheme("system");
  };
  mq.addEventListener?.("change", onChange);
  return () => mq.removeEventListener?.("change", onChange);
}
