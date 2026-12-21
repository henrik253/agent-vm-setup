import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router";
import { api, sessionName, type Limit, type UsageValues } from "../api";
import { Pick, useParam, WhereFilters } from "../components/Filters";
import { MachineTag } from "../components/Machine";
import { bucketLabel, UsageChart, type ChartPoint, type ChartSeries } from "../components/UsageChart";
import { ago, agentName, day, dayTime, span, timeZone, tokens, whole } from "../format";
import { useNow } from "../live";
import { slotColor, slots, TOKEN_KINDS } from "../series";
import { useOverview } from "./Overview";

const RANGES = [
  { key: "1h", label: "1 hour", ms: 3_600_000 },
  { key: "6h", label: "6 hours", ms: 6 * 3_600_000 },
  { key: "24h", label: "24 hours", ms: 24 * 3_600_000 },
  { key: "7d", label: "7 days", ms: 7 * 86_400_000 },
  { key: "30d", label: "30 days", ms: 30 * 86_400_000 },
];
const BUCKETS: Record<string, { label: string; ms: number }> = {
  "1m": { label: "1 minute", ms: 60_000 },
  "5m": { label: "5 minutes", ms: 300_000 },
  "15m": { label: "15 minutes", ms: 900_000 },
  "1h": { label: "1 hour", ms: 3_600_000 },
  "1d": { label: "1 day", ms: 86_400_000 },
};
const GROUPS = [
  { key: "agent", label: "Agent" },
  { key: "vm", label: "VM" },
  { key: "model", label: "Model" },
  { key: "kind", label: "Kind of token" },
];

function Meter({ name, limit, reported, now }: { name: string; limit: Limit; reported?: string; now: number }) {
  const percent = Math.max(0, Math.min(100, limit.used_percent));
  const resets = limit.resets_at ? Date.parse(limit.resets_at) : NaN;
  const level = percent >= 90 ? "critical" : percent >= 70 ? "warning" : "normal";
  let note = reported ? `Reported ${ago(reported, now)}.` : "";
  if (!Number.isNaN(resets)) {
    note = resets > now ? `Resets in ${span(resets - now)}. ${note}` : `Has reset since it was reported ${ago(reported, now)}.`;
  }
  return (
    <li className="meter" data-level={level}>
      <span className="meter__name">{name}</span>
      <span
        className="meter__track"
        role="meter"
        aria-label={name}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(percent)}
        aria-valuetext={`${Math.round(percent)}% used`}
      >
        <span className="meter__fill" style={{ width: `${percent}%` }} />
      </span>
      <span className="meter__value">
        <strong>{Math.round(percent)}%</strong> used{level === "critical" ? ", almost at the limit" : level === "warning" ? ", getting close" : ""}
      </span>
      <span className="meter__note">{note}</span>
    </li>
  );
}

function windowName(limit: Limit): string {
  const minutes = limit.window_minutes ?? 0;
  if (minutes === 300) return "5-hour limit";
  if (minutes === 10_080) return "weekly limit";
  if (minutes >= 1440) return `${Math.round(minutes / 1440)}-day limit`;
  if (minutes >= 60) return `${Math.round(minutes / 60)}-hour limit`;
  return "limit";
}

export function UsagePage() {
  const overview = useOverview();
  const now = useNow();
  const [rangeKey, setRange] = useParam("range", "24h");
  const [bucketKey, setBucket] = useParam("bucket");
  const [group, setGroup] = useParam("by", "agent");
  const [vm, setVm] = useParam("vm");
  const [agent, setAgent] = useParam("agent");
  const [cache, setCache] = useParam("cache");
  const [view, setView] = useState<"chart" | "table">("chart");
  const [selected, setSelected] = useState<number | null>(null);
  const withCache = cache === "1";
  const range = RANGES.find((entry) => entry.key === rangeKey) ?? RANGES[2]!;

  // The window moves on once a minute, not with every tick of the clock.
  const minute = Math.floor(now / 60_000) * 60_000;
  const from = new Date(minute - range.ms).toISOString();
  const usage = useQuery({
    queryKey: ["usage", "chart", from, bucketKey, group, vm, agent],
    queryFn: () => api.usage({ from, bucket: bucketKey, group: group === "kind" ? "none" : group, tz: timeZone(), vm, agent }),
    placeholderData: keepPreviousData,
  });
  useEffect(() => setSelected(null), [rangeKey, bucketKey, group, vm, agent]);

  const value = (values: UsageValues | undefined) =>
    values ? values.input + values.output + values.cache_write + (withCache ? values.cache_read : 0) : 0;

  const data = usage.data;
  const bucketMs = BUCKETS[data?.bucket ?? ""]?.ms ?? 900_000;
  const { series, points } = useMemo((): { series: ChartSeries[]; points: ChartPoint[] } => {
    if (!data) return { series: [], points: [] };
    if (group === "kind") {
      const kinds = TOKEN_KINDS.filter((kind) => withCache || kind.key !== "cache_read");
      return {
        series: kinds.map((kind) => ({ ...kind })),
        points: data.points.map((point) => {
          const all = point.values.all;
          const values: Record<string, number> = {};
          let total = 0;
          for (const kind of kinds) {
            values[kind.key] = all?.[kind.key] ?? 0;
            total += values[kind.key] ?? 0;
          }
          return { start: new Date(point.t), values, total };
        }),
      };
    }
    const keys = data.series.map((entry) => entry.key);
    const slot = slots(group, keys);
    const named = keys.filter((key) => (slot.get(key) ?? 0) > 0).sort((a, b) => (slot.get(a) ?? 0) - (slot.get(b) ?? 0));
    const rest = keys.filter((key) => (slot.get(key) ?? 0) === 0);
    const list: ChartSeries[] = named.map((key) => ({
      key,
      label: group === "agent" ? agentName(key) : key,
      color: slotColor(slot.get(key) ?? 0),
    }));
    if (rest.length) list.push({ key: "other", label: "Other", color: slotColor(0) });
    return {
      series: list,
      points: data.points.map((point) => {
        const values: Record<string, number> = {};
        let total = 0;
        for (const key of named) {
          values[key] = value(point.values[key]);
          total += values[key] ?? 0;
        }
        if (rest.length) {
          values.other = rest.reduce((sum, key) => sum + value(point.values[key]), 0);
          total += values.other;
        }
        return { start: new Date(point.t), values, total };
      }),
    };
    // `value` depends on withCache only
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data, group, withCache]);

  const totals = useMemo(() => {
    const sum = { all: 0, output: 0, requests: 0, cacheRead: 0 };
    for (const entry of data?.series ?? []) {
      sum.all += entry.input + entry.output + entry.cache_write + (withCache ? entry.cache_read : 0);
      sum.output += entry.output;
      sum.requests += entry.requests;
      sum.cacheRead += entry.cache_read;
    }
    let peak: ChartPoint | undefined;
    for (const point of points) if (point.total > 0 && (!peak || point.total > peak.total)) peak = point;
    return { ...sum, peak };
  }, [data, points, withCache]);

  const chosen = selected !== null ? points[selected] : undefined;
  const chosenFrom = chosen?.start.toISOString() ?? "";
  const chosenTo = chosen ? new Date(chosen.start.getTime() + bucketMs).toISOString() : "";
  const behind = useQuery({
    queryKey: ["usage", "sessions", chosenFrom, chosenTo, vm, agent],
    queryFn: () => api.usageSessions({ from: chosenFrom, to: chosenTo, vm, agent, limit: 20 }),
    enabled: Boolean(chosen),
  });

  const limits = (overview.data?.vms ?? []).flatMap((entry) => {
    const codex = entry.limits.codex;
    if (!codex) return [];
    return [codex.primary, codex.secondary].flatMap((limit) =>
      limit ? [{ key: `${entry.vm}-${limit.window_minutes}`, name: `${entry.vm}, ${windowName(limit)}`, limit, reported: codex.ts, plan: codex.plan }] : [],
    );
  });

  return (
    <>
      <header className="lead">
        <h1>Token usage</h1>
      </header>

      <div className="filters">
        <div className="segments" role="group" aria-label="Time range">
          {RANGES.map((entry) => (
            <button key={entry.key} type="button" aria-pressed={entry.key === range.key} onClick={() => setRange(entry.key)}>
              {entry.label}
            </button>
          ))}
        </div>
        <Pick label="Bars of" value={bucketKey} onChange={setBucket}>
          <option value="">Automatic{data && !bucketKey ? ` (${BUCKETS[data.bucket]?.label ?? data.bucket})` : ""}</option>
          {Object.entries(BUCKETS).map(([key, entry]) => (
            <option key={key} value={key}>
              {entry.label}
            </option>
          ))}
        </Pick>
        <Pick label="Split by" value={group} onChange={setGroup}>
          {GROUPS.map((entry) => (
            <option key={entry.key} value={entry.key}>
              {entry.label}
            </option>
          ))}
        </Pick>
        <WhereFilters overview={overview.data} vm={vm} setVm={setVm} agent={agent} setAgent={setAgent} />
        <label className="check" title="Tokens read from the cache are about nine tenths of all input. Counting them flattens every spike.">
          <input type="checkbox" checked={withCache} onChange={(event) => setCache(event.target.checked ? "1" : "")} />
          Count cache reads
        </label>
      </div>

      {usage.isError && !data && (
        <p className="hint hint--problem">
          {usage.error.message.startsWith("too many buckets") ? "These bars are too fine for this range. Choose longer bars or a shorter range." : usage.error.message}
        </p>
      )}
      {usage.isPending && <p className="hint">Loading…</p>}

      {data && (
        <section className="panel" data-stale={usage.isPlaceholderData || usage.isError || undefined}>
          {usage.isError && (
            <p className="hint hint--problem">
              {usage.error.message.startsWith("too many buckets")
                ? "These bars are too fine for this range. Choose longer bars or a shorter range. The chart below shows the previous choice."
                : usage.error.message}
            </p>
          )}
          <dl className="figures">
            <div>
              <dt>Tokens in the last {range.label}</dt>
              <dd>{tokens(totals.all)}</dd>
            </div>
            <div>
              <dt>Of these, output</dt>
              <dd>{tokens(totals.output)}</dd>
            </div>
            <div>
              <dt>Requests to the model</dt>
              <dd>{whole(totals.requests)}</dd>
            </div>
            <div>
              <dt>Highest bar</dt>
              <dd>
                {totals.peak ? tokens(totals.peak.total) : "none"}
                {totals.peak && <span>{bucketMs >= 86_400_000 ? day(totals.peak.start) : dayTime(totals.peak.start)}</span>}
              </dd>
            </div>
          </dl>
          {!withCache && totals.cacheRead > 0 && (
            <p className="panel__note">Not counted: {tokens(totals.cacheRead)} tokens that were read from the cache.</p>
          )}

          <div className="panel__switch">
            <div className="segments segments--small" role="group" aria-label="Show as">
              <button type="button" aria-pressed={view === "chart"} onClick={() => setView("chart")}>
                Chart
              </button>
              <button type="button" aria-pressed={view === "table"} onClick={() => setView("table")}>
                Table
              </button>
            </div>
          </div>

          {view === "chart" ? (
            totals.all > 0 ? (
              <UsageChart points={points} series={series} bucketMs={bucketMs} selected={selected} onSelect={setSelected} />
            ) : (
              <p className="hint">No tokens were used in this time.</p>
            )
          ) : (
            <div className="scroll">
              <table className="table table--figures">
                <thead>
                  <tr>
                    <th>Bar</th>
                    {series.map((entry) => (
                      <th key={entry.key} className="num">
                        <span className="legend__swatch" style={{ background: entry.color }} />
                        {entry.label}
                      </th>
                    ))}
                    {series.length > 1 && <th className="num">Total</th>}
                  </tr>
                </thead>
                <tbody>
                  {points
                    .filter((point) => point.total > 0)
                    .reverse()
                    .map((point) => (
                      <tr key={point.start.getTime()}>
                        <td>{bucketLabel(point.start, bucketMs)}</td>
                        {series.map((entry) => (
                          <td key={entry.key} className="num">
                            {whole(point.values[entry.key])}
                          </td>
                        ))}
                        {series.length > 1 && <td className="num">{whole(point.total)}</td>}
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {data && view === "chart" && totals.all > 0 && (
        <section className="panel">
          <h2>{chosen ? `Sessions in the bar of ${bucketLabel(chosen.start, bucketMs)}` : "What was behind a bar"}</h2>
          {!chosen && <p className="hint">Select a bar in the chart to see which sessions used its tokens.</p>}
          {chosen && behind.isPending && <p className="hint">Loading…</p>}
          {chosen && behind.isError && <p className="hint hint--problem">{behind.error.message}</p>}
          {chosen && behind.data && behind.data.sessions.length === 0 && <p className="hint">No session used tokens in this bar.</p>}
          {chosen && behind.data && behind.data.sessions.length > 0 && (
            <table className="table">
              <thead>
                <tr>
                  <th>Session</th>
                  <th>Agent</th>
                  <th className="num">Tokens</th>
                  <th className="num">Output</th>
                  <th className="num">Requests</th>
                </tr>
              </thead>
              <tbody>
                {behind.data.sessions.map((row) => {
                  const label = behind.data.labels[row._id];
                  return (
                    <tr key={row._id}>
                      <td data-label="Session">
                        <Link className="table__main" to={`/sessions/${encodeURIComponent(row._id)}`}>
                          {label?.title || sessionName({ session: row._id.split(":").pop() ?? row._id })}
                        </Link>
                        {label?.parent && <span className="table__sub">subagent</span>}
                      </td>
                      <td data-label="Agent">
                        {agentName(row.agent)}
                        <span className="table__sub"><MachineTag vm={row.vm} /></span>
                      </td>
                      <td data-label="Tokens" className="num">{tokens(row.fresh + (withCache ? row.cache_read : 0))}</td>
                      <td data-label="Output" className="num">{tokens(row.output)}</td>
                      <td data-label="Requests" className="num">{whole(row.requests)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </section>
      )}

      <section className="panel">
        <h2>Codex subscription limits</h2>
        {limits.length === 0 ? (
          <p className="hint">
            No limits on record. Codex writes them to its log while it works; Claude Code and Hermes do not report theirs.
          </p>
        ) : (
          <>
            <ul className="meters">
              {limits.map((entry) => (
                <Meter key={entry.key} name={entry.name} limit={entry.limit} reported={entry.reported} now={now} />
              ))}
            </ul>
            <p className="panel__note">
              As Codex last wrote them to its log{limits[0]?.plan ? `, on the ${limits[0].plan} plan` : ""}. Claude Code and Hermes do not report theirs.
            </p>
          </>
        )}
      </section>
    </>
  );
}
