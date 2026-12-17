// Which colour a data series wears. A series keeps its colour for good: the colour
// follows the agent, VM or model, never its rank in the current chart.

const SLOTS = 8;
const STORE = "agent-monitor-series";

// The agents come in a known order; everything else takes the next free slot when it
// is first seen, and this browser remembers it.
const KNOWN: Record<string, string[]> = { agent: ["claude-code", "codex", "hermes", "antigravity"] };

function remembered(): Record<string, string[]> {
  try {
    const stored = JSON.parse(localStorage.getItem(STORE) ?? "{}") as unknown;
    return stored && typeof stored === "object" ? (stored as Record<string, string[]>) : {};
  } catch {
    return {};
  }
}

/** The slot (1 to 8) of each key, or 0 for keys that no longer fit and are shown as "other". */
export function slots(group: string, keys: string[]): Map<string, number> {
  const all = remembered();
  const order = [...(KNOWN[group] ?? [])];
  for (const key of all[group] ?? []) if (!order.includes(key)) order.push(key);
  let grew = false;
  for (const key of [...keys].sort()) {
    if (key !== "other" && !order.includes(key)) {
      order.push(key);
      grew = true;
    }
  }
  if (grew) {
    try {
      localStorage.setItem(STORE, JSON.stringify({ ...all, [group]: order.slice(0, 64) }));
    } catch {
      // private mode: the colours then hold only for this visit
    }
  }
  const result = new Map<string, number>();
  for (const key of keys) {
    const index = order.indexOf(key);
    result.set(key, key !== "other" && index >= 0 && index < SLOTS ? index + 1 : 0);
  }
  return result;
}

export function slotColor(slot: number): string {
  return slot > 0 ? `var(--s${slot})` : "var(--s-other)";
}

/** The kinds of tokens, for the chart that splits by kind. Bottom of the stack first. */
export const TOKEN_KINDS = [
  { key: "output", label: "Output", color: "var(--s5)" },
  { key: "input", label: "Input", color: "var(--s6)" },
  { key: "cache_write", label: "Written to the cache", color: "var(--s7)" },
  { key: "cache_read", label: "Read from the cache", color: "var(--s4)" },
] as const;
