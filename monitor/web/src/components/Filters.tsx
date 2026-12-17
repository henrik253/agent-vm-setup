import type { ReactNode } from "react";
import { useSearchParams } from "react-router";
import type { Kind, Overview } from "../api";
import { agentName } from "../format";

/** One filter value kept in the address bar, so that a view can be reloaded and shared. */
export function useParam(name: string, fallback = ""): [string, (value: string) => void] {
  const [params, setParams] = useSearchParams();
  const value = params.get(name) ?? fallback;
  const set = (next: string) => {
    setParams(
      (current) => {
        const copy = new URLSearchParams(current);
        if (next === fallback || next === "") copy.delete(name);
        else copy.set(name, next);
        return copy;
      },
      { replace: true },
    );
  };
  return [value, set];
}

export function Pick({ label, value, onChange, children }: { label: string; value: string; onChange: (value: string) => void; children: ReactNode }) {
  return (
    <label className="pick">
      <span>{label}</span>
      <select value={value} onChange={(event) => onChange(event.target.value)}>
        {children}
      </select>
    </label>
  );
}

/** The VM and agent filters that several pages share. */
export function WhereFilters({ overview, vm, setVm, agent, setAgent }: {
  overview: Overview | undefined;
  vm: string;
  setVm: (value: string) => void;
  agent: string;
  setAgent: (value: string) => void;
}) {
  const vms = overview?.vms.map((entry) => entry.vm) ?? [];
  const agents = [...new Set(overview?.vms.flatMap((entry) => entry.agents.filter((a) => a.collected).map((a) => a.agent)) ?? [])].sort();
  if (vm && !vms.includes(vm)) vms.push(vm);
  if (agent && !agents.includes(agent)) agents.push(agent);
  return (
    <>
      <Pick label="VM" value={vm} onChange={setVm}>
        <option value="">All VMs</option>
        {vms.map((name) => (
          <option key={name} value={name}>
            {name}
          </option>
        ))}
      </Pick>
      <Pick label="Agent" value={agent} onChange={setAgent}>
        <option value="">All agents</option>
        {agents.map((name) => (
          <option key={name} value={name}>
            {agentName(name)}
          </option>
        ))}
      </Pick>
    </>
  );
}

export const KIND_NAMES: Record<Kind, string> = {
  prompt: "Prompt",
  message: "Message",
  tool_call: "Tool call",
  tool_result: "Tool result",
  subagent: "Subagent",
  status: "Status",
  error: "Error",
};

/** A small sign for the kind of a step in the feed. */
export function KindMark({ kind }: { kind: Kind }) {
  const frame = { width: 14, height: 14, viewBox: "0 0 14 14", className: "kind", role: "img", "aria-label": KIND_NAMES[kind] ?? kind } as const;
  const line = { fill: "none", stroke: "currentColor", strokeWidth: 1.5, strokeLinecap: "round", strokeLinejoin: "round" } as const;
  switch (kind) {
    case "prompt":
      return (
        <svg {...frame}>
          <path d="M4.5 3l4.5 4-4.5 4" {...line} strokeWidth={2} />
        </svg>
      );
    case "message":
      return (
        <svg {...frame}>
          <path d="M2.5 3.2h9v6h-5l-2.6 2.2V9.2H2.5z" {...line} />
        </svg>
      );
    case "tool_call":
      return (
        <svg {...frame}>
          <path d="M4.5 3.2v7.6L10.8 7z" fill="currentColor" />
        </svg>
      );
    case "tool_result":
      return (
        <svg {...frame}>
          <path d="M3.5 3v4.5h6.5M7.5 5l2.7 2.5-2.7 2.5" {...line} />
        </svg>
      );
    case "error":
      return (
        <svg {...frame}>
          <path d="M7 1.8l5.6 10H1.4z" fill="var(--critical)" />
          <path d="M7 5.6v3.2" stroke="#ffffff" strokeWidth="1.5" strokeLinecap="round" />
          <circle cx="7" cy="10.3" r="0.8" fill="#ffffff" />
        </svg>
      );
    default:
      return (
        <svg {...frame}>
          <circle cx="7" cy="7" r="2" fill="currentColor" />
        </svg>
      );
  }
}
