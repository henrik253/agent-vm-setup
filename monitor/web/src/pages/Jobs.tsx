import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { api, sessionName, type Job, type JobInVm } from "../api";
import { MachineTag } from "../components/Machine";
import { StatusMark, StatusPill } from "../components/Status";
import { ago, agentName, dayTime, span } from "../format";
import { useNow } from "../live";

function until(time: string | null, now: number): string {
  if (!time) return "";
  const then = Date.parse(time);
  return then > now ? `in ${span(then - now)}` : "due now";
}

/** How the last run ended, as systemd tells it. */
function LastResult({ place }: { place: JobInVm }) {
  if (place.running) {
    return (
      <span className="catalog__state">
        <StatusMark state="working" /> running now
      </span>
    );
  }
  if (!place.last_run) return <span className="table__sub">no run yet</span>;
  const good = place.last_result === "success";
  return (
    <span className="catalog__state">
      <StatusMark state={good ? "ended" : "offline"} />
      {good ? "succeeded" : `failed (${place.last_result ?? "?"}${place.exit_status ? `, exit ${place.exit_status}` : ""})`}
    </span>
  );
}

function JobPanel({ job, now }: { job: Job; now: number }) {
  return (
    <section className="panel catalog">
      <header className="catalog__head">
        <h2>
          {job.title ?? job.name} <code>{job.name}</code>
        </h2>
        <span className="catalog__kind">{job.schedule_text ?? job.schedule}</span>
      </header>
      <dl className="catalog__facts">
        <div>
          <dt>Agent</dt>
          <dd>{job.prompt ? agentName(job.agent) : "none, a program"}</dd>
        </div>
        <div>
          <dt>Tools</dt>
          <dd>{job.tools.length ? job.tools.join(", ") : "none"}, nothing else</dd>
        </div>
        <div>
          <dt>Schedule</dt>
          <dd>
            <code>{job.schedule}</code>
            {job.timeout_minutes ? `, stopped after ${job.timeout_minutes} min` : ""}
          </dd>
        </div>
      </dl>

      {job.vms.length === 0 ? (
        <p className="hint">
          {job.everywhere ? (
            <>No VM runs this job yet. Every VM gets it with its next update, or with <code>./setup-agent-vm.sh</code>.</>
          ) : (
            <>
              No VM runs this job. In the VM that should: <code>AGENT_JOBS="{job.name}" ./setup-agent-vm.sh</code>
            </>
          )}
        </p>
      ) : (
        <div className="scroll">
          <table className="table table--figures">
            <thead>
              <tr>
                <th>VM</th>
                <th>Next run</th>
                <th>Last run</th>
                <th>Result</th>
              </tr>
            </thead>
            <tbody>
              {job.vms.map((place) => (
                <tr key={place.vm}>
                  <td data-label="VM">
                    <MachineTag vm={place.vm} />
                    {!place.online && <span className="table__sub">not reporting; last known state</span>}
                  </td>
                  <td data-label="Next run">
                    {place.scheduled ? (
                      <>
                        {until(place.next_run, now)}
                        <span className="table__sub">{dayTime(place.next_run)}</span>
                      </>
                    ) : (
                      <span className="catalog__state">
                        <StatusMark state="offline" /> timer off
                      </span>
                    )}
                  </td>
                  <td data-label="Last run">{ago(place.last_run, now)}</td>
                  <td data-label="Result">
                    <LastResult place={place} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <h3 className="catalog__sub">Latest runs</h3>
      {!job.prompt ? (
        <p className="hint">
          This job is a program, <code>{job.first}</code>, and starts no agent. The table above says how its last run ended.
        </p>
      ) : job.runs.length === 0 ? (
        <p className="hint">No run has been logged yet.</p>
      ) : (
        <ul className="catalog__calls">
          {job.runs.map((run) => (
            <li key={run._id}>
              <span className="catalog__run">
                <StatusPill status={run.status} now={now} />
                <span className="table__sub">
                  <MachineTag vm={run.vm} /> · {ago(run.started_at ?? run.last_event_at, now)}
                </span>
              </span>
              <Link to={`/sessions/${encodeURIComponent(run._id)}`}>{run.last_message || sessionName(run)}</Link>
            </li>
          ))}
        </ul>
      )}

      {job.prompt && (
        <details className="catalog__more">
          <summary>What the agent is told</summary>
          {job.first && (
            <p className="hint">
              First the program <code>{job.first}</code> looks for work. If there is none, no agent starts.
            </p>
          )}
          <pre className="catalog__prompt">{job.prompt}</pre>
        </details>
      )}
    </section>
  );
}

export function Jobs() {
  const now = useNow();
  const jobs = useQuery({ queryKey: ["jobs"], queryFn: api.jobs, refetchInterval: 30_000, placeholderData: keepPreviousData });
  if (jobs.isPending) return <p className="hint">Loading…</p>;
  if (jobs.isError) return <p className="hint hint--problem">{jobs.error.message}</p>;
  const data = jobs.data;
  return (
    <>
      <header className="lead">
        <h1>Jobs</h1>
      </header>
      <p className="lead__text">
        Agent runs on a schedule, from <code>jobs/registry.json</code>. Each run is an agent session without a person, limited to the
        job's tools; open a run to see every step.
      </p>
      {data.problem && <p className="hint hint--problem">{data.problem}</p>}
      {data.unlisted.length > 0 && (
        <section className="panel panel--warning">
          <h2>
            <StatusMark state="waiting" /> Scheduled, but not in the catalog
          </h2>
          <ul>
            {data.unlisted.map((job) => (
              <li key={`${job.vm}|${job.name}`}>
                <code>{job.name}</code> on <MachineTag vm={job.vm} />
              </li>
            ))}
          </ul>
        </section>
      )}
      {data.jobs.length === 0 && !data.problem && <p className="hint">The catalog lists no jobs.</p>}
      {data.jobs.map((job) => (
        <JobPanel key={job.name} job={job} now={now} />
      ))}
    </>
  );
}
