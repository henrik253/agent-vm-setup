// Light, dark, or whatever the device says.

export type Theme = "auto" | "light" | "dark";

const STORE = "agent-monitor-theme";
const NEXT: Record<Theme, Theme> = { auto: "light", light: "dark", dark: "auto" };
export const THEME_NAMES: Record<Theme, string> = { auto: "Auto", light: "Light", dark: "Dark" };

export function storedTheme(): Theme {
  try {
    const stored = localStorage.getItem(STORE);
    return stored === "light" || stored === "dark" ? stored : "auto";
  } catch {
    return "auto";
  }
}

export function applyTheme(theme: Theme): void {
  if (theme === "auto") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = theme;
  try {
    if (theme === "auto") localStorage.removeItem(STORE);
    else localStorage.setItem(STORE, theme);
  } catch {
    // private mode: the choice holds for this visit
  }
}

export function nextTheme(theme: Theme): Theme {
  return NEXT[theme];
}
