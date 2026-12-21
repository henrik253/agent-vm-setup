import { keepPreviousData, useQuery } from "@tanstack/react-query";
import type { CSSProperties, ReactNode } from "react";
import { api, type AgentOverview, type Host, type Machines, type PlacedVm, type State } from "../api";
import { slotColor, slots } from "../series";

const colors = new Map<string, string>();

/** The machines, and a colour for each VM. All are coloured at once, in the order of their
 *  names, so that the colours do not depend on which page a browser opened first. */
async function load(): Promise<Machines> {
  const machines = await api.machines();
  for (const [vm, slot] of slots("vm", machines.vms.map((entry) => entry.vm))) colors.set(vm, slotColor(slot));
  return machines;
}

export function useMachines() {
  return useQuery({ queryKey: ["machines"], queryFn: load, refetchInterval: 30_000, staleTime: 15_000, placeholderData: keepPreviousData });
}

/** A VM's own colour: the one it has in the usage chart, on every page. */
export function vmStyle(vm: string): CSSProperties {
  return { "--machine": colors.get(vm) ?? slotColor(0) } as CSSProperties;
}

const LINE = { fill: "none", stroke: "currentColor", strokeWidth: 1.5, strokeLinejoin: "round", strokeLinecap: "round" } as const;

export function HostIcon({ laptop = true }: { laptop?: boolean }) {
  return (
    <svg className="machine-icon" width="20" height="16" viewBox="0 0 20 16" aria-hidden>
      {laptop ? <path d="M4 2.5h12v8.5H4zM1.5 13.5h17" {...LINE} /> : <path d="M3 2.5h14v5H3zM3 7.5h14v5.500H3zM6 5h.01M6 10.500h.01" {...LINE} />}
    </svg>
  );
}

export function VmIcon() {
  return (
    <svg className="machine-icon" width="14" height="14" viewBox="0 0 14 14" aria-hidden>
      <rect x="1" y="1" width="12" height="12" rx="2.500" fill="none" stroke="currentColor" strokeWidth="1.5" strokeDasharray="3 1.6" />
      <rect x="4.500" y="4.500" width="5" height="5" rx="1" fill="currentColor" />
    </svg>
  );
}

export function hostTitle(host: Host): string {
  return host.model || host.name;
}

/** Where a VM runs, in words: "Virtual machine on ThinkPad E480". */
export function whereRuns(placed: PlacedVm | undefined, machines: Machines | undefined): string {
  if (placed?.on === "host" && machines) return `Virtual machine on ${hostTitle(machines.host)}`;
  if (placed?.on === "separate") return "A machine of its own";
  return "Machine";
}

/** The machine's name with its colour, for tables and lists. */
export function MachineTag({ vm }: { vm: string }) {
  const machines = useMachines().data;
  if (!vm) return null;
  const placed = machines?.vms.find((entry) => entry.vm === vm);
  return (
    <span className="machine-tag" style={vmStyle(vm)} title={`${whereRuns(placed, machines)}: ${vm}`}>
      <VmIcon />
      {vm}
    </span>
  );
}

function gigabytes(megabytes: number): string {
  return `${(megabytes / 1024).toFixed(1).replace(/\.0$/, "")} GB`;
}

export function vmSize(placed: PlacedVm | undefined): string {
  return [placed?.cpus ? `${placed.cpus} CPUs` : "", placed?.memory_mb ? `${gigabytes(placed.memory_mb)} memory` : ""].filter(Boolean).join(", ");
}

/** The frame of a physical machine, drawn around everything that runs on it. */
export function HostFrame({ host, children }: { host: Host; children: ReactNode }) {
  const { total_mb: total, available_mb: available } = host.mem;
  return (
    <section className="host" aria-label={`Runs on ${hostTitle(host)}`}>
      <header className="host__head">
        <HostIcon laptop={host.laptop} />
        <strong>{hostTitle(host)}</strong>
        <ul className="facts">
          <li>{host.laptop ? "laptop" : "computer"}, the host</li>
          <li>{host.os}</li>
          {host.cpus && <li title={host.cpu ?? undefined}>{host.cpus} CPUs</li>}
          {total && <li>{gigabytes(total)} memory{available ? `, ${Math.round((1 - available / total) * 100)}% used` : ""}</li>}
          {host.load && <li>load {host.load[0]?.toFixed(2)}</li>}
        </ul>
      </header>
      {children}
    </section>
  );
}

/** The frame of a machine that is not the host: one per machine. */
function OtherFrame({ title, note, children }: { title: string; note: string; children: ReactNode }) {
  return (
    <section className="host" aria-label={title}>
      <header className="host__head">
        <HostIcon laptop={false} />
        <strong>{title}</strong>
        <ul className="facts">
          <li>{note}</li>
        </ul>
      </header>
      {children}
    </section>
  );
}

/** Draws each machine around the VMs on it. `render` gets the VMs of one machine. */
export function ByMachine<T extends { vm: string }>({ vms, render }: { vms: T[]; render: (vms: T[]) => ReactNode }) {
  const query = useMachines();
  if (!query.data) {
    return (
      <>
        {query.isError && <p className="hint hint--problem">Which machine runs these VMs is not known: {query.error.message}</p>}
        {render(vms)}
      </>
    );
  }
  const on = new Map(query.data.vms.map((entry) => [entry.vm, entry.on]));
  const here = vms.filter((entry) => on.get(entry.vm) === "host");
  const separate = vms.filter((entry) => on.get(entry.vm) === "separate");
  const unknown = vms.filter((entry) => !here.includes(entry) && !separate.includes(entry));
  return (
    <>
      {here.length > 0 && <HostFrame host={query.data.host}>{render(here)}</HostFrame>}
      {separate.map((entry) => (
        <OtherFrame key={entry.vm} title={entry.vm} note="another machine, not a VM on the host">
          {render([entry])}
        </OtherFrame>
      ))}
      {unknown.length > 0 && (
        <OtherFrame title="Machine not known" note={query.data.problem ?? "not listed yet"}>
          {render(unknown)}
        </OtherFrame>
      )}
    </>
  );
}

/** What an agent in a VM is doing, in one mark and one word. */
export function agentState(agent: AgentOverview, online: boolean): { state: State; text: string } {
  if (!online) return { state: "offline", text: "not reporting" };
  const status = agent.sessions[0]?.status;
  if (status && status.state !== "ended") return { state: status.state, text: status.label };
  return agent.running ? { state: "quiet", text: "running, idle" } : { state: "ended", text: "not running" };
}
