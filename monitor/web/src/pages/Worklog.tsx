import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { NavLink } from "react-router";
import { api, type Record_ } from "../api";
import { useParam } from "../components/Filters";
import { MachineTag } from "../components/Machine";
import { when } from "../format";
import { useNow } from "../live";

function text(value: unknown): string {
  if (value === null || value === undefined) return "";
  return typeof value === "string" ? value : JSON.stringify(value);
}

/** Whatever else an agent put into the document, beyond the columns of the table. */
function Extra({ record, shown }: { record: Record_; shown: string[] }) {
  const rest = Object.entries(record).filter(([field]) => !shown.includes(field));
  if (rest.length === 0) return null;
  return (
    <dl className="extra">
      {rest.map(([field, value]) => (
        <div key={field}>
          <dt>{field}</dt>
          <dd>{text(value)}</dd>
        </div>
      ))}
    </dl>
  );
}

function useSearch(): [string, string, (value: string) => void] {
  const [q, setQ] = useParam("q");
  const [typed, setTyped] = useState(q);
  useEffect(() => {
    if (typed === q) return;
    const timer = window.setTimeout(() => setQ(typed), 300);
    return () => window.clearTimeout(timer);
  });
  return [q, typed, setTyped];
}

function Tabs() {
  return (
    <nav className="segments" aria-label="Which records">
      <NavLink to="/worklog" end>
        Worklog
      </NavLink>
      <NavLink to="/worklog/claims">Claims</NavLink>
    </nav>
  );
}

export function Worklog() {
  const now = useNow();
  const [q, typed, setTyped] = useSearch();
  const [older, setOlder] = useState<{ entries: Record_[]; more: boolean } | null>(null);
  useEffect(() => setOlder(null), [q]);
  const first = useQuery({ queryKey: ["worklog", q], queryFn: () => api.worklog({ q, limit: 200 }), placeholderData: keepPreviousData });
  const entries = [...(first.data?.entries ?? []), ...(older?.entries ?? [])];
  const more = older ? older.more : first.data?.more;
  const showOlder = async () => {
    const last = entries[entries.length - 1];
    if (!last?.ts) return;
    const page = await api.worklog({ q, limit: 200, before: last.ts });
    setOlder((current) => ({ entries: [...(current?.entries ?? []), ...page.entries], more: page.more }));
  };

  return (
    <>
      <header className="lead lead--row">
        <h1>Worklog</h1>
        <Tabs />
      </header>
      <p className="lead__text">What the agents wrote down after finishing something, newest first.</p>
      <div className="filters">
        <label className="pick pick--wide">
          <span>Search</span>
          <input type="search" value={typed} placeholder="Summary, project, agent or VM" onChange={(event) => setTyped(event.target.value)} />
        </label>
      </div>
      {first.isPending && <p className="hint">Loading…</p>}
      {first.isError && <p className="hint hint--problem">{first.error.message}</p>}
      {first.isSuccess && entries.length === 0 && (
        <p className="hint">{q ? "No entry matches this search." : "The worklog is empty. Agents add to it with agent-db."}</p>
      )}
      {entries.length > 0 && (
        <table className="table">
          <thead>
            <tr>
              <th>When</th>
              <th>Agent</th>
              <th>Project</th>
              <th>What was done</th>
            </tr>
          </thead>
          <tbody>
            {entries.map((entry) => (
              <tr key={entry._id}>
                <td data-label="When" className="nowrap">{when(entry.ts, now)}</td>
                <td data-label="Agent">
                  {text(entry.agent)}
                  <span className="table__sub"><MachineTag vm={text(entry.vm)} /></span>
                </td>
                <td data-label="Project">{text(entry.project)}</td>
                <td data-label="What was done">
                  {text(entry.summary)}
                  <Extra record={entry} shown={["_id", "ts", "agent", "vm", "project", "summary"]} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {more && entries.length > 0 && (
        <button type="button" className="button" onClick={() => void showOlder()}>
          Show older entries
        </button>
      )}
    </>
  );
}

export function Claims() {
  const now = useNow();
  const [q, typed, setTyped] = useSearch();
  const claims = useQuery({ queryKey: ["claims", q], queryFn: () => api.claims({ q }), placeholderData: keepPreviousData });
  const list = claims.data?.claims ?? [];
  return (
    <>
      <header className="lead lead--row">
        <h1>Claims</h1>
        <Tabs />
      </header>
      <p className="lead__text">What an agent has reserved for itself, so that no second agent starts on the same thing.</p>
      <div className="filters">
        <label className="pick pick--wide">
          <span>Search</span>
          <input type="search" value={typed} placeholder="Claim, agent or VM" onChange={(event) => setTyped(event.target.value)} />
        </label>
      </div>
      {claims.isPending && <p className="hint">Loading…</p>}
      {claims.isError && <p className="hint hint--problem">{claims.error.message}</p>}
      {claims.isSuccess && list.length === 0 && <p className="hint">{q ? "No claim matches this search." : "Nothing is claimed at the moment."}</p>}
      {list.length > 0 && (
        <table className="table">
          <thead>
            <tr>
              <th>Claimed</th>
              <th>By</th>
              <th>Since</th>
            </tr>
          </thead>
          <tbody>
            {list.map((claim) => (
              <tr key={claim._id}>
                <td data-label="Claimed">
                  {claim._id}
                  <Extra record={claim} shown={["_id", "ts", "agent", "vm"]} />
                </td>
                <td data-label="By">
                  {text(claim.agent)}
                  <span className="table__sub"><MachineTag vm={text(claim.vm)} /></span>
                </td>
                <td data-label="Since" className="nowrap">{when(claim.ts, now)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  );
}
