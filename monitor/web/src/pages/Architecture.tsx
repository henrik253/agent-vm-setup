import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router";
import { api, type Machines, type VmOverview } from "../api";
import { agentState, ByMachine, HostFrame, hostTitle, MachineTag, useMachines, VmIcon, vmSize, vmStyle, whereRuns } from "../components/Machine";
import { StatusMark } from "../components/Status";
import { agentName, plural, whole } from "../format";
import { useOverview } from "./Overview";

interface Info {
  title: string;
  tech: string;
  runs: string;
  what: string;
}

const VM = "In each VM";
const HOST = "On the host";
const NET = "On the internet";

/** What each kind of part is. What exists, and where, comes from the live data. */
const INFO: Record<string, Info> = {
  "claude-code": { title: "Claude Code", tech: "Anthropic's agent, on a Claude subscription", runs: VM, what: "Works on tasks in its VM. The program runs in the VM; the model behind it runs at Anthropic." },
  codex: { title: "Codex", tech: "OpenAI's agent, on a ChatGPT subscription", runs: VM, what: "Works on tasks in its VM. The program runs in the VM; the model behind it runs at OpenAI." },
  browser: { title: "Browser", tech: "Google Chrome, Chrome DevTools MCP", runs: VM, what: "The agents click and type in this Chrome window, with the sign-ins you gave it. Each VM has its own." },
  memory: { title: "Memory", tech: "Obsidian vault, agent-vault (MCP), Git", runs: VM, what: "Notes that the agents of one VM keep for themselves. Not shared between VMs; backed up to a private GitHub repository." },
  job: { title: "Scheduled jobs", tech: "systemd timers, claude -p", runs: VM, what: "Agent runs that start by the clock, without a person. Each may use only its own tools." },
  "agent-db": { title: "Database access", tech: "agent-db (mongosh)", runs: VM, what: "The command the agents use to read and write the shared database. Each VM has its own login." },
  collector: { title: "Collector", tech: "Python, systemd service", runs: VM, what: "Reads the agents' log files and reports steps, tokens and running programs. This is how the dashboard knows what happens." },
  mongodb: { title: "MongoDB", tech: "MongoDB, replica set", runs: HOST, what: "One database server for all machines. It holds the two databases below it." },
  agents: { title: "Database agents", tech: "MongoDB", runs: HOST, what: "Shared by the agents of all VMs: what was done (worklog), who is on what (claims), and the agents' own collections. This is how they avoid doing the same thing twice." },
  agents_monitor: { title: "Database agents_monitor", tech: "MongoDB", runs: HOST, what: "Filled by the collectors and read by this dashboard. The agents do not work with it." },
  dashboard: { title: "Agent monitor", tech: "FastAPI (Python), React, TypeScript", runs: HOST, what: "This website. It reads the database and takes pictures of the VMs' screens. The VMs cannot open it." },
  you: { title: "You", tech: "Browser or phone", runs: "Anywhere in your network or over Tailscale", what: "You watch here. You steer the agents from claude.ai/code, the Claude app or the Codex app." },
  anthropic: { title: "Anthropic", tech: "Claude models", runs: NET, what: "Runs the model that Claude Code uses." },
  openai: { title: "OpenAI", tech: "GPT models", runs: NET, what: "Runs the model that Codex uses." },
  github: { title: "GitHub", tech: "Private Git repositories", runs: NET, what: "Keeps a copy of each VM's memory." },
  gmail: { title: "Gmail", tech: "IMAP, read-only", runs: NET, what: "The agents' mailbox. Only the inbox job reads it, and it cannot send." },
};

interface Wire {
  from: string;
  to: string;
  vm?: string;
  dashed?: boolean;
}

/** The lines between parts, measured from where the boxes ended up. Drawn behind them. */
function Wires({ wires, chosen }: { wires: Wire[]; chosen: string | null }) {
  const svg = useRef<SVGSVGElement>(null);
  const [paths, setPaths] = useState<string[]>([]);

  const measure = () => {
    const root = svg.current?.parentElement;
    if (!root) return;
    const origin = root.getBoundingClientRect();
    const box = (id: string) => root.querySelector(`[data-part="${CSS.escape(id)}"]`)?.getBoundingClientRect();
    const next = wires.map((wire, index) => {
      const a = box(wire.from);
      const b = box(wire.to);
      if (!a || !b) return "";
      if (b.left >= a.right) {
        // Side by side: straight across, at a height both boxes have.
        const y = (Math.max(a.top, b.top) + Math.min(a.bottom, b.bottom)) / 2 - origin.top;
        return `M${a.right - origin.left} ${y}H${b.left - origin.left - 5}`;
      }
      const siblings = wires.filter((other) => other.to === wire.to);
      const share = (siblings.indexOf(wire) + 1) / (siblings.length + 1);
      const x1 = a.left + a.width / 2 - origin.left;
      const x2 = b.left + b.width * share - origin.left;
      const y2 = b.top - origin.top - 5;
      // Sideways only in the gap above the target (above MongoDB's frame for a database).
      const frame = root.querySelector(`[data-part="${CSS.escape(wire.to)}"]`)?.parentElement?.closest("[data-part]");
      const gap = (frame?.getBoundingClientRect().top ?? b.top) - origin.top;
      return `M${x1} ${a.bottom - origin.top}V${gap - 16 - (index % 6) * 8}H${x2}V${y2}`;
    });
    setPaths((old) => (old.join() === next.join() ? old : next));
  };

  useLayoutEffect(measure);
  useLayoutEffect(() => {
    const root = svg.current?.parentElement;
    if (!root) return;
    const observer = new ResizeObserver(() => measure());
    observer.observe(root);
    return () => observer.disconnect();
  });

  const touches = (wire: Wire) => !chosen || wire.from === chosen || wire.to === chosen;
  return (
    <svg ref={svg} className="arch__wires" aria-hidden>
      <defs>
        <marker id="arch-arrow" viewBox="0 0 8 8" refX="4" refY="4" markerWidth="7" markerHeight="7" markerUnits="userSpaceOnUse" orient="auto">
          <path d="M0 0l8 4-8 4z" fill="context-stroke" />
        </marker>
      </defs>
      {wires.map((wire, index) => (
        <path
          key={`${wire.from}|${wire.to}`}
          d={paths[index] ?? ""}
          style={wire.vm ? vmStyle(wire.vm) : undefined}
          data-dim={touches(wire) ? undefined : true}
          strokeDasharray={wire.dashed ? "5 4" : undefined}
          markerEnd="url(#arch-arrow)"
        />
      ))}
    </svg>
  );
}

/** The whole setup in a sentence or two. */
function summary(machines: Machines, sharing: number): string {
  const here = machines.vms.filter((vm) => vm.on === "host").length;
  const separate = machines.vms.filter((vm) => vm.on === "separate").length;
  return [
    `${plural(here, "virtual machine")} on one ${machines.host.laptop ? "laptop" : "computer"}, ${hostTitle(machines.host)}${separate ? `, and ${plural(separate, "separate machine")}` : ""}.`,
    separate ? "" : "The agents run inside the VMs.",
    sharing > 1 ? `The agents on ${sharing === 2 ? "both" : `all ${sharing}`} share one database on the host.` : "",
  ]
    .filter(Boolean)
    .join(" ");
}

export function Architecture() {
  const overview = useOverview();
  const machines = useMachines();
  const tools = useQuery({ queryKey: ["tools"], queryFn: api.tools, refetchInterval: 30_000, placeholderData: keepPreviousData });
  const jobs = useQuery({ queryKey: ["jobs"], queryFn: api.jobs, refetchInterval: 30_000, placeholderData: keepPreviousData });
  const [chosen, setChosen] = useState<string | null>(null);

  const failed = overview.error ?? machines.error;
  if (failed) return <p className="hint hint--problem">{failed.message}</p>;
  if (!overview.data || !machines.data) return <p className="hint">Loading…</p>;

  const placed = machines.data.vms;
  const reported = new Map(overview.data.vms.map((vm) => [vm.vm, vm]));
  const has = (tool: string, vm: string) => (tools.data?.tools.find((entry) => entry.name === tool)?.installed[vm] ?? []).length > 0;
  const jobsOf = (vm: string) => jobs.data?.jobs.filter((job) => job.vms.some((entry) => entry.vm === vm && entry.scheduled)) ?? [];
  const withAgent = (agent: string) => placed.filter((vm) => reported.get(vm.vm)?.agents.some((entry) => entry.agent === agent)).map((vm) => vm.vm);
  const names = placed.map((vm) => vm.vm);
  const users = names.filter((vm) => has("agent-db", vm));
  const reporting = placed.filter((vm) => vm.reports).map((vm) => vm.vm);

  const wires: Wire[] = [
    ...users.map((vm) => ({ from: `${vm}/agent-db`, to: "agents", vm })),
    ...reporting.map((vm) => ({ from: `${vm}/collector`, to: "agents_monitor", vm, dashed: true })),
    { from: "mongodb", to: "dashboard" },
    { from: "dashboard", to: "you" },
  ];

  /** One box of the diagram. `info` names its entry in INFO, `id` its place in the drawing. */
  const part = (id: string, info: string, title: string, children?: ReactNode) => (
    <button
      key={id}
      type="button"
      className="part"
      data-part={id}
      aria-pressed={chosen === id}
      title={INFO[info]?.what}
      onClick={() => setChosen(chosen === id ? null : id)}
    >
      <strong>{title}</strong>
      {children}
    </button>
  );

  const vmCard = (name: string) => {
    const vm: VmOverview | undefined = reported.get(name);
    const place = placed.find((entry) => entry.vm === name);
    const scheduled = jobsOf(name);
    return (
      <article key={name} className="vm-box arch__vm" style={vmStyle(name)}>
        <header className="arch__vm-head">
          <h2>
            <VmIcon /> {name}
          </h2>
          <p>
            {whereRuns(place, machines.data)}
            {vmSize(place) && ` · ${vmSize(place)}`}
            {place && place.state !== "running" && place.state !== "unknown" && ` · ${place.state}`}
          </p>
        </header>
        {!vm && <p className="agent__nothing">No collector reports from here, so its agents are not known.</p>}
        {vm && (
          <>
            <h3>Agents</h3>
            <div className="arch__parts">
              {vm.agents.length === 0 && <p className="agent__nothing">None seen yet.</p>}
              {vm.agents.map((agent) => {
                const now = agentState(agent, vm.online);
                return part(
                  `${name}/${agent.agent}`,
                  agent.agent,
                  agentName(agent.agent),
                  <span className="part__state">
                    <StatusMark state={now.state} /> {now.text}
                  </span>,
                );
              })}
            </div>
            {(has("chrome-devtools", name) || has("agent-vault", name) || scheduled.length > 0) && (
              <>
                <h3>{place?.on === "separate" ? "Only on this machine" : "Only in this VM"}</h3>
                <div className="arch__parts">
                  {has("chrome-devtools", name) && part(`${name}/browser`, "browser", "Browser", <span>its own Chrome</span>)}
                  {has("agent-vault", name) && part(`${name}/memory`, "memory", "Memory", <span>its own notes</span>)}
                  {scheduled.length > 0 && part(`${name}/job`, "job", "Scheduled jobs", <span>{scheduled.map((job) => job.name).join(", ")}</span>)}
                </div>
              </>
            )}
            <h3 className="arch__out">Connects to the shared database</h3>
            <div className="arch__parts">
              {has("agent-db", name) && part(`${name}/agent-db`, "agent-db", "Database access", <span>reads and writes “agents”</span>)}
              {place?.reports && part(`${name}/collector`, "collector", "Collector", <span>reports to “agents_monitor”</span>)}
            </div>
          </>
        )}
      </article>
    );
  };

  const database = (name: string, purpose: string, vms: string[]) => {
    const found = machines.data.databases.find((entry) => entry.name === name);
    return part(
      name,
      name,
      name,
      <>
        <span>{purpose}</span>
        <span className="part__tags">
          {vms.map((vm) => (
            <MachineTag key={vm} vm={vm} />
          ))}
        </span>
        {found && found.collections.length > 0 && (
          <span className="part__fine">{found.collections.map((entry) => `${entry.name} ${whole(entry.count)}`).join(" · ")}</span>
        )}
      </>,
    );
  };

  const service = (id: string, vms: string[], use: string) =>
    vms.length > 0 &&
    part(
      id,
      id,
      INFO[id]?.title ?? id,
      <>
        <span>{use}</span>
        <span className="part__tags">
          {vms.map((vm) => (
            <MachineTag key={vm} vm={vm} />
          ))}
        </span>
      </>,
    );

  const shared = (
    <div className="arch__shared">
      <div className="arch__mongo" data-part="mongodb">
        <div className="arch__parts">
          {database("agents", "The agents' shared worklog and claims", users)}
          {database("agents_monitor", "What the agents do, for this dashboard", reporting)}
        </div>
        <h3>MongoDB {machines.data.mongodb}: one database server with two databases, shared by all agents</h3>
      </div>
      {part("dashboard", "dashboard", "Agent monitor", <span>this website, reads both databases</span>)}
    </div>
  );

  const here = placed.filter((vm) => vm.on === "host");
  const elsewhere = placed.filter((vm) => vm.on !== "host");
  const info = chosen ? INFO[chosen.split("/").pop() ?? ""] : undefined;
  const chosenVm = chosen?.includes("/") ? chosen.split("/")[0] : undefined;

  return (
    <>
      <header className="lead">
        <h1>Architecture</h1>
        <p>{summary(machines.data, users.length)}</p>
      </header>
      {machines.data.problem && <p className="hint hint--problem">The VMs could not be listed: {machines.data.problem}</p>}
      <div className="panel arch__info" role="status">
        {info ? (
          <>
            <h2>
              {info.title}
              {chosenVm && <MachineTag vm={chosenVm} />}
            </h2>
            <p>{info.what}</p>
            <p className="panel__note">Technology: {info.tech}</p>
          </>
        ) : (
          <>
            <h2>How to read this</h2>
            <p>A box inside another runs on it. Each VM has its own colour, the same on every page. Select a box to see what it does.</p>
            <p className="panel__note">Solid line: the agents read and write. Dashed line: the collector reports. Grey line: the dashboard reads.</p>
          </>
        )}
      </div>

      <div className="arch">
        <Wires wires={wires} chosen={chosen} />
        <section className="arch__net">
          <h3>On the internet</h3>
          <div className="arch__parts">
            {service("anthropic", withAgent("claude-code"), "the model of Claude Code")}
            {service("openai", withAgent("codex"), "the model of Codex")}
            {service("github", names.filter((vm) => has("agent-vault", vm)), "backup of the memories")}
            {service("gmail", names.filter((vm) => jobsOf(vm).some((job) => job.tools.includes("agent-mail"))), "the agents' mailbox")}
          </div>
        </section>
        {elsewhere.length > 0 && <ByMachine vms={elsewhere} render={(vms) => <div className="arch__vms">{vms.map((vm) => vmCard(vm.vm))}</div>} />}
        <HostFrame host={machines.data.host}>
          <div className="arch__vms">{here.map((vm) => vmCard(vm.vm))}</div>
          {shared}
        </HostFrame>
        <div className="arch__you">{part("you", "you", "You", <span>browser or phone</span>)}</div>
      </div>

      <section className="panel">
        <h2>All parts and their technology</h2>
        <table className="table">
          <thead>
            <tr>
              <th>Part</th>
              <th>Technology</th>
              <th>Runs</th>
              <th>What it does</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(INFO).map(([id, entry]) => (
              <tr key={id}>
                <td data-label="Part">
                  <strong>{entry.title}</strong>
                </td>
                <td data-label="Technology">{entry.tech}</td>
                <td data-label="Runs">{entry.runs}</td>
                <td data-label="What it does">{entry.what}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="panel__note">
          The VMs run on libvirt with QEMU/KVM. More on the <Link to="/tools">tools</Link> and the <Link to="/jobs">jobs</Link>.
        </p>
      </section>
    </>
  );
}
