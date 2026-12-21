// How often the Screens page fetches a new picture, and at what JPEG quality.
// Kept in this browser, so the choice holds across visits.

import { useCallback, useState } from "react";

/** Pictures per minute the slider offers. The server takes at most 120 per VM. */
export const RATES = [6, 12, 20, 30, 60, 120] as const;
export const QUALITY_MIN = 20;
export const QUALITY_MAX = 95;
export const QUALITY_STEP = 5;

export type ScreenSettings = { perMinute: number; quality: number };

const STORE = "agent-monitor-screens";
const DEFAULTS: ScreenSettings = { perMinute: 30, quality: 80 };

function stored(): ScreenSettings {
  try {
    const value = JSON.parse(localStorage.getItem(STORE) ?? "{}") as Partial<ScreenSettings>;
    const perMinute = RATES.includes(value.perMinute as (typeof RATES)[number]) ? value.perMinute! : DEFAULTS.perMinute;
    const quality =
      typeof value.quality === "number" && value.quality >= QUALITY_MIN && value.quality <= QUALITY_MAX
        ? Math.round(value.quality / QUALITY_STEP) * QUALITY_STEP
        : DEFAULTS.quality;
    return { perMinute, quality };
  } catch {
    return DEFAULTS;
  }
}

export function useScreenSettings(): [ScreenSettings, (next: Partial<ScreenSettings>) => void] {
  const [settings, setSettings] = useState(stored);
  const update = useCallback((next: Partial<ScreenSettings>) => {
    setSettings((current) => {
      const merged = { ...current, ...next };
      try {
        localStorage.setItem(STORE, JSON.stringify(merged));
      } catch {
        // private mode: the choice holds for this visit
      }
      return merged;
    });
  }, []);
  return [settings, update];
}

/** "every 2 s" or "every 0.5 s". */
export function intervalText(perMinute: number): string {
  return `every ${60 / perMinute} s`;
}
