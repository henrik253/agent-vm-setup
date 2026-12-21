import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { api, type Tool, type Tools as ToolsData } from "../api";
import { MachineTag } from "../components/Machine";
import { StatusMark } from "../components/Status";
import { ago, agentName, plural, whole } from "../format";
import { useNow } from "../live";

const KIND: Record<string, string> = { mcp: "Tool (MCP)", command: "Command" };

const PLACES: Record<string, string> = { command: "installed", jobs: "scheduled jobs only" };

function where(agents: string[]): string {
  if (agents.length === 0) return "";
  return agents.map((agent) => PLACES[agent] ?? agentName(agent)).join(", ");
}

/** Agents whose sessions have a tool that is meant for jobs only. */
function misplaced(tool: Tool, agents: string[]): string[] {
  return tool.scope === "jobs" ? agents.filter((agent) => !(agent in PLACES)) : [];
}

function ToolPanel({ tool, vms, now }: { tool: Tool; vms: string[]; now: number }) {
  const usage = new Map(tool.usage.map((row) => [`${row.vm}|${row.agent}`, row]));
  return (
    <section className="panel catalog">
      <header className="catalog__head">
        <h2>
          {tool.title ?? tool.name} <code>{tool.name}</code>
        </h2>
        <span className="catalog__kind">{KIND[tool.kind] ?? tool.kind}</span>
      </header>
      {tool.summary && <p>{tool.summary}</p>}
      <dl className="catalog__facts">
        {tool.access && (
          <div>
            <dt>Access</dt>
            <dd>{tool.access}</dd>
          </div>
        )}
        {tool.agents && (
          <div>
            <dt>For</dt>
            <dd>
              {tool.scope === "jobs" ? "Scheduled jobs of " : ""}
              {tool.agents.map(agentName).join(", ")}
            </dd>
          </div>
        )}
        {tool.source && (
          <div>
            <dt>Source</dt>
            <dd>{tool.source}</dd>
          </div>
        )}
        <div>
          <dt>Used</dt>
          <dd>{tool.calls ? `${plural(tool.calls, "call")} in 7 days, last ${ago(tool.last_used, now)}` : "not in the last 7 days"}</dd>
        </div>
      </dl>
      {vms.length > 0 && (
        <div className="scroll">
          <table className="table table--figures">
            <thead>
              <tr>
                <th>VM</th>
                <th>Installed for</th>
                <th className="num">Calls, 7 days</th>
                <th>Last call</th>
              </tr>
            </thead>
            <tbody>
              {vms.map((vm) => {
                const agents = tool.installed[vm] ?? [];
                const open = misplaced(tool, agents);
                const rows = [...usage.values()].filter((row) => row.vm === vm);
                const calls = rows.reduce((sum, row) => sum + row.calls, 0);
                const last = rows.map((row) => row.last).sort().pop();
                return (
                  <tr key={vm}>
                    <td data-label="VM"><MachineTag vm={vm} /></td>
                    <td data-label="Installed for">
                      {open.length > 0 ? (
                        <span className="catalog__state">
                          <StatusMark state="offline" /> also open to {open.map(agentName).join(" and ")}: run setup-agent-vm.sh
                        </span>
                      ) : agents.length ? (
                        where(agents)
                      ) : (
                        <span className="catalog__missing">
                          <StatusMark state="ended" /> not installed
                        </span>
                      )}
                    </td>
                    <td data-label="Calls" className="num">
                      {whole(calls)}
                      {rows.length > 1 && <span className="table__sub">{rows.map((row) => `${agentName(row.agent)} ${whole(row.calls)}`).join(", ")}</span>}
                    </td>
                    <td data-label="Last call">{last ? ago(last, now) : ""}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {tool.recent.length > 0 && (
        <details className="catalog__more">
          <summary>Latest calls</summary>
          <ul className="catalog__calls">
            {tool.recent.map((call) => (
              <li key={call._id}>
                <span className="table__sub">
                  {ago(call.ts, now)} · {agentName(call.agent)} on <MachineTag vm={call.vm} />
                </span>
                <Link to={`/sessions/${encodeURIComponent(call.session)}`}>{call.summary || tool.name}</Link>
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}

function vmsOf(data: ToolsData): string[] {
  return [...new Set([...data.reporting, ...data.tools.flatMap((tool) => Object.keys(tool.installed))])].sort();
}

export function Tools() {
  const now = useNow();
  const tools = useQuery({ queryKey: ["tools"], queryFn: api.tools, refetchInterval: 30_000, placeholderData: keepPreviousData });
  if (tools.isPending) return <p className="hint">Loading…</p>;
  if (tools.isError) return <p className="hint hint--problem">{tools.error.message}</p>;
  const data = tools.data;
  const vms = vmsOf(data);
  return (
    <>
      <header className="lead">
        <h1>Tools</h1>
      </header>
      <p className="lead__text">
        The tools the agents get beyond their own, from <code>tools/registry.json</code>. Each one is installed in the VMs by{" "}
        <code>setup-agent-vm.sh</code>; the calls are counted from the agents' logs.
      </p>
      {data.problem && <p className="hint hint--problem">{data.problem}</p>}
      {data.reporting.length === 0 && vms.length > 0 && (
        <p className="hint">No VM reports its tools yet. That starts with collector 0.2.0: on the host, run setup-host-monitor.sh --add-vm for each VM.</p>
      )}
      {data.unlisted.length > 0 && (
        <section className="panel panel--warning">
          <h2>
            <StatusMark state="waiting" /> Installed, but not in the catalog
          </h2>
          <p>Added by hand or left over. Add them to tools/registry.json, or remove them from the VM.</p>
          <ul>
            {data.unlisted.map((tool) => (
              <li key={tool.name}>
                <code>{tool.name}</code>:{" "}
                {Object.entries(tool.installed)
                  .map(([vm, agents]) => `${vm} (${where(agents)})`)
                  .join(", ")}
              </li>
            ))}
          </ul>
        </section>
      )}
      {data.tools.map((tool) => (
        <ToolPanel key={tool.name} tool={tool} vms={vms} now={now} />
      ))}
    </>
  );
}
