import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { api, sessionName, type AgentOverview, type Session, type VmOverview } from "../api";
import { ByMachine, useMachines, VmIcon, vmSize, vmStyle, whereRuns } from "../components/Machine";
import { Screen } from "../components/Screen";
import { Spark } from "../components/Spark";
import { StatusMark, StatusPill } from "../components/Status";
import { ago, agentName, plain, plural, span, tokens } from "../format";
import { useNow } from "../live";

export function useOverview() {
  return useQuery({ queryKey: ["overview"], queryFn: api.overview, refetchInterval: 15_000, placeholderData: keepPreviousData });
}

function sessionLink(session: Session): string {
  return `/sessions/${encodeURIComponent(session._id)}`;
}

function SessionLine({ session, now }: { session: Session; now: number }) {
  const state = session.status?.state;
  // An agent that stopped is best described by what it said last; one that works, by what it does.
  const detail = state === "waiting" ? session.last_message || session.last_action : session.last_action || session.last_message;
  const said = state === "waiting" && Boolean(session.last_message);
  return (
    <li className="task">
      <div className="task__state">
        <StatusPill status={session.status} now={now} />
        <span className="task__age">last step {ago(session.last_event_at, now)}</span>
      </div>
      <Link className="task__name" to={sessionLink(session)}>
        {sessionName(session)}
      </Link>
      {detail && <p className={said ? "task__detail" : "task__detail task__detail--action"}>{said ? plain(detail) : detail}</p>}
      {Boolean(session.subagents) && (
        <p className="task__subagents">
          {plural(session.subagents ?? 0, "subagent")}
          {session.subagents_active ? `, ${session.subagents_active} at work` : ""}
        </p>
      )}
    </li>
  );
}

function AgentBlock({ agent, vm, now }: { agent: AgentOverview; vm: VmOverview; now: number }) {
  const lastHour = agent.spark.reduce((sum, value) => sum + value, 0);
  let nothing = "";
  if (agent.sessions.length === 0) {
    if (!agent.collected) nothing = agent.running ? "Running. This version does not follow its steps." : "Not running.";
    else if (agent.running) nothing = "Running, with no steps logged yet.";
    else nothing = "No session in the last two days.";
  }
  const limits = agent.agent === "codex" ? vm.limits.codex : undefined;
  const tight = [limits?.primary, limits?.secondary].filter((limit) => limit && limit.used_percent >= 70);
  return (
    <section className="agent">
      <header className="agent__head">
        <h3>{agentName(agent.agent)}</h3>
        {agent.collected && (
          <p className="agent__tokens">
            <Spark values={agent.spark} />
            <span>
              <strong>{tokens(lastHour)}</strong> tokens in the last hour
            </span>
          </p>
        )}
      </header>
      {nothing ? (
        <p className="agent__nothing">{nothing}</p>
      ) : (
        <ul className="tasks">
          {agent.sessions.map((session) => (
            <SessionLine key={session._id} session={session} now={now} />
          ))}
        </ul>
      )}
      {tight.length > 0 && (
        <p className="agent__limit">
          <StatusMark state="blocked" />
          Subscription limit {Math.round(Math.max(...tight.map((limit) => limit?.used_percent ?? 0)))}% used.{" "}
          <Link to="/usage">See the limits</Link>
        </p>
      )}
    </section>
  );
}

function VmPanel({ vm, now }: { vm: VmOverview; now: number }) {
  const memory = vm.mem?.total_mb && vm.mem.available_mb !== undefined ? Math.round((1 - vm.mem.available_mb / vm.mem.total_mb) * 100) : null;
  const machines = useMachines().data;
  const placed = machines?.vms.find((entry) => entry.vm === vm.vm);
  return (
    <article className="vm vm-box" style={vmStyle(vm.vm)}>
      <header className="vm__head">
        <h2>
          <VmIcon /> {vm.vm}
        </h2>
        <p className="vm__where">
          {whereRuns(placed, machines)}
          {vmSize(placed) && `, ${vmSize(placed)}`}
        </p>
        {vm.online ? (
          <ul className="facts">
            {vm.load?.[0] !== undefined && <li>load {vm.load[0].toFixed(2)}</li>}
            {memory !== null && <li>memory {memory}% used</li>}
            <li title={vm.collector ? `Collector ${vm.collector}` : undefined}>reported {ago(vm.seen_at, now)}</li>
          </ul>
        ) : (
          <p className="vm__offline">
            <StatusMark state="offline" />
            The collector has not reported for {vm.seen_at ? span(now - Date.parse(vm.seen_at)) : "a while"}. What follows is the last known state.
          </p>
        )}
      </header>
      <div className="vm__body">
        <Link className="vm__screen" to={`/screens/${encodeURIComponent(vm.vm)}`} aria-label={`Open the screen of ${vm.vm}`}>
          <Screen vm={vm.vm} width={480} every={5000} />
        </Link>
        <div className="vm__agents">
          {vm.agents.length === 0 && <p className="agent__nothing">No agent has been seen in this VM yet.</p>}
          {vm.agents.map((agent) => (
            <AgentBlock key={agent.agent} agent={agent} vm={vm} now={now} />
          ))}
        </div>
      </div>
    </article>
  );
}

/** One sentence that says how things stand: "2 working, 1 waiting for you". */
function headline(vms: VmOverview[]): string {
  const counts = { working: 0, blocked: 0, waiting: 0 };
  for (const vm of vms) {
    if (!vm.online) continue;
    for (const agent of vm.agents) {
      for (const session of agent.sessions) {
        const state = session.status?.state;
        if (state === "working" || state === "blocked" || state === "waiting") counts[state] += 1;
      }
    }
  }
  const parts = [
    counts.working ? `${counts.working} working` : "",
    counts.blocked ? `${counts.blocked} held up` : "",
    counts.waiting ? `${counts.waiting} waiting for you` : "",
  ].filter(Boolean);
  return parts.length ? parts.join(", ") : "No agent is at work";
}

export function Overview() {
  const overview = useOverview();
  const now = useNow();
  if (overview.isPending) return <p className="hint">Loading…</p>;
  if (overview.isError) return <p className="hint hint--problem">{overview.error.message}</p>;
  const { vms } = overview.data;
  if (vms.length === 0) {
    return (
      <div className="empty">
        <h1>No VM reports yet</h1>
        <p>
          A VM shows up here once its collector runs. On the host, in the repository, run{" "}
          <code>./setup-host-monitor.sh --add-vm NAME</code>.
        </p>
      </div>
    );
  }
  return (
    <>
      <header className="lead">
        <h1>{headline(vms)}</h1>
        <p>Each state is an estimate, read from the agent's log and the VM's process list.</p>
      </header>
      <ByMachine vms={vms} render={(group) => group.map((vm) => <VmPanel key={vm.vm} vm={vm} now={now} />)} />
    </>
  );
}
