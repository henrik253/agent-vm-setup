import { useEffect, useRef, useState } from "react";

const RETRY_AFTER_PROBLEM = 15_000;
const RATE_WINDOW = 10; // pictures the measured rate is taken over

type Stats = { kilobytes: number; perMinute: number | null };

/** A VM's desktop, fetched again every `every` milliseconds while it is on screen.
 *  With `stats`, it shows the size of the last picture and the rate it really got. */
export function Screen({
  vm,
  width,
  every,
  quality = 80,
  stats = false,
}: {
  vm: string;
  width: 480 | 960 | 1920;
  every: number;
  quality?: number;
  stats?: boolean;
}) {
  const [picture, setPicture] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [measured, setMeasured] = useState<Stats | null>(null);
  const holder = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let stopped = false;
    let timer: number | undefined;
    let current: string | null = null;
    let inView = true;
    const arrivals: number[] = [];
    const observer = new IntersectionObserver(
      (entries) => {
        inView = entries.some((entry) => entry.isIntersecting);
      },
      { rootMargin: "300px" },
    );
    if (holder.current) observer.observe(holder.current);

    const load = async () => {
      let wait = every;
      const started = performance.now();
      if (inView && document.visibilityState === "visible") {
        try {
          const response = await fetch(`/api/vms/${encodeURIComponent(vm)}/screen.jpg?w=${width}&q=${quality}`, {
            credentials: "same-origin",
            cache: "no-store",
          });
          if (stopped) return;
          if (response.ok) {
            const blob = await response.blob();
            const next = URL.createObjectURL(blob);
            if (stopped) {
              URL.revokeObjectURL(next);
              return;
            }
            const previous = current;
            current = next;
            setPicture(next);
            setProblem(null);
            arrivals.push(performance.now());
            if (arrivals.length > RATE_WINDOW) arrivals.shift();
            const span = arrivals.length > 1 ? arrivals[arrivals.length - 1]! - arrivals[0]! : 0;
            setMeasured({
              kilobytes: blob.size / 1024,
              perMinute: span > 0 ? Math.round(((arrivals.length - 1) * 60_000) / span) : null,
            });
            if (previous) window.setTimeout(() => URL.revokeObjectURL(previous), 2000);
          } else {
            const body = (await response.json().catch(() => ({}))) as { error?: string };
            setProblem(body.error ?? `the server answered ${response.status}`);
            wait = Math.max(every, RETRY_AFTER_PROBLEM);
          }
        } catch {
          if (stopped) return;
          setProblem("the monitor server does not answer");
          wait = Math.max(every, RETRY_AFTER_PROBLEM);
        }
      }
      // `every` counts from the start of a request, so a slow answer does not stretch it.
      if (!stopped) timer = window.setTimeout(() => void load(), Math.max(0, wait - (performance.now() - started)));
    };
    setPicture(null);
    setProblem(null);
    setMeasured(null);
    void load();

    return () => {
      stopped = true;
      window.clearTimeout(timer);
      observer.disconnect();
      if (current) URL.revokeObjectURL(current);
    };
  }, [vm, width, every, quality]);

  return (
    <div className="screen" ref={holder} data-empty={picture ? undefined : true}>
      {picture && <img src={picture} alt={`Desktop of ${vm}`} />}
      {problem && (
        <p className="screen__note">
          {picture ? "No newer picture: " : "No picture: "}
          {problem}.
        </p>
      )}
      {stats && measured && (
        <p className="screen__stats">
          {Math.round(measured.kilobytes)} kB
          {measured.perMinute !== null && <> · {measured.perMinute} / min received</>}
        </p>
      )}
    </div>
  );
}
