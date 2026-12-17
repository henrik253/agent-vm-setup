// Small pure helpers for times, token counts and names.

export const AGENT_NAMES: Record<string, string> = {
  "claude-code": "Claude Code",
  codex: "Codex",
  hermes: "Hermes",
  antigravity: "Antigravity",
};

export function agentName(agent: string): string {
  return AGENT_NAMES[agent] ?? agent;
}

/** "8s", "4 min", "3 h", "2 d": how long ago, or how long something has lasted. */
export function span(milliseconds: number): string {
  const seconds = Math.max(0, Math.round(milliseconds / 1000));
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return `${hours} h`;
  return `${Math.floor(hours / 24)} d`;
}

export function ago(time: string | null | undefined, now: number): string {
  if (!time) return "";
  const then = Date.parse(time);
  if (Number.isNaN(then)) return "";
  const passed = now - then;
  return passed < 5000 ? "just now" : `${span(passed)} ago`;
}

/** Exact, for a step in a transcript: "1.2s", "48s", "3 min 05s". */
export function elapsed(milliseconds: number): string {
  if (milliseconds < 0) return "";
  if (milliseconds < 100) return "under 0.1s";
  if (milliseconds < 10_000) return `${(milliseconds / 1000).toFixed(1)}s`;
  const seconds = Math.round(milliseconds / 1000);
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min ${String(seconds % 60).padStart(2, "0")}s`;
  return `${Math.floor(minutes / 60)} h ${String(minutes % 60).padStart(2, "0")} min`;
}

const TIME = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
const SHORT_TIME = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", hour12: false });
const DAY = new Intl.DateTimeFormat(undefined, { weekday: "short", day: "numeric", month: "short" });
const DAY_TIME = new Intl.DateTimeFormat(undefined, {
  weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false,
});

export function clock(time: string | Date): string {
  return TIME.format(typeof time === "string" ? new Date(time) : time);
}

export function shortClock(time: string | Date): string {
  return SHORT_TIME.format(typeof time === "string" ? new Date(time) : time);
}

export function day(time: string | Date): string {
  return DAY.format(typeof time === "string" ? new Date(time) : time);
}

export function dayTime(time: string | Date | null | undefined): string {
  if (!time) return "";
  return DAY_TIME.format(typeof time === "string" ? new Date(time) : time);
}

/** A time for a list: only the clock for today, the day as well for older entries. */
export function when(time: string | null | undefined, now: number): string {
  if (!time) return "";
  const date = new Date(time);
  return new Date(now).toDateString() === date.toDateString() ? clock(date) : dayTime(date);
}

const WHOLE = new Intl.NumberFormat();

/** 1,284 / 12.9K / 4.2M */
export function tokens(count: number | null | undefined): string {
  const value = count ?? 0;
  if (value < 10_000) return WHOLE.format(Math.round(value));
  if (value < 1_000_000) return `${(value / 1000).toFixed(value < 100_000 ? 1 : 0)}K`;
  if (value < 1_000_000_000) return `${(value / 1_000_000).toFixed(value < 100_000_000 ? 1 : 0)}M`;
  return `${(value / 1_000_000_000).toFixed(1)}B`;
}

export function whole(count: number | null | undefined): string {
  return WHOLE.format(Math.round(count ?? 0));
}

export function plural(count: number, one: string, many = `${one}s`): string {
  return `${whole(count)} ${count === 1 ? one : many}`;
}

/** A line of an agent's text without the Markdown marks, for where only one line shows. */
export function plain(text: string | null | undefined): string {
  return (text ?? "")
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/^#{1,6}\s+/, "");
}

/** The last two parts of a path: enough to recognise a project directory. */
export function shortPath(path: string | null | undefined): string {
  if (!path) return "";
  const parts = path.split("/").filter(Boolean);
  return parts.length <= 2 ? path : `…/${parts.slice(-2).join("/")}`;
}

export function timeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}
