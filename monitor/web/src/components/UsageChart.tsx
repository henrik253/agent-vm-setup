import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { day, shortClock, tokens } from "../format";

export interface ChartSeries {
  key: string;
  label: string;
  color: string;
}

export interface ChartPoint {
  start: Date;
  /** tokens per series key */
  values: Record<string, number>;
  total: number;
}

const LEFT = 46;
const RIGHT = 10;
const TOP = 22;
const PLOT = 248;
const AXIS = 28;
const MAX_BAR = 24;
const GAP = 2;

/** Round steps for the value axis: 0, 50K, 100K … up to just above the highest bar. */
function scale(highest: number): { top: number; ticks: number[] } {
  if (highest <= 0) return { top: 4, ticks: [0, 1, 2, 3, 4] };
  const rough = highest / 4;
  const magnitude = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map((factor) => factor * magnitude).find((candidate) => candidate * 4 >= highest) ?? magnitude * 10;
  return { top: step * 4, ticks: [0, 1, 2, 3, 4].map((index) => index * step) };
}

function axisLabel(value: number): string {
  const trim = (text: string) => text.replace(/\.0+$|(\.\d*?)0+$/, "$1");
  if (value >= 1_000_000) return `${trim((value / 1_000_000).toFixed(2))}M`;
  if (value >= 1_000) return `${trim((value / 1_000).toFixed(1))}K`;
  return String(value);
}

/** The bucket as a reader would say it: "Tue 16 Dec, 14:15 to 14:30". */
export function bucketLabel(start: Date, bucketMs: number): string {
  if (bucketMs >= 86_400_000) return day(start);
  return `${day(start)}, ${shortClock(start)} to ${shortClock(new Date(start.getTime() + bucketMs))}`;
}

interface Props {
  points: ChartPoint[];
  series: ChartSeries[];
  bucketMs: number;
  selected: number | null;
  onSelect: (index: number | null) => void;
}

/** Tokens per time bucket as stacked bars. A bar is picked with the pointer or the arrow keys. */
export function UsageChart({ points, series, bucketMs, selected, onSelect }: Props) {
  const holder = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const [active, setActive] = useState<number | null>(null);

  useEffect(() => {
    const element = holder.current;
    if (!element) return;
    const observer = new ResizeObserver((entries) => setWidth(Math.floor(entries[0]?.contentRect.width ?? 0)));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const highest = useMemo(() => points.reduce((most, point) => Math.max(most, point.total), 0), [points]);
  const peak = useMemo(() => (highest > 0 ? points.findIndex((point) => point.total === highest) : -1), [points, highest]);
  const { top, ticks } = scale(highest);
  const plotWidth = Math.max(0, width - LEFT - RIGHT);
  const band = points.length ? plotWidth / points.length : 0;
  const bar = Math.max(1, Math.min(MAX_BAR, band >= 4 ? band - GAP : band));
  const baseline = TOP + PLOT;
  const height = baseline + AXIS;
  const y = (value: number) => (value / top) * PLOT;

  // A label about every 76 pixels; the day is named where it changes.
  const every = band > 0 ? Math.max(1, Math.ceil(76 / band)) : 1;
  const dayBuckets = bucketMs >= 86_400_000;

  const indexAt = (event: PointerEvent<SVGSVGElement>): number | null => {
    const box = event.currentTarget.getBoundingClientRect();
    const index = Math.floor((event.clientX - box.left - LEFT) / band);
    return index >= 0 && index < points.length ? index : null;
  };

  const onKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!points.length) return;
    const current = active ?? selected ?? points.length - 1;
    if (event.key === "ArrowLeft") setActive(Math.max(0, current - 1));
    else if (event.key === "ArrowRight") setActive(Math.min(points.length - 1, current + 1));
    else if (event.key === "Home") setActive(0);
    else if (event.key === "End") setActive(points.length - 1);
    else if (event.key === "Enter" || event.key === " ") onSelect(selected === current ? null : current);
    else if (event.key === "Escape") setActive(null);
    else return;
    event.preventDefault();
  };

  const shown = active !== null && active < points.length ? points[active] : undefined;
  const shownCenter = active !== null ? LEFT + band * (active + 0.5) : 0;
  const tipOnLeft = shownCenter > width * 0.6;

  return (
    <div
      className="chart"
      ref={holder}
      tabIndex={0}
      role="group"
      aria-label="Tokens over time. Use the left and right arrow keys to move between bars, Enter to list the sessions of a bar."
      onKeyDown={onKey}
      onFocus={() => setActive((current) => current ?? selected ?? (points.length ? points.length - 1 : null))}
      onBlur={() => setActive(null)}
    >
      {series.length > 1 && (
        <ul className="legend">
          {series.map((entry) => (
            <li key={entry.key}>
              <span className="legend__swatch" style={{ background: entry.color }} />
              {entry.label}
            </li>
          ))}
        </ul>
      )}
      {width > 0 && (
        <svg
          width={width}
          height={height}
          role="img"
          aria-label="Stacked bars of tokens per time bucket; the table view lists the same figures"
          onPointerMove={(event) => setActive(indexAt(event))}
          onPointerLeave={() => setActive(null)}
          onClick={(event) => {
            const index = indexAt(event as unknown as PointerEvent<SVGSVGElement>);
            if (index !== null) onSelect(selected === index ? null : index);
          }}
        >
          {ticks.map((tick) => (
            <g key={tick}>
              {tick > 0 && <line x1={LEFT} x2={width - RIGHT} y1={baseline - y(tick)} y2={baseline - y(tick)} stroke="var(--grid)" />}
              <text className="chart__tick" x={LEFT - 8} y={baseline - y(tick)} dy="0.32em" textAnchor="end">
                {axisLabel(tick)}
              </text>
            </g>
          ))}

          {selected !== null && selected < points.length && (
            <rect x={LEFT + band * selected} y={TOP - 6} width={band} height={PLOT + 6} fill="var(--selected)" />
          )}
          {active !== null && active !== selected && <rect x={LEFT + band * active} y={TOP - 6} width={band} height={PLOT + 6} fill="var(--wash)" />}

          {points.map((point, index) => {
            if (point.total <= 0) return null;
            const x = LEFT + band * index + (band - bar) / 2;
            const present = series.filter((entry) => (point.values[entry.key] ?? 0) > 0);
            let foot = baseline;
            return (
              <g key={index}>
                {present.map((entry, position) => {
                  const full = y(point.values[entry.key] ?? 0);
                  const isTop = position === present.length - 1;
                  // The 2px gap in the surface colour is what separates the segments.
                  const gap = isTop || full <= GAP + 1 ? 0 : GAP;
                  const h = Math.max(isTop ? 1 : 0.5, full - gap);
                  const bottom = foot;
                  foot -= full;
                  if (!isTop) return <rect key={entry.key} x={x} y={bottom - h} width={bar} height={h} fill={entry.color} />;
                  const r = Math.min(4, bar / 2, h);
                  const t = bottom - h;
                  return (
                    <path
                      key={entry.key}
                      fill={entry.color}
                      d={`M${x},${bottom}V${t + r}Q${x},${t} ${x + r},${t}H${x + bar - r}Q${x + bar},${t} ${x + bar},${t + r}V${bottom}Z`}
                    />
                  );
                })}
              </g>
            );
          })}

          <line x1={LEFT} x2={width - RIGHT} y1={baseline} y2={baseline} stroke="var(--axis)" />
          {selected !== null && selected < points.length && (
            <rect x={LEFT + band * selected + (band - bar) / 2} y={baseline + 2} width={bar} height={3} rx={1.5} fill="var(--ink)" />
          )}

          {peak >= 0 && (
            <text
              className="chart__peak"
              x={Math.min(Math.max(LEFT + band * (peak + 0.5), LEFT + 24), width - RIGHT - 24)}
              y={baseline - y(highest) - 7}
              textAnchor="middle"
            >
              {tokens(highest)}
            </text>
          )}

          {points.map((point, index) => {
            if (index % every !== 0) return null;
            const previous = index >= every ? points[index - every] : undefined;
            const newDay = !previous || previous.start.toDateString() !== point.start.toDateString();
            const label = dayBuckets ? day(point.start).replace(/^\S+\s/, "") : newDay ? day(point.start).replace(/,/g, "") : shortClock(point.start);
            const x = LEFT + band * index;
            if (dayBuckets) {
              // A day is the whole bar: its name goes under the bar, not at its left edge.
              return (
                <text key={index} className="chart__tick" x={x + band / 2} y={baseline + 19} textAnchor="middle">
                  {label}
                </text>
              );
            }
            if (x + 30 > width) return null;
            return (
              <g key={index}>
                <line x1={x} x2={x} y1={baseline} y2={baseline + 4} stroke="var(--axis)" />
                <text className={newDay ? "chart__tick chart__tick--day" : "chart__tick"} x={x + 3} y={baseline + 19}>
                  {label}
                </text>
              </g>
            );
          })}
        </svg>
      )}

      {shown && (
        <div className="tip" style={tipOnLeft ? { right: width - shownCenter + band / 2 + 10 } : { left: shownCenter + band / 2 + 10 }}>
          <p className="tip__when">{bucketLabel(shown.start, bucketMs)}</p>
          <p className="tip__total">
            <strong>{tokens(shown.total)}</strong> tokens
          </p>
          {series.length > 1 && shown.total > 0 && (
            <ul>
              {series
                .filter((entry) => (shown.values[entry.key] ?? 0) > 0)
                .reverse()
                .map((entry) => (
                  <li key={entry.key}>
                    <span className="tip__key" style={{ background: entry.color }} />
                    <strong>{tokens(shown.values[entry.key])}</strong>
                    <span>{entry.label}</span>
                  </li>
                ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
