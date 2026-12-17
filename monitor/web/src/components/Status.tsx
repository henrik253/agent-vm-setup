import type { State, Status } from "../api";
import { span } from "../format";

const DARK = "#17202b";

/** A shape per state, so that the state is never told by colour alone. */
export function StatusMark({ state }: { state: State }) {
  const frame = { width: 14, height: 14, viewBox: "0 0 14 14", "aria-hidden": true, className: `mark mark--${state}` } as const;
  switch (state) {
    case "working":
      return (
        <svg {...frame}>
          <circle className="mark__halo" cx="7" cy="7" r="4.5" fill="var(--good)" />
          <circle cx="7" cy="7" r="4.5" fill="var(--good)" />
        </svg>
      );
    case "blocked":
      return (
        <svg {...frame}>
          <rect x="1" y="1" width="12" height="12" rx="3" fill="var(--serious)" />
          <circle cx="4" cy="7" r="1.1" fill={DARK} />
          <circle cx="7" cy="7" r="1.1" fill={DARK} />
          <circle cx="10" cy="7" r="1.1" fill={DARK} />
        </svg>
      );
    case "waiting":
      return (
        <svg {...frame}>
          <rect x="1" y="1" width="12" height="12" rx="3" fill="var(--warning)" />
          <rect x="4.2" y="3.8" width="1.9" height="6.4" rx="0.6" fill={DARK} />
          <rect x="7.9" y="3.8" width="1.9" height="6.4" rx="0.6" fill={DARK} />
        </svg>
      );
    case "quiet":
      return (
        <svg {...frame}>
          <circle cx="7" cy="7" r="4.5" fill="none" stroke="var(--idle)" strokeWidth="2" />
        </svg>
      );
    case "offline":
      return (
        <svg {...frame}>
          <circle cx="7" cy="7" r="6" fill="var(--critical)" />
          <path d="M4.6 4.6l4.8 4.8M9.4 4.6l-4.8 4.8" stroke="#ffffff" strokeWidth="1.6" strokeLinecap="round" />
        </svg>
      );
    default:
      return (
        <svg {...frame}>
          <rect x="2.5" y="5.5" width="9" height="3" rx="1.5" fill="var(--idle)" />
        </svg>
      );
  }
}

/** The mark, what the agent is doing, and for how long. */
export function StatusPill({ status, now, quiet = false }: { status: Status | undefined; now: number; quiet?: boolean }) {
  if (!status) return null;
  const since = status.since ? Date.parse(status.since) : NaN;
  const lasting = status.state !== "ended" && !Number.isNaN(since);
  return (
    <span className="status" data-state={status.state} title="Estimated from the agent's log and the process list">
      <StatusMark state={status.state} />
      <span className="status__label">{status.label}</span>
      {lasting && !quiet && <span className="status__since">for {span(now - since)}</span>}
    </span>
  );
}
