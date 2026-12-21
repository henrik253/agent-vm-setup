import { useQuery } from "@tanstack/react-query";
import { MachineTag } from "../components/Machine";
import { useEffect, useRef, useState } from "react";

type Machine = { installed?: string; previous?: string; status: string; paused?: boolean; updated?: number };
type Report = { available?: string; title?: string; error?: string; machines: Record<string, Machine>;
  history: [number, string, string, string][] };

function useReport() {
  return useQuery<Report>({queryKey: ["updates"], refetchInterval: 10000, queryFn: async () => {
    const response = await fetch("/api/updates", {cache:"no-store"});
    if (!response.ok) throw Error("Cannot reach coordinator");
    return response.json();
  }});
}

export function useRelease() {
  const current = useReport().data?.machines.laptop?.installed;
  const last = useRef<string | undefined>(undefined);
  useEffect(() => {
    if (current && last.current && current !== last.current) location.reload();
    if (current) last.current = current;
  }, [current]);
}

function revision(sha?: string) {
  return sha ? <a href={`https://github.com/henrik253/agent-vm-setup/commit/${sha}`}>{sha.slice(0,8)}</a> : "—";
}

export function Updates() {
  const { data, isError } = useReport();
  const [message, setMessage] = useState("");
  async function queue(name: string, action: string) {
    if (action === "rollback" && !confirm(`Roll back and pause updates on ${name}?`)) return;
    const ok = await fetch(`/api/updates/${name}/${action}`, {method:"POST", headers:{"X-Update-Action":"1"}})
      .then(r => r.ok).catch(() => false);
    setMessage(ok ? `${name} · ${action} queued for the next check` : "Unable to queue action");
  }
  return <>
    <h1>Updates</h1>
    <p>{isError ? "Reconnecting…" : data?.error || data?.title || "Waiting for the coordinator"} {revision(data?.available)}</p>
    <p role="status">{message}</p>
    {Object.entries(data?.machines ?? {}).map(([name,m]) => <section key={name} className="panel catalog">
      <h2>{name === "laptop" ? name : <MachineTag vm={name} />} · {revision(m.installed)}</h2>
      <p>{m.paused && "Paused · "}{m.status}</p>
      {m.updated && <p>Last installed {new Date(m.updated*1000).toLocaleString()}</p>}
      <button className="quiet-button" onClick={()=>queue(name,"pause")}>Pause</button>
      <button className="quiet-button" onClick={()=>queue(name,"retry")}>Resume / retry</button>
      {m.previous && <button className="quiet-button" onClick={()=>queue(name,"rollback")}>Roll back</button>}
    </section>)}
    <h2>History</h2>
    {data?.history.map(([t,name,sha,status],i)=><p key={i}>{new Date(t*1000).toLocaleString()} · {name} · {revision(sha)} · {status}</p>)}
  </>;
}
