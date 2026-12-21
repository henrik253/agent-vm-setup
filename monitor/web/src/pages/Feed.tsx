import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router";
import { api, sessionName, type Kind, type Label, type Step } from "../api";
import { KIND_NAMES, KindMark, useParam, WhereFilters } from "../components/Filters";
import { MachineTag } from "../components/Machine";
import { agentName, plain, when } from "../format";
import { useLive, useNow } from "../live";
import { useOverview } from "./Overview";

const KINDS: { key: Kind; label: string }[] = [
  { key: "prompt", label: "Prompts" },
  { key: "message", label: "Messages" },
  { key: "tool_call", label: "Tool calls" },
  { key: "tool_result", label: "Tool results" },
  { key: "status", label: "Status" },
  { key: "error", label: "Errors" },
];
const DEFAULT_KINDS = "prompt,message,tool_call,status,error";
const KEEP = 800;

export function Feed() {
  const overview = useOverview();
  const queries = useQueryClient();
  const now = useNow();
  const [vm, setVm] = useParam("vm");
  const [agent, setAgent] = useParam("agent");
  const [kindList, setKindList] = useParam("kinds", DEFAULT_KINDS);
  const kinds = useMemo(() => new Set(kindList.split(",").filter(Boolean)), [kindList]);
  const filterKey = `${vm}|${agent}|${kindList}`;

  const first = useQuery({
    queryKey: ["feed", vm, agent, kindList],
    queryFn: () => api.feed({ vm, agent, kind: kindList, limit: 200 }),
    staleTime: 60_000,
  });

  const [arrived, setArrived] = useState<Step[]>([]);
  const [held, setHeld] = useState<Step[]>([]);
  const [older, setOlder] = useState<{ steps: Step[]; more: boolean } | null>(null);
  const [labels, setLabels] = useState<Record<string, Label>>({});
  const [paused, setPaused] = useState(false);
  const asked = useRef(new Set<string>());

  useEffect(() => {
    setArrived([]);
    setHeld([]);
    setOlder(null);
  }, [filterKey]);

  useEffect(() => {
    if (first.data) setLabels((known) => ({ ...known, ...first.data.sessions }));
  }, [first.data]);

  useLive((message) => {
    if (message.type !== "event") return;
    const step = message.event;
    if ((vm && step.vm !== vm) || (agent && step.agent !== agent) || !kinds.has(step.kind)) return;
    if (paused) setHeld((list) => [step, ...list].slice(0, KEEP));
    else setArrived((list) => [step, ...list].slice(0, KEEP));
    // A session that started after the page loaded: ask once what it is called.
    if (!(step.session in labels) && !asked.current.has(step.session)) {
      asked.current.add(step.session);
      queries
        .fetchQuery({ queryKey: ["session", step.session], queryFn: () => api.session(step.session), staleTime: 30_000 })
        .then((detail) => setLabels((known) => ({ ...known, [step.session]: { title: sessionName(detail.session), parent: detail.session.parent } })))
        .catch(() => undefined);
    }
  });

  const steps = useMemo(() => {
    const seen = new Set<string>();
    return [...arrived, ...(first.data?.events ?? []), ...(older?.steps ?? [])].filter((step) => {
      if (seen.has(step._id)) return false;
      seen.add(step._id);
      return true;
    });
  }, [arrived, first.data, older]);

  const resume = () => {
    setArrived((list) => [...held, ...list].slice(0, KEEP));
    setHeld([]);
    setPaused(false);
  };

  const toggleKind = (kind: string) => {
    const next = new Set(kinds);
    if (next.has(kind)) next.delete(kind);
    else next.add(kind);
    setKindList(KINDS.map((entry) => entry.key).filter((key) => next.has(key)).join(",") || DEFAULT_KINDS);
  };

  const more = older ? older.more : first.data?.more;
  const showOlder = async () => {
    const last = steps[steps.length - 1];
    if (!last) return;
    const page = await api.feed({ vm, agent, kind: kindList, before: last.ts, limit: 200 });
    setLabels((known) => ({ ...known, ...page.sessions }));
    setOlder((current) => ({ steps: [...(current?.steps ?? []), ...page.events], more: page.more }));
  };

  return (
    <>
      <header className="lead lead--row">
        <h1>Live feed</h1>
        <button type="button" className="button" onClick={() => (paused ? resume() : setPaused(true))}>
          {paused ? (held.length ? `Resume and show ${held.length} new` : "Resume") : "Pause"}
        </button>
      </header>
      <div className="filters">
        <WhereFilters overview={overview.data} vm={vm} setVm={setVm} agent={agent} setAgent={setAgent} />
        <div className="chips" role="group" aria-label="Kinds of steps shown">
          {KINDS.map((entry) => (
            <button key={entry.key} type="button" className="chip" aria-pressed={kinds.has(entry.key)} onClick={() => toggleKind(entry.key)}>
              {entry.label}
            </button>
          ))}
        </div>
      </div>

      {first.isPending && <p className="hint">Loading…</p>}
      {first.isError && <p className="hint hint--problem">{first.error.message}</p>}
      {first.isSuccess && steps.length === 0 && <p className="hint">Nothing here yet. Steps appear as soon as an agent does something.</p>}

      <ol className="feed">
        {steps.map((step) => {
          const label = labels[step.session];
          return (
            <li key={step._id} className="feed__row" data-kind={step.kind}>
              <time dateTime={step.ts}>{when(step.ts, now)}</time>
              <span className="feed__who">
                {agentName(step.agent)} <MachineTag vm={step.vm} />
              </span>
              <span className="feed__what" title={KIND_NAMES[step.kind]}>
                <KindMark kind={step.kind} />
                <span>{(step.kind === "message" || step.kind === "prompt" ? plain(step.summary) : step.summary) || KIND_NAMES[step.kind]}</span>
              </span>
              <Link className="feed__session" to={`/sessions/${encodeURIComponent(step.session)}`}>
                {label?.title || "Open the session"}
              </Link>
            </li>
          );
        })}
      </ol>
      {more && steps.length > 0 && (
        <button type="button" className="button" onClick={() => void showOlder()}>
          Show older steps
        </button>
      )}
    </>
  );
}
