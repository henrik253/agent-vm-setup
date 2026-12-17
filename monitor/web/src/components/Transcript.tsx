import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router";
import { api, ApiError, sessionName, type Session, type Step } from "../api";
import { clock, elapsed, span } from "../format";
import { useLive, useNow } from "../live";
import { Prose } from "./Prose";
import { StatusPill } from "./Status";

const PAGE = 300;

type Row =
  | { type: "step"; key: string; step: Step }
  | { type: "tool"; key: string; call?: Step; result?: Step };

/** A tool call and its result belong together, wherever the result arrives. */
function rows(steps: Step[]): Row[] {
  const list: Row[] = [];
  const open = new Map<string, Extract<Row, { type: "tool" }>>();
  for (const step of steps) {
    const id = step.tool?.id;
    if (step.kind === "tool_call") {
      const row = { type: "tool" as const, key: step._id, call: step };
      if (id) open.set(id, row);
      list.push(row);
    } else if (step.kind === "tool_result") {
      const row = id ? open.get(id) : undefined;
      if (row && !row.result) row.result = step;
      else list.push({ type: "tool", key: step._id, result: step });
    } else {
      list.push({ type: "step", key: step._id, step });
    }
  }
  return list;
}

/** The steps of one session: the newest page first, earlier ones on request, new ones as they happen. */
function useSteps(sessionId: string) {
  const [steps, setSteps] = useState<Step[]>([]);
  const [earlier, setEarlier] = useState(false);
  const [phase, setPhase] = useState<"loading" | "ready" | "failed">("loading");
  const [problem, setProblem] = useState("");
  const known = useRef<Step[]>([]);
  const busy = useRef(false);
  const again = useRef(false);

  const merge = useCallback((more: Step[], replace = false) => {
    const byId = new Map<string, Step>();
    for (const step of replace ? more : [...known.current, ...more]) byId.set(step._id, step);
    known.current = [...byId.values()].sort((a, b) => a.seq - b.seq);
    setSteps(known.current);
  }, []);

  useEffect(() => {
    let cancelled = false;
    known.current = [];
    setSteps([]);
    setPhase("loading");
    api.steps(sessionId, { limit: PAGE }).then(
      (page) => {
        if (cancelled) return;
        merge(page.events, true);
        setEarlier(page.more_before);
        setPhase("ready");
      },
      (error: unknown) => {
        if (cancelled) return;
        setProblem(error instanceof ApiError ? error.message : "The steps could not be loaded.");
        setPhase("failed");
      },
    );
    return () => {
      cancelled = true;
    };
  }, [sessionId, merge]);

  const fetchNewer = useCallback(async () => {
    if (busy.current) {
      again.current = true;
      return;
    }
    busy.current = true;
    try {
      do {
        again.current = false;
        let more = true;
        while (more) {
          const last = known.current[known.current.length - 1];
          const page = await api.steps(sessionId, { after: last ? last.seq : -1, limit: PAGE });
          if (page.events.length) merge(page.events);
          more = page.more_after;
        }
      } while (again.current);
    } catch {
      // The next live message or the timer tries again.
    } finally {
      busy.current = false;
    }
  }, [sessionId, merge]);

  useLive((message) => {
    if (phase !== "ready") return;
    if (message.type === "resync" || (message.type === "event" && message.event.session === sessionId)) void fetchNewer();
  });

  // A safety net for when the live connection is down or cannot follow the database.
  useEffect(() => {
    if (phase !== "ready") return;
    const timer = window.setInterval(() => void fetchNewer(), 15_000);
    return () => window.clearInterval(timer);
  }, [phase, fetchNewer]);

  const loadEarlier = useCallback(async () => {
    const first = known.current[0];
    if (!first) return;
    const page = await api.steps(sessionId, { before: first.seq, limit: PAGE });
    merge(page.events);
    setEarlier(page.more_before);
  }, [sessionId, merge]);

  return { steps, earlier, phase, problem, loadEarlier };
}

function Body({ text, truncated }: { text: string; truncated?: boolean }) {
  return (
    <>
      <pre className="output">{text}</pre>
      {truncated && <p className="output__note">Shortened by the collector: the middle of a long text is left out.</p>}
    </>
  );
}

function ToolRow({ row, active, subagent, now }: { row: Extract<Row, { type: "tool" }>; active: boolean; subagent?: Session; now: number }) {
  const [open, setOpen] = useState(false);
  const { call, result } = row;
  const first = call ?? result;
  if (!first) return null;
  const failed = Boolean(result?.tool?.is_error);
  let outcome: string;
  if (call && result) outcome = elapsed(Date.parse(result.ts) - Date.parse(call.ts));
  else if (call) outcome = active ? `running for ${span(now - Date.parse(call.ts))}` : "no result recorded";
  else outcome = "result";

  return (
    <li className="step step--tool" data-failed={failed || undefined}>
      <time className="step__time" dateTime={first.ts}>{clock(first.ts)}</time>
      <div className="step__main">
        <button type="button" className="tool" aria-expanded={open} onClick={() => setOpen(!open)}>
          <svg className="tool__chevron" width="10" height="10" viewBox="0 0 10 10" aria-hidden>
            <path d="M3 1.5L7 5 3 8.5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          <span className="tool__summary">{call?.summary || result?.summary || first.tool?.name || "Tool"}</span>
          <span className="tool__outcome">
            {failed && <span className="tool__failed">failed</span>}
            {outcome}
          </span>
        </button>
        {open && (
          <div className="tool__detail">
            {call?.tool?.input && (
              <>
                <p className="tool__part">Input</p>
                <Body text={call.tool.input} truncated={call.truncated} />
              </>
            )}
            <p className="tool__part">{failed ? "Error" : "Result"}</p>
            {result ? (
              result.body ? <Body text={result.body} truncated={result.truncated} /> : <p className="output__note">{result.summary || "Nothing was returned."}</p>
            ) : (
              <p className="output__note">{active ? "Not back yet." : "The log holds no result for this call."}</p>
            )}
          </div>
        )}
        {subagent && <Subagent session={subagent} now={now} />}
      </div>
    </li>
  );
}

/** A subagent under the step that started it. Its own steps open in place. */
function Subagent({ session, now }: { session: Session; now: number }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="subagent">
      <div className="subagent__head">
        <StatusPill status={session.status} now={now} />
        <Link className="subagent__name" to={`/sessions/${encodeURIComponent(session._id)}`}>
          {sessionName(session)}
        </Link>
        {session.subagent?.type && <span className="subagent__type">{session.subagent.type}</span>}
        <button type="button" className="quiet-button" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "Hide its steps" : "Show its steps"}
        </button>
      </div>
      {open && <Transcript session={session} subagents={[]} nested />}
    </div>
  );
}

function StepRow({ step, fromParent }: { step: Step; fromParent: boolean }) {
  const [open, setOpen] = useState(false);
  const text = step.body || step.summary || "";
  let content;
  switch (step.kind) {
    case "prompt":
      content = (
        <div className="said said--prompt">
          <p className="said__by">{fromParent ? "Task from the parent agent" : "Prompt"}</p>
          <Prose text={text} />
        </div>
      );
      break;
    case "message":
      content = <Prose text={text} />;
      break;
    case "error":
      content = (
        <div className="said said--error">
          <p className="said__by">Error</p>
          <Prose text={text} />
        </div>
      );
      break;
    default: {
      const more = step.body && step.body !== step.summary;
      content = (
        <div className="note">
          <span>{step.summary || step.kind}</span>
          {more && (
            <button type="button" className="quiet-button" aria-expanded={open} onClick={() => setOpen(!open)}>
              {open ? "Hide" : "Show"}
            </button>
          )}
          {more && open && <Body text={step.body ?? ""} truncated={step.truncated} />}
        </div>
      );
    }
  }
  return (
    <li className={`step step--${step.kind}`}>
      <time className="step__time" dateTime={step.ts}>{clock(step.ts)}</time>
      <div className="step__main">
        {content}
        {step.truncated && step.kind !== "status" && <p className="output__note">Shortened by the collector: the middle of a long text is left out.</p>}
      </div>
    </li>
  );
}

export function Transcript({ session, subagents, nested = false }: { session: Session; subagents: Session[]; nested?: boolean }) {
  const { steps, earlier, phase, problem, loadEarlier } = useSteps(session._id);
  const now = useNow();
  const list = useMemo(() => rows(steps), [steps]);
  const started = useMemo(() => {
    const byCall = new Map<string, Session>();
    for (const sub of subagents) if (sub.subagent?.tool_use_id) byCall.set(sub.subagent.tool_use_id, sub);
    return byCall;
  }, [subagents]);
  const active = session.status?.state === "working" || session.status?.state === "blocked";
  // Only the calls after the agent's last word can still be running.
  const lastSaid = useMemo(() => {
    for (let index = steps.length - 1; index >= 0; index--) {
      const kind = steps[index]?.kind;
      if (kind === "message" || kind === "prompt") return steps[index]?.seq ?? -1;
    }
    return -1;
  }, [steps]);

  // Stay at the newest step while the reader is there; leave them alone once they scroll up.
  const following = useRef(true);
  const [behind, setBehind] = useState(false);
  const count = steps.length;
  useEffect(() => {
    if (nested) return;
    const onScroll = () => {
      following.current = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 160;
      if (following.current) setBehind(false);
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, [nested]);
  useEffect(() => {
    if (nested || count === 0) return;
    if (following.current) window.scrollTo({ top: document.documentElement.scrollHeight });
    else setBehind(true);
  }, [nested, count]);

  if (phase === "loading") return <p className="hint">Loading the steps…</p>;
  if (phase === "failed") return <p className="hint hint--problem">{problem}</p>;
  if (list.length === 0) return <p className="hint">No steps yet. They appear here as the agent works.</p>;

  return (
    <div className="transcript" data-nested={nested || undefined}>
      {earlier && (
        <button type="button" className="button" onClick={() => void loadEarlier()}>
          Show earlier steps
        </button>
      )}
      <ol className="steps">
        {list.map((row) =>
          row.type === "tool" ? (
            <ToolRow
              key={row.key}
              row={row}
              now={now}
              active={active && (row.call?.seq ?? 0) > lastSaid}
              subagent={row.call?.tool?.id ? started.get(row.call.tool.id) : undefined}
            />
          ) : (
            <StepRow key={row.key} step={row.step} fromParent={Boolean(session.parent)} />
          ),
        )}
      </ol>
      {!nested && behind && (
        <button
          type="button"
          className="button button--float"
          onClick={() => {
            following.current = true;
            setBehind(false);
            window.scrollTo({ top: document.documentElement.scrollHeight, behavior: "smooth" });
          }}
        >
          Go to the newest step
        </button>
      )}
    </div>
  );
}
