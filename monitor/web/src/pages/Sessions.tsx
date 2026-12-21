import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link } from "react-router";
import { api, fresh, sessionName, type Session } from "../api";
import { Pick, useParam, WhereFilters } from "../components/Filters";
import { MachineTag } from "../components/Machine";
import { StatusPill } from "../components/Status";
import { ago, agentName, plural, shortPath, tokens } from "../format";
import { useNow } from "../live";
import { useOverview } from "./Overview";

const STATES = [
  { key: "", label: "Any state" },
  { key: "working", label: "Working" },
  { key: "blocked", label: "Held up" },
  { key: "waiting", label: "Waiting for you" },
  { key: "working,blocked,waiting", label: "Running" },
  { key: "quiet", label: "No activity" },
  { key: "ended", label: "Ended" },
];

export function Sessions() {
  const overview = useOverview();
  const now = useNow();
  const [vm, setVm] = useParam("vm");
  const [agent, setAgent] = useParam("agent");
  const [state, setState] = useParam("state");
  const [q, setQ] = useParam("q");
  const [typed, setTyped] = useState(q);
  const [older, setOlder] = useState<{ sessions: Session[]; more: boolean; next: string | null } | null>(null);
  const filterKey = `${vm}|${agent}|${state}|${q}`;

  // Search while typing, a moment after the last key.
  useEffect(() => {
    if (typed === q) return;
    const timer = window.setTimeout(() => setQ(typed), 300);
    return () => window.clearTimeout(timer);
  });
  useEffect(() => setOlder(null), [filterKey]);

  const first = useQuery({
    queryKey: ["sessions", vm, agent, state, q],
    queryFn: () => api.sessions({ vm, agent, state, q, limit: 100 }),
    placeholderData: keepPreviousData,
    refetchInterval: 30_000,
  });

  const seen = new Set<string>();
  const sessions = [...(first.data?.sessions ?? []), ...(older?.sessions ?? [])].filter((session) => !seen.has(session._id) && seen.add(session._id));
  const more = older ? older.more : first.data?.more;
  const showOlder = async () => {
    // The filter by state is applied after a page is read, so a page can hold fewer
    // rows than were looked at: continue from where the server stopped looking.
    const before = older ? older.next : first.data?.next;
    if (!before) return;
    const page = await api.sessions({ vm, agent, state, q, limit: 100, before });
    setOlder((current) => ({ sessions: [...(current?.sessions ?? []), ...page.sessions], more: page.more, next: page.next }));
  };

  return (
    <>
      <header className="lead">
        <h1>Sessions</h1>
      </header>
      <div className="filters">
        <label className="pick pick--wide">
          <span>Search</span>
          <input type="search" value={typed} placeholder="Title, prompt or directory" onChange={(event) => setTyped(event.target.value)} />
        </label>
        <WhereFilters overview={overview.data} vm={vm} setVm={setVm} agent={agent} setAgent={setAgent} />
        <Pick label="State" value={state} onChange={setState}>
          {STATES.map((entry) => (
            <option key={entry.key} value={entry.key}>
              {entry.label}
            </option>
          ))}
        </Pick>
      </div>

      {first.isPending && <p className="hint">Loading…</p>}
      {first.isError && <p className="hint hint--problem">{first.error.message}</p>}
      {first.isSuccess && sessions.length === 0 && (
        <p className="hint">{q || vm || agent || state ? "No session matches these filters." : "No session has been recorded yet."}</p>
      )}

      {sessions.length > 0 && (
        <table className="table table--sessions" data-stale={first.isPlaceholderData || undefined}>
          <thead>
            <tr>
              <th>State</th>
              <th>Session</th>
              <th>Agent</th>
              <th>Last step</th>
              <th className="num">Tokens</th>
            </tr>
          </thead>
          <tbody>
            {sessions.map((session) => (
              <tr key={session._id}>
                <td data-label="State">
                  <StatusPill status={session.status} now={now} quiet />
                </td>
                <td data-label="Session">
                  <Link className="table__main" to={`/sessions/${encodeURIComponent(session._id)}`}>
                    {sessionName(session)}
                  </Link>
                  <span className="table__sub">
                    {session.cwd && <code>{shortPath(session.cwd)}</code>}
                    {Boolean(session.subagents) && <span>{plural(session.subagents ?? 0, "subagent")}</span>}
                  </span>
                </td>
                <td data-label="Agent">
                  {agentName(session.agent)}
                  <span className="table__sub"><MachineTag vm={session.vm} /></span>
                </td>
                <td data-label="Last step">{ago(session.last_event_at, now)}</td>
                <td data-label="Tokens" className="num" title="Without what was read from the cache">
                  {tokens(fresh(session.tokens))}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {more && (
        <button type="button" className="button" onClick={() => void showOlder()}>
          Show older sessions
        </button>
      )}
    </>
  );
}
