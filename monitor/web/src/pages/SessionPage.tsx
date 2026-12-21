import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router";
import { api, ApiError, fresh, sessionName } from "../api";
import { MachineTag } from "../components/Machine";
import { StatusPill } from "../components/Status";
import { Transcript } from "../components/Transcript";
import { ago, agentName, dayTime, plural, tokens } from "../format";
import { useNow } from "../live";

export function SessionPage() {
  const { id = "" } = useParams();
  const now = useNow();
  const detail = useQuery({ queryKey: ["session", id], queryFn: () => api.session(id), refetchInterval: 15_000 });

  if (detail.isPending) return <p className="hint">Loading…</p>;
  if (detail.isError) {
    const missing = detail.error instanceof ApiError && detail.error.status === 404;
    return (
      <div className="empty">
        <h1>{missing ? "This session is not on record" : "The session could not be loaded"}</h1>
        <p>
          {missing ? "It may be older than the monitor keeps its records. " : `${detail.error.message} `}
          <Link to="/sessions">See all sessions</Link>
        </p>
      </div>
    );
  }

  const { session, parent, subagents } = detail.data;
  const used = session.tokens;
  return (
    <>
      <header className="session">
        <p className="session__path">
          <Link to="/sessions">Sessions</Link>
          {parent && (
            <>
              <span aria-hidden> / </span>
              <Link to={`/sessions/${encodeURIComponent(parent._id)}`}>{sessionName(parent)}</Link>
            </>
          )}
        </p>
        <h1>{sessionName(session)}</h1>
        <p className="session__state">
          <StatusPill status={session.status} now={now} />
          <span>last step {ago(session.last_event_at, now)}</span>
        </p>
        <dl className="facts-grid">
          <div>
            <dt>Agent</dt>
            <dd>
              {agentName(session.agent)} on <MachineTag vm={session.vm} />
              {session.subagent?.type ? `, subagent of type ${session.subagent.type}` : ""}
            </dd>
          </div>
          {session.model && (
            <div>
              <dt>Model</dt>
              <dd>{session.model}</dd>
            </div>
          )}
          {session.cwd && (
            <div>
              <dt>Directory</dt>
              <dd>
                <code>{session.cwd}</code>
                {session.git_branch ? ` on branch ${session.git_branch}` : ""}
              </dd>
            </div>
          )}
          <div>
            <dt>Started</dt>
            <dd>{dayTime(session.started_at)}</dd>
          </div>
          {used && (
            <div>
              <dt>Tokens</dt>
              <dd>
                {tokens(fresh(used))} in total: {tokens(used.output)} output, {tokens(used.input)} input, {tokens(used.cache_write)} written to
                the cache. Another {tokens(used.cache_read)} were read from the cache.
              </dd>
            </div>
          )}
        </dl>
        {subagents.length > 0 && (
          <details className="session__subagents">
            <summary>{plural(subagents.length, "subagent")}</summary>
            <ul>
              {subagents.map((sub) => (
                <li key={sub._id}>
                  <StatusPill status={sub.status} now={now} quiet />
                  <Link to={`/sessions/${encodeURIComponent(sub._id)}`}>{sessionName(sub)}</Link>
                  <span className="num">{tokens(fresh(sub.tokens))} tokens</span>
                </li>
              ))}
            </ul>
          </details>
        )}
      </header>
      <Transcript key={session._id} session={session} subagents={subagents} />
    </>
  );
}
